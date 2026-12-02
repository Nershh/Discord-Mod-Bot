"""The weekly list of failed slash commands that is sent to the bot's owner. Pure text-making and timing; nothing here touches Discord."""

from __future__ import annotations

import traceback

WEEK = 7 * 86400
CHECK_EVERY_MINUTES = 60


def due(last_sent: float | None, now: float, interval: float = WEEK) -> bool:
    """Is it time for the next report? The first one comes a week after the bot first ran, never at once."""
    if last_sent is None:
        return False
    return now - last_sent >= interval


def describe_error(error: BaseException, limit: int = 1400) -> tuple[str, str]:
    """(short name, what happened) for the log: the kind of error, and the end of its traceback."""
    name = type(error).__name__
    text = "".join(traceback.format_exception(type(error), error, error.__traceback__)).strip()
    return name, text[-limit:]


def report_lines(summary: list[dict], total: int, days: int = 7, limit: int = 10) -> list[str]:
    """One line per kind of failure, most frequent first, for the message to the owner."""
    lines = []
    for row in summary[:limit]:
        times = "once" if row["n"] == 1 else f"{row['n']} times"
        lines.append(f"`/{row['command']}`: {row['error']}, {times}")
    hidden = len(summary) - limit
    if hidden > 0:
        lines.append(f"…and {hidden} more kind(s)")
    return lines


def report_text(summary: list[dict], total: int, days: int = 7) -> str:
    kinds = len(summary)
    head = f"In the last {days} days {total} command{'s' if total != 1 else ''} failed ({kinds} kind{'s' if kinds != 1 else ''})."
    return head + "\n\n" + "\n".join(report_lines(summary, total, days))
