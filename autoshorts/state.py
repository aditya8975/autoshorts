"""Tiny JSON state file committed back to the repo by the workflow.

Why JSON in git: zero infrastructure, human readable, survives runner resets.
"""
from __future__ import annotations

import json
import os
import pathlib

from .util import ROOT, now_utc

STATE_PATH = pathlib.Path(os.environ.get("AUTOSHORTS_STATE", ROOT / "state" / "state.json"))


def _default() -> dict:
    return {"videos": [], "failures": 0, "skips": 0, "last_run": None, "last_success": None}


def load() -> dict:
    if STATE_PATH.exists():
        try:
            st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            for k, v in _default().items():
                st.setdefault(k, v)
            return st
        except json.JSONDecodeError:
            pass
    return _default()


def save(st: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


def recent(st: dict, n: int = 40) -> list[dict]:
    return st["videos"][-n:]


def published_last_24h(st: dict) -> int:
    cutoff = now_utc().timestamp() - 24 * 3600
    c = 0
    for v in st["videos"]:
        if v.get("status") in ("published", "partial", "private", "scheduled") and v.get("ts_epoch", 0) >= cutoff:
            c += 1
    return c
