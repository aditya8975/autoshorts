"""Deterministic source-grounding checks plus an optional LLM claim audit."""
from __future__ import annotations

import re

from .llm import chat_json
from .util import dget, log


def _norm(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9%.\s'-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _bigrams(text: str) -> set[tuple[str, str]]:
    tokens = _norm(text).split()
    return set(zip(tokens, tokens[1:]))


def _numbers(text: str) -> set[str]:
    return {
        match.replace(",", "").rstrip(".")
        for match in re.findall(r"\d[\d,]*\.?\d*", text)
    }


def _evidence_coverage(evidence: str, context_bigrams: set[tuple[str, str]]) -> float:
    evidence_bigrams = _bigrams(evidence)
    if not evidence_bigrams:
        return 0.0
    return len(evidence_bigrams & context_bigrams) / len(evidence_bigrams)


def check(cfg: dict, script: dict, context: str) -> tuple[bool, list[str]]:
    issues: list[str] = []
    settings = cfg.get("script", {})
    lo = settings.get("min_words", 85)
    hi = settings.get("max_words", 140)
    scenes = script.get("scenes") or []
    narration = " ".join(
        str(scene.get("narration", "")) for scene in scenes
    )
    words = len(narration.split())

    if not script.get("title"):
        issues.append("missing title")
    if len(scenes) < settings.get("min_scenes", 5):
        issues.append(
            f"only {len(scenes)} scenes; need at least {settings.get('min_scenes', 5)}"
        )
    if script.get("_generation_issue"):
        issues.append(str(script["_generation_issue"]))   # already says how many words to add/remove
    elif not lo <= words <= hi:
        issues.append(f"narration is {words} words; must be {lo}-{hi}")

    # Every evidence quote must be present in the source and support a non-empty claim.
    context_bigrams = _bigrams(context)
    verified = 0
    facts = script.get("facts") or []
    for index, fact in enumerate(facts, start=1):
        claim = str(fact.get("claim") or "").strip()
        evidence = str(fact.get("evidence") or "").strip()
        if not claim:
            issues.append(f"fact {index} has no claim")
            continue
        if not evidence:
            issues.append(f"fact {index} has no evidence")
            continue
        coverage = _evidence_coverage(evidence, context_bigrams)
        if coverage >= 0.85:
            verified += 1
        else:
            issues.append(
                f"fact {index} evidence not found in source ({coverage:.0%} overlap): "
                f"{evidence[:90]!r}"
            )

    required_facts = settings.get("min_verified_facts", 3)
    if verified < required_facts:
        issues.append(f"only {verified} verified facts; need {required_facts}")

    # Reject unsupported numerical details; small conversational numbers are allowed.
    context_numbers = _numbers(context)
    for number in sorted(_numbers(narration)):
        try:
            small_number = float(number) <= 10
        except ValueError:
            small_number = False
        if number not in context_numbers and not small_number:
            issues.append(f"number {number!r} in narration is not in the source text")

    # Vocabulary overlap is only a rough SIGNAL: good storytelling uses words the article does not.
    # Compare 5-letter stems (survive/survives/survival) and let the LLM audit decide whether it matters.
    soft_flag = None
    context_stems = {w[:5] for w in _norm(context).split() if len(w) >= 5}
    long_words = [word for word in _norm(narration).split() if len(word) >= 6]
    if long_words:
        support_ratio = sum(word[:5] in context_stems for word in long_words) / len(long_words)
        threshold = dget(cfg, "script.min_support_ratio", 0.25)
        if support_ratio < threshold:
            soft_flag = (f"only {support_ratio:.0%} of key words appear in the source; "
                         "narration may be unsupported")

    if issues:  # hard problems already found: no point paying for an LLM audit
        return False, issues

    # LLM audits both spoken narration and whether each claim follows from its evidence.
    audit_ran = False
    if settings.get("llm_audit", True):
        try:
            system = (
                "You are a strict factuality auditor. Compare the narration and each "
                "claim/evidence pair with the supplied source. Flag only material factual "
                "claims that are not supported. An evidence quote appearing in the source "
                "does not automatically prove that the associated claim follows from it. "
                "Do not flag harmless wording or ordinary transitions. Return JSON: "
                '{"unsupported":["short exact claim or issue"]}.'
            )
            audit_input = (
                f"SOURCE:\n{context[:6500]}\n\n"
                f"NARRATION:\n{narration}\n\n"
                f"CLAIM/EVIDENCE PAIRS:\n{facts}"
            )
            result = chat_json(
                cfg, "support", system, audit_input, temperature=0.0
            )
            audit_ran = True
            for claim in (result.get("unsupported") or [])[:6]:
                issues.append(f"unsupported claim: {claim}")
        except Exception as exc:
            # The audit is unavailable: fall back to the cheap vocabulary signal below.
            log.warning("LLM audit skipped: %s", exc)

    if soft_flag:
        if audit_ran and not issues:
            log.info("vocabulary overlap is low but the LLM audit found nothing unsupported: accepting")
        elif not audit_ran:
            issues.append(soft_flag)

    return not issues, issues
