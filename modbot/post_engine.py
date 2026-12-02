"""Pure rules for sticky messages and scheduled announcements (nothing here talks to Discord)."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta

# --------------------------------------------------------------------------- sticky messages

MAX_STICKY_PER_SERVER = 10
MAX_STICKY_TEXT = 1800
QUIET_SECONDS = 4.0  # the sticky is moved down once the channel has been quiet this long ...
LONGEST_WAIT = 30.0  # ... or at the latest this long after the first new message


def clean_text(text: str | None, limit: int) -> str:
    """Keep line breaks (these posts are often short lists) but drop blank padding and cap the length."""
    lines = [line.rstrip() for line in (text or "").replace("\\n", "\n").strip().splitlines()]
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned[:limit].rstrip()


def sticky_delay(first_waiting: float, now: float) -> float:
    """How long to wait before moving the sticky, given when the first unanswered message arrived."""
    return max(0.2, min(QUIET_SECONDS, LONGEST_WAIT - (now - first_waiting)))


# --------------------------------------------------------------------------- scheduled announcements

MAX_SCHEDULED_PER_SERVER = 15
MAX_SCHEDULED_TEXT = 1800
LATE_GRACE = timedelta(hours=2)  # a post that is later than this (the bot was off) waits for its next turn
REPEATS = ("daily", "weekly", "monthly")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

_CLOCK = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?m?\.?\s*$", re.IGNORECASE)


def parse_time(text: str | None) -> tuple[int, int] | None:
    """'14:30', '9', '9am', '9:05 pm' ... -> (hour, minute) on a 24-hour clock, or None."""
    match = _CLOCK.match(text or "")
    if not match:
        return None
    hour, minute, half = int(match.group(1)), int(match.group(2) or 0), (match.group(3) or "").lower()
    if minute > 59:
        return None
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "p" else 0)
    elif hour > 23:
        return None
    return hour, minute


def clock_text(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def _runs_on(post: dict, day: datetime) -> bool:
    repeat = post["repeat"]
    if repeat == "daily":
        return True
    if repeat == "weekly":
        return day.weekday() == post["weekday"]
    if repeat == "monthly":
        last = calendar.monthrange(day.year, day.month)[1]
        return day.day == min(post["monthday"], last)  # the 31st runs on the last day of a short month
    return False


def run_key(post: dict, now: datetime) -> str:
    return now.strftime("%Y-%m-%d")


def due_key(post: dict, now: datetime) -> str | None:
    """The key of the run that is due now, or None. The key is stored when the post goes out, so it never repeats."""
    if post["repeat"] not in REPEATS or not _runs_on(post, now):
        return None
    planned = now.replace(hour=post["hour"], minute=post["minute"], second=0, microsecond=0)
    if now < planned or now - planned > LATE_GRACE:
        return None
    key = run_key(post, now)
    return None if post.get("last_key") == key else key


def next_run(post: dict, now: datetime) -> datetime | None:
    """When the post will go out next (used for the list)."""
    if post["repeat"] not in REPEATS:
        return None
    for ahead in range(0, 400):
        day = (now + timedelta(days=ahead)).replace(hour=post["hour"], minute=post["minute"], second=0, microsecond=0)
        if not _runs_on(post, day):
            continue
        if day > now:
            return day
    return None


def describe(post: dict) -> str:
    when = clock_text(post["hour"], post["minute"])
    if post["repeat"] == "weekly":
        return f"every {WEEKDAYS[post['weekday'] % 7]} at {when}"
    if post["repeat"] == "monthly":
        day = post["monthday"]
        suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        return f"on the {day}{suffix} of every month at {when}"
    return f"every day at {when}"
