"""Draws the Raspberry Pi health charts as inline SVG on the server, so the page needs no script and no chart library.

Each chart is one series with a 2 px line, a faint wash under it, quiet grid lines, a dot with the latest value at the end, and an
invisible strip over every point whose tooltip says what the value was and when. A table of the same numbers sits beside each
chart for anybody who can't use the picture. Colours come from the stylesheet (web_style.CSS), never from here."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Sequence

from .web_engine import Markup, join, tag

WIDTH, HEIGHT = 560, 220
LEFT, RIGHT, TOP, BOTTOM = 40, 78, 14, 30  # room for the y labels, the end value, and the time labels
MAX_POINTS = 180  # more points than this are averaged in groups (a week has 10,080 minutes: far more than a screen can show)
GAP_FACTOR = 4.0  # a hole longer than this many normal steps breaks the line (the bot was off)

Point = tuple[float, float]  # (unix time, value)


def nice_ticks(low: float, high: float, wanted: int = 4) -> list[float]:
    """Round numbers (0, 20, 40 ...) that cover low..high."""
    if not math.isfinite(low) or not math.isfinite(high):
        return [0.0, 1.0]
    if high <= low:
        high = low + 1.0
    raw = (high - low) / max(1, wanted)
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        step = factor * magnitude
        if step >= raw:
            break
    start = math.floor(low / step) * step
    ticks: list[float] = []
    value = start
    while value < high + step * 0.999 and len(ticks) < 12:
        ticks.append(round(value, 10))
        value += step
    return ticks


def downsample(points: Sequence[Point], limit: int = MAX_POINTS) -> list[Point]:
    """At most `limit` points: groups of neighbours are replaced by their average."""
    points = list(points)
    if len(points) <= limit:
        return points
    size = math.ceil(len(points) / limit)
    out: list[Point] = []
    for start in range(0, len(points), size):
        group = points[start:start + size]
        out.append((sum(t for t, _ in group) / len(group), sum(v for _, v in group) / len(group)))
    return out


def _clock(timestamp: float, span: float) -> str:
    moment = datetime.fromtimestamp(timestamp)
    if span <= 6 * 3600:
        return moment.strftime("%H:%M")
    return moment.strftime("%a %H:%M") if span <= 36 * 3600 else moment.strftime("%a %d")


def _full(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%b %d, %H:%M")


def _number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _segments(points: Sequence[Point], step: float) -> list[list[Point]]:
    segments: list[list[Point]] = []
    for point in points:
        if segments and point[0] - segments[-1][-1][0] <= step * GAP_FACTOR:
            segments[-1].append(point)
        else:
            segments.append([point])
    return segments


def line_chart(points: Sequence[Point], *, since: float, until: float, label: str, unit: str = "", decimals: int = 0,
               low: float | None = None, high: float | None = None, marks: Sequence[tuple[float, str]] = ()) -> Markup:
    """One chart. `since`/`until` are the ends of the time axis; `low`/`high` fix the value axis (otherwise it fits the data from 0);
    `marks` are reference values drawn as a thin line with a name (like "hot" at 75)."""
    if not points:
        return tag("p", "No measurements in this period yet.", cls="muted")
    shown = downsample(sorted(points))
    values = [v for _, v in shown]
    floor = 0.0 if low is None else low
    ceiling = max(values) * 1.1 if high is None else high
    ceiling = max(ceiling, floor + 1)
    ticks = nice_ticks(floor, ceiling)
    y0, y1 = ticks[0], ticks[-1]
    span = max(1.0, until - since)
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x(t: float) -> float:
        return LEFT + max(0.0, min(1.0, (t - since) / span)) * plot_w

    def y(v: float) -> float:
        return TOP + (1 - (max(y0, min(y1, v)) - y0) / (y1 - y0)) * plot_h

    parts: list[Markup] = []
    for tick in ticks:  # the grid and the value labels
        parts.append(tag("line", x1=LEFT, x2=WIDTH - RIGHT, y1=f"{y(tick):.1f}", y2=f"{y(tick):.1f}", cls="grid" if tick != y0 else "base"))
        parts.append(tag("text", _number(tick, 0 if tick == int(tick) else 1), x=LEFT - 8, y=f"{y(tick) + 4:.1f}", cls="axis", text_anchor="end"))
    for fraction in (0, 1 / 3, 2 / 3, 1):  # the time labels
        t = since + span * fraction
        anchor = "start" if fraction == 0 else "end" if fraction == 1 else "middle"
        parts.append(tag("text", _clock(t, span), x=f"{x(t):.1f}", y=HEIGHT - 8, cls="axis", text_anchor=anchor))
    for value, name in marks:
        if y0 < value < y1:
            parts.append(tag("line", x1=LEFT, x2=WIDTH - RIGHT, y1=f"{y(value):.1f}", y2=f"{y(value):.1f}", cls="mark"))
            parts.append(tag("text", name, x=LEFT + 6, y=f"{y(value) - 5:.1f}", cls="axis small"))  # above the line, at the left: the end value is at the right

    step = span / max(1, len(shown) - 1) if len(shown) > 1 else span
    typical = sorted(b[0] - a[0] for a, b in zip(shown, shown[1:]))
    step = typical[len(typical) // 2] if typical else step  # the usual gap between two points
    for segment in _segments(shown, step):
        if len(segment) == 1:
            continue
        line = "M" + " L".join(f"{x(t):.1f},{y(v):.1f}" for t, v in segment)
        area = f"{line} L{x(segment[-1][0]):.1f},{y(y0):.1f} L{x(segment[0][0]):.1f},{y(y0):.1f} Z"
        parts.append(tag("path", d=area, cls="area"))
        parts.append(tag("path", d=line, cls="line"))

    last_t, last_v = shown[-1]
    parts.append(tag("circle", cx=f"{x(last_t):.1f}", cy=f"{y(last_v):.1f}", r=5, cls="dot"))
    parts.append(tag("text", f"{_number(last_v, decimals)}{unit}", x=f"{x(last_t) + 9:.1f}", y=f"{y(last_v) + 4:.1f}", cls="value"))

    width = max(2.0, plot_w / max(1, len(shown)))
    for t, v in shown:  # hover strips: a bigger target than the line itself
        parts.append(tag("rect", tag("title", f"{_full(t)}: {_number(v, decimals)}{unit}"), x=f"{x(t) - width / 2:.1f}", y=TOP, width=f"{width:.1f}",
                         height=plot_h, cls="hit"))
    return tag("svg", *parts, viewBox=f"0 0 {WIDTH} {HEIGHT}", role="img", aria_label=label, cls="chart", preserveAspectRatio="xMidYMid meet")


def hourly_table(points: Sequence[Point], *, unit: str = "", decimals: int = 0, rows: int = 12) -> Markup:
    """The same numbers as a table (the newest few hours), for the "table view" under a chart."""
    if not points:
        return tag("p", "Nothing yet.", cls="muted")
    buckets: dict[int, list[float]] = {}
    for t, v in points:
        buckets.setdefault(int(t // 3600), []).append(v)
    body = []
    for hour in sorted(buckets, reverse=True)[:rows]:
        vals = buckets[hour]
        body.append(tag("tr", tag("td", datetime.fromtimestamp(hour * 3600).strftime("%b %d, %H:00"), cls="num"),
                        tag("td", f"{_number(sum(vals) / len(vals), decimals)}{unit}", cls="num"),
                        tag("td", f"{_number(max(vals), decimals)}{unit}", cls="num")))
    return tag("div", tag("table", tag("thead", tag("tr", tag("th", "Hour"), tag("th", "Average"), tag("th", "Highest"))), tag("tbody", join(body))),
               cls="tablewrap")


# --------------------------------------------------------------------------- bars (the activity page)

BAR_TOP = 22  # room above the bars for the label on the tallest one
BAR_RIGHT = 12
BAR_LABELS = 6  # about this many labels along the bottom, however many bars there are


def _rounded_bar(x: float, width: float, top: float, base: float, radius: float = 4.0) -> str:
    """A bar that is rounded at the top and square where it sits on the baseline."""
    height = base - top
    r = max(0.0, min(radius, width / 2, height))
    if r < 0.5:
        return f"M{x:.1f},{base:.1f} L{x:.1f},{top:.1f} L{x + width:.1f},{top:.1f} L{x + width:.1f},{base:.1f} Z"
    return (f"M{x:.1f},{base:.1f} L{x:.1f},{top + r:.1f} Q{x:.1f},{top:.1f} {x + r:.1f},{top:.1f} L{x + width - r:.1f},{top:.1f} "
            f"Q{x + width:.1f},{top:.1f} {x + width:.1f},{top + r:.1f} L{x + width:.1f},{base:.1f} Z")


def bar_chart(labels: Sequence[str], series: Sequence[tuple[str, str, Sequence[float]]], *, label: str, tips: Sequence[str] | None = None,
              unit: str = "", decimals: int = 0, label_every: int | None = None) -> Markup:
    """Bars side by side. `series` is [(name, css class, values)] with one value per label; with two series the bars of each label stand
    together. The tallest bar of the chart carries its number; every bar has a tooltip. Colours come from the stylesheet, by the css class."""
    count = len(labels)
    if not count or not series or not any(v for _, _, values in series for v in values):
        return tag("p", "Nothing in this period yet.", cls="muted")
    peak = max(v for _, _, values in series for v in values)
    ticks = nice_ticks(0, peak * 1.05)
    top_value = ticks[-1]
    plot_w, plot_h = WIDTH - LEFT - BAR_RIGHT, HEIGHT - BAR_TOP - BOTTOM
    base = BAR_TOP + plot_h
    slot = plot_w / count
    group = slot * 0.74
    gap = 2.0 if len(series) > 1 else 0.0  # a thin gap of background between the bars that stand together
    bar_w = max(1.5, (group - gap * (len(series) - 1)) / len(series))
    every = label_every or max(1, math.ceil(count / BAR_LABELS))

    def y(value: float) -> float:
        return BAR_TOP + (1 - value / top_value) * plot_h

    parts: list[Markup] = []
    for tick in ticks:
        parts.append(tag("line", x1=LEFT, x2=WIDTH - BAR_RIGHT, y1=f"{y(tick):.1f}", y2=f"{y(tick):.1f}", cls="grid" if tick else "base"))
        parts.append(tag("text", _number(tick, 0 if tick == int(tick) else 1), x=LEFT - 8, y=f"{y(tick) + 4:.1f}", cls="axis", text_anchor="end"))
    for index, text in enumerate(labels):
        if index % every == 0:
            parts.append(tag("text", text, x=f"{LEFT + slot * (index + 0.5):.1f}", y=HEIGHT - 8, cls="axis", text_anchor="middle"))
    best: tuple[float, float, float] | None = None  # (value, x centre, y top) of the tallest bar
    for s, (_, css, values) in enumerate(series):
        for index, value in enumerate(values):
            if value <= 0:
                continue
            x = LEFT + slot * index + (slot - group) / 2 + s * (bar_w + gap)
            parts.append(tag("path", d=_rounded_bar(x, bar_w, y(value), base), cls=f"bar {css}"))
            if best is None or value > best[0]:
                best = (value, x + bar_w / 2, y(value))
    if best is not None:
        anchor = "end" if best[1] > WIDTH - 60 else "start" if best[1] < LEFT + 30 else "middle"
        parts.append(tag("text", f"{_number(best[0], decimals)}{unit}", x=f"{best[1]:.1f}", y=f"{best[2] - 6:.1f}", cls="value", text_anchor=anchor))
    for index, text in enumerate(labels):  # hover strips: a bigger target than the bar itself
        words = (tips[index] if tips else text)
        said = ", ".join(f"{name} {_number(values[index], decimals)}{unit}" for name, _, values in series)
        parts.append(tag("rect", tag("title", f"{words}: {said}"), x=f"{LEFT + slot * index:.1f}", y=BAR_TOP, width=f"{slot:.1f}", height=f"{plot_h:.1f}", cls="hit"))
    return tag("svg", *parts, viewBox=f"0 0 {WIDTH} {HEIGHT}", role="img", aria_label=label, cls="chart", preserveAspectRatio="xMidYMid meet")


def bar_table(labels: Sequence[str], series: Sequence[tuple[str, str, Sequence[float]]], *, first: str = "Day", decimals: int = 0, unit: str = "") -> Markup:
    """The same numbers as a table (newest first), for the "table view" under a chart."""
    head = tag("tr", tag("th", first), *(tag("th", name) for name, _, _ in series))
    body = [tag("tr", tag("td", text), *(tag("td", f"{_number(values[i], decimals)}{unit}", cls="num") for _, _, values in series))
            for i, text in reversed(list(enumerate(labels)))]
    return tag("div", tag("table", tag("thead", head), tag("tbody", *body)), cls="tablewrap")


def legend(items: Sequence[tuple[str, str, str]]) -> Markup:
    """A key for a chart with more than one series: [(name, css class, total in words)]. Each swatch is drawn in the series' own colour."""
    return tag("ul", *(tag("li", tag("svg", tag("rect", width=12, height=12, rx=3, cls=f"bar {css}"), viewBox="0 0 12 12", width=12, height=12, aria_hidden="true"),
                           tag("span", name), tag("span", total, cls="muted")) for name, css, total in items), cls="legend")


ROW = 28
NAME_W = 190
HBAR_RIGHT = 70


def hbar_chart(rows: Sequence[tuple[str, int]], *, label: str, css: str = "messages") -> Markup:
    """One bar per row, longest at the top: [(name, number)]. The number sits at the end of every bar; the full name is in the tooltip."""
    if not rows:
        return tag("p", "Nothing in this period yet.", cls="muted")
    peak = max(n for _, n in rows) or 1
    height = ROW * len(rows) + 8
    plot_w = WIDTH - NAME_W - HBAR_RIGHT
    parts: list[Markup] = []
    for index, (name, number) in enumerate(rows):
        y = 4 + ROW * index
        shown = name if len(name) <= 19 else name[:18] + "…"
        length = max(3.0, plot_w * number / peak)
        parts.append(tag("text", shown, x=NAME_W - 10, y=f"{y + 17:.1f}", cls="axis", text_anchor="end"))
        parts.append(tag("rect", x=NAME_W, y=y + 4, width=f"{length:.1f}", height=ROW - 10, rx=4, cls=f"bar {css}"))
        parts.append(tag("text", f"{number:,}", x=f"{NAME_W + length + 8:.1f}", y=f"{y + 17:.1f}", cls="value"))
        parts.append(tag("rect", tag("title", f"{name}: {number:,}"), x=0, y=y, width=WIDTH, height=ROW, cls="hit"))
    return tag("svg", *parts, viewBox=f"0 0 {WIDTH} {height}", role="img", aria_label=label, cls="chart rows", preserveAspectRatio="xMidYMid meet")
