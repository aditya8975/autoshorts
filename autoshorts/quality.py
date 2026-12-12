"""Automatic quality gate. Replaces the human reviewer: if anything here fails, nothing is published."""
from __future__ import annotations

import difflib
import json
import pathlib
import re

from PIL import Image, ImageStat

from .llm import chat_json
from .util import dget, log, run


def probe(path: pathlib.Path) -> dict:
    p = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    return json.loads(p.stdout)


def video_checks(cfg: dict, path: pathlib.Path, work: pathlib.Path) -> tuple[list[str], dict]:
    issues, m = [], {}
    info = probe(path)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    dur = float(info["format"]["duration"])
    m.update(duration=round(dur, 2), size_mb=round(int(info["format"]["size"]) / 1e6, 2))
    lo, hi = dget(cfg, "video.min_seconds", 25), dget(cfg, "video.max_seconds", 58)
    if not v or (v["width"], v["height"]) != (1080, 1920):
        issues.append(f"bad resolution {v and (v['width'], v['height'])}")
    if not a:
        issues.append("no audio stream")
    if not lo <= dur <= hi:
        issues.append(f"duration {dur:.1f}s outside {lo}-{hi}s")
    if m["size_mb"] > 250:
        issues.append("file too large")

    # loudness + silence
    p = run(["ffmpeg", "-i", path, "-af", "volumedetect,silencedetect=n=-45dB:d=2.0", "-vn", "-f", "null", "-"], check=False)
    err = p.stderr
    mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", err)
    peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", err)
    if mean:
        m["mean_volume"] = float(mean.group(1))
        if not -30 <= m["mean_volume"] <= -9:
            issues.append(f"mean volume {m['mean_volume']} dB out of range")
    if peak and float(peak.group(1)) > -0.1:
        issues.append("audio clipping")
    if err.count("silence_start") > 0:
        issues.append("silence longer than 2s inside the video")

    # frames must not be blank
    for frac in (0.25, 0.6):
        frame = work / f"qa_{int(frac * 100)}.jpg"
        run(["ffmpeg", "-y", "-ss", f"{dur * frac:.2f}", "-i", path, "-frames:v", "1", frame])
        sd = sum(ImageStat.Stat(Image.open(frame).convert("L")).stddev)
        if sd < 12:
            issues.append(f"frame at {int(frac * 100)}% looks blank")
    return issues, m


def metadata_checks(cfg: dict, script: dict, recent: list[dict]) -> list[str]:
    issues = []
    if len(script["title"]) > 100:
        issues.append("title too long")
    narration = " ".join(s["narration"] for s in script["scenes"])
    thr = dget(cfg, "quality.max_similarity", 0.55)
    for v in recent[-30:]:
        prev = v.get("narration", "")
        if prev and difflib.SequenceMatcher(None, narration.lower(), prev.lower()).ratio() > thr:
            issues.append(f"narration too similar to earlier video '{v.get('title', '')}'")
            break
        if v.get("title") and difflib.SequenceMatcher(None, script["title"].lower(), v["title"].lower()).ratio() > 0.8:
            issues.append("title too similar to an earlier video")
            break
    return issues



def judge_detail(cfg: dict, script: dict, context: str) -> dict:
    """Editorial review. Returns a dict; the overall score is computed here from the four category scores
    (LLMs are unreliable at averaging), and low scores always come with actionable rewrite instructions."""
    narration = "\n".join(s["narration"] for s in script["scenes"])
    niche = dget(cfg, "channel.niche", "science, nature, space and history of technology")
    system = """
You are a professional YouTube Shorts script editor.

Evaluate the quality of the actual narration, not whether the topic
is famous or whether the facts are widely known.

Score the script using these four categories:

1. Hook (1-10)
   9-10: Immediately creates strong curiosity.
   7-8: Interesting opening that encourages viewers to continue.
   5-6: Understandable but ordinary opening.
   1-4: Slow, weak or generic opening.

2. Clarity (1-10)
   9-10: Clear, concise and easy to understand when spoken.
   7-8: Clear with minor complexity.
   5-6: Some awkward or confusing phrasing.
   1-4: Difficult to follow.

3. Storytelling (1-10)
   9-10: Strong progression and satisfying payoff.
   7-8: Logical progression and clear conclusion.
   5-6: Mostly informational, limited storytelling.
   1-4: Disconnected facts or generic summary.

4. Originality of presentation (1-10)
   9-10: Distinctive and memorable explanation.
   7-8: Engaging framing or fresh presentation.
   5-6: Familiar but useful presentation.
   1-4: Generic or repetitive presentation.

IMPORTANT:
- Do not penalize a script just because its subject is famous.
- Do not demand completely new historical or scientific discoveries.
- Judge originality of presentation, not originality of facts.
- A surprising statement can be a good hook; it need not be a question.
- Do not demand sensationalism or invented drama.
- Do not classify ordinary science, nature, space, history or
  technology education as policy risk.
- Check claims against the supplied source context.
- Only flag genuine policy risks or substantial unsupported claims.
- Do not invent issues that are not present in the script.

Policy risks include genuinely problematic medical advice,
political persuasion, hateful content, adult content, or
sensationalized treatment of tragedy.

Calculate the overall score as the average of the four category
scores, rounded to the nearest integer.

Return only valid JSON in this format:
{
  "score": 8,
  "hook_score": 8,
  "clarity_score": 9,
  "storytelling_score": 7,
  "originality_score": 8,
  "policy_risk": false,
  "issues": ["specific problems; REQUIRED whenever any category is below 7"],
  "rewrite_instructions": ["2-3 concrete changes, e.g. which surprising fact from the source should become the hook, which scenes to merge or reorder, what the payoff should be"]
}
"""

    prompt = f"""
CHANNEL NICHE:
{niche}

VIDEO TITLE:
{script['title']}

SOURCE CONTEXT:
{context[:7000]}

SCRIPT NARRATION:
{narration}

Evaluate the script using the scoring rubric.
Return only the requested JSON.
"""
    threshold = int(dget(cfg, "quality.min_judge_score", 7))
    try:
        r = chat_json(cfg, "judge", system, prompt, temperature=0.0)
    except Exception as exc:  # noqa: BLE001
        log.error("quality judge failed: %s", exc)
        return {"ok": False, "unavailable": True, "score": 0, "cats": {}, "policy_risk": False,
                "issues": [f"quality judge unavailable: {exc}"], "rewrite": [], "threshold": threshold}

    cats = {k: r.get(f"{k}_score") for k in ("hook", "clarity", "storytelling", "originality")}
    nums = [float(v) for v in cats.values() if isinstance(v, (int, float))]
    score = int(sum(nums) / len(nums) + 0.5) if len(nums) == 4 else int(r.get("score", 0) or 0)
    issues = [str(x).strip() for x in (r.get("issues") or []) if str(x).strip()]
    rewrite = [str(x).strip() for x in (r.get("rewrite_instructions") or []) if str(x).strip()]
    policy = bool(r.get("policy_risk"))
    log.info("editorial score=%s | hook=%s | clarity=%s | storytelling=%s | originality=%s",
             score, cats["hook"], cats["clarity"], cats["storytelling"], cats["originality"])

    if score < threshold and not issues and not rewrite:
        # never hand the writer an empty complaint
        valid = {k: v for k, v in cats.items() if isinstance(v, (int, float))}
        worst = min(valid, key=valid.get) if valid else "hook"
        rewrite = [f"Weakest category is {worst} ({valid.get(worst, '?')}/10). Rebuild the script around the single "
                   "most surprising fact in the source as the hook, as one continuous story with a payoff in the last scene."]
    return {"ok": score >= threshold and not policy, "unavailable": False, "score": score, "cats": cats,
            "policy_risk": policy, "issues": issues, "rewrite": rewrite, "threshold": threshold}


def judge(cfg: dict, script: dict, context: str) -> list[str]:
    """Compatibility wrapper: list of blocking problems (empty = accepted)."""
    d = judge_detail(cfg, script, context)
    out = []
    if d["unavailable"]:
        return d["issues"]
    if d["policy_risk"]:
        out.append("judge flagged policy risk: " + "; ".join(d["issues"][:3]))
    if d["score"] < d["threshold"]:
        out.append(f"judge score {d['score']} below threshold {d['threshold']}: " + "; ".join((d["issues"] + d["rewrite"])[:4]))
    return out


def evaluate(cfg: dict, script: dict, context: str, recent: list[dict], video: pathlib.Path, work: pathlib.Path) -> dict:
    issues, metrics = video_checks(cfg, video, work)
    issues += metadata_checks(cfg, script, recent)
    log.info("quality metrics %s issues=%s", metrics, issues)
    return {"ok": not issues, "issues": issues, "metrics": metrics}
