from __future__ import annotations

import logging
import random
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import trivia_engine as engine
from ..economy_engine import coins
from ..events import quest_progress
from ..utils import COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, ModError, format_duration, guarded_sub, require_postable
from ..zone import TRIVIA, configure_channel

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

TRIVIA_KEY = "trivia"
ANSWER_ID = "modbot:trivia:answer:"  # + the number of the answer, 0 to 3
PLAY_TIMEOUT = 60


async def _say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


def _buttons(view: discord.ui.View, callback_for, choices: list[str] | None) -> None:
    for index in range(len(engine.LETTERS)):
        button = discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label=engine.button_label(index, choices[index]) if choices else engine.LETTERS[index],
            custom_id=f"{ANSWER_ID}{index}",
            row=index // 2,
        )
        button.callback = callback_for(index)
        view.add_item(button)


class DailyView(discord.ui.View):
    """The four answer buttons under the question of the day (one copy of the four buttons serves every question)."""

    def __init__(self, cog: "Trivia", choices: list[str] | None = None) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        _buttons(self, self._callback, choices)

    def _callback(self, index: int):
        async def answer(interaction: discord.Interaction) -> None:
            try:
                await self.cog.answer_daily(interaction, index)
            except ModError as error:
                await _say(interaction, str(error))

        return answer


class PlayView(discord.ui.View):
    """A private question for one member (it is lost if the bot restarts, which is fine for a quick game)."""

    def __init__(self, cog: "Trivia", owner_id: int, question: engine.Question, choices: list[str]) -> None:
        super().__init__(timeout=PLAY_TIMEOUT)
        self.cog, self.owner_id, self.question, self.choices = cog, owner_id, question, choices
        self.answered = False
        _buttons(self, self._callback, choices)

    def _callback(self, index: int):
        async def answer(interaction: discord.Interaction) -> None:
            try:
                await self.cog.answer_play(interaction, self, index)
            except ModError as error:
                await _say(interaction, str(error))

        return answer


def question_embed(question: engine.Question, choices: list[str], *, title: str, footer: str) -> discord.Embed:
    lines = [f"**{engine.LETTERS[index]}.** {choice}" for index, choice in enumerate(choices)]
    embed = discord.Embed(title=title, description=f"**{question.text}**\n\n" + "\n".join(lines), color=COLOR_INFO)
    embed.add_field(name="Category", value=engine.CATEGORIES[question.category], inline=True)
    embed.set_footer(text=footer)
    return embed


class Trivia(commands.Cog):
    """A new trivia question every day with coin prizes (and streak bonuses), and quick questions any time with /trivia play."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()

    async def cog_load(self) -> None:
        self.bot.add_view(DailyView(self))
        self.daily.start()

    async def cog_unload(self) -> None:
        self.daily.cancel()

    # ------------------------------------------------------------------ setup

    async def config(self, guild_id: int) -> dict:
        return await self.bot.db.get_json(guild_id, TRIVIA_KEY) or {}

    async def configure(
        self, guild: discord.Guild, channel: discord.TextChannel | None = None, *, hour: int | None = None, prize: int | None = None
    ):
        """Create (or reuse) the trivia channel. Returns (channel, created, problems)."""
        channel, created, problems, config = await configure_channel(
            self.bot, guild, TRIVIA, TRIVIA_KEY, channel=channel, defaults={"hour": engine.DEFAULT_HOUR, "prize": engine.DAILY_PRIZE}
        )
        changed = False
        for name, value in (("hour", hour), ("prize", prize)):
            if value is not None and config.get(name) != value:
                config[name], changed = value, True
        if changed:
            await self.bot.db.set_json(guild.id, TRIVIA_KEY, config)
        return channel, created, problems

    # ------------------------------------------------------------------ the question of the day

    @tasks.loop(minutes=5)
    async def daily(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.post_daily(guild)
            except Exception:
                log.exception("Couldn't post the trivia question in guild %s", guild.id)

    @daily.before_loop
    async def _before_daily(self) -> None:
        await self.bot.wait_until_ready()

    async def post_daily(self, guild: discord.Guild, now: float | None = None, *, force: bool = False) -> discord.Message | None:
        """Post today's question if it is time (or `force`). The question from before is closed and answered first."""
        now = time.time() if now is None else now
        config = await self.config(guild.id)
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            return None
        day = engine.day_number(now)
        if not force:
            hour = datetime.fromtimestamp(now, tz=timezone.utc).hour
            if config.get("last_day") == day or hour < config.get("hour", engine.DEFAULT_HOUR):
                return None
        question = engine.question_for_day(guild.id, day)
        if force and config.get("last_day") == day:  # an extra one on a day that has its question already: a different one
            question = self.rng.choice([other for other in engine.QUESTIONS if other.key != question.key])
        choices = engine.daily_choices(question, guild.id, day)
        prize = config.get("prize", engine.DAILY_PRIZE)
        embed = question_embed(
            question, choices, title="🧠 Question of the day",
            footer=(
                f"One try each · {prize:,} coins for the right answer · the answer is shown with the next question · "
                f"right answers {engine.STREAK_FREE_DAYS + 1}+ days in a row earn bonus coins and XP"
            ),
        )
        try:
            require_postable(channel)
            message = await channel.send(embed=embed, view=DailyView(self, choices))
        except (ModError, discord.HTTPException):
            log.info("Couldn't post the trivia question in channel %s", channel.id)
            return None
        await self.reveal(guild, config)
        await self.bot.db.trivia_add(guild.id, channel.id, message.id, question.key, day, choices)
        config["message_id"], config["last_day"] = message.id, day
        await self.bot.db.set_json(guild.id, TRIVIA_KEY, config)
        await self.bot.db.trivia_prune(day - engine.KEEP_DAYS)
        return message

    async def reveal(self, guild: discord.Guild, config: dict) -> None:
        """Close the last question of the day: lock the buttons and show the answer and how many got it right."""
        message_id = config.get("message_id")
        if not message_id:
            return
        post = await self.bot.db.trivia_get(message_id)
        if post is None or not await self.bot.db.trivia_close(message_id):
            return
        question = engine.QUESTIONS_BY_KEY.get(post["question"])
        channel = guild.get_channel(post["channel_id"])
        if question is None or channel is None:
            return
        total, right = await self.bot.db.trivia_totals(message_id)
        embed = discord.Embed(
            title="🧠 Question of the day — answered",
            description=f"**{question.text}**\n\n✅ **{question.answer}**\n\n{right} of {total} answered correctly.",
            color=COLOR_NEUTRAL,
        )
        embed.add_field(name="Category", value=engine.CATEGORIES[question.category], inline=True)
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(embed=embed, view=None)
        except discord.HTTPException:
            log.info("Couldn't show the answer to trivia question %s", message_id)

    async def answer_daily(self, interaction: discord.Interaction, index: int) -> None:
        if interaction.message is None or interaction.guild is None:
            raise ModError("Trivia only works inside a server.")
        post = await self.bot.db.trivia_get(interaction.message.id)
        question = engine.QUESTIONS_BY_KEY.get(post["question"]) if post else None
        if post is None or question is None or post["guild_id"] != interaction.guild.id:
            raise ModError("I don't know this question any more.")
        if post["closed"]:
            raise ModError(f"This question is closed. The answer was **{question.answer}**.")
        correct = engine.is_correct(question, post["choices"], index)
        if not await self.bot.db.trivia_answer(post["message_id"], interaction.user.id, index, correct):
            raise ModError("You already answered this one. Come back for the next question!")
        guild_id, user_id = interaction.guild.id, interaction.user.id
        # The streak counts right answers to the first question of each day (an extra question staff post doesn't).
        before = streak = 0
        counts = await self.bot.db.trivia_is_first_of_day(post["message_id"], guild_id, post["day"])
        if counts:
            previous = await self.bot.db.trivia_day_before(guild_id, post["day"])
            before, streak, _ = await self.bot.db.trivia_streak_record(guild_id, user_id, post["day"], previous, correct)
        if not correct:
            text = "❌ Not this time. The answer is shown when the next question comes."
            if before > 0:
                text += f"\n💔 Your streak of **{before}** day{'s' if before != 1 else ''} is over. Start a new one with the next question!"
            await interaction.response.send_message(text, ephemeral=True)
            return
        prize = (await self.config(guild_id)).get("prize", engine.DAILY_PRIZE)
        extra_coins, extra_xp = engine.streak_bonus(streak) if counts else (0, 0)
        prestige_bonus = await self.bot.db.prestige_extra(guild_id, user_id, prize + extra_coins)  # +10% coins for every prestige
        await self.bot.db.eco_adjust(guild_id, user_id, wallet=prize + extra_coins + prestige_bonus)
        got_xp = False
        if extra_xp:
            xp = self.bot.get_cog("XP")
            try:
                got_xp = xp is not None and await xp.award_xp(guild_id, user_id, extra_xp)
            except Exception:
                log.exception("Couldn't give the trivia streak XP to %s in guild %s", user_id, guild_id)
        text = self._correct_text(prize, streak, extra_coins, extra_xp, got_xp, counts)
        if prestige_bonus:
            text += f"\n✨ Prestige bonus: +{coins(prestige_bonus)}"
        await interaction.response.send_message(text, ephemeral=True)
        quest_progress(self.bot, guild_id, user_id, "trivia", channel_id=interaction.channel_id)

    @staticmethod
    def _correct_text(prize: int, streak: int, extra_coins: int, extra_xp: int, got_xp: bool, counts: bool) -> str:
        text = f"✅ **Correct!** You win {coins(prize)}."
        if not counts:
            return text
        text += f"\n🔥 Streak: **{streak}** day{'s' if streak != 1 else ''} in a row."
        if extra_coins or extra_xp:
            text += f" **Streak bonus: +{coins(extra_coins)}" + (f" and +{extra_xp:,} XP" if got_xp else "") + "!**"
            if extra_xp and not got_xp:
                text += " (No XP this time: XP isn't switched on in this server.)"
        else:
            left = engine.STREAK_FREE_DAYS + 1 - streak
            text += f" {left} more day{'s' if left != 1 else ''} until streak bonuses start."
        return text

    # ------------------------------------------------------------------ quick questions

    trivia = app_commands.Group(name="trivia", description="Trivia questions with coin prizes", guild_only=True)

    @trivia.command(name="play", description="Answer a quick trivia question for coins")
    async def trivia_play(self, interaction: discord.Interaction) -> None:
        left = await self.bot.db.claim_cooldown(interaction.guild.id, interaction.user.id, "trivia", int(time.time()), engine.PLAY_COOLDOWN)
        if left:
            raise ModError(f"⏳ Catch your breath! You can play again <t:{int(time.time()) + left}:R> ({format_duration(left)}).")
        question = engine.random_question(self.rng)
        choices = engine.choices_for(question, self.rng)
        embed = question_embed(
            question, choices, title="🧠 Trivia", footer=f"{PLAY_TIMEOUT} seconds · {engine.PLAY_PRIZE} coins for the right answer"
        )
        await interaction.response.send_message(embed=embed, view=PlayView(self, interaction.user.id, question, choices), ephemeral=True)

    async def answer_play(self, interaction: discord.Interaction, view: PlayView, index: int) -> None:
        if interaction.user.id != view.owner_id:
            raise ModError("This question is for someone else. Use `/trivia play` to get your own.")
        if view.answered:
            raise ModError("You already answered this one.")
        view.answered = True
        question, correct = view.question, engine.is_correct(view.question, view.choices, index)
        if correct:
            bonus = await self.bot.db.prestige_extra(interaction.guild.id, interaction.user.id, engine.PLAY_PRIZE)
            await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=engine.PLAY_PRIZE + bonus)
            text = f"✅ **Correct!** You win {coins(engine.PLAY_PRIZE + bonus)}." + (" (✨ prestige bonus included)" if bonus else "")
        else:
            text = f"❌ Not quite. The answer was **{question.answer}**."
        embed = discord.Embed(title="🧠 Trivia", description=f"**{question.text}**\n\n{text}", color=COLOR_SUCCESS if correct else COLOR_WARN)
        view.stop()
        await interaction.response.edit_message(embed=embed, view=None)
        if correct:
            quest_progress(self.bot, interaction.guild.id, interaction.user.id, "trivia", channel_id=interaction.channel_id)

    @trivia.command(name="streak", description="See your streak of right answers to the question of the day")
    async def trivia_streak(self, interaction: discord.Interaction) -> None:
        guild_id = interaction.guild.id
        saved = await self.bot.db.trivia_streak_get(guild_id, interaction.user.id)
        if saved is None:
            raise ModError("You haven't answered a question of the day yet. Answer one in the trivia channel to start a streak!")
        latest = await self.bot.db.trivia_latest_day(guild_id)
        before_latest = await self.bot.db.trivia_day_before(guild_id, latest) if latest is not None else None
        streak = engine.streak_alive(saved["streak"], saved["last_day"], latest, before_latest)
        lines = [f"🔥 Your streak: **{streak}** day{'s' if streak != 1 else ''} in a row (best: **{max(saved['best'], streak)}**)."]
        if streak and latest is not None and saved["last_day"] == latest:
            lines.append("You already answered the newest question. Come back for the next one to keep it going!")
        else:
            lines.append(engine.next_reward_text(streak))
        lines.append(
            f"Streak bonuses start after {engine.STREAK_FREE_DAYS} days: every extra day pays {engine.STREAK_COINS_STEP} more coins and "
            f"{engine.STREAK_XP_STEP} more XP, up to {engine.STREAK_COINS_CAP:,} coins and {engine.STREAK_XP_CAP:,} XP a day. "
            "A wrong answer or a skipped question ends the streak."
        )
        await interaction.response.send_message("\n".join(line for line in lines if line), ephemeral=True)

    # ------------------------------------------------------------------ staff

    @trivia.command(name="setup", description="Create the trivia channel for the question of the day")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        channel="An existing channel to use (empty = make a new one)",
        hour="The hour (UTC, 0 to 23) the question appears. Default 15, which is 9 or 10 in the morning in Chicago",
        prize="Coins for a right answer (default 250)",
    )
    async def trivia_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        hour: app_commands.Range[int, 0, 23] | None = None,
        prize: app_commands.Range[int, 1, engine.MAX_PRIZE] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild, channel, hour=hour, prize=prize)
        config = await self.config(interaction.guild.id)
        lines = [
            f"✅ The question of the day goes to {channel.mention}" + (" (new channel)." if created else "."),
            f"It appears at {config['hour']:02d}:00 UTC · prize {coins(config['prize'])}. Post one right now with `/trivia post`.",
        ]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @trivia.command(name="post", description="Post a question of the day right now")
    @guarded_sub("manage_guild", bot_perms=())
    async def trivia_post(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        if not config.get("channel_id"):
            raise ModError("Trivia isn't set up. Use `/trivia setup` first.")
        await interaction.response.defer(ephemeral=True)
        message = await self.post_daily(interaction.guild, force=True)
        await interaction.followup.send(
            f"✅ Posted: {message.jump_url}" if message is not None else "⚠️ I couldn't post it. Check that I can write in the trivia channel.",
            ephemeral=True,
        )

    @trivia.command(name="off", description="Stop the question of the day")
    @guarded_sub("manage_guild", bot_perms=())
    async def trivia_off(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        await self.reveal(interaction.guild, config)
        await self.bot.db.set_json(interaction.guild.id, TRIVIA_KEY, {})
        await interaction.response.send_message("✅ The question of the day is off. `/trivia play` still works.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Trivia(bot))
