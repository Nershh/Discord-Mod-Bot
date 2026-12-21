"""The dashboard pages that came with version 10: the case browser, the change history, Health, Backups and Music. Like web_pages.py,
everything here takes plain data and returns text, and every piece of text goes through `tag()`."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from . import web_cases as cases
from . import web_charts as charts
from .web_engine import Markup, join, tag
from .web_pages import hidden_csrf, page, tile, when

# --------------------------------------------------------------------------- the case browser


@dataclass
class CaseLine:
    number: int
    action: str
    user_id: int
    user: str
    moderator_id: int
    moderator: str
    reason: str
    created_at: int
    active: bool


@dataclass
class CasesView:
    guild_id: int
    guild_name: str
    filter: cases.CaseFilter
    actions: list[str]
    lines: list[CaseLine]
    total: int
    problems: list[str] = field(default_factory=list)
    member_name: str = ""  # who the page is about when it is filtered to one member
    member_counts: dict[str, int] = field(default_factory=dict)


def _pager(base: str, flt: cases.CaseFilter, total: int) -> Markup:
    last = cases.pages_for(total)
    if last <= 1:
        return Markup("")

    def link(label: str, number: int, enabled: bool) -> Markup:
        query = flt.query(number)
        return tag("a", label, href=f"{base}?{query}" if query else base, cls="btn quiet") if enabled else tag("span", label, cls="btn quiet disabled", aria_disabled="true")

    return tag("div", link("← Newer", flt.page - 1, flt.page > 1), tag("span", f"Page {flt.page} of {last}", cls="muted"),
               link("Older →", flt.page + 1, flt.page < last), cls="actions pager")


def cases_page(view: CasesView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/cases"
    flt = view.filter
    title = f"Cases of {view.member_name}" if view.member_name else "Cases"
    head = tag("div", tag("h1", title), tag("span", f"{view.guild_name} · {view.total:,} found", cls="muted"), tag("span", cls="spacer"),
               tag("a", "← Back to the server", href=f"/servers/{view.guild_id}#cases", cls="btn quiet"), cls="page-head")
    form = tag(
        "form",
        tag("label", "Member", tag("input", type_="text", name="user", value=str(flt.user_id or ""), placeholder="member id", maxlength="40")),
        tag("label", "Moderator", tag("input", type_="text", name="mod", value=str(flt.moderator_id or ""), placeholder="moderator id", maxlength="40")),
        tag("label", "Action", tag("select", tag("option", "Any", value="", selected=not flt.action),
                                   *(tag("option", name, value=name, selected=name == flt.action) for name in view.actions), name="action")),
        tag("label", "Reason contains", tag("input", type_="text", name="q", value=flt.text, maxlength="100", placeholder="a word in the reason")),
        tag("button", "Search", type_="submit", cls="quiet"),
        tag("a", "Clear", href=base, cls="btn quiet") if flt.narrowed else "",
        method="get", action=base, cls="filters")
    notes = join(tag("div", problem, cls="notice error", role="alert") for problem in view.problems)
    summary: Any = ""
    if view.member_counts:
        summary = tag("div", *(tag("span", f"{name}", tag("span", f"{count}", cls="pill none"), cls="chip") for name, count in view.member_counts.items()), cls="chips gap")
    if view.lines:
        def person(user_id: int, name: str, key: str) -> Markup:
            return tag("a", name, href=f"{base}?{key}={user_id}")

        rows = [tag("tr", tag("td", f"#{c.number}", cls="num"), tag("td", c.action + ("" if c.active else " (ended)")),
                    tag("td", person(c.user_id, c.user, "user")), tag("td", person(c.moderator_id, c.moderator, "mod")),
                    tag("td", c.reason or "—", cls="reason"), tag("td", when(c.created_at), cls="num")) for c in view.lines]
        table = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Case", "Action", "Member", "Moderator", "Reason", "When")))),
                               tag("tbody", *rows)), cls="tablewrap")
    else:
        table = tag("p", "No cases match.", cls="muted")
    export_query = flt.query(1)
    export = tag("a", "⬇️ Download all of these as a spreadsheet (CSV)", href=f"{base}.csv" + (f"?{export_query}" if export_query else ""), cls="btn quiet") if view.total else ""
    body = tag("div", notes, tag("div", form, summary, cls="card"), tag("div", table, _pager(base, flt, view.total), tag("div", export, cls="actions"), cls="card gap"))
    return page("Cases", join([head, body]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- what was done on the website

KIND_LABELS = {"login": "Sign-in", "lockout": "Lock-out", "logout": "Sign-out", "settings": "Settings", "restart": "Restart", "backup": "Backup",
               "download": "Download", "update": "Update", "restore": "Restore", "music": "Music", "status": "Status text", "temprole": "Temporary role",
               "moderation": "Moderation", "message": "Message", "giveaway": "Giveaways and polls"}
HISTORY_PAGE = 50


def history_page(rows: Sequence[dict], total: int, number: int, kind: str, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    kinds = tag("div", tag("a", "Everything", href="/history", cls="btn quiet" if kind else "btn"),
                *(tag("a", label, href=f"/history?kind={key}", cls="btn" if key == kind else "btn quiet") for key, label in KIND_LABELS.items()), cls="actions")
    head = tag("div", tag("h1", "History"), tag("span", f"what was done on this website · {total:,} entries", cls="muted"), cls="page-head")
    if rows:
        body_rows = []
        for row in rows:
            summary: Any = row["summary"]
            if row.get("detail"):
                summary = tag("details", tag("summary", row["summary"]), tag("pre", row["detail"], cls="detail"), cls="more")
            body_rows.append(tag("tr", tag("td", when(row["at"]), cls="num"), tag("td", tag("span", KIND_LABELS.get(row["kind"], row["kind"]), cls="pill none")),
                                 tag("td", summary), tag("td", row.get("address") or "", cls="num faint")))
        table = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("When", "What", "Details", "From")))), tag("tbody", *body_rows)), cls="tablewrap")
    else:
        table = tag("p", "Nothing has been done here yet.", cls="muted")
    last = max(1, -(-total // HISTORY_PAGE))
    suffix = f"&kind={kind}" if kind else ""
    pager = tag("div", tag("a", "← Newer", href=f"/history?page={number - 1}{suffix}", cls="btn quiet") if number > 1 else "",
                tag("span", f"Page {number} of {last}", cls="muted"),
                tag("a", "Older →", href=f"/history?page={number + 1}{suffix}", cls="btn quiet") if number < last else "", cls="actions") if last > 1 else ""
    note = tag("p", "Sign-ins (with the address they came from), lock-outs, settings that were changed (before and after), restarts, backups, downloads, "
                    "updates and music controls. The newest 2,000 entries are kept.", cls="help")
    return page("History", join([head, note, kinds, tag("div", table, pager, cls="card gap")]), active="history", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- Raspberry Pi health

SLOWEST_SHOWN = 15
TIMING_DAYS = 7
RANGES = (("24h", "Last 24 hours", 24 * 3600), ("7d", "Last 7 days", 7 * 86400))


@dataclass
class HealthView:
    range_key: str
    now: float
    samples: list[dict]
    errors: list[dict]
    sampling: bool  # is the bot taking measurements at all (the dashboard is on, so yes unless this computer can't be measured)
    timings: list[dict] = field(default_factory=list)  # one row per command: command, calls, errors, total_ms, max_ms (slowest average first)
    timing_days: int = 7


def _series(samples: Sequence[dict], key: str) -> list[charts.Point]:
    return [(float(s["at"]), float(s[key])) for s in samples if s.get(key) is not None]


def _ratio(samples: Sequence[dict], used: str, total: str) -> list[charts.Point]:
    return [(float(s["at"]), 100.0 * float(s[used]) / float(s[total])) for s in samples if s.get(used) is not None and s.get(total)]


def _panel(title: str, note: str, points: Sequence[charts.Point], since: float, until: float, **options: Any) -> Markup:
    figure = charts.line_chart(points, since=since, until=until, label=title, **options)
    table = tag("details", tag("summary", "Show the numbers"),
                charts.hourly_table(points, unit=options.get("unit", ""), decimals=options.get("decimals", 0)), cls="more") if points else ""
    return tag("div", tag("h3", title), tag("p", note, cls="help") if note else "", figure, table, cls="card")


def health_page(view: HealthView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    seconds = next((s for key, _, s in RANGES if key == view.range_key), RANGES[0][2])
    since, until = view.now - seconds, view.now
    shown = [s for s in view.samples if s["at"] >= since]
    head = tag("div", tag("h1", "Health"), tag("span", "of the computer the bot runs on", cls="muted"), tag("span", cls="spacer"),
               *(tag("a", label, href=f"/health?range={key}", cls="btn" if key == view.range_key else "btn quiet") for key, label, _ in RANGES), cls="page-head")
    if not shown:
        body: Any = tag("div", tag("h2", "No measurements yet"),
                        tag("p", "The bot writes down the temperature, memory, disk space and load once a minute, starting a minute after it starts. "
                                 "Come back in a few minutes." if view.sampling else
                                 "This computer doesn't report them (this works on a Raspberry Pi or any Linux computer).", cls="muted"), cls="card")
    else:
        latest = shown[-1]
        tiles = []
        if latest.get("temp_c") is not None:
            tiles.append(("Temperature", f"{latest['temp_c']:.0f} °C"))
        if latest.get("mem_used_mb") is not None and latest.get("mem_total_mb"):
            tiles.append(("Memory", f"{100 * latest['mem_used_mb'] / latest['mem_total_mb']:.0f}%"))
        if latest.get("disk_used_gb") is not None and latest.get("disk_total_gb"):
            tiles.append(("Disk", f"{100 * latest['disk_used_gb'] / latest['disk_total_gb']:.0f}%"))
        if latest.get("load1") is not None:
            tiles.append(("Load", f"{latest['load1']:.2f}"))
        warning = ""
        if any(s.get("throttled") for s in shown):
            warning = tag("div", "At some point in this period the Raspberry Pi reported a power or heat problem (the power supply was too weak, or the processor "
                                 "slowed itself down). Check the power supply and the cooling.", cls="notice warn", role="alert")
        load_top = max((v for _, v in _series(shown, "load1")), default=1.0)
        panels = [
            _panel("Processor temperature", "Above 60 °C is warm and above 75 °C is hot; a Raspberry Pi slows itself down from about 80 °C.",
                   _series(shown, "temp_c"), since, until, unit=" °C", low=20, high=90, marks=((60, "warm"), (75, "hot"))),
            _panel("Memory in use", "Memory the system can't give back. A bot that keeps growing here may have a leak.",
                   _ratio(shown, "mem_used_mb", "mem_total_mb"), since, until, unit="%", low=0, high=100),
            _panel("Disk in use", "The disk the bot's data folder is on.", _ratio(shown, "disk_used_gb", "disk_total_gb"), since, until, unit="%", low=0, high=100),
            _panel("Load", "How busy the processor is (1 minute). A Raspberry Pi 5 has 4 cores: 4 means all of them are fully busy.",
                   _series(shown, "load1"), since, until, decimals=1, low=0, high=max(4.5, load_top * 1.1), marks=((4, "4 cores"),)),
        ]
        body = join([warning, tag("div", *(tile(label, value) for label, value in tiles), cls="grid tiles"), tag("div", *panels, cls="grid charts gap")])
    errors = _errors_card(view.errors)
    return page("Health", join([head, body, _slow_card(view.timings, view.timing_days), errors]), active="health", csrf=csrf, flashes=flashes, refresh=60)


SLOW_MS = 2500  # Discord wants a first answer within 3 seconds


def _seconds(milliseconds: float) -> str:
    return f"{milliseconds / 1000:.1f} s" if milliseconds >= 1000 else f"{milliseconds:.0f} ms"


def _slow_card(timings: Sequence[dict], days: int) -> Markup:
    shown = list(timings)[:SLOWEST_SHOWN]
    head = tag("h2", f"Slowest commands (last {days} days)")
    if not shown:
        return tag("div", head, tag("p", "Nothing has been timed yet. Every slash command is timed from now on.", cls="muted"), cls="card gap")
    rows = []
    for row in shown:
        average = row["total_ms"] / row["calls"]
        warn = tag("span", "near Discord's 3 second limit", cls="pill off") if row["max_ms"] >= SLOW_MS else ""
        rows.append(tag("tr", tag("td", tag("code", f"/{row['command']}")), tag("td", f"{row['calls']:,}", cls="num"), tag("td", _seconds(average), cls="num"),
                        tag("td", _seconds(row["max_ms"]), cls="num"), tag("td", str(row["errors"]) if row["errors"] else "—", cls="num"), tag("td", warn)))
    return tag("div", head,
               tag("p", "Slowest on average first. A command has to show a first answer within 3 seconds; one that says “thinking…” first and then works "
                        "for a while is fine, so look at the ones marked below.", cls="help"),
               tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Command", "Used", "Average", "Slowest", "Failed", "")))), tag("tbody", *rows)), cls="tablewrap"),
               cls="card gap")


def _errors_card(errors: Sequence[dict]) -> Markup:
    if not errors:
        return tag("div", tag("h2", "Commands that failed"), tag("p", "None lately. 🎉", cls="muted"), cls="card gap")
    rows = [tag("tr", tag("td", when(e["at"]), cls="num"), tag("td", tag("code", f"/{e['command']}")), tag("td", e["error"]),
                tag("td", tag("details", tag("summary", "Details"), tag("pre", e.get("detail") or "", cls="detail"), cls="more"))) for e in errors]
    return tag("div", tag("h2", "Commands that failed"), tag("p", "Slash commands that stopped with an unexpected error (not the ordinary “you can't do that” answers).", cls="help"),
               tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("When", "Command", "Error", "")))), tag("tbody", *rows)), cls="tablewrap"), cls="card gap")


# --------------------------------------------------------------------------- backups


@dataclass
class BackupLine:
    name: str
    made: datetime | None
    size: str


@dataclass
class BackupsView:
    lines: list[BackupLine]
    restore_allowed: bool
    restore_note: str
    waiting: str = ""  # the name of a backup that is staged and will be put back at the next start
    folder_ok: bool = True
    safety_copies: list[str] = field(default_factory=list)
    dm_on: bool | None = None  # the private message with the newest backup: on/off (None: the backup part of the bot isn't loaded)
    dm_note: str = ""  # "Last updated 3 h ago"


def backups_page(view: BackupsView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    head = tag("div", tag("h1", "Backups"), tag("span", cls="spacer"),
               tag("form", hidden_csrf(csrf), tag("button", "🗄️ Back up now", type_="submit"), method="post", action="/backup/now", cls="inline-form"), cls="page-head")
    parts: list[Any] = []
    if view.waiting:
        parts.append(tag("div", tag("strong", f"{view.waiting} will be put back when the bot starts next."), " ",
                         tag("form", hidden_csrf(csrf), tag("button", "Cancel that", cls="quiet", type_="submit"), method="post", action="/backups/cancel", cls="inline-form"),
                         cls="notice warn", role="status"))
    if not view.folder_ok:
        parts.append(tag("div", "The database isn't a file on disk, so there are no backups.", cls="card muted"))
    elif not view.lines:
        parts.append(tag("div", tag("h2", "No backups yet"), tag("p", "Press “Back up now”. The bot also makes one every night by itself.", cls="muted"), cls="card"))
    else:
        rows = []
        for line in reversed(view.lines):
            actions = [tag("a", "Download", href=f"/backups/download?name={line.name}", cls="btn quiet")]
            if view.restore_allowed:
                actions.append(tag("a", "Restore…", href=f"/backups/restore?name={line.name}", cls="btn danger"))
            rows.append(tag("tr", tag("td", line.made.strftime("%b %d, %Y %H:%M") if line.made else line.name, cls="num"), tag("td", line.size, cls="num"),
                            tag("td", tag("code", line.name)), tag("td", tag("div", *actions, cls="actions tight"))))
        parts.append(tag("div", tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Made", "Size", "File", "")))), tag("tbody", *rows)), cls="tablewrap"),
                         tag("p", "A downloaded backup holds every member's data from every server: keep it private.", cls="help"), cls="card"))
    if view.dm_on is not None:
        words = ("Every night's backup is sent to you in one private message. The bot edits that same message with the newest backup, so you don't get a new "
                 "message each day. If you delete it, the next night sends a fresh one." if view.dm_on else
                 "The nightly backup is not sent to you. Switch it on to get one private message that the bot edits with the newest backup every night.")
        parts.append(tag("div", tag("h3", f"Backup message to you: {'on' if view.dm_on else 'off'}"), tag("p", words, cls="muted"),
                         *( [tag("p", view.dm_note, cls="help")] if view.dm_note else [] ),
                         tag("form", hidden_csrf(csrf), tag("input", type_="hidden", name="on", value="0" if view.dm_on else "1"),
                             tag("button", "Switch it off" if view.dm_on else "Switch it on", cls="quiet" if view.dm_on else "", type_="submit"),
                             method="post", action="/backups/dm", cls="inline-form"), cls="card gap"))
    if not view.restore_allowed:
        parts.append(tag("div", tag("h3", "Putting a backup back"), tag("p", view.restore_note, cls="muted"), cls="card gap"))
    if view.safety_copies:
        parts.append(tag("div", tag("h3", "Kept from before a restore"), tag("p", "Every restore keeps the database it replaced (the last 3). They are in the data folder: " + ", ".join(view.safety_copies) + ".", cls="muted"), cls="card gap"))
    return page("Backups", join([head, *parts]), active="backups", csrf=csrf, flashes=flashes)


def restore_page(name: str, made: datetime | None, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    when_text = made.strftime("%b %d, %Y at %H:%M") if made else name
    body = tag("div", tag("h2", f"Put back the backup from {when_text}?"),
               tag("p", "Everything that happened after that backup is lost: new cases, coins, XP, settings changes, everything the bot saved since. "
                        "Before anything is replaced, a backup of the data as it is now is made, and the database that is replaced is kept too (the last 3 are kept), "
                        "so this can be undone."),
               tag("p", "The bot restarts to do it. It is offline for about 20 seconds, and music that is playing stops. Everybody has to sign in again."),
               tag("form", hidden_csrf(csrf), tag("input", type_="hidden", name="name", value=name),
                   tag("label", "Type RESTORE to confirm", for_="confirm"),
                   tag("input", type_="text", id="confirm", name="confirm", autocomplete="off", required=True, placeholder="RESTORE"),
                   tag("div", tag("button", "Put this backup back and restart", cls="danger", type_="submit"), tag("a", "No, go back", href="/backups", cls="btn quiet"), cls="actions"),
                   method="post", action="/backups/restore", cls="stack"), cls="card")
    return page("Restore", tag("div", tag("h1", "Restore a backup"), body), active="backups", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- music


@dataclass
class MusicGuild:
    id: int
    name: str
    title: str  # "" when nothing is playing right now
    requester: str
    paused: bool
    volume: int
    loop: str
    elapsed: str
    length: str
    queue: list[str]
    queue_total: int
    channel: str = ""


def music_page(guilds: Sequence[MusicGuild], csrf: str, flashes: Sequence[tuple[str, str]] = (), step: int = 10) -> str:
    head = tag("div", tag("h1", "Music"), tag("span", "what the bot is playing in each server", cls="muted"), tag("span", "Updates by itself every 10 seconds", cls="muted small"),
               cls="page-head")
    if not guilds:
        body: Any = tag("div", tag("h2", "Nothing is playing"), tag("p", "Start a song in Discord with `/music play` and it shows up here.", cls="muted"), cls="card")
    else:
        cards = []
        for g in guilds:
            def button(label: str, action: str, *, quiet: bool = True, **extra: str) -> Markup:
                return tag("form", hidden_csrf(csrf), *(tag("input", type_="hidden", name=k, value=v) for k, v in extra.items()),
                           tag("button", label, cls="quiet" if quiet else None, type_="submit"), method="post", action=f"/music/{g.id}/{action}", cls="inline-form")

            if g.title:
                playing = tag("div", tag("div", ("⏸️ " if g.paused else "🎶 ") + g.title, cls="name"),
                              tag("div", f"{g.elapsed} of {g.length}" + (f" · asked by {g.requester}" if g.requester else ""), cls="muted small"))
                controls = tag("div", button("▶️ Resume" if g.paused else "⏸️ Pause", "resume" if g.paused else "pause", quiet=False), button("⏭️ Skip", "skip"),
                               button("🔉 Quieter", "quieter"), button("🔊 Louder", "louder"), button("⏹️ Stop", "stop"), cls="actions")
            else:
                playing = tag("div", "Connected, waiting for a song" if g.queue_total else "Connected, nothing playing", cls="muted")
                controls = tag("div", button("⏹️ Make the bot leave", "stop"), cls="actions")
            queue = (tag("ol", *(tag("li", item) for item in g.queue), cls="queue") if g.queue else "")
            more = tag("p", f"…and {g.queue_total - len(g.queue)} more", cls="muted small") if g.queue_total > len(g.queue) else ""
            cards.append(tag("div", tag("h2", g.name), playing,
                             tag("p", f"Volume {g.volume}% · {g.loop}" + (f" · in {g.channel}" if g.channel else ""), cls="muted small"), controls,
                             tag("h3", "Up next", cls="gap") if g.queue else "", queue, more, cls="card"))
        body = tag("div", *cards, cls="grid")
    return page("Music", join([head, body]), active="music", csrf=csrf, flashes=flashes, refresh=10)


def clock_text(timestamp: float | None = None) -> str:
    return datetime.fromtimestamp(timestamp or time.time()).strftime("%H:%M")
