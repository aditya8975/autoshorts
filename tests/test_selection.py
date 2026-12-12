"""Tests for topic selection, the judge and the topic-fallback loop (the failure seen in production logs)."""
import pathlib
from unittest import mock

import pytest

from autoshorts import config, pipeline, quality, scriptgen, state

ROOT = pathlib.Path(__file__).resolve().parent.parent

ANSEL = ("Ansel Easton Adams (February 20, 1902 \u2013 April 22, 1984) was an American landscape photographer "
         "and environmentalist known for his black-and-white images of the American West.")


@pytest.fixture()
def cfg():
    c = config.load(ROOT / "config.yaml")
    c["_offline"] = True
    return c


def test_biography_detected():
    assert scriptgen.is_biography(ANSEL)
    assert scriptgen.is_biography("Jane Doe (born 1960) is a Canadian physicist who studies ...")


def test_non_biography_not_detected():
    octo = (ROOT / "autoshorts" / "samples" / "octopus_context.txt").read_text()
    assert not scriptgen.is_biography(octo)
    assert not scriptgen.is_biography("Apollo 11 (July 16\u201324, 1969) was the first spaceflight to land humans on the Moon.")


def test_summary_questions_rejected():
    bad = "What are the historical origins, photographic techniques, and environmental subjects associated with Ansel Adams?"
    assert scriptgen.looks_like_summary_question(bad)
    assert scriptgen.looks_like_summary_question("Who was Ansel Adams?")
    assert not scriptgen.looks_like_summary_question("Why does an octopus have three hearts?")


def test_offline_topic_selection_works(cfg):
    """Regression: the offline stub had no answer for the topic-relevance check, so selftest always failed."""
    assert scriptgen.pick_topic(cfg, {}, [])["title"] == "Octopus"


def _fake_judge_llm(cats, issues=None, rewrite=None, policy=False):
    return {"hook_score": cats[0], "clarity_score": cats[1], "storytelling_score": cats[2], "originality_score": cats[3],
            "score": 10, "policy_risk": policy, "issues": issues or [], "rewrite_instructions": rewrite or []}


def test_judge_score_is_computed_not_trusted(cfg):
    script = {"title": "t", "scenes": [{"narration": "x"}]}
    with mock.patch.object(quality, "chat_json", return_value=_fake_judge_llm([3, 6, 3, 3])):
        d = quality.judge_detail(cfg, script, "ctx")
    assert d["score"] == 4 and not d["ok"]          # the model claimed 10; the average is 3.75 -> 4


def test_judge_never_returns_empty_feedback(cfg):
    script = {"title": "t", "scenes": [{"narration": "x"}]}
    with mock.patch.object(quality, "chat_json", return_value=_fake_judge_llm([6, 8, 5, 5])):
        d = quality.judge_detail(cfg, script, "ctx")
    assert not d["ok"] and d["rewrite"]
    assert "storytelling" in d["rewrite"][0] or "originality" in d["rewrite"][0]


def _patch_loop(monkeypatch, topics, scores):
    """topics: list of titles; scores: dict title -> list of judge scores for successive attempts."""
    seq = {t: list(s) for t, s in scores.items()}
    calls = {"write": [], "judge": []}

    def iter_topics(cfg, signals, recent, override=None):
        for t in topics:
            yield {"question": f"Why {t}?", "title": t, "url": "u", "context": "ctx"}

    def write_script(cfg, topic, recent, feedback=None, attempt=1):
        calls["write"].append((topic["title"], attempt, feedback))
        return {"title": topic["title"], "scenes": [{"narration": "x"}], "facts": []}

    def judge_detail(cfg, script, ctx):
        sc = seq[script["title"]].pop(0)
        calls["judge"].append((script["title"], sc))
        return {"ok": sc >= 7, "unavailable": False, "score": sc, "cats": {}, "policy_risk": False,
                "issues": ["generic"], "rewrite": ["use the surprising fact as the hook"], "threshold": 7}

    monkeypatch.setattr(scriptgen, "iter_topics", iter_topics)
    monkeypatch.setattr(scriptgen, "write_script", write_script)
    monkeypatch.setattr(pipeline.factcheck, "check", lambda *a, **k: (True, []))
    monkeypatch.setattr(pipeline.quality, "judge_detail", judge_detail)
    return calls


def test_weak_topic_is_abandoned_and_next_topic_used(cfg, monkeypatch):
    """The exact production failure: first topic scores 4 -> must move on instead of retrying 5 times."""
    calls = _patch_loop(monkeypatch, ["Ansel Adams", "Mantis shrimp"],
                        {"Ansel Adams": [4], "Mantis shrimp": [8]})
    topic, script, j = pipeline._get_script(cfg, None, {}, [])
    assert topic["title"] == "Mantis shrimp" and j["score"] == 8
    assert [c for c in calls["judge"] if c[0] == "Ansel Adams"] == [("Ansel Adams", 4)]  # only ONE wasted attempt


def test_rewrite_receives_judge_instructions(cfg, monkeypatch):
    calls = _patch_loop(monkeypatch, ["Octopus"], {"Octopus": [6, 8]})
    pipeline._get_script(cfg, None, {}, [])
    second = calls["write"][1]
    assert second[1] == 2 and second[2] and any("surprising fact" in f for f in second[2])


def test_fallback_accepts_best_script_at_floor(cfg, monkeypatch):
    _patch_loop(monkeypatch, ["A", "B", "C"], {"A": [6, 5], "B": [5, 5], "C": [6, 6]})
    topic, script, j = pipeline._get_script(cfg, None, {}, [])
    assert j["score"] == 6                        # accepted via fallback floor, not 7


def test_low_scores_everywhere_skip_the_day(cfg, monkeypatch):
    _patch_loop(monkeypatch, ["A", "B", "C"], {"A": [5, 5], "B": [5, 5], "C": [5, 5]})
    with pytest.raises(pipeline.ContentRejected):
        pipeline._get_script(cfg, None, {}, [])


def test_strict_mode_rejects_sixes(cfg, monkeypatch):
    cfg["quality"]["fallback_min_score"] = 7
    _patch_loop(monkeypatch, ["A"], {"A": [6, 6]})
    with pytest.raises(pipeline.ContentRejected):
        pipeline._get_script(cfg, None, {}, [])


def test_skip_is_not_counted_as_failure(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(pipeline, "_produce", mock.Mock(side_effect=pipeline.ContentRejected("nothing good")))
    monkeypatch.setattr(pipeline.notify, "send", mock.Mock())
    assert pipeline.run(cfg, offline=False, mode="dry", force=True) == 0
    st = state.load()
    assert st["failures"] == 0 and st["skips"] == 1


def test_real_errors_still_count_as_failures(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(state, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(pipeline, "_produce", mock.Mock(side_effect=RuntimeError("render crashed")))
    monkeypatch.setattr(pipeline.notify, "send", mock.Mock())
    assert pipeline.run(cfg, offline=False, mode="dry", force=True) == 1
    assert state.load()["failures"] == 1


# ---------- article-first topic selection (regression for the "every candidate rejected" skipped day) ----------
LONG = "The article text has many concrete facts. " * 60


def _wire(monkeypatch, cfg, candidates, suitable_titles, fail_topics_llm=False, default_suitable=False):
    """Mock Wikipedia + LLM. suitable_titles: titles with a good question. default_suitable: everything else is suitable too
    (like a real model on the evergreen list) except the trend titles in `candidates` listed in unsuitable."""
    cfg["_offline"] = False
    unsuitable = set(candidates) - set(suitable_titles)

    def fake_fetch(title, max_chars=7000):
        if title == "Ansel Adams":
            return {"title": title, "url": "u", "text": ANSEL + " " + LONG}
        return {"title": title, "url": f"https://en.wikipedia.org/wiki/{title}", "text": LONG}

    def fake_chat(cfg_, task, system, user, temperature=0.8):
        if task == "topics":
            if fail_topics_llm:
                raise RuntimeError("quota exceeded")
            return {"candidates": [{"wikipedia_title": t, "angle": "narrow trending thing"} for t in candidates]}
        if task == "question":
            title = user.split("\n")[0].replace("ARTICLE TITLE: ", "")
            ok = (title in suitable_titles) or (default_suitable and title not in unsuitable)
            return {"suitable": ok, "question": f"Why is {title} so surprising?" if ok else "", "reason": "no concrete details"}
        raise AssertionError(task)

    monkeypatch.setattr(scriptgen.wiki, "fetch_extract", fake_fetch)
    monkeypatch.setattr(scriptgen, "chat_json", fake_chat)


def test_question_is_written_from_article_not_invented(cfg, monkeypatch):
    _wire(monkeypatch, cfg, ["Inductive charging", "Zone System"], {"Inductive charging", "Zone System"})
    t = next(scriptgen.iter_topics(cfg, {"hacker_news": ["power line drones"]}, []))
    assert t["title"] == "Inductive charging" and t["question"].startswith("Why is Inductive charging")


def test_falls_back_to_evergreen_when_all_signal_topics_unusable(cfg, monkeypatch):
    """The production log: four trend candidates all rejected -> must still yield a topic."""
    _wire(monkeypatch, cfg, ["Zeptosecond", "Ansel Adams"], set(), default_suitable=True)
    topics = list(__import__("itertools").islice(scriptgen.iter_topics(cfg, {}, []), 1))
    assert topics and topics[0]["title"] not in ("Zeptosecond", "Ansel Adams")


def test_topic_llm_outage_uses_evergreen(cfg, monkeypatch):
    _wire(monkeypatch, cfg, [], set(), fail_topics_llm=True, default_suitable=True)
    assert next(scriptgen.iter_topics(cfg, {}, []))["title"]


def test_biography_from_signals_is_skipped(cfg, monkeypatch):
    _wire(monkeypatch, cfg, ["Ansel Adams", "Tardigrade"], {"Ansel Adams", "Tardigrade"})
    assert next(scriptgen.iter_topics(cfg, {}, []))["title"] == "Tardigrade"


def test_recently_covered_article_is_not_repeated(cfg, monkeypatch):
    _wire(monkeypatch, cfg, ["Tardigrade", "Axolotl"], {"Tardigrade", "Axolotl"})
    assert next(scriptgen.iter_topics(cfg, {}, [{"topic_title": "Tardigrade"}]))["title"] == "Axolotl"


def test_scan_cap_bounds_llm_calls(cfg, monkeypatch):
    cfg["script"]["max_topic_scans"] = 3
    _wire(monkeypatch, cfg, [f"X{i}" for i in range(10)], set())
    assert list(scriptgen.iter_topics(cfg, {}, [])) == []   # nothing suitable, and it stopped after 3 checks


def test_evergreen_list_is_clean():
    from autoshorts.evergreen import EVERGREEN_TITLES
    assert len(EVERGREEN_TITLES) >= 80 and len(set(EVERGREEN_TITLES)) == len(EVERGREEN_TITLES)
    assert not any(scriptgen.is_blocked(t, config.load(ROOT / "config.yaml")) for t in EVERGREEN_TITLES)


# ---------- v3: mechanical failures must not kill a good topic ----------
import json as _json
from unittest import mock as _mock

from autoshorts import factcheck as _fc


def _octo():
    ctx = (ROOT / "autoshorts" / "samples" / "octopus_context.txt").read_text()
    sc = scriptgen.normalize(_json.loads((ROOT / "autoshorts" / "samples" / "stub_script.json").read_text()))
    return ctx, sc


def _storyish(sc):
    """Same facts, but narration padded with lots of vocabulary that is not in the source (normal for storytelling)."""
    sc = _json.loads(_json.dumps(sc))
    sc["scenes"][0]["narration"] += (" Absolutely remarkable, unbelievable, extraordinary, mysterious, astonishing creature "
                                     "wandering through enormous underwater landscapes, hunting cleverly, silently, brilliantly.")
    return sc


def test_low_vocabulary_overlap_is_accepted_if_audit_finds_nothing(cfg):
    ctx, sc = _octo()
    cfg["_offline"] = False
    cfg["script"]["max_words"] = 200
    cfg["script"]["min_support_ratio"] = 0.95          # force the soft flag
    with _mock.patch.object(_fc, "chat_json", return_value={"unsupported": []}) as m:
        ok, issues = _fc.check(cfg, _storyish(sc), ctx)
    assert ok, issues
    assert m.called                                     # the audit adjudicated


def test_low_overlap_is_flagged_only_when_audit_unavailable(cfg):
    ctx, sc = _octo()
    cfg["script"]["max_words"] = 200
    cfg["script"]["min_support_ratio"] = 0.95
    with _mock.patch.object(_fc, "chat_json", side_effect=RuntimeError("quota")):
        ok, issues = _fc.check(cfg, _storyish(sc), ctx)
    assert not ok and any("key words" in i for i in issues)


def test_audit_still_blocks_real_unsupported_claims(cfg):
    ctx, sc = _octo()
    with _mock.patch.object(_fc, "chat_json", return_value={"unsupported": ["octopuses can fly"]}):
        ok, issues = _fc.check(cfg, sc, ctx)
    assert not ok and any("octopuses can fly" in i for i in issues)


def test_audit_not_called_when_cheap_checks_fail(cfg):
    ctx, sc = _octo()
    sc["scenes"] = sc["scenes"][:2]                     # too short: hard failure
    with _mock.patch.object(_fc, "chat_json") as m:
        ok, _ = _fc.check(cfg, sc, ctx)
    assert not ok and not m.called


def test_82_word_script_is_not_rejected_for_length(cfg):
    """Production log: an 82-word script was rejected (minimum was 85) and burned a rewrite."""
    ctx, sc = _octo()
    words = " ".join(s["narration"] for s in sc["scenes"]).split()
    keep, total = [], 0
    for s_ in sc["scenes"]:
        n = len(s_["narration"].split())
        if total + n <= 82:
            keep.append(s_); total += n
    sc["scenes"] = keep + [dict(keep[0])] * max(0, 5 - len(keep))
    cfg["script"]["min_scenes"] = 1
    with _mock.patch.object(_fc, "chat_json", return_value={"unsupported": []}):
        ok, issues = _fc.check(cfg, sc, ctx)
    assert not any("words" in i for i in issues), issues


def test_mechanical_failures_do_not_consume_editorial_attempts(cfg, monkeypatch):
    seq = iter([(False, ["narration is 82 words"]), (False, ["only 28% of key words"]), (True, []), (True, [])])
    writes = []

    def iter_topics(cfg_, signals, recent, override=None):
        yield {"question": "Why Tardigrade?", "title": "Tardigrade", "url": "u", "context": "ctx"}

    monkeypatch.setattr(scriptgen, "iter_topics", iter_topics)
    monkeypatch.setattr(scriptgen, "write_script",
                        lambda c, t, r, fb=None, attempt=1: writes.append(attempt) or {"title": "T", "scenes": [{"narration": "x"}], "facts": []})
    monkeypatch.setattr(pipeline.factcheck, "check", lambda *a, **k: next(seq))
    monkeypatch.setattr(pipeline.quality, "judge_detail",
                        lambda *a, **k: {"ok": True, "unavailable": False, "score": 8, "cats": {}, "policy_risk": False,
                                         "issues": [], "rewrite": [], "threshold": 7})
    topic, script, j = pipeline._get_script(cfg, "Tardigrade", {}, [])   # a manual override has only ONE topic
    assert j["score"] == 8 and writes == [1, 2, 3]
