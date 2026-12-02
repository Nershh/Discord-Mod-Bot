from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import afk_engine as engine

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

NO_PINGS = discord.AllowedMentions.none()
MAX_REMEMBERED = 5000


class Afk(commands.Cog):
    """/afk: tell people you're away. Anyone who mentions you is told, and you're welcomed back when you next write."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.away: dict[tuple[int, int], tuple[str, int]] = {}  # (server, member) -> (reason, since)
        self._told: dict[tuple[int, int], float] = {}  # (channel, away member) -> when the channel was last told
        self._loaded = False

    async def cog_load(self) -> None:
        try:
            for guild_id, user_id, reason, since in await self.bot.db.afk_all():
                self.away[(guild_id, user_id)] = (reason, since)
            self._loaded = True
        except Exception:
            log.exception("Couldn't load who is away")

    # ------------------------------------------------------------------ the command

    @app_commands.command(name="afk", description="Tell people you're away: anyone who mentions you is told why")
    @app_commands.guild_only()
    @app_commands.describe(reason="Why you're away (optional)")
    async def afk(self, interaction: discord.Interaction, reason: app_commands.Range[str, 0, 100] = "") -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        text = engine.clean_reason(reason)
        now = int(time.time())
        await self.bot.db.afk_set(guild_id, user_id, text, now)
        self.away[(guild_id, user_id)] = (text, now)
        await interaction.response.send_message(
            f"💤 **{discord.utils.escape_markdown(interaction.user.display_name)}** is now AFK: {discord.utils.escape_markdown(text)}\n"
            "-# I'll tell anyone who mentions you, and welcome you back as soon as you write something.",
            allowed_mentions=NO_PINGS,
        )

    # ------------------------------------------------------------------ watching the chat

    async def _quiet_channel(self, message: discord.Message) -> bool:
        """Channels where the bot must not chat: counting and commands-only channels."""
        rules, counting = self.bot.get_cog("ChannelRules"), self.bot.get_cog("Counting")
        if counting is not None and await counting.is_counting_channel(message.guild.id, message.channel.id):
            return True
        return rules is not None and await rules.is_commands_only(message.guild.id, message.channel.id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None or not self.away:
            return
        guild_id, now = message.guild.id, int(time.time())
        quiet = None  # worked out only if needed
        key = (guild_id, message.author.id)
        if key in self.away and engine.ends_afk(self.away[key][1], now):
            since = self.away.pop(key)[1]
            try:
                await self.bot.db.afk_clear(guild_id, message.author.id)
            except Exception:
                log.exception("Couldn't clear AFK for %s", message.author.id)
            quiet = await self._quiet_channel(message)
            if not quiet:
                await self._say(message, f"👋 Welcome back {message.author.mention}! You were away for {engine.away_for(since, now)}.", 15, mention=message.author)
        # Who did this message mention that is away?
        named: list[str] = []
        for member in message.mentions:
            if member.id == message.author.id or member.bot:
                continue
            record = self.away.get((guild_id, member.id))
            if record is None:
                continue
            told_key = (message.channel.id, member.id)
            if now - self._told.get(told_key, 0) < engine.MENTION_REPLY_GAP:
                continue
            self._told[told_key] = now
            named.append(
                f"💤 **{discord.utils.escape_markdown(member.display_name)}** is AFK: {discord.utils.escape_markdown(record[0])} (since <t:{record[1]}:R>)"
            )
            if len(named) >= engine.MAX_NAMED:
                break
        if len(self._told) > MAX_REMEMBERED:
            self._told = {k: t for k, t in self._told.items() if now - t < engine.MENTION_REPLY_GAP}
        if named:
            if quiet is None:
                quiet = await self._quiet_channel(message)
            if not quiet:
                await self._say(message, "\n".join(named), 30)

    async def _say(self, message: discord.Message, text: str, delete_after: int, mention: discord.abc.User | None = None) -> None:
        allowed = discord.AllowedMentions(users=[mention], replied_user=False) if mention is not None else NO_PINGS
        try:
            await message.reply(text, mention_author=False, allowed_mentions=allowed, delete_after=delete_after)
        except discord.HTTPException:
            log.debug("Couldn't post an AFK note in channel %s", message.channel.id)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Afk(bot))
