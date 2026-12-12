from __future__ import annotations

import os
import pathlib

import yaml

from .util import ROOT


def load(path: str | os.PathLike | None = None) -> dict:
    p = pathlib.Path(path or os.environ.get("AUTOSHORTS_CONFIG") or ROOT / "config.yaml")
    with open(p, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["_path"] = str(p)
    return cfg
