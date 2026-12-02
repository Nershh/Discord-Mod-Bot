"""Pure rules for /afk: tidying the reason and deciding what the bot says about an away member."""

from __future__ import annotations

import re

MAX_REASON = 100
GRACE_SECONDS = 10  # a message sent this soon after /afk doesn't end it (the member is probably still typing)
MENTION_REPLY_GAP = 30  # the bot tells a channel about the same away member at most this often
MAX_NAMED = 3  # one message names at most this many away members
DEFAULT_REASON = "away"


def clean_reason(text: str | None) -> str:
    """A short, single-line reason that can't ping anybody or break the message around it."""
    text = " ".join((text or "").split())
    text = re.sub(r"@(everyone|here)", "@​\\1", text)
    text = text.replace("<@", "<​@")
    return text[:MAX_REASON].rstrip() or DEFAULT_REASON


def away_for(since: int, now: int) -> str:
    seconds = max(0, now - since)
    if seconds < 60:
        return "less than a minute"
    if seconds < 3600:
        minutes = seconds // 60
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    if seconds < 86400:
        hours = seconds // 3600
        return f"{hours} hour{'s' if hours != 1 else ''}"
    days = seconds // 86400
    return f"{days} day{'s' if days != 1 else ''}"


def ends_afk(since: int, now: int) -> bool:
    """Does a message sent now count as the member coming back?"""
    return now - since >= GRACE_SECONDS
