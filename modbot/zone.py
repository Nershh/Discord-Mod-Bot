"""Shared helpers for the channels the bot creates: permission rules, finding what already exists, and the
"✨ Bot Zone" category that holds the economy, XP, free-games and role-menu channels.

Used by /setup and by each feature's own `setup` command, so both build exactly the same thing and a second
run reuses what is already there instead of making copies.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Sequence

import discord

from .utils import truncate

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

ZONE_KEY = "botzone"  # kv_config: {"category_id": ...}
CATEGORY_NAME = "✨ Bot Zone"
REASON = "Bot Zone setup"

# Seconds to wait after every channel, role or permission change /setup makes. Discord limits how fast a bot may
# create and edit things; going slower than the limit means the bot never has to stop and wait it out.
PACE_SECONDS = 1.0


async def pause(seconds: float | None = None) -> None:
    """Wait a moment between Discord changes (tests set PACE_SECONDS to 0)."""
    delay = PACE_SECONDS if seconds is None else seconds
    if delay > 0:
        await asyncio.sleep(delay)


# --------------------------------------------------------------------------- permission helpers


def overwrite(guild: discord.Guild, **permissions: bool | None) -> discord.PermissionOverwrite:
    """A PermissionOverwrite containing only permissions the bot holds itself.

    Discord rejects overwrites that touch permissions the creator doesn't have, so anything the bot
    is missing is left out rather than making the whole channel fail to create.
    """
    mine = guild.me.guild_permissions
    return discord.PermissionOverwrite(
        **{name: value for name, value in permissions.items() if value is not None and getattr(mine, name)}
    )


def private_overwrites(
    guild: discord.Guild,
    staff: discord.Role,
    *,
    staff_can_send: bool | None,
    higher: Iterable[discord.Role | None] = (),
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    """Only the staff role (and any `higher` ranks, like Admin and Owner) and the bot can see the channel."""
    wanted = {
        guild.default_role: overwrite(guild, view_channel=False),
        guild.me: overwrite(
            guild, view_channel=True, send_messages=True, embed_links=True, attach_files=True, read_message_history=True
        ),
    }
    for role in (staff, *higher):
        if role is not None:
            wanted[role] = overwrite(guild, view_channel=True, read_message_history=True, send_messages=staff_can_send)
    return wanted


def read_only_overwrites(guild: discord.Guild) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    """Everyone can read, nobody but the bot can post, react or start threads."""
    return {
        guild.default_role: overwrite(
            guild,
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            add_reactions=False,
            create_public_threads=False,
            create_private_threads=False,
        ),
        guild.me: overwrite(
            guild, view_channel=True, send_messages=True, embed_links=True, attach_files=True, read_message_history=True
        ),
    }


def announcement_overwrites(
    guild: discord.Guild, writers: Iterable[discord.Role | None]
) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    """A read-only channel where only staff (the `writers`: Staff, Admin, Owner) and the bot may post.

    Like every normal channel it has no "everyone may view" line, so the verification gate hides it from
    members who haven't verified yet.
    """
    wanted = zone_overwrites(guild, "readonly")
    wanted[guild.default_role] = overwrite(  # members may react (👍), but not write or start threads
        guild, send_messages=False, create_public_threads=False, create_private_threads=False
    )
    for role in writers:
        if role is not None:
            wanted[role] = overwrite(
                guild, view_channel=True, send_messages=True, embed_links=True, attach_files=True, add_reactions=True
            )
    return wanted


def covers(current: discord.PermissionOverwrite, wanted: discord.PermissionOverwrite) -> bool:
    """True if `current` already allows and denies everything `wanted` does."""
    have_allow, have_deny = current.pair()
    want_allow, want_deny = wanted.pair()
    return (have_allow.value & want_allow.value) == want_allow.value and (
        have_deny.value & want_deny.value
    ) == want_deny.value


def why(error: discord.HTTPException) -> str:
    if isinstance(error, discord.Forbidden):
        return "I don't have permission for that. Check my role's permissions and that it sits high enough."
    return truncate(error.text or str(error), 150)


def _bot_overwrite(guild: discord.Guild) -> discord.PermissionOverwrite:
    return overwrite(
        guild,
        view_channel=True,
        send_messages=True,
        embed_links=True,
        attach_files=True,
        read_message_history=True,
        add_reactions=True,
        manage_messages=True,
    )


def zone_overwrites(guild: discord.Guild, mode: str) -> dict[discord.abc.Snowflake, discord.PermissionOverwrite]:
    """Permissions for a Bot Zone channel.

    "open": members chat here · "readonly": only the bot posts · "commands": members may type, but only to use
    the commands that belong to the channel (the ChannelRules cog deletes everything else they write).

    Nothing here says "everyone may view": when the verification gate is on, these channels stay hidden from
    members who haven't verified yet, exactly like every other normal channel.
    """
    wanted = {guild.me: _bot_overwrite(guild)}
    if mode == "readonly":
        wanted[guild.default_role] = overwrite(
            guild,
            send_messages=False,
            add_reactions=False,
            create_public_threads=False,
            create_private_threads=False,
        )
    elif mode == "commands":
        wanted[guild.default_role] = overwrite(
            guild,
            send_messages=True,
            use_application_commands=True,
            add_reactions=False,
            create_public_threads=False,
            create_private_threads=False,
        )
    return wanted


async def repair(channel: discord.abc.GuildChannel, wanted: dict) -> list[str]:
    """Put back the permissions this channel is supposed to have, leaving anything extra alone. Returns problems."""
    problems = []
    for target, desired in wanted.items():
        if covers(channel.overwrites_for(target), desired):
            continue
        merged = channel.overwrites_for(target)
        merged.update(**{name: value for name, value in desired if value is not None})
        try:
            await channel.set_permissions(target, overwrite=merged, reason=REASON)
        except discord.HTTPException as error:
            problems.append(f"Couldn't fix permissions on {channel.name}: {why(error)}")
            break
        await pause()
    return problems


# --------------------------------------------------------------------------- the channels


@dataclass(frozen=True, slots=True)
class Place:
    """One channel or category the bot looks after: what it is called now, and what it may have been called before.

    Finding the right one is how /setup avoids making copies: an existing channel with one of these names is
    reused (and renamed to the current name if it still has an old one) instead of a second one being created.
    """

    name: str
    topic: str = ""
    mode: str = "open"  # text channels: see zone_overwrites
    kind: type = discord.TextChannel
    older: tuple[str, ...] = ()  # earlier names this channel had; recognised anywhere in the server
    inside: tuple[str, ...] = ()  # plain names (like "verify") recognised only inside the bot's own categories
    local: bool = False  # the current name is a plain one too ("mod-log"): only recognised inside our categories
    prefix: str | None = None  # counters: any channel whose name starts like this ("👥 Members:")


ZoneChannel = Place  # the Bot Zone channels below are Places too


STAFF_CATEGORY = Place("🔒 Staff", kind=discord.CategoryChannel)
INFO_CATEGORY = Place("📌 Start Here", kind=discord.CategoryChannel, older=("📌 Start here",))
HANGOUT_CATEGORY = Place("🎉 Hangout", kind=discord.CategoryChannel)
TICKET_CATEGORY = Place("🎫 Tickets", kind=discord.CategoryChannel)
VOICE_CATEGORY = Place("🔊 Voice Rooms", kind=discord.CategoryChannel)
ZONE_CATEGORY = Place(CATEGORY_NAME, kind=discord.CategoryChannel)

MOD_LOG = Place("mod-log", "Moderation cases and alerts", "private", local=True)
EVENT_LOG = Place("event-log", "Message, member, role and channel events", "private", local=True)
VOICE_LOG = Place(
    "voice-log", "Who joins, leaves, moves, mutes and deafens in voice channels", "private", local=True
)
REPORTS = Place("reports", "Reports from members", "private", local=True)
VERIFY = Place("✅・verify", "Press the button to get access", "readonly", inside=("verify",))
WELCOME = Place("👋・welcome", "Say hello to new members", "readonly", inside=("welcome",))
ANNOUNCEMENTS = Place("📢・announcements", "News and updates from the staff", "announce")
GENERAL = Place("💬・general", "Chat about anything", "open")
PICTURES = Place("📸・pictures", "Share your photos and screenshots", "open")
MEMES = Place("😂・memes", "Memes and funny stuff", "open")
TICKET_PANEL = Place(
    "🎫・open-a-ticket", "Need help? Open a private ticket", "readonly", inside=("open-a-ticket",)
)

VOICE_HUB = Place("➕ Create your room", kind=discord.VoiceChannel)
MEMBER_COUNT = Place("👥 Members: 0", kind=discord.VoiceChannel, prefix="👥 Members:")
ONLINE_COUNT = Place("🟢 Online: 0", kind=discord.VoiceChannel, prefix="🟢 Online:")

ECONOMY = Place("💰・economy", "Coins, jobs, fishing, the shop and the casino — try /daily, /work, /gather fish, /shop and /casino", "open")
XP = Place("📈・xp-levels", "Level-ups and rewards. Use /rank, /leaderboard and /levels here", "commands")
FREE_GAMES = Place(
    "🎁・free-games",
    "Free games on Epic and Steam, posted the moment they appear. Use /freegames now here",
    "commands",
)
COUNTING = Place(
    "🔢・counting",
    "Count up together: 1, 2, 3 … Never twice in a row. A wrong number sends us back to 1",
    "open",
)
MUSIC = Place(
    "🎶・music",
    "Ask for songs with /music play (a name or a link). Join a voice channel first",
    "commands",
)
LIVE_ALERTS = Place(
    "📡・live-alerts",
    "Streams going live and new videos from the creators this server follows",
    "readonly",
)
ROLES = Place("🎭・get-roles", "Pick the roles you want from the menu below", "readonly")
SUGGESTIONS = Place("💡・suggestions", "Share an idea with /suggest new. Everyone votes, staff decide", "readonly")
STARBOARD = Place("⭐・starboard", "The best messages in the server, picked by everyone's ⭐", "readonly")
BIRTHDAYS = Place("🎂・birthdays", "Happy birthday! Add yours with /birthday set", "readonly")
TRIVIA = Place("🧠・trivia", "A new question every day. Answer with the buttons, win coins", "readonly")


@dataclass
class Found:
    """What a search for a Place turned up."""

    channel: discord.abc.GuildChannel | None = None
    extras: list[discord.abc.GuildChannel] = field(default_factory=list)  # more copies with the same name
    by_name: bool = False  # found by its name, not by an id the bot remembered


def _pool(guild: discord.Guild, kind: type) -> list:
    if issubclass(kind, discord.CategoryChannel):
        return list(guild.categories)
    if issubclass(kind, discord.VoiceChannel):
        return list(guild.voice_channels)
    return list(guild.text_channels)


def find_place(
    guild: discord.Guild,
    place: Place,
    *,
    stored_id: int | None = None,
    within: Iterable[discord.abc.GuildChannel | None] = (),
) -> Found:
    """Look for the channel (or category) this Place describes.

    1. The one the bot remembers by id.
    2. Otherwise one with the right name. Plain names ("verify", "reports") only count inside `within` — the
       categories the bot owns — so someone else's #reports channel is never taken over.
    Any further channels with a matching name are reported as `extras`; nothing is ever deleted.
    """
    parents = {c.id for c in within if c is not None}
    anywhere = [] if place.local else [place.name, *place.older]
    only_inside = [*place.inside] + ([place.name, *place.older] if place.local else [])
    anywhere_names = {n.casefold() for n in anywhere}
    inside_names = {n.casefold() for n in only_inside}
    prefix = place.prefix.casefold() if place.prefix else None

    def named(channel: discord.abc.GuildChannel) -> bool:
        lowered = channel.name.casefold()
        if lowered in anywhere_names or (prefix is not None and lowered.startswith(prefix)):
            return True
        return lowered in inside_names and getattr(channel, "category_id", None) in parents

    stored = guild.get_channel(stored_id or 0)
    primary = stored if isinstance(stored, place.kind) else None
    matches = [c for c in _pool(guild, place.kind) if c is not primary and named(c)]
    by_name = False
    if primary is None and matches:
        # Prefer one that sits in the right place, then (for categories) the one with the most in it, then the oldest.
        primary = min(
            matches,
            key=lambda c: (getattr(c, "category_id", None) not in parents, -len(getattr(c, "channels", ())), c.id),
        )
        matches.remove(primary)
        by_name = True
    return Found(primary, matches, by_name)


def has_old_name(channel: discord.abc.GuildChannel, place: Place) -> bool:
    """True if the channel still carries one of the Place's earlier names (so it should be renamed)."""
    older = {n.casefold() for n in (*place.older, *place.inside)}
    return channel.name != place.name and channel.name.casefold() in older


def extras_text(place: Place, found: Found) -> str | None:
    """A plain-words warning about extra copies of a channel (None if there are none)."""
    if not found.extras:
        return None
    where = ", ".join(c.mention for c in found.extras[:6]) + (" …" if len(found.extras) > 6 else "")
    count = len(found.extras)
    copies = "1 extra copy" if count == 1 else f"{count} extra copies"
    return (
        f"Found {copies} of **{place.name}**: {where}. I left them alone (I never delete channels) — "
        "delete the ones you don't want."
    )


async def tidy(
    channel: discord.abc.GuildChannel,
    place: Place,
    *,
    category: discord.CategoryChannel | None = None,
    move_from: Sequence[discord.CategoryChannel | None] = (),
) -> list[str]:
    """Bring an adopted channel up to date: give it the current name, and move it out of an old category.

    Returns what changed, in plain words. Raises discord.HTTPException if Discord refuses.
    """
    changes = []
    if has_old_name(channel, place):
        before = channel.name
        await channel.edit(name=place.name, reason=REASON)
        changes.append(f"Renamed **{before}** to {channel.mention}")
        await pause()
    old_homes = {c.id for c in move_from if c is not None}
    if category is not None and getattr(channel, "category_id", None) in old_homes and channel.category_id != category.id:
        await channel.edit(category=category, reason=REASON)
        changes.append(f"Moved {channel.mention} into **{category.name}**")
        await pause()
    return changes


async def order_categories(categories: Sequence[discord.CategoryChannel | None]) -> bool:
    """Put the categories in this order, one after the other, starting where the first one already is.

    Does nothing if they are already in that order (other categories between them are fine). Returns True if
    they ended up in order. Categories somebody else made are never moved.
    """
    wanted = [c for c in categories if c is not None]

    def in_order() -> bool:
        return all(a.position < b.position for a, b in zip(wanted, wanted[1:]))

    if len(wanted) < 2 or in_order():
        return True
    for previous, category in zip(wanted, wanted[1:]):
        try:
            await category.move(after=previous, reason=REASON)
        except discord.HTTPException:
            return False  # the caller tells the person how to drag them into place
        await pause(PACE_SECONDS * 2)  # let Discord's update reach us before the next move is worked out
    return in_order()


async def find_bot_message(
    channel: discord.abc.Messageable,
    bot_id: int,
    *,
    titles: Iterable[str] = (),
    description: str | None = None,
    limit: int = 50,
) -> discord.Message | None:
    """The newest message this bot posted in `channel` whose first embed has one of these titles (or this text).

    Used to take over a panel (verify button, ticket button, role menu) that an earlier run already posted, so a
    second run never posts a second one next to it.
    """
    wanted = set(titles)
    try:
        async for message in channel.history(limit=limit):
            if message.author.id != bot_id or not message.embeds:
                continue
            embed = message.embeds[0]
            if wanted and embed.title not in wanted:
                continue
            if description is not None and embed.description != description:
                continue
            return message
    except discord.HTTPException:
        return None
    return None


async def ensure_category(
    bot: "ModBot", guild: discord.Guild, place: Place = ZONE_CATEGORY
) -> tuple[discord.CategoryChannel, bool]:
    """The Bot Zone category: the one we made before, else one with the same name, else a new one."""
    stored = await bot.db.get_json(guild.id, ZONE_KEY) or {}
    category = find_place(guild, place, stored_id=stored.get("category_id")).channel
    created = category is None
    if category is None:
        category = await guild.create_category(place.name, overwrites={guild.me: _bot_overwrite(guild)}, reason=REASON)
        await pause()
    if stored.get("category_id") != category.id:
        await bot.db.set_json(guild.id, ZONE_KEY, {**stored, "category_id": category.id})
    return category, created


async def configure_channel(
    bot: "ModBot",
    guild: discord.Guild,
    place: Place,
    key: str,
    *,
    channel: discord.TextChannel | None = None,
    field: str = "channel_id",
    defaults: dict | None = None,
) -> tuple[discord.TextChannel, bool, list[str], dict]:
    """Point a feature at its channel: the one the admin chose, else the one we made before, else a new one.

    The channel id is saved in the feature's settings (`key`). `defaults` are settings to add when they aren't there
    yet. Returns (channel, created, problems, the settings).
    """
    config = dict(await bot.db.get_json(guild.id, key) or {})
    created, problems = False, []
    if channel is None:
        category, _ = await ensure_category(bot, guild)
        channel, created, problems = await ensure_channel(guild, place, stored_id=config.get(field), category=category)
    config[field] = channel.id
    for name, value in (defaults or {}).items():
        config.setdefault(name, value)
    await bot.db.set_json(guild.id, key, config)
    rules = bot.get_cog("ChannelRules")
    if rules is not None:
        rules.forget(guild.id)
    return channel, created, problems, config


async def ensure_channel(
    guild: discord.Guild,
    spec: Place,
    *,
    stored_id: int | None,
    category: discord.CategoryChannel | None,
    within: Iterable[discord.CategoryChannel | None] = (),
) -> tuple[discord.TextChannel, bool, list[str]]:
    """Reuse the channel we made before (or one with the same name), else create it.

    Returns (channel, created, problems). Missing permissions on an existing channel are repaired.
    """
    wanted = zone_overwrites(guild, spec.mode)
    channel = find_place(guild, spec, stored_id=stored_id, within=[category, *within]).channel
    if channel is not None:
        return channel, False, await repair(channel, wanted)
    channel = await guild.create_text_channel(
        spec.name, category=category, overwrites=wanted, topic=spec.topic, reason=REASON
    )
    await pause()
    return channel, True, []


# --------------------------------------------------------------------------- pinging a role


async def send_with_role_ping(
    channel: discord.abc.Messageable, role: discord.Role | None, **kwargs
) -> discord.Message | None:
    """Send a message that really notifies `role`, even though the role isn't normally pingable.

    If the bot has "Mention Everyone" (or the role is mentionable) a normal send is enough. Otherwise the role is
    made pingable for the moment of the post and switched back right after.
    """
    if role is None:
        return await channel.send(**kwargs)
    guild = role.guild
    allowed = discord.AllowedMentions(roles=[role])
    can_ping = role.mentionable or channel.permissions_for(guild.me).mention_everyone
    toggled = False
    if not can_ping and guild.me.guild_permissions.manage_roles and role < guild.me.top_role and not role.managed:
        try:
            await role.edit(mentionable=True, reason="Pinging the role for a free-game post")
            toggled = True
        except discord.HTTPException:
            log.warning("Couldn't make %s pingable in guild %s", role.name, guild.id)
    try:
        return await channel.send(allowed_mentions=allowed, **kwargs)
    finally:
        if toggled:
            try:
                await role.edit(mentionable=False, reason="Done pinging the role")
            except discord.HTTPException:
                log.warning("Couldn't switch %s back to not-pingable in guild %s", role.name, guild.id)


def pages_from_lines(
    title: str, lines: list[str], *, per_page: int = 10, color: int = 0x5865F2, empty: str = "Nothing here yet."
) -> list[discord.Embed]:
    """Chunk lines into embeds (one line per row, no blank lines between)."""
    if not lines:
        return [discord.Embed(title=title, description=empty, color=color)]
    chunks = [lines[i : i + per_page] for i in range(0, len(lines), per_page)]
    pages = []
    for number, chunk in enumerate(chunks, start=1):
        embed = discord.Embed(title=title, description="\n".join(chunk), color=color)
        embed.set_footer(text=f"Page {number}/{len(chunks)}")
        pages.append(embed)
    return pages
