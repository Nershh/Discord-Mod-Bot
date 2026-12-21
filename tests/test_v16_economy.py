"""Version 16: /crime, the weekly lottery, bank interest and the casino's "Play again"."""

import random
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modbot import economy_engine as engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

import test_prestige as base  # noqa: E402
from modbot.utils import ModError  # noqa: E402

G, USER, OTHER = base.G, base.USER, base.OTHER


def test_crime_pays_more_than_a_job_but_can_fail():
    rng = random.Random(3)
    results = [engine.crime(0, rng) for _ in range(4000)]
    wins = [r.amount for r in results if r.success]
    fines = [r.amount for r in results if not r.success]
    assert 0.55 < len(wins) / len(results) < 0.65
    job = max(job.high for job in engine.unlocked_jobs(0))
    assert max(wins) > job * 2
    assert min(wins) > 0 and min(fines) > 0
    per_try = (sum(wins) - sum(fines)) / len(results)
    a_shift = sum((j.low + j.high) / 2 for j in engine.unlocked_jobs(0)) / len(engine.unlocked_jobs(0))
    assert 0 < per_try < 2 * a_shift  # worth doing, but working twice an hour still earns more


def test_the_draw_is_sunday_evening():
    now = time.time()
    when = datetime.fromtimestamp(engine.next_draw(now))
    assert (when.weekday(), when.hour, when.minute) == (6, 20, 0)
    assert 0 < engine.next_draw(now) - now <= 8 * 86400
    assert engine.next_draw(engine.next_draw(now)) > engine.next_draw(now)


def test_more_tickets_win_more_often():
    rng = random.Random(1)
    wins = [engine.pick_winner([(1, 1), (2, 9)], rng) for _ in range(2000)]
    assert 0.85 < wins.count(2) / len(wins) < 0.95


class EcoCase(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.other = base.FakeMember(OTHER, self.guild)
        self.members[OTHER] = self.other
        self.cog = self.bot.get_cog("Lottery")

    async def give(self, user, wallet=0, bank=0):
        await self.bot.db.eco_adjust(G, user, wallet=wallet, bank=bank)

    async def account(self, user):
        return await self.bot.db.eco_get(G, user)

    def interaction(self, user_id=USER):
        return SimpleNamespace(
            guild=self.guild, user=self.members[user_id], channel_id=50, channel=self.channel,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: False),
            followup=SimpleNamespace(send=AsyncMock()), message=SimpleNamespace(edit=AsyncMock()))


class CrimeTests(EcoCase):
    async def crime(self, seed):
        economy = self.bot.get_cog("Economy")
        economy.rng = random.Random(seed)
        interaction = self.interaction()
        await economy.crime.callback(economy, interaction)
        return interaction.response.send_message.await_args.kwargs["embed"]

    def seed_for(self, success):
        return next(s for s in range(50) if engine.crime(0, random.Random(s)).success is success)

    async def test_success_pays_and_offers_a_reminder(self):
        seed = self.seed_for(True)
        await self.crime(seed)
        self.assertEqual((await self.account(USER)).wallet, engine.crime(0, random.Random(seed)).amount)

    async def test_a_fine_comes_from_the_wallet_then_the_bank(self):
        seed = self.seed_for(False)
        fine = engine.crime(0, random.Random(seed)).amount
        await self.give(USER, wallet=10, bank=100_000)
        await self.crime(seed)
        account = await self.account(USER)
        self.assertEqual((account.wallet, account.bank), (0, 100_000 - (fine - 10)))

    async def test_once_an_hour(self):
        await self.crime(1)
        with self.assertRaises(ModError):
            await self.crime(1)


class LotteryTests(EcoCase):
    async def buy(self, user, tickets=1):
        interaction = self.interaction(user)
        await self.cog.lottery_buy.callback(self.cog, interaction, tickets)
        return interaction

    async def test_buying_costs_coins_and_the_pot_grows(self):
        await self.give(USER, wallet=1000)
        await self.buy(USER, 3)
        self.assertEqual((await self.account(USER)).wallet, 700)
        self.assertEqual(await self.bot.db.lottery_pot(G), 300)
        self.assertEqual(await self.bot.db.lottery_entries(G), [(USER, 3)])

    async def test_no_tickets_without_the_coins_or_past_the_limit(self):
        await self.give(USER, wallet=50)
        with self.assertRaises(ModError):
            await self.buy(USER)
        await self.give(USER, wallet=1_000_000)
        await self.buy(USER, engine.LOTTERY_MOST_TICKETS)
        with self.assertRaises(ModError):
            await self.buy(USER)

    async def test_the_draw_pays_one_player_everything(self):
        await self.give(USER, wallet=500)
        await self.give(OTHER, wallet=500)
        await self.buy(USER, 2)
        await self.buy(OTHER, 3)
        config = await self.cog.settings(G)
        self.assertIsNone(await self.cog.draw_if_due(self.guild, config["next_draw"] - 10))
        winner = await self.cog.draw_if_due(self.guild, config["next_draw"] + 10)
        self.assertIn(winner, (USER, OTHER))
        wallets = {u: (await self.account(u)).wallet for u in (USER, OTHER)}
        self.assertEqual(sum(wallets.values()), 1000)  # no coins made or lost
        self.assertEqual(await self.bot.db.lottery_entries(G), [])
        self.assertGreater((await self.cog.settings(G))["next_draw"], config["next_draw"])

    async def test_one_player_carries_over(self):
        await self.give(USER, wallet=500)
        await self.buy(USER, 2)
        config = await self.cog.settings(G)
        self.assertIsNone(await self.cog.draw_if_due(self.guild, config["next_draw"] + 10))
        self.assertEqual(await self.bot.db.lottery_entries(G), [(USER, 2)])

    async def test_switching_it_off_refunds_and_blocks(self):
        await self.give(USER, wallet=500)
        await self.buy(USER, 2)
        self.assertEqual(await self.cog.configure(G, False), 1)
        self.assertEqual((await self.account(USER)).wallet, 500)
        with self.assertRaises(ModError):
            await self.buy(USER)


class InterestTests(EcoCase):
    async def test_once_a_day_with_a_cap(self):
        await self.give(USER, bank=10_000)
        await self.give(OTHER, bank=5_000_000, wallet=7)
        day = time.time()
        self.assertEqual(await self.cog.pay_interest_if_due(G, day), 0)  # the first day only starts the clock
        self.assertEqual(await self.cog.pay_interest_if_due(G, day), 0)
        self.assertEqual(await self.cog.pay_interest_if_due(G, day + 86400), 2)
        self.assertEqual((await self.account(USER)).bank, 10_100)
        self.assertEqual((await self.account(OTHER)).bank, 5_000_000 + engine.INTEREST_CAP)
        self.assertEqual((await self.account(OTHER)).wallet, 7)
        self.assertEqual(await self.cog.pay_interest_if_due(G, day + 86400), 0)

    async def test_it_can_be_turned_off(self):
        await self.give(USER, bank=10_000)
        await self.cog.set_interest(G, 0)
        day = time.time()
        await self.cog.pay_interest_if_due(G, day)
        self.assertEqual(await self.cog.pay_interest_if_due(G, day + 86400), 0)
        self.assertEqual((await self.account(USER)).bank, 10_000)


class PlayAgainTests(EcoCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.casino = self.bot.get_cog("Casino")
        await self.give(USER, wallet=1000)

    async def slots(self, bet="100"):
        interaction = self.interaction()
        await self.casino.slots.callback(self.casino, interaction, bet)
        return interaction.response.send_message.await_args.kwargs["view"]

    async def test_the_same_game_with_the_same_bet(self):
        view = await self.slots("100")
        self.assertEqual(view.again.label, "Play again (100)")
        self.casino._last_play.clear()
        press = self.interaction()
        await view.again.callback(press)
        self.assertIn("Slots", press.response.send_message.await_args.kwargs["embed"].title)
        press.message.edit.assert_awaited_once_with(view=None)

    async def test_a_switched_off_game_stays_off(self):
        view = await self.slots()
        await self.casino.set_games_off(G, ["slots"])
        self.casino._last_play.clear()
        before = (await self.account(USER)).wallet
        press = self.interaction()
        await view.again.callback(press)
        self.assertTrue(press.response.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual((await self.account(USER)).wallet, before)

    async def test_not_enough_coins_is_said_and_nothing_is_taken(self):
        view = await self.slots("100")
        await self.bot.db.eco_set(G, USER, wallet=5)
        self.casino._last_play.clear()
        press = self.interaction()
        await view.again.callback(press)
        self.assertEqual((await self.account(USER)).wallet, 5)
        self.assertIn("only have", press.response.send_message.await_args.args[0])

    async def test_only_the_player_may_press(self):
        view = await self.slots()
        self.assertFalse(await view.interaction_check(self.interaction(OTHER)))
        self.assertTrue(await view.interaction_check(self.interaction()))
