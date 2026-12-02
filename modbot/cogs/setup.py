from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping

import discord
from discord import app_commands
from discord.ext import commands

from .. import music_engine, ranks, xp_engine, zone
from ..helpers import chunk_lines
from ..ui import ask_confirmation
from ..utils import COLOR_SUCCESS, COLOR_WARN, ModError, guarded
from ..zone import (
    ANNOUNCEMENTS,
    BIRTHDAYS,
    COUNTING,
    ECONOMY,
    EVENT_LOG,
    FREE_GAMES,
    GENERAL,
    HANGOUT_CATEGORY,
    INFO_CATEGORY,
    MEMBER_COUNT,
    MEMES,
    MOD_LOG,
    MUSIC,
    ONLINE_COUNT,
    PICTURES,
    REPORTS,
    ROLES,
    STAFF_CATEGORY,
    STARBOARD,
    SUGGESTIONS,
    TICKET_CATEGORY,
    TICKET_PANEL,
    TRIVIA,
    VERIFY,
    VOICE_CATEGORY,
    VOICE_HUB,
    VOICE_LOG,
    WELCOME,
    XP,
    ZONE_CATEGORY,
    Found,
    Place,
    announcement_overwrites,
    ensure_category,
    extras_text,
    find_bot_message,
    find_place,
    has_old_name,
    order_categories,
    pause,
    private_overwrites,
    read_only_overwrites,
    tidy,
    why,
    zone_overwrites,
)
from .antiraid import CONFIG_KEY as RAID_CONFIG_KEY
from .antiraid import DEFAULTS as RAID_DEFAULTS
from .reports import REPORT_KEY
from .selfroles import SELFROLES_KEY
from .tickets import DEFAULT_PANEL_TITLE
from .welcome import DEFAULT_VERIFY_TITLE, DEFAULT_WELCOME

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

SETUP_KEY = ranks.SETUP_KEY
REASON = "Server setup (/setup)"

STAFF_ROLE_NAME = ranks.STAFF_ROLE_NAME
MEMBER_ROLE_NAME = "Member"  # what the Verify button gives (it used to be called "Verified")
OLD_MEMBER_ROLE_NAME = "Verified"

VERIFY_TITLE = "📜 Server rules — read, then verify"
# Basic rules for the #verify message. Everything is plain text, so an admin can post their own with /config verification setup.
RULES = (
    "**1. Be kind and respectful.** No harassment, hate speech, threats or personal attacks.",
    "**2. No spam or advertising.** No unwanted invites, links, self-promotion or repeated messages.",
    "**3. Keep it appropriate.** No NSFW, gore or illegal content, including in names, avatars and statuses.",
    "**4. Protect privacy.** Don't share your own or anyone else's personal information.",
    "**5. Use the right channels** and follow the staff's instructions.",
    "**6. Follow Discord's** [Terms of Service](https://discord.com/terms) and "
    "[Community Guidelines](https://discord.com/guidelines).",
)


def verify_description() -> str:
    """The text of the #verify message: the rules, then what the button does."""
    return (
        "\n".join(RULES)
        + "\n\nBreaking the rules can get you a warning, a mute or a ban."
        + "\nPress the button below to confirm you've read them and get access."
    )


# Applied the first time /setup runs only, so a re-run never undoes what an admin changed afterwards.
DEFAULT_THRESHOLDS = ((3, "timeout", 60 * 60), (5, "tempban", 3 * 24 * 60 * 60))
DEFAULT_WARN_EXPIRY_DAYS = 30


# --------------------------------------------------------------------------- what /setup looks after


@dataclass(frozen=True, slots=True)
class Item:
    """One channel or category /setup is responsible for."""

    key: str  # where its id is kept in the setup record (unless `source` says another feature keeps it)
    place: Place
    needs: str = "core"  # core, or the /setup option that switches it on: welcome, voice, member_count, bot_zone
    parent: str | None = None  # key of the category it belongs in
    source: tuple[str, str] | None = None  # (record, field) of another feature that remembers this channel's id
    move_from: str | None = None  # key of an older category it used to live in


LAYOUT: tuple[Item, ...] = (
    # categories first, so the channels below can be matched against "the categories I own"
    Item("staff_category_id", STAFF_CATEGORY),
    Item("info_category_id", INFO_CATEGORY),
    Item("hangout_category_id", HANGOUT_CATEGORY),
    Item("ticket_category_id", TICKET_CATEGORY),
    Item("voice_category_id", VOICE_CATEGORY, needs="voice"),
    Item("zone_category_id", ZONE_CATEGORY, needs="bot_zone", source=("botzone", "category_id")),
    Item("modlog_channel_id", MOD_LOG, parent="staff_category_id"),
    Item("eventlog_channel_id", EVENT_LOG, parent="staff_category_id"),
    Item("reports_channel_id", REPORTS, parent="staff_category_id"),
    Item("voicelog_channel_id", VOICE_LOG, parent="staff_category_id", source=("voicelog", "channel_id")),
    Item("verify_channel_id", VERIFY, parent="info_category_id"),
    Item("welcome_channel_id", WELCOME, needs="welcome", parent="info_category_id"),
    Item("announcements_channel_id", ANNOUNCEMENTS, parent="info_category_id"),
    Item("general_channel_id", GENERAL, parent="hangout_category_id"),
    Item("pictures_channel_id", PICTURES, parent="hangout_category_id"),
    Item("memes_channel_id", MEMES, parent="hangout_category_id"),
    Item("ticket_channel_id", TICKET_PANEL, parent="ticket_category_id", move_from="info_category_id"),
    Item("hub_channel_id", VOICE_HUB, needs="voice", parent="voice_category_id", source=("voice", "hub_id")),
    Item("members_channel_id", MEMBER_COUNT, needs="member_count", source=("membercount", "channel_id")),
    Item("online_channel_id", ONLINE_COUNT, needs="member_count", source=("membercount", "online_channel_id")),
    Item("economy_channel_id", ECONOMY, needs="bot_zone", parent="zone_category_id", source=("economy", "channel_id")),
    Item("xp_channel_id", XP, needs="bot_zone", parent="zone_category_id", source=("xp", "channel_id")),
    Item("freegames_channel_id", FREE_GAMES, needs="bot_zone", parent="zone_category_id", source=("freegames", "channel_id")),
    Item("counting_channel_id", COUNTING, needs="bot_zone", parent="zone_category_id", source=("counting", "channel_id")),
    Item("music_channel_id", MUSIC, needs="bot_zone", parent="zone_category_id", source=("music", "channel_id")),
    Item("suggestions_channel_id", SUGGESTIONS, needs="bot_zone", parent="zone_category_id", source=("suggestions", "channel_id")),
    Item("starboard_channel_id", STARBOARD, needs="bot_zone", parent="zone_category_id", source=("starboard", "channel_id")),
    Item("birthdays_channel_id", BIRTHDAYS, needs="bot_zone", parent="zone_category_id", source=("birthdays", "channel_id")),
    Item("trivia_channel_id", TRIVIA, needs="bot_zone", parent="zone_category_id", source=("trivia", "channel_id")),
    Item("roles_channel_id", ROLES, needs="bot_zone", parent="info_category_id", source=("selfroles", "channel_id")),
)
RECORDS = sorted({item.source[0] for item in LAYOUT if item.source})

# The categories, in the order they are put in on the server.
CATEGORY_ORDER = (
    "info_category_id",
    "hangout_category_id",
    "voice_category_id",
    "ticket_category_id",
    "zone_category_id",
    "staff_category_id",
)
CATEGORY_ORDER_TEXT = "Start Here, Hangout, Voice Rooms, Tickets, Bot Zone, Staff"


@dataclass
class Finding:
    item: Item
    found: Found
    action: str  # "reuse", "rename" (renamed or moved) or "create"


def survey(
    guild: discord.Guild, state: Mapping[str, Any], records: Mapping[str, Mapping[str, Any]], flags: Mapping[str, bool]
) -> list[Finding]:
    """Look at every channel and category /setup manages and say what it would do with each. Changes nothing."""
    findings: list[Finding] = []
    owned: list[discord.abc.GuildChannel] = []
    located: dict[str, discord.abc.GuildChannel | None] = {}

    def stored(item: Item) -> int | None:
        if item.source:
            return (records.get(item.source[0]) or {}).get(item.source[1])
        return state.get(item.key)

    for item in LAYOUT:
        if item.needs != "core" and not flags.get(item.needs, True):
            continue
        is_category = issubclass(item.place.kind, discord.CategoryChannel)
        found = find_place(guild, item.place, stored_id=stored(item), within=owned)
        if is_category and found.channel is not None:
            owned.append(found.channel)
        located[item.key] = found.channel
        if found.channel is None:
            action = "create"
        else:
            old_home = located.get(item.move_from) if item.move_from else None
            moving = old_home is not None and getattr(found.channel, "category_id", None) == old_home.id
            action = "rename" if moving or has_old_name(found.channel, item.place) else "reuse"
        findings.append(Finding(item, found, action))
    return findings


# --------------------------------------------------------------------------- run bookkeeping


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)
    problems: int = 0

    def done(self, text: str) -> None:
        self.lines.append(f"✅ {text}")

    def kept(self, text: str) -> None:
        self.lines.append(f"☑️ {text}")

    def note(self, text: str) -> None:
        """Something to know or do, but not a problem (so the report doesn't say 'with problems')."""
        self.lines.append(f"ℹ️ {text}")

    def warn(self, text: str) -> None:
        self.lines.append(f"⚠️ {text}")
        self.problems += 1

    def fail(self, label: str, reason: str) -> None:
        self.lines.append(f"❌ **{label}** — {reason}")
        self.problems += 1


@dataclass
class Run:
    guild: discord.Guild
    state: dict[str, Any]
    report: Report = field(default_factory=Report)
    staff: discord.Role | None = None
    admin: discord.Role | None = None
    owner: discord.Role | None = None
    member: discord.Role | None = None  # the role the Verify button gives (called Verified before)
    bypass: discord.Role | None = None
    no_embeds: discord.Role | None = None
    info: discord.CategoryChannel | None = None
    staff_param: discord.Role | None = None
    voice: bool = True
    member_count: bool = True
    gate: bool = False
    welcome: bool = True
    bot_zone: bool = True
    free_games_role: discord.Role | None = None

    @property
    def flags(self) -> dict[str, bool]:
        return {
            "welcome": self.welcome,
            "voice": self.voice,
            "member_count": self.member_count,
            "bot_zone": self.bot_zone,
        }

    def higher(self) -> list[discord.Role]:
        """Admin and Owner (whichever exist): they see everything Staff sees."""
        return [role for role in (self.admin, self.owner) if role is not None]


class ServerSetup(commands.Cog):
    """`/setup`: one command that builds the whole server layout and switches the moderation features on."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._running: set[int] = set()

    def _cog(self, name: str) -> Any:
        cog = self.bot.get_cog(name)
        if cog is None:
            raise ModError(f"The {name} module isn't loaded.")
        return cog

    # ------------------------------------------------------------------ building blocks

    async def _save(self, run: Run) -> None:
        await self.bot.db.set_json(run.guild.id, SETUP_KEY, run.state)
        for name in ("AutoMod", "ChannelRules"):  # they keep a short-lived copy of the roles and channels
            cog = self.bot.get_cog(name)
            if cog is not None:
                cog.forget(run.guild.id)

    @staticmethod
    def _existing(run: Run, key: str, kind: type) -> Any:
        channel = run.guild.get_channel(run.state.get(key) or 0)
        return channel if isinstance(channel, kind) else None

    def _ours(self, run: Run) -> list[discord.CategoryChannel]:
        """The categories /setup owns (so a plain name like "verify" only counts inside them)."""
        found = [run.guild.get_channel(run.state.get(item.key) or 0) for item in LAYOUT if item.key.endswith("category_id")]
        return [c for c in found if isinstance(c, discord.CategoryChannel)]

    async def _repair(self, run: Run, channel: discord.abc.GuildChannel, wanted: dict) -> None:
        """Put back the permissions this channel is supposed to have, leaving anything extra alone."""
        for problem in await zone.repair(channel, wanted):
            run.report.warn(problem)

    @staticmethod
    def _role_named(guild: discord.Guild, name: str) -> discord.Role | None:
        for role in guild.roles:
            if role.name.casefold() == name.casefold() and not role.managed and not role.is_default():
                return role
        return None

    async def _role(
        self,
        run: Run,
        key: str,
        name: str,
        colour: discord.Colour,
        *,
        wanted: discord.Role | None = None,
        permissions: discord.Permissions | None = None,
        hoist: bool = False,
    ) -> tuple[discord.Role, bool]:
        """The role we made before (or one with this name), else a new one. Returns (role, was_created)."""
        guild = run.guild
        role = wanted or guild.get_role(run.state.get(key) or 0) or self._role_named(guild, name)
        if role is not None:
            run.state[key] = role.id
            run.report.kept(f"Using the existing role {role.mention}")
            return role, False
        role = await guild.create_role(
            name=name,
            permissions=permissions if permissions is not None else discord.Permissions.none(),
            colour=colour,
            hoist=hoist,
            reason=REASON,
        )
        await pause()
        run.state[key] = role.id
        run.report.done(f"Created the role {role.mention}")
        return role, True

    async def _member_role(self, run: Run) -> discord.Role:
        """The role the Verify button gives: **Member**. A role from before the rename ("Verified") is renamed, not copied."""
        guild = run.guild
        earlier = (
            guild.get_role(run.state.get("verified_role_id") or 0)
            or self._role_named(guild, MEMBER_ROLE_NAME)
            or self._role_named(guild, OLD_MEMBER_ROLE_NAME)
        )
        role, created = await self._role(
            run,
            "verified_role_id",
            MEMBER_ROLE_NAME,
            discord.Colour.green(),
            wanted=earlier,
            permissions=ranks.role_permissions(guild, ranks.MEMBER_PERMISSIONS),
            hoist=True,
        )
        if created or role.name.casefold() != OLD_MEMBER_ROLE_NAME.casefold():
            return role  # new, already called Member, or given a name of the admin's own: left alone
        if any(other != role and other.name.casefold() == MEMBER_ROLE_NAME.casefold() for other in guild.roles):
            run.report.warn(
                f"There is already a different role called {MEMBER_ROLE_NAME}, so I left {role.mention} named "
                f"{OLD_MEMBER_ROLE_NAME}. Rename or merge one of them in Server Settings → Roles."
            )
            return role
        try:
            await role.edit(name=MEMBER_ROLE_NAME, reason=REASON)
        except discord.HTTPException as error:
            run.report.warn(
                f"Couldn't rename {role.mention} to {MEMBER_ROLE_NAME} ({why(error)}). Rename it yourself in Server Settings → Roles."
            )
            return role
        await pause()
        run.report.done(f"Renamed the {OLD_MEMBER_ROLE_NAME} role to {role.mention}")
        return role

    async def _ensure_role(
        self, run: Run, role: discord.Role | None, name: str, names: tuple[str, ...], what: str, *, hoist: bool = True
    ) -> None:
        """Give one of our roles the permissions it is meant to have, and the "show separately" setting.

        It only ever adds, so anything an admin added by hand stays. A role the admin picked or renamed themselves
        (it no longer has the name /setup gave it) is left alone. Only permissions the bot holds itself can be handed out.
        """
        if role is None or role.managed or role.name.casefold() != name.casefold():
            return
        wanted = ranks.role_permissions(run.guild, names)
        current = role.permissions
        missing = [n for n in names if getattr(wanted, n) and not getattr(current, n)]
        show = hoist and not role.hoist
        if not missing and not show:
            return
        changes: dict[str, Any] = {}
        if missing:
            merged = role.permissions
            merged.update(**{n: True for n in missing})
            changes["permissions"] = merged
        if show:
            changes["hoist"] = True
        try:
            await role.edit(reason=REASON, **changes)
        except discord.HTTPException as error:
            run.report.warn(f"Couldn't update {role.mention} ({why(error)}). Check that my role is above it.")
            return
        await pause()
        parts = []
        if missing:
            parts.append(f"gave it {what}")
        if show:
            parts.append("turned on “Display role members separately from online members”")
        run.report.done(f"Updated {role.mention}: " + " and ".join(parts))

    async def _hierarchy(self, guild: discord.Guild) -> tuple[dict[int, discord.Role], discord.Role | None]:
        """Every role with its current position as Discord reports it right now, and the bot's own highest role.

        The list the bot keeps in memory can be out of date just after roles were created, so this asks Discord.
        """
        try:
            fresh = await guild.fetch_roles()
        except discord.HTTPException:
            fresh = list(guild.roles)
        by_id = {role.id: role for role in fresh}
        return by_id, await ranks.highest_own_role(guild, by_id)

    async def _category(self, run: Run, key: str, place: Place, wanted: dict) -> discord.CategoryChannel:
        found = find_place(run.guild, place, stored_id=run.state.get(key))
        category = found.channel
        if category is not None:
            run.state[key] = category.id
            try:
                changes = await tidy(category, place)
            except discord.HTTPException as error:
                changes = []
                run.report.warn(f"Couldn't rename **{category.name}**: {why(error)}")
            await self._repair(run, category, wanted)
            for change in changes:
                run.report.done(change)
            if not changes:
                run.report.kept(f"Category **{category.name}** already exists")
            return category
        category = await run.guild.create_category(place.name, overwrites=wanted, reason=REASON)
        await pause()
        run.state[key] = category.id
        run.report.done(f"Created category **{category.name}**")
        return category

    async def _text(
        self,
        run: Run,
        key: str,
        place: Place,
        category: discord.CategoryChannel,
        wanted: dict,
        *,
        move_from: list[discord.CategoryChannel | None] | None = None,
    ) -> tuple[discord.TextChannel, bool]:
        """The channel we made before — found by its id, else by name, so a lost database never makes a copy."""
        found = find_place(run.guild, place, stored_id=run.state.get(key), within=[*self._ours(run), category])
        channel = found.channel
        if channel is not None:
            run.state[key] = channel.id
            try:
                changes = await tidy(channel, place, category=category, move_from=move_from or ())
            except discord.HTTPException as error:
                changes = []
                run.report.warn(f"Couldn't rename or move **{channel.name}**: {why(error)}")
            await self._repair(run, channel, wanted)
            for change in changes:
                run.report.done(change)
            if not changes:
                run.report.kept(f"{channel.mention} already exists")
            return channel, False
        channel = await run.guild.create_text_channel(
            place.name, category=category, overwrites=wanted, topic=place.topic, reason=REASON
        )
        await pause()
        run.state[key] = channel.id
        run.report.done(f"Created {channel.mention}")
        return channel, True

    @staticmethod
    async def _message_exists(channel: discord.TextChannel, message_id: int | None) -> bool:
        if not message_id:
            return False
        try:
            await channel.fetch_message(message_id)
        except discord.NotFound:
            return False
        return True

    async def _panel(
        self,
        run: Run,
        key: str,
        channel: discord.TextChannel,
        configure: Callable[[bool], Awaitable[discord.Message | None]],
        label: str,
        *,
        titles: tuple[str, ...] = (),
    ) -> bool:
        """Post a button panel unless one of ours is already there. Returns True if it was posted now.

        "One of ours" is the message we remember, or — if the database was lost — one the bot posted earlier in this
        channel with the same title. Settings are saved either way."""
        exists = await self._message_exists(channel, run.state.get(key))
        if not exists and titles:
            earlier = await find_bot_message(channel, self.bot.user.id, titles=titles)
            if earlier is not None:
                run.state[key] = earlier.id
                exists = True
        message = await configure(not exists)
        if message is not None:
            run.state[key] = message.id
            run.report.done(f"Posted the {label} in {channel.mention}")
            return True
        run.report.kept(f"The {label} in {channel.mention} is still there")
        return False

    # ------------------------------------------------------------------ the steps

    async def _step_check(self, run: Run) -> None:
        """Look at what is already in the server before anything is created, and say what was found."""
        records = {name: await self.bot.db.get_json(run.guild.id, name) or {} for name in RECORDS}
        findings = survey(run.guild, run.state, records, run.flags)
        reused = sum(1 for f in findings if f.action != "create")
        fresh = sum(1 for f in findings if f.action == "create")
        run.report.note(
            f"I checked the server first: {reused} of the {len(findings)} channels and categories I need already "
            f"exist and will be reused, {fresh} are new."
        )
        for finding in findings:
            text = extras_text(finding.item.place, finding.found)
            if text:
                run.report.warn(text)

    async def _step_staff_role(self, run: Run) -> None:
        run.staff, _ = await self._role(
            run,
            ranks.STAFF_KEY,
            STAFF_ROLE_NAME,
            discord.Colour.blue(),
            wanted=run.staff_param,
            permissions=ranks.role_permissions(run.guild, ranks.STAFF_PERMISSIONS),
            hoist=True,
        )
        await self._ensure_role(
            run, run.staff, STAFF_ROLE_NAME, ranks.STAFF_PERMISSIONS, "the basic moderation permissions"
        )

    async def _step_ranks(self, run: Run) -> None:
        """Create Admin and Owner, the roles above Staff (the last step puts every role in its place)."""
        if run.staff is None:
            raise ModError("skipped: the staff role isn't available")
        guild = run.guild
        admin_names, owner_names = ranks.admin_permissions(), ranks.owner_permissions()
        run.admin, _ = await self._role(
            run,
            ranks.ADMIN_KEY,
            ranks.ADMIN_ROLE_NAME,
            discord.Colour.orange(),
            permissions=ranks.role_permissions(guild, admin_names),
            hoist=True,
        )
        run.owner, _ = await self._role(
            run,
            ranks.OWNER_KEY,
            ranks.OWNER_ROLE_NAME,
            discord.Colour.gold(),
            permissions=ranks.role_permissions(guild, owner_names),
            hoist=True,
        )
        await self._ensure_role(
            run, run.admin, ranks.ADMIN_ROLE_NAME, admin_names, "every permission except Administrator"
        )
        await self._ensure_role(
            run, run.owner, ranks.OWNER_ROLE_NAME, owner_names, "the Administrator permission (and every other one)"
        )
        lacking = ranks.missing_permissions(guild, owner_names)
        if "Administrator" in lacking:
            run.report.warn(
                "Owner can't get **Administrator** (and Admin can't get every permission) because I don't have it myself, "
                "and Discord only lets me hand out permissions I hold. To fix that: tick Administrator on my role in "
                "Server Settings → Roles, then run `/setup` again."
            )

    async def _step_staff_channels(self, run: Run) -> None:
        if run.staff is None:
            raise ModError("skipped: the staff role isn't available")
        guild, staff, higher = run.guild, run.staff, run.higher()
        category = await self._category(
            run, "staff_category_id", STAFF_CATEGORY, private_overwrites(guild, staff, staff_can_send=None, higher=higher)
        )
        read_only = private_overwrites(guild, staff, staff_can_send=False, higher=higher)
        settings = await self.bot.db.get_settings(guild.id)

        channel, created = await self._text(run, "modlog_channel_id", MOD_LOG, category, read_only)
        if created or not guild.get_channel(settings["modlog_channel_id"] or 0):
            await self.bot.db.update_settings(guild.id, modlog_channel_id=channel.id)

        channel, created = await self._text(run, "eventlog_channel_id", EVENT_LOG, category, read_only)
        if created or not guild.get_channel(settings["log_channel_id"] or 0):
            await self.bot.db.update_settings(guild.id, log_channel_id=channel.id)

        channel, created = await self._text(run, "reports_channel_id", REPORTS, category, read_only)
        stored = await self.bot.db.get_json(guild.id, REPORT_KEY)
        if created or not stored or not guild.get_channel(stored.get("channel_id") or 0):
            await self.bot.db.set_json(guild.id, REPORT_KEY, {"channel_id": channel.id})

        channel, created = await self._text(run, "voicelog_channel_id", VOICE_LOG, category, read_only)
        voicelog = self._cog("VoiceLog")
        current = (await voicelog.config(guild.id)).get("channel_id")
        if created or not guild.get_channel(current or 0):
            await voicelog.set_channel(guild.id, channel.id)

    async def _info_category(self, run: Run) -> discord.CategoryChannel:
        """The public 'start here' category, shared by the verify and welcome channels (handled once per run)."""
        if run.info is None:
            run.info = await self._category(run, "info_category_id", INFO_CATEGORY, read_only_overwrites(run.guild))
        return run.info

    async def _step_verification(self, run: Run) -> None:
        guild = run.guild
        info = await self._info_category(run)
        channel, _ = await self._text(run, "verify_channel_id", VERIFY, info, read_only_overwrites(guild))
        run.member = await self._member_role(run)
        await self._ensure_role(
            run, run.member, MEMBER_ROLE_NAME, ranks.MEMBER_PERMISSIONS, "the normal member permissions (see channels, chat, join voice)"
        )
        by_id, top = await self._hierarchy(guild)
        fresh_member = by_id.get(run.member.id, run.member)
        if run.member.managed or (top is not None and ranks.rank_key(fresh_member) >= ranks.rank_key(top)):
            run.report.warn(f"{run.member.mention} is above my highest role, so I can't give it out. Move my role higher.")
        welcome = self._cog("Welcome")
        posted = await self._panel(
            run,
            "verify_message_id",
            channel,
            lambda post: welcome.configure_verification(
                guild,
                channel,
                run.member,
                VERIFY_TITLE,
                verify_description(),
                post=post,
                message_id=run.state.get("verify_message_id"),
            ),
            "verification button",
            titles=(VERIFY_TITLE, DEFAULT_VERIFY_TITLE),
        )
        await self._add_rules(run, channel, posted=posted)

    async def _add_rules(self, run: Run, channel: discord.TextChannel, *, posted: bool) -> None:
        """Make sure the rules are in the verify message. A button posted by an earlier /setup gets them added once."""
        if posted:
            run.state["verify_rules_added"] = True
            run.report.done("The rules are in that message — customise them with `/config verification setup`")
            return
        if run.state.get("verify_rules_added"):
            return  # added earlier; whatever the message says now is left alone
        try:
            message = await channel.fetch_message(run.state.get("verify_message_id") or 0)
        except discord.NotFound:
            return
        embed = discord.Embed(title=VERIFY_TITLE, description=verify_description(), color=COLOR_SUCCESS)
        await message.edit(embed=embed)  # no `view=`: Discord keeps the button that is already on the message
        run.state["verify_rules_added"] = True
        run.report.done(f"Added basic rules to the verification message in {channel.mention}")

    async def _step_welcome(self, run: Run) -> None:
        guild = run.guild
        settings = await self.bot.db.get_settings(guild.id)
        configured = guild.get_channel(settings["welcome_channel_id"] or 0)
        mine = self._existing(run, "welcome_channel_id", discord.TextChannel)
        if configured is not None and configured != mine:
            run.state["welcome_applied"] = True
            run.report.kept(f"Welcome messages already go to {configured.mention} — left as they are")
            return

        info = await self._info_category(run)
        channel, created = await self._text(run, "welcome_channel_id", WELCOME, info, read_only_overwrites(guild))
        if configured is None and not created and run.state.get("welcome_applied"):
            run.report.kept("Welcome messages were switched off with `/config welcome off` — left that way")
            return
        fields: dict[str, Any] = {"welcome_channel_id": channel.id}
        if not settings["welcome_message"]:
            text = DEFAULT_WELCOME
            verify = guild.get_channel(run.state.get("verify_channel_id") or 0)
            if verify is not None:
                text += f" Head to {verify.mention} to read the rules and verify."
            fields["welcome_message"] = text
        await self.bot.db.update_settings(guild.id, **fields)
        run.state["welcome_applied"] = True
        run.report.done(f"New members are welcomed in {channel.mention} (change it with `/config welcome set`)")

    async def _step_announcements(self, run: Run) -> None:
        guild = run.guild
        info = await self._info_category(run)
        writers = [role for role in (run.staff, *run.higher()) if role is not None]
        channel, created = await self._text(
            run, "announcements_channel_id", ANNOUNCEMENTS, info, announcement_overwrites(guild, writers)
        )
        if created:
            run.report.note(
                f"Everyone can read and react in {channel.mention}; only Staff, Admin and Owner can post. "
                f"Members who pick the 📢 Announcements role in 🎭・get-roles can be pinged there."
            )

    async def _step_hangout(self, run: Run) -> None:
        guild = run.guild
        category = await self._category(run, "hangout_category_id", HANGOUT_CATEGORY, zone_overwrites(guild, "open"))
        for key, place in (
            ("general_channel_id", GENERAL),
            ("pictures_channel_id", PICTURES),
            ("memes_channel_id", MEMES),
        ):
            await self._text(run, key, place, category, zone_overwrites(guild, "open"))

    async def _step_tickets(self, run: Run) -> None:
        if run.staff is None:
            raise ModError("skipped: the staff role isn't available")
        guild = run.guild
        old_home = await self._info_category(run)
        private = await self._category(
            run,
            "ticket_category_id",
            TICKET_CATEGORY,
            private_overwrites(guild, run.staff, staff_can_send=None, higher=run.higher()),
        )
        # The panel lives in the Tickets category (readable by everyone, even though the category is private).
        channel, _ = await self._text(
            run, "ticket_channel_id", TICKET_PANEL, private, read_only_overwrites(guild), move_from=[old_home]
        )
        tickets = self._cog("Tickets")
        await self._panel(
            run,
            "ticket_message_id",
            channel,
            lambda post: tickets.configure(guild, channel, run.staff, private, post=post),
            "ticket panel",
            titles=(DEFAULT_PANEL_TITLE,),
        )

    async def _step_mute_role(self, run: Run) -> None:
        guild = run.guild
        mute = self._cog("Mute")
        role, created = await mute.ensure_role(guild)
        if created:
            await pause()
        ok, failed = await mute.sync_channels(guild, role)
        run.report.done(f"{'Created' if created else 'Using'} the {role.mention} role — blocked from talking in {ok} channels")
        if failed:
            run.report.warn(f"I couldn't block the Muted role in {failed} channel(s): I'm missing Manage Permissions there.")
        if await ranks.cannot_hand_out(guild, role):
            run.report.warn(f"{role.mention} is above my highest role, so `/mute` can't hand it out. Move my role higher.")
        missing = mute.unblockable(guild)
        if missing:
            run.report.warn(
                f"The Muted role can still use: {', '.join(missing)}. Discord only lets me deny permissions I hold — "
                "re-invite me with the link in the README."
            )

    async def _step_special_roles(self, run: Run) -> None:
        """AutoMod Bypass (staff give it) and No Embeds/GIFs (staff hand it out by hand)."""
        guild = run.guild
        run.bypass, bypass_new = await self._role(run, ranks.BYPASS_KEY, ranks.BYPASS_ROLE_NAME, discord.Colour.teal())
        if bypass_new:
            run.report.note(
                f"Staff give {run.bypass.mention} with `/bypass give @member`; AutoMod never acts on someone who has it."
            )
        run.no_embeds, embeds_new = await self._role(
            run, ranks.NO_EMBEDS_KEY, ranks.NO_EMBEDS_ROLE_NAME, discord.Colour.dark_grey()
        )
        if embeds_new:
            run.report.note(
                f"Give {run.no_embeds.mention} to someone by hand (Server Settings → Members) and they can't post embeds, "
                "link previews, GIFs or uploads anywhere."
            )
        for role in (run.bypass, run.no_embeds):
            if await ranks.cannot_hand_out(guild, role):
                run.report.warn(f"{role.mention} is above my highest role, so I can't hand it out. Move my role higher.")
        cog = self._cog("StaffRoles")
        ok, failed = await cog.sync_channels(guild, run.no_embeds)
        run.report.done(f"{run.no_embeds.mention} is blocked from embeds and uploads in {ok} channels")
        if failed:
            run.report.warn(f"I couldn't apply No Embeds/GIFs in {failed} channel(s): I'm missing Manage Permissions there.")
        lacking = cog.unblockable(guild)
        if lacking:
            run.report.warn(
                f"No Embeds/GIFs can still use: {', '.join(lacking)}. Discord only lets me deny permissions I hold — "
                "re-invite me with the link in the README."
            )

    async def _step_moderation(self, run: Run) -> None:
        guild = run.guild
        if run.state.get("defaults_applied"):
            run.report.kept("Moderation defaults were set earlier — left exactly as you have them")
            return
        automod = self._cog("AutoMod")
        config = await automod.get_config(guild.id)
        config["enabled"] = True
        await automod.save_config(guild.id, config)
        run.report.done(
            "AutoMod is on (invites, spam, mass mentions, blocked words and more — see `/automod status`). "
            "It never acts on Staff, Admin, Owner or AutoMod Bypass."
        )

        if not await self.bot.db.list_thresholds(guild.id):
            for count, action, seconds in DEFAULT_THRESHOLDS:
                await self.bot.db.set_threshold(guild.id, count, action, seconds)
            run.report.done("Automatic punishments: 3 warnings → 1h timeout, 5 warnings → 3 day ban")
        else:
            run.report.kept("You already had automatic punishments set; they're unchanged")

        settings = await self.bot.db.get_settings(guild.id)
        if not settings["warn_expiry_days"]:
            await self.bot.db.update_settings(guild.id, warn_expiry_days=DEFAULT_WARN_EXPIRY_DAYS)
            run.report.done(f"Warnings stop counting toward punishments after {DEFAULT_WARN_EXPIRY_DAYS} days")
        run.state["defaults_applied"] = True

    async def _step_antiraid(self, run: Run) -> None:
        if run.state.get("antiraid_applied"):
            run.report.kept("Anti-raid was switched on earlier — left exactly as you have it (see `/raid status`)")
            return
        guild = run.guild
        stored = await self.bot.db.get_json(guild.id, RAID_CONFIG_KEY, {})
        config = {**RAID_DEFAULTS, **stored, "enabled": True}
        await self.bot.db.set_json(guild.id, RAID_CONFIG_KEY, {**stored, "enabled": True})
        run.state["antiraid_applied"] = True
        run.report.done(
            f"Anti-raid is on: if {config['join_threshold']} people join within {config['join_interval']} seconds, "
            f"raid mode starts and new joiners are removed ({config['action']}) for {config['duration_minutes']} minutes "
            "(`/raid status`, change it with `/raid config`)"
        )
        mine = guild.me.guild_permissions
        if not (mine.kick_members and mine.ban_members):
            run.report.warn("Anti-raid needs **Kick Members** and **Ban Members** — re-invite me with the README link.")

    async def _step_antinuke(self, run: Run) -> None:
        if run.state.get("antinuke_applied"):
            run.report.kept("Anti-nuke was set up earlier — left exactly as you have it")
            return
        await self._cog("AntiNuke").enable(run.guild)
        run.state["antinuke_applied"] = True
        run.report.done(
            "Anti-nuke is on: someone who deletes 4+ channels or roles (or mass-bans) within a minute loses their roles "
            "and you get an alert (`/antinuke status`; only the server owner can change it)"
        )
        if not run.guild.me.guild_permissions.view_audit_log:
            run.report.warn("Anti-nuke needs **View Audit Log** to see what people do — re-invite me with the README link.")

    async def _step_gate(self, run: Run) -> None:
        begun = await self._cog("Gate").begin(run.guild)
        (run.report.done if begun.started else run.report.kept)(begun.text)

    async def _step_voice(self, run: Run) -> None:
        voice = self._cog("Voice")
        hub, created = await voice.configure(run.guild)
        category = hub.category
        if category is not None and category.name.casefold() == VOICE_CATEGORY.name.casefold():
            run.state["voice_category_id"] = category.id
        if created:
            run.report.done(f"Created {hub.mention} — joining it gives members a voice room of their own")
        else:
            run.report.kept(f"{hub.mention} already exists")
        if not run.guild.me.guild_permissions.move_members:
            run.report.warn("I need **Move Members** to move people into their rooms — re-invite me with the README link.")

    async def _step_member_count(self, run: Run) -> None:
        counter = self._cog("MemberCount")
        channel, created = await counter.configure(run.guild)
        if created:
            run.report.done(f"Created {channel.mention} — shows how many people are in the server")
        else:
            run.report.kept(f"{channel.mention} already exists")
        online, created = await counter.configure_online(run.guild)
        if created:
            run.report.done(f"Created {online.mention} — shows how many members are online (refreshes every 10 minutes)")
        else:
            run.report.kept(f"{online.mention} already exists")

    # ---- the Bot Zone: economy, XP, free games and the role menu

    @staticmethod
    def _zone_report(run: Run, channel: discord.TextChannel, created: bool, problems: list[str], what: str) -> None:
        if created:
            run.report.done(f"Created {channel.mention} — {what}")
        else:
            run.report.kept(f"{channel.mention} already exists")
        for problem in problems:
            run.report.warn(problem)

    async def _step_bot_zone(self, run: Run) -> None:
        category, created = await ensure_category(self.bot, run.guild)
        run.state["zone_category_id"] = category.id
        if created:
            run.report.done(f"Created the **{category.name}** category for the economy, XP and free games")
        else:
            run.report.kept(f"Category **{category.name}** already exists")

    async def _step_economy(self, run: Run) -> None:
        channel, created, problems = await self._cog("Economy").configure(run.guild)
        self._zone_report(run, channel, created, problems, "coins, jobs, fishing, robberies and the casino (`/daily`, `/work`, `/gather` and `/casino` only work in this channel)")

    async def _step_xp(self, run: Run) -> None:
        result = await self._cog("XP").configure(run.guild)
        self._zone_report(
            run,
            result.channel,
            result.channel_created,
            result.problems,
            "level-ups are announced here; members can only use `/rank`, `/leaderboard` and `/levels` in it",
        )
        have, total = result.roles_created + result.roles_reused, len(xp_engine.LEVEL_TIERS)
        if have == total:
            run.report.done(
                f"Level roles ready (up to level 100): {result.roles_created} created, {result.roles_reused} already there. "
                "Every level also pays coins."
            )
        else:
            run.report.warn(
                f"Only {have} of {total} level roles exist, so members can't get every level role yet. "
                "Levels and coin rewards still work; fix the problem above and run `/setup` again."
            )

    async def _step_freegames(self, run: Run) -> None:
        result = await self._cog("FreeGames").configure(run.guild)
        self._zone_report(
            run,
            result.channel,
            result.channel_created,
            result.problems,
            "free Epic and Steam games are posted here; members can only use `/freegames now` in it",
        )
        if result.role is not None:
            run.free_games_role = result.role
            run.report.done(f"{result.role.mention} is the role that gets pinged for free games")
        games = await self._cog("FreeGames").fetch_all()
        if games is not None:
            posted = await self._cog("FreeGames").announce(run.guild, games)
            if posted:
                run.report.done(f"Posted {posted} game(s) that are free right now")
        else:
            run.report.warn("I couldn't reach Epic or Steam just now; I'll keep trying every 30 minutes.")

    async def _step_counting(self, run: Run) -> None:
        channel, created, problems = await self._cog("Counting").configure(run.guild)
        self._zone_report(
            run,
            channel,
            created,
            problems,
            "count up together (1, 2, 3 …): one number each, never twice in a row; a mistake starts over at 1",
        )

    async def _step_music(self, run: Run) -> None:
        music = self._cog("Music")
        channel, created, problems = await music.configure(run.guild)
        self._zone_report(
            run,
            channel,
            created,
            problems,
            "ask for songs with /music play (a name or a link); I join your voice channel. Music commands only work here",
        )
        missing = music.missing()
        if missing:
            run.report.note(
                "Music needs more parts on this computer (" + ", ".join(missing) + "). "
                + music_engine.rerun_sentence() + "; `/music check` shows what is still missing."
            )

    async def _step_suggestions(self, run: Run) -> None:
        channel, created, problems = await self._cog("Polls").configure(run.guild)
        self._zone_report(run, channel, created, problems, "members share ideas with `/suggest new`, everyone votes with buttons, staff decide with `/suggest approve` and `/suggest deny`")

    async def _step_starboard(self, run: Run) -> None:
        channel, created, problems = await self._cog("Starboard").configure(run.guild)
        self._zone_report(run, channel, created, problems, "messages that get enough ⭐ reactions are shown here and pay their author coins")

    async def _step_birthdays(self, run: Run) -> None:
        channel, created, problems = await self._cog("Birthdays").configure(run.guild)
        self._zone_report(run, channel, created, problems, "birthday wishes, a coin gift and a 🎂 Birthday role for the day; members add theirs with `/birthday set`")

    async def _step_trivia(self, run: Run) -> None:
        channel, created, problems = await self._cog("Trivia").configure(run.guild)
        self._zone_report(run, channel, created, problems, "a new question every day with buttons, coins for the right answer; `/trivia play` for a quick one anytime")

    async def _step_selfroles(self, run: Run) -> None:
        info = await self._info_category(run)
        channel, created, problems = await self._cog("SelfRoles").configure(
            run.guild, category=info, extra_role=run.free_games_role
        )
        self._zone_report(run, channel, created, problems, "members pick their own roles here, including the free-games ping")

    async def _step_order(self, run: Run) -> None:
        """Put the categories in the order Start Here, Hangout, Voice Rooms, Tickets, Bot Zone, Staff."""
        categories = [run.guild.get_channel(run.state.get(key) or 0) for key in CATEGORY_ORDER]
        categories = [c for c in categories if isinstance(c, discord.CategoryChannel)]
        before = [c.position for c in categories]
        ordered = await order_categories(categories)
        if not ordered:
            run.report.warn(
                f"I couldn't put the categories in order ({CATEGORY_ORDER_TEXT}). "
                "Drag them into that order yourself."
            )
        elif [c.position for c in categories] != before:
            run.report.done(f"Put the categories in order: {CATEGORY_ORDER_TEXT}")
        else:
            run.report.kept("The categories are already in order")

    async def _step_role_order(self, run: Run) -> None:
        """Put every role of ours in its place with a single request.

        Top to bottom: Owner, Admin, Staff · everything else (your own roles, AutoMod Bypass, No Embeds/GIFs, Muted)
        · Member · the level roles, 🏆 The One and Only first · the roles people pick in 🎭・get-roles.

        The positions come straight from Discord (not from the list the bot keeps in memory, which can be out of date
        right after roles were created), and the result is checked afterwards.
        """
        guild = run.guild
        by_id, top = await self._hierarchy(guild)
        if top is None:
            run.report.warn("I couldn't tell where my own role is, so I left the roles as they are.")
            return
        top_key = ranks.rank_key(top)
        movable = sorted(
            (r for r in by_id.values() if not r.is_default() and not r.managed and ranks.rank_key(r) < top_key),
            key=ranks.rank_key,
            reverse=True,
        )
        movable_set = set(movable)

        def fresh(role: discord.Role | None) -> discord.Role | None:
            return by_id.get(role.id) if role is not None else None

        levels = (await self.bot.db.get_json(guild.id, xp_engine.XP_KEY) or {}).get("roles") or {}
        level_roles = [fresh_role for _, role_id in sorted(((int(k), v) for k, v in levels.items()), reverse=True)
                       if (fresh_role := by_id.get(role_id)) is not None]
        menu = (await self.bot.db.get_json(guild.id, SELFROLES_KEY) or {}).get("roles") or []
        menu_roles = sorted(
            (r for r in (by_id.get(entry["role_id"]) for entry in menu) if r is not None), key=ranks.rank_key, reverse=True
        )
        head = [fresh(run.owner), fresh(run.admin), fresh(run.staff)]
        tail = [fresh(run.member), *level_roles, *menu_roles]

        stuck_head = [r for r in head if r is not None and r not in movable_set]
        if stuck_head:
            run.report.warn(
                f"{' and '.join(r.mention for r in stuck_head)} can't be moved: Discord puts "
                f"{'it' if len(stuck_head) == 1 else 'them'} at position {', '.join(str(r.position) for r in stuck_head)}, "
                f"level with or above my highest role ({top.mention}, position {top.position}). "
                "Drag my role to the very top in Server Settings → Roles, then run `/setup` again."
            )
        stuck_tail = [r for r in tail if r is not None and r not in movable_set and not r.is_default()]
        if stuck_tail:
            run.report.warn(
                f"{len(stuck_tail)} role(s) (like {stuck_tail[0].mention}, position {stuck_tail[0].position}) are level with or "
                f"above my highest role ({top.mention}, position {top.position}), so I left them where they are. "
                "Drag my role to the very top in Server Settings → Roles, then run `/setup` again."
            )

        plan = ranks.plan_role_order(movable, head, tail)
        changes = ranks.new_positions(plan, ceiling=top.position)
        if not changes:
            run.report.kept("The roles are already in order")
            return
        outcome = await self._move_roles(run, plan, changes)
        if outcome == "unordered":
            # Discord said yes but the order didn't change: look again and try once more with a clean set of numbers.
            by_id, top = await self._hierarchy(guild)
            again = [by_id[r.id] for r in plan if r.id in by_id]
            if top is not None and again:
                outcome = await self._move_roles(run, again, ranks.new_positions(again, ceiling=top.position, renumber=True))
                plan = again
        if outcome == "refused":
            return
        if outcome == "unordered":
            now = {role.id: role for role in await self._fetch_roles_again(guild)}
            seen = sorted((now[r.id] for r in plan[:3] if r.id in now), key=ranks.rank_key, reverse=True)
            log.warning("Role order: Discord accepted the move but the roles are %s", [(r.name, r.position) for r in seen])
            run.report.warn(
                "Discord accepted the move, but the roles still aren't in the order I asked for"
                + (f" (right now: {', '.join(r.name for r in seen)}, top to bottom)" if seen else "")
                + ". Drag them yourself in Server Settings → Roles: Owner, Admin and Staff on top, then Member, then the "
                "level roles, and the roles from 🎭・get-roles at the bottom."
            )
        elif stuck_head or stuck_tail:
            run.report.done("Put the roles I can move in order (see the warning above for the ones I can't)")
        else:
            run.report.done(
                "Put the roles in order: Owner, Admin and Staff on top, then Member, the level roles, "
                "and the 🎭・get-roles roles at the bottom"
            )

    async def _move_roles(self, run: Run, plan: list[discord.Role], changes: dict[discord.Role, int]) -> str:
        """Send one request that puts the roles in `plan` where `changes` says, then check Discord really did it.

        Returns "ok", "refused" (Discord said no; the warning is already written) or "unordered" (it said yes, but
        the roles are not in the planned order afterwards).
        """
        guild = run.guild
        log.info("Role order: moving %s", [(role.name, role.position, place) for role, place in changes.items()])
        try:
            await guild.edit_role_positions(changes, reason=REASON)
        except discord.HTTPException as error:
            run.report.warn(
                f"Couldn't put the roles in order ({why(error)}). Drag them yourself in Server Settings → Roles: Owner, "
                "Admin and Staff on top, then Member, then the level roles (🏆 The One and Only first), and the roles from "
                "🎭・get-roles at the bottom."
            )
            return "refused"
        await pause(zone.PACE_SECONDS * 2)  # let Discord's update settle before anything else looks at the order
        return "ok" if await self._in_planned_order(guild, plan) else "unordered"

    @staticmethod
    async def _fetch_roles_again(guild: discord.Guild) -> list[discord.Role]:
        try:
            return await guild.fetch_roles()
        except discord.HTTPException:
            return list(guild.roles)

    async def _in_planned_order(self, guild: discord.Guild, plan: list[discord.Role]) -> bool:
        """Ask Discord again and check the planned roles really sit in the planned order now."""
        try:
            now = {role.id: role for role in await guild.fetch_roles()}
        except discord.HTTPException:
            return True  # can't check; the move itself was accepted
        found = [role for role in (now.get(r.id) for r in plan) if role is not None]
        return [r.id for r in sorted(found, key=ranks.rank_key, reverse=True)] == [r.id for r in plan if r.id in now]

    async def _step(self, run: Run, label: str, action: Callable[[Run], Awaitable[None]]) -> None:
        try:
            await action(run)
        except discord.HTTPException as error:
            run.report.fail(label, why(error))
        except ModError as error:
            run.report.warn(f"{label}: {error}")
        except Exception:
            log.exception("Setup step %r failed", label)
            run.report.fail(label, "something unexpected went wrong (details are in the bot's console)")
        await self._save(run)  # progress is kept even if a later step fails, so a re-run picks up where this stopped

    # ------------------------------------------------------------------ /setup

    @app_commands.command(
        name="setup", description="Build the whole server in one go: moderation, tickets, verification, economy, XP and more"
    )
    @guarded("administrator", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(
        staff_role="Your moderators' role. It gets access to the private channels (a 'Staff' role is made if empty)",
        voice="Create the 'join to create your own voice room' channel",
        member_count="Create voice channels that show how many people are in the server and how many are online",
        gate="Hide channels from new members until they press Verify (on by default; False skips it)",
        welcome="Create a welcome channel that greets new members",
        bot_zone="Create the Bot Zone: economy, XP, games, music, suggestions, starboard, birthdays, trivia, roles",
    )
    async def setup_server(
        self,
        interaction: discord.Interaction,
        staff_role: discord.Role | None = None,
        voice: bool = True,
        member_count: bool = True,
        gate: bool = True,
        welcome: bool = True,
        bot_zone: bool = True,
    ) -> None:
        guild = interaction.guild
        if staff_role is not None and (staff_role.is_default() or staff_role.managed):
            raise ModError("Pick a normal role for staff — not @everyone and not a bot's role.")
        if guild.id in self._running:
            raise ModError("Setup is already running on this server. Give it a minute.")

        state = await self.bot.db.get_json(guild.id, SETUP_KEY) or {}
        records = {name: await self.bot.db.get_json(guild.id, name) or {} for name in RECORDS}
        flags = {"welcome": welcome, "voice": voice, "member_count": member_count, "bot_zone": bot_zone}
        findings = survey(guild, state, records, flags)
        prompt = self._prompt(staff_role, findings, flags, gate)

        self._running.add(guild.id)
        try:
            if not await ask_confirmation(interaction, prompt, timeout=60):
                return
            await interaction.edit_original_response(
                content="⏳ Setting things up… I go slowly on purpose so Discord doesn't rate-limit me — this can take a few minutes."
            )
            run = Run(
                guild=guild,
                state=await self.bot.db.get_json(guild.id, SETUP_KEY) or {},
                staff_param=staff_role,
                voice=voice,
                member_count=member_count,
                gate=gate,
                welcome=welcome,
                bot_zone=bot_zone,
            )
            await self._step(run, "Check", self._step_check)
            await self._step(run, "Staff role", self._step_staff_role)
            await self._step(run, "Admin and Owner roles", self._step_ranks)
            await self._step(run, "Staff channels", self._step_staff_channels)
            await self._step(run, "Verification", self._step_verification)
            await self._step(run, "Tickets", self._step_tickets)
            if welcome:
                await self._step(run, "Welcome", self._step_welcome)
            await self._step(run, "Announcements", self._step_announcements)
            await self._step(run, "Hangout", self._step_hangout)
            await self._step(run, "Moderation defaults", self._step_moderation)
            await self._step(run, "Anti-raid", self._step_antiraid)
            await self._step(run, "Anti-nuke", self._step_antinuke)
            if voice:
                await self._step(run, "Voice rooms", self._step_voice)
            if member_count:
                await self._step(run, "Member count", self._step_member_count)
            if bot_zone:
                await self._step(run, "Bot Zone", self._step_bot_zone)
                await self._step(run, "Economy", self._step_economy)
                await self._step(run, "XP and levels", self._step_xp)
                await self._step(run, "Free games", self._step_freegames)
                await self._step(run, "Counting", self._step_counting)
                await self._step(run, "Music", self._step_music)
                await self._step(run, "Suggestions", self._step_suggestions)
                await self._step(run, "Starboard", self._step_starboard)
                await self._step(run, "Birthdays", self._step_birthdays)
                await self._step(run, "Daily trivia", self._step_trivia)
                await self._step(run, "Role menu", self._step_selfroles)
            await self._step(run, "Category order", self._step_order)
            # Last, so these roles are applied to every channel created above without relying on events.
            await self._step(run, "AutoMod Bypass and No Embeds roles", self._step_special_roles)
            await self._step(run, "Mute role", self._step_mute_role)
            await self._step(run, "Role order", self._step_role_order)
            if gate:
                await self._step(run, "Verification gate", self._step_gate)

            first, *rest = self._summary(run)
            await interaction.edit_original_response(content=None, embed=first)
            for embed in rest:
                await interaction.followup.send(embed=embed, ephemeral=True)
        finally:
            self._running.discard(guild.id)

    @staticmethod
    def _prompt(staff_role: discord.Role | None, findings: list[Finding], flags: Mapping[str, bool], gate: bool) -> str:
        """The question shown before anything happens (Discord allows 2000 characters)."""
        who = staff_role.mention if staff_role else f"**{STAFF_ROLE_NAME}**"
        reused = sum(1 for f in findings if f.action == "reuse")
        renamed = sum(1 for f in findings if f.action == "rename")
        fresh = sum(1 for f in findings if f.action == "create")
        extras = sum(len(f.found.extras) for f in findings)
        check = f"🔎 **I checked your server:** {reused} reused as they are, {renamed} renamed or moved, {fresh} new."
        if extras:
            check += f" **{extras} extra copies** of my channels found — I leave them, you can delete them."
        start_here = "✅・verify (rules + button)" + (", 👋・welcome" if flags["welcome"] else "") + ", 📢・announcements"
        lines = [
            "**Set up this server?** I reuse what already exists and create the rest, slowly so Discord doesn't rate-limit me.",
            check,
            f"• **Roles**, in this order: Owner → Admin → {who} at the top, **Member** (the Verify button), the level roles "
            "and the get-roles roles at the bottom; plus Muted, **AutoMod Bypass** (staff give it) and "
            "**No Embeds/GIFs** (you give it by hand)",
            f"• **📌 Start Here:** {start_here} · **🎉 Hangout:** 💬・general, 📸・pictures, 😂・memes",
            "• **🎫 Tickets:** 🎫・open-a-ticket · **🔒 Staff:** #mod-log, #event-log, #reports, #voice-log",
            "• AutoMod (never acts on staff), anti-raid, anti-nuke and warning punishments, with sensible defaults",
        ]
        if flags["voice"]:
            lines.append("• **🔊 Voice Rooms:** a join-to-create channel")
        if flags["member_count"]:
            lines.append("• voice channels that show 👥 Members and 🟢 Online")
        if flags["bot_zone"]:
            lines.append(
                "• **✨ Bot Zone:** 💰・economy, 📈・xp-levels, 🎁・free-games, 🔢・counting, 🎶・music, 💡・suggestions, "
                "⭐・starboard, 🎂・birthdays and 🧠・trivia (the money commands only work in 💰・economy, `/rank` only in "
                "📈・xp-levels and `/music` only in 🎶・music), and 🎭・get-roles in Start Here"
            )
        lines.append(f"• categories in this order: {CATEGORY_ORDER_TEXT}")
        if gate:
            lines.append(
                "• the **verification gate**, switched on last: everyone already here gets **Member** first, then new "
                "members see only ✅・verify until they press the button (`/gate off` undoes it)"
            )
        lines.append("Nothing is deleted and none of your channels are hidden. Continue?")
        return "\n".join(lines)

    @staticmethod
    def _summary(run: Run) -> list[discord.Embed]:
        """The report as one or more embeds (a full setup has too many lines for a single one)."""
        problems = run.report.problems
        color = COLOR_SUCCESS if not problems else COLOR_WARN
        embeds = []
        for index, page in enumerate(chunk_lines(run.report.lines, 3800)):
            title = ("Setup finished" if not problems else "Setup finished — with a few problems") if index == 0 else None
            embeds.append(discord.Embed(title=title, description="\n".join(page), color=color))
        steps = []
        if run.staff is not None:
            ranks_text = f"{run.owner.mention if run.owner else ''} {run.admin.mention if run.admin else ''} {run.staff.mention}".strip()
            steps.append(f"Give {ranks_text} to the right people — Staff is what lets moderators see the private channels.")
        if run.member is not None and not run.gate:
            steps.append(
                f"The button only hands out {run.member.mention} for now. To make new members see nothing but "
                "verify until they press it, run `/gate on`."
            )
        if run.bot_zone:
            steps.append("Chat to earn XP, and try `/daily` for coins in the economy channel.")
        steps.append("Add blocked words with `/automod words add`, and check everything with `/config show`.")
        steps.append("Run `/setup` again any time to repair anything that was deleted.")
        embeds[-1].add_field(name="What to do next", value="\n".join(f"• {step}" for step in steps)[:1024], inline=False)
        embeds[-1].set_footer(text="Mute members with /mute, run giveaways with /giveaway, list everything with /help")
        return embeds


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(ServerSetup(bot))
