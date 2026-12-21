from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import wordle_engine as engine
from ..economy_engine import coins
from ..utils import COLOR_INFO, COLOR_SUCCESS, COLOR_WARN, ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GREEN = 0x57F287
SHARE_SECONDS = 600  # how long the "Share my result" button stays


def _name(member: discord.abc.User) -> str:
    return discord.utils.escape_markdown(member.display_name)


class ShareView(discord.ui.View):
    """Shown under a finished game (only to the player). One press posts the pattern, without the letters, for everyone."""

    def __init__(self, user: discord.abc.User, text: str) -> None:
        super().__init__(timeout=SHARE_SECONDS)
        self.user, self.text = user, text

    @discord.ui.button(label="Share my result", emoji="📣", style=discord.ButtonStyle.primary)
    async def share(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This is someone else's game.", ephemeral=True)
            return
        channel = interaction.channel
        try:
            await channel.send(self.text, allowed_mentions=discord.AllowedMentions.none())
        except (discord.HTTPException, AttributeError):
            await interaction.response.send_message("I can't post in this channel, so I couldn't share it.", ephemeral=True)
            return
        button.disabled = True
        await interaction.response.edit_message(view=self)


class Wordle(commands.Cog):
    """One secret word a day for every server: six guesses, coins for solving it, and streaks."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._pruned_day = 0

    wordle = app_commands.Group(name="wordle", description="Guess the secret five-letter word of the day", guild_only=True)

    async def cog_load(self) -> None:
        await self._prune(engine.today(time.time()))

    async def _prune(self, day: int) -> None:
        if day == self._pruned_day:
            return
        self._pruned_day = day
        try:
            await self.bot.db.wordle_prune(day - 3)
        except Exception:
            log.exception("Couldn't clear old word games")

    async def answer(self, guild_id: int, day: int) -> str:
        salt = await self.bot.db.wordle_salt(guild_id, engine.new_salt())
        return engine.answer_for(salt, day)

    # ------------------------------------------------------------------ showing a game

    def _board(self, guesses: list[str], answer: str, *, title: str, color: int, note: str | None = None) -> discord.Embed:
        lines = engine.board_lines(guesses, answer)
        for _ in range(engine.MAX_GUESSES - len(guesses)):
            lines.append("`_ _ _ _ _`  ⬛⬛⬛⬛⬛")
        embed = discord.Embed(title=title, description="\n".join(lines), color=color)
        green, yellow, gray = engine.letter_summary(guesses, answer)
        embed.add_field(name="Letters", value=f"🟩 In the right place: {green or '–'}\n🟨 In the word: {yellow or '–'}\n⬛ Not in the word: {gray or '–'}", inline=False)
        if note:
            embed.add_field(name="​", value=note, inline=False)
        return embed

    # ------------------------------------------------------------------ commands

    @wordle.command(name="guess", description="Make a guess at today's five-letter word")
    @app_commands.describe(word="Your guess: a word with exactly 5 letters")
    async def wordle_guess(self, interaction: discord.Interaction, word: str) -> None:
        guild, user = interaction.guild, interaction.user
        day = engine.today(time.time())
        await self._prune(day)
        try:
            guess = engine.clean_guess(word)
        except engine.GuessError as error:
            raise ModError(str(error)) from None
        answer = await self.answer(guild.id, day)
        state = await self.bot.db.wordle_state(guild.id, user.id, day)
        if state and state["done"]:
            raise ModError("You've finished today's word already. A new one starts at midnight! (`/wordle status` shows your game.)")
        result = await self.bot.db.wordle_submit(
            guild.id,
            user.id,
            day,
            guess,
            solved=guess == answer,
            max_guesses=engine.MAX_GUESSES,
            prizes=engine.PRIZES,
            bonus_per_day=engine.STREAK_BONUS,
            bonus_cap=engine.STREAK_BONUS_CAP,
        )
        if result is None:
            raise ModError("You've finished today's word already. A new one starts at midnight!")
        if result["repeat"]:
            raise ModError(f"You already tried **{guess.upper()}** today. Pick a different word!")
        guesses = result["guesses"]
        title = f"🔤 Wordle #{engine.number(day)}"
        if not result["done"]:
            left = engine.MAX_GUESSES - len(guesses)
            embed = self._board(guesses, answer, title=title, color=COLOR_INFO, note=f"{left} guess{'es' if left != 1 else ''} left. Use `/wordle guess` again!")
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return
        share = engine.share_text(_name(user), day, guesses, answer, result["won"], result["streak"])
        if result["won"]:
            note = f"🎉 **Solved in {len(guesses)}/{engine.MAX_GUESSES}!** You win {coins(result['prize'])}"
            if result["bonus"]:
                note += f" + {coins(result['bonus'])} for a streak of **{result['streak']}** days"
            elif result["streak"] > 1:
                note += f" (streak: **{result['streak']}** days)"
            bonus = await self.bot.db.prestige_extra(guild.id, user.id, result["prize"] + result["bonus"])
            if bonus:  # paid on top, so the prize itself is still recorded as the plain number
                await self.bot.db.eco_adjust(guild.id, user.id, wallet=bonus)
                note += f" + ✨ {coins(bonus)} prestige bonus"
            embed = self._board(guesses, answer, title=title, color=GREEN, note=note + ". Come back tomorrow!")
        else:
            embed = self._board(
                guesses, answer, title=title, color=COLOR_WARN, note=f"😖 Out of guesses! The word was **{answer.upper()}**. Your streak starts over, but a new word comes tomorrow."
            )
        await interaction.response.send_message(embed=embed, view=ShareView(user, share), ephemeral=True)

    @wordle.command(name="status", description="See your game today and your Wordle record")
    async def wordle_status(self, interaction: discord.Interaction) -> None:
        guild, user = interaction.guild, interaction.user
        day = engine.today(time.time())
        answer = await self.answer(guild.id, day)
        state = await self.bot.db.wordle_state(guild.id, user.id, day)
        stats = await self.bot.db.wordle_stats_get(guild.id, user.id)
        title = f"🔤 Wordle #{engine.number(day)}"
        if state is None:
            embed = discord.Embed(title=title, description="You haven't started today's word. Use `/wordle guess` to make your first guess!", color=COLOR_INFO)
        elif state["done"]:
            note = "🎉 You solved it!" if state["won"] else f"😖 The word was **{answer.upper()}**."
            embed = self._board(state["guesses"], answer, title=title, color=GREEN if state["won"] else COLOR_WARN, note=note + " A new word starts at midnight.")
        else:
            left = engine.MAX_GUESSES - len(state["guesses"])
            embed = self._board(state["guesses"], answer, title=title, color=COLOR_INFO, note=f"{left} guess{'es' if left != 1 else ''} left.")
        streak = engine.live_streak(stats["streak"], stats["last_win_day"], day)
        average = f"{stats['total_guesses'] / stats['won']:.1f}" if stats["won"] else "–"
        embed.add_field(
            name="Your record",
            value=f"Played **{stats['played']}** · won **{stats['won']}**\nStreak **{streak}** 🔥 · best **{stats['best_streak']}**\nAverage guesses when you win: **{average}**",
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @wordle.command(name="top", description="See who has the best Wordle streaks")
    async def wordle_top(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        day = engine.today(time.time())
        rows = await self.bot.db.wordle_top(guild.id, day, 10)
        if not rows:
            embed = discord.Embed(title="🏆 Wordle streaks", description="Nobody has played yet. Be the first with `/wordle guess`!", color=COLOR_INFO)
        else:
            lines = []
            for place, row in enumerate(rows, start=1):
                member = guild.get_member(row["user_id"])
                who = _name(member) if member is not None else "Former member"
                lines.append(f"**{place}.** {who} — 🔥 {row['live']} (best {row['best_streak']}) · won {row['won']}")
            embed = discord.Embed(title="🏆 Wordle streaks", description="\n".join(lines), color=COLOR_SUCCESS)
        await interaction.response.send_message(embed=embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Wordle(bot))
