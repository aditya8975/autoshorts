"""LLM access with a provider fallback chain (free tiers change often, so never rely on one).

Providers are tried in the order given in config.yaml `llm.providers`.
Models live in config.yaml so you can swap them without touching code.
"""
from __future__ import annotations

import json
import pathlib
import re
import time

import requests

from .util import ROOT, dget, env, log


class LLMError(RuntimeError):
    pass


# ---------- JSON helpers ----------
def extract_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        i, j = t.find("{"), t.rfind("}")
        if i != -1 and j > i:
            return json.loads(t[i : j + 1])
        raise


# ---------- providers: each returns raw text ----------
def _post(url, headers, payload, timeout=120):
    r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code in (429, 500, 502, 503, 504):
        time.sleep(3)
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
    if r.status_code >= 400:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def _gemini(cfg, system, user, temp):
    key = env("GEMINI_API_KEY")
    if not key:
        raise LLMError("GEMINI_API_KEY not set")
    model = dget(cfg, "llm.models.gemini", "gemini-2.5-flash")
    data = _post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {"x-goog-api-key": key, "Content-Type": "application/json"},
        {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": temp, "responseMimeType": "application/json"},
        },
    )
    return data["candidates"][0]["content"]["parts"][0]["text"]


def _openai_compat(base, key_env, model_path, cfg, system, user, temp, json_mode=True, extra_headers=None):
    key = env(key_env)
    if not key:
        raise LLMError(f"{key_env} not set")
    model = dget(cfg, model_path)
    if not model:
        raise LLMError(f"{model_path} not configured")
    payload = {
        "model": model,
        "temperature": temp,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **(extra_headers or {})}
    data = _post(f"{base}/chat/completions", headers, payload)
    return data["choices"][0]["message"]["content"]


def _groq(cfg, s, u, t):
    return _openai_compat("https://api.groq.com/openai/v1", "GROQ_API_KEY", "llm.models.groq", cfg, s, u, t)


def _openrouter(cfg, s, u, t):
    return _openai_compat("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", "llm.models.openrouter",
                          cfg, s, u, t, json_mode=False)


def _ollama(cfg, system, user, temp):
    host = env("OLLAMA_HOST", "http://localhost:11434")
    model = dget(cfg, "llm.models.ollama", "llama3.1:8b")
    data = _post(f"{host}/api/chat", {}, {
        "model": model, "stream": False, "format": "json", "options": {"temperature": temp},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }, timeout=600)
    return data["message"]["content"]


PROVIDERS = {"gemini": _gemini, "groq": _groq, "openrouter": _openrouter, "ollama": _ollama}


# ---------- offline stub (used by selftest only) ----------
def _stub(task: str) -> dict:
    sample = pathlib.Path(ROOT / "autoshorts" / "samples")
    if task == "topics":
        return {"candidates": [{"question": "Why does an octopus have three hearts?",
                                "wikipedia_title": "Octopus", "why_now": "evergreen curiosity"}]}
    if task == "script":
        return json.loads((sample / "stub_script.json").read_text(encoding="utf-8"))
    if task == "judge":
        return {"score": 8, "hook_score": 8, "clarity_score": 8, "storytelling_score": 8, "originality_score": 8,
                "policy_risk": False, "issues": [], "rewrite_instructions": []}
    if task == "question":
        return {"suitable": True, "question": "Why does an octopus have three hearts?", "reason": "offline fixture"}
    if task == "support":  # used by BOTH the topic-relevance check and the claim audit
        return {"supported": True, "reason": "offline fixture", "usable_facts": ["a", "b", "c"], "unsupported": []}
    raise LLMError(f"stub has no task {task}")


def chat_json(cfg: dict, task: str, system: str, user: str, temperature: float = 0.8) -> dict:
    """Ask for JSON; walk the provider chain until one returns parseable JSON."""
    if cfg.get("_offline"):
        return _stub(task)
    errors = []
    for name in dget(cfg, "llm.providers", ["gemini", "groq", "openrouter", "ollama"]):
        fn = PROVIDERS.get(name)
        if not fn:
            continue
        for attempt in (1, 2):
            try:
                text = fn(cfg, system, user if attempt == 1 else user + "\n\nReturn ONLY valid JSON.", temperature)
                out = extract_json(text)
                log.info("llm task=%s provider=%s ok", task, name)
                return out
            except LLMError as e:
                errors.append(f"{name}: {e}")
                break  # config/quota problem -> next provider
            except (json.JSONDecodeError, KeyError, IndexError) as e:
                errors.append(f"{name}: bad output ({e})")
            except requests.RequestException as e:
                errors.append(f"{name}: network ({e})")
                break
    raise LLMError("all LLM providers failed: " + " | ".join(errors))
