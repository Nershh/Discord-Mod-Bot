from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..helpers import member_count_name, online_count_name
from ..utils import ModError, guarded_sub
from ..zone import MEMBER_COUNT, ONLINE_COUNT, find_place, pause

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

COUNT_KEY = "membercount"
# Discord lets a channel be renamed twice per 10 minutes, so one refresh per 10 minutes is always safe.
REFRESH_MINUTES = 10


def count_members(guild: discord.Guild, include_bots: bool) -> int:
    return sum(1 for member in guild.members if include_bots or not member.bot)


class MemberCount(commands.Cog):
    """Locked voice channels whose names show how many people are in the server and how many are online."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.refresh.start()

    async def cog_unload(self) -> None:
        self.refresh.cancel()

    # ------------------------------------------------------------------ keeping the name current

    @tasks.loop(minutes=REFRESH_MINUTES)
    async def refresh(self) -> None:
        for guild_id in await self.bot.db.guilds_with_key(COUNT_KEY):
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            try:
                await self.update(guild)
            except Exception:
                log.exception("Couldn't update the member count in guild %s", guild_id)

    @refresh.before_loop
    async def _before_refresh(self) -> None:
        await self.bot.wait_until_ready()

    async def _rename(self, channel: discord.VoiceChannel, name: str) -> None:
        if channel.name == name:
            return
        try:
            # A rate-limited rename would otherwise sleep for minutes and stall every other server.
            await asyncio.wait_for(channel.edit(name=name, reason="Member count update"), timeout=15)
        except asyncio.TimeoutError:
            log.info("Counter rename in guild %s is rate limited; will retry next round", channel.guild.id)
        except discord.HTTPException:
            log.warning("Couldn't rename the counter channel in guild %s", channel.guild.id, exc_info=True)

    async def online_count(self, guild: discord.Guild) -> int | None:
        """How many members are online right now (Discord's own count, so no Presence intent is needed)."""
        try:
            fresh = await self.bot.fetch_guild(guild.id, with_counts=True)
        except discord.HTTPException:
            log.warning("Couldn't ask Discord how many members are online in guild %s", guild.id, exc_info=True)
            return None
        return fresh.approximate_presence_count

    async def update(self, guild: discord.Guild) -> bool:
        """Rename the counter channels if their numbers changed. Returns False if there's nothing to update."""
        config = await self.bot.db.get_json(guild.id, COUNT_KEY)
        if not config:
            return False
        members = guild.get_channel(config.get("channel_id") or 0)
        online = guild.get_channel(config.get("online_channel_id") or 0)
        has_members = isinstance(members, discord.VoiceChannel)
        has_online = isinstance(online, discord.VoiceChannel)
        if has_members:
            await self._rename(members, member_count_name(count_members(guild, config.get("include_bots", False))))
        if has_online:
            count = await self.online_count(guild)
            if count is not None:
                await self._rename(online, online_count_name(count))
        return has_members or has_online

    async def _ensure_counter(
        self, guild: discord.Guild, place, stored_id: int | None, name: str, category, position: int
    ) -> tuple[discord.VoiceChannel, bool]:
        """Reuse the counter channel (by id, else any voice channel named like it) or create it."""
        found = find_place(guild, place, stored_id=stored_id).channel
        if found is not None:
            return found, False
        channel = await guild.create_voice_channel(
            name,
            category=category,
            position=position,
            # Visible to all but nobody can join: it's a display, not a room.
            overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False)},
            reason="Member count channel",
        )
        await pause()
        return channel, True

    async def configure(
        self,
        guild: discord.Guild,
        category: discord.CategoryChannel | None = None,
        include_bots: bool = False,
    ) -> tuple[discord.VoiceChannel, bool]:
        """Make sure the member-count channel exists and is current. Returns (channel, was_created)."""
        config = await self.bot.db.get_json(guild.id, COUNT_KEY) or {}
        channel, created = await self._ensure_counter(
            guild,
            MEMBER_COUNT,
            config.get("channel_id"),
            member_count_name(count_members(guild, include_bots)),
            category,
            0,
        )
        await self.bot.db.set_json(guild.id, COUNT_KEY, {**config, "channel_id": channel.id, "include_bots": include_bots})
        if not created:
            await self.update(guild)
        return channel, created

    async def configure_online(
        self, guild: discord.Guild, category: discord.CategoryChannel | None = None
    ) -> tuple[discord.VoiceChannel, bool]:
        """Make sure the 'members online' channel exists and is current. Returns (channel, was_created)."""
        config = await self.bot.db.get_json(guild.id, COUNT_KEY) or {}
        count = await self.online_count(guild)
        channel, created = await self._ensure_counter(
            guild, ONLINE_COUNT, config.get("online_channel_id"), online_count_name(count or 0), category, 1
        )
        await self.bot.db.set_json(guild.id, COUNT_KEY, {**config, "online_channel_id": channel.id})
        if not created:
            await self.update(guild)
        return channel, created

    # ------------------------------------------------------------------ /config membercount

    membercount = app_commands.Group(
        name="membercount",
        description="A voice channel that shows how many people are in the server",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @membercount.command(name="setup", description="Create the member-count and members-online voice channels")
    @guarded_sub("manage_guild", bot_perms=("manage_channels",))
    @app_commands.describe(
        category="Where to put them (leave empty for the top of the channel list)",
        include_bots="Count bots as members too (default: people only)",
        online="Also create the 'Online' channel that shows how many members are online",
    )
    async def membercount_setup(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel | None = None,
        include_bots: bool = False,
        online: bool = True,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created = await self.configure(interaction.guild, category, include_bots)
        lines = [f"✅ {'Created' if created else 'Updated'} {channel.mention}."]
        if online:
            online_channel, online_created = await self.configure_online(interaction.guild, category)
            lines.append(f"✅ {'Created' if online_created else 'Updated'} {online_channel.mention}.")
        lines.append(
            f"They refresh every {REFRESH_MINUTES} minutes (Discord limits how often a channel can be renamed)."
        )
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @membercount.command(name="remove", description="Stop updating the member-count and online channels")
    @guarded_sub("manage_guild", bot_perms=())
    async def membercount_remove(self, interaction: discord.Interaction) -> None:
        if await self.bot.db.get_json(interaction.guild.id, COUNT_KEY) is None:
            raise ModError("There's no member count channel set up.")
        await self.bot.db.delete_json(interaction.guild.id, COUNT_KEY)
        await interaction.response.send_message(
            "✅ I've stopped updating them. Delete the channels yourself if you don't want them any more.", ephemeral=True
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(MemberCount(bot))
