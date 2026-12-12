"""Trend signals. Every source is optional; any failure just returns an empty list."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import timedelta

import requests

from .util import dget, env, log, now_utc

_SKIP_PREFIX = ("Main_Page", "Special:", "Wikipedia:", "Portal:", "File:", "Category:", "Help:",
                "Template:", "Talk:", "User:", "-")


def _ua() -> dict:
    return {"User-Agent": f"autoshorts/0.1 ({env('AUTOSHORTS_CONTACT', 'https://github.com/your-name/autoshorts')})"}


def wikipedia_top(limit: int = 40) -> list[str]:
    d = now_utc() - timedelta(days=2)
    url = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/"
           f"{d:%Y}/{d:%m}/{d:%d}")
    r = requests.get(url, headers=_ua(), timeout=30)
    r.raise_for_status()
    arts = r.json()["items"][0]["articles"]
    out = [a["article"].replace("_", " ") for a in arts if not a["article"].startswith(_SKIP_PREFIX)]
    return out[:limit]


def google_trends(geo: str = "US", limit: int = 25) -> list[str]:
    r = requests.get("https://trends.google.com/trending/rss", params={"geo": geo}, headers=_ua(), timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    return [(it.findtext("title") or "").strip() for it in root.iter("item")][:limit]


def hacker_news(limit: int = 25) -> list[str]:
    r = requests.get("https://hn.algolia.com/api/v1/search",
                     params={"tags": "front_page", "hitsPerPage": limit}, timeout=30)
    r.raise_for_status()
    return [h["title"] for h in r.json().get("hits", []) if h.get("title")]


def newsdata(limit: int = 20) -> list[str]:
    key = env("NEWSDATA_API_KEY")
    if not key:
        return []
    r = requests.get("https://newsdata.io/api/1/latest",
                     params={"apikey": key, "language": "en", "category": "science,technology"}, timeout=30)
    r.raise_for_status()
    return [a["title"] for a in r.json().get("results", []) if a.get("title")][:limit]


def gather(cfg: dict) -> dict[str, list[str]]:
    geo = dget(cfg, "channel.region", "US")
    sources = {
        "wikipedia_most_read": lambda: wikipedia_top(),
        "google_trends": lambda: google_trends(geo),
        "hacker_news": lambda: hacker_news(),
        "news": lambda: newsdata(),
    }
    out: dict[str, list[str]] = {}
    for name, fn in sources.items():
        try:
            items = fn()
            if items:
                out[name] = items
        except Exception as e:  # noqa: BLE001
            log.warning("trend source %s failed: %s", name, e)
    log.info("trend signals: %s", {k: len(v) for k, v in out.items()})
    return out
