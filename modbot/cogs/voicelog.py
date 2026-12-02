from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, guarded_sub, require_postable
from ..voicelog_engine import (
    CATEGORIES,
    MAYBE_BY_A_MODERATOR,
    VOICELOG_KEY,
    Hints,
    VoiceEvent,
    VoiceView,
    category_for,
    describe,
    diff,
)

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

SETTLE_SECONDS = 1.5  # a moderator's action shows up in the audit log a moment after the voice event itself
CATEGORY_CHOICES = [app_commands.Choice(name=label, value=key) for key, label in CATEGORIES.items()]

COLORS = {
    "join": COLOR_SUCCESS,
    "leave": COLOR_NEUTRAL,
    "move": COLOR_INFO,
    "server_mute": COLOR_WARN,
    "server_deaf": COLOR_WARN,
    "server_unmute": COLOR_SUCCESS,
    "server_undeaf": COLOR_SUCCESS,
}


class VoiceLog(commands.Cog):
    """Its own channel for everything that happens in voice: joins, leaves, moves, mutes, deafens, streams and cameras."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.hints = Hints()
        self.settle_seconds = SETTLE_SECONDS
        self._configs: dict[int, dict] = {}

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int) -> dict:
        if guild_id not in self._configs:
            stored = await self.bot.db.get_json(guild_id, VOICELOG_KEY) or {}
            self._configs[guild_id] = {"channel_id": stored.get("channel_id"), "disabled": list(stored.get("disabled", []))}
        return self._configs[guild_id]

    async def _save(self, guild_id: int, config: dict) -> None:
        self._configs[guild_id] = config
        await self.bot.db.set_json(guild_id, VOICELOG_KEY, config)

    async def set_channel(self, guild_id: int, channel_id: int | None) -> None:
        """Point the voice log at a channel (None switches it off). Used by /setup and /config voicelog."""
        config = dict(await self.config(guild_id))
        config["channel_id"] = channel_id
        await self._save(guild_id, config)

    async def channel_for(self, guild: discord.Guild) -> discord.TextChannel | None:
        channel = guild.get_channel((await self.config(guild.id)).get("channel_id") or 0)
        return channel if isinstance(channel, discord.TextChannel) else None

    async def is_active(self, guild: discord.Guild) -> bool:
        """True when this server has a voice-log channel (the event log then leaves voice events to it)."""
        return await self.channel_for(guild) is not None

    # ------------------------------------------------------------------ what happened

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if member.bot:
            return
        guild = member.guild
        channel = await self.channel_for(guild)
        if channel is None:
            return
        events = diff(VoiceView.of(before), VoiceView.of(after))
        if not events:
            return
        arrived_as = VoiceView.of(after).tags()
        for event in events:
            try:
                await self._report(guild, channel, member, event, arrived_as)
            except Exception:
                log.exception("Couldn't write a voice-log line in guild %s", guild.id)

    async def _report(
        self, guild: discord.Guild, channel: discord.TextChannel, member: discord.Member, event: VoiceEvent, arrived_as: list[str]
    ) -> None:
        by: int | None = None
        if event.kind in MAYBE_BY_A_MODERATOR:
            await asyncio.sleep(self.settle_seconds)  # let the audit log entry (if there is one) arrive
            hint = self.hints.claim(
                guild.id,
                event.kind,
                target=member.id if event.kind.startswith("server_") else None,
                channel_id=event.after if event.kind == "move" else None,
            )
            if hint is not None and hint.by is not None and hint.by != getattr(self.bot.user, "id", None):
                by = hint.by  # (the bot's own moves, into voice rooms, are not a moderator's doing)
        if category_for(event, by) in (await self.config(guild.id))["disabled"]:
            return

        def show(channel_id: int | None) -> str:
            found = guild.get_channel(channel_id or 0)
            return found.mention if found is not None else (f"<#{channel_id}>" if channel_id else "*a channel*")

        title, text = describe(event, member.mention, by=by, arrived_as=arrived_as if event.kind == "join" else None, show=show)
        color = COLORS.get(event.kind, COLOR_INFO)
        if by is not None and event.kind in {"move", "leave"}:
            color = COLOR_DANGER if event.kind == "leave" else COLOR_WARN
        embed = discord.Embed(title=title, description=text, color=color, timestamp=discord.utils.utcnow())
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        embed.set_footer(text=f"User ID {member.id}")
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.warning("Couldn't post to the voice-log channel in guild %s", guild.id)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        """Remember who did a moderator's move, disconnect, server mute or server deafen, for the voice event that follows."""
        try:
            guild = entry.guild
            if guild is None:
                return
            action = entry.action
            if action == discord.AuditLogAction.member_update:
                target = getattr(entry.target, "id", None)
                after = entry.changes.after
                for attribute, turned_on, turned_off in (
                    ("mute", "server_mute", "server_unmute"),
                    ("deaf", "server_deaf", "server_undeaf"),
                ):
                    value = getattr(after, attribute, None)
                    if value is not None:
                        self.hints.add(guild.id, turned_on if value else turned_off, entry.user_id, target=target)
            elif action == discord.AuditLogAction.member_move:
                self.hints.add(
                    guild.id, "move", entry.user_id, channel_id=entry.extra.channel.id, count=int(entry.extra.count)
                )
            elif action == discord.AuditLogAction.member_disconnect:
                self.hints.add(guild.id, "leave", entry.user_id, count=int(entry.extra.count))
        except Exception:
            log.exception("Couldn't read audit entry %s for the voice log", getattr(entry, "id", "?"))

    # ------------------------------------------------------------------ /config voicelog

    voicelog = app_commands.Group(
        name="voicelog",
        description="A channel that logs everything in voice: joins, leaves, moves, mutes and more",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @voicelog.command(name="setup", description="Choose the channel where voice activity is logged")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The voice-log channel (staff only is best)")
    async def voicelog_setup(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        require_postable(channel)
        await self.set_channel(interaction.guild.id, channel.id)
        text = f"✅ Voice activity will be logged in {channel.mention}. Choose what's logged with `/config voicelog toggle`."
        me = interaction.guild.me
        if me is not None and not me.guild_permissions.view_audit_log:
            text += (
                "\n⚠️ Give me the **View Audit Log** permission too, so the log can say which moderator "
                "muted, deafened, moved or disconnected someone."
            )
        await interaction.response.send_message(text, ephemeral=True)

    @voicelog.command(name="off", description="Stop the voice log")
    @guarded_sub("manage_guild", bot_perms=())
    async def voicelog_off(self, interaction: discord.Interaction) -> None:
        await self.set_channel(interaction.guild.id, None)
        await interaction.response.send_message(
            "✅ The voice log is off. (Voice events go back to the event log, as set with `/config logging toggle`.)", ephemeral=True
        )

    @voicelog.command(name="status", description="Show where voice activity is logged and what is included")
    @guarded_sub("manage_guild", bot_perms=())
    async def voicelog_status(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        config = await self.config(guild.id)
        channel = await self.channel_for(guild)
        if channel is not None:
            header = f"Logging voice activity to {channel.mention}"
        elif config.get("channel_id"):
            header = "⚠️ The voice-log channel was deleted. Run `/config voicelog setup` again (or `/setup`)."
        else:
            header = "The voice log is off. Turn it on with `/config voicelog setup` (or `/setup` makes a channel for it)."
        lines = [f"{'❌' if key in config['disabled'] else '✅'} **{key}** — {label}" for key, label in CATEGORIES.items()]
        me = guild.me
        if me is not None and not me.guild_permissions.view_audit_log:
            header += "\n⚠️ I need **View Audit Log** to say which moderator did something."
        embed = discord.Embed(title="Voice log", description=header + "\n\n" + "\n".join(lines), color=COLOR_INFO)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @voicelog.command(name="toggle", description="Turn one kind of voice event on or off")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(category="Which events", enabled="True to log them, False to stop")
    @app_commands.choices(category=CATEGORY_CHOICES)
    async def voicelog_toggle(self, interaction: discord.Interaction, category: str, enabled: bool) -> None:
        config = dict(await self.config(interaction.guild.id))
        disabled = set(config["disabled"])
        if enabled:
            disabled.discard(category)
        else:
            disabled.add(category)
        config["disabled"] = sorted(disabled)
        await self._save(interaction.guild.id, config)
        await interaction.response.send_message(
            f"✅ **{category}** events are now {'logged' if enabled else 'not logged'}.", ephemeral=True
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(VoiceLog(bot))
