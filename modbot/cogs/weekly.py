from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import weekly_engine as engine
from ..economy_engine import coins
from ..quest_engine import MESSAGE_GAP_SECONDS, VOICE_MINIMUM_PEOPLE, counts_message
from ..utils import COLOR_INFO, ModError, guarded_sub

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

WEEKLY_KEY = "weekly"  # kv_config: {"enabled": true, "channel_id": 123, "since_week": 45}
GOLD = 0xF1C40F
NO_PINGS = discord.AllowedMentions.none()
CONFIG_SECONDS = 60  # how long a server's settings are remembered (so chatting doesn't ask the database every time)
MAX_REMEMBERED = 5000


class Weekly(commands.Cog):
    """A weekly contest: who chatted the most and who spent the most time in voice. The top three of each win coins."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.pending: dict[tuple[int, int, int], list[int]] = {}  # (guild, week, user) -> [messages, voice minutes], saved every minute
        self._configs: dict[int, tuple[float, dict | None]] = {}
        self._last_message: dict[tuple[int, int], float] = {}
        self._pruned_week = -1

    weekly = app_commands.Group(name="weekly", description="The weekly chat and voice contest", guild_only=True)

    async def cog_load(self) -> None:
        self.weekly_loop.start()

    async def cog_unload(self) -> None:
        self.weekly_loop.cancel()
        await self.flush()

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int, now: float | None = None) -> dict | None:
        """The contest settings of a server, or None when the contest is off."""
        now = time.time() if now is None else now
        cached = self._configs.get(guild_id)
        if cached is not None and now - cached[0] < CONFIG_SECONDS:
            return cached[1]
        config = await self.bot.db.get_json(guild_id, WEEKLY_KEY)
        value = config if config and config.get("enabled") else None
        self._configs[guild_id] = (now, value)
        return value

    def forget(self, guild_id: int) -> None:
        self._configs.pop(guild_id, None)

    # ------------------------------------------------------------------ counting

    def _add(self, guild_id: int, user_id: int, now: float, messages: int = 0, minutes: int = 0) -> None:
        entry = self.pending.setdefault((guild_id, engine.week_number(now), user_id), [0, 0])
        entry[0] += messages
        entry[1] += minutes

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        now = time.time()
        if await self.config(message.guild.id, now) is None:
            return
        key = (message.guild.id, message.author.id)
        if not counts_message(message.content, self._last_message.get(key), now):
            return
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None and await rules.is_commands_only(message.guild.id, message.channel.id):
            return
        counting = self.bot.get_cog("Counting")
        if counting is not None and await counting.is_counting_channel(message.guild.id, message.channel.id):
            return
        self._last_message[key] = now
        if len(self._last_message) > MAX_REMEMBERED:
            self._last_message = {k: t for k, t in self._last_message.items() if now - t < MESSAGE_GAP_SECONDS}
        self._add(message.guild.id, message.author.id, now, messages=1)

    async def count_voice_minute(self, now: float | None = None) -> int:
        """A minute for everybody who spent it in a voice channel with somebody else and can hear (not deafened)."""
        now = time.time() if now is None else now
        counted = 0
        for guild in list(self.bot.guilds):
            try:
                counted += await self._count_guild_minute(guild, now)
            except Exception:
                log.exception("Couldn't count voice time for the weekly contest in server %s", guild.id)
        return counted

    async def _count_guild_minute(self, guild: discord.Guild, now: float) -> int:
        if await self.config(guild.id, now) is None:
            return 0
        counted = 0
        for channel in [*guild.voice_channels, *guild.stage_channels]:
            if channel == guild.afk_channel:
                continue
            people = [member for member in channel.members if not member.bot]
            if len(people) < VOICE_MINIMUM_PEOPLE:
                continue
            for member in people:
                voice = member.voice
                if voice is None or voice.self_deaf or voice.deaf:
                    continue
                self._add(guild.id, member.id, now, minutes=1)
                counted += 1
        return counted

    async def flush(self) -> None:
        """Save the counts. If the database is busy or broken they are kept and saved next time."""
        if not self.pending:
            return
        batch, self.pending = self.pending, {}
        rows = [(guild, week, user, counts[0], counts[1]) for (guild, week, user), counts in batch.items()]
        try:
            await self.bot.db.weekly_add(rows)
        except Exception:
            log.exception("Couldn't save the weekly counts; will try again")
            for key, counts in batch.items():
                entry = self.pending.setdefault(key, [0, 0])
                entry[0] += counts[0]
                entry[1] += counts[1]

    # ------------------------------------------------------------------ the end of a week

    @tasks.loop(seconds=60)
    async def weekly_loop(self) -> None:
        try:
            await self.tick()
        except Exception:
            log.exception("The weekly contest check failed")

    @weekly_loop.before_loop
    async def _before_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, now: float | None = None) -> None:
        """Count this minute of voice, save the counts, and settle any week that has finished. Safe to repeat."""
        now = time.time() if now is None else now
        await self.count_voice_minute(now)
        await self.flush()
        current = engine.week_number(now)
        if current != self._pruned_week:
            self._pruned_week = current
            await self.bot.db.weekly_prune(current - engine.KEEP_WEEKS)
        for guild in list(self.bot.guilds):
            try:
                config = await self.config(guild.id, now)
                if config is None:
                    continue
                for week in engine.weeks_to_settle(config.get("since_week", current), current):
                    await self.settle(guild, week, config)
            except Exception:
                log.exception("Couldn't settle the weekly contest in server %s", guild.id)

    async def settle(self, guild: discord.Guild, week: int, config: dict) -> bool:
        """Pay the winners of a finished week (once only) and announce them. True when something was announced."""
        result = await self.bot.db.weekly_settle(guild.id, week, engine.PRIZES, engine.MINIMUMS)
        if not result or not any(result.values()):
            return False
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            log.info("The weekly winners of server %s were paid, but the channel is gone", guild.id)
            return False
        summary = {category: [list(row) for row in rows] for category, rows in result.items()}
        boosted = False
        for rows in summary.values():
            for row in rows:  # prestige: +10% on the prize for every prestige, paid on top
                try:
                    bonus = await self.bot.db.prestige_extra(guild.id, row[0], row[2])
                    if bonus:
                        await self.bot.db.eco_adjust(guild.id, row[0], wallet=bonus)
                        row[2] += bonus
                        boosted = True
                except Exception:
                    log.exception("Couldn't pay the prestige bonus of the weekly contest to %s", row[0])
        embed = self.winners_embed(week, summary, paid=True)
        if boosted:
            embed.set_footer(text="The prizes were added to the winners' wallets (prestige bonuses included).")
        try:
            await channel.send(embed=embed, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            log.info("Couldn't announce the weekly winners in server %s", guild.id)
            return False
        return True

    # ------------------------------------------------------------------ looks

    def winners_embed(self, week: int, summary: dict[str, list[list[int]]], paid: bool) -> discord.Embed:
        start = engine.week_start(week)
        embed = discord.Embed(title="🏆 Weekly winners", description=f"The contest for the week of <t:{start}:D> is over!", color=GOLD)
        for category in engine.CATEGORIES:
            rows = summary.get(category) or []
            if rows:
                lines = [f"{engine.medal(place)} <@{user}> — {engine.format_value(category, value)} · {coins(prize)}" for place, (user, value, prize) in enumerate(rows, start=1)]
            else:
                lines = [f"Nobody reached {engine.format_value(category, engine.MINIMUMS[category])}."]
            embed.add_field(name=engine.LABELS[category], value="\n".join(lines), inline=False)
        embed.set_footer(text="The prizes were added to the winners' wallets." if paid else "A new week has started!")
        return embed

    # ------------------------------------------------------------------ commands

    @weekly.command(name="top", description="See this week's chat and voice standings")
    async def weekly_top(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if await self.config(guild.id) is None:
            raise ModError("The weekly contest isn't on in this server. A moderator can start it with `/weekly setup`.")
        await self.flush()
        now = time.time()
        week = engine.week_number(now)
        embed = discord.Embed(title="📊 This week's standings", color=COLOR_INFO)
        embed.description = f"Ends <t:{engine.week_end(now)}:R>. The top {len(engine.PRIZES)} of each list win " + ", ".join(coins(p) for p in engine.PRIZES) + "."
        mine = await self.bot.db.weekly_get(guild.id, week, interaction.user.id)
        for category in engine.CATEGORIES:
            rows = await self.bot.db.weekly_top(guild.id, week, category, engine.SHOWN)
            if rows:
                lines = [f"{engine.medal(place)} <@{row['user_id']}> — {engine.format_value(category, row['value'])}" for place, row in enumerate(rows, start=1)]
            else:
                lines = ["Nobody yet. Be the first!"]
            lines.append(f"\nYou: **{engine.format_value(category, mine[category])}**" + ("" if engine.qualifies(category, mine[category]) else f" (you need {engine.format_value(category, engine.MINIMUMS[category])} to win a prize)"))
            embed.add_field(name=engine.LABELS[category], value="\n".join(lines), inline=False)
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_PINGS)

    @weekly.command(name="last", description="See who won last time")
    async def weekly_last(self, interaction: discord.Interaction) -> None:
        found = await self.bot.db.weekly_last(interaction.guild.id)
        if found is None:
            raise ModError("There are no winners yet. The first contest ends on Monday.")
        week, summary = found
        await interaction.response.send_message(embed=self.winners_embed(week, summary, paid=False), allowed_mentions=NO_PINGS)

    @weekly.command(name="setup", description="(Staff) Start the weekly contest and choose where the winners are announced")
    @app_commands.describe(channel="Where to announce the winners every Monday")
    @guarded_sub("manage_guild", bot_perms=())
    async def weekly_setup(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        guild = interaction.guild
        permissions = channel.permissions_for(guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
            raise ModError(f"I can't post embeds in {channel.mention}. Give me View Channel, Send Messages and Embed Links there, or pick another channel.")
        old = await self.bot.db.get_json(guild.id, WEEKLY_KEY) or {}
        current = engine.week_number(time.time())
        since = old.get("since_week", current) if old.get("enabled") else current
        await self.bot.db.set_json(guild.id, WEEKLY_KEY, {"enabled": True, "channel_id": channel.id, "since_week": since})
        self.forget(guild.id)
        prizes = ", ".join(coins(p) for p in engine.PRIZES)
        await interaction.response.send_message(
            f"✅ The weekly contest is on. Every Monday the three members with the most messages and the three with the most voice time win {prizes}, announced in {channel.mention}. "
            "Counting starts now. Members can check the standings with `/weekly top`.",
            ephemeral=True,
        )

    @weekly.command(name="off", description="(Staff) Stop the weekly contest")
    @guarded_sub("manage_guild", bot_perms=())
    async def weekly_off(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        old = await self.bot.db.get_json(guild.id, WEEKLY_KEY) or {}
        await self.bot.db.set_json(guild.id, WEEKLY_KEY, {**old, "enabled": False})
        self.forget(guild.id)
        await interaction.response.send_message("✅ The weekly contest is off. Nothing is counted any more. Turn it on again with `/weekly setup`.", ephemeral=True)

    @weekly.command(name="status", description="(Staff) Show the weekly contest settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def weekly_status(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        if config is None:
            text = "The weekly contest is **off**. Start it with `/weekly setup`."
        else:
            channel = interaction.guild.get_channel(config.get("channel_id") or 0)
            where = channel.mention if channel is not None else "⚠️ a channel that no longer exists (run `/weekly setup` again)"
            text = (
                f"The weekly contest is **on**. Winners are announced in {where} on Monday.\n"
                f"Prizes: {', '.join(coins(p) for p in engine.PRIZES)} for each list. To win you need at least "
                f"{engine.format_value('messages', engine.MINIMUMS['messages'])} or {engine.format_value('voice', engine.MINIMUMS['voice'])}."
            )
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Weekly(bot))
