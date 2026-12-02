from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from .. import counting_engine as engine
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_SUCCESS, ModError, guarded_sub
from ..zone import COUNTING as COUNTING_CHANNEL
from ..zone import ensure_category, ensure_channel, find_bot_message

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEY = engine.COUNTING_KEY
GUIDE_TITLE = "🔢 How counting works"
MAX_NUMBER = 1_000_000_000
_UNLOADED = object()


class Counting(commands.Cog):
    """The counting game: members count up together, one number each, never twice in a row."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._states: dict[int, Any] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    # ------------------------------------------------------------------ the saved game

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def state(self, guild_id: int) -> dict[str, Any] | None:
        """The game of this server (None when counting isn't set up). Loaded once, then kept in memory."""
        cached = self._states.get(guild_id, _UNLOADED)
        if cached is _UNLOADED:
            cached = await self.bot.db.get_json(guild_id, KEY)
            self._states[guild_id] = cached
        return cached

    async def _save(self, guild_id: int, state: dict[str, Any]) -> None:
        self._states[guild_id] = state
        await self.bot.db.set_json(guild_id, KEY, state)

    async def is_counting_channel(self, guild_id: int, channel_id: int) -> bool:
        state = await self.state(guild_id)
        return bool(state) and state.get("channel_id") == channel_id

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def configure(self, guild: discord.Guild) -> tuple[discord.TextChannel, bool, list[str]]:
        """Create (or reuse) the counting channel in the Bot Zone and post the rules. Returns (channel, created, problems)."""
        async with self._lock(guild.id):
            state = dict(await self.state(guild.id) or engine.new_state(0))
            category, _ = await ensure_category(self.bot, guild)
            channel, created, problems = await ensure_channel(
                guild, COUNTING_CHANNEL, stored_id=state.get("channel_id"), category=category
            )
            if state.get("channel_id") != channel.id:
                state.update(channel_id=channel.id, note_id=None, guide_id=None)  # messages of an older channel are gone
            await self._save(guild.id, state)
            if not state.get("guide_id"):
                earlier = None if created else await find_bot_message(channel, self.bot.user.id, titles=(GUIDE_TITLE,))
                if earlier is not None:
                    state["guide_id"] = earlier.id
                else:
                    try:
                        message = await channel.send(embed=self._guide_embed())
                    except discord.HTTPException:
                        problems.append(f"I couldn't post the counting rules in {channel.mention}.")
                    else:
                        state["guide_id"] = message.id
                        await self._pin(message, "Counting rules")
                await self._save(guild.id, state)
        return channel, created, problems

    @staticmethod
    def _guide_embed() -> discord.Embed:
        embed = discord.Embed(title=GUIDE_TITLE, description=engine.RULES, color=COLOR_INFO)
        embed.set_footer(text="The next number is always one more than the last. Start with 1!")
        return embed

    @staticmethod
    async def _pin(message: discord.Message, reason: str) -> bool:
        try:
            await message.pin(reason=reason)
        except discord.HTTPException:
            # Discord wants the separate "Pin Messages" permission, and allows 50 pins per channel. The message still
            # stays in the channel, so this isn't worth calling a problem.
            log.info("Couldn't pin a message in the counting channel (missing Pin Messages, or 50 pins already)")
            return False
        return True

    # ------------------------------------------------------------------ counting

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        number = engine.parse_number(message.content)
        if number is None:
            return  # chatting is fine; only a bare number counts
        guild_id = message.guild.id
        state = await self.state(guild_id)
        if not state or state.get("channel_id") != message.channel.id:
            return
        async with self._lock(guild_id):
            state = self._states.get(guild_id) or state
            verdict = engine.judge(state, message.author.id, number)
            if verdict.kind == "ignore":
                new_state = state
            else:
                new_state = engine.apply(state, verdict, message.author.id, message.id)
                await self._save(guild_id, new_state)
        if verdict.kind == "ok":
            await self._react(message, "✅")
        elif verdict.kind == "ignore":
            await self._react(message, "❌")  # the very first number has to be 1 (nothing is lost yet, so no fuss)
        else:
            await self._react(message, "❌")
            await self._announce_break(message, verdict, number, new_state)

    @staticmethod
    async def _react(message: discord.Message, emoji: str) -> None:
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            pass

    async def _announce_break(
        self, message: discord.Message, verdict: engine.Verdict, number: int, state: dict[str, Any]
    ) -> None:
        """The pinned note: what went wrong, that it starts again at 1, and the rule about counting twice."""
        embed = discord.Embed(
            title="💥 The count was broken!",
            description=(
                f"{message.author.mention} {engine.broken_text(verdict, number)}\n\n"
                f"We got as far as **{verdict.reached}**. **Start again at 1.**\n\n"
                "📌 **Remember:** count up by 1, and **one person can't say two numbers in a row** — "
                "wait for somebody else to say the next one."
            ),
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="🏆 High score", value=str(state.get("high_score", 0)))
        embed.add_field(name="💔 Times broken", value=str(state.get("breaks", 0)))
        embed.set_footer(text="Pinned so everybody sees it")
        try:
            note = await message.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Couldn't post the broken-count note in guild %s", message.guild.id)
            return
        previous = state.get("note_id")
        pinned = await self._pin(note, "Latest broken count")
        if previous and pinned:
            await self._unpin(message.channel, previous)
        async with self._lock(message.guild.id):
            current = dict(self._states.get(message.guild.id) or state)
            current["note_id"] = note.id
            await self._save(message.guild.id, current)

    @staticmethod
    async def _unpin(channel: discord.abc.Messageable, message_id: int) -> None:
        try:
            old = await channel.fetch_message(message_id)
            await old.unpin(reason="A newer note replaces it")
        except discord.HTTPException:
            pass

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self._tamper(payload.guild_id, payload.channel_id, payload.message_id, "deleted")

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        if not payload.data.get("edited_timestamp"):
            return  # a link preview or a pin changing the message, not somebody editing the words
        await self._tamper(payload.guild_id, payload.channel_id, payload.message_id, "edited")

    async def _tamper(self, guild_id: int | None, channel_id: int, message_id: int, what: str) -> None:
        """Somebody deleted or edited the last number: say what the count really is, so the next person isn't confused."""
        if guild_id is None:
            return
        state = await self.state(guild_id)
        if not state or state.get("channel_id") != channel_id or state.get("last_message_id") != message_id:
            return
        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(channel_id) if guild else None
        if channel is None:
            return
        who = f"<@{state['last_user_id']}>" if state.get("last_user_id") else "Someone"
        count = int(state.get("count") or 0)
        try:
            await channel.send(
                f"👀 {who} {what} their number. The count is still at **{count}**, so the next number is **{count + 1}**.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ /config counting (staff)

    counting = app_commands.Group(
        name="counting",
        description="The counting channel",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    async def _require(self, guild_id: int) -> dict[str, Any]:
        state = await self.state(guild_id)
        if not state:
            raise ModError("Counting isn't set up yet. Run `/config counting setup` (or `/setup`).")
        return state

    @counting.command(name="setup", description="Create the counting channel in the Bot Zone (or fix it)")
    @guarded_sub("manage_guild", bot_perms=("manage_channels",))
    async def counting_setup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild)
        lines = [f"✅ Counting is in {channel.mention}" + (" (I created it)." if created else ".")]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @counting.command(name="status", description="Show the current number and the high score")
    @guarded_sub("manage_guild", bot_perms=())
    async def counting_status(self, interaction: discord.Interaction) -> None:
        state = await self._require(interaction.guild.id)
        count = int(state.get("count") or 0)
        embed = discord.Embed(title="🔢 Counting", color=COLOR_SUCCESS)
        embed.add_field(name="Channel", value=f"<#{state['channel_id']}>")
        embed.add_field(name="Current number", value=str(count))
        embed.add_field(name="Next number", value=str(count + 1))
        embed.add_field(name="Last counted by", value=f"<@{state['last_user_id']}>" if state.get("last_user_id") else "—")
        embed.add_field(name="🏆 High score", value=str(state.get("high_score", 0)))
        embed.add_field(name="💔 Times broken", value=str(state.get("breaks", 0)))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @counting.command(name="reset", description="Start the count again at 1")
    @guarded_sub("manage_guild", bot_perms=())
    async def counting_reset(self, interaction: discord.Interaction) -> None:
        await self._change(interaction, 0)

    @counting.command(name="set", description="Set the current number (the next number is one more)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(number="The number that was counted last (0 starts over)")
    async def counting_set(self, interaction: discord.Interaction, number: app_commands.Range[int, 0, MAX_NUMBER]) -> None:
        await self._change(interaction, number)

    async def _change(self, interaction: discord.Interaction, number: int) -> None:
        guild = interaction.guild
        async with self._lock(guild.id):
            state = dict(await self._require(guild.id))
            state.update(count=number, last_user_id=None, last_message_id=None)
            state["high_score"] = max(int(state.get("high_score") or 0), number)
            await self._save(guild.id, state)
        channel = guild.get_channel(state["channel_id"])
        if channel is not None:
            text = (
                f"🔄 {interaction.user.mention} started the count again. Start at **1**."
                if number == 0
                else f"🔧 {interaction.user.mention} set the count to **{number}**. The next number is **{number + 1}**."
            )
            try:
                await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
        await interaction.response.send_message(f"✅ The count is now **{number}**.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Counting(bot))
