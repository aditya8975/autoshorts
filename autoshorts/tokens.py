"""Keep the Instagram long-lived token alive without a human.

Instagram tokens last ~60 days and must be refreshed before they expire (and are >=24h old).
We refresh, then write the new value back into the repository secret IG_ACCESS_TOKEN.
Writing a secret needs a fine-grained PAT (repo permission: Secrets = read/write) stored as GH_PAT;
the built-in GITHUB_TOKEN cannot do that.
"""
from __future__ import annotations

import base64

import requests

from .util import env, log


def refresh_instagram_and_store() -> None:
    old = env("IG_ACCESS_TOKEN")
    pat, repo = env("GH_PAT"), env("GITHUB_REPOSITORY")
    if not (old and pat and repo):
        raise RuntimeError("need IG_ACCESS_TOKEN, GH_PAT and GITHUB_REPOSITORY")
    r = requests.get("https://graph.instagram.com/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": old}, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"token refresh failed: {r.status_code} {r.text[:300]}")
    new = r.json()["access_token"]
    log.info("instagram token refreshed (expires_in=%s)", r.json().get("expires_in"))

    from nacl import encoding, public  # PyNaCl

    h = {"Authorization": f"Bearer {pat}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    k = requests.get(f"https://api.github.com/repos/{repo}/actions/secrets/public-key", headers=h, timeout=30)
    k.raise_for_status()
    key = public.PublicKey(k.json()["key"].encode(), encoding.Base64Encoder())
    enc = base64.b64encode(public.SealedBox(key).encrypt(new.encode())).decode()
    put = requests.put(f"https://api.github.com/repos/{repo}/actions/secrets/IG_ACCESS_TOKEN", headers=h, timeout=30,
                       json={"encrypted_value": enc, "key_id": k.json()["key_id"]})
    put.raise_for_status()
    log.info("secret IG_ACCESS_TOKEN updated")
