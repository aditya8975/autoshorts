"""Topic selection and source-grounded Shorts script generation."""
from __future__ import annotations

import difflib
import random
import re

from . import wiki
from .llm import chat_json
from .util import ROOT, dget, log


FORMATS = [
    "surprising discovery: reveal an unexpected fact explicitly supported by the article",
    "mystery explained: introduce a documented question and explain its answer",
    "three surprising facts: build toward the most interesting source-supported fact",
    "common misconception: correct it only when the article explicitly supports the correction",
    "unexpected connection: explain a connection explicitly described in the article",
    "origin story: explain how the subject began using documented details",
]

TONES = [
    "curious and warm",
    "dry and witty",
    "calm documentary",
    "energetic and playful",
]

DEFAULT_BLOCKED = [
    r"\bcancer\b", r"\bdisease\b", r"\bdiagnos", r"\bsymptom",
    r"\bvaccin", r"\bdrug\b", r"\bsuicid", r"\bdeath of\b",
    r"\bkilled\b", r"\bmurder", r"\bshooting\b", r"\bterror",
    r"\bwar\b", r"\bgenocide", r"\belection", r"\bpresident\b",
    r"\bprime minister\b", r"\bparty\b", r"\bpolitic",
    r"\binvest", r"\bstock\b", r"\bcrypto", r"\bbitcoin\b",
    r"\bporn", r"\bsex\b", r"\bnazi\b", r"\babuse\b",
]


def is_blocked(text: str, cfg: dict) -> bool:
    pats = DEFAULT_BLOCKED + [
        re.escape(w) for w in dget(cfg, "channel.blocked_keywords", [])
    ]
    return any(re.search(p, text, flags=re.I) for p in pats)


def _similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


_MONTHS = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_BIO_RE = re.compile(
    r"\((?:[^)]*\bborn\b[^)]*\d{4}[^)]*"
    r"|[^)]*" + _MONTHS + r"[^)]*\d{4}\s*[\u2013\u2014-]\s*[^)]*\d{4}[^)]*"
    r"|\s*\d{4}\s*[\u2013\u2014-]\s*\d{4}\s*)\)",
    re.I,
)
_SUMMARY_Q = re.compile(
    r"\b(historical origins?|key (?:documented )?facts|associated with|overview of|history of|"
    r"what makes .{0,60} interesting|life and (?:work|career)|techniques, and|who (?:was|is))\b",
    re.I,
)


def is_biography(text: str) -> bool:
    """Wikipedia biographies open with '(born ...)' or '(Month D, YYYY - Month D, YYYY)'."""
    return bool(_BIO_RE.search(text[:400]))


def looks_like_summary_question(question: str) -> bool:
    """Encyclopedia-style questions ('What are the origins, techniques and subjects...') make list-like scripts."""
    q = question.strip().lower()
    return bool(_SUMMARY_Q.search(q)) or q.startswith(("what are the", "what is the history"))


def _topic_relevance(cfg: dict, question: str, title: str, context: str) -> tuple[bool, str]:
    """Ask the configured LLM whether this one article can answer the proposed question."""
    system = (
        "You are a strict source editor. Decide whether the supplied article directly "
        "answers the proposed video question. Do not use outside knowledge. "
        "A shared keyword is not enough. Reject the pairing if the question asks about "
        "a specific device, process, event, or application that the article does not explain. "
        "The article must support at least three distinct factual points useful for answering "
        "the question. Return JSON only: "
        '{"supported":true_or_false,"reason":"brief reason","usable_facts":["fact 1","fact 2","fact 3"]}.'
    )
    user = (
        f"QUESTION: {question}\n"
        f"WIKIPEDIA ARTICLE TITLE: {title}\n"
        f"ARTICLE EXTRACT:\n{context[:6500]}"
    )
    result = chat_json(cfg, "support", system, user, temperature=0.0)
    supported = result.get("supported") is True
    facts = result.get("usable_facts") or []
    reason = str(result.get("reason") or "article did not pass source relevance check")
    if supported and len([x for x in facts if str(x).strip()]) < 3:
        return False, "fewer than three distinct usable facts were identified"
    return supported, reason


def pick_topic(cfg: dict, signals: dict[str, list[str]], recent: list[dict], override: str | None = None) -> dict:
    """First acceptable topic (kept for backwards compatibility and tests)."""
    try:
        return next(iter_topics(cfg, signals, recent, override))
    except StopIteration:
        raise RuntimeError("no candidate had a sufficiently relevant Wikipedia source") from None


def _derive_question(cfg: dict, title: str, context: str) -> tuple[bool, str, str]:
    """ARTICLE FIRST: read the article, then write the question it can really answer.
    (Inventing a question first and hunting for an article caused almost every candidate to be rejected as a mismatch.)"""
    system = (
        "You are an editor for a popular-science YouTube Shorts channel. Read the Wikipedia article extract and decide "
        "whether it can carry a 35-second story. If yes, write the single most surprising, specific curiosity question "
        "that THE EXTRACT ITSELF fully answers with at least three distinct facts stated in the text. Shapes: 'Why does X ...', "
        "'How can X ...', 'What happens when X ...', 'Why is X so unusually Y'. The question must not mention anything "
        "that is not in the extract. Set suitable=false if the article is a list, about a person, an abstract concept, "
        "too short, or has no surprising concrete details. "
        'Return JSON: {"suitable":true_or_false,"question":"...","reason":"brief"}.'
    )
    user = f"ARTICLE TITLE: {title}\nARTICLE EXTRACT:\n{context[:6500]}"
    r = chat_json(cfg, "question", system, user, temperature=0.3)
    q = str(r.get("question") or "").strip()
    ok = r.get("suitable") is True and len(q) >= 15
    return ok, q, str(r.get("reason") or "")


def _evergreen_titles(cfg: dict) -> list[str]:
    from .evergreen import EVERGREEN_TITLES
    from .util import now_utc

    titles = list(dget(cfg, "channel.evergreen_titles", []) or []) + EVERGREEN_TITLES
    random.Random(now_utc().strftime("%Y%m%d")).shuffle(titles)  # different order each day, stable within a day
    return titles


def iter_topics(
    cfg: dict,
    signals: dict[str, list[str]],
    recent: list[dict],
    override: str | None = None,
):
    """Yield acceptable topics best-first (lazy: each candidate checked costs one LLM call).

    Order: 1) LLM-proposed ARTICLES inspired by live signals  2) evergreen article list (always available).
    For every article the question is written FROM the article text, so question and source always match."""
    context_chars = dget(cfg, "script.context_chars", 7000)
    offline = bool(cfg.get("_offline"))

    if override:
        got = wiki.fetch_extract(override, context_chars)
        if not got:
            raise RuntimeError(f"override topic {override!r} has no usable Wikipedia page")
        ok, q, reason = _derive_question(cfg, got["title"], got["text"])
        question = q if (ok and q) else f"What is the most surprising thing about {got['title']}?"
        yield {"question": question, "title": got["title"], "url": got["url"], "context": got["text"]}
        return

    niche = dget(cfg, "channel.niche", "science and nature curiosities")
    sig_txt = "\n".join(f"[{k}] " + "; ".join(v[:25]) for k, v in signals.items()) or "(no live signals available)"
    seen = [v.get("topic_title", "") for v in recent if v.get("topic_title")]
    scans_left = int(dget(cfg, "script.max_topic_scans", 12))
    yielded: set[str] = set()

    def consider(title: str, hint: str, source: str):
        nonlocal scans_left
        title, hint = title.strip(), (hint or "").strip()
        if not title:
            return None
        if is_blocked(title + " " + hint, cfg):
            log.info("topic rejected [%s]: %s | blocked keyword", source, title)
            return None
        if any(_similar(title, old) > 0.85 for old in seen) or title in yielded:
            log.info("topic rejected [%s]: %s | already covered", source, title)
            return None
        if scans_left <= 0:
            return None
        try:
            got = _offline_extract() if offline else wiki.fetch_extract(title, context_chars)
        except Exception as exc:  # noqa: BLE001
            log.warning("wikipedia fetch failed for %s: %s", title, exc)
            return None
        if not got:
            log.info("topic rejected [%s]: %s | no usable Wikipedia article", source, title)
            return None
        if any(_similar(got["title"], old) > 0.85 for old in seen):
            log.info("topic rejected [%s]: %s | already covered", source, got["title"])
            return None
        if is_blocked(got["text"][:1500], cfg):
            log.info("topic rejected [%s]: %s | blocked keyword in article", source, got["title"])
            return None
        if not dget(cfg, "channel.allow_biographies", False) and is_biography(got["text"]):
            log.info("topic rejected [%s]: %s | biography article", source, got["title"])
            return None
        scans_left -= 1
        try:
            ok, question, reason = _derive_question(cfg, got["title"], got["text"])
        except Exception as exc:  # noqa: BLE001
            log.warning("question derivation failed for %s: %s", title, exc)
            return None
        if not ok or looks_like_summary_question(question):
            log.info("topic rejected [%s]: %s | %s", source, got["title"], reason or "no good question in article")
            return None
        log.info("topic accepted [%s]: %s -> %s", source, got["title"], question)
        yielded.add(title)
        return {"question": question, "title": got["title"], "url": got["url"], "context": got["text"]}

    # 1) live-signal ideas: the model proposes ARTICLES (its question is only a hint)
    candidates: list[dict] = []
    system = (
        "You are the editor of a popular science and curiosity YouTube Shorts channel.\n"
        "Pick the ARTICLE first. Each candidate is an exact English Wikipedia article title about a specific THING, ANIMAL, "
        "PHENOMENON, PLACE, OBJECT, INVENTION or EVENT that has surprising, concrete, well-documented details. "
        "Never a person, never a list, never a brand-new product, rumour, news event or specialist maths/physics jargon.\n"
        "Use the live signals only as loose inspiration for a CLASSIC, richly documented article in the same area "
        "(for example, a trending drone story -> 'Drone', a trending space story -> the planet or probe involved). "
        "Do not pick the narrow trending item itself.\n"
        "Prefer nature, animals, space, inventions, discoveries and technology.\n"
        "'angle' is a short hint of the surprising thing; the article will be read and the real question written from it.\n"
        'Return JSON {"candidates":[{"wikipedia_title":"exact title","angle":"hint"}]} with 15 candidates, best first.'
    )
    user = f"CHANNEL NICHE: {niche}\nLIVE SIGNALS:\n{sig_txt}\n\nALREADY COVERED (avoid): {seen[-30:]}"
    try:
        data = chat_json(cfg, "topics", system, user, temperature=0.6)
        candidates = data.get("candidates") or []
    except Exception as exc:  # noqa: BLE001
        log.warning("topic LLM unavailable (%s); falling back to the evergreen list", exc)

    for c in candidates:
        t = consider(str(c.get("wikipedia_title") or ""), str(c.get("angle") or c.get("question") or ""), "signals")
        if t:
            yield t

    # 2) evergreen articles: guarantees a topic even when trend ideas are all unusable
    if dget(cfg, "channel.use_evergreen_fallback", True) and not offline:
        for title in _evergreen_titles(cfg):
            t = consider(title, "", "evergreen")
            if t:
                yield t


def _offline_extract() -> dict:
    path = ROOT / "autoshorts" / "samples" / "octopus_context.txt"
    return {
        "title": "Octopus",
        "url": "https://en.wikipedia.org/wiki/Octopus",
        "text": path.read_text(encoding="utf-8"),
    }


def _word_count(script: dict) -> int:
    narration = " ".join(
        str(scene.get("narration", ""))
        for scene in (script.get("scenes") or [])
    )
    return len(narration.split())


def write_script(
    cfg: dict,
    topic: dict,
    recent: list[dict],
    feedback: list[str] | None = None,
    attempt: int = 1,
) -> dict:
    settings = cfg.get("script", {})
    lo = int(settings.get("min_words", 85))
    hi = int(settings.get("max_words", 140))
    nmin = int(settings.get("min_scenes", 6))
    nmax = int(settings.get("max_scenes", 6))
    # LLMs systematically undershoot word targets, so aim well above the minimum
    target = min(hi - 10, max(lo + 30, 115))
    target = min(hi, max(lo, target))

    fmt = random.choice(FORMATS)
    tone = random.choice(TONES)
    previous_titles = [v.get("title", "") for v in recent[-15:]]

    system = (
        "You are an excellent YouTube Shorts documentary writer. Write accurate, "
        "engaging narration for a general audience.\n\n"
        "SOURCE RULES:\n"
        "1. Use only facts explicitly supported by CONTEXT.\n"
        "2. Never add outside knowledge, invented explanations, dates, numbers, or causes.\n"
        "3. Each factual claim must be supported by an exact sentence from CONTEXT.\n"
        "4. Evidence must be copied verbatim from CONTEXT, not paraphrased.\n"
        "5. If the source cannot support the requested length, say so in the JSON with "
        "an empty scenes array; never pad with invented claims.\n\n"
        "STORY RULES (these decide whether the video is any good):\n"
        "1. Do NOT summarise the article or walk through it in order. First pick the ONE most surprising, "
        "specific fact in CONTEXT. That fact is the hook.\n"
        "2. The first sentence must contain a concrete detail (a number, an object, a contradiction). Never open "
        "with 'X was a ...', a name plus occupation, a definition, or 'Have you ever wondered'.\n"
        "3. Open a question in scene 1 that the viewer needs answered. Each later scene answers part of it with a "
        "new supported detail, and the last scene delivers the payoff or twist that was promised.\n"
        "4. Explain naturally to an intelligent 15-year-old. No repeated points, filler or textbook phrasing.\n"
        "5. Keep it ONE continuous story, not a list of separate facts. Use connectors such as 'but', 'so', "
        "'which means', 'and that is why'.\n\n"
        f"LENGTH: Aim for {target} narration words; absolute range {lo}-{hi}.\n"
        f"SCENES: Write {nmin}-{nmax} scenes, preferably {nmax} scenes.\n"
        "Count only narration words. Aim for roughly 17-20 narration words per scene "
        "when using six scenes. Do not count title, hook, on-screen text, or description.\n\n"
        "Return valid JSON with this structure:\n"
        '{"title":"...","hook":"...","scenes":['
        '{"narration":"...","on_screen":"2-6 words","visual":"2-3 word visual query"}'
        '],"description":"...","hashtags":["#science"],'
        '"facts":[{"claim":"one precise factual claim",'
        '"evidence":"EXACT complete sentence copied from CONTEXT"}]}'
    )

    user = (
        f"TOPIC QUESTION: {topic['question']}\n"
        f"WIKIPEDIA ARTICLE: {topic['title']}\n"
        f"FORMAT: {fmt}\nTONE: {tone}\n"
        f"AVOID TITLES SIMILAR TO: {previous_titles}\n\n"
        f"Write a complete {target}-word narration in {nmax} scenes if possible. "
        f"Never go below {lo} or above {hi} words. Include at least "
        f"{settings.get('min_verified_facts', 3)} distinct factual claims. "
        "Every claim must have its own exact supporting sentence from the source. "
        "Do not use a claim unless its evidence really supports it.\n\n"
        f"CONTEXT (Wikipedia: {topic['title']}):\n{topic['context']}"
    )

    if feedback:
        user += (
            "\n\nPREVIOUS ATTEMPT WAS REJECTED. Fix every item below. "
            "Do not merely rephrase the same failed script.\n"
            + "\n".join(f"- {item}" for item in feedback)
            + f"\nThe narration must contain {lo}-{hi} words, targeting {target}. "
            "Count narration words before returning JSON."
        )

    raw = chat_json(cfg, "script", system, user, temperature=min(0.9, 0.45 + 0.15 * (attempt - 1)))
    normalized = normalize(raw, nmax)
    words = _word_count(normalized)
    if normalized["scenes"] and not lo <= words <= hi:
        missing = max(0, lo - words)
        excess = max(0, words - hi)
        log.warning(
            "generated narration has %d words (required %d-%d)",
            words, lo, hi
        )
        normalized["_generation_issue"] = (
            f"narration is {words} words; required {lo}-{hi}; "
            f"add approximately {missing} supported words and target {target}"
            if missing else
            f"narration is {words} words; required {lo}-{hi}; remove approximately {excess} words"
        )
    return normalized


def normalize(sc: dict, nmax: int = 8) -> dict:
    scenes = []
    for item in (sc.get("scenes") or [])[:nmax]:
        narration = re.sub(
            r"\s+", " ", str(item.get("narration", ""))
        ).strip()
        if narration:
            scenes.append({
                "narration": narration,
                "on_screen": str(item.get("on_screen", "")).strip()[:60],
                "visual": str(item.get("visual", "")).strip()[:60],
            })

    hashtags = [
        "#" + str(tag).lstrip("#").replace(" ", "")
        for tag in (sc.get("hashtags") or [])
        if str(tag).strip()
    ]
    return {
        "title": str(sc.get("title", "")).strip()[:95],
        "hook": str(sc.get("hook", "")).strip(),
        "scenes": scenes,
        "description": str(sc.get("description", "")).strip(),
        "hashtags": hashtags[:8],
        "facts": [
            fact for fact in (sc.get("facts") or [])
            if isinstance(fact, dict) and fact.get("evidence")
        ],
    }
