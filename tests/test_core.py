"""Run with: python -m pytest -q
These test the logic that does not need network access. Real API calls (YouTube, Instagram, GitHub) are mocked."""
import base64
import json
import pathlib
from unittest import mock

import pytest

from autoshorts import captions, config, factcheck, pipeline, publish_instagram, scriptgen, tokens

ROOT = pathlib.Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "autoshorts" / "samples"


@pytest.fixture()
def cfg():
    c = config.load(ROOT / "config.yaml")
    c["_offline"] = True
    return c


@pytest.fixture()
def ctx():
    return (SAMPLES / "octopus_context.txt").read_text()


@pytest.fixture()
def script():
    return scriptgen.normalize(json.loads((SAMPLES / "stub_script.json").read_text()))


def test_good_script_passes(cfg, script, ctx):
    ok, issues = factcheck.check(cfg, script, ctx)
    assert ok, issues


def test_invented_number_is_rejected(cfg, script, ctx):
    script["scenes"][1]["narration"] += " It has 9,000 suckers in total."
    ok, issues = factcheck.check(cfg, script, ctx)
    assert not ok and any("9000" in i for i in issues)


def test_fabricated_evidence_is_rejected(cfg, script, ctx):
    script["facts"] = [{"claim": "x", "evidence": "Octopuses can fly short distances above the ocean surface."}] * 3
    ok, issues = factcheck.check(cfg, script, ctx)
    assert not ok and any("evidence not found" in i for i in issues)


def test_too_short_script_is_rejected(cfg, script, ctx):
    script["scenes"] = script["scenes"][:2]
    ok, issues = factcheck.check(cfg, script, ctx)
    assert not ok


@pytest.mark.parametrize("text", ["Cancer treatment myths", "Why war began", "Bitcoin price", "Presidential election"])
def test_blocked_topics(cfg, text):
    assert scriptgen.is_blocked(text, cfg)


def test_safe_topic_not_blocked(cfg):
    assert not scriptgen.is_blocked("Why does an octopus have three hearts?", cfg)


def test_caption_timing_is_monotonic_and_inside_scenes(cfg, script):
    timings, t = [], 0.0
    for sc in script["scenes"]:
        sp = len(sc["narration"].split()) * 0.35
        timings.append({"start": t, "speech": sp, "length": sp + 0.2})
        t += sp + 0.2
    words = captions.words_with_times(script["scenes"], timings)
    assert all(b > a for _, a, b in words)
    assert all(words[i][2] <= words[i + 1][1] + 1e-6 for i in range(len(words) - 1))
    assert words[-1][2] <= t


def test_pause_logic(cfg, tmp_path, monkeypatch):
    st = {"failures": 0, "videos": []}
    assert pipeline.pause_reason(cfg, st) is None
    st["failures"] = 3
    assert "auto-paused" in pipeline.pause_reason(cfg, st)
    st["failures"] = 0
    monkeypatch.setenv("AUTOSHORTS_PAUSED", "1")
    assert pipeline.pause_reason(cfg, st)
    monkeypatch.delenv("AUTOSHORTS_PAUSED")
    cfg2 = dict(cfg, paused=True)
    assert pipeline.pause_reason(cfg2, st)


def test_instagram_flow_calls_in_order(cfg, monkeypatch):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    monkeypatch.setenv("IG_USER_ID", "123")
    calls = []

    def fake_req(method, url, headers=None, timeout=None, **kw):
        calls.append((method, url, kw.get("json")))
        r = mock.Mock(status_code=200)
        if url.endswith("/123/media"):
            r.json.return_value = {"id": "C1"}
        elif url.endswith("/C1"):
            r.json.return_value = {"status_code": "FINISHED"}
        elif url.endswith("/media_publish"):
            r.json.return_value = {"id": "M1"}
        else:
            r.json.return_value = {"data": []}
        return r

    with mock.patch("requests.request", fake_req), mock.patch("time.sleep"):
        mid = publish_instagram.publish_reel(cfg, "https://example.com/v.mp4", "caption")
    assert mid == "M1"
    create = next(c for c in calls if c[1].endswith("/123/media"))
    assert create[2]["media_type"] == "REELS" and create[2]["is_ai_generated"] is True
    assert calls[-1][1].endswith("/media_publish")


def test_instagram_error_status_raises(cfg, monkeypatch):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    monkeypatch.setenv("IG_USER_ID", "123")

    def fake_req(method, url, headers=None, timeout=None, **kw):
        r = mock.Mock(status_code=200)
        r.json.return_value = {"id": "C1"} if url.endswith("/media") else {"status_code": "ERROR"}
        return r

    with mock.patch("requests.request", fake_req), mock.patch("time.sleep"), pytest.raises(RuntimeError):
        publish_instagram.publish_reel(cfg, "https://example.com/v.mp4", "c")


def test_token_refresh_encrypts_for_github(monkeypatch):
    from nacl import encoding, public

    sk = public.PrivateKey.generate()
    pk_b64 = sk.public_key.encode(encoding.Base64Encoder()).decode()
    monkeypatch.setenv("IG_ACCESS_TOKEN", "old")
    monkeypatch.setenv("GH_PAT", "pat")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    sent = {}

    def fake_get(url, **kw):
        r = mock.Mock(status_code=200)
        r.json.return_value = ({"access_token": "NEWTOKEN", "expires_in": 5184000} if "refresh_access_token" in url
                               else {"key": pk_b64, "key_id": "k1"})
        r.raise_for_status = lambda: None
        return r

    def fake_put(url, **kw):
        sent.update(kw["json"], url=url)
        r = mock.Mock(status_code=204)
        r.raise_for_status = lambda: None
        return r

    with mock.patch("requests.get", fake_get), mock.patch("requests.put", fake_put):
        tokens.refresh_instagram_and_store()
    assert sent["url"].endswith("/secrets/IG_ACCESS_TOKEN") and sent["key_id"] == "k1"
    plain = public.SealedBox(sk).decrypt(base64.b64decode(sent["encrypted_value"]))
    assert plain == b"NEWTOKEN"


def test_caption_chunks_never_exceed_width(cfg, script, tmp_path):
    timings, t = [], 0.0
    for sc in script["scenes"]:
        sp = len(sc["narration"].split()) * 0.35
        timings.append({"start": t, "speech": sp, "length": sp + 0.2})
        t += sp + 0.2
    path = tmp_path / "c.ass"
    captions.build_ass(cfg, script["scenes"], timings, path)
    import re
    for line in path.read_text().splitlines():
        if line.startswith("Dialogue"):
            text = re.sub(r"\{[^}]*\}", "", line.split(",,0,0,0,,", 1)[1])
            longest_word = max(len(w) for w in text.split())
            assert len(text) <= max(15, longest_word), text
