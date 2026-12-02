"""The streak of the question of the day: right answers to consecutive daily questions, with growing bonus coins and XP
after 5 days. The rules, the database and the whole answer flow."""

import unittest
from types import SimpleNamespace
from unittest import mock

import pytest

from modbot import trivia_engine as engine


class Rules(unittest.TestCase):
    def test_nothing_extra_up_to_five_days(self):
        for streak in range(0, 6):
            self.assertEqual(engine.streak_bonus(streak), (0, 0), streak)

    def test_every_day_after_five_pays_a_step_more(self):
        self.assertEqual(engine.streak_bonus(6), (50, 25))
        self.assertEqual(engine.streak_bonus(7), (100, 50))
        self.assertEqual(engine.streak_bonus(10), (250, 125))
        increasing = [engine.streak_bonus(n)[0] for n in range(6, 20)]
        self.assertEqual(increasing, sorted(set(increasing)))  # strictly more every day

    def test_the_bonus_stops_growing_at_the_cap(self):
        self.assertEqual(engine.streak_bonus(25), (1000, 500))
        self.assertEqual(engine.streak_bonus(26), (1000, 500))
        self.assertEqual(engine.streak_bonus(10_000), (1000, 500))

    def test_a_right_answer_after_the_previous_question_extends_the_streak(self):
        self.assertEqual(engine.streak_after(3, 100, 100, True), 4)

    def test_a_first_answer_or_a_gap_starts_at_one(self):
        self.assertEqual(engine.streak_after(0, 0, None, True), 1)
        self.assertEqual(engine.streak_after(0, 0, 100, True), 1)
        self.assertEqual(engine.streak_after(7, 98, 100, True), 1)  # a question was skipped in between
        self.assertEqual(engine.streak_after(0, 100, 100, True), 1)  # the last answer was wrong

    def test_a_wrong_answer_ends_it(self):
        self.assertEqual(engine.streak_after(9, 100, 100, False), 0)
        self.assertEqual(engine.streak_after(0, 0, None, False), 0)

    def test_a_day_without_a_question_does_not_break_a_streak(self):
        # the bot was off on day 101, so the question before day 102's is day 100's: answering it continues the streak
        self.assertEqual(engine.streak_after(4, 100, 100, True), 5)

    def test_what_is_shown_is_gone_once_a_question_was_missed(self):
        self.assertEqual(engine.streak_alive(6, 100, 100, 99), 6)  # answered the newest
        self.assertEqual(engine.streak_alive(6, 99, 100, 99), 6)  # answered the one before: can still answer the newest
        self.assertEqual(engine.streak_alive(6, 98, 100, 99), 0)  # skipped one
        self.assertEqual(engine.streak_alive(0, 100, 100, 99), 0)
        self.assertEqual(engine.streak_alive(5, 100, None, None), 0)  # no question at all
        self.assertEqual(engine.streak_alive(5, 90, 100, None), 0)

    def test_the_hint_says_what_the_next_answer_pays(self):
        self.assertIn("+50 coins and +25 XP", engine.next_reward_text(5))
        self.assertIn("**7**", engine.next_reward_text(6))
        self.assertIn("day 6", engine.next_reward_text(2))
        self.assertIn("1,000 coins", engine.next_reward_text(30))


discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402

G, U = 9, 5
CHANNEL = 70


class Streaks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()

    async def post(self, message_id, day, guild=G):
        await self.db.trivia_add(guild, CHANNEL, message_id, "q001", day, ["a", "b", "c", "d"])

    async def test_a_run_of_right_answers_counts_up(self):
        for number, day in enumerate(range(100, 108), start=1):
            await self.post(1000 + number, day)
            previous = await self.db.trivia_day_before(G, day)
            self.assertEqual(await self.db.trivia_streak_record(G, U, day, previous, True), (number - 1, number, number))

    async def test_a_wrong_answer_ends_it_and_the_best_is_kept(self):
        await self.post(1, 100)
        await self.post(2, 101)
        await self.post(3, 102)
        await self.db.trivia_streak_record(G, U, 100, None, True)
        await self.db.trivia_streak_record(G, U, 101, 100, True)
        self.assertEqual(await self.db.trivia_streak_record(G, U, 102, 101, False), (2, 0, 2))
        self.assertEqual(await self.db.trivia_streak_get(G, U), {"streak": 0, "best": 2, "last_day": 102})

    async def test_a_skipped_question_ends_it_even_before_the_next_answer(self):
        await self.db.trivia_streak_record(G, U, 100, None, True)
        await self.db.trivia_streak_record(G, U, 101, 100, True)
        # day 102 was skipped; the member answers day 103 (the question before it was day 102)
        self.assertEqual(await self.db.trivia_streak_record(G, U, 103, 102, True), (0, 1, 2))

    async def test_a_day_with_no_question_is_not_a_skipped_day(self):
        await self.db.trivia_streak_record(G, U, 100, None, True)
        # the bot posted nothing on day 101: day 102's previous question is day 100's
        self.assertEqual(await self.db.trivia_streak_record(G, U, 102, 100, True), (1, 2, 2))

    async def test_the_same_day_is_never_counted_twice(self):
        await self.db.trivia_streak_record(G, U, 100, None, True)
        self.assertEqual(await self.db.trivia_streak_record(G, U, 100, None, True), (1, 1, 1))
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 1)

    async def test_members_and_servers_have_their_own_streaks(self):
        await self.db.trivia_streak_record(G, U, 100, None, True)
        await self.db.trivia_streak_record(G, U, 101, 100, True)
        self.assertEqual(await self.db.trivia_streak_record(G, 6, 101, 100, True), (0, 1, 1))
        self.assertEqual(await self.db.trivia_streak_record(10, U, 101, 100, True), (0, 1, 1))
        self.assertIsNone(await self.db.trivia_streak_get(11, U))

    async def test_only_the_first_question_of_a_day_counts(self):
        await self.post(500, 100)
        await self.post(501, 100)  # an extra one posted by staff the same day
        await self.post(502, 100, guild=10)
        self.assertTrue(await self.db.trivia_is_first_of_day(500, G, 100))
        self.assertFalse(await self.db.trivia_is_first_of_day(501, G, 100))
        self.assertTrue(await self.db.trivia_is_first_of_day(502, 10, 100))

    async def test_the_day_before_and_the_latest_day(self):
        self.assertIsNone(await self.db.trivia_day_before(G, 100))
        self.assertIsNone(await self.db.trivia_latest_day(G))
        await self.post(1, 98)
        await self.post(2, 100)
        await self.post(3, 100)
        self.assertEqual(await self.db.trivia_day_before(G, 100), 98)
        self.assertEqual(await self.db.trivia_day_before(G, 99), 98)
        self.assertEqual(await self.db.trivia_day_before(G, 98), None)
        self.assertEqual(await self.db.trivia_latest_day(G), 100)
        self.assertIsNone(await self.db.trivia_latest_day(10))


def press(user_id=U, message_id=1, guild_id=G):
    response = SimpleNamespace(send_message=mock.AsyncMock(), edit_message=mock.AsyncMock(), is_done=lambda: False)
    return SimpleNamespace(
        message=SimpleNamespace(id=message_id), guild=SimpleNamespace(id=guild_id), user=SimpleNamespace(id=user_id),
        response=response, channel_id=CHANNEL,
    )


def said(interaction):
    return interaction.response.send_message.await_args.args[0]


class AnsweringTheDailyQuestion(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Trivia")
        self.db = self.bot.db
        self.question = engine.QUESTIONS[0]
        self.choices = [self.question.answer, *self.question.wrong]
        self.next_message = 1000
        patch = mock.patch.object(self.cog.bot, "get_guild", return_value=SimpleNamespace(get_member=lambda user_id: None))
        patch.start()
        self.addCleanup(patch.stop)

    async def asyncTearDown(self):
        await self.bot.close()

    async def post(self, day, *, guild=G):
        self.next_message += 1
        await self.db.trivia_add(guild, CHANNEL, self.next_message, self.question.key, day, self.choices)
        return self.next_message

    async def answer(self, message_id, *, right=True, user=U, guild=G):
        interaction = press(user, message_id, guild)
        await self.cog.answer_daily(interaction, 0 if right else 1)
        return interaction

    async def wallet(self, user=U):
        return (await self.db.eco_get(G, user)).wallet

    async def test_the_first_five_days_pay_only_the_prize_and_day_six_adds_a_bonus(self):
        total = 0
        for number, day in enumerate(range(200, 208), start=1):
            interaction = await self.answer(await self.post(day))
            extra = engine.streak_bonus(number)[0]
            total += engine.DAILY_PRIZE + extra
            self.assertEqual(await self.wallet(), total, number)
            text = said(interaction)
            self.assertIn(f"Streak: **{number}**", text)
            self.assertEqual("Streak bonus" in text, number > 5, text)

    async def test_the_bonus_xp_is_given_when_xp_is_on(self):
        await self.db.set_json(G, "xp", {"enabled": True, "multiplier": 1.0, "ignored": [], "roles": {}})
        for day in range(200, 207):
            interaction = await self.answer(await self.post(day))
        # day 6 pays 25 XP and day 7 pays 50 XP
        self.assertEqual((await self.db.xp_get(G, U)).xp, 75)
        self.assertIn("+50 XP", said(interaction))

    async def test_without_xp_the_coins_are_still_paid_and_the_reply_says_why(self):
        for day in range(200, 206):
            interaction = await self.answer(await self.post(day))
        self.assertEqual(await self.wallet(), 6 * engine.DAILY_PRIZE + 50)
        self.assertIsNone(await self.db.xp_get(G, U))
        self.assertIn("XP isn't switched on", said(interaction))
        self.assertNotIn("+25 XP", said(interaction).split("(No XP")[0])

    async def test_a_wrong_answer_ends_the_streak_and_says_so(self):
        for day in range(200, 203):
            await self.answer(await self.post(day))
        interaction = await self.answer(await self.post(203), right=False)
        self.assertIn("streak of **3** days is over", said(interaction))
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 0)
        interaction = await self.answer(await self.post(204))
        self.assertIn("Streak: **1**", said(interaction))

    async def test_a_skipped_question_starts_over(self):
        for day in range(200, 207):
            await self.answer(await self.post(day))
        await self.post(207)  # nobody answers this one
        interaction = await self.answer(await self.post(208))
        self.assertIn("Streak: **1**", said(interaction))
        self.assertNotIn("Streak bonus", said(interaction))

    async def test_a_day_the_bot_posted_nothing_does_not_cost_the_streak(self):
        for day in (200, 201, 202, 203, 204, 205):  # a 6-day streak
            await self.answer(await self.post(day))
        interaction = await self.answer(await self.post(207))  # nothing on day 206
        self.assertIn("Streak: **7**", said(interaction))
        self.assertIn("Streak bonus", said(interaction))

    async def test_an_extra_question_the_same_day_pays_the_prize_but_never_moves_the_streak(self):
        await self.answer(await self.post(200))
        before = await self.wallet()
        interaction = await self.answer(await self.post(200))  # staff posted another one
        self.assertEqual(await self.wallet(), before + engine.DAILY_PRIZE)
        self.assertNotIn("Streak", said(interaction))
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 1)
        extra_wrong = await self.answer(await self.post(200), right=False)
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 1)
        self.assertNotIn("streak", said(extra_wrong))

    async def test_one_answer_per_question_so_the_streak_cannot_be_pumped(self):
        from modbot.utils import ModError

        message = await self.post(200)
        await self.answer(message)
        with self.assertRaises(ModError):
            await self.answer(message)
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 1)
        self.assertEqual(await self.wallet(), engine.DAILY_PRIZE)

    async def test_the_prize_set_by_staff_is_what_the_streak_bonus_is_added_to(self):
        await self.db.set_json(G, "trivia", {"prize": 400})
        for day in range(200, 206):
            await self.answer(await self.post(day))
        self.assertEqual(await self.wallet(), 6 * 400 + 50)

    async def test_two_members_keep_separate_streaks(self):
        for day in range(200, 203):
            message = await self.post(day)
            await self.answer(message)
            await self.answer(message, right=(day != 202), user=6)
        self.assertEqual((await self.db.trivia_streak_get(G, U))["streak"], 3)
        self.assertEqual((await self.db.trivia_streak_get(G, 6))["streak"], 0)

    async def test_the_quick_game_has_no_streak(self):
        self.assertFalse(hasattr(engine, "PLAY_STREAK"))
        self.assertIsNone(await self.db.trivia_streak_get(G, U))

    # ------------------------------------------------------------------ /trivia streak

    def command(self):
        return next(c for c in self.bot.tree.get_command("trivia").walk_commands() if c.name == "streak")

    async def test_the_streak_command_shows_the_streak_and_what_is_next(self):
        for day in range(200, 207):
            await self.answer(await self.post(day))
        await self.post(207)  # the newest question is open and not answered yet
        interaction = press()
        await self.command().callback(self.cog, interaction)
        text = said(interaction)
        self.assertIn("**7** days in a row", text)
        self.assertIn("**8**", text)  # what answering today would make it
        self.assertIn("+150 coins and +75 XP", text)
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])

    async def test_the_streak_command_says_it_is_over_after_a_skipped_question(self):
        for day in range(200, 207):
            await self.answer(await self.post(day))
        await self.post(207)
        await self.post(208)
        interaction = press()
        await self.command().callback(self.cog, interaction)
        text = said(interaction)
        self.assertIn("**0** days", text)
        self.assertIn("best: **7**", text)

    async def test_the_streak_command_for_someone_who_never_played(self):
        from modbot.utils import ModError

        with self.assertRaises(ModError):
            await self.command().callback(self.cog, press(user_id=99))

    async def test_the_new_command_is_open_to_everyone(self):
        self.assertFalse(self.command().checks)
        self.assertIsNone(self.bot.tree.get_command("trivia").default_permissions)


if __name__ == "__main__":
    unittest.main()
