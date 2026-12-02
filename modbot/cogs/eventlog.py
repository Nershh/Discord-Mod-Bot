from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

import discord
from discord import app_commands
from discord.ext import commands

from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, guarded_sub, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

CONFIG_KEY = "eventlog"

CATEGORIES: dict[str, str] = {
    "messages": "Message edits and deletes",
    "members": "Joins, leaves, kicks and nickname changes",
    "roles": "Roles given/taken and server roles created/deleted",
    "channels": "Channels created/deleted",
    "voice_mod": "Moderators muting, deafening, moving or disconnecting people in voice",
    "voice": "Everybody's own voice channel joins, leaves and moves",
}
# Voice logging is very chatty, so it starts switched off.
DEFAULT_DISABLED = frozenset({"voice"})
VOICE_CATEGORIES = frozenset({"voice", "voice_mod"})  # a server with a voice-log channel gets these there instead

NEW_ACCOUNT_DAYS = 7
# AutoMod adds message IDs here before deleting; if some never get consumed, stop the set growing forever.
SUPPRESS_LIMIT = 1000

# Kicks, moderator mutes and moves only show up in Discord's audit log, a moment after the event itself.
# A kicked member also fires a "left" event, so that waits this long to see whether a kick entry shows up.
SETTLE_SECONDS = 1.5
# An audit entry for a move or a disconnect doesn't say who it was about, only where to and how many.
# So recent voice changes are remembered for this long and matched up with the entry.
MATCH_WINDOW_SECONDS = 20.0
MAX_REMEMBERED = 200

CATEGORY_CHOICES = [app_commands.Choice(name=label, value=key) for key, label in CATEGORIES.items()]


def _nick(value: str | None) -> str:
    return discord.utils.escape_markdown(value) if value else "*none*"


@dataclass(slots=True)
class _VoiceChange:
    """Somebody changed voice channel (or left voice) a moment ago; a moderator's audit entry may claim it."""

    member: Any
    before: Any  # the channel they were in, or None
    after: Any  # the channel they are in now, or None
    at: float
    claimed: bool = False


class EventLog(commands.Cog):
    """Writes what happens in the server to the event-log channel."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._disabled: dict[int, set[str]] = {}
        self.settle_seconds = SETTLE_SECONDS
        self._voice_changes: dict[int, list[_VoiceChange]] = {}
        self._kicks: dict[tuple[int, int], float] = {}  # (guild, user) -> when the audit log reported the kick
        self._departed: dict[tuple[int, int], tuple[str, float]] = {}  # (guild, user) -> display name, when they left

    # ------------------------------------------------------------------ plumbing

    async def _disabled_categories(self, guild_id: int) -> set[str]:
        disabled = self._disabled.get(guild_id)
        if disabled is None:
            stored = await self.bot.db.get_json(guild_id, CONFIG_KEY)
            disabled = set(stored["disabled"]) if stored else set(DEFAULT_DISABLED)
            self._disabled[guild_id] = disabled
        return disabled

    async def _post(self, guild: discord.Guild, category: str, embed: discord.Embed) -> None:
        if category in await self._disabled_categories(guild.id):
            return
        if category in VOICE_CATEGORIES:
            voicelog = self.bot.get_cog("VoiceLog")
            if voicelog is not None and await voicelog.is_active(guild):
                return  # the voice-log channel has all of this (and more), so it isn't written twice
        settings = await self.bot.db.get_settings(guild.id)
        channel_id = settings["log_channel_id"]
        channel = guild.get_channel(channel_id) if channel_id else None
        if channel is None:
            return
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.warning("Couldn't post to the event-log channel in guild %s", guild.id)

    def _purge_in_progress(self, channel_id: int) -> bool:
        """/purge and AutoMod spam sweeps report themselves, so their deletes aren't logged twice."""
        return self.bot.recent_purges.get(channel_id, 0) > time.time()

    # ------------------------------------------------------------------ messages

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id is None:
            return
        suppressed = self.bot.suppress_delete_log
        if payload.message_id in suppressed:
            suppressed.discard(payload.message_id)
            return
        if len(suppressed) > SUPPRESS_LIMIT:
            suppressed.clear()
        if self._purge_in_progress(payload.channel_id):
            return

        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        message = payload.cached_message
        if message is not None and message.author.bot:
            return

        embed = discord.Embed(title="🗑️ Message deleted", color=COLOR_DANGER, timestamp=discord.utils.utcnow())
        embed.add_field(name="Channel", value=f"<#{payload.channel_id}>")
        if message is None:
            embed.description = "That message wasn't in my cache, so its author and content aren't available."
            embed.set_footer(text=f"Message ID {payload.message_id}")
        else:
            embed.add_field(name="Author", value=f"{message.author.mention}\n`{message.author.id}`")
            embed.add_field(name="Sent", value=ts(message.created_at, "R"))
            embed.add_field(name="Content", value=truncate(message.content or "*no text*", 1024), inline=False)
            if message.attachments:
                names = ", ".join(a.filename for a in message.attachments)
                embed.add_field(name="Attachments", value=truncate(names, 1024), inline=False)
            embed.set_footer(text=f"Message ID {message.id}")
        await self._post(guild, "messages", embed)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if payload.guild_id is None or self._purge_in_progress(payload.channel_id):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        embed = discord.Embed(
            title="🗑️ Bulk delete",
            description=f"**{len(payload.message_ids)}** messages were deleted at once in <#{payload.channel_id}>.",
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        await self._post(guild, "messages", embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if after.guild is None or after.author.bot or before.content == after.content:
            return
        embed = discord.Embed(
            title="✏️ Message edited",
            description=f"[Jump to message]({after.jump_url})",
            color=COLOR_WARN,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Author", value=f"{after.author.mention}\n`{after.author.id}`")
        embed.add_field(name="Channel", value=after.channel.mention)
        embed.add_field(name="Before", value=truncate(before.content or "*no text*", 1024), inline=False)
        embed.add_field(name="After", value=truncate(after.content or "*no text*", 1024), inline=False)
        await self._post(after.guild, "messages", embed)

    # ------------------------------------------------------------------ members

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        age_days = (discord.utils.utcnow() - member.created_at).days
        embed = discord.Embed(
            title="📥 Member joined",
            description=f"{member.mention} · `{member.id}`",
            color=COLOR_SUCCESS,
            timestamp=discord.utils.utcnow(),
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Account created", value=ts(member.created_at, "R"))
        embed.add_field(name="Member count", value=str(member.guild.member_count))
        if age_days < NEW_ACCOUNT_DAYS:
            embed.add_field(name="⚠️ New account", value=f"Only {age_days} day(s) old", inline=False)
        await self._post(member.guild, "members", embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        key = (member.guild.id, member.id)
        now = time.time()
        self._departed[key] = (str(member), now)
        self._forget_old(now)
        await asyncio.sleep(self.settle_seconds)  # a kick's audit entry arrives a moment after the member is gone
        kicked_at = self._kicks.pop(key, None)
        if kicked_at is not None and time.time() - kicked_at < MATCH_WINDOW_SECONDS:
            return  # the kick has its own entry, with who did it and why
        embed = discord.Embed(
            title="📤 Member left",
            description=f"{member.mention} · `{member.id}`",
            color=COLOR_NEUTRAL,
            timestamp=discord.utils.utcnow(),
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        if member.joined_at:
            embed.add_field(name="Joined", value=ts(member.joined_at, "R"))
        roles = [role.mention for role in reversed(member.roles) if not role.is_default()]
        if roles:
            embed.add_field(name="Roles", value=truncate(" ".join(roles), 1024), inline=False)
        await self._post(member.guild, "members", embed)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if after.bot:
            return

        if before.nick != after.nick:
            embed = discord.Embed(
                title="🏷️ Nickname changed",
                description=f"{after.mention} · `{after.id}`",
                color=COLOR_INFO,
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(name="Before", value=_nick(before.nick))
            embed.add_field(name="After", value=_nick(after.nick))
            await self._post(after.guild, "members", embed)

        before_roles, after_roles = set(before.roles), set(after.roles)
        added, removed = after_roles - before_roles, before_roles - after_roles
        if added or removed:
            embed = discord.Embed(
                title="🎭 Roles changed",
                description=f"{after.mention} · `{after.id}`",
                color=COLOR_INFO,
                timestamp=discord.utils.utcnow(),
            )
            if added:
                embed.add_field(name="Added", value=" ".join(role.mention for role in added))
            if removed:
                embed.add_field(name="Removed", value=" ".join(role.mention for role in removed))
            await self._post(after.guild, "roles", embed)

    # ------------------------------------------------------------------ server structure

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        embed = discord.Embed(
            title="➕ Role created", description=f"{role.mention} · `{role.id}`", color=COLOR_SUCCESS,
            timestamp=discord.utils.utcnow(),
        )
        await self._post(role.guild, "roles", embed)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        embed = discord.Embed(
            title="➖ Role deleted", description=f"**{discord.utils.escape_markdown(role.name)}** · `{role.id}`",
            color=COLOR_DANGER, timestamp=discord.utils.utcnow(),
        )
        await self._post(role.guild, "roles", embed)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        embed = discord.Embed(
            title="➕ Channel created", description=f"{channel.mention} · `{channel.id}`", color=COLOR_SUCCESS,
            timestamp=discord.utils.utcnow(),
        )
        await self._post(channel.guild, "channels", embed)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        embed = discord.Embed(
            title="➖ Channel deleted",
            description=f"**#{discord.utils.escape_markdown(channel.name)}** · `{channel.id}`",
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        await self._post(channel.guild, "channels", embed)

    # ------------------------------------------------------------------ voice

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if before.channel == after.channel:
            return
        self._remember_voice_change(member, before.channel, after.channel)
        if member.bot:
            return
        if before.channel is None:
            title, detail = "🔊 Joined voice", f"joined {after.channel.mention}"
        elif after.channel is None:
            title, detail = "🔇 Left voice", f"left {before.channel.mention}"
        else:
            title, detail = "🔀 Moved voice", f"moved from {before.channel.mention} to {after.channel.mention}"
        embed = discord.Embed(
            title=title, description=f"{member.mention} {detail}", color=COLOR_NEUTRAL, timestamp=discord.utils.utcnow()
        )
        await self._post(member.guild, "voice", embed)

    # ------------------------------------------------------------------ moderators (from the audit log)

    def _forget_old(self, now: float) -> None:
        for table in (self._kicks, self._departed):
            for key in [k for k, value in table.items() if now - (value[1] if isinstance(value, tuple) else value) > 60]:
                table.pop(key, None)

    def _remember_voice_change(self, member: Any, before: Any, after: Any) -> None:
        now = time.time()
        changes = [c for c in self._voice_changes.get(member.guild.id, []) if now - c.at <= MATCH_WINDOW_SECONDS]
        changes.append(_VoiceChange(member, before, after, now))
        self._voice_changes[member.guild.id] = changes[-MAX_REMEMBERED:]

    def _claim_voice_changes(self, guild_id: int, matches: Callable[[_VoiceChange], bool], limit: int) -> list[_VoiceChange]:
        """The remembered changes (oldest first) that fit what a moderator's audit entry describes."""
        now = time.time()
        picked: list[_VoiceChange] = []
        for change in self._voice_changes.get(guild_id, []):
            if len(picked) >= max(limit, 0):
                break
            if not change.claimed and now - change.at <= MATCH_WINDOW_SECONDS and matches(change):
                change.claimed = True
                picked.append(change)
        return picked

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        try:
            action = entry.action
            if action == discord.AuditLogAction.kick:
                await self._log_kick(entry)
            elif action == discord.AuditLogAction.member_update:
                await self._log_voice_flags(entry)
            elif action == discord.AuditLogAction.member_move:
                await self._log_move(entry)
            elif action == discord.AuditLogAction.member_disconnect:
                await self._log_disconnect(entry)
        except Exception:
            log.exception("Couldn't log audit entry %s", getattr(entry, "id", "?"))

    @staticmethod
    def _by(entry: discord.AuditLogEntry) -> str:
        return f"<@{entry.user_id}>" if entry.user_id else "*someone*"

    @staticmethod
    def _target_id(entry: discord.AuditLogEntry) -> int | None:
        """Who the entry is about. (The member, or just an ID-only stand-in when they are no longer in the cache.)"""
        return getattr(entry.target, "id", None)

    async def _log_kick(self, entry: discord.AuditLogEntry) -> None:
        guild, target_id = entry.guild, self._target_id(entry)
        if guild is None or target_id is None:
            return
        key = (guild.id, target_id)
        self._kicks[key] = time.time()  # set at once, so the "left" entry that is waiting knows to stay quiet
        await asyncio.sleep(self.settle_seconds)  # by now the "member left" event has told me their name
        name = self._departed.get(key, (None, 0))[0]
        who = f"<@{target_id}>" + (f" · **{discord.utils.escape_markdown(name)}**" if name else "")
        embed = discord.Embed(
            title="👢 Member kicked",
            description=f"{who} · `{target_id}`",
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Kicked by", value=self._by(entry))
        embed.add_field(name="Reason", value=truncate(entry.reason or "*no reason given*", 1024), inline=False)
        await self._post(guild, "members", embed)

    async def _log_voice_flags(self, entry: discord.AuditLogEntry) -> None:
        """A moderator server-muted/deafened (or undid it for) somebody. Self-mute never reaches the audit log."""
        guild, target_id = entry.guild, self._target_id(entry)
        if guild is None or target_id is None or "voice_mod" in await self._disabled_categories(guild.id):
            return
        after = entry.changes.after
        for flag, on_title, off_title in (
            ("mute", "🤐 Server muted", "🗣️ Server unmuted"),
            ("deaf", "🙉 Server deafened", "👂 Server undeafened"),
        ):
            value = getattr(after, flag, None)
            if value is None:
                continue
            embed = discord.Embed(
                title=on_title if value else off_title,
                description=f"<@{target_id}> · `{target_id}`",
                color=COLOR_WARN if value else COLOR_SUCCESS,
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(name="By", value=self._by(entry))
            await self._post(guild, "voice_mod", embed)

    async def _log_move(self, entry: discord.AuditLogEntry) -> None:
        """A moderator moved people into another voice channel (the entry only knows where to, and how many)."""
        guild = entry.guild
        if guild is None or "voice_mod" in await self._disabled_categories(guild.id):
            return
        target_channel, count = entry.extra.channel, int(entry.extra.count)
        await asyncio.sleep(self.settle_seconds)  # let the matching voice events arrive
        found = self._claim_voice_changes(
            guild.id,
            lambda c: c.before is not None and c.after is not None and c.after.id == target_channel.id,
            count,
        )
        if found:
            lines = [f"{c.member.mention} · {c.before.mention} → {c.after.mention}" for c in found]
            if count > len(found):
                lines.append(f"…and {count - len(found)} more I couldn't match up")
            text = f"{self._by(entry)} moved:\n" + "\n".join(lines)
        else:
            text = f"{self._by(entry)} moved **{count}** member(s) into <#{target_channel.id}>."
        embed = discord.Embed(
            title="🚚 Moved by a moderator", description=text, color=COLOR_WARN, timestamp=discord.utils.utcnow()
        )
        await self._post(guild, "voice_mod", embed)

    async def _log_disconnect(self, entry: discord.AuditLogEntry) -> None:
        """A moderator kicked people out of voice (the entry only knows how many)."""
        guild = entry.guild
        if guild is None or "voice_mod" in await self._disabled_categories(guild.id):
            return
        count = int(entry.extra.count)
        await asyncio.sleep(self.settle_seconds)
        found = self._claim_voice_changes(guild.id, lambda c: c.before is not None and c.after is None, count)
        if found:
            lines = [f"{c.member.mention} · was in {c.before.mention}" for c in found]
            if count > len(found):
                lines.append(f"…and {count - len(found)} more I couldn't match up")
            text = f"{self._by(entry)} disconnected:\n" + "\n".join(lines)
        else:
            text = f"{self._by(entry)} disconnected **{count}** member(s) from voice."
        embed = discord.Embed(
            title="🔌 Disconnected from voice by a moderator",
            description=text,
            color=COLOR_WARN,
            timestamp=discord.utils.utcnow(),
        )
        await self._post(guild, "voice_mod", embed)

    # ------------------------------------------------------------------ /config logging

    logging_group = app_commands.Group(
        name="logging",
        description="Choose which events are written to the event-log channel",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @logging_group.command(name="status", description="Show which event types are being logged")
    @guarded_sub("manage_guild", bot_perms=())
    async def logging_status(self, interaction: discord.Interaction) -> None:
        disabled = await self._disabled_categories(interaction.guild.id)
        settings = await self.bot.db.get_settings(interaction.guild.id)
        channel_id = settings["log_channel_id"]
        lines = [f"{'❌' if key in disabled else '✅'} **{key}** — {label}" for key, label in CATEGORIES.items()]
        header = f"Logging to <#{channel_id}>" if channel_id else "⚠️ No event-log channel yet — set one with `/config eventlog`."
        me = interaction.guild.me
        if me is not None and not me.guild_permissions.view_audit_log:
            header += (
                "\n⚠️ I need the **View Audit Log** permission to log kicks and moderators muting, "
                "deafening or moving people."
            )
        embed = discord.Embed(title="Event logging", description=header + "\n\n" + "\n".join(lines), color=COLOR_INFO)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @logging_group.command(name="toggle", description="Turn one type of event on or off")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(category="Which events", enabled="True to log them, False to stop")
    @app_commands.choices(category=CATEGORY_CHOICES)
    async def logging_toggle(self, interaction: discord.Interaction, category: str, enabled: bool) -> None:
        disabled = await self._disabled_categories(interaction.guild.id)
        if enabled:
            disabled.discard(category)
        else:
            disabled.add(category)
        await self.bot.db.set_json(interaction.guild.id, CONFIG_KEY, {"disabled": sorted(disabled)})
        await interaction.response.send_message(
            f"✅ **{category}** events are now {'logged' if enabled else 'not logged'}.", ephemeral=True
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(EventLog(bot))
