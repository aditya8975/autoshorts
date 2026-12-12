"""One run = one video: signals -> topic -> grounded script -> checks -> voice -> render -> QA -> publish."""
from __future__ import annotations

import itertools
import json
import random
import traceback

from . import captions, factcheck, notify, quality, render, scriptgen, state, trends, tts
from .util import ROOT, dget, env, log, now_utc, slugify


class PipelineError(RuntimeError):
    """A real failure (infrastructure, API, render). Counts toward auto-pause."""


class ContentRejected(PipelineError):
    """No script met the quality bar today. Not a malfunction: skip the day, alert, do not count as a failure."""


def pause_reason(cfg: dict, st: dict) -> str | None:
    if cfg.get("paused"):
        return "config.yaml has paused: true"
    if env("AUTOSHORTS_PAUSED") == "1":
        return "AUTOSHORTS_PAUSED=1"
    if (ROOT / "KILL").exists():
        return "KILL file present in repo root"
    maximum = dget(cfg, "limits.max_consecutive_failures", 3)
    if st["failures"] >= maximum:
        return (
            f"auto-paused after {st['failures']} consecutive failures "
            "(run the 'reset' command / workflow input to resume)"
        )
    return None


def _description(cfg: dict, script: dict, topic: dict) -> str:
    tags = " ".join(script["hashtags"])
    disclosure = dget(
        cfg, "youtube.disclosure_line",
        "Narration and visuals are AI-generated."
    )
    return (
        f"{script['description']}\n\n{tags}\n\n"
        f"Source: {topic['url']} (text under CC BY-SA)\n{disclosure}"
    ).strip()


def _make_audio(cfg, script, work, speed_start):
    voices = dget(cfg, "voice.voices", ["af_heart"])
    voice = random.choice(voices)
    maximum_seconds = dget(cfg, "video.max_seconds", 58) - 1.5
    speed = speed_start
    info = tts.synthesize(cfg, script["scenes"], work / "voice.wav", voice, speed)
    if info["total"] > maximum_seconds:
        speed = min(1.3, speed * info["total"] / maximum_seconds * 1.02)
        log.info("voice too long (%.1fs); retry at speed %.2f", info["total"], speed)
        info = tts.synthesize(cfg, script["scenes"], work / "voice.wav", voice, speed)
    info.update(voice=voice, speed=speed)
    return info


def _get_script(cfg: dict, topic_override: str | None, signals: dict, recent: list[dict]):
    """Find a topic + script that passes the fact-check and the editorial judge.

    Strategy (this is what makes an unattended run robust):
      * try several topics, a couple of rewrites each, instead of hammering one weak topic;
      * give up on a topic immediately if the first draft scores very low (the topic is the problem, not the wording);
      * rewrites get the judge's concrete instructions and a higher temperature, so they actually differ;
      * if nothing reaches min_judge_score, accept the best fact-checked script at/above fallback_min_score,
        otherwise skip the day (ContentRejected) rather than publish something poor.
    """
    max_topics = int(dget(cfg, "script.max_topics", 3))
    per_topic = int(dget(cfg, "script.attempts_per_topic", 2))
    abandon = int(dget(cfg, "script.topic_abandon_score", 4))
    extra_retries = int(dget(cfg, "script.extra_mechanical_retries", 3))
    floor = int(dget(cfg, "quality.fallback_min_score", 6))
    best = None  # (score, topic, script, judge)
    tried: list[str] = []

    for t_idx, topic in enumerate(itertools.islice(
            scriptgen.iter_topics(cfg, signals, recent, override=topic_override), max_topics), start=1):
        tried.append(topic["title"])
        log.info("topic %d/%d: %s", t_idx, max_topics, topic["question"])
        feedback: list[str] | None = None
        # Length / grounding failures are mechanical: they get extra retries and do NOT use up an editorial attempt.
        tries, attempt = 0, 0
        while attempt < per_topic and tries < per_topic + extra_retries:
            tries += 1
            cand = scriptgen.write_script(cfg, topic, recent, feedback, attempt=max(1, tries))
            ok, issues = factcheck.check(cfg, cand, topic["context"])
            if not ok:
                feedback = issues
                log.warning("topic %d try %d failed fact/length check: %s", t_idx, tries, issues)
                continue
            attempt += 1
            j = quality.judge_detail(cfg, cand, topic["context"])
            if j["unavailable"]:
                raise PipelineError(j["issues"][0])
            if j["ok"]:
                return topic, cand, j
            if not j["policy_risk"] and (best is None or j["score"] > best[0]):
                best = (j["score"], topic, cand, j)
            feedback = j["issues"] + j["rewrite"]
            log.warning("topic %d attempt %d/%d judged %d/%d: %s", t_idx, attempt, per_topic,
                        j["score"], j["threshold"], feedback)
            if j["policy_risk"]:
                break
            if attempt == 1 and j["score"] <= abandon:
                log.info("first draft scored %d (<= %d): the topic is weak, moving to the next one", j["score"], abandon)
                break

    if best and best[0] >= floor:
        log.warning("no script reached %d; accepting best fact-checked script '%s' scored %d (fallback floor %d)",
                    best[3]["threshold"], best[1]["title"], best[0], floor)
        return best[1], best[2], best[3]
    if not tried:
        raise ContentRejected("no usable topic: every candidate was rejected (biography, summary-style, blocked or unsupported)")
    raise ContentRejected(
        f"tried {len(tried)} topic(s) {tried}; best judge score {best[0] if best else 'n/a'} "
        f"(needs {floor}+ as fallback)")


def _produce(cfg: dict, st: dict, topic_override: str | None, mode: str) -> dict:
    stamp = now_utc().strftime("%Y%m%d-%H%M")
    signals = {} if cfg.get("_offline") else trends.gather(cfg)
    recent = state.recent(st)
    topic, script, judged = _get_script(cfg, topic_override, signals, recent)
    video_id = f"{stamp}-{slugify(topic['title'], 30)}"
    out = ROOT / "out" / video_id
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    log.info("topic: %s (%s)", topic["question"], topic["url"])
    (out / "context.txt").write_text(topic["context"], encoding="utf-8")
    script.pop("_generation_issue", None)
    (out / "script.json").write_text(
        json.dumps(script, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )

    info = _make_audio(cfg, script, work, dget(cfg, "voice.speed", 1.05))
    ass = captions.build_ass(
        cfg, script["scenes"], info["scenes"], work / "captions.ass"
    )
    final = out / "final.mp4"
    render.render(cfg, script, info, ass, work, final, seed_text=video_id)

    qa = quality.evaluate(cfg, script, topic["context"], recent, final, work)
    (out / "quality.json").write_text(
        json.dumps(qa, indent=2), encoding="utf-8"
    )
    if not qa["ok"]:
        raise PipelineError("quality gate failed: " + "; ".join(qa["issues"]))

    record = {
        "id": video_id,
        "ts": now_utc().isoformat(timespec="seconds"),
        "ts_epoch": now_utc().timestamp(),
        "topic_title": topic["title"],
        "judge_score": judged["score"],
        "title": script["title"],
        "narration": " ".join(scene["narration"] for scene in script["scenes"]),
        "voice": info["voice"],
        "metrics": qa["metrics"],
        "status": "dry",
    }
    description = _description(cfg, script, topic)

    if mode == "dry":
        log.info("mode=dry: not publishing. Video at %s", final)
        return record

    errors = []
    if dget(cfg, "publish.youtube", True):
        try:
            from . import publish_youtube
            privacy = "public" if mode == "public" else "private"
            record["youtube_id"] = publish_youtube.upload(
                cfg, final, script["title"], description,
                script["hashtags"], privacy
            )
            record["status"] = "published" if mode == "public" else "private"
        except Exception as exc:
            errors.append(f"youtube: {exc}")

    if dget(cfg, "publish.instagram", False):
        if mode != "public":
            log.info("instagram skipped: it only supports public posts (mode=%s)", mode)
        else:
            try:
                from . import hosting, publish_instagram
                url = hosting.host(cfg, final, video_id)
                caption = (
                    f"{script['hook']}\n\n"
                    f"{' '.join(script['hashtags'][:10])}\n\n"
                    "AI-generated narration and visuals."
                )
                record["instagram_id"] = publish_instagram.publish_reel(url, caption)
                record["status"] = "published"
            except Exception as exc:
                errors.append(f"instagram: {exc}")

    if errors:
        record["errors"] = errors
        if record["status"] == "dry":
            raise PipelineError("nothing was published: " + " | ".join(errors))
        record["status"] = "partial"
        notify.send(
            f"⚠️ autoshorts partial publish for '{script['title']}': "
            + " | ".join(errors)
        )
    return record


def run(
    cfg: dict,
    offline: bool = False,
    topic: str | None = None,
    mode: str | None = None,
    force: bool = False,
) -> int:
    from . import __version__
    log.info("autoshorts version %s", __version__)
    cfg["_offline"] = offline
    mode = (
        mode or env("AUTOSHORTS_MODE") or dget(cfg, "publish.mode", "dry")
    ).lower()
    if offline:
        mode = "dry"
    if mode not in ("dry", "private", "public"):
        raise SystemExit(f"invalid publish mode {mode!r}")

    current_state = state.load()
    reason = pause_reason(cfg, current_state)
    if reason and not force:
        log.warning("paused: %s", reason)
        notify.send(f"⏸ autoshorts paused: {reason}")
        return 0

    gap_hours = dget(cfg, "limits.min_hours_between_runs", 18)
    last_run_epoch = (
        current_state["videos"][-1]["ts_epoch"]
        if current_state["videos"] else 0
    )
    if (
        not force and not offline
        and now_utc().timestamp() - last_run_epoch < gap_hours * 3600
    ):
        log.info("skipping: last video was less than %sh ago", gap_hours)
        return 0
    if (
        not force and not offline
        and state.published_last_24h(current_state)
        >= dget(cfg, "limits.max_per_24h", 2)
    ):
        log.info("skipping: daily publish cap reached")
        return 0

    current_state["last_run"] = now_utc().isoformat(timespec="seconds")
    try:
        record = _produce(cfg, current_state, topic, mode)
        current_state["videos"].append(record)
        current_state["videos"] = current_state["videos"][-200:]
        current_state["failures"] = 0
        current_state["skips"] = 0
        current_state["last_success"] = record["ts"]
        notify.send(
            f"✅ autoshorts [{record['status']}] {record['title']} "
            f"yt={record.get('youtube_id', '-')} "
            f"ig={record.get('instagram_id', '-')}"
        )
        return 0
    except ContentRejected as exc:
        current_state["skips"] = current_state.get("skips", 0) + 1
        log.warning("no video today (quality bar not met): %s", exc)
        message = (f"⏭ autoshorts skipped today: no script met the quality bar "
                   f"({current_state['skips']} skip(s) in a row). {str(exc)[:450]}")
        if current_state["skips"] >= dget(cfg, "limits.max_consecutive_skips", 4):
            message += "\n⚠️ Many skips in a row: widen channel.niche or lower quality.min_judge_score."
        notify.send(message)
        print(f"::warning title=autoshorts: NO VIDEO TODAY::{str(exc)[:400]}", flush=True)
        return 0
    except Exception as exc:
        current_state["failures"] += 1
        log.error("run failed: %s\n%s", exc, traceback.format_exc())
        message = (
            f"❌ autoshorts run failed ({current_state['failures']} in a row): "
            f"{str(exc)[:600]}"
        )
        if current_state["failures"] >= dget(
            cfg, "limits.max_consecutive_failures", 3
        ):
            message += "\n⏸ Auto-paused. Fix the cause, then run the workflow with reset=true."
        notify.send(message)
        return 1
    finally:
        if not offline:
            state.save(current_state)
