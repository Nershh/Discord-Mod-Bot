"""Prestige: going past level 100 starts the level again and gives +10% XP and +10% coins for every prestige.

The maths first, then the database (a lap can never pay twice), then the cogs that use it (the level-up flow, /rank, /leaderboard, /daily, /work)."""

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modbot import economy_engine
from modbot import prestige_engine as p
from modbot import xp_engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402
from modbot.utils import ModError  # noqa: E402

G, USER, OTHER = 1000, 11, 22
LAP = p.CYCLE_XP


# --------------------------------------------------------------------------- the maths


class EngineTests(unittest.TestCase):
    def test_the_climb_is_one_more_level_on_the_same_curve(self):
        self.assertEqual(p.PRESTIGE_XP, 50 + 15 * 100 + 2 * 100 * 100)
        self.assertEqual(p.PRESTIGE_XP, 21_550)
        self.assertEqual(p.CYCLE_XP, xp_engine.total_xp_for_level(100) + 21_550)
        self.assertEqual(p.CYCLE_XP, 757_500)

    def test_ten_percent_for_every_prestige_added_together(self):
        self.assertEqual([p.bonus_percent(n) for n in (0, 1, 2, 3, 10)], [0, 10, 20, 30, 100])
        self.assertEqual(p.bonus_percent(-4), 0)

    def test_extra_is_rounded_to_the_nearest_coin_and_never_negative(self):
        self.assertEqual(p.extra(100, 1), 10)
        self.assertEqual(p.extra(100, 3), 30)
        self.assertEqual(p.extra(15, 1), 2)  # 1.5 rounds up
        self.assertEqual(p.extra(14, 1), 1)  # 1.4 rounds down
        self.assertEqual(p.extra(4, 1), 0)
        self.assertEqual(p.extra(5, 1), 1)  # 0.5 rounds up
        self.assertEqual(p.extra(0, 5), 0)
        self.assertEqual(p.extra(-50, 5), 0)  # a loss is never boosted into a gain
        self.assertEqual(p.extra(100, 0), 0)
        self.assertEqual(p.extra(100, -1), 0)

    def test_boosted_is_the_amount_plus_the_extra(self):
        self.assertEqual(p.boosted(1000, 0), 1000)
        self.assertEqual(p.boosted(1000, 1), 1100)
        self.assertEqual(p.boosted(1000, 3), 1300)
        self.assertEqual(p.boosted(-20, 3), -20)

    def test_a_lap_of_xp_is_one_prestige_and_the_rest_is_kept(self):
        self.assertEqual(p.cycles(0), (0, 0))
        self.assertEqual(p.cycles(LAP - 1), (0, LAP - 1))
        self.assertEqual(p.cycles(LAP), (1, 0))
        self.assertEqual(p.cycles(LAP + 123), (1, 123))
        self.assertEqual(p.cycles(2 * LAP + 5), (2, 5))
        self.assertEqual(p.cycles(-9), (0, 0))

    def test_a_huge_gift_of_xp_can_only_prestige_so_many_times_at_once(self):
        times, remaining = p.cycles(10**12)
        self.assertEqual(times, p.MAX_AT_ONCE)
        self.assertEqual(remaining, 10**12 - p.MAX_AT_ONCE * LAP)

    def test_progress_toward_the_next_prestige_starts_at_level_100(self):
        top = xp_engine.total_xp_for_level(100)
        self.assertEqual(p.toward_prestige(0), (0, 21_550, 0.0))
        self.assertEqual(p.toward_prestige(top - 1)[0], 0)
        self.assertEqual(p.toward_prestige(top)[0], 0)
        self.assertEqual(p.toward_prestige(top + 10_775), (10_775, 21_550, 0.5))
        self.assertEqual(p.toward_prestige(LAP)[2], 1.0)
        self.assertEqual(p.toward_prestige(LAP * 5)[2], 1.0)  # never past the end of the bar

    def test_prestige_keeps_the_perks_of_level_100(self):
        self.assertEqual(p.effective_level(1, 1), 100)
        self.assertEqual(p.effective_level(37, 4), 100)
        self.assertEqual(p.effective_level(37, 0), 37)
        self.assertEqual(p.effective_level(100, 0), 100)

    def test_the_label(self):
        self.assertEqual(p.label(3), "✨ Prestige 3")


# --------------------------------------------------------------------------- the database


class DbCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()

    async def give_xp(self, user, xp, guild=G):
        await self.db.xp_set(guild, user, xp, 0)


class PrestigeDatabaseTests(DbCase):
    async def test_nobody_starts_with_prestige(self):
        self.assertEqual(await self.db.prestige_get(G, USER), 0)
        self.assertEqual(await self.db.prestige_extra(G, USER, 100), 0)

    async def test_not_a_full_lap_means_no_prestige_and_nothing_changes(self):
        await self.give_xp(USER, LAP - 1)
        self.assertIsNone(await self.db.prestige_claim(G, USER, 5))
        self.assertEqual((await self.db.xp_get(G, USER)).xp, LAP - 1)
        self.assertEqual(await self.db.prestige_get(G, USER), 0)

    async def test_someone_with_no_xp_record_cannot_prestige(self):
        self.assertIsNone(await self.db.prestige_claim(G, 404, 5))
        self.assertEqual(await self.db.prestige_get(G, 404), 0)

    async def test_a_full_lap_gives_one_prestige_and_keeps_the_leftover_xp(self):
        await self.give_xp(USER, LAP + 250)
        self.assertEqual(await self.db.prestige_claim(G, USER, 777), (1, 1, 250))
        self.assertEqual((await self.db.xp_get(G, USER)).xp, 250)
        self.assertEqual(await self.db.prestige_get(G, USER), 1)

    async def test_the_same_lap_cannot_be_claimed_twice(self):
        await self.give_xp(USER, LAP)
        self.assertEqual(await self.db.prestige_claim(G, USER, 1), (1, 1, 0))
        self.assertIsNone(await self.db.prestige_claim(G, USER, 2))
        self.assertEqual(await self.db.prestige_get(G, USER), 1)

    async def test_two_claims_at_the_same_moment_only_pay_once(self):
        await self.give_xp(USER, LAP + 1)
        results = await asyncio.gather(*(self.db.prestige_claim(G, USER, 1) for _ in range(8)))
        self.assertEqual([r for r in results if r is not None], [(1, 1, 1)])
        self.assertEqual(await self.db.prestige_get(G, USER), 1)

    async def test_several_laps_at_once_count_every_one(self):
        await self.give_xp(USER, 3 * LAP + 99)
        self.assertEqual(await self.db.prestige_claim(G, USER, 1), (3, 3, 99))
        await self.give_xp(USER, LAP)
        self.assertEqual(await self.db.prestige_claim(G, USER, 2), (1, 4, 0))
        self.assertEqual(await self.db.prestige_get(G, USER), 4)

    async def test_prestige_belongs_to_one_member_in_one_server(self):
        await self.give_xp(USER, LAP)
        await self.db.prestige_claim(G, USER, 1)
        self.assertEqual(await self.db.prestige_get(G, OTHER), 0)
        self.assertEqual(await self.db.prestige_get(2000, USER), 0)

    async def test_the_extra_follows_the_prestige_count(self):
        await self.db.prestige_set(G, USER, 3)
        self.assertEqual(await self.db.prestige_extra(G, USER, 100), 30)
        self.assertEqual(await self.db.prestige_extra(G, USER, 0), 0)
        self.assertEqual(await self.db.prestige_extra(G, USER, -100), 0)
        await self.db.prestige_set(G, USER, 0)
        self.assertEqual(await self.db.prestige_extra(G, USER, 100), 0)

    async def test_resetting_xp_never_takes_prestige_away(self):
        await self.give_xp(USER, LAP)
        await self.db.prestige_claim(G, USER, 1)
        await self.db.xp_reset(G, USER)
        self.assertEqual(await self.db.prestige_get(G, USER), 1)

    async def test_level_rewards_are_still_paid_only_once_across_laps(self):
        await self.give_xp(USER, 0)
        self.assertEqual(await self.db.claim_level_rewards(G, USER, 100, lambda old, new: 5000), (0, 5000))  # the first climb pays
        await self.give_xp(USER, LAP)
        await self.db.prestige_claim(G, USER, 1)
        self.assertIsNone(await self.db.claim_level_rewards(G, USER, 100, lambda old, new: 5000))
        self.assertIsNone(await self.db.claim_level_rewards(G, USER, 40, lambda old, new: 5000))

    async def test_a_prestige_survives_a_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "bot.db")
        first = Database(path)
        await first.connect()
        await first.prestige_set(G, USER, 2, 99)
        await first.close()
        second = Database(path)
        await second.connect()
        try:
            self.assertEqual(await second.prestige_get(G, USER), 2)
        finally:
            await second.close()


class LeaderboardTests(DbCase):
    async def test_more_prestige_ranks_above_more_xp(self):
        await self.give_xp(1, 700_000)  # no prestige, lots of XP
        await self.give_xp(2, 50)  # one prestige, hardly any XP
        await self.db.prestige_set(G, 2, 1)
        await self.give_xp(3, 9000)
        await self.db.prestige_set(G, 3, 1)
        top = await self.db.xp_top(G, 10)
        self.assertEqual([(m.user_id, m.prestige) for m in top], [(3, 1), (2, 1), (1, 0)])
        self.assertEqual([await self.db.xp_rank(G, u) for u in (3, 2, 1)], [1, 2, 3])

    async def test_ties_go_by_xp_then_by_member_number(self):
        for user in (5, 4, 6):
            await self.give_xp(user, 100)
        self.assertEqual([m.user_id for m in await self.db.xp_top(G, 10)], [4, 5, 6])

    async def test_a_prestiged_member_with_no_xp_left_still_counts(self):
        await self.give_xp(1, 10)
        await self.give_xp(2, 0)
        await self.db.prestige_set(G, 2, 2)
        self.assertEqual(await self.db.xp_count(G), 2)
        self.assertEqual([m.user_id for m in await self.db.xp_top(G, 10)], [2, 1])
        self.assertEqual(await self.db.xp_rank(G, 2), 1)

    async def test_members_without_any_xp_are_not_listed_or_ranked(self):
        await self.give_xp(1, 0)
        self.assertEqual(await self.db.xp_top(G, 10), [])
        self.assertEqual(await self.db.xp_count(G), 0)
        self.assertIsNone(await self.db.xp_rank(G, 1))
        self.assertIsNone(await self.db.xp_rank(G, 404))

    async def test_paging_keeps_the_order(self):
        for user in range(1, 8):
            await self.give_xp(user, 1000 - user)
        await self.db.prestige_set(G, 7, 1)
        first, second = await self.db.xp_top(G, 3), await self.db.xp_top(G, 3, 3)
        self.assertEqual([m.user_id for m in first + second], [7, 1, 2, 3, 4, 5])

    async def test_other_servers_do_not_mix_in(self):
        await self.give_xp(1, 10)
        await self.give_xp(2, 10, guild=2000)
        await self.db.prestige_set(2000, 2, 5)
        self.assertEqual([m.user_id for m in await self.db.xp_top(G, 10)], [1])
        self.assertEqual(await self.db.xp_rank(G, 1), 1)


# --------------------------------------------------------------------------- the cogs


class FakeMember:
    def __init__(self, user_id, guild):
        self.id, self.guild, self.bot = user_id, guild, False
        self.mention, self.display_name = f"<@{user_id}>", f"member{user_id}"
        self.display_avatar = SimpleNamespace(url="https://cdn.example/a.png")
        self.roles = []
        self.add_roles = AsyncMock(side_effect=self._add)
        self.remove_roles = AsyncMock(side_effect=self._remove)

    async def _add(self, *roles, reason=None):
        self.roles.extend(r for r in roles if r not in self.roles)

    async def _remove(self, *roles, reason=None):
        self.roles = [r for r in self.roles if r not in roles]


class FakeRole:
    def __init__(self, role_id, position):
        self.id, self.position, self.managed, self.mention = role_id, position, False, f"<@&{role_id}>"

    def __ge__(self, other):
        return self.position >= other.position

    def is_default(self):
        return False


class CogCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.channel = SimpleNamespace(id=50, send=AsyncMock())
        self.roles = {tier.level: FakeRole(900 + tier.level, 2) for tier in xp_engine.LEVEL_TIERS}
        self.guild = SimpleNamespace(
            id=G, name="Test", me=SimpleNamespace(top_role=FakeRole(1, 50)),
            get_channel=lambda cid: self.channel if cid == 50 else None,
            get_role=lambda rid: next((r for r in self.roles.values() if r.id == rid), None), get_member=lambda uid: self.members.get(uid))
        self.member = FakeMember(USER, self.guild)
        self.members = {USER: self.member}
        self.bot.get_guild = lambda gid: self.guild if gid == G else None
        self.xp = self.bot.get_cog("XP")
        self.config = {"enabled": True, "multiplier": 1.0, "ignored": [], "roles": {}, "channel_id": 50}
        await self.xp.save_config(G, self.config)

    async def asyncTearDown(self):
        await self.bot.close()

    def posted(self):
        return [call.kwargs["embed"] for call in self.channel.send.await_args_list]


class LevelUpFlowTests(CogCase):
    async def gain(self, before, amount):
        await self.bot.db.xp_set(G, USER, before, 0)
        before_xp, after_xp = await self.bot.db.xp_add(G, USER, amount)
        await self.xp._after_gain(self.member, before_xp, after_xp, self.config, None)

    async def test_reaching_level_100_announces_the_climb_but_does_not_prestige_yet(self):
        top = xp_engine.total_xp_for_level(100)
        await self.gain(top - 10, 10)
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 0)
        embed = self.posted()[-1]
        self.assertIn("MAX LEVEL", embed.title)
        self.assertIn("21,550", embed.description)
        self.assertIn("prestige", embed.description)

    async def test_a_full_lap_prestiges_resets_the_level_and_says_so(self):
        await self.gain(LAP - 20, 20 + 40)
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 1)
        self.assertEqual((await self.bot.db.xp_get(G, USER)).xp, 40)
        embeds = self.posted()
        self.assertEqual(len(embeds), 1)  # one message, not "MAX LEVEL" and then "PRESTIGE"
        self.assertIn("PRESTIGE", embeds[0].title)
        self.assertIn("Prestige 1", embeds[0].description)
        self.assertIn("+10% XP", embeds[0].description)
        self.assertIn("+10% coins", embeds[0].description)

    async def test_the_coins_of_the_levels_on_the_way_are_paid_once(self):
        await self.gain(0, LAP)  # a staff gift: straight from nothing to a whole lap
        self.assertEqual([embed.title for embed in self.posted()], ["✨ PRESTIGE!"])  # one message, not a level-up and then a prestige
        wallet = (await self.bot.db.eco_get(G, USER)).wallet
        self.assertEqual(wallet, sum(amount for _, amount in xp_engine.rewards_between(0, 100)))
        self.assertGreater(wallet, 0)
        await self.gain(0, LAP)  # the second lap: from level 0 up to 100 again
        self.assertEqual((await self.bot.db.eco_get(G, USER)).wallet, wallet)  # the coins of those levels were paid already
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 2)

    async def test_the_second_prestige_says_two_and_twenty_percent(self):
        await self.bot.db.prestige_set(G, USER, 1)
        await self.gain(LAP - 1, 1)
        self.assertIn("Prestige 2", self.posted()[-1].description)
        self.assertIn("+20%", self.posted()[-1].description)

    async def test_gifting_several_laps_at_once_says_how_many(self):
        await self.gain(0, 3 * LAP)
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 3)
        self.assertIn("3 times", self.posted()[-1].description)

    async def test_below_a_lap_nothing_prestiges(self):
        await self.gain(0, 5000)
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 0)
        self.assertIn("Level up", self.posted()[-1].title)

    async def test_the_level_roles_start_again_after_a_prestige(self):
        top_role = self.roles[xp_engine.LEVEL_TIERS[-1].level]
        self.config["roles"] = {str(level): role.id for level, role in self.roles.items()}
        self.member.roles = [top_role]
        await self.gain(LAP - 5, 5 + 100)
        self.assertNotIn(top_role, self.member.roles)  # the best role is taken away: the climb starts again

    async def test_a_failing_channel_does_not_stop_the_prestige(self):
        self.channel.send.side_effect = discord.HTTPException(SimpleNamespace(status=403, reason="no"), "nope")
        await self.gain(LAP - 1, 5)
        self.assertEqual(await self.bot.db.prestige_get(G, USER), 1)

    async def test_award_xp_adds_the_prestige_boost(self):
        await self.bot.db.prestige_set(G, USER, 2)
        self.assertTrue(await self.xp.award_xp(G, USER, 100))
        self.assertEqual((await self.bot.db.xp_get(G, USER)).xp, 120)

    async def test_award_xp_without_prestige_is_unchanged(self):
        self.assertTrue(await self.xp.award_xp(G, USER, 100))
        self.assertEqual((await self.bot.db.xp_get(G, USER)).xp, 100)


class RankAndBoardTests(CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sent = AsyncMock()
        self.interaction = SimpleNamespace(
            guild=self.guild, user=self.member, channel_id=50, response=SimpleNamespace(send_message=self.sent, defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()))

    def embed(self):
        return self.sent.await_args.kwargs["embed"]

    def fields(self):
        return {field.name: field.value for field in self.embed().fields}

    async def test_rank_shows_the_bar_toward_prestige_at_level_100(self):
        await self.bot.db.xp_set(G, USER, xp_engine.total_xp_for_level(100) + 10_775, 100)
        await self.xp.rank.callback(self.xp, self.interaction, None)
        self.assertIn("10,775 / 21,550 XP to **prestige**", self.fields()["Progress"])
        self.assertNotIn("✨ Prestige", self.fields())

    async def test_rank_shows_the_prestige_and_its_boost(self):
        await self.bot.db.xp_set(G, USER, 1200, 5)
        await self.bot.db.prestige_set(G, USER, 3)
        await self.xp.rank.callback(self.xp, self.interaction, None)
        self.assertIn("**3**", self.fields()["✨ Prestige"])
        self.assertIn("+30%", self.fields()["✨ Prestige"])

    async def test_rank_for_someone_without_prestige_has_no_prestige_field(self):
        await self.bot.db.xp_set(G, USER, 1200, 5)
        await self.xp.rank.callback(self.xp, self.interaction, None)
        self.assertNotIn("✨ Prestige", self.fields())


class MoneyCase(CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.economy = self.bot.get_cog("Economy")
        self.sent = AsyncMock()
        self.interaction = SimpleNamespace(
            guild=self.guild, user=self.member, channel_id=50, response=SimpleNamespace(send_message=self.sent),
            followup=SimpleNamespace(send=AsyncMock()))

    def text(self):
        embed = self.sent.await_args.kwargs["embed"]
        return embed.description


class DailyAndWorkTests(MoneyCase):
    async def wallet(self, user):
        return (await self.bot.db.eco_get(G, user)).wallet

    async def as_member(self, user_id, prestige=0, xp=0):
        member = FakeMember(user_id, self.guild)
        self.interaction.user = member
        if xp:
            await self.bot.db.xp_set(G, user_id, xp, 0)
        if prestige:
            await self.bot.db.prestige_set(G, user_id, prestige)
        return member

    async def test_daily_without_prestige_pays_the_plain_amount(self):
        await self.as_member(OTHER)
        await self.economy.daily.callback(self.economy, self.interaction)
        self.assertEqual(await self.wallet(OTHER), economy_engine.daily_reward(1, 0))
        self.assertNotIn("Prestige", self.text())

    async def test_daily_pays_ten_percent_more_for_every_prestige(self):
        await self.as_member(OTHER, prestige=2)
        await self.economy.daily.callback(self.economy, self.interaction)
        # the first day of a streak, and the level bonus of level 100 (a prestiged member keeps it)
        self.assertEqual(await self.wallet(OTHER), p.boosted(economy_engine.daily_reward(1, 100), 2))
        self.assertIn("Prestige 2 bonus: +20%", self.text())

    async def test_work_pays_the_boosted_amount(self):
        job = SimpleNamespace(value=economy_engine.JOBS[0].key)
        top = xp_engine.total_xp_for_level(100)
        await self.as_member(USER, prestige=1)
        self.economy.rng.seed(7)
        await self.economy.work.callback(self.economy, self.interaction, job)
        self.assertIn("Prestige 1 bonus: +10%", self.text())
        # the same shift (same random numbers, same job, same level 100) without prestige
        await self.as_member(OTHER, xp=top)
        self.economy.rng.seed(7)
        await self.economy.work.callback(self.economy, self.interaction, job)
        self.assertNotIn("Prestige", self.text())
        self.assertGreater(await self.wallet(OTHER), 0)
        self.assertEqual(await self.wallet(USER), p.boosted(await self.wallet(OTHER), 1))

    async def test_a_prestiged_member_can_take_the_top_job_without_any_xp(self):
        hardest = max(economy_engine.JOBS, key=lambda job: job.min_level)
        self.assertGreater(hardest.min_level, 1)
        choice = SimpleNamespace(value=hardest.key)
        await self.as_member(OTHER, xp=10)
        with self.assertRaises(ModError):
            await self.economy.work.callback(self.economy, self.interaction, choice)
        await self.as_member(USER, prestige=1)
        await self.economy.work.callback(self.economy, self.interaction, choice)
        self.assertGreater(await self.wallet(USER), 0)
