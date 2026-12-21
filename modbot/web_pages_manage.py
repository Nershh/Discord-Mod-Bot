"""The dashboard pages that came with version 12: the role menu, live alerts and the member lookup. Like web_pages.py, everything here
takes plain data and returns text, and every piece of text goes through `tag()`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .web_engine import Markup, join, tag
from .web_pages import hidden_csrf, page


def _head(title: str, subtitle: str, guild_id: int) -> Markup:
    return tag("div", tag("h1", title), tag("span", subtitle, cls="muted"), tag("span", cls="spacer"),
               tag("a", "← Back to the server", href=f"/servers/{guild_id}", cls="btn quiet"), cls="page-head")


def _form(path: str, csrf: str, *children: Any, cls: str | None = None) -> Markup:
    return tag("form", hidden_csrf(csrf), *children, method="post", action=path, cls=cls)


def _label(text: str, control: Markup) -> Markup:
    return tag("label", text, control)


# --------------------------------------------------------------------------- the role menu


@dataclass
class RoleLine:
    role_id: int
    name: str
    label: str
    emoji: str
    description: str
    gone: bool = False  # the role was deleted in Discord


@dataclass
class RolesView:
    guild_id: int
    guild_name: str
    set_up: bool
    channel: str = ""  # "#roles", or "" when the channel is gone
    lines: list[RoleLine] = field(default_factory=list)
    addable: list[tuple[int, str]] = field(default_factory=list)  # roles that may be put in the menu
    channels: list[tuple[int, str]] = field(default_factory=list)
    limit: int = 25
    starter_roles: str = ""


def _menu_setup_form(view: RolesView, csrf: str, base: str, button: str) -> Markup:
    return _form(
        f"{base}/setup", csrf,
        tag("div", _label("Channel for the menu", tag("select", tag("option", "Make a new channel for it", value=""),
                                                          *(tag("option", f"#{name}", value=str(cid)) for cid, name in view.channels), name="channel")),
            cls="filters"),
        tag("div", tag("button", button, type_="submit"), cls="actions"))


def roles_page(view: RolesView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/roles"
    head = _head("Self-assign roles", f"{view.guild_name} · members pick these roles themselves", view.guild_id)
    if not view.set_up:
        body = tag("section", tag("h2", "The role menu isn't set up yet"),
                   tag("p", "This puts a menu in a channel where members pick the roles they want. They pick a role they don't have to get it and pick "
                            f"one they have to remove it. The first time, these starter roles are made and put in the menu: {view.starter_roles}.", cls="help"),
                   _menu_setup_form(view, csrf, base, "Set up the role menu"), cls="card")
        return page("Self-assign roles", join([head, body]), active="servers", csrf=csrf, flashes=flashes)

    if view.channel:
        status = tag("section", tag("h2", "The menu"), tag("p", "The menu is in ", tag("strong", view.channel), ".", cls="help"),
                     tag("p", "Draw it again if someone deleted the message or if it looks out of date.", cls="help"),
                     tag("div", _form(f"{base}/redraw", csrf, tag("button", "Draw the menu again", type_="submit", cls="quiet"), cls="inline-form"), cls="actions"),
                     cls="card")
    else:
        status = tag("section", tag("h2", "The menu"),
                     tag("p", "⚠️ The channel of the menu is gone. Pick a channel (or make a new one) to put the menu back. The roles below stay.", cls="err-text"),
                     _menu_setup_form(view, csrf, base, "Put the menu back"), cls="card")

    if view.lines:
        rows = []
        for line in view.lines:
            remove = _form(f"{base}/remove", csrf, tag("input", type_="hidden", name="role", value=str(line.role_id)),
                           tag("button", "Remove", type_="submit", cls="quiet", aria_label=f"Remove {line.name} from the menu"), cls="inline-form")
            rows.append(tag("tr", tag("td", line.emoji or "▫️"), tag("td", line.name + (" (deleted in Discord)" if line.gone else "")),
                            tag("td", line.label), tag("td", line.description or "—"), tag("td", remove)))
        table = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("", "Role", "Shown as", "About", "")))), tag("tbody", *rows)), cls="tablewrap")
    else:
        table = tag("p", "No roles in the menu yet.", cls="muted")
    in_menu = tag("section", tag("h2", f"In the menu ({len(view.lines)} of {view.limit})"), table, cls="card")

    if len(view.lines) >= view.limit:
        add_body: Any = tag("p", f"The menu is full: Discord allows {view.limit} roles in one menu. Remove one first.", cls="muted")
    elif not view.addable:
        add_body = tag("p", "Every role that can be offered is already in the menu. A role can't be offered when it is above the bot's own role, "
                            "belongs to a bot or a boost, is a staff or restriction role, or has powerful permissions like Administrator.", cls="muted")
    else:
        add_body = _form(
            f"{base}/add", csrf,
            tag("div", _label("Role", tag("select", *(tag("option", name, value=str(rid)) for rid, name in view.addable), name="role")),
                _label("Shown as (optional)", tag("input", type_="text", name="label", maxlength="60", placeholder="the role's name")),
                _label("Emoji (optional)", tag("input", type_="text", name="emoji", maxlength="40", placeholder="🎮")),
                _label("About (optional)", tag("input", type_="text", name="description", maxlength="80", placeholder="a few words")), cls="filters"),
            tag("div", tag("button", "Add to the menu", type_="submit"), cls="actions"))
    add = tag("section", tag("h2", "Add a role"), add_body, cls="card")
    return page("Self-assign roles", join([head, status, in_menu, add]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- live alerts


@dataclass
class FeedLine:
    feed_id: str
    icon: str
    platform: str
    name: str
    url: str
    live: bool = False


@dataclass
class AlertsView:
    guild_id: int
    guild_name: str
    set_up: bool
    checks: list[tuple[str, str, str]] = field(default_factory=list)  # (ok|warn|bad, what, detail)
    feeds: list[FeedLine] = field(default_factory=list)
    limit: int = 25
    platforms: list[tuple[str, str]] = field(default_factory=list)  # (value, words)


_MARK = {"ok": "✅", "warn": "⚠️", "bad": "❌"}


def alerts_page(view: AlertsView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/alerts"
    head = _head("Live alerts", f"{view.guild_name} · YouTube, Twitch and Kick", view.guild_id)
    setup_button = _form(f"{base}/setup", csrf, tag("button", "Repair the channel and the role" if view.set_up else "Set up live alerts", type_="submit",
                                                       cls="quiet" if view.set_up else None), cls="inline-form")
    if not view.set_up:
        intro = tag("section", tag("h2", "Live alerts aren't set up yet"),
                    tag("p", "This makes an alerts channel and a 🔔 Live Alerts role that members can pick in the role menu, then you follow the creators "
                             "you want. Only new streams and videos are announced.", cls="help"),
                    tag("div", setup_button, cls="actions"), cls="card")
        return page("Live alerts", join([head, intro]), active="servers", csrf=csrf, flashes=flashes)

    rows = [tag("li", f"{_MARK.get(state, '•')} ", tag("strong", what), " — ", detail) for state, what, detail in view.checks]
    status = tag("section", tag("h2", "Is everything working?"), tag("ul", *rows, cls="plain"), tag("div", setup_button, cls="actions"), cls="card")

    if view.feeds:
        body_rows = []
        for feed in view.feeds:
            remove = _form(f"{base}/remove", csrf, tag("input", type_="hidden", name="creator", value=feed.feed_id),
                           tag("button", "Remove", type_="submit", cls="quiet", aria_label=f"Stop following {feed.name}"), cls="inline-form")
            body_rows.append(tag("tr", tag("td", feed.icon), tag("td", tag("a", feed.name, href=feed.url, rel="noopener noreferrer", target="_blank")),
                                 tag("td", feed.platform, " ", tag("span", "live now", cls="pill on") if feed.live else ""), tag("td", remove)))
        table = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("", "Creator", "Where", "")))), tag("tbody", *body_rows)), cls="tablewrap")
    else:
        table = tag("p", "Nobody is followed yet. Add a creator below.", cls="muted")
    followed = tag("section", tag("h2", f"Following {len(view.feeds)} of {view.limit}"), table, cls="card")

    if len(view.feeds) >= view.limit:
        add_body: Any = tag("p", f"This server follows {view.limit} creators, which is the most the bot keeps. Stop following one first.", cls="muted")
    else:
        add_body = _form(
            f"{base}/add", csrf,
            tag("div", _label("Where", tag("select", *(tag("option", words, value=value) for value, words in view.platforms), name="platform")),
                _label("Their name or link", tag("input", type_="text", name="creator", maxlength="200", required=True,
                                                 placeholder="@mkbhd, twitch.tv/shroud or kick.com/xqc")), cls="filters"),
            tag("div", tag("button", "Follow", type_="submit"), cls="actions"),
            tag("p", "The bot looks the creator up first, so this takes a few seconds. What they already have is not announced; only new things are.", cls="help"))
    add = tag("section", tag("h2", "Follow a creator"), add_body, cls="card")
    return page("Live alerts", join([head, status, followed, add]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- invites


@dataclass
class JoinLine:
    user_id: int
    user: str
    inviter_id: int
    inviter: str
    code: str
    certain: bool
    at: int


@dataclass
class InvitesView:
    guild_id: int
    guild_name: str
    enabled: bool
    can_look: bool  # the bot has the Manage Server permission
    loaded: bool = True  # the part of the bot that does it is running
    month: list[tuple[int, str, int]] = field(default_factory=list)  # (member id, name, joins) in the last 30 days
    ever: list[tuple[int, str, int]] = field(default_factory=list)
    recent: list[JoinLine] = field(default_factory=list)
    total: int = 0


def _who_link(guild_id: int, user_id: int, name: str) -> Markup:
    return tag("a", name, href=f"/servers/{guild_id}/members/{user_id}")


def _top_table(guild_id: int, rows: Sequence[tuple[int, str, int]]) -> Markup:
    if not rows:
        return tag("p", "Nobody yet.", cls="muted")
    body = [tag("tr", tag("td", _who_link(guild_id, user_id, name)), tag("td", f"{joins:,}", cls="num")) for user_id, name, joins in rows]
    return tag("div", tag("table", tag("thead", tag("tr", tag("th", "Member"), tag("th", "Brought in"))), tag("tbody", *body)), cls="tablewrap")


def invites_page(view: InvitesView, csrf: str, flashes: Sequence[tuple[str, str]] = (), when: Any = None) -> str:
    from .web_pages import when as default_when

    when = when or default_when
    head = _head("Invites", f"{view.guild_name} · who brought whom", view.guild_id)
    if not view.loaded:
        state: Any = tag("p", "This part of the bot isn't running.", cls="muted")
    elif not view.enabled:
        state = tag("p", "Invite tracking is switched off for this server. ", tag("a", "Switch it on →", href=f"/servers/{view.guild_id}#invites"), cls="help")
    elif not view.can_look:
        state = tag("p", "⚠️ The bot can't read this server's invites. Give its role the ", tag("strong", "Manage Server"), " permission.", cls="err-text")
    else:
        state = tag("p", "✅ Invite tracking is on. ", tag("a", "Settings →", href=f"/servers/{view.guild_id}#invites"), cls="help")
    note = tag("p", "How it works: Discord doesn't say which invite a person used, so the bot compares how often each invite had been used just before "
                    "and just after they joined. That is a good guess, not a proof. When two people join at the same moment, when an invite is used "
                    "up, when the server's own custom link is used, or while the bot is off, it can only say it couldn't tell.", cls="help")
    status = tag("section", tag("h2", "Invite tracking"), state, note, cls="card")
    tops = tag("div", tag("section", tag("h2", "Last 30 days"), _top_table(view.guild_id, view.month), cls="card"),
               tag("section", tag("h2", "All time"), _top_table(view.guild_id, view.ever), cls="card"), cls="grid charts gap")
    if view.recent:
        rows = []
        for line in view.recent:
            by: Any = _who_link(view.guild_id, line.inviter_id, line.inviter) if line.inviter_id else tag("span", "couldn't tell", cls="faint")
            guess = "" if line.certain or not line.inviter_id else tag("span", "guess", cls="pill none")
            rows.append(tag("tr", tag("td", when(line.at), cls="num"), tag("td", _who_link(view.guild_id, line.user_id, line.user)), tag("td", by, " ", guess),
                            tag("td", tag("code", line.code) if line.code else "")))
        table: Any = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("When", "Joined", "Invited by", "Invite")))), tag("tbody", *rows)), cls="tablewrap")
    else:
        table = tag("p", "Nobody has joined since tracking started.", cls="muted")
    recent = tag("section", tag("h2", f"Latest joins ({view.total:,} written down)"), table, cls="card gap")
    return page("Invites", join([head, status, tops, recent]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- one member


@dataclass
class MemberHit:
    user_id: int
    name: str
    joined: int | None


@dataclass
class MembersView:
    guild_id: int
    guild_name: str
    query: str
    hits: list[MemberHit] = field(default_factory=list)
    more: bool = False  # there were more matches than are shown
    cached: int = 0  # how many members the bot knows by name


def members_page(view: MembersView, csrf: str, flashes: Sequence[tuple[str, str]] = (), when: Any = None) -> str:
    from .web_pages import when as default_when

    when = when or default_when
    base = f"/servers/{view.guild_id}/members"
    head = _head("Find a member", f"{view.guild_name} · everything about one person in one place", view.guild_id)
    form = tag("form", _label("Name or ID", tag("input", type_="text", name="q", value=view.query, maxlength="100", placeholder="a name, or the long number (their ID)", autofocus=not view.query)),
               tag("button", "Search", type_="submit"), tag("a", "Clear", href=base, cls="btn quiet") if view.query else "", method="get", action=base, cls="filters")
    if not view.query:
        results: Any = tag("p", f"Type a name, or the person's ID (even if they left or were banned). The bot knows {view.cached:,} members by name.", cls="muted")
    elif not view.hits:
        results = tag("p", "Nobody here has a name like that. If they left, try their ID: it works for anybody.", cls="muted")
    else:
        rows = [tag("tr", tag("td", tag("a", hit.name, href=f"{base}/{hit.user_id}")), tag("td", str(hit.user_id), cls="num faint"), tag("td", when(hit.joined), cls="num")) for hit in view.hits]
        more = tag("p", "Only the first matches are shown. Type more of the name.", cls="muted") if view.more else ""
        results = tag("div", tag("table", tag("thead", tag("tr", tag("th", "Member"), tag("th", "ID"), tag("th", "Joined"))), tag("tbody", *rows)), cls="tablewrap"), more
    return page("Find a member", join([head, tag("section", form, results, cls="card")]), active="servers", csrf=csrf, flashes=flashes)


@dataclass
class MemberCase:
    number: int
    action: str
    moderator: str
    reason: str
    at: int
    active: bool


@dataclass
class MemberView:
    guild_id: int
    guild_name: str
    user_id: int
    name: str  # "" when nobody knows the name
    avatar_url: str | None = None
    in_server: bool = False
    is_bot: bool = False
    created: int | None = None
    joined: int | None = None
    roles: list[str] = field(default_factory=list)
    timed_out: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    cases: list[MemberCase] = field(default_factory=list)
    warnings: int = 0
    notes: list[tuple[str, str, int]] = field(default_factory=list)  # (moderator, text, when)
    appeals: list[dict] = field(default_factory=list)
    modmail: list[dict] = field(default_factory=list)
    xp: tuple[int, int, int | None, int] | None = None  # (level, xp, rank, messages)
    coins: dict | None = None
    invite: str = ""  # a sentence: who invited them
    banned_on: int | None = None  # when this server banned them (0 = long ago, time not known)
    shared_ban: str = ""  # the reason, when they are on the shared ban list
    names_known: list[str] = field(default_factory=list)  # names the bot wrote down when they were banned
    actions: Any = None  # a web_pages_v16.MemberActions, or None to leave the "Take action" card out


def _facts(rows: Sequence[tuple[str, Any]]) -> Markup:
    return tag("dl", *(item for label, value in rows if value not in (None, "", []) for item in (tag("dt", label), tag("dd", value))), cls="facts")


def member_page(view: MemberView, csrf: str, flashes: Sequence[tuple[str, str]] = (), when: Any = None) -> str:
    from .web_pages import icon, when as default_when

    when = when or default_when
    base = f"/servers/{view.guild_id}"
    shown = view.name or f"user {view.user_id}"
    state = "in the server" if view.in_server else ("not in the server" if view.name or view.cases or view.notes else "unknown here")
    head = tag("div", icon(shown, view.avatar_url, big=True),
               tag("div", tag("h1", shown), tag("div", f"{view.guild_name} · ID {view.user_id} · {state}", cls="muted small")),
               tag("span", cls="spacer"), tag("a", "← Find another member", href=f"{base}/members", cls="btn quiet"), cls="page-head")

    flags = []
    if view.banned_on is not None:
        flags.append(tag("span", "banned here" + (f" {when(view.banned_on)}" if view.banned_on else ""), cls="pill off"))
    if view.shared_ban:
        flags.append(tag("span", "on the shared ban list", cls="pill off"))
    if view.timed_out:
        flags.append(tag("span", "timed out now", cls="pill off"))
    if view.is_bot:
        flags.append(tag("span", "a bot", cls="pill none"))
    alert = tag("div", *flags, cls="chips gap") if flags else ""

    about = tag("section", tag("h2", "About"), _facts([
        ("Account made", when(view.created)), ("Joined this server", when(view.joined)), ("How they joined", view.invite),
        ("Roles", ", ".join(view.roles)), ("Level", f"{view.xp[0]} · {view.xp[1]:,} XP" + (f" · rank #{view.xp[2]}" if view.xp[2] else "") + f" · {view.xp[3]:,} messages" if view.xp else ""),
        ("Coins", f"{view.coins['wallet']:,} in the wallet, {view.coins['bank']:,} in the bank" if view.coins else ""),
        ("Names when banned", ", ".join(view.names_known)), ("Shared ban list", view.shared_ban)]), cls="card")

    counts = tag("div", *(tag("span", name, tag("span", str(count), cls="pill none"), cls="chip") for name, count in sorted(view.counts.items())), cls="chips") if view.counts else ""
    if view.cases:
        rows = [tag("tr", tag("td", f"#{c.number}", cls="num"), tag("td", c.action + ("" if c.active else " (ended)")), tag("td", c.moderator), tag("td", c.reason or "—", cls="reason"),
                    tag("td", when(c.at), cls="num")) for c in view.cases]
        table: Any = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Case", "Action", "Moderator", "Reason", "When")))), tag("tbody", *rows)), cls="tablewrap")
    else:
        table = tag("p", "No cases.", cls="muted")
    total = sum(view.counts.values())
    cases = tag("section", tag("h2", f"Cases ({total})" + (f" · {view.warnings} active warning{'s' if view.warnings != 1 else ''}" if view.warnings else "")), counts, table,
                tag("p", tag("a", "All cases of this member →", href=f"{base}/cases?user={view.user_id}", cls="btn quiet")) if total else "", cls="card gap")

    if view.notes:
        notes_body: Any = tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("When", "Moderator", "Note")))),
                                         tag("tbody", *(tag("tr", tag("td", when(at), cls="num"), tag("td", mod), tag("td", text, cls="reason")) for mod, text, at in view.notes))), cls="tablewrap")
    else:
        notes_body = tag("p", "No notes.", cls="muted")
    notes = tag("section", tag("h2", f"Staff notes ({len(view.notes)})"), notes_body, cls="card gap")

    talk = []
    if view.appeals:
        talk.append(tag("h3", "Ban appeals"))
        talk.append(tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Sent", "Status", "Case", "What they wrote")))),
                                   tag("tbody", *(tag("tr", tag("td", when(a["created_at"]), cls="num"), tag("td", tag("span", a["status"], cls="pill none")),
                                                  tag("td", f"#{a['case_number']}" if a["case_number"] else "", cls="num"), tag("td", a["text"], cls="reason")) for a in view.appeals))), cls="tablewrap"))
    if view.modmail:
        talk.append(tag("h3", "Modmail"))
        talk.append(tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in ("Started", "Status", "Closed")))),
                                   tag("tbody", *(tag("tr", tag("td", when(m["created_at"]), cls="num"), tag("td", tag("span", m["status"], cls="pill none")), tag("td", when(m["closed_at"]), cls="num"))
                                                  for m in view.modmail))), cls="tablewrap"))
    conversations = tag("section", tag("h2", "Appeals and modmail"), *talk, cls="card gap") if talk else ""
    act: Any = ""
    if view.actions is not None:
        from .web_pages_v16 import member_actions

        act = member_actions(f"{base}/members/{view.user_id}", view.actions, csrf)
    return page(shown, join([head, alert, about, act, cases, notes, conversations]), active="servers", csrf=csrf, flashes=flashes)
