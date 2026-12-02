"""Pure rules for the weekly leaderboard (no Discord objects, no database)."""

from __future__ import annotations

from .boss_engine import week_end, week_number, week_start  # noqa: F401  (weeks start on Monday at midnight, by the bot computer's clock)

CATEGORIES = ("messages", "voice")
LABELS = {"messages": "💬 Most messages", "voice": "🎙️ Most time in voice"}
PRIZES = (5000, 3000, 1500)  # coins for 1st, 2nd and 3rd place in each category
MINIMUMS = {"messages": 20, "voice": 30}  # you must do at least this much to win a prize (stops "one message wins")
MAX_CATCH_UP = 4  # after the bot was off for a long time, at most this many missed weeks are settled
KEEP_WEEKS = 12  # how long the counts are kept
SHOWN = 10  # places listed by /weekly top
MEDALS = ("🥇", "🥈", "🥉")


def qualifies(category: str, value: int) -> bool:
    return value >= MINIMUMS[category]


def prize_for(place: int) -> int:
    """The prize for a place (1 = first). Places beyond the prizes get nothing."""
    return PRIZES[place - 1] if 1 <= place <= len(PRIZES) else 0


def medal(place: int) -> str:
    return MEDALS[place - 1] if 1 <= place <= len(MEDALS) else f"**{place}.**"


def format_value(category: str, value: int) -> str:
    if category == "voice":
        return format_minutes(value)
    return f"{value:,} message{'s' if value != 1 else ''}"


def format_minutes(minutes: int) -> str:
    minutes = max(0, int(minutes))
    hours, rest = divmod(minutes, 60)
    if hours:
        return f"{hours}h {rest:02d}m"
    return f"{rest}m"


def weeks_to_settle(since_week: int, current_week: int) -> list[int]:
    """The finished weeks that may still need settling, oldest first (never the week that is still going)."""
    first = max(since_week, current_week - MAX_CATCH_UP)
    return list(range(first, current_week))
