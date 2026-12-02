"""The moderation service: performs an action on Discord, records it as a numbered case,
notifies the user and posts to the mod-log. Slash commands, AutoMod, anti-raid and the
warning-threshold system all go through here so behaviour is identical everywhere."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord

from .database import Case
from .helpers import format_audit_reason
from .utils import DEFAULT_REASON, MAX_TIMEOUT_SECONDS, format_duration, truncate, try_dm, ts

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

# action key -> (label, embed colour, emoji)
ACTIONS: dict[str, tuple[str, int, str]] = {
    "warn": ("Warning", 0xF1C40F, "⚠️"),
    "timeout": ("Timeout", 0xE67E22, "🔇"),
    "untimeout": ("Timeout removed", 0x2ECC71, "🔊"),
    "kick": ("Kick", 0xE67E22, "👢"),
    "ban": ("Ban", 0xE74C3C, "🔨"),
    "tempban": ("Temporary ban", 0xE74C3C, "⏳"),
    "softban": ("Softban", 0xE67E22, "🧹"),
    "unban": ("Unban", 0x2ECC71, "🕊️"),
    "mute": ("Mute", 0xE67E22, "🤐"),
    "unmute": ("Unmute", 0x2ECC71, "🔈"),
    "antinuke": ("Anti-nuke", 0xE74C3C, "🛡️"),
}

# Where each server's Muted role ID is stored (see cogs/mute.py).
MUTE_KEY = "mute"
# Actions that carry an end time, and so show a duration / "ends" line.
TIMED_ACTIONS = frozenset({"timeout", "tempban", "mute"})

_DM_HEADLINES = {
    "warn": "You were warned in {guild}",
    "timeout": "You were timed out in {guild}",
    "untimeout": "Your timeout in {guild} was lifted",
    "kick": "You were kicked from {guild}",
    "ban": "You were banned from {guild}",
    "tempban": "You were temporarily banned from {guild}",
    "softban": "You were softbanned from {guild} (kicked, and your recent messages removed)",
    "mute": "You were muted in {guild}",
    "unmute": "You were unmuted in {guild}",
}


def action_label(action: str) -> str:
    label, _, emoji = ACTIONS.get(action, (action.title(), 0, "•"))
    return f"{emoji} {label}"


def case_embed(
    case: Case,
    target: discord.abc.Snowflake | None = None,
    moderator: discord.abc.Snowflake | None = None,
) -> discord.Embed:
    label, color, emoji = ACTIONS.get(case.action, (case.action.title(), 0x95A5A6, "•"))
    embed = discord.Embed(
        title=f"{emoji} Case #{case.case_number} — {label}",
        color=color,
        timestamp=datetime.fromtimestamp(case.created_at, tz=timezone.utc),
    )
    embed.add_field(name="User", value=f"<@{case.user_id}>\n`{case.user_id}`")
    embed.add_field(name="Moderator", value=f"<@{case.moderator_id}>")

    if case.expires_at and case.action in TIMED_ACTIONS:
        embed.add_field(name="Duration", value=format_duration(case.expires_at - case.created_at))
        embed.add_field(name="Expires", value=ts(case.expires_at, "R"))
    if case.action in {"warn", "tempban", "mute"} and not case.active:
        embed.add_field(name="Status", value="Removed" if case.action == "warn" else "Ended")

    embed.add_field(name="Reason", value=truncate(case.reason or DEFAULT_REASON, 1024), inline=False)

    avatar = getattr(target, "display_avatar", None)
    if avatar is not None:
        embed.set_thumbnail(url=avatar.url)
    return embed


def dm_embed(guild: discord.Guild, action: str, reason: str, expires_at: int | None = None) -> discord.Embed:
    _, color, _ = ACTIONS.get(action, ("", 0x95A5A6, ""))
    headline = _DM_HEADLINES.get(action, "A moderation action was taken in {guild}").format(guild=guild.name)
    embed = discord.Embed(title=truncate(headline, 256), color=color)
    embed.add_field(name="Reason", value=truncate(reason or DEFAULT_REASON, 1024), inline=False)
    if expires_at and action in TIMED_ACTIONS:
        embed.add_field(name="Ends", value=ts(expires_at, "R"), inline=False)
    return embed


@dataclass(slots=True)
class ActionResult:
    case: Case
    dm_sent: bool | None = None  # None = no DM attempted
    auto_case: Case | None = None  # a follow-up action triggered by a warning threshold


class ModActions:
    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    @property
    def db(self):
        return self.bot.db

    # ------------------------------------------------------------------ plumbing

    @staticmethod
    def audit_reason(moderator: discord.abc.Snowflake, reason: str) -> str:
        name = getattr(moderator, "name", None) or str(moderator.id)
        return truncate(format_audit_reason(name, moderator.id, reason), 512)

    async def send_modlog(self, guild: discord.Guild, embed: discord.Embed) -> None:
        settings = await self.db.get_settings(guild.id)
        channel_id = settings["modlog_channel_id"]
        channel = guild.get_channel(channel_id) if channel_id else None
        if channel is None:
            return
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.warning("Couldn't post to the mod-log channel in guild %s", guild.id)

    async def record(
        self,
        guild: discord.Guild,
        target: discord.abc.Snowflake,
        moderator: discord.abc.Snowflake,
        action: str,
        reason: str | None,
        *,
        expires_at: int | None = None,
        modlog: bool = True,
    ) -> Case:
        """Store a case and post it to the mod-log. Does not touch Discord itself."""
        case = await self.db.create_case(guild.id, target.id, moderator.id, action, reason, expires_at)
        if modlog:
            await self.send_modlog(guild, case_embed(case, target, moderator))
        return case

    async def _notify(
        self, guild: discord.Guild, user: discord.abc.Snowflake, action: str, reason: str, expires_at: int | None = None
    ) -> bool | None:
        settings = await self.db.get_settings(guild.id)
        if not settings["dm_on_action"] or getattr(user, "bot", False):
            return None
        if not hasattr(user, "send"):
            return None
        embed = dm_embed(guild, action, reason, expires_at)
        appeals = self.bot.get_cog("Appeals")
        if appeals is not None:
            try:
                hint = await appeals.hint_for(guild.id, action)
                steps = await appeals.steps_for(guild.id, action) if hint else None
            except Exception:  # a note about appeals must never stop the message about the ban from being sent
                hint = steps = None
            if steps:  # with a link to the appeals server the message says what to do in full; the footer would only repeat it
                embed.add_field(name="How to appeal", value=truncate(steps, 1024), inline=False)
            elif hint:
                embed.set_footer(text=hint)
        return await try_dm(user, embed)

    # ------------------------------------------------------------------ warnings

    async def warn(
        self,
        guild: discord.Guild,
        member: discord.Member,
        moderator: discord.abc.Snowflake,
        reason: str,
        *,
        notify: bool = True,
    ) -> ActionResult:
        case = await self.record(guild, member, moderator, "warn", reason)
        dm = await self._notify(guild, member, "warn", reason) if notify else None
        auto_case = await self._apply_warn_threshold(guild, member)
        return ActionResult(case, dm, auto_case)

    async def _apply_warn_threshold(self, guild: discord.Guild, member: discord.Member) -> Case | None:
        settings = await self.db.get_settings(guild.id)
        days = settings["warn_expiry_days"]
        since = int(time.time()) - days * 86400 if days else None
        count = await self.db.count_active_warnings(guild.id, member.id, since)

        threshold = await self.db.get_threshold(guild.id, count)
        if threshold is None:
            return None

        reason = f"Automatic: reached {count} warning{'s' if count != 1 else ''}"
        me = guild.me
        try:
            if threshold.action == "timeout":
                result = await self.timeout(guild, member, me, reason, threshold.duration or 3600)
            elif threshold.action == "kick":
                result = await self.kick(guild, member, me, reason)
            elif threshold.action == "ban":
                result = await self.ban(guild, member, me, reason)
            elif threshold.action == "tempban":
                result = await self.tempban(guild, member, me, reason, threshold.duration or 86400)
            else:
                return None
        except discord.HTTPException:
            log.warning("Couldn't apply warn threshold %s for %s in guild %s", threshold, member.id, guild.id)
            return None
        return result.case

    # ------------------------------------------------------------------ timeouts

    async def timeout(
        self,
        guild: discord.Guild,
        member: discord.Member,
        moderator: discord.abc.Snowflake,
        reason: str,
        seconds: int,
    ) -> ActionResult:
        seconds = min(max(1, int(seconds)), MAX_TIMEOUT_SECONDS)
        until = discord.utils.utcnow() + timedelta(seconds=seconds)
        await member.timeout(until, reason=self.audit_reason(moderator, reason))
        expires_at = int(until.timestamp())
        case = await self.record(guild, member, moderator, "timeout", reason, expires_at=expires_at)
        dm = await self._notify(guild, member, "timeout", reason, expires_at)
        return ActionResult(case, dm)

    async def untimeout(
        self, guild: discord.Guild, member: discord.Member, moderator: discord.abc.Snowflake, reason: str
    ) -> ActionResult:
        await member.timeout(None, reason=self.audit_reason(moderator, reason))
        case = await self.record(guild, member, moderator, "untimeout", reason)
        dm = await self._notify(guild, member, "untimeout", reason)
        return ActionResult(case, dm)

    # ------------------------------------------------------------------ mutes (a role, with a timer)

    async def mute(
        self,
        guild: discord.Guild,
        member: discord.Member,
        moderator: discord.abc.Snowflake,
        reason: str,
        seconds: int,
        role: discord.Role,
    ) -> ActionResult:
        """Give the Muted role and remember when to take it back. Muting someone who is already
        muted simply replaces their old mute with the new length."""
        expires_at = int(time.time()) + max(1, int(seconds))
        await self.db.cancel_mutes(guild.id, member.id)
        if role not in member.roles:
            await member.add_roles(role, reason=self.audit_reason(moderator, reason))
        case = await self.record(guild, member, moderator, "mute", reason, expires_at=expires_at)
        dm = await self._notify(guild, member, "mute", reason, expires_at)
        return ActionResult(case, dm)

    async def unmute(
        self,
        guild: discord.Guild,
        member: discord.Member,
        moderator: discord.abc.Snowflake,
        reason: str,
        role: discord.Role,
    ) -> ActionResult:
        if role in member.roles:
            await member.remove_roles(role, reason=self.audit_reason(moderator, reason))
        await self.db.cancel_mutes(guild.id, member.id)
        case = await self.record(guild, member, moderator, "unmute", reason)
        dm = await self._notify(guild, member, "unmute", reason)
        return ActionResult(case, dm)

    async def process_expired_mutes(self) -> int:
        """Take the Muted role off everyone whose time is up. Returns how many were processed."""
        processed = 0
        for case in await self.db.due_mutes(int(time.time())):
            guild = self.bot.get_guild(case.guild_id)
            if guild is None:
                await self.db.set_case_active(case.guild_id, case.case_number, False)
                continue

            stored = await self.db.get_json(guild.id, MUTE_KEY)
            role = guild.get_role(stored["role_id"]) if stored else None
            member = guild.get_member(case.user_id)  # None if they left; the mute simply lapses
            if member is not None and role is not None and role in member.roles:
                try:
                    await member.remove_roles(role, reason=f"Mute from case #{case.case_number} expired")
                except discord.Forbidden:
                    # Retrying can't help (role order / permissions); stop tracking it and say so.
                    log.warning("Missing permission to lift mute case #%s in guild %s", case.case_number, guild.id)
                    await self.db.set_case_active(case.guild_id, case.case_number, False)
                    continue
                except discord.HTTPException:
                    log.warning("Discord error lifting mute case #%s; will retry", case.case_number)
                    continue

            await self.db.set_case_active(case.guild_id, case.case_number, False)
            await self.record(
                guild,
                member or discord.Object(id=case.user_id),
                guild.me,
                "unmute",
                f"Mute from case #{case.case_number} expired",
            )
            processed += 1
        return processed

    # ------------------------------------------------------------------ removal

    async def kick(
        self,
        guild: discord.Guild,
        member: discord.Member,
        moderator: discord.abc.Snowflake,
        reason: str,
        *,
        modlog: bool = True,
    ) -> ActionResult:
        dm = await self._notify(guild, member, "kick", reason)  # must happen before they're removed
        await member.kick(reason=self.audit_reason(moderator, reason))
        case = await self.record(guild, member, moderator, "kick", reason, modlog=modlog)
        return ActionResult(case, dm)

    async def ban(
        self,
        guild: discord.Guild,
        user: discord.abc.Snowflake,
        moderator: discord.abc.Snowflake,
        reason: str,
        *,
        delete_seconds: int = 0,
        expires_at: int | None = None,
        action: str = "ban",
        modlog: bool = True,
    ) -> ActionResult:
        dm = None
        if isinstance(user, discord.Member):
            dm = await self._notify(guild, user, action, reason, expires_at)
        if action != "ban":
            self.bot.quiet_ban(guild.id, user.id)  # a temporary ban: not for the shared ban list
        await guild.ban(user, reason=self.audit_reason(moderator, reason), delete_message_seconds=delete_seconds)
        # A fresh ban supersedes any older temporary ban that would otherwise lift it later.
        await self.db.cancel_tempbans(guild.id, user.id)
        case = await self.record(guild, user, moderator, action, reason, expires_at=expires_at, modlog=modlog)
        return ActionResult(case, dm)

    async def tempban(
        self,
        guild: discord.Guild,
        user: discord.abc.Snowflake,
        moderator: discord.abc.Snowflake,
        reason: str,
        seconds: int,
        *,
        delete_seconds: int = 0,
    ) -> ActionResult:
        expires_at = int(time.time()) + int(seconds)
        return await self.ban(
            guild, user, moderator, reason, delete_seconds=delete_seconds, expires_at=expires_at, action="tempban"
        )

    async def softban(
        self,
        guild: discord.Guild,
        user: discord.abc.Snowflake,
        moderator: discord.abc.Snowflake,
        reason: str,
        *,
        delete_days: int = 1,
    ) -> ActionResult:
        dm = None
        if isinstance(user, discord.Member):
            dm = await self._notify(guild, user, "softban", reason)
        audit = self.audit_reason(moderator, reason)
        self.bot.quiet_ban(guild.id, user.id)  # banned and unbanned at once: not for the shared ban list
        await guild.ban(user, reason=audit, delete_message_seconds=delete_days * 86400)
        await guild.unban(user, reason=truncate(f"Softban: {audit}", 512))
        case = await self.record(guild, user, moderator, "softban", reason)
        return ActionResult(case, dm)

    async def unban(
        self, guild: discord.Guild, user: discord.abc.Snowflake, moderator: discord.abc.Snowflake, reason: str
    ) -> ActionResult:
        await guild.unban(user, reason=self.audit_reason(moderator, reason))
        await self.db.cancel_tempbans(guild.id, user.id)
        case = await self.record(guild, user, moderator, "unban", reason)
        return ActionResult(case)

    # ------------------------------------------------------------------ scheduled work

    async def process_expired_tempbans(self) -> int:
        """Lift every temporary ban whose time is up. Returns how many were processed."""
        processed = 0
        for case in await self.db.due_tempbans(int(time.time())):
            guild = self.bot.get_guild(case.guild_id)
            if guild is None:
                # We're no longer in that server; nothing left to do for this case.
                await self.db.set_case_active(case.guild_id, case.case_number, False)
                continue

            target = discord.Object(id=case.user_id)
            try:
                await guild.unban(target, reason=f"Temporary ban from case #{case.case_number} expired")
            except discord.NotFound:
                pass  # someone already unbanned them by hand
            except discord.Forbidden:
                log.warning("Missing permission to lift tempban case #%s in guild %s", case.case_number, guild.id)
                await self.db.set_case_active(case.guild_id, case.case_number, False)
                continue
            except discord.HTTPException:
                log.warning("Discord error lifting tempban case #%s; will retry", case.case_number)
                continue

            await self.db.set_case_active(case.guild_id, case.case_number, False)
            await self.record(
                guild, target, guild.me, "unban", f"Temporary ban from case #{case.case_number} expired"
            )
            processed += 1
        return processed
