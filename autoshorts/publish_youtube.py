"""YouTube upload via the Data API v3 (resumable upload).

Quota: videos.insert has its own bucket (default 100/day). One upload per day is far below that.
"""
from __future__ import annotations

import pathlib
import time

from .util import dget, env, log


def _service():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    need = ["YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"]
    missing = [n for n in need if not env(n)]
    if missing:
        raise RuntimeError(f"missing YouTube secrets: {missing}")
    creds = Credentials(
        None, refresh_token=env("YT_REFRESH_TOKEN"), token_uri="https://oauth2.googleapis.com/token",
        client_id=env("YT_CLIENT_ID"), client_secret=env("YT_CLIENT_SECRET"),
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload(cfg: dict, video: pathlib.Path, title: str, description: str, tags: list[str], privacy: str,
           publish_at: str | None = None) -> str:
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    yt = _service()
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": [t.lstrip("#") for t in tags][:15],
            "categoryId": str(dget(cfg, "youtube.category_id", "28")),  # 28 = Science & Technology
            "defaultLanguage": dget(cfg, "channel.language", "en"),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(dget(cfg, "youtube.contains_synthetic_media", True)),
        },
    }
    if publish_at and privacy == "private":
        body["status"]["publishAt"] = publish_at  # must be private + future time
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(video), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4"))
    resp, tries = None, 0
    while resp is None:
        try:
            status, resp = req.next_chunk()
            if status:
                log.info("youtube upload %d%%", int(status.progress() * 100))
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and tries < 6:
                tries += 1
                time.sleep(2 ** tries)
                continue
            raise
    vid = resp["id"]
    log.info("youtube uploaded id=%s privacy=%s", vid, privacy)
    return vid
