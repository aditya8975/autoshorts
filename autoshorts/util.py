"""Small shared helpers."""
from __future__ import annotations

import logging
import os
import pathlib
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent.parent
log = logging.getLogger("autoshorts")


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(
        level=level,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def slugify(text: str, n: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:n].strip("-") or "video"


def dget(d: dict, path: str, default=None):
    """dget(cfg, 'a.b.c', default) - nested dict lookup."""
    cur = d
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur if cur is not None else default


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def run(cmd: list[str], cwd: str | os.PathLike | None = None, check: bool = True) -> subprocess.CompletedProcess:
    log.debug("run: %s", " ".join(map(str, cmd)))
    p = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True)
    if check and p.returncode != 0:
        tail = (p.stderr or p.stdout or "")[-1500:]
        raise RuntimeError(f"command failed ({p.returncode}): {' '.join(map(str, cmd[:4]))} ...\n{tail}")
    return p


def retry(fn, tries: int = 3, base: float = 2.0, exceptions: tuple = (Exception,), what: str = "operation"):
    last = None
    for i in range(tries):
        try:
            return fn()
        except exceptions as e:  # noqa: PERF203
            last = e
            if i == tries - 1:
                break
            wait = base ** (i + 1)
            log.warning("%s failed (%s); retry in %.0fs", what, e, wait)
            time.sleep(wait)
    raise last  # type: ignore[misc]
