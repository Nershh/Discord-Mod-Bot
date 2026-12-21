from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import prestige_engine
from .. import quest_engine as engine
from ..economy_engine import ECO_KEY, coins
from ..utils import COLOR_INFO, COLOR_SUCCESS

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

MAX_REMEMBERED = 5000
KEEP_DAYS = 7


class Quests(commands.Cog):
    """Three new quests every day, the same for everybody in the server. Finish them for coins and XP."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._last_message: dict[tuple[int, int], float] = {}
        self._pruned_day = 0

    async def cog_load(self) -> None:
        self.voice_tick.start()

    async def cog_unload(self) -> None:
        self.voice_tick.cancel()

    # ------------------------------------------------------------------ counting progress

    @commands.Cog.listener()
    async def on_quest_progress(self, guild_id: int, user_id: int, kind: str, amount: int = 1, channel_id: int | None = None) -> None:
        await self.record(guild_id, user_id, kind, amount, channel_id=channel_id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        day = engine.day_number(time.time())
        if not any(quest.kind == "message" for quest in engine.quests_for(message.guild.id, day)):
            return
        key = (message.guild.id, message.author.id)
        now = time.time()
        if not engine.counts_message(message.content, self._last_message.get(key), now):
            return
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None and await rules.is_commands_only(message.guild.id, message.channel.id):
            return
        counting = self.bot.get_cog("Counting")
        if counting is not None and await counting.is_counting_channel(message.guild.id, message.channel.id):
            return
        self._last_message[key] = now
        if len(self._last_message) > MAX_REMEMBERED:
            self._last_message = {k: t for k, t in self._last_message.items() if now - t < engine.MESSAGE_GAP_SECONDS}
        await self.record(message.guild.id, message.author.id, "message", 1)

    @tasks.loop(seconds=60)
    async def voice_tick(self) -> None:
        try:
            await self.count_voice_minute()
        except Exception:
            log.exception("Couldn't count voice time for the quests")

    @voice_tick.before_loop
    async def _before_voice(self) -> None:
        await self.bot.wait_until_ready()

    async def count_voice_minute(self, now: float | None = None) -> int:
        """Give every member who has spent this minute in a voice channel with somebody else a minute of progress."""
        now = time.time() if now is None else now
        day = engine.day_number(now)
        if day != self._pruned_day:
            self._pruned_day = day
            await self.bot.db.quest_prune(day - KEEP_DAYS)
        counted = 0
        for guild in self.bot.guilds:
            if not any(quest.kind == "voice" for quest in engine.quests_for(guild.id, day)):
                continue
            channels = [*guild.voice_channels, *guild.stage_channels]
            for channel in channels:
                if channel == guild.afk_channel:
                    continue
                people = [member for member in channel.members if not member.bot]
                if len(people) < engine.VOICE_MINIMUM_PEOPLE:
                    continue
                for member in people:
                    voice = member.voice
                    if voice is None or voice.self_deaf or voice.deaf:
                        continue
                    await self.record(guild.id, member.id, "voice", 1)
                    counted += 1
        return counted

    async def record(self, guild_id: int, user_id: int, kind: str, amount: int = 1, *, channel_id: int | None = None, now: float | None = None) -> None:
        """Count progress for today's matching quests and pay out whatever this finished. Never raises."""
        try:
            day = engine.day_number(time.time() if now is None else now)
            for quest in engine.quests_for(guild_id, day):
                if quest.kind != kind:
                    continue
                progress, finished = await self.bot.db.quest_add(guild_id, user_id, day, quest.key, amount, quest.target)
                if finished:
                    await self._finish(guild_id, user_id, quest, day, channel_id)
        except Exception:
            log.exception("Couldn't count quest progress (%s) for %s in guild %s", kind, user_id, guild_id)

    # ------------------------------------------------------------------ prizes

    async def _give_xp(self, guild_id: int, user_id: int, amount: int) -> int:
        """Give the XP of a finished quest (more with prestige). Returns how much was given, 0 when XP is off."""
        xp = self.bot.get_cog("XP")
        guild = self.bot.get_guild(guild_id)
        if xp is None or guild is None:
            return 0
        config = await xp.config(guild_id)
        if not config or not config.get("enabled", True):
            return 0
        amount += await self.bot.db.prestige_extra(guild_id, user_id, amount)
        before, after = await self.bot.db.xp_add(guild_id, user_id, amount)
        member = guild.get_member(user_id)
        if member is not None:
            try:
                await xp._after_gain(member, before, after, config, None)
            except Exception:
                log.exception("Couldn't finish the level-up after a quest for %s", user_id)
        return amount

    async def _finish(self, guild_id: int, user_id: int, quest: engine.Quest, day: int, channel_id: int | None) -> None:
        prestige = await self.bot.db.prestige_get(guild_id, user_id)
        pay = prestige_engine.boosted(quest.coins, prestige)
        await self.bot.db.eco_adjust(guild_id, user_id, wallet=pay)
        got_xp = await self._give_xp(guild_id, user_id, quest.xp)
        lines = [f"✅ **{quest.text}**", f"+{coins(pay)}" + (f" and **+{got_xp} XP**" if got_xp else "") + (" (✨ prestige bonus included)" if prestige else "")]
        rows = await self.bot.db.quest_rows(guild_id, user_id, day)
        todays = engine.quests_for(guild_id, day)
        if all(rows.get(q.key, (0, False))[1] for q in todays):
            streak, first = await self.bot.db.quest_streak_record(guild_id, user_id, day)
            if first:
                bonus = prestige_engine.boosted(engine.streak_bonus(streak), prestige)
                await self.bot.db.eco_adjust(guild_id, user_id, wallet=bonus)
                lines.append(f"🏆 **All of today's quests are done!** Bonus: +{coins(bonus)} · 🔥 {streak} day{'s' if streak != 1 else ''} in a row")
        await self._announce(guild_id, user_id, lines, channel_id)

    async def _announce(self, guild_id: int, user_id: int, lines: list[str], channel_id: int | None) -> None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return
        config = await self.bot.db.get_json(guild_id, ECO_KEY) or {}
        channel = guild.get_channel(config.get("channel_id") or 0) or (guild.get_channel(channel_id) if channel_id else None)
        if channel is None or not hasattr(channel, "send"):
            return
        embed = discord.Embed(title="🎯 Quest done!", description="\n".join(lines), color=COLOR_SUCCESS)
        try:
            await channel.send(
                f"<@{user_id}>", embed=embed, allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=user_id)])
            )
        except discord.HTTPException:
            log.debug("Couldn't announce a finished quest in channel %s", getattr(channel, "id", None))

    # ------------------------------------------------------------------ /quests

    @app_commands.command(name="quests", description="Today's three quests, your progress and your streak")
    @app_commands.guild_only()
    async def quests(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        now = time.time()
        day = engine.day_number(now)
        rows = await self.bot.db.quest_rows(guild_id, user_id, day)
        streak, last_day = await self.bot.db.quest_streak(guild_id, user_id)
        lines = []
        finished = 0
        for quest in engine.quests_for(guild_id, day):
            progress, done = rows.get(quest.key, (0, False))
            finished += int(done)
            mark = "✅" if done else "▫️"
            lines.append(
                f"{mark} {quest.emoji} **{quest.text}**\n"
                f"{engine.bar(progress, quest.target)} {progress}/{quest.target} · {quest.coins:,} coins + {quest.xp} XP"
            )
        bonus = engine.streak_bonus(engine.streak_after(streak, last_day, day))
        total = engine.QUESTS_PER_DAY
        header = f"**{finished}/{total} done today.** "
        header += "🏆 Everything finished!" if finished == total else f"Finish all {total} for a bonus of {coins(bonus)}."
        embed = discord.Embed(title="🎯 Daily quests", description=header + "\n\n" + "\n\n".join(lines), color=COLOR_INFO)
        shown = engine.streak_now(streak, last_day, day)
        embed.set_footer(text=f"🔥 Streak: {shown} day{'s' if shown != 1 else ''} · new quests in {_until(engine.next_reset(day) - now)}")
        await interaction.response.send_message(embed=embed)


def _until(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, minutes = seconds // 3600, seconds % 3600 // 60
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Quests(bot))
