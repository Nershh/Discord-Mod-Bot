"""Pure logic for birthdays (no Discord objects, so it is easy to unit test). Only the month and the day are kept."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone

MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
MIN_OFFSET, MAX_OFFSET = -12, 14
DEFAULT_GIFT = 500
MAX_GIFT = 1_000_000
GIFT_COOLDOWN = 300 * 24 * 60 * 60  # one gift per person per year, even if the day is processed twice


def valid_date(month: int, day: int) -> bool:
    """Is this a real day of the year? 29 February counts."""
    if not 1 <= month <= 12 or day < 1:
        return False
    return day <= calendar.monthrange(2024, month)[1]  # 2024 was a leap year


def is_leap(year: int) -> bool:
    return calendar.isleap(year)


def celebrates_today(month: int, day: int, today: date) -> bool:
    """Is it this person's birthday? People born on 29 February celebrate on the 28th in years without one."""
    if (month, day) == (today.month, today.day):
        return True
    return (month, day) == (2, 29) and not is_leap(today.year) and (today.month, today.day) == (2, 28)


def local_date(now: float, offset_hours: int) -> date:
    """Today's date in a server whose clock is `offset_hours` away from UTC."""
    return (datetime.fromtimestamp(now, tz=timezone.utc) + timedelta(hours=offset_hours)).date()


def next_birthday(month: int, day: int, today: date) -> date:
    """The next date (today counts) on which this birthday is celebrated."""
    for year in (today.year, today.year + 1):
        if (month, day) == (2, 29) and not is_leap(year):
            candidate = date(year, 2, 28)
        else:
            candidate = date(year, month, day)
        if candidate >= today:
            return candidate
    raise ValueError("unreachable")  # pragma: no cover


def days_until(month: int, day: int, today: date) -> int:
    return (next_birthday(month, day, today) - today).days


def describe(month: int, day: int) -> str:
    return f"{MONTHS[month - 1]} {day}"


def upcoming(entries: list[tuple[int, int, int]], today: date, within_days: int = 30) -> list[tuple[int, int, int, int]]:
    """(days left, user id, month, day) for the birthdays in the next `within_days` days, soonest first."""
    found = [
        (days_until(month, day, today), user_id, month, day)
        for user_id, month, day in entries
        if valid_date(month, day)
    ]
    return sorted(entry for entry in found if entry[0] <= within_days)


def clamp_offset(hours: int) -> int:
    return max(MIN_OFFSET, min(MAX_OFFSET, hours))


def offset_text(hours: int) -> str:
    return f"UTC{hours:+d}" if hours else "UTC"
