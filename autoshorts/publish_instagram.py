"""Instagram Reels via the Instagram API with Instagram Login (container -> poll -> publish).

Own-account use needs Standard Access only (no App Review) per Meta's docs; the app user must hold a role on the app.
"""
from __future__ import annotations

import time

import requests

from .util import dget, env, log


def _base(cfg: dict) -> str:
    host = dget(cfg, "instagram.host", "graph.instagram.com")
    ver = dget(cfg, "instagram.api_version", "v25.0")
    return f"https://{host}/{ver}"


def _req(method: str, url: str, token: str, **kw):
    r = requests.request(method, url, headers={"Authorization": f"Bearer {token}"}, timeout=60, **kw)
    if r.status_code >= 400:
        raise RuntimeError(f"Instagram API {r.status_code}: {r.text[:400]}")
    return r.json()


def publish_reel(cfg: dict, video_url: str, caption: str) -> str:
    token, ig_id = env("IG_ACCESS_TOKEN"), env("IG_USER_ID")
    if not (token and ig_id):
        raise RuntimeError("IG_ACCESS_TOKEN / IG_USER_ID not set")
    base = _base(cfg)

    try:  # best effort: respect the 100 posts / 24h limit
        q = _req("GET", f"{base}/{ig_id}/content_publishing_limit", token, params={"fields": "quota_usage,config"})
        log.info("instagram publishing limit: %s", q)
    except Exception as e:  # noqa: BLE001
        log.warning("could not read publishing limit: %s", e)

    payload = {"media_type": "REELS", "video_url": video_url, "caption": caption[:2150], "share_to_feed": True}
    if dget(cfg, "instagram.mark_ai_generated", True):
        payload["is_ai_generated"] = True  # AI label, added to the publishing API in Sept 2026
    cont = _req("POST", f"{base}/{ig_id}/media", token, json=payload)["id"]
    log.info("instagram container %s created", cont)

    deadline = time.time() + dget(cfg, "instagram.poll_seconds", 600)
    status = "IN_PROGRESS"
    while time.time() < deadline:
        time.sleep(20)
        status = _req("GET", f"{base}/{cont}", token, params={"fields": "status_code,status"}).get("status_code", "")
        log.info("instagram container status: %s", status)
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram container {status}")
    if status != "FINISHED":
        raise RuntimeError("Instagram container did not finish in time")

    media = _req("POST", f"{base}/{ig_id}/media_publish", token, json={"creation_id": cont})["id"]
    log.info("instagram published media id=%s", media)
    return media
