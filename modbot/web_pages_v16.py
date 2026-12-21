"""The dashboard pages that came with version 16: actions on a member, messages, giveaways and polls, tickets, "What's broken?"
and copying settings. Like the other page files, this only turns plain data into text, and all text goes through `tag()`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .web_engine import Markup, join, tag
from .web_pages import hidden_csrf, page, when

DURATIONS = (("300", "5 minutes"), ("600", "10 minutes"), ("3600", "1 hour"), ("21600", "6 hours"), ("86400", "1 day"),
             ("604800", "1 week"), ("2419200", "28 days"))


def _head(title: str, subtitle: str, guild_id: int) -> Markup:
    return tag("div", tag("h1", title), tag("span", subtitle, cls="muted"), tag("span", cls="spacer"),
               tag("a", "← Back to the server", href=f"/servers/{guild_id}", cls="btn quiet"), cls="page-head")


def _form(path: str, csrf: str, *children: Any, cls: str | None = None) -> Markup:
    return tag("form", hidden_csrf(csrf), *children, method="post", action=path, cls=cls)


def _row(label: str, control: Markup, help_text: str = "") -> Markup:
    return tag("div", tag("label", label, control), tag("span", help_text, cls="help") if help_text else "", cls="field wide")


def _select(name: str, options: Sequence[tuple[Any, str]], chosen: Any = "") -> Markup:
    return tag("select", *(tag("option", text, value=str(value), selected=str(value) == str(chosen)) for value, text in options), name=name)


def _table(heads: Sequence[str], rows: Sequence[Markup]) -> Markup:
    return tag("div", tag("table", tag("thead", tag("tr", *(tag("th", h) for h in heads))), tag("tbody", *rows)), cls="tablewrap")


def _button(path: str, csrf: str, words: str, label: str, cls: str = "quiet") -> Markup:
    return _form(path, csrf, tag("button", words, type_="submit", cls=cls, aria_label=label), cls="inline-form")


# --------------------------------------------------------------------------- what can be done to a member


@dataclass
class MemberActions:
    blocked: dict[str, str] = field(default_factory=dict)  # action -> why it can't be done ("" or missing = it can)
    muted: bool = False
    timed_out: bool = False


def member_actions(base: str, actions: MemberActions, csrf: str) -> Markup:
    """The "Take action" card of the member page. `base` is the member's own address."""

    def block(key: str, title: str, *controls: Any, button: str, cls: str = "") -> Markup:
        why = actions.blocked.get(key, "")
        if why:
            return tag("div", tag("h3", title), tag("p", why, cls="muted"), cls="field")
        return tag("div", tag("h3", title),
                   _form(f"{base}/{key}", csrf, *controls,
                         tag("div", tag("button", button, type_="submit", cls=cls or None), cls="actions")), cls="field")

    def reason(required: bool = False) -> Markup:
        return tag("label", "Reason" + ("" if required else " (optional)"),
                   tag("input", type_="text", name="reason", maxlength="400", required=required))

    def length() -> Markup:
        return tag("label", "For how long", _select("seconds", DURATIONS, "600"))

    parts = [
        block("warn", "Warn", reason(True), button="Warn them"),
        block("timeout", "Time out", tag("div", length(), reason(), cls="filters"), button="Time them out"),
    ]
    if actions.timed_out:
        parts.append(block("untimeout", "Remove the timeout", button="Remove the timeout", cls="quiet"))
    parts.append(block("mute", "Mute", tag("div", length(), reason(), cls="filters"), button="Mute them"))
    if actions.muted:
        parts.append(block("unmute", "Unmute", button="Unmute them", cls="quiet"))
    parts.append(block("note", "Add a staff note",
                       tag("label", "Note (only staff see it)", tag("textarea", name="text", rows="3", maxlength="1000", required=True)),
                       button="Save the note", cls="quiet"))
    return tag("section", tag("h2", "Take action"),
               tag("p", "Warnings, timeouts and mutes are saved as cases, shown in the mod-log and, if you have that switched on, "
                        "sent to the member. The bot is recorded as the moderator.", cls="help"), *parts, cls="card gap")


# --------------------------------------------------------------------------- messages


@dataclass
class PostRow:
    post_id: int
    channel: str
    words: str
    at: int
    state: str = "waiting"
    note: str = ""
    link: str = ""


@dataclass
class Preview:
    content: str = ""
    title: str = ""
    text: str = ""
    color: str = "#5865F2"
    image: str = ""
    footer: str = ""
    box: bool = False


@dataclass
class MessagesView:
    guild_id: int
    guild_name: str
    channels: list[tuple[int, str]] = field(default_factory=list)
    roles: list[tuple[int, str]] = field(default_factory=list)
    draft: dict[str, str] = field(default_factory=dict)
    channel_id: int = 0
    send_at: str = ""
    preview: Preview | None = None
    editing: tuple[int, int] | None = None  # (channel, message) when an existing message is being changed
    editing_where: str = ""
    error: str = ""
    waiting: list[PostRow] = field(default_factory=list)
    recent: list[PostRow] = field(default_factory=list)


def preview_card(preview: Preview) -> Markup:
    box: Any = ""
    if preview.box:
        bar = tag("svg", tag("rect", x="0", y="0", width="6", height="100", fill=preview.color), viewBox="0 0 6 100",
                  preserveAspectRatio="none", cls="bar", aria_hidden="true")
        box = tag("div", bar, tag("div",
                                  tag("strong", preview.title) if preview.title else "",
                                  tag("div", preview.text, cls="said") if preview.text else "",
                                  tag("div", f"🖼 Picture: {preview.image}", cls="muted small") if preview.image else "",
                                  tag("div", preview.footer, cls="muted small") if preview.footer else ""), cls="embed")
    return tag("div", tag("div", preview.content, cls="said") if preview.content else "", box, cls="preview")


def messages_page(view: MessagesView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/messages"
    draft = view.draft
    head = _head("Messages", f"{view.guild_name} · write what the bot says", view.guild_id)
    parts: list[Any] = [head]
    if view.error:
        parts.append(tag("div", view.error, cls="notice error"))
    if view.preview is not None:
        parts.append(tag("section", tag("h2", "Preview"), preview_card(view.preview), cls="card"))

    def text_input(name: str, limit: int, placeholder: str = "") -> Markup:
        return tag("input", type_="text", name=name, value=draft.get(name, ""), maxlength=str(limit), placeholder=placeholder)

    fields = [
        _row("Message", tag("textarea", draft.get("content", ""), name="content", rows="5", maxlength="2000"),
             "Plain text, shown above the box. **bold**, *italics* and links work."),
        tag("h3", "Box (optional)"),
        _row("Heading", text_input("title", 256)),
        _row("Text", tag("textarea", draft.get("text", ""), name="text", rows="6", maxlength="4000")),
        _row("Colour", text_input("color", 20, "#5865F2"), "A code like #5865F2, or a name like red."),
        _row("Picture link", text_input("image", 500, "https://…")),
        _row("Small text at the bottom", text_input("footer", 2048)),
    ]
    if view.editing:
        channel_id, message_id = view.editing
        form = _form(f"{base}/edit", csrf,
                     tag("input", type_="hidden", name="channel", value=str(channel_id)),
                     tag("input", type_="hidden", name="message", value=str(message_id)),
                     *fields,
                     tag("div", tag("button", "Preview", type_="submit", name="do", value="preview", cls="quiet"),
                         tag("button", "Save the changes", type_="submit", name="do", value="save"),
                         tag("a", "Stop editing", href=base, cls="btn quiet"), cls="actions"))
        parts.append(tag("section", tag("h2", f"Editing a message in {view.editing_where}"),
                         tag("p", "Editing never pings anyone.", cls="help"), form, cls="card gap"))
    else:
        form = _form(base, csrf,
                     _row("Channel", _select("channel", [("", "Pick a channel"), *view.channels], view.channel_id or "")),
                     _row("Ping a role", _select("role", [("", "Nobody"), *view.roles], draft.get("role", "")),
                          "@everyone is never used."),
                     *fields,
                     _row("Send later", tag("input", type_="datetime-local", name="when", value=view.send_at),
                          "Only for “Schedule”. The time is the clock of the computer the bot runs on."),
                     tag("div", tag("button", "Preview", type_="submit", name="do", value="preview", cls="quiet"),
                         tag("button", "Send now", type_="submit", name="do", value="send"),
                         tag("button", "Schedule", type_="submit", name="do", value="schedule", cls="quiet"), cls="actions"))
        parts.append(tag("section", tag("h2", "New message"), form, cls="card gap"))

    if view.waiting:
        rows = [tag("tr", tag("td", when(row.at), cls="num"), tag("td", row.channel), tag("td", row.words, cls="reason"),
                    tag("td", _form(f"{base}/cancel", csrf, tag("input", type_="hidden", name="id", value=str(row.post_id)),
                                    tag("button", "Cancel", type_="submit", cls="quiet"), cls="inline-form")))
                for row in view.waiting]
        parts.append(tag("section", tag("h2", "Waiting to be sent"), _table(("When", "Channel", "Message", ""), rows), cls="card gap"))
    if view.recent:
        rows = []
        for row in view.recent:
            edit: Any = tag("a", "Edit", href=f"{base}?edit={row.link}", cls="btn quiet") if row.link else ""
            state = tag("span", row.state, cls="pill on" if row.state == "sent" else "pill off", title=row.note or None)
            rows.append(tag("tr", tag("td", when(row.at), cls="num"), tag("td", row.channel),
                            tag("td", row.words, tag("div", row.note, cls="muted small") if row.note else "", cls="reason"),
                            tag("td", state), tag("td", edit)))
        parts.append(tag("section", tag("h2", "Sent from here"), _table(("When", "Channel", "Message", "", ""), rows), cls="card gap"))

    other = tag("form", tag("label", "Link to a message the bot posted",
                            tag("input", type_="text", name="edit", placeholder="https://discord.com/channels/…", maxlength="200")),
                tag("button", "Edit it", type_="submit", cls="quiet"), method="get", action=base, cls="filters")
    parts.append(tag("section", tag("h2", "Edit another message"),
                     tag("p", "In Discord, press and hold (or right-click) the message and choose Copy Message Link. Messages with "
                              "buttons or menus belong to a feature and can't be edited here.", cls="help"), other, cls="card gap"))
    return page("Messages", join(parts), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- giveaways and polls


@dataclass
class GiveawayRow:
    ident: int
    prize: str
    channel: str
    ends_at: int
    winners: int
    entries: int
    names: str = ""  # who won


@dataclass
class PollRow:
    ident: int
    question: str
    channel: str
    ends_at: int
    votes: int


@dataclass
class EventsView:
    guild_id: int
    guild_name: str
    channels: list[tuple[int, str]] = field(default_factory=list)
    running: list[GiveawayRow] = field(default_factory=list)
    ended: list[GiveawayRow] = field(default_factory=list)
    polls: list[PollRow] = field(default_factory=list)


def events_page(view: EventsView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/giveaways"
    head = _head("Giveaways and polls", view.guild_name, view.guild_id)
    channel = lambda: _row("Channel", _select("channel", [("", "Pick a channel"), *view.channels]))  # noqa: E731

    if view.running:
        rows = [tag("tr", tag("td", f"#{g.ident}", cls="num"), tag("td", g.prize, cls="reason"), tag("td", g.channel),
                    tag("td", when(g.ends_at), cls="num"), tag("td", str(g.entries), cls="num"),
                    tag("td", _button(f"{base}/{g.ident}/end", csrf, "End now", f"End giveaway {g.ident} now"), " ",
                        _button(f"{base}/{g.ident}/cancel", csrf, "Cancel", f"Cancel giveaway {g.ident}"))) for g in view.running]
        running: Any = _table(("", "Prize", "Channel", "Ends", "Entries", ""), rows)
    else:
        running = tag("p", "No giveaways are running.", cls="muted")
    ended: Any = ""
    if view.ended:
        rows = [tag("tr", tag("td", f"#{g.ident}", cls="num"), tag("td", g.prize, cls="reason"), tag("td", g.names or "nobody"),
                    tag("td", _button(f"{base}/{g.ident}/reroll", csrf, "Draw one more", f"Draw one more winner for giveaway {g.ident}")))
                for g in view.ended]
        ended = join([tag("h3", "Recently ended"), _table(("", "Prize", "Winners", ""), rows)])
    start_giveaway = _form(
        f"{base}/start", csrf, channel(),
        _row("Prize", tag("input", type_="text", name="prize", maxlength="200", required=True)),
        _row("How long", tag("input", type_="text", name="duration", placeholder="30m, 2h, 1d, 1w", maxlength="20", required=True)),
        _row("Winners", tag("input", type_="number", name="winners", value="1", min="1", max="20")),
        tag("div", tag("button", "Start the giveaway", type_="submit"), cls="actions"))

    if view.polls:
        rows = [tag("tr", tag("td", f"#{p.ident}", cls="num"), tag("td", p.question, cls="reason"), tag("td", p.channel),
                    tag("td", when(p.ends_at) or "when you close it", cls="num"), tag("td", str(p.votes), cls="num"),
                    tag("td", _button(f"/servers/{view.guild_id}/polls/{p.ident}/close", csrf, "Close", f"Close poll {p.ident}")))
                for p in view.polls]
        polls: Any = _table(("", "Question", "Channel", "Ends", "Votes", ""), rows)
    else:
        polls = tag("p", "No polls are open.", cls="muted")
    start_poll = _form(
        f"/servers/{view.guild_id}/polls/start", csrf, channel(),
        _row("Question", tag("input", type_="text", name="question", maxlength="250", required=True)),
        _row("Choices", tag("textarea", name="choices", rows="4", maxlength="900", required=True, placeholder="Pizza\nTacos\nSushi"),
             "2 to 10, one per line."),
        _row("How long (optional)", tag("input", type_="text", name="duration", placeholder="2h, 3d (empty = until you close it)", maxlength="20")),
        tag("div", tag("button", "Start the poll", type_="submit"), cls="actions"))

    body = join([
        head,
        tag("section", tag("h2", "Giveaways"), running, ended, cls="card"),
        tag("section", tag("h2", "Start a giveaway"), start_giveaway, cls="card gap"),
        tag("section", tag("h2", "Polls"), polls, cls="card gap"),
        tag("section", tag("h2", "Start a poll"), start_poll, cls="card gap"),
    ])
    return page("Giveaways and polls", body, active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- tickets

TICKET_PAGE = 30


@dataclass
class OpenTicket:
    name: str
    owner: str
    owner_id: int
    opened: int | None
    link: str


@dataclass
class ClosedTicket:
    ident: int
    name: str
    owner: str
    owner_id: int
    closed_by: str
    closed_at: int
    messages: int


@dataclass
class TicketsView:
    guild_id: int
    guild_name: str
    open: list[OpenTicket] = field(default_factory=list)
    closed: list[ClosedTicket] = field(default_factory=list)
    total: int = 0
    number: int = 1


def tickets_page(view: TicketsView, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{view.guild_id}/tickets"
    member = f"/servers/{view.guild_id}/members"
    head = _head("Tickets", view.guild_name, view.guild_id)
    if view.open:
        rows = [tag("tr", tag("td", t.name), tag("td", tag("a", t.owner, href=f"{member}/{t.owner_id}")), tag("td", when(t.opened), cls="num"),
                    tag("td", tag("a", "Open in Discord", href=t.link, target="_blank", rel="noopener"))) for t in view.open]
        opened: Any = _table(("Ticket", "Opened by", "When", ""), rows)
    else:
        opened = tag("p", "No tickets are open.", cls="muted")
    if view.closed:
        rows = [tag("tr", tag("td", t.name), tag("td", tag("a", t.owner, href=f"{member}/{t.owner_id}")), tag("td", t.closed_by),
                    tag("td", when(t.closed_at), cls="num"), tag("td", str(t.messages), cls="num"),
                    tag("td", tag("a", "Read", href=f"{base}/{t.ident}", cls="btn quiet"))) for t in view.closed]
        closed: Any = _table(("Ticket", "Opened by", "Closed by", "When", "Messages", ""), rows)
    else:
        closed = tag("p", "No closed tickets are saved yet. Every ticket closed from now on is kept here.", cls="muted")
    last = max(1, -(-view.total // TICKET_PAGE))
    pager = tag("div", tag("a", "← Newer", href=f"{base}?page={view.number - 1}", cls="btn quiet") if view.number > 1 else "",
                tag("span", f"Page {view.number} of {last}", cls="muted"),
                tag("a", "Older →", href=f"{base}?page={view.number + 1}", cls="btn quiet") if view.number < last else "",
                cls="actions") if last > 1 else ""
    body = join([head, tag("section", tag("h2", f"Open now ({len(view.open)})"), opened, cls="card"),
                 tag("section", tag("h2", f"Closed ({view.total})"), closed, pager, cls="card gap")])
    return page("Tickets", body, active="servers", csrf=csrf, flashes=flashes)


def transcript_page(guild_id: int, ticket: ClosedTicket, text: str, csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    base = f"/servers/{guild_id}/tickets"
    head = tag("div", tag("h1", ticket.name), tag("span", f"opened by {ticket.owner} · closed by {ticket.closed_by} {when(ticket.closed_at)}", cls="muted"),
               tag("span", cls="spacer"), tag("a", "← All tickets", href=base, cls="btn quiet"), cls="page-head")
    body = tag("section", tag("p", tag("a", "⬇️ Download as a text file", href=f"{base}/{ticket.ident}.txt", cls="btn quiet")),
               tag("pre", text, cls="detail"), cls="card")
    return page(ticket.name, join([head, body]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- what's broken


def broken_page(guild_id: int, guild_name: str, problems: Sequence[Any], csrf: str, flashes: Sequence[tuple[str, str]] = ()) -> str:
    head = _head("What's broken?", guild_name, guild_id)
    if not problems:
        body: Any = tag("section", tag("h2", "✅ Nothing found"),
                        tag("p", "Every saved channel and role exists, the bot can post where it needs to, and it has the permissions "
                                 "it uses.", cls="help"), cls="card")
    else:
        rows = [tag("tr", tag("td", "❌" if p.level == "bad" else "⚠️"), tag("td", p.feature), tag("td", p.what, cls="reason"),
                    tag("td", p.fix, cls="reason")) for p in problems]
        serious = sum(1 for p in problems if p.level == "bad")
        body = tag("section", tag("h2", f"{len(problems)} thing{'s' if len(problems) != 1 else ''} to look at"),
                   tag("p", f"❌ {serious} broken now · ⚠️ {len(problems) - serious} missing permissions that may not matter if you don't "
                            "use that feature.", cls="help"),
                   _table(("", "What", "Problem", "How to fix it"), rows), cls="card")
    again = tag("p", tag("a", "Check again", href=f"/servers/{guild_id}/broken", cls="btn quiet"), cls="page-note")
    return page("What's broken?", join([head, body, again]), active="servers", csrf=csrf, flashes=flashes)


# --------------------------------------------------------------------------- copying settings


def copy_page(guild_id: int, guild_name: str, others: Sequence[tuple[int, str]], choices: Sequence[tuple[str, str]],
              csrf: str, flashes: Sequence[tuple[str, str]] = (), results: Sequence[Any] = (), target_name: str = "") -> str:
    head = _head("Copy settings", f"from {guild_name} to another server", guild_id)
    parts: list[Any] = [head]
    if results:
        rows = [tag("tr", tag("td", "✅" if r.ok else "➖"), tag("td", r.title), tag("td", r.note, cls="reason")) for r in results]
        parts.append(tag("section", tag("h2", f"Copied to {target_name}"), _table(("", "Settings", "What happened"), rows), cls="card"))
    if not others:
        parts.append(tag("section", tag("p", "The bot is only in this one server, so there is nowhere to copy to.", cls="muted"), cls="card gap"))
    else:
        ticks = [tag("label", tag("input", type_="checkbox", name=f"copy_{key}", value="on"), title, cls="checkrow") for key, title in choices]
        form = _form(
            f"/servers/{guild_id}/copy", csrf,
            _row("Copy to", _select("target", [("", "Pick a server"), *others])),
            tag("h3", "What to copy"), *ticks,
            tag("label", tag("input", type_="checkbox", name="sure", value="on"), "Yes, replace those settings in that server",
                cls="checkrow"),
            tag("div", tag("button", "Copy", type_="submit"), cls="actions"))
        parts.append(tag("section", tag("p", "Channels and roles are matched by name. When the other server has no match, its own "
                                             "choice stays. Members' data (XP, coins, cases) is never copied.", cls="help"),
                         form, cls="card gap"))
    return page("Copy settings", join(parts), active="servers", csrf=csrf, flashes=flashes)
