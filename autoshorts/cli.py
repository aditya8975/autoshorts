from __future__ import annotations

import argparse
import shutil
import sys

from . import config, state
from .util import ROOT, env, setup_logging


def _doctor(cfg: dict) -> int:
    ok = True
    for exe in ("ffmpeg", "ffprobe"):
        found = shutil.which(exe)
        print(f"{'OK ' if found else 'MISSING'} {exe}")
        ok &= bool(found)
    for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
        print(f"{'OK ' if (ROOT / 'models' / name).exists() else 'will download on first run:'} models/{name}")
    groups = {
        "LLM (need at least one)": ["GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"],
        "YouTube": ["YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"],
        "Instagram": ["IG_ACCESS_TOKEN", "IG_USER_ID"],
        "Alerts (optional)": ["DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN"],
        "Token refresh (optional)": ["GH_PAT"],
    }
    for g, names in groups.items():
        print(f"\n{g}")
        for n in names:
            print(f"  {'set    ' if env(n) else 'not set'} {n}")
    st = state.load()
    print(f"\nstate: {len(st['videos'])} videos, {st['failures']} consecutive failures, last_success={st['last_success']}")
    print(f"publish.mode = {cfg.get('publish', {}).get('mode')}  paused = {cfg.get('paused')}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> None:
    setup_logging()
    ap = argparse.ArgumentParser(prog="autoshorts")
    ap.add_argument("--config", help="path to config.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="make (and publish) one video")
    r.add_argument("--offline", action="store_true", help="no network/LLM: use bundled fixture, never publishes")
    r.add_argument("--topic", help="Wikipedia article title to force")
    r.add_argument("--mode", choices=["dry", "private", "public"], help="override publish.mode")
    r.add_argument("--force", action="store_true", help="ignore pause/limits")
    sub.add_parser("selftest", help="offline end-to-end render using the bundled fixture")
    sub.add_parser("doctor", help="check tools and secrets")
    sub.add_parser("refresh-token", help="refresh the Instagram token and update the GitHub secret")
    sub.add_parser("reset", help="clear the consecutive-failure counter (resume after auto-pause)")
    a = ap.parse_args(argv)
    cfg = config.load(a.config)

    if a.cmd == "doctor":
        sys.exit(_doctor(cfg))
    if a.cmd == "reset":
        st = state.load()
        st["failures"] = 0
        state.save(st)
        print("failure counter reset")
        return
    if a.cmd == "refresh-token":
        from .tokens import refresh_instagram_and_store
        refresh_instagram_and_store()
        return
    from .pipeline import run
    if a.cmd == "selftest":
        sys.exit(run(cfg, offline=True, mode="dry", force=True))
    sys.exit(run(cfg, offline=a.offline, topic=a.topic, mode=a.mode, force=a.force))
