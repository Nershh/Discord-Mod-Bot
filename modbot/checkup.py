"""The "What's broken?" page: things that are set up in a server but can't work right now.

It only reads. It looks for permissions the bot is missing, channels and roles that were deleted, channels the bot can't post
in, and roles it is supposed to hand out but that sit above its own role.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

from .gate_engine import gate_active

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

BAD, WARN = "bad", "warn"

# (permission, what Discord calls it, what stops working without it)
NEEDED: tuple[tuple[str, str, str], ...] = (
    ("view_channel", "View Channels", "the bot can't see channels, so most features stop"),
    ("send_messages", "Send Messages", "welcome messages, logs, games and announcements can't be posted"),
    ("embed_links", "Embed Links", "logs and most replies are boxes, which need this"),
    ("attach_files", "Attach Files", "ticket transcripts and profile cards can't be sent"),
    ("read_message_history", "Read Message History", "transcripts, starboard and message editing need it"),
    ("manage_messages", "Manage Messages", "AutoMod and /purge can't delete anything"),
    ("manage_roles", "Manage Roles", "role menus, level roles, mutes and verification can't give roles"),
    ("manage_channels", "Manage Channels", "tickets, voice rooms and lockdown can't make or change channels"),
    ("moderate_members", "Time Out Members", "timeouts don't work"),
    ("kick_members", "Kick Members", "/kick and raid protection can't remove anyone"),
    ("ban_members", "Ban Members", "bans don't work"),
    ("view_audit_log", "View Audit Log", "anti-nuke and the logs can't tell who did something"),
)


@dataclass(frozen=True)
class Problem:
    level: str
    feature: str
    what: str
    fix: str


@dataclass(frozen=True)
class Place:
    """A channel or role that a feature remembers."""

    feature: str
    ident: int
    fix: str
    embeds: bool = True
    voice: bool = False
    hand_out: bool = False  # roles only: the bot has to be able to give it


def _ident(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


async def _saved(bot: "ModBot", guild_id: int, key: str) -> dict:
    try:
        value = await bot.db.get_json(guild_id, key)
    except Exception:
        log.exception("Couldn't read the %s settings of server %s", key, guild_id)
        return {}
    return value if isinstance(value, dict) else {}


def _switched_on(config: dict) -> bool:
    return bool(config) and config.get("enabled", True) is not False


async def places(bot: "ModBot", guild: Any) -> tuple[list[Place], list[Place]]:
    """(channels, roles) that are remembered for this server."""
    channels: list[Place] = []
    roles: list[Place] = []
    gid = guild.id

    def channel(feature: str, value: Any, fix: str, **extra: Any) -> None:
        if _ident(value):
            channels.append(Place(feature, _ident(value), fix, **extra))

    def role(feature: str, value: Any, fix: str, **extra: Any) -> None:
        if _ident(value):
            roles.append(Place(feature, _ident(value), fix, **extra))

    settings = await bot.db.get_settings(gid)
    channel("Mod-log", settings["modlog_channel_id"], "Pick another under Logs, welcome and warnings.")
    channel("Event log", settings["log_channel_id"], "Pick another under Logs, welcome and warnings.")
    channel("Welcome messages", settings["welcome_channel_id"], "Pick another under Logs, welcome and warnings.", embeds=False)
    role("Role for new members", settings["autorole_id"], "Pick another under Logs, welcome and warnings.", hand_out=True)

    simple = (  # (saved under, feature, key of the channel, how to fix it, needs embeds)
        ("goodbye", "Goodbye messages", "Pick another under Logs, welcome and warnings.", False),
        ("birthdays", "Birthdays", "Run /birthday setup again.", True),
        ("counting", "Counting game", "Run /config counting again.", False),
        ("freegames", "Free games", "Run /freegames setup again.", True),
        ("notify", "Live alerts", "Use the Live alerts page to repair it.", True),
        ("starboard", "Starboard", "Run /config starboard setup again.", True),
        ("suggestions", "Suggestions", "Run /suggest setup again.", True),
        ("trivia", "Daily trivia", "Run /trivia setup again.", True),
        ("weekly", "Weekly contest", "Run /weekly setup again.", True),
        ("economy", "Economy channel", "Run /economy setup again.", True),
        ("reports", "Reports", "Run /config reports setup again.", True),
        ("voicelog", "Voice log", "Run /config voicelog again.", True),
        ("netban", "Shared ban list alerts", "Pick another under Shared ban list.", True),
        ("evasion", "Ban-evasion alert", "Pick another under Ban-evasion alert.", True),
    )
    for key, feature, fix, embeds in simple:
        config = await _saved(bot, gid, key)
        if _switched_on(config):
            channel(feature, config.get("channel_id"), fix, embeds=embeds)
            if key in ("birthdays", "freegames", "notify"):
                role(feature, config.get("role_id"), fix, hand_out=True)

    for key, feature, fix in (("modmail", "Modmail", "Pick another under Modmail."), ("appeals", "Ban appeals", "Pick another under Ban appeals.")):
        config = await _saved(bot, gid, key)
        if config.get("enabled"):
            channel(feature, config.get("channel_id"), fix)
            role(feature, config.get("role_id"), fix)

    tickets = await _saved(bot, gid, "tickets")
    channel("Ticket message", tickets.get("panel_channel_id"), "Pick another under Tickets and send the message again.")
    channel("Ticket category", tickets.get("category_id"), "Pick another under Tickets.", embeds=False)
    role("Ticket staff role", tickets.get("support_role_id"), "Pick another under Tickets.")

    counter = await _saved(bot, gid, "membercount")
    for key, label in (("channel_id", "Member counter"), ("online_channel_id", "Online counter")):
        channel(label, counter.get(key), "Run /config membercount setup again.", voice=True)

    voice = await _saved(bot, gid, "voice")
    channel("Voice rooms (join to create)", voice.get("hub_id"), "Run /vc setup again.", voice=True)

    music = await _saved(bot, gid, "music")
    channel("Music commands", music.get("channel_id"), "Run /music setup again.")
    channel("Music 24/7 channel", music.get("stay_channel_id"), "Pick another under Music.", voice=True)

    xp = await _saved(bot, gid, "xp")
    if _switched_on(xp):
        channel("XP channel", xp.get("channel_id"), "Run /xp setup again.")
        if xp.get("announce") == "channel":
            channel("Level-up messages", xp.get("announce_channel_id"), "Pick another under XP and levels.")
        for level, ident in (xp.get("roles") or {}).items():
            role(f"Level {level} role", ident, "Run /xp setup again, or move the role below mine.", hand_out=True)

    menu = await _saved(bot, gid, "selfroles")
    channel("Role menu", menu.get("channel_id"), "Use the Self-assign roles page.")
    for entry in menu.get("roles") or []:
        role("Role menu", entry.get("role_id"), "Remove it on the Self-assign roles page, or move it below my role.", hand_out=True)

    mute = await _saved(bot, gid, "mute")
    role("Muted role (/mute)", mute.get("role_id"), "Run /muterole setup.", hand_out=True)

    gate = await _saved(bot, gid, "gate")
    if gate_active(gate):
        channel("Verification gate", gate.get("channel_id"), "Run /gate off, then /gate on.")
        role("Verification gate", gate.get("role_id"), "Run /gate off, then /gate on.", hand_out=True)
    verify = await _saved(bot, gid, "verification")
    channel("Verify button", verify.get("channel_id"), "Run /config verification again.")
    role("Verify button", verify.get("role_id"), "Run /config verification again.", hand_out=True)

    for item in await bot.db.shop_list(gid):
        role(f"Shop item “{item.name}”", item.role_id, "Remove the item with /economy shopadmin, or move the role below mine.", hand_out=True)
    for post in await bot.db.sched_list(gid):
        channel(f"Scheduled announcement #{post['id']}", post["channel_id"], "Remove it with /post schedule remove.", embeds=False)
    for channel_id, _ in await bot.db.sticky_list(gid):
        channel("Sticky note", channel_id, "Remove it with /post sticky remove.")
    for row in await bot.db.web_post_waiting(gid):
        channel("A message waiting to be sent", row["channel_id"], "Cancel it on the Messages page.", embeds=False)
    return channels, roles


def _missing_here(channel: Any, me: Any, place: Place) -> list[str]:
    perms = channel.permissions_for(me)
    needed: list[tuple[str, str]] = [("view_channel", "View Channel")]
    if place.voice:
        needed.append(("connect", "Connect"))
    elif hasattr(channel, "send") and not hasattr(channel, "text_channels"):
        needed.append(("send_messages", "Send Messages"))
        if place.embeds:
            needed.append(("embed_links", "Embed Links"))
    return [label for name, label in needed if not getattr(perms, name, True)]


def _unique(problems: Iterable[Problem]) -> list[Problem]:
    seen: set[Problem] = set()
    out = []
    for problem in problems:
        if problem not in seen:
            seen.add(problem)
            out.append(problem)
    return sorted(out, key=lambda p: p.level != BAD)


async def check_guild(bot: "ModBot", guild: Any) -> list[Problem]:
    """Everything that is wrong in this server, the serious things first."""
    me = guild.me
    found: list[Problem] = []
    mine = me.guild_permissions
    if not mine.administrator:
        for name, label, effect in NEEDED:
            if not getattr(mine, name):
                found.append(Problem(WARN, "Bot permissions", f"The bot doesn't have “{label}”: {effect}.",
                                     "Server Settings → Roles → the bot's role → switch it on."))
    channels, roles = await places(bot, guild)
    for place in channels:
        channel = guild.get_channel(place.ident)
        if channel is None:
            found.append(Problem(BAD, place.feature, "Its channel was deleted.", place.fix))
            continue
        missing = _missing_here(channel, me, place)
        if missing:
            found.append(Problem(BAD, place.feature, f"In #{channel.name} the bot is missing {', '.join(missing)}.",
                                 "Change that channel's permissions for the bot's role."))
    top = me.top_role
    for place in roles:
        role = guild.get_role(place.ident)
        if role is None:
            found.append(Problem(BAD, place.feature, "Its role was deleted.", place.fix))
        elif place.hand_out and role >= top:
            found.append(Problem(BAD, place.feature, f"The role “{role.name}” is above the bot's own role, so the bot can't give it.",
                                 f"In Server Settings → Roles, drag “{top.name}” above “{role.name}”."))
        elif place.hand_out and getattr(role, "managed", False):
            found.append(Problem(BAD, place.feature, f"The role “{role.name}” belongs to an app or a boost and can't be handed out.", place.fix))
    return _unique(found)
