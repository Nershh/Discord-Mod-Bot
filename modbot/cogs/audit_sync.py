from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

import discord
from discord.ext import commands

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

NO_REASON = "No reason given (done outside the bot)"
_MISSING = object()


class AuditSync(commands.Cog):
    """Records bans, kicks and timeouts that moderators do by hand in Discord (or with another bot),
    so `/history`, warning thresholds and the mod-log stay complete.

    Actions this bot performs itself are skipped: they've already been recorded as cases.
    Needs the *View Audit Log* permission; without it Discord sends no entries and this stays quiet.
    """

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        if self.bot.user is None or entry.user_id is None:
            return
        if entry.user_id == self.bot.user.id:
            return  # our own action; ModActions already stored the case

        action = entry.action
        if action not in (
            discord.AuditLogAction.ban,
            discord.AuditLogAction.unban,
            discord.AuditLogAction.kick,
            discord.AuditLogAction.member_update,
        ):
            return

        guild = entry.guild
        # For these actions `target` is a Member, a User, or a bare Object carrying just the ID.
        target = entry.target
        if target is None:
            return
        moderator = entry.user or discord.Object(id=entry.user_id)
        reason = entry.reason or NO_REASON

        try:
            if action == discord.AuditLogAction.ban:
                # A manual ban replaces any temporary ban that would otherwise lift it later.
                await self.bot.db.cancel_tempbans(guild.id, target.id)
                await self.bot.actions.record(guild, target, moderator, "ban", reason)
            elif action == discord.AuditLogAction.unban:
                await self.bot.db.cancel_tempbans(guild.id, target.id)
                await self.bot.actions.record(guild, target, moderator, "unban", reason)
            elif action == discord.AuditLogAction.kick:
                await self.bot.actions.record(guild, target, moderator, "kick", reason)
            else:
                await self._handle_member_update(entry, guild, target, moderator, reason)
        except Exception:
            log.exception("Couldn't record audit-log entry %s in guild %s", entry.id, guild.id)

    async def _handle_member_update(
        self,
        entry: discord.AuditLogEntry,
        guild: discord.Guild,
        target: discord.abc.Snowflake,
        moderator: discord.abc.Snowflake,
        reason: str,
    ) -> None:
        """Member updates cover many things (nicknames, roles…); only timeout changes matter here."""
        before = getattr(entry.before, "timed_out_until", _MISSING)
        after = getattr(entry.after, "timed_out_until", _MISSING)
        if before is _MISSING and after is _MISSING:
            return  # not a timeout change

        now = discord.utils.utcnow()
        if isinstance(after, datetime) and after > now:
            await self.bot.actions.record(
                guild, target, moderator, "timeout", reason, expires_at=int(after.timestamp())
            )
        elif isinstance(before, datetime) and before > now and not isinstance(after, datetime):
            await self.bot.actions.record(guild, target, moderator, "untimeout", reason)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(AuditSync(bot))
