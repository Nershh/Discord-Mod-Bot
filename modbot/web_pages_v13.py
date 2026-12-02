"""The dashboard pages that came with version 13: the server's activity page, temporary roles, and the status text. Like web_pages.py,
everything here takes plain data and returns text, and every piece of text goes through `tag()`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from . import activity_engine as act
from . import status_engine as status
from . import web_charts as charts
from .web_engine import Markup, join, tag
from .web_pages import hidden_csrf, page, tile, when


def _head(title: str, subtitle: str, guild_id: int | None = None, *extra: Any) -> Markup:
    back = tag("a", "← Back to the server", href=f"/servers/{guild_id}", cls="btn quiet") if guild_id is not None else ""
    return tag("div", tag("h1", title), tag("span", subtitle, cls="muted"), tag("span", cls="spacer"), *extra, back, cls="page-head")


# --------------------------------------------------------------------------- activity


@dataclass
class ActivityView:
    guild_id: int
    guild_name: str
    range_key: str
    summary: act.Summary
    channels: list[tuple[str, int]] = field(default_factory=list)  # (channel name, messages), busiest first
    loaded: bool = True  # the part of the bot that counts is running


def _card(title: str, note: str, figure: Markup, table: Markup | str = "", key: Markup | str = "") -> Markup:
    more = tag("details", tag("summary", "Show the numbers"), table, cls="more") if table else ""
    return tag("div", tag("h3", title), tag("p", note, cls="help") if note else "", key, figure, more, cls="card")


def activity_page(view: ActivityView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    key, words, days, per_bar = act.range_for(view.range_key)
    summary = view.summary
    base = f"/servers/{view.guild_id}/activity"
    buttons = [tag("a", label, href=f"{base}?range={k}", cls="btn" if k == key else "btn quiet", aria_current="true" if k == key else None)
               for k, label, *_ in act.RANGES]
    head = _head("Activity", f"{view.guild_name} · {words.lower()}", view.guild_id, *buttons)
    if not view.loaded:
        return page("Activity", join([head, tag("div", tag("h2", "Counting is switched off"),
                                               tag("p", "The part of the bot that counts messages, joins and voice time isn't loaded.", cls="muted"), cls="card")]),
                    active="servers", csrf=csrf, flashes=flashes)
    if not summary.has_numbers:
        empty = tag("div", tag("h2", "No numbers yet"),
                    tag("p", "The bot started counting when it was updated to this version. Messages, people joining and leaving, and time in voice channels "
                             "show up here as they happen, so come back in a little while.", cls="muted"), cls="card")
        return page("Activity", join([head, empty]), active="servers", csrf=csrf, flashes=flashes, refresh=120)

    unit_word = "day" if per_bar == 1 else "week"
    tiles = tag("div", tile("Messages", f"{summary.messages:,}"), tile("People joined", f"{summary.joins:,}"), tile("People left", f"{summary.leaves:,}"),
                tile("Time in voice", act.hours_text(summary.voice_seconds)), cls="grid tiles")
    since = ""
    if summary.earliest is not None and summary.earliest > summary.first_day:
        since = tag("div", f"Counting began on {summary.earliest:%b} {summary.earliest.day}, so the days before that are empty.", cls="notice warn", role="status")

    bars = summary.bars
    messages = [("Messages", "messages", bars.messages)]
    people = [("Joined", "joins", bars.joins), ("Left", "leaves", bars.leaves)]
    voice = [("Hours in voice", "voice", bars.voice_hours)]
    first = "Day" if per_bar == 1 else "Week of"
    every = None
    daily = _card(f"Messages per {unit_word}", "People's messages only; bots and webhooks aren't counted.",
                  charts.bar_chart(bars.labels, messages, label=f"Messages per {unit_word}", tips=bars.tips, label_every=every),
                  charts.bar_table(bars.tips, messages, first=first))
    hours = _card("Busiest hours of the day", "Messages added up for each hour of the day, in the bot's own time zone.",
                  charts.bar_chart([act.hour_label(h) for h in range(24)], [("Messages", "messages", summary.by_hour)], label="Messages by hour of the day",
                                   label_every=6),
                  charts.bar_table([act.hour_label(h) for h in range(24)], [("Messages", "messages", summary.by_hour)], first="Hour"))
    legend = charts.legend([("Joined", "joins", f"{summary.joins:,}"), ("Left", "leaves", f"{summary.leaves:,}")])
    joins = _card(f"People joining and leaving per {unit_word}", "Bots aren't counted. Someone who leaves and comes back counts each time.",
                  charts.bar_chart(bars.labels, people, label=f"People joining and leaving per {unit_word}", tips=bars.tips),
                  charts.bar_table(bars.tips, people, first=first), legend)
    voice_card = _card(f"Time in voice channels per {unit_word}", "Everyone in a voice channel (except the AFK one) added together, in hours. Time while the bot was off isn't counted.",
                       charts.bar_chart(bars.labels, voice, label=f"Hours in voice channels per {unit_word}", tips=bars.tips, unit=" h", decimals=1),
                       charts.bar_table(bars.tips, voice, first=first, decimals=1, unit=" h"))
    top = _card("Busiest channels", f"Messages in each channel over {words.lower()}. Threads count for the channel they're in.",
                charts.hbar_chart(view.channels, label="Busiest channels"),
                tag("div", tag("table", tag("thead", tag("tr", tag("th", "Channel"), tag("th", "Messages"))),
                               tag("tbody", *(tag("tr", tag("td", name), tag("td", f"{n:,}", cls="num")) for name, n in view.channels))), cls="tablewrap")
                if view.channels else "")
    note = tag("p", f"Only counts are kept (how many, and when), never who said something or what was said, and they are kept for {act.KEEP_DAYS} days. "
                    "They are saved once a minute.", cls="help page-note")
    return page("Activity", join([head, since, tiles, tag("div", daily, hours, cls="grid charts gap"), tag("div", joins, voice_card, cls="grid charts gap"),
                                  tag("div", top, cls="gap"), note]),
                active="servers", csrf=csrf, flashes=flashes, refresh=120)


# --------------------------------------------------------------------------- temporary roles


@dataclass
class TempRoleLine:
    user_id: int
    user: str
    role_id: int
    role: str
    gone: bool  # the role was deleted
    ends: int
    given_by: str
    reason: str
    here: bool  # the member is in the server right now


@dataclass
class TempRolesView:
    guild_id: int
    guild_name: str
    lines: list[TempRoleLine] = field(default_factory=list)
    loaded: bool = True


def temproles_page(view: TempRolesView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    head = _head("Temporary roles", view.guild_name, view.guild_id)
    if not view.loaded:
        return page("Temporary roles", join([head, tag("div", tag("h2", "Temporary roles are switched off"),
                                                        tag("p", "That part of the bot isn't loaded.", cls="muted"), cls="card")]), active="servers", csrf=csrf, flashes=flashes)
    how = tag("p", "Give one in Discord with ", tag("code", "/temprole give @member @Role 7d"), ". The role takes itself away when the time is up, even if the bot restarts "
              "in between. Someone who leaves and comes back keeps it for the time that was left.", cls="help")
    if view.lines:
        rows = []
        for line in view.lines:
            remove = tag("form", hidden_csrf(csrf), tag("input", type_="hidden", name="user", value=str(line.user_id)),
                         tag("input", type_="hidden", name="role", value=str(line.role_id)),
                         tag("button", "Remove", type_="submit", cls="quiet", aria_label=f"Take {line.role} from {line.user} now"),
                         method="post", action=f"/servers/{view.guild_id}/temproles/remove", cls="inline-form")
            who = tag("div", tag("strong", line.user), "" if line.here else tag("span", " (not in the server)", cls="faint"))
            what = tag("div", line.role, tag("span", " (deleted)", cls="faint") if line.gone else "")
            ends = tag("div", f"ends {when(line.ends)}")
            why = tag("div", f"by {line.given_by}" + (f" · {line.reason}" if line.reason else ""), cls="faint small")
            rows.append(tag("tr", tag("td", who, what, ends, why), tag("td", remove)))
        table = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Member, role and end", "")))), tag("tbody", *rows)), cls="tablewrap")
        body: Any = tag("section", tag("h2", f"{len(view.lines)} temporary role{'s' if len(view.lines) != 1 else ''}"), table, cls="card")
    else:
        body = tag("section", tag("h2", "Nobody has a temporary role right now"), cls="card")
    return page("Temporary roles", join([head, how, body]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- the status text


@dataclass
class StatusView:
    config: status.StatusConfig
    now_showing: str  # what Discord shows next to the bot right now ("Watching the server · /help")
    values: dict[str, str] = field(default_factory=dict)  # what was typed, when the form is drawn again after a mistake
    preview: list[str] = field(default_factory=list)  # each message with its placeholders filled in
    typos: list[str] = field(default_factory=list)


def status_page(view: StatusView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    config = view.config
    typed = view.values
    enabled = typed.get("enabled", "on" if config.enabled else "") == "on" if typed else config.enabled
    kind = typed.get("kind", config.kind)
    seconds = typed.get("seconds", str(config.seconds))
    messages = typed.get("messages", "\n".join(config.messages))
    head = _head("Status text", "the words next to the bot's name")
    right_now = tag("section", tag("h2", "Right now"), tag("p", tag("strong", view.now_showing)),
                    tag("p", "It rotates through your messages." if config.rotating else
                        "It shows the usual text, because rotating is off or there are no messages yet.", cls="muted"), cls="card")
    placeholders = tag("ul", *(tag("li", tag("code", name), f" — {words}") for name, words in status.PLACEHOLDERS), cls="plain")
    form = tag(
        "form", hidden_csrf(csrf),
        tag("div",
            tag("label", tag("span", "Rotate through my messages"), tag("span", tag("input", type_="checkbox", name="enabled", checked=enabled), cls="switch")),
            tag("label", "Show it as", tag("select", *(tag("option", word, value=key, selected=key == kind) for key, word in status.KINDS), name="kind")),
            tag("label", "Change every (seconds)", tag("input", type_="number", name="seconds", min=str(status.MIN_SECONDS), max=str(status.MAX_SECONDS), value=seconds, required=True)),
            cls="filters"),
        tag("label", f"Messages: one per line, up to {status.MAX_MESSAGES}", tag("textarea", messages, name="messages", rows="8", maxlength=str(status.MAX_MESSAGES * (status.MAX_LENGTH + 2)),
                                                                             placeholder="Watching {servers} servers\n{members} people\n/help for commands")),
        tag("p", f"Each message can be up to {status.MAX_LENGTH} characters. You can use:", cls="help"), placeholders,
        tag("p", f"Discord only lets a bot change its status about 5 times every 20 seconds, so {status.MIN_SECONDS} seconds is the quickest it can go. "
                 "With only one message, or with it switched off, the bot shows the usual text and doesn't change.", cls="help page-note"),
        tag("div", tag("button", "Save", type_="submit"), cls="actions"),
        method="post", action="/status")
    warning = tag("div", "These look like placeholders but aren't known: " + ", ".join(view.typos) + ". They will be shown exactly as typed.", cls="notice warn", role="status") if view.typos else ""
    settings = tag("section", tag("h2", "Messages"), form, cls="card")
    preview = ""
    if view.preview:
        preview = tag("section", tag("h2", "How it will look"), tag("p", "With the placeholders filled in right now:", cls="help"),
                      tag("ol", *(tag("li", f"{status.kind_word(config.kind)} {text}") for text in view.preview), cls="queue"), cls="card")
    return page("Status text", join([head, right_now, warning, settings, preview]), active="status", csrf=csrf, flashes=flashes)

