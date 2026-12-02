"""The numbers behind the website's activity page: how many messages, joins, leaves and minutes in voice there were, hour by hour.

Nothing here talks to Discord or the database. `Tally` adds things up in memory until the cog writes them down, `split_hours` cuts a stay in a voice
channel at the hour marks, and `summarize` turns the stored hours into the days (or weeks) the charts draw.

Only counts are kept. Who said something, what it said and who sat in which voice channel are never written down."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Iterable, Mapping, Sequence

HOUR = 3600
KEEP_DAYS = 100  # older numbers are forgotten
DAY_SECONDS = 86400
MAX_TOP_CHANNELS = 10

# (key in the address, words on the button, days shown, days in one bar)
RANGES = (
    ("7d", "Last 7 days", 7, 1),
    ("30d", "Last 30 days", 30, 1),
    ("13w", "Last 13 weeks", 91, 7),
)
DEFAULT_RANGE = "7d"


def range_for(key: str | None) -> tuple[str, str, int, int]:
    return next((r for r in RANGES if r[0] == key), next(r for r in RANGES if r[0] == DEFAULT_RANGE))


def hour_of(timestamp: float) -> int:
    """Hours since 1970-01-01 00:00 UTC: the unit the numbers are kept in."""
    return int(timestamp // HOUR)


def local_day(timestamp: float, tz: tzinfo | None = None) -> int:
    """The day a moment falls on, where the bot runs (as a number: the date's ordinal). The busiest-channels numbers are kept per such day."""
    return datetime.fromtimestamp(timestamp, tz).date().toordinal()


def split_hours(start: float, end: float) -> dict[int, int]:
    """How many seconds of the stay from `start` to `end` fall in each hour: {hour: seconds}. A stay that runs backwards counts for nothing."""
    out: dict[int, int] = {}
    start, end = float(start), float(end)
    if end <= start:
        return out
    cursor = start
    while cursor < end:
        hour = hour_of(cursor)
        edge = (hour + 1) * HOUR
        stop = min(end, edge)
        seconds = int(round(stop - cursor))
        if seconds > 0:
            out[hour] = out.get(hour, 0) + seconds
        cursor = stop
    return out


class Tally:
    """Adds up what happened until it is time to write it down (so a busy server costs one database write a minute, not one per message)."""

    def __init__(self) -> None:
        self.hours: dict[tuple[int, int], list[int]] = {}  # (server, hour) -> [messages, joins, leaves, seconds in voice]
        self.channels: dict[tuple[int, int, int], int] = {}  # (server, day, channel) -> messages

    def _row(self, guild_id: int, hour: int) -> list[int]:
        return self.hours.setdefault((guild_id, hour), [0, 0, 0, 0])

    def message(self, guild_id: int, channel_id: int, timestamp: float) -> None:
        self._row(guild_id, hour_of(timestamp))[0] += 1
        key = (guild_id, local_day(timestamp), channel_id)
        self.channels[key] = self.channels.get(key, 0) + 1

    def join(self, guild_id: int, timestamp: float) -> None:
        self._row(guild_id, hour_of(timestamp))[1] += 1

    def leave(self, guild_id: int, timestamp: float) -> None:
        self._row(guild_id, hour_of(timestamp))[2] += 1

    def voice(self, guild_id: int, start: float, end: float) -> None:
        for hour, seconds in split_hours(start, end).items():
            self._row(guild_id, hour)[3] += seconds

    def take(self) -> tuple[dict[tuple[int, int], list[int]], dict[tuple[int, int, int], int]]:
        """Hands over everything counted so far and starts again from zero."""
        hours, channels = self.hours, self.channels
        self.hours, self.channels = {}, {}
        return hours, channels

    def restore(self, hours: Mapping[tuple[int, int], Sequence[int]], channels: Mapping[tuple[int, int, int], int]) -> None:
        """Puts numbers that could not be saved back, so the next try includes them."""
        for (guild_id, hour), values in hours.items():
            row = self._row(guild_id, hour)
            for index, value in enumerate(values):
                row[index] += value
        for key, count in channels.items():
            self.channels[key] = self.channels.get(key, 0) + count

    def empty(self) -> bool:
        return not self.hours and not self.channels


# --------------------------------------------------------------------------- what the page shows


@dataclass
class Bars:
    """The bars of a chart: one label and one tooltip per bar, and a list of numbers for every series."""

    labels: list[str] = field(default_factory=list)
    tips: list[str] = field(default_factory=list)
    messages: list[int] = field(default_factory=list)
    joins: list[int] = field(default_factory=list)
    leaves: list[int] = field(default_factory=list)
    voice_hours: list[float] = field(default_factory=list)


@dataclass
class Summary:
    bars: Bars
    by_hour: list[int]  # messages at each hour of the day, 0..23
    messages: int
    joins: int
    leaves: int
    voice_seconds: int
    per_bar: int  # days in one bar (1 or 7)
    first_day: date
    last_day: date
    has_numbers: bool  # is there anything at all in this period?
    earliest: date | None  # the first day with any numbers (the page says counting began then, if that is inside the period)


def _tz_date(timestamp: float, tz: tzinfo | None) -> date:
    return datetime.fromtimestamp(timestamp, tz).date()


def window(now: float, days: int, tz: tzinfo | None = None) -> tuple[date, date]:
    """The first and last day shown: the last `days` days up to and including today."""
    today = _tz_date(now, tz)
    return today - timedelta(days=days - 1), today


def first_hour_for(now: float, days: int, tz: tzinfo | None = None) -> int:
    """The hour number to start reading the stored numbers from (a little early, so no hour of the first day is missed)."""
    first, _ = window(now, days, tz)
    midnight = datetime(first.year, first.month, first.day, tzinfo=tz) if tz is not None else datetime(first.year, first.month, first.day)
    return hour_of(midnight.timestamp()) - 1


def _bar_label(first: date) -> str:
    return f"{first:%b} {first.day}"


def _bar_tip(first: date, last: date, per_bar: int) -> str:
    if per_bar == 1:
        return f"{first:%a %b} {first.day}"
    return f"{first:%b} {first.day} – {last:%b} {last.day}"


def summarize(rows: Iterable[Mapping[str, int]], *, now: float, days: int, per_bar: int = 1, tz: tzinfo | None = None) -> Summary:
    """Turn the stored hours into bars. `rows` are {hour, messages, joins, leaves, voice_seconds}."""
    first, last = window(now, days, tz)
    bar_count = max(1, math.ceil(days / per_bar))
    bars = Bars()
    for index in range(bar_count):
        start = first + timedelta(days=index * per_bar)
        end = min(last, start + timedelta(days=per_bar - 1))
        bars.labels.append(_bar_label(start))
        bars.tips.append(_bar_tip(start, end, per_bar))
        bars.messages.append(0)
        bars.joins.append(0)
        bars.leaves.append(0)
        bars.voice_hours.append(0.0)
    by_hour = [0] * 24
    voice_seconds = [0] * bar_count
    total_messages = total_joins = total_leaves = total_voice = 0
    earliest: date | None = None
    for row in rows:
        moment = datetime.fromtimestamp(row["hour"] * HOUR, tz)
        day = moment.date()
        if day < first or day > last:
            continue
        index = (day - first).days // per_bar
        if not 0 <= index < bar_count:
            continue
        bars.messages[index] += row["messages"]
        bars.joins[index] += row["joins"]
        bars.leaves[index] += row["leaves"]
        voice_seconds[index] += row["voice_seconds"]
        by_hour[moment.hour] += row["messages"]
        total_messages += row["messages"]
        total_joins += row["joins"]
        total_leaves += row["leaves"]
        total_voice += row["voice_seconds"]
        if (row["messages"] or row["joins"] or row["leaves"] or row["voice_seconds"]) and (earliest is None or day < earliest):
            earliest = day
    bars.voice_hours = [round(s / HOUR, 2) for s in voice_seconds]
    return Summary(bars, by_hour, total_messages, total_joins, total_leaves, total_voice, per_bar, first, last,
                   bool(total_messages or total_joins or total_leaves or total_voice), earliest)


def hour_label(hour: int) -> str:
    """0 -> '12 am', 13 -> '1 pm'."""
    suffix = "am" if hour < 12 else "pm"
    return f"{hour % 12 or 12} {suffix}"


def hours_text(seconds: int) -> str:
    """5400 -> '1.5 hours', 90 -> '2 minutes' (the page's way of saying time in voice)."""
    if seconds < 90:
        return "no time" if seconds <= 0 else "1 minute"
    if seconds < 3600:
        return f"{round(seconds / 60)} minutes"
    hours = seconds / 3600
    if hours < 10:
        text = f"{hours:.1f}".rstrip("0").rstrip(".")
    else:
        text = f"{round(hours):,}"
    return f"{text} hour{'' if text == '1' else 's'}"


def top_channels(rows: Sequence[Mapping[str, int]], limit: int = MAX_TOP_CHANNELS) -> list[tuple[int, int]]:
    """[(channel id, messages)] busiest first (the database already sorts, this only cuts the list)."""
    return [(int(r["channel_id"]), int(r["messages"])) for r in rows[:limit]]
