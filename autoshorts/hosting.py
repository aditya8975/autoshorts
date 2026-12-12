"""Public hosting for the MP4 (Instagram's Instagram-Login flow fetches video_url from a public server).

Providers:
  github_release - free, zero extra accounts; the repository must be PUBLIC.
  s3             - any S3-compatible bucket with a public base URL (Cloudflare R2 free tier, etc.).
"""
from __future__ import annotations

import pathlib

import requests

from .util import dget, env, log


def host(cfg: dict, video: pathlib.Path, video_id: str) -> str:
    provider = dget(cfg, "hosting.provider", "github_release")
    url = _github_release(cfg, video, video_id) if provider == "github_release" else _s3(cfg, video, video_id)
    # verify a stranger could fetch it
    r = requests.head(url, allow_redirects=True, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"hosted video not publicly reachable ({r.status_code}): {url}")
    log.info("hosted video at %s (HTTP %s, %s)", url, r.status_code, r.headers.get("content-type"))
    return url


def _gh_headers() -> dict:
    tok = env("GITHUB_TOKEN")
    if not tok:
        raise RuntimeError("GITHUB_TOKEN missing (provided automatically inside GitHub Actions)")
    return {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def _github_release(cfg: dict, video: pathlib.Path, video_id: str) -> str:
    repo = env("GITHUB_REPOSITORY")
    if not repo:
        raise RuntimeError("GITHUB_REPOSITORY missing")
    h = _gh_headers()
    tag = f"v-{video_id}"
    r = requests.post(f"https://api.github.com/repos/{repo}/releases", headers=h, timeout=30,
                      json={"tag_name": tag, "name": video_id, "body": "auto-generated hosting release", "prerelease": True})
    r.raise_for_status()
    rel = r.json()
    with open(video, "rb") as f:
        up = requests.post(f"https://uploads.github.com/repos/{repo}/releases/{rel['id']}/assets",
                           params={"name": "video.mp4"}, headers={**h, "Content-Type": "video/mp4"}, data=f, timeout=600)
    up.raise_for_status()
    _cleanup_old(repo, h, keep=int(dget(cfg, "hosting.keep_releases", 10)))
    return up.json()["browser_download_url"]


def _cleanup_old(repo: str, h: dict, keep: int) -> None:
    try:
        r = requests.get(f"https://api.github.com/repos/{repo}/releases", headers=h, params={"per_page": 100}, timeout=30)
        rels = [x for x in r.json() if x.get("tag_name", "").startswith("v-")]
        for old in rels[keep:]:
            requests.delete(f"https://api.github.com/repos/{repo}/releases/{old['id']}", headers=h, timeout=30)
            requests.delete(f"https://api.github.com/repos/{repo}/git/refs/tags/{old['tag_name']}", headers=h, timeout=30)
    except Exception as e:  # noqa: BLE001
        log.warning("release cleanup skipped: %s", e)


def _s3(cfg: dict, video: pathlib.Path, video_id: str) -> str:
    import boto3  # optional dependency: pip install boto3

    bucket, base = env("S3_BUCKET"), env("S3_PUBLIC_BASE_URL")
    if not (bucket and base):
        raise RuntimeError("S3_BUCKET and S3_PUBLIC_BASE_URL are required for hosting.provider=s3")
    s3 = boto3.client("s3", endpoint_url=env("S3_ENDPOINT_URL"), aws_access_key_id=env("S3_ACCESS_KEY_ID"),
                      aws_secret_access_key=env("S3_SECRET_ACCESS_KEY"), region_name=env("S3_REGION", "auto"))
    key = f"{video_id}.mp4"
    s3.upload_file(str(video), bucket, key, ExtraArgs={"ContentType": "video/mp4"})
    return f"{base.rstrip('/')}/{key}"
