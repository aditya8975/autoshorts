"""Wikipedia grounding: we only let the LLM use facts that come from this text."""
from __future__ import annotations

import re

import requests

from .util import env, log

API = "https://en.wikipedia.org/w/api.php"
_CUT = ["\n== See also", "\n== References", "\n== External links", "\n== Notes",
        "\n== Further reading", "\n== Bibliography", "\n== Sources", "\n== Citations"]


def _ua() -> dict:
    contact = env("AUTOSHORTS_CONTACT", "https://github.com/your-name/autoshorts")
    return {"User-Agent": f"autoshorts/0.1 ({contact})"}


def fetch_extract(title: str, max_chars: int = 7000) -> dict | None:
    """Return {title, url, text} or None if the page is missing/too short."""
    params = {
        "action": "query", "format": "json", "prop": "extracts|info", "inprop": "url",
        "explaintext": 1, "redirects": 1, "titles": title,
    }
    r = requests.get(API, params=params, headers=_ua(), timeout=30)
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    page = next(iter(pages.values()), None)
    if not page or "missing" in page or not page.get("extract"):
        return None
    text = page["extract"]
    for cut in _CUT:
        i = text.find(cut)
        if i != -1:
            text = text[:i]
    text = re.sub(r"\n==+[^=\n]+==+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 1200:
        log.info("wikipedia page %r too short (%d chars)", title, len(text))
        return None
    return {"title": page.get("title", title), "url": page.get("fullurl", ""), "text": text[:max_chars]}
