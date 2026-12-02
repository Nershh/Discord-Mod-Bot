from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

from ..activity_engine import DAY_SECONDS, KEEP_DAYS, Tally, hour_of, local_day

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

FLUSH_SECONDS = 60
PRUNE_EVERY = DAY_SECONDS  # forget numbers older than KEEP_DAYS once a day


class Activity(commands.Cog):
    """Counts messages, people joining and leaving, and time spent in voice channels, for the website's activity page (there is no slash command).

    Only numbers are kept: how many, and when. Never who said something, what it said, or who was in which voice channel."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.tally = Tally()
        self.sitting: dict[tuple[int, int], float] = {}  # (server, member) -> when they started their stay in a voice channel
        self._last_prune = 0.0

    async def cog_load(self) -> None:
        self.flush_loop.start()

    async def cog_unload(self) -> None:
        self.flush_loop.cancel()
        await self.flush()

    # ------------------------------------------------------------------ writing the numbers down

    @tasks.loop(seconds=FLUSH_SECONDS)
    async def flush_loop(self) -> None:
        try:
            await self.flush()
        except Exception:
            log.exception("Failed while saving the activity numbers")

    @flush_loop.before_loop
    async def _before_flush(self) -> None:
        await self.bot.wait_until_ready()
        self.seed_voice()

    def seed_voice(self) -> None:
        """Whoever is already in a voice channel when the bot starts counts from now."""
        now = time.time()
        for guild in self.bot.guilds:
            for channel in getattr(guild, "voice_channels", []):
                if channel.id == getattr(getattr(guild, "afk_channel", None), "id", None):
                    continue
                for member in channel.members:
                    if not member.bot:
                        self.sitting.setdefault((guild.id, member.id), now)

    async def flush(self) -> None:
        now = time.time()
        for key, started in list(self.sitting.items()):  # a long stay is credited a minute at a time, so a crash loses almost nothing
            self.tally.voice(key[0], started, now)
            self.sitting[key] = now
        if self.tally.empty():
            return
        hours, channels = self.tally.take()
        db = self.bot.db
        try:
            for (guild_id, hour), (messages, joins, leaves, seconds) in hours.items():
                await db.activity_add_hour(guild_id, hour, messages, joins, leaves, seconds)
            for (guild_id, day, channel_id), count in channels.items():
                await db.activity_add_channel(guild_id, day, channel_id, count)
        except Exception:
            self.tally.restore(hours, channels)  # so the next flush tries again instead of losing a minute of numbers
            raise
        if now - self._last_prune >= PRUNE_EVERY:
            self._last_prune = now
            await db.activity_prune(hour_of(now - KEEP_DAYS * DAY_SECONDS), local_day(now - KEEP_DAYS * DAY_SECONDS))

    # ------------------------------------------------------------------ counting

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        channel = message.channel
        channel_id = channel.parent_id if isinstance(channel, discord.Thread) and channel.parent_id else channel.id
        self.tally.message(message.guild.id, channel_id, time.time())

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if not member.bot:
            self.tally.join(member.guild.id, time.time())

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        self.tally.leave(member.guild.id, time.time())
        self.close_stay(member.guild.id, member.id)

    def close_stay(self, guild_id: int, user_id: int) -> None:
        started = self.sitting.pop((guild_id, user_id), None)
        if started is not None:
            self.tally.voice(guild_id, started, time.time())

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        if member.bot:
            return
        afk = getattr(member.guild, "afk_channel", None)
        counted = after.channel is not None and (afk is None or after.channel.id != afk.id)
        key = (member.guild.id, member.id)
        if counted:
            self.sitting.setdefault(key, time.time())  # moving from one voice channel to another is one long stay
        else:
            self.close_stay(*key)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Activity(bot))
