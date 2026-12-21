"""The weekly lottery, and the daily interest on coins in the bank. Both are part of the economy; staff settings are under /economy."""

from __future__ import annotations

import logging
import random
import time
from datetime import date
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import economy_engine as engine
from ..economy_engine import ECO_KEY, INTEREST_KEY, LOTTERY_KEY, coins
from ..utils import COLOR_INFO, COLOR_SUCCESS, ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F


class Lottery(commands.Cog):
    """Tickets cost coins; every Sunday evening one of them wins everything that was paid in."""

    lottery = app_commands.Group(name="lottery", description="The weekly lottery: buy tickets, win the pot", guild_only=True)

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.SystemRandom()

    async def cog_load(self) -> None:
        self.clock.start()

    async def cog_unload(self) -> None:
        self.clock.cancel()

    # ------------------------------------------------------------------ settings

    async def settings(self, guild_id: int) -> dict:
        stored = await self.bot.db.get_json(guild_id, LOTTERY_KEY) or {}
        return {"on": bool(stored.get("on", True)), "price": int(stored.get("price") or engine.LOTTERY_PRICE),
                "next_draw": int(stored.get("next_draw") or 0)}

    async def save_settings(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_json(guild_id, LOTTERY_KEY, config)

    async def configure(self, guild_id: int, on: bool, price: int | None = None) -> int:
        """Switch the lottery on or off and set the ticket price. Switching off refunds tickets; returns how many people got money back."""
        config = await self.settings(guild_id)
        config["on"] = on
        if price is not None:
            config["price"] = price
        await self.save_settings(guild_id, config)
        return 0 if on else await self.bot.db.lottery_refund(guild_id)

    async def interest_settings(self, guild_id: int) -> tuple[int, int]:
        """(percent a day, most one member gets in a day). 0 percent means interest is off."""
        stored = await self.bot.db.get_json(guild_id, INTEREST_KEY) or {}
        percent = stored.get("percent", engine.INTEREST_PERCENT)
        return int(percent), int(stored.get("cap") or engine.INTEREST_CAP)

    async def set_interest(self, guild_id: int, percent: int, cap: int | None = None) -> tuple[int, int]:
        stored = dict(await self.bot.db.get_json(guild_id, INTEREST_KEY) or {})
        stored["percent"] = max(0, min(engine.INTEREST_MAX_PERCENT, percent))
        if cap is not None:
            stored["cap"] = cap
        await self.bot.db.set_json(guild_id, INTEREST_KEY, stored)
        return await self.interest_settings(guild_id)

    # ------------------------------------------------------------------ members

    async def _open(self, guild_id: int) -> dict:
        """The settings, with a draw date in them; refuses when the lottery is off."""
        config = await self.settings(guild_id)
        if not config["on"]:
            raise ModError("The lottery is switched off in this server.")
        if not config["next_draw"]:
            config["next_draw"] = engine.next_draw(time.time())
            await self.save_settings(guild_id, config)
        return config

    async def _info_embed(self, guild_id: int, user_id: int, config: dict) -> discord.Embed:
        entries = dict(await self.bot.db.lottery_entries(guild_id))
        pot = await self.bot.db.lottery_pot(guild_id)
        mine, total = entries.get(user_id, 0), sum(entries.values())
        lines = [
            f"💰 Pot: **{coins(pot)}** ({total:,} ticket{'s' if total != 1 else ''}, {len(entries)} player{'s' if len(entries) != 1 else ''})",
            f"🎟️ One ticket: {coins(config['price'])} · at most {engine.LOTTERY_MOST_TICKETS} each",
            f"⏰ Draw: <t:{config['next_draw']}:F> (<t:{config['next_draw']}:R>)",
        ]
        if mine:
            lines.append(f"You hold **{mine}** ticket{'s' if mine != 1 else ''}: a {mine / total:.0%} chance to win.")
        else:
            lines.append("You have no tickets yet. Get some with `/lottery buy`.")
        if len(entries) < engine.LOTTERY_MIN_PLAYERS:
            lines.append(f"-# It takes {engine.LOTTERY_MIN_PLAYERS} players; otherwise the tickets carry over to the next week.")
        return discord.Embed(title="🎟️ Weekly lottery", description="\n".join(lines), color=GOLD)

    @lottery.command(name="buy", description="Buy tickets for this week's draw")
    @app_commands.describe(tickets="How many tickets (more tickets, better chance)")
    async def lottery_buy(
        self, interaction: discord.Interaction, tickets: app_commands.Range[int, 1, engine.LOTTERY_MOST_TICKETS] = 1
    ) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        config = await self._open(guild_id)
        await self.bot.db.eco_get(guild_id, user_id)
        held = await self.bot.db.lottery_buy(guild_id, user_id, tickets, tickets * config["price"], engine.LOTTERY_MOST_TICKETS)
        if held == "full":
            raise ModError(f"That would be more than {engine.LOTTERY_MOST_TICKETS} tickets, the most one person can hold.")
        if held == "poor":
            raise ModError(f"{tickets} ticket{'s' if tickets != 1 else ''} cost {coins(tickets * config['price'])}, "
                           "more than you have in your wallet.")
        embed = await self._info_embed(guild_id, user_id, config)
        embed.title = f"🎟️ You bought {tickets} ticket{'s' if tickets != 1 else ''}!"
        extra = {}
        ready = self.bot.get_cog("ReadyPings")
        if ready is not None:
            view = await ready.button_for(guild_id, user_id, "lottery")
            if view is not None:
                extra["view"] = view
        await interaction.response.send_message(embed=embed, **extra)

    @lottery.command(name="info", description="The pot, your tickets and when the draw is")
    async def lottery_info(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild.id
        config = await self._open(guild_id)
        await interaction.response.send_message(embed=await self._info_embed(guild_id, interaction.user.id, config))

    # ------------------------------------------------------------------ the draw and the interest

    @tasks.loop(minutes=5)
    async def clock(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.draw_if_due(guild)
                await self.pay_interest_if_due(guild.id)
            except Exception:
                log.exception("Couldn't run the lottery or the interest in server %s", guild.id)

    @clock.before_loop
    async def _before_clock(self) -> None:
        await self.bot.wait_until_ready()

    async def draw_if_due(self, guild: discord.Guild, now: float | None = None) -> int | None:
        """Draw when the time has come. Returns the winner's id, or None when nothing was drawn."""
        now = time.time() if now is None else now
        config = await self.settings(guild.id)
        if not config["on"] or not config["next_draw"] or now < config["next_draw"]:
            return None
        config["next_draw"] = engine.next_draw(now)
        await self.save_settings(guild.id, config)  # first, so a problem below can't make it draw again and again
        entries = await self.bot.db.lottery_entries(guild.id)
        if len(entries) < engine.LOTTERY_MIN_PLAYERS:
            return None
        present = [(user, tickets) for user, tickets in entries if guild.get_member(user) is not None]
        if not present:
            return None
        winner = engine.pick_winner(present, self.rng)
        held, total = dict(entries)[winner], sum(tickets for _, tickets in entries)
        prize = await self.bot.db.lottery_pay_out(guild.id, winner)
        if not prize:
            return None
        await self._announce(guild, winner, prize, held, total)
        await self._tell_players(guild, winner, prize, entries)
        return winner

    async def _announce(self, guild: discord.Guild, winner: int, prize: int, held: int, total: int) -> None:
        eco = await self.bot.db.get_json(guild.id, ECO_KEY) or {}
        channel = guild.get_channel(eco.get("channel_id") or 0)
        if channel is None:
            return
        embed = discord.Embed(
            title="🎟️ The lottery has been drawn!",
            description=f"<@{winner}> wins **{coins(prize)}** with {held} of the {total:,} tickets. 🎉\n"
                        "A new week has started: `/lottery buy`.",
            color=COLOR_SUCCESS,
        )
        try:
            await channel.send(content=f"<@{winner}>", embed=embed,
                               allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=winner)]))
        except discord.HTTPException:
            log.warning("Couldn't announce the lottery winner in server %s", guild.id)

    async def _tell_players(self, guild: discord.Guild, winner: int, prize: int, entries: list[tuple[int, int]]) -> None:
        """A private result for the players who asked for one in /notifications."""
        ready = self.bot.get_cog("ReadyPings")
        if ready is None:
            return
        played = {user for user, _ in entries}
        for user_id in await self.bot.db.ready_wanting(guild.id, "lottery"):
            member = guild.get_member(user_id)
            if user_id not in played or member is None:
                continue
            line = (f"🎉 **You won the lottery: {coins(prize)}!**" if user_id == winner
                    else f"🎟️ The lottery was drawn: somebody else won {coins(prize)} this time.")
            await ready.deliver(member, guild, [line])

    async def pay_interest_if_due(self, guild_id: int, now: float | None = None) -> int:
        """Once a day, add interest to the bank balances. Returns how many accounts got some."""
        today = date.fromtimestamp(time.time() if now is None else now).isoformat()
        stored = dict(await self.bot.db.get_json(guild_id, INTEREST_KEY) or {})
        if stored.get("day") == today:
            return 0
        first = "day" not in stored
        stored["day"] = today
        await self.bot.db.set_json(guild_id, INTEREST_KEY, stored)  # first: never pay the same day twice
        percent, cap = await self.interest_settings(guild_id)
        if first or percent <= 0:
            return 0
        return await self.bot.db.interest_pay(guild_id, percent, cap)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Lottery(bot))
