from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import heist_engine as engine
from ..economy_engine import AmountError, coins, parse_amount
from ..events import quest_progress
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F
NO_PINGS = discord.AllowedMentions.none()


def _name(member: discord.abc.User) -> str:
    return discord.utils.escape_markdown(member.display_name)


class Session:
    """A heist that is being planned. The fees are already held in the database (see Database.heist_open)."""

    def __init__(self, cog: "Heists", heist_id: int, organizer: discord.Member, fee: int, channel_id: int, ends_at: int) -> None:
        self.cog, self.heist_id, self.organizer, self.fee, self.channel_id, self.ends_at = cog, heist_id, organizer, fee, channel_id, ends_at
        self.crew: list[discord.Member] = [organizer]
        self.message: discord.Message | None = None
        self.finished = False
        self.lock = asyncio.Lock()  # joining and finishing never overlap, so the crew we count is the crew that was charged
        self.timer: asyncio.Task | None = None
        self.view = JoinView(self)

    def embed(self) -> discord.Embed:
        size = max(len(self.crew), engine.MIN_CREW)
        chance, _ = engine.odds(size)
        embed = discord.Embed(title="🏦 Bank heist!", color=GOLD)
        embed.description = (
            f"**{_name(self.organizer)}** is putting a crew together!\n"
            f"Everyone puts in **{coins(self.fee)}**. If the job works, each member gets **{coins(engine.payout(self.fee, size))}**; "
            f"if not, the fee is lost. With {size} in the crew it's a **{chance}%** chance.\n"
            f"Press **Join** within the next minute. It starts <t:{self.ends_at}:R> (you need at least {engine.MIN_CREW} people, up to {engine.MAX_CREW})."
        )
        embed.add_field(name=f"Crew ({len(self.crew)}/{engine.MAX_CREW})", value="\n".join(f"• {_name(member)}" for member in self.crew), inline=False)
        embed.set_footer(text="A bigger crew is safer but pays a little less. See /casino heist odds")
        return embed

    async def finish(self, why: str = "time") -> None:
        """Run the job (or call it off) and pay out. Safe to call more than once: only the first call does anything."""
        if self.finished:
            return
        self.finished = True
        self.view.stop()
        if self.timer is not None and self.timer is not asyncio.current_task():
            self.timer.cancel()
        self.cog.sessions.pop(self.heist_id, None)
        async with self.lock:  # waits for a join that is half done, so that member is counted
            if why == "cancel" or len(self.crew) < engine.MIN_CREW:
                await self._call_off(why)
                return
            crew = list(self.crew)
            success = engine.succeeds(self.cog.rng, len(crew))
            each = engine.payout(self.fee, len(crew))
            done = None
            try:
                done = await self.cog.bot.db.heist_resolve(self.heist_id, success, each)
            except Exception:
                log.exception("Couldn't settle heist %s", self.heist_id)
        bonuses: dict[int, int] = {}  # prestige: +10% on what the job earned, per prestige (the fee they get back isn't boosted)
        if done is not None and success:
            for member in crew:
                try:
                    bonus = await self.cog.bot.db.prestige_extra(member.guild.id, member.id, max(0, each - self.fee))
                    if bonus:
                        await self.cog.bot.db.eco_adjust(member.guild.id, member.id, wallet=bonus)
                        bonuses[member.id] = bonus
                except Exception:
                    log.exception("Couldn't pay the prestige bonus of heist %s to %s", self.heist_id, member.id)
        crew_text = "\n".join(f"• {_name(member)}" for member in crew)
        if done is None:
            embed = discord.Embed(title="🏦 Bank heist", description="⚠️ I couldn't settle this heist just now. Please tell a moderator.", color=COLOR_DANGER)
        elif success:
            embed = discord.Embed(
                title="🏦 The heist worked! 🎉",
                description=f"{self.cog.rng.choice(engine.WIN_LINES)}\nEach member gets **{coins(each)}** (their fee of {coins(self.fee)} included).",
                color=COLOR_SUCCESS,
            )
        else:
            embed = discord.Embed(
                title="🚨 The heist failed!",
                description=f"{self.cog.rng.choice(engine.LOSE_LINES)}\nEach member loses their fee of **{coins(self.fee)}**.",
                color=COLOR_DANGER,
            )
        embed.add_field(name=f"Crew of {len(crew)}", value=crew_text, inline=False)
        if bonuses:
            embed.add_field(name="✨ Prestige bonus", value="\n".join(f"• {_name(m)}: +{coins(bonuses[m.id])}" for m in crew if m.id in bonuses)[:1000], inline=False)
        await self._show(embed)
        if done is not None:
            for member in crew:
                quest_progress(self.cog.bot, member.guild.id, member.id, "casino", channel_id=self.channel_id)
                if success:
                    quest_progress(self.cog.bot, member.guild.id, member.id, "heist_win", channel_id=self.channel_id)  # (for the profile badges)

    async def _call_off(self, why: str) -> None:
        try:
            await self.cog.bot.db.heist_cancel(self.heist_id)
        except Exception:
            log.exception("Couldn't give back the fees of heist %s", self.heist_id)
        if why == "cancel":
            text = f"↩️ **{_name(self.organizer)}** called the heist off. Everyone got their fee back."
        else:
            text = f"😴 Only {len(self.crew)} turned up and a heist needs at least {engine.MIN_CREW}. The job is off and everyone got their fee back."
        await self._show(discord.Embed(title="🏦 Bank heist", description=text, color=COLOR_NEUTRAL))

    async def _show(self, embed: discord.Embed) -> None:
        """Put the final embed on the heist message (or, if that message is gone, post it in the channel)."""
        if self.message is not None:
            try:
                await self.message.edit(content=None, embed=embed, view=None, allowed_mentions=NO_PINGS)
                return
            except discord.HTTPException:
                pass
        channel = self.cog.bot.get_channel(self.channel_id)
        if channel is not None:
            try:
                await channel.send(embed=embed, allowed_mentions=NO_PINGS)
            except discord.HTTPException:
                log.warning("Couldn't show the result of heist %s", self.heist_id)

    async def wait(self) -> None:
        await asyncio.sleep(max(0, self.ends_at - int(time.time())))
        await self.finish()


class JoinView(discord.ui.View):
    def __init__(self, session: Session) -> None:
        super().__init__(timeout=engine.JOIN_SECONDS * 5)  # (the real clock is the session's own timer; this only cleans up)
        self.session = session

    @discord.ui.button(label="Join the crew", emoji="🕶️", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        session = self.session
        async with session.lock:
            if session.finished:
                await interaction.response.send_message("That heist is over.", ephemeral=True)
                return
            result = await session.cog.bot.db.heist_join(session.heist_id, interaction.user.id, engine.MAX_CREW)
            status = result["status"]
            if status == "ok":
                session.crew.append(interaction.user)
                await interaction.response.edit_message(embed=session.embed(), view=self)
                return
        if status == "gone":
            await interaction.response.send_message("That heist is over.", ephemeral=True)
        elif status == "already":
            await interaction.response.send_message("You're already in the crew!", ephemeral=True)
        elif status == "full":
            await interaction.response.send_message("The crew is full.", ephemeral=True)
        else:
            await interaction.response.send_message(f"You need {coins(result['fee'])} in your wallet to join.", ephemeral=True)

    @discord.ui.button(label="Go now", emoji="🚀", style=discord.ButtonStyle.primary)
    async def go(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        session = self.session
        if interaction.user.id != session.organizer.id:
            await interaction.response.send_message("Only the organizer can start the job early.", ephemeral=True)
        elif len(session.crew) < engine.MIN_CREW:
            await interaction.response.send_message(f"You need at least {engine.MIN_CREW} in the crew first.", ephemeral=True)
        else:
            await interaction.response.defer()
            await session.finish("go")

    @discord.ui.button(label="Call it off", emoji="↩️", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        session = self.session
        if interaction.user.id != session.organizer.id:
            await interaction.response.send_message("Only the organizer can call the heist off.", ephemeral=True)
            return
        await interaction.response.defer()
        await session.finish("cancel")


class Heists(commands.Cog):
    """Plan a bank job with other members: everybody puts in the same fee and the dice decide for the whole crew."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.sessions: dict[int, Session] = {}
        self.rng = random.Random()

    heist = app_commands.Group(name="heist", description="Team up for a bank heist", guild_only=True)

    async def cog_load(self) -> None:
        """A restart ends every heist that was being planned: all the fees go back before anything else happens."""
        try:
            called_off = await self.bot.db.heist_refund_all()
        except Exception:
            log.exception("Couldn't give back the fees of the heists that were planned")
            return
        if called_off:
            log.info("Gave back the fees of %d heist(s) that a restart ended", len(called_off))
            asyncio.ensure_future(self._tidy_when_ready(called_off))

    async def _tidy_when_ready(self, rows: list[dict]) -> None:
        try:
            await self.bot.wait_until_ready()
            await self.tidy_stale(rows)
        except Exception:
            log.exception("Couldn't tidy up the old heist messages")

    async def tidy_stale(self, rows: list[dict]) -> None:
        for row in rows:
            channel = self.bot.get_channel(row["channel_id"])
            if channel is None or not row["message_id"]:
                continue
            embed = discord.Embed(description="🔄 The bot restarted, so this heist was called off. Everyone got their fee back.", color=COLOR_NEUTRAL)
            try:
                await channel.get_partial_message(row["message_id"]).edit(content=None, embed=embed, view=None)
            except discord.HTTPException:
                pass

    async def cog_unload(self) -> None:
        sessions = list(self.sessions.values())
        for session in sessions:
            session.finished = True
            session.view.stop()
            if session.timer is not None:
                session.timer.cancel()
        self.sessions.clear()
        try:
            await self.bot.db.heist_refund_all()
        except Exception:
            log.exception("Couldn't give back the heist fees while closing")
        for session in sessions:
            await session._show(discord.Embed(description="🔄 The bot is restarting, so this heist was called off. Everyone got their fee back.", color=COLOR_NEUTRAL))

    @heist.command(name="start", description="Plan a heist. Others join, then the job is done")
    @app_commands.describe(fee="What each member puts in (e.g. 500, 1k, half)")
    async def heist_start(self, interaction: discord.Interaction, fee: str) -> None:
        guild, user = interaction.guild, interaction.user
        account = await self.bot.db.eco_get(guild.id, user.id)
        try:
            amount = parse_amount(fee, account.wallet, minimum=engine.MIN_FEE, maximum=engine.MAX_FEE)
        except AmountError as error:
            raise ModError(str(error)) from None
        now = int(time.time())
        result = await self.bot.db.heist_open(guild.id, interaction.channel_id, user.id, amount, now)
        if result["status"] == "busy":
            raise ModError("A heist is already being planned in this server. Join it, or wait until it's over!")
        if result["status"] != "ok":
            raise ModError(f"You need {coins(amount)} in your wallet to pay the fee.")
        session = Session(self, result["id"], user, amount, interaction.channel_id, now + engine.JOIN_SECONDS)
        self.sessions[session.heist_id] = session
        try:
            await interaction.response.send_message(embed=session.embed(), view=session.view, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            # Nobody can see the heist, so don't keep anybody's fee
            self.sessions.pop(session.heist_id, None)
            session.finished = True
            await self.bot.db.heist_cancel(session.heist_id)
            raise
        session.timer = asyncio.ensure_future(session.wait())  # (started first: the job must run even if the next lines fail)
        try:
            session.message = await interaction.original_response()
            await self.bot.db.heist_set_message(session.heist_id, session.message.id)
        except discord.HTTPException:
            log.warning("Couldn't look up the message of heist %s", session.heist_id)

    @heist.command(name="odds", description="See the chances for each crew size")
    async def heist_odds(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(title="🏦 Heist odds", description="\n".join(engine.odds_lines()), color=COLOR_INFO)
        embed.set_footer(text=f"Everyone puts in the same fee ({engine.MIN_FEE:,} to {engine.MAX_FEE:,} coins). If it works you get that share back, if not you lose the fee.")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Heists(bot))
