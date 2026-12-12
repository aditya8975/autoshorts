"""Failure / success alerts via Discord webhook and/or Telegram bot."""
from __future__ import annotations

import requests

from .util import env, log


def send(text: str) -> None:
    text = text[:1800]
    hook = env("DISCORD_WEBHOOK_URL")
    if hook:
        try:
            requests.post(hook, json={"content": text}, timeout=15)
        except requests.RequestException as e:
            log.warning("discord notify failed: %s", e)
    tok, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", json={"chat_id": chat, "text": text}, timeout=15)
        except requests.RequestException as e:
            log.warning("telegram notify failed: %s", e)
    if not hook and not (tok and chat):
        log.info("notify (no channel configured): %s", text)
