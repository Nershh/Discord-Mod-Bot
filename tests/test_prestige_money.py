"""Prestige in the places that pay out: +10% coins for every prestige on what the bot pays for things you do (never on gambling,
robbing, duels or coins other members give you), the heist boost on profit only, and the profile."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from modbot import prestige_engine as p
from modbot import quest_engine, shop_engine, trivia_engine, wordle_engine, xp_engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

import test_prestige as base  # noqa: E402

G, USER, OTHER, THIRD = base.G, base.USER, base.OTHER, 33
DAY = 20_500


class MoneyCase(base.CogCase):
    async def wallet(self, user):
        return (await self.bot.db.eco_get(G, user)).wallet

    def make_member(self, user_id):
        member = base.FakeMember(user_id, self.guild)
        self.members[user_id] = member
        return member

    def interaction(self, user_id=USER):
        user = self.members.get(user_id) or self.make_member(user_id)
        return SimpleNamespace(
            guild=self.guild, user=user, channel_id=50, channel=self.channel,
            response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(), is_done=lambda: False),
            followup=SimpleNamespace(send=AsyncMock()))


# --------------------------------------------------------------------------- quests


class QuestTests(MoneyCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Quests")
        self.quest = quest_engine.quests_for(G, DAY)[0]

    async def xp_off(self):
        await self.xp.save_config(G, {**self.config, "enabled": False})  # (XP can also pay coins for the levels it reaches)

    async def test_a_finished_quest_pays_its_plain_coins_without_prestige(self):
        await self.xp_off()
        await self.cog._finish(G, USER, self.quest, DAY, 50)
        self.assertEqual(await self.wallet(USER), self.quest.coins)
        self.assertNotIn("prestige", self.channel.send.await_args.kwargs["embed"].description)

    async def test_with_prestige_the_coins_and_the_xp_are_boosted(self):
        await self.bot.db.prestige_set(G, USER, 2)
        await self.cog._finish(G, USER, self.quest, DAY, 50)
        xp = (await self.bot.db.xp_get(G, USER)).xp
        self.assertEqual(xp, p.boosted(self.quest.xp, 2))
        level_coins = sum(amount for _, amount in xp_engine.rewards_between(0, xp_engine.level_for_xp(xp)))
        self.assertEqual(await self.wallet(USER), p.boosted(self.quest.coins, 2) + level_coins)
        text = self.channel.send.await_args.kwargs["embed"].description
        self.assertIn("prestige bonus included", text)
        self.assertIn(f"+{p.boosted(self.quest.xp, 2)} XP", text)

    async def test_the_all_done_bonus_is_boosted_too(self):
        await self.xp_off()
        await self.bot.db.prestige_set(G, USER, 1)
        for quest in quest_engine.quests_for(G, DAY):
            await self.bot.db.quest_add(G, USER, DAY, quest.key, quest.target, quest.target)
        await self.cog._finish(G, USER, self.quest, DAY, 50)
        want = p.boosted(self.quest.coins, 1) + p.boosted(quest_engine.streak_bonus(1), 1)
        self.assertEqual(await self.wallet(USER), want)

    async def test_the_xp_of_a_quest_gives_nothing_when_xp_is_off(self):
        await self.xp.save_config(G, {**self.config, "enabled": False})
        await self.bot.db.prestige_set(G, USER, 2)
        self.assertEqual(await self.cog._give_xp(G, USER, 50), 0)
        self.assertIsNone(await self.bot.db.xp_get(G, USER))


# --------------------------------------------------------------------------- selling what you found


class SellTests(MoneyCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Shop")
        self.loot = next(iter(shop_engine.LOOT_BY_KEY.values()))

    async def sell(self, user):
        await self.bot.db.inv_add(G, user, self.loot.key, 3)
        interaction = self.interaction(user)
        await self.cog.sell.callback(self.cog, interaction, "all", "all")
        return interaction.response.send_message.await_args.kwargs["embed"]

    async def test_selling_pays_the_plain_price_without_prestige(self):
        embed = await self.sell(USER)
        self.assertEqual(await self.wallet(USER), self.loot.value * 3)
        self.assertNotIn("Prestige", embed.description)

    async def test_selling_pays_ten_percent_more_per_prestige(self):
        await self.bot.db.prestige_set(G, USER, 3)
        embed = await self.sell(USER)
        plain = self.loot.value * 3
        self.assertEqual(await self.wallet(USER), p.boosted(plain, 3))
        self.assertIn("Prestige bonus: +", embed.description)
        self.assertIn(f"{p.boosted(plain, 3):,}", embed.description)


# --------------------------------------------------------------------------- the boss


class BossTests(MoneyCase):
    async def test_every_winner_gets_their_own_bonus_and_is_marked(self):
        cog = self.bot.get_cog("Bosses")
        await self.bot.db.prestige_set(G, USER, 2)
        await self.bot.db.prestige_set(G, OTHER, 1)
        total, boosted = await cog._with_prestige(G, {USER: 1000, OTHER: 500, THIRD: 300})
        self.assertEqual(total, {USER: 1200, OTHER: 550, THIRD: 300})
        self.assertEqual(boosted, {USER, OTHER})
        self.assertEqual([await self.wallet(u) for u in (USER, OTHER, THIRD)], [200, 50, 0])  # the plain prize was paid by the boss itself
        self.assertEqual(await cog._with_prestige(G, {}), ({}, set()))

    async def test_the_list_marks_who_got_a_bonus(self):
        cog = self.bot.get_cog("Bosses")
        lines = cog._paid_lines({USER: 1200, OTHER: 300}, boosted={USER})
        self.assertTrue(lines[0].endswith("✨"))
        self.assertFalse(lines[1].endswith("✨"))


# --------------------------------------------------------------------------- the heist


class HeistTests(MoneyCase):
    FEE = 1000

    async def run_heist(self, success):
        from modbot.cogs import heist

        cog = self.bot.get_cog("Heists")
        crew = [self.make_member(user) for user in (USER, OTHER, THIRD)]
        for member in crew:
            await self.bot.db.eco_adjust(G, member.id, wallet=5000)
        opened = await self.bot.db.heist_open(G, 50, USER, self.FEE, int(time.time()))
        self.assertEqual(opened["status"], "ok")
        for member in crew[1:]:
            self.assertEqual((await self.bot.db.heist_join(opened["id"], member.id, 10))["status"], "ok")
        session = heist.Session(cog, opened["id"], crew[0], self.FEE, 50, int(time.time()) + 60)
        session.crew = list(crew)
        session._show = AsyncMock()
        with patch.object(heist.engine, "succeeds", return_value=success), patch.object(heist, "quest_progress"):
            await session.finish()
        return session._show.await_args.args[0]

    async def test_a_good_job_pays_the_boost_on_the_profit_and_not_on_the_fee(self):
        await self.bot.db.prestige_set(G, USER, 2)
        embed = await self.run_heist(True)
        from modbot import heist_engine

        each = heist_engine.payout(self.FEE, 3)
        self.assertGreater(each, self.FEE)
        self.assertEqual(await self.wallet(USER), 5000 - self.FEE + each + p.extra(each - self.FEE, 2))
        self.assertEqual(await self.wallet(OTHER), 5000 - self.FEE + each)  # no prestige, no boost
        self.assertEqual(await self.wallet(THIRD), 5000 - self.FEE + each)
        bonus = next(field for field in embed.fields if "Prestige" in field.name)
        self.assertIn(f"{p.extra(each - self.FEE, 2):,}", bonus.value)

    async def test_a_failed_job_pays_no_bonus_and_the_fee_is_gone(self):
        await self.bot.db.prestige_set(G, USER, 5)
        embed = await self.run_heist(False)
        self.assertEqual(await self.wallet(USER), 5000 - self.FEE)
        self.assertFalse([field for field in embed.fields if "Prestige" in field.name])


# --------------------------------------------------------------------------- the weekly contest


class WeeklyTests(MoneyCase):
    async def test_winners_get_the_boost_on_top_and_it_is_announced(self):
        cog = self.bot.get_cog("Weekly")
        await self.bot.db.prestige_set(G, USER, 2)
        won = {"messages": [(USER, 50, 5000), (OTHER, 40, 3000)], "voice": []}
        with patch.object(self.bot.db, "weekly_settle", new=AsyncMock(return_value=won)):
            self.assertTrue(await cog.settle(self.guild, 2900, {"channel_id": 50}))
        self.assertEqual([await self.wallet(u) for u in (USER, OTHER)], [1000, 0])  # (the plain prizes come from weekly_settle itself)
        embed = self.channel.send.await_args.kwargs["embed"]
        text = embed.fields[0].value
        self.assertIn("6,000", text)
        self.assertIn("3,000", text)
        self.assertIn("prestige bonuses included", embed.footer.text)

    async def test_without_any_prestige_the_footer_is_the_old_one(self):
        cog = self.bot.get_cog("Weekly")
        with patch.object(self.bot.db, "weekly_settle", new=AsyncMock(return_value={"messages": [(USER, 50, 5000)], "voice": []})):
            await cog.settle(self.guild, 2900, {"channel_id": 50})
        self.assertNotIn("prestige", self.channel.send.await_args.kwargs["embed"].footer.text)
        self.assertEqual(await self.wallet(USER), 0)


# --------------------------------------------------------------------------- trivia and wordle


class TriviaTests(MoneyCase):
    async def play(self, user):
        cog = self.bot.get_cog("Trivia")
        question = trivia_engine.QUESTIONS[0]
        choices = [question.answer, "wrong one", "wrong two", "wrong three"]
        view = SimpleNamespace(owner_id=user, answered=False, question=question, choices=choices, stop=lambda: None)
        interaction = self.interaction(user)
        with patch("modbot.cogs.trivia.quest_progress"):
            await cog.answer_play(interaction, view, 0)
        return interaction.response.edit_message.await_args.kwargs["embed"]

    async def test_a_right_answer_pays_the_plain_prize_without_prestige(self):
        embed = await self.play(USER)
        self.assertEqual(await self.wallet(USER), trivia_engine.PLAY_PRIZE)
        self.assertNotIn("prestige", embed.description)

    async def test_a_right_answer_pays_the_boosted_prize_with_prestige(self):
        await self.bot.db.prestige_set(G, USER, 2)
        embed = await self.play(USER)
        self.assertEqual(await self.wallet(USER), p.boosted(trivia_engine.PLAY_PRIZE, 2))
        self.assertIn("prestige bonus included", embed.description)

    async def test_a_wrong_answer_pays_nothing_even_with_prestige(self):
        await self.bot.db.prestige_set(G, USER, 2)
        cog = self.bot.get_cog("Trivia")
        question = trivia_engine.QUESTIONS[0]
        view = SimpleNamespace(owner_id=USER, answered=False, question=question, choices=[question.answer, "no"], stop=lambda: None)
        with patch("modbot.cogs.trivia.quest_progress"):
            await cog.answer_play(self.interaction(USER), view, 1)
        self.assertEqual(await self.wallet(USER), 0)


class WordleTests(MoneyCase):
    async def solve(self, user):
        cog = self.bot.get_cog("Wordle")
        answer = await cog.answer(G, wordle_engine.today(time.time()))
        interaction = self.interaction(user)
        with patch("modbot.cogs.wordle.quest_progress", create=True):
            await cog.wordle_guess.callback(cog, interaction, answer)
        return interaction.response.send_message.await_args.kwargs["embed"]

    async def test_solving_pays_the_boost_on_top_of_the_prize(self):
        await self.solve(OTHER)
        plain = await self.wallet(OTHER)
        self.assertGreater(plain, 0)
        await self.bot.db.prestige_set(G, USER, 3)
        embed = await self.solve(USER)
        self.assertEqual(await self.wallet(USER), p.boosted(plain, 3))
        self.assertIn("prestige bonus", embed.fields[-1].value)

    async def test_solving_without_prestige_has_no_bonus_line(self):
        embed = await self.solve(USER)
        self.assertNotIn("prestige", embed.fields[-1].value)


# --------------------------------------------------------------------------- the profile


class ProfileTests(MoneyCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Profile")

    async def test_a_prestiged_member_counts_as_level_100_for_badges(self):
        await self.bot.db.xp_set(G, USER, 500, 3)
        self.assertEqual((await self.cog.stats(G, USER))["level"], xp_engine.level_for_xp(500))
        self.assertLess(xp_engine.level_for_xp(500), 100)
        await self.bot.db.prestige_set(G, USER, 1)
        numbers = await self.cog.stats(G, USER)
        self.assertEqual((numbers["level"], numbers["prestige"]), (100, 1))

    async def test_the_card_of_a_level_100_member_shows_the_climb_to_prestige(self):
        top = xp_engine.total_xp_for_level(100)
        member = self.make_member(USER)
        numbers = {"xp": top + 10_775, "coins": 5, "messages": 7, "daily_streak": 1, "prestige": 0}
        data = self.cog.card_data(member, numbers, {}, 1, "")
        self.assertEqual((data.level, data.xp_into, data.xp_needed, data.fraction), (100, 10_775, 21_550, 0.5))

    async def test_the_card_and_the_text_profile_show_the_prestige(self):
        member = self.make_member(USER)
        numbers = {"xp": 1200, "coins": 5, "messages": 7, "daily_streak": 1, "prestige": 2}
        data = self.cog.card_data(member, numbers, {}, 3, "")
        self.assertEqual(data.prestige, 2)
        text = self.cog.text_embed(member, data, {})
        self.assertIn("prestige 2", text.fields[0].value)
        plain = self.cog.text_embed(member, self.cog.card_data(member, {**numbers, "prestige": 0}, {}, 3, ""), {})
        self.assertNotIn("prestige", plain.fields[0].value)
