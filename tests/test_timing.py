"""How long commands take: the tally, the database, the cog that times them, and the Health page card."""

import html
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modbot.bot import ModBot
from modbot.cogs.timing import GIVE_UP_AFTER, KEEP_DAYS, OPEN_LIMIT, Tally, day_of
from modbot.config import Config
from modbot.database import Database
from modbot.utils import ModError
from test_web import WebCase


def interaction(number=1, command="ban", kind=discord.InteractionType.application_command):
    return SimpleNamespace(id=number, type=kind, command=SimpleNamespace(qualified_name=command) if command else None, guild=None,
                           response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))


class TallyTests(unittest.TestCase):
    def test_numbers_are_added_up_per_day_and_command(self):
        tally = Tally()
        tally.add(100, "ban", 40, True)
        tally.add(100, "ban", 160, False)
        tally.add(100, "kick", 10, True)
        tally.add(101, "ban", 5, True)
        self.assertEqual(tally.rows[(100, "ban")], [2, 1, 200, 160])
        self.assertEqual(tally.rows[(100, "kick")], [1, 0, 10, 10])
        self.assertEqual(tally.rows[(101, "ban")], [1, 0, 5, 5])

    def test_taking_the_numbers_empties_the_tally(self):
        tally = Tally()
        tally.add(1, "x", 1, True)
        self.assertEqual(len(tally.take()), 1)
        self.assertEqual(tally.take(), {})

    def test_days_count_from_1970_in_utc(self):
        self.assertEqual(day_of(0), 0)
        self.assertEqual(day_of(86399), 0)
        self.assertEqual(day_of(86400), 1)


class StatsDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)

    async def test_the_same_day_and_command_are_added_together(self):
        await self.db.stats_add(10, "ban", 2, 0, 300, 200)
        await self.db.stats_add(10, "ban", 1, 1, 100, 100)
        (row,) = await self.db.stats_since(0)
        self.assertEqual((row["command"], row["calls"], row["errors"], row["total_ms"], row["max_ms"]), ("ban", 3, 1, 400, 200))

    async def test_the_slowest_average_comes_first_and_old_days_are_left_out(self):
        await self.db.stats_add(5, "old", 1, 0, 99999, 99999)
        await self.db.stats_add(10, "quick", 10, 0, 100, 20)
        await self.db.stats_add(10, "slow", 2, 0, 5000, 4000)
        await self.db.stats_add(11, "slow", 2, 0, 1000, 600)
        await self.db.stats_add(11, "quick", 1, 0, 10, 10)
        rows = await self.db.stats_since(10)
        self.assertEqual([r["command"] for r in rows], ["slow", "quick"])
        self.assertEqual((rows[0]["calls"], rows[0]["total_ms"], rows[0]["max_ms"]), (4, 6000, 4000))

    async def test_pruning(self):
        await self.db.stats_add(1, "a", 1, 0, 1, 1)
        await self.db.stats_add(9, "a", 1, 0, 1, 1)
        self.assertEqual(await self.db.stats_prune(5), 1)
        self.assertEqual([r["calls"] for r in await self.db.stats_since(0)], [1])


class TimingCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.addAsyncCleanup(self.bot.close)
        self.cog = self.bot.get_cog("Timing")

    async def test_the_cog_is_loaded(self):
        self.assertIsNotNone(self.cog)

    def test_a_command_is_timed_from_start_to_finish(self):
        click = interaction(7, "casino slots")
        self.cog.started(click)
        self.cog.starts[7] -= 1.5
        self.cog.finished(click)
        (day, command), (calls, errors, total, slowest) = next(iter(self.cog.tally.rows.items()))
        self.assertEqual((command, calls, errors), ("casino slots", 1, 0))
        self.assertTrue(1500 <= total < 1800 and slowest == total, total)
        self.assertEqual(self.cog.starts, {})

    def test_timing_can_never_stop_a_command(self):
        """The timer runs before every command: an interaction it can't read (a stand-in, or one that changes in a new discord.py) is ignored."""
        for odd in (SimpleNamespace(), SimpleNamespace(type=None), SimpleNamespace(type=discord.InteractionType.application_command), None):
            self.cog.started(odd)
            self.cog.finished(odd)
            self.cog.finished(odd, ok=False)
        self.assertEqual(self.cog.tally.rows, {})
        self.assertEqual(self.cog.starts, {})

    def test_a_failed_command_is_counted_as_failed(self):
        click = interaction(8, "ban")
        self.cog.started(click)
        self.cog.finished(click, ok=False)
        self.assertEqual(next(iter(self.cog.tally.rows.values()))[1], 1)

    def test_autocomplete_is_not_a_command(self):
        self.cog.started(interaction(9, "ban", discord.InteractionType.autocomplete))
        self.assertEqual(self.cog.starts, {})

    def test_what_never_started_or_has_no_command_is_ignored(self):
        self.cog.finished(interaction(10, "ban"))
        click = interaction(11, None)
        self.cog.started(click)
        self.cog.finished(click)
        self.assertEqual(self.cog.tally.rows, {})
        self.assertEqual(self.cog.starts, {})

    def test_forgotten_starts_do_not_pile_up(self):
        now = time.monotonic()
        self.cog.starts = {n: now - GIVE_UP_AFTER - 1 for n in range(OPEN_LIMIT)}  # all of them are long forgotten
        self.cog.started(interaction(1000))
        self.assertEqual(list(self.cog.starts), [1000])
        self.cog.starts = {n: now for n in range(OPEN_LIMIT)}  # all of them are really running: the new one is not timed
        self.cog.started(interaction(2000))
        self.assertNotIn(2000, self.cog.starts)

    async def test_the_command_tree_starts_the_clock(self):
        click = interaction(21, "ping")
        click.guild = None
        self.assertTrue(await self.bot.tree.interaction_check(click))
        self.assertIn(21, self.cog.starts)

    async def test_an_unexpected_error_counts_as_failed_but_a_refusal_does_not(self):
        for number, error, failed in ((31, RuntimeError("boom"), 1), (32, ModError("no"), 0)):
            click = interaction(number, "ban")
            click.guild = SimpleNamespace(id=5)
            self.cog.started(click)
            await self.bot.on_tree_error(click, discord.app_commands.CommandInvokeError(SimpleNamespace(name="ban", qualified_name="ban"), error) if failed else error)
        rows = self.cog.tally.rows
        self.assertEqual(sum(r[0] for r in rows.values()), 2)
        self.assertEqual(sum(r[1] for r in rows.values()), 1)

    async def test_flush_writes_and_forgets(self):
        click = interaction(41, "ban")
        self.cog.started(click)
        self.cog.finished(click)
        self.assertEqual(await self.cog.flush(), 1)
        self.assertEqual(await self.cog.flush(), 0)
        (row,) = await self.bot.db.stats_since(0)
        self.assertEqual((row["command"], row["calls"]), ("ban", 1))

    async def test_flush_drops_what_is_older_than_a_month(self):
        today = day_of(time.time())
        await self.bot.db.stats_add(today - KEEP_DAYS - 3, "ancient", 1, 0, 1, 1)
        await self.bot.db.stats_add(today - 2, "recent", 1, 0, 1, 1)
        await self.cog.flush()
        self.assertEqual([r["command"] for r in await self.bot.db.stats_since(0)], ["recent"])

    async def test_a_database_problem_does_not_escape(self):
        click = interaction(51, "ban")
        self.cog.started(click)
        self.cog.finished(click)
        self.bot.db.stats_add = AsyncMock(side_effect=RuntimeError("disk full"))
        with self.assertLogs("modbot.cogs.timing", "ERROR"):
            self.assertEqual(await self.cog.flush(), 0)


class HealthCardTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.cog = self.bot.get_cog("Timing")

    async def test_nothing_timed_yet(self):
        _, text = await self.get("/health")
        self.assertIn("Slowest commands (last 7 days)", text)
        self.assertIn("Nothing has been timed yet", text)

    async def test_the_slowest_commands_are_listed(self):
        today = day_of(time.time())
        await self.bot.db.stats_add(today, "casino slots", 10, 1, 4000, 900)
        await self.bot.db.stats_add(today, "ban", 2, 0, 9000, 4800)
        await self.bot.db.stats_add(today - 20, "ancient", 5, 0, 99999, 99999)
        _, text = await self.get("/health")
        text = html.unescape(text)
        self.assertLess(text.index("/ban"), text.index("/casino slots"))  # slowest average first
        self.assertIn("4.5 s", text)  # the average of /ban
        self.assertIn("4.8 s", text)  # its slowest time
        self.assertIn("400 ms", text)  # the average of /casino slots
        self.assertEqual(text.count("near Discord's 3 second limit"), 1)  # only /ban
        self.assertNotIn("ancient", text)

    async def test_the_newest_numbers_are_shown_before_they_are_written(self):
        click = interaction(61, "ping")
        self.cog.started(click)
        self.cog.starts[61] -= 0.2
        self.cog.finished(click)
        _, text = await self.get("/health")
        self.assertIn("/ping", text)

    async def test_a_command_name_cannot_break_the_page(self):
        await self.bot.db.stats_add(day_of(time.time()), "<script>x</script>", 1, 0, 5, 5)
        _, text = await self.get("/health")
        self.assertNotIn("<script>x", text)


if __name__ == "__main__":
    unittest.main()
