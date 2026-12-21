"""Draws the pages of the dashboard as HTML. Everything here takes plain data and returns text, so it can be tested without a bot
or a web server. Every piece of text goes through `tag()`/`esc()` (see web_engine), so a server called `<script>` is just a name."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from . import logbuffer
from . import update_engine as engine
from . import web_engine as w
from .web_engine import Markup, join, md_inline, tag
from .web_settings import Field, Group, Section
from .web_style import CSS_VERSION

TITLE = "The One and Only Bot"
FAVICON = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='.9em' font-size='90'%3E%F0%9F%91%91%3C/text%3E%3C/svg%3E"

NAV = (("overview", "/", "Overview"), ("servers", "/servers", "Servers"), ("music", "/music", "Music"), ("health", "/health", "Health"), ("status", "/status", "Status text"),
       ("backups", "/backups", "Backups"), ("history", "/history", "History"), ("log", "/logs", "Log"), ("update", "/update", "Update"))


# --------------------------------------------------------------------------- the frame around every page


def page(title: str, body: Markup | str, *, active: str = "", csrf: str = "", flashes: Sequence[tuple[str, str]] = (),
         refresh: int | None = None, signed_in: bool = True, script: str | None = None) -> str:
    head = [
        tag("meta", charset="utf-8"),
        tag("meta", name="viewport", content="width=device-width, initial-scale=1"),
        tag("meta", name="robots", content="noindex, nofollow"),
        tag("meta", name="color-scheme", content="dark"),
        tag("title", f"{title} · {TITLE}"),
        tag("meta", name="theme-color", content="#120c2b"),
        tag("link", rel="icon", href=FAVICON),
        tag("link", rel="manifest", href="/manifest.webmanifest"),
        tag("link", rel="apple-touch-icon", href="/static/apple-touch-icon.png"),
        tag("link", rel="stylesheet", href=f"/static/dashboard.css?v={CSS_VERSION}"),
    ]
    if refresh:
        head.append(tag("meta", http_equiv="refresh", content=str(int(refresh))))
    banner = join(tag("div", text, cls=f"notice {kind}", role="status" if kind != "error" else "alert") for kind, text in flashes)
    if signed_in:
        nav = tag("nav", *(tag("a", label, href=href, cls="on" if key == active else None, aria_current="page" if key == active else None)
                           for key, href, label in NAV), aria_label="Main")
        logout = tag("form", tag("input", type_="hidden", name="csrf", value=csrf), tag("button", "Log out", cls="quiet", type_="submit"),
                     method="post", action="/logout")
        top = tag("header", tag("div", tag("a", tag("span", "👑", cls="crown"), tag("span", TITLE, tag("small", "Dashboard")),
                                           href="/", cls="brand"), nav, logout, cls="wrap"), cls="top")
        shell = join([top, tag("main", tag("div", banner, body, cls="wrap")),
                      tag("footer", tag("div", "This page only works on your own network. Keep the password to yourself.", cls="wrap"))])
    else:
        shell = Markup(str(body))
    if script:
        head.append(tag("script", src=script, defer=True))
    return "<!doctype html>\n" + str(tag("html", tag("head", *head), tag("body", shell), lang="en"))


def error_page(code: int, message: str) -> str:
    body = tag("div", tag("div", tag("div", "👑", cls="crown"), tag("h1", f"{code}"), tag("p", message, cls="muted"),
                          tag("p", tag("a", "Back to the dashboard", href="/", cls="btn")), cls="card"), cls="login")
    return page(f"Error {code}", body, signed_in=False)


def login_page(error: str = "", wait_seconds: float = 0) -> str:
    notice = ""
    if wait_seconds > 0:
        minutes = max(1, int(wait_seconds // 60) + (1 if wait_seconds % 60 else 0))
        notice = tag("div", f"Too many wrong passwords. Try again in about {minutes} minute{'s' if minutes != 1 else ''}.", cls="notice error", role="alert")
    elif error:
        notice = tag("div", error, cls="notice error", role="alert")
    form = tag(
        "form",
        tag("label", "Password", for_="password"),
        tag("input", type_="password", id="password", name="password", autocomplete="current-password", required=True, autofocus=True),
        tag("button", "Log in", type_="submit"),
        method="post", action="/login",
    )
    body = tag("div", tag("div", tag("div", "👑", cls="crown"), tag("h1", TITLE), tag("p", "Dashboard", cls="muted"), notice, form, cls="card"), cls="login")
    return page("Log in", body, signed_in=False)


# --------------------------------------------------------------------------- small pieces


def hidden_csrf(csrf: str) -> Markup:
    return tag("input", type_="hidden", name="csrf", value=csrf)


def icon(name: str, url: str | None, big: bool = False) -> Markup:
    inner = tag("img", src=url, alt="", loading="lazy", width="72" if big else "52", height="72" if big else "52") if url else initials_box(name)
    return tag("span", inner, cls="icon big" if big else "icon", aria_hidden="true")


def initials_box(name: str) -> str:
    return w.initials(name)


def state_pill(state: str) -> Markup:
    kind = {"on": "on", "off": "off"}.get(state, "none")
    return tag("span", state, cls=f"pill {kind}")


def tile(label: str, value: str) -> Markup:
    return tag("div", tag("div", label, cls="label"), tag("div", value, cls="value"), cls="card tile")


def when(timestamp: float | int | None) -> str:
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp).strftime("%b %d, %H:%M")


# --------------------------------------------------------------------------- overview


@dataclass
class OverviewView:
    online: bool
    tiles: list[tuple[str, str]]  # (label, value)
    cards: list[tuple[str, str]]  # (heading, text written for Discord)
    versions: list[str]
    restart_allowed: bool
    restart_note: str
    backup_available: bool
    auto_refresh: int | None = 15
    notice: Markup | str = ""  # e.g. "a newer version is out"


def overview_page(view: OverviewView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    pill = tag("span", "● Online" if view.online else "● Connecting…", cls="pill good" if view.online else "pill off")
    head = tag("div", tag("h1", "Overview"), pill, tag("span", cls="spacer"),
               tag("span", "Updates by itself every 15 seconds" if view.auto_refresh else "", cls="muted small"), cls="page-head")
    tiles = tag("div", *(tile(label, value) for label, value in view.tiles), cls="grid tiles")

    if view.restart_allowed:
        restart = tag("a", "🔄 Restart the bot", href="/restart", cls="btn danger")
    else:
        restart = tag("span", "🔄 Restart the bot", cls="btn danger disabled", aria_disabled="true")
    backup = tag("form", hidden_csrf(csrf), tag("button", "🗄️ Back up now", cls="quiet", type_="submit"), method="post", action="/backup/now", cls="inline-form")
    download = (tag("a", "⬇️ Download the newest backup", href="/backup/download", cls="btn quiet") if view.backup_available else "")
    controls = tag("div", tag("h2", "🎛️ Controls"),
                   tag("div", restart, backup, download, cls="actions"),
                   tag("p", view.restart_note, cls="help") if view.restart_note else "",
                   tag("p", "A downloaded backup holds every member's data from every server: keep it private.", cls="help") if view.backup_available else "",
                   cls="card")
    cards = tag("div", *(tag("div", tag("h3", heading), tag("div", md_inline(text), cls="status-text"), cls="card") for heading, text in view.cards), cls="grid")
    versions = tag("p", " · ".join(view.versions), cls="faint small") if view.versions else ""
    return page("Overview", join([head, view.notice, tiles, tag("div", controls, cls="gap"), tag("h2", "Status", cls="section-title"), cards, versions]),
                active="overview", csrf=csrf, flashes=flashes, refresh=view.auto_refresh)


def restart_confirm_page(csrf: str, allowed: bool, note: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    if allowed:
        body = tag("div", tag("h2", "Restart the bot?"),
                   tag("p", "The bot closes properly and the Raspberry Pi service starts it again. It is offline for about 20 seconds, and "
                            "music that is playing stops. Everybody has to log in to this page again."),
                   tag("form", hidden_csrf(csrf), tag("div", tag("button", "Yes, restart now", cls="danger", type_="submit"),
                                                      tag("a", "No, go back", href="/", cls="btn quiet"), cls="actions"),
                       method="post", action="/restart"), cls="card")
    else:
        body = tag("div", tag("h2", "Restart isn't possible from here"), tag("p", note, cls="muted"),
                   tag("p", tag("a", "Back", href="/", cls="btn quiet")), cls="card")
    return page("Restart", tag("div", tag("h1", "Restart"), body), active="overview", csrf=csrf, flashes=flashes)


def restarting_page() -> str:
    body = tag("div", tag("div", tag("div", "🔄", cls="crown"), tag("h1", "Restarting…"),
                          tag("p", "The bot is starting again. This page checks every few seconds and takes you to the log-in page as soon as the "
                                   "bot is back (usually after about 30 seconds).", cls="muted"),
                          tag("noscript", tag("p", "Your browser has scripts switched off, so reload this page by hand in a minute.", cls="muted")),
                          tag("p", tag("a", "Try now", href="/", cls="btn quiet")), cls="card"), cls="login")
    return page("Restarting", body, signed_in=False, script="/static/restarting.js")



# --------------------------------------------------------------------------- updating the bot from a zip


@dataclass
class UpdateView:
    version: str  # the version that is running, like "9"
    allowed: bool  # can an update be started from here right now?
    note: str  # why not, when it can't
    staged: engine.Bundle | None = None
    newer: bool = True  # is the staged zip a later version than the running one?
    previous: dict | None = None  # engine.previous_info()
    max_megabytes: int = 60
    release: Markup | str = ""  # the "newest version on GitHub" card (web_pages_v14.py)


def _size(count: int) -> str:
    if count >= 1024 * 1024:
        return f"{count / (1024 * 1024):.1f} MB"
    return f"{max(1, count // 1024)} KB"


def update_page(view: UpdateView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    running = engine.show_version(view.version)
    status = [tag("p", "The bot is running ", tag("strong", running), ".")]
    if view.previous:
        status.append(tag("p", f"Before the last update it was {engine.show_version(str(view.previous.get('version', '')))} "
                               f"(updated {when(view.previous.get('at'))}).", cls="muted"))
    cards: list[Markup] = [tag("div", tag("h2", "🧩 Version"), *status, cls="card")]
    if view.release:
        cards.append(view.release)

    if not view.allowed:
        cards.append(tag("div", tag("h2", "Updating isn't available right now"), tag("p", view.note, cls="muted"), cls="card"))
    else:
        if view.staged:
            cards.append(_ready_card(view, csrf))
        cards.append(tag(
            "div", tag("h2", "⬆️ Install a new version" if not view.staged else "⬆️ Or choose a different zip file"),
            tag("form",
                hidden_csrf(csrf),
                tag("div", tag("div", "📦", cls="big"), tag("div", "Drop the new DiscordBot-v….zip file here, or click to choose it", cls="dropzone-text"),
                    tag("input", type_="file", name="bundle", accept=".zip,application/zip", required=True, **{"aria-label": "The bot zip file"}),
                    cls="dropzone"),
                tag("div", tag("button", "Upload and check", type_="submit"), cls="actions"),
                id="upload-form", method="post", action="/update/upload", enctype="multipart/form-data"),
            tag("p", f"Don't unzip it first. The file is checked before anything changes (largest allowed: {view.max_megabytes} MB), "
                     "and you see what it contains before you install it.", cls="help"),
            cls="card"))

    if view.previous and view.allowed:
        cards.append(tag(
            "div", tag("h2", "↩️ Go back"),
            tag("p", f"Put the files from before the last update back (the bot goes back to {engine.show_version(str(view.previous.get('version', '')))}). "
                     "Your data stays as it is now. The version you leave is kept, so you can switch back again.", cls="muted"),
            tag("form", hidden_csrf(csrf), tag("button", f"Go back to {engine.show_version(str(view.previous.get('version', '')))} and restart",
                                               cls="quiet", type_="submit"), method="post", action="/update/undo"),
            cls="card"))

    how = tag("details", tag("summary", "What happens when you update"),
              tag("ul",
                  tag("li", "The zip is unpacked on the side and checked. Your running bot isn't touched yet."),
                  tag("li", "A backup of your data is made first."),
                  tag("li", "New libraries are installed if the new version needs them."),
                  tag("li", "The new version is started once on its own, with an empty throw-away database and no Discord, to see that it loads."),
                  tag("li", "Only then are the files swapped and the bot restarted (about a minute offline)."),
                  tag("li", "Your .env file, your data folder and the installed libraries are never replaced."),
                  tag("li", "If the new version doesn't start 3 times in a row, the old files are put back automatically."),
                  tag("li", "Everybody has to log in to this page again afterwards.")),
              tag("p", "Anybody who knows this page's password can make the bot run any program by uploading a zip: use a long password and keep it private. "
                       "Set WEB_UPDATES=false in the .env file to switch this page off.", cls="help"),
              cls="more")
    return page("Update", tag("div", tag("div", tag("h1", "Update"), cls="page-head"), join(cards), how), active="update", csrf=csrf, flashes=flashes, script="/static/update.js" if view.allowed else None)


def _ready_card(view: UpdateView, csrf: str) -> Markup:
    staged = view.staged
    assert staged is not None
    name = f"DiscordBot {engine.show_version(staged.version)}"
    facts = [tag("li", f"{staged.files:,} files, {_size(staged.size)} unpacked"),
             tag("li", "Will replace: ", ", ".join(staged.items)),
             tag("li", "Left alone: your .env file, your data folder and the installed libraries")]
    if staged.ignored:
        facts.append(tag("li", "Left out of the zip on purpose: ", ", ".join(staged.ignored)))
    notice: Markup | str = ""
    extra: Markup | str = ""
    if not view.newer:
        which = "the same version as" if engine.version_key(staged.version) == engine.version_key(view.version) else "older than"
        notice = tag("div", f"This zip is {which} the version that is running ({engine.show_version(view.version)}).", cls="notice warn", role="alert")
        extra = tag("label", tag("input", type_="checkbox", name="allow_old"), "Install it anyway", cls="checkrow")
    return tag(
        "div", tag("h2", f"✅ Ready to install: {name}"),
        tag("p", f"{staged.uploaded_name}" if staged.uploaded_name else "", cls="muted small"),
        notice, tag("ul", *facts),
        tag("div",
            tag("form", hidden_csrf(csrf), extra, tag("button", f"Install {engine.show_version(staged.version)} and restart", type_="submit"),
                method="post", action="/update/apply"),
            tag("form", hidden_csrf(csrf), tag("button", "Throw this zip away", cls="quiet", type_="submit"), method="post", action="/update/discard"),
            cls="actions"),
        cls="card")


_MARKS = {"wait": "○", "run": "⏳", "ok": "✔", "skip": "–", "fail": "✖"}


def update_progress_page(job: engine.Job, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    title = "Updating the bot" if job.kind == "update" else "Going back to the earlier version"
    items = []
    for step in job.steps:
        items.append(tag("li", tag("span", _MARKS.get(step.state, "○"), cls="mark"), tag("span", step.label),
                         tag("span", step.note, cls="note") if step.note else "", cls=step.state))
    parts: list[Any] = [tag("ol", *items, cls="steps")]
    if job.error:
        parts.append(tag("div", job.error, cls="notice error", role="alert"))
        if job.detail:
            parts.append(tag("pre", job.detail, cls="detail"))
        parts.append(tag("p", tag("a", "Back to Update", href="/update", cls="btn quiet")))
    elif job.restarting:
        parts.append(tag("p", "Done. The bot is restarting now…", cls="muted gap"))
    else:
        parts.append(tag("p", "This page updates by itself. Please keep it open: the bot restarts at the end.", cls="muted gap"))
    body = tag("div", tag("div", tag("h1", title), cls="page-head"), tag("div", *parts, cls="card"))
    return page("Update", body, active="update", csrf=csrf, flashes=flashes, refresh=None if job.error else 2)

# --------------------------------------------------------------------------- servers


@dataclass
class ServerCard:
    id: int
    name: str
    icon_url: str | None
    members: int
    features_on: int
    features_total: int


def servers_page(cards: Sequence[ServerCard], csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    head = tag("div", tag("h1", "Servers"), tag("span", f"{len(cards)} in total", cls="muted"), cls="page-head")
    if not cards:
        body = tag("div", "The bot isn't in any server yet.", cls="card muted")
    else:
        body = tag("div", *(tag("a", icon(c.name, c.icon_url),
                                tag("span", tag("div", c.name, cls="name"),
                                    tag("div", f"{c.members:,} members · {c.features_on} features on", cls="muted small"), cls="meta"),
                                href=f"/servers/{c.id}", cls="card server") for c in cards), cls="grid")
    return page("Servers", join([head, body]), active="servers", csrf=csrf, flashes=flashes)


@dataclass
class CaseRow:
    number: int
    action: str
    user: str
    moderator: str
    reason: str
    created_at: int
    active: bool


@dataclass
class GroupView:
    group: Group
    values: Mapping[str, Any] | None  # None: the feature isn't set up in this server
    error: str = ""
    saved: bool = False


@dataclass
class GuildView:
    id: int
    name: str
    icon_url: str | None
    members: int
    channel_count: int
    role_count: int
    owner: str
    created: str
    features: list[tuple[str, str]]
    groups: list[GroupView]
    cases: list[CaseRow]
    channels: list[tuple[int, str, str]] = field(default_factory=list)
    roles: list[tuple[int, str]] = field(default_factory=list)
    categories: list[tuple[int, str]] = field(default_factory=list)
    voices: list[tuple[int, str]] = field(default_factory=list)


def _field_id(group: Group, name: str) -> str:
    return f"f-{group.key}-{name}"


def _options_for_channels(channels: Sequence[tuple[int, str, str]], current: Any) -> Markup:
    chosen = str(current or "")
    known = {str(cid) for cid, _, _ in channels}
    out: list[Markup] = [tag("option", "— none —", value="", selected=chosen == "" or chosen not in known)]
    by_category: dict[str, list[tuple[int, str]]] = {}
    for cid, name, category in channels:
        by_category.setdefault(category, []).append((cid, name))
    for category, items in by_category.items():
        options = [tag("option", f"# {name}", value=str(cid), selected=str(cid) == chosen) for cid, name in items]
        out.append(tag("optgroup", *options, label=category) if category else join(options))
    return join(out)


def _options_for_roles(roles: Sequence[tuple[int, str]], current: Any) -> Markup:
    chosen = str(current or "")
    known = {str(rid) for rid, _ in roles}
    out = [tag("option", "— none —", value="", selected=chosen == "" or chosen not in known)]
    out += [tag("option", f"@ {name}", value=str(rid), selected=str(rid) == chosen) for rid, name in roles]
    return join(out)


def _options_for_categories(categories: Sequence[tuple[int, str]], current: Any) -> Markup:
    chosen = str(current or "")
    known = {str(cid) for cid, _ in categories}
    out = [tag("option", "— none —", value="", selected=chosen == "" or chosen not in known)]
    out += [tag("option", name, value=str(cid), selected=str(cid) == chosen) for cid, name in categories]
    return join(out)


def _options_for_voices(voices: Sequence[tuple[int, str]], current: Any) -> Markup:
    chosen = str(current or "")
    known = {str(cid) for cid, _ in voices}
    out = [tag("option", "— none —", value="", selected=chosen == "" or chosen not in known)]
    out += [tag("option", f"🔊 {name}", value=str(cid), selected=str(cid) == chosen) for cid, name in voices]
    return join(out)


def _missing_note(field_: Field, value: Any, view: GuildView) -> Markup | str:
    """A saved channel or role that doesn't exist any more: say so (saving clears it)."""
    if field_.kind not in ("channel", "category", "voice", "role") or value in (None, "", 0, "0"):
        return ""
    if field_.kind == "channel":
        known = {str(cid) for cid, _, _ in view.channels}
    elif field_.kind == "category":
        known = {str(cid) for cid, _ in view.categories}
    elif field_.kind == "voice":
        known = {str(cid) for cid, _ in view.voices}
    else:
        known = {str(rid) for rid, _ in view.roles}
    if str(value) in known:
        return ""
    noun = "voice channel" if field_.kind == "voice" else field_.kind
    return tag("div", f"⚠️ The saved {noun} no longer exists. Saving this form clears it.", cls="help err-text")


def control(group: Group, field_: Field, value: Any, view: GuildView, *, label: str | None = None) -> Markup:
    fid = _field_id(group, field_.name)
    name = field_.name
    aria = {"aria_label": label} if label else {}
    if field_.kind == "bool":
        return tag("span", tag("input", type_="checkbox", id=fid, name=name, checked=bool(value), **aria), cls="switch")
    if field_.kind == "int":
        box = tag("input", type_="number", id=fid, name=name, value="" if value is None else value, min=int(field_.low), max=int(field_.high), step="1", required=True, **aria)
        return join([box, tag("span", field_.unit, cls="unit")]) if field_.unit else box
    if field_.kind == "float":
        box = tag("input", type_="number", id=fid, name=name, value="" if value is None else value, min=field_.low, max=field_.high, step="0.1", required=True, **aria)
        return join([box, tag("span", field_.unit, cls="unit")]) if field_.unit else box
    if field_.kind == "choice":
        return tag("select", *(tag("option", text, value=val, selected=str(value) == val) for val, text in field_.choices), id=fid, name=name, **aria)
    if field_.kind == "channel":
        return tag("select", _options_for_channels(view.channels, value), id=fid, name=name, **aria)
    if field_.kind == "category":
        return tag("select", _options_for_categories(view.categories, value), id=fid, name=name, **aria)
    if field_.kind == "voice":
        return tag("select", _options_for_voices(view.voices, value), id=fid, name=name, **aria)
    if field_.kind == "role":
        return tag("select", _options_for_roles(view.roles, value), id=fid, name=name, **aria)
    # text and lines
    return tag("textarea", "" if value is None else str(value), id=fid, name=name, rows=field_.rows, maxlength=(field_.max_len * (500 if field_.kind == "lines" else 1)) or None, **aria)


def render_field(group: Group, field_: Field, value: Any, view: GuildView) -> Markup:
    fid = _field_id(group, field_.name)
    inline = field_.kind in ("bool", "int", "float", "choice", "channel", "category", "voice", "role")
    parts: list[Any] = [tag("label", field_.label, for_=fid)]
    if field_.help:
        parts.append(tag("div", md_inline(field_.help), cls="help"))
    note = _missing_note(field_, value, view)
    if note:
        parts.append(note)
    parts.append(tag("div", control(group, field_, value, view), cls="control"))
    return tag("div", *parts, cls="field inline" if inline else "field")


def render_section(group: Group, section: Section, values: Mapping[str, Any], view: GuildView) -> Markup:
    out: list[Markup] = []
    if section.title and len(group.sections()) > 1:
        out.append(tag("h3", section.title, cls="section-title"))
    if section.blurb:
        out.append(tag("p", md_inline(section.blurb), cls="help"))
    out.extend(render_field(group, f, values.get(f.name), view) for f in section.fields)
    if section.columns:
        head = tag("tr", *(tag("th", c) for c in section.columns))
        rows = []
        for label, cells in section.table:
            tds = [tag("td", label)]
            for cell in cells:
                tds.append(tag("td", control(group, cell, values.get(cell.name), view, label=cell.label) if cell is not None else tag("span", "–", cls="faint")))
            rows.append(tag("tr", *tds))
        out.append(tag("div", tag("table", tag("thead", head), tag("tbody", *rows), cls="rules"), cls="tablewrap"))
    return join(out)


def render_group(gv: GroupView, view: GuildView, csrf: str) -> Markup:
    group = gv.group
    head = [tag("h2", group.title)]
    if group.blurb:
        head.append(tag("p", md_inline(group.blurb), cls="muted"))
    if gv.error:
        head.append(tag("div", gv.error, cls="notice error", role="alert"))
    if gv.values is None:
        body: Any = "" if gv.error else tag("p", md_inline(group.not_set_up or "Not set up in this server."), cls="notice warn")
    else:
        body = tag("form", hidden_csrf(csrf), join(render_section(group, s, gv.values, view) for s in group.sections()),
                   tag("div", tag("button", "Save", type_="submit"),
                       *(tag("button", label, type_="submit", name="do", value=key, cls="quiet") for key, label in group.actions), cls="actions"),
                   method="post", action=f"/servers/{view.id}/settings/{group.key}")
    return tag("section", *head, body, id=group.key, cls="card")


MORE_PAGES = (("broken", "🩺 What's broken?"), ("members", "🔎 Members"), ("messages", "✉️ Messages"), ("giveaways", "🎉 Giveaways and polls"),
              ("tickets", "🎫 Tickets"), ("cases", "📁 Cases"), ("invites", "📨 Invites"), ("roles", "🎭 Self-assign roles"),
              ("alerts", "📡 Live alerts"), ("activity", "📈 Activity"), ("temproles", "⏳ Temporary roles"), ("copy", "📋 Copy settings"))


def server_page(view: GuildView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    head = tag("div", icon(view.name, view.icon_url, big=True),
               tag("div", tag("h1", view.name), tag("div", f"Created {view.created} · owner {view.owner}", cls="muted small")),
               tag("span", cls="spacer"), tag("a", "← All servers", href="/servers", cls="btn quiet"), cls="page-head")
    tiles = tag("div", tile("Members", f"{view.members:,}"), tile("Text channels", f"{view.channel_count:,}"), tile("Roles", f"{view.role_count:,}"), cls="grid tiles")
    anchors = [("features", "What's on"), ("pages", "More pages")] + [(g.group.key, g.group.title) for g in view.groups] + [("cases", "Recent cases")]
    subnav = tag("nav", *(tag("a", label, href=f"#{key}") for key, label in anchors), cls="subnav", aria_label="Sections")
    features = tag("section", tag("h2", "What's on"),
                   tag("p", "Read-only. Switch things on or off in the boxes below, or with commands in Discord.", cls="muted"),
                   tag("div", *(tag("span", label, state_pill(state), cls="chip") for label, state in view.features), cls="chips"),
                   id="features", cls="card")
    more = tag("section", tag("h2", "More pages for this server"),
               tag("p", "Things that need more room than a settings box.", cls="muted"),
               tag("div", *(tag("a", label, href=f"/servers/{view.id}/{path}", cls="btn quiet") for path, label in MORE_PAGES), cls="actions"),
               id="pages", cls="card")
    groups = [render_group(gv, view, csrf) for gv in view.groups]
    if view.cases:
        rows = [tag("tr", tag("td", f"#{c.number}", cls="num"), tag("td", c.action + ("" if c.active else " (ended)")), tag("td", c.user), tag("td", c.moderator),
                    tag("td", c.reason or "—"), tag("td", when(c.created_at), cls="num")) for c in view.cases]
        cases_body = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Case", "Action", "Member", "Moderator", "Reason", "When")))),
                                    tag("tbody", *rows)), cls="tablewrap")
    else:
        cases_body = tag("p", "No cases yet.", cls="muted")
    cases = tag("section", tag("h2", "Recent cases"), cases_body,
                tag("p", tag("a", "Browse, search and download all cases →", href=f"/servers/{view.id}/cases", cls="btn quiet")), id="cases", cls="card")
    return page(view.name, join([head, tiles, subnav, features, more, *groups, cases]), active="servers", csrf=csrf, flashes=flashes)


def values_from_form(group: Group, form: Mapping[str, str]) -> dict[str, Any]:
    """What the person typed, in the shape the page draws it in (used to show the form again after a mistake)."""
    return {f.name: (w.form_bool(form, f.name) if f.kind == "bool" else form.get(f.name, "")) for f in group.all_fields()}


# --------------------------------------------------------------------------- the log

LEVELS = (("all", "Everything", 0), ("info", "Info and worse", 20), ("warning", "Warnings and errors", 30), ("error", "Errors only", 40))
LINE_CHOICES = (100, 200, 400)


def logs_page(entries: Iterable[logbuffer.Entry], level: str, query: str, lines: int, refresh: bool, csrf: str,
              flashes: Sequence[tuple[str, str]] = (), total: int = 0) -> str:
    filters = tag(
        "form",
        tag("label", "Show", tag("select", *(tag("option", text, value=key, selected=key == level) for key, text, _ in LEVELS), name="level")),
        tag("label", "Search", tag("input", type_="text", name="q", value=query, maxlength="100", placeholder="a word in the line")),
        tag("label", "Lines", tag("select", *(tag("option", str(n), value=str(n), selected=n == lines) for n in LINE_CHOICES), name="n")),
        tag("label", tag("span", "Reload by itself"), tag("span", tag("input", type_="checkbox", name="refresh", value="1", checked=refresh), cls="switch")),
        tag("button", "Show", type_="submit", cls="quiet"),
        method="get", action="/logs", cls="filters",
    )
    shown = list(entries)
    if shown:
        rows = [tag("div", tag("span", datetime.fromtimestamp(e.time).strftime("%m-%d %H:%M:%S"), cls="t"),
                    tag("span", logbuffer.level_name(e.level), cls=f"lv {logbuffer.level_name(e.level)}"),
                    tag("span", tag("span", e.name.removeprefix("modbot.").removeprefix("discord."), cls="src"), " ", e.text),
                    cls=f"logline {logbuffer.level_name(e.level)}") for e in reversed(shown)]
        box = tag("div", *rows, cls="logbox")
    else:
        box = tag("p", "Nothing matches.", cls="muted")
    head = tag("div", tag("h1", "Log"), tag("span", f"newest first · {len(shown)} of the last {total} lines", cls="muted"), cls="page-head")
    note = tag("p", "This is what the bot has just written to its log, kept in memory (it starts empty after every restart). "
                    "Passwords, tokens and keys are hidden.", cls="help")
    return page("Log", join([head, note, filters, box]), active="log", csrf=csrf, flashes=flashes, refresh=10 if refresh else None)


def level_floor(key: str) -> int:
    return next((floor for k, _, floor in LEVELS if k == key), 0)


# --------------------------------------------------------------------------- a stamp for "how long ago"


def uptime_text(seconds: float) -> str:
    seconds = int(max(0, seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def now_text() -> str:
    return time.strftime("%H:%M:%S")
