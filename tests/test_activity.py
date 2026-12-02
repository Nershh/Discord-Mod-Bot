"""The activity numbers: the counting engine, the database rows, and the cog that listens to Discord."""

import time
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot import activity_engine as engine  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402

UTC = timezone.utc
G = 1000


def stamp(year, month, day, hour=0, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=UTC).timestamp()


def row(moment, messages=0, joins=0, leaves=0, voice=0):
    return {"hour": engine.hour_of(moment), "messages": messages, "joins": joins, "leaves": leaves, "voice_seconds": voice}


class SplitHoursTests(unittest.TestCase):
    def test_a_stay_inside_one_hour(self):
        self.assertEqual(engine.split_hours(stamp(2026, 1, 1, 5, 10), stamp(2026, 1, 1, 5, 40)), {engine.hour_of(stamp(2026, 1, 1, 5)): 1800})

    def test_a_stay_is_cut_at_the_hour_marks(self):
        parts = engine.split_hours(stamp(2026, 1, 1, 5, 50), stamp(2026, 1, 1, 8, 15))
        base = engine.hour_of(stamp(2026, 1, 1, 5))
        self.assertEqual(parts, {base: 600, base + 1: 3600, base + 2: 3600, base + 3: 900})
        self.assertEqual(sum(parts.values()), 600 + 7200 + 900)

    def test_nothing_or_backwards_counts_for_nothing(self):
        self.assertEqual(engine.split_hours(100, 100), {})
        self.assertEqual(engine.split_hours(200, 100), {})


class TallyTests(unittest.TestCase):
    def test_counts_by_hour_and_channel_and_starts_again_after_take(self):
        tally = engine.Tally()
        noon = stamp(2026, 1, 1, 12, 5)
        tally.message(G, 7, noon)
        tally.message(G, 7, noon + 60)
        tally.message(G, 8, noon + 120)
        tally.join(G, noon)
        tally.leave(G, noon)
        tally.leave(G, noon)
        tally.voice(G, noon, noon + 300)
        hours, channels = tally.take()
        self.assertEqual(hours[(G, engine.hour_of(noon))], [3, 1, 2, 300])
        self.assertEqual(channels[(G, engine.local_day(noon), 7)], 2)
        self.assertEqual(channels[(G, engine.local_day(noon), 8)], 1)
        self.assertTrue(tally.empty())

    def test_restore_adds_back_what_could_not_be_saved(self):
        tally = engine.Tally()
        tally.message(G, 7, 1000.0)
        hours, channels = tally.take()
        tally.message(G, 7, 1001.0)
        tally.restore(hours, channels)
        again_hours, again_channels = tally.take()
        self.assertEqual(sum(v[0] for v in again_hours.values()), 2)
        self.assertEqual(sum(again_channels.values()), 2)


class SummarizeTests(unittest.TestCase):
    NOW = stamp(2026, 3, 10, 15)

    def test_the_days_are_the_last_seven_ending_today(self):
        summary = engine.summarize([], now=self.NOW, days=7, tz=UTC)
        self.assertEqual((summary.first_day, summary.last_day), (date(2026, 3, 4), date(2026, 3, 10)))
        self.assertEqual(summary.bars.labels, ["Mar 4", "Mar 5", "Mar 6", "Mar 7", "Mar 8", "Mar 9", "Mar 10"])
        self.assertFalse(summary.has_numbers)
        self.assertIsNone(summary.earliest)

    def test_numbers_land_in_their_day_and_hour_of_day(self):
        rows = [row(stamp(2026, 3, 10, 9), messages=5, joins=1), row(stamp(2026, 3, 10, 14), messages=7, leaves=2, voice=3600),
                row(stamp(2026, 3, 8, 9), messages=3)]
        summary = engine.summarize(rows, now=self.NOW, days=7, tz=UTC)
        self.assertEqual(summary.bars.messages, [0, 0, 0, 0, 3, 0, 12])
        self.assertEqual(summary.bars.joins[-1], 1)
        self.assertEqual(summary.bars.leaves[-1], 2)
        self.assertEqual(summary.bars.voice_hours[-1], 1.0)
        self.assertEqual((summary.messages, summary.joins, summary.leaves, summary.voice_seconds), (15, 1, 2, 3600))
        self.assertEqual(summary.by_hour[9], 8)
        self.assertEqual(summary.by_hour[14], 7)
        self.assertEqual(sum(summary.by_hour), 15)
        self.assertEqual(summary.earliest, date(2026, 3, 8))
        self.assertTrue(summary.has_numbers)

    def test_hours_outside_the_period_are_ignored(self):
        rows = [row(stamp(2026, 3, 3, 23), messages=99), row(stamp(2026, 3, 11, 1), messages=99)]
        summary = engine.summarize(rows, now=self.NOW, days=7, tz=UTC)
        self.assertEqual(summary.messages, 0)

    def test_weeks_group_seven_days_each(self):
        rows = [row(stamp(2026, 3, 10, 9), messages=4), row(stamp(2026, 3, 4, 9), messages=6), row(stamp(2026, 3, 3, 9), messages=1)]
        summary = engine.summarize(rows, now=self.NOW, days=91, per_bar=7, tz=UTC)
        self.assertEqual(len(summary.bars.messages), 13)
        self.assertEqual(summary.bars.messages[-1], 10)  # Mar 4..Mar 10
        self.assertEqual(summary.bars.messages[-2], 1)
        self.assertIn("–", summary.bars.tips[-1])
        self.assertEqual(summary.messages, 11)

    def test_the_time_zone_decides_which_day_an_hour_belongs_to(self):
        from datetime import timedelta

        chicago = timezone(timedelta(hours=-6))
        late = row(stamp(2026, 3, 10, 2), messages=5)  # 2 am UTC is still the 9th, 8 pm, in Chicago
        in_utc = engine.summarize([late], now=self.NOW, days=7, tz=UTC)
        in_chicago = engine.summarize([late], now=self.NOW, days=7, tz=chicago)
        self.assertEqual(in_utc.bars.messages[-1], 5)
        self.assertEqual(in_chicago.bars.messages[-2], 5)
        self.assertEqual(in_chicago.by_hour[20], 5)

    def test_the_first_hour_to_read_is_early_enough(self):
        first = engine.first_hour_for(self.NOW, 7, UTC)
        self.assertLessEqual(first * 3600, stamp(2026, 3, 4))

    def test_ranges(self):
        self.assertEqual(engine.range_for("30d")[2], 30)
        self.assertEqual(engine.range_for("nonsense")[0], "7d")
        self.assertEqual(engine.range_for(None)[0], "7d")
        for key, _, days, per_bar in engine.RANGES:
            self.assertLessEqual(days, engine.KEEP_DAYS, key)
            self.assertEqual(days % per_bar, 0)

    def test_words_for_hours_and_time(self):
        self.assertEqual(engine.hour_label(0), "12 am")
        self.assertEqual(engine.hour_label(12), "12 pm")
        self.assertEqual(engine.hour_label(13), "1 pm")
        self.assertEqual(engine.hours_text(0), "no time")
        self.assertEqual(engine.hours_text(60), "1 minute")
        self.assertEqual(engine.hours_text(600), "10 minutes")
        self.assertEqual(engine.hours_text(5400), "1.5 hours")
        self.assertEqual(engine.hours_text(3600), "1 hour")
        self.assertEqual(engine.hours_text(3600 * 40), "40 hours")

    def test_top_channels_cuts_the_list(self):
        rows = [{"channel_id": n, "messages": 100 - n} for n in range(30)]
        self.assertEqual(len(engine.top_channels(rows)), engine.MAX_TOP_CHANNELS)
        self.assertEqual(engine.top_channels(rows)[0], (0, 100))


class ActivityDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()

    async def test_hours_add_up_and_come_back_oldest_first(self):
        await self.db.activity_add_hour(G, 100, messages=2, joins=1)
        await self.db.activity_add_hour(G, 100, messages=3, leaves=1, voice_seconds=600)
        await self.db.activity_add_hour(G, 99, messages=1)
        await self.db.activity_add_hour(2000, 100, messages=50)
        rows = await self.db.activity_hours_since(G, 0)
        self.assertEqual([r["hour"] for r in rows], [99, 100])
        self.assertEqual({k: rows[1][k] for k in ("messages", "joins", "leaves", "voice_seconds")}, {"messages": 5, "joins": 1, "leaves": 1, "voice_seconds": 600})
        self.assertEqual([r["hour"] for r in await self.db.activity_hours_since(G, 100)], [100])

    async def test_the_busiest_channels(self):
        await self.db.activity_add_channel(G, 10, 7, 5)
        await self.db.activity_add_channel(G, 11, 7, 5)
        await self.db.activity_add_channel(G, 11, 8, 4)
        await self.db.activity_add_channel(G, 5, 9, 99)  # too long ago
        await self.db.activity_add_channel(2000, 11, 7, 99)
        top = await self.db.activity_top_channels(G, 10, limit=5)
        self.assertEqual(top, [{"channel_id": 7, "messages": 10}, {"channel_id": 8, "messages": 4}])

    async def test_old_numbers_are_forgotten(self):
        await self.db.activity_add_hour(G, 10, messages=1)
        await self.db.activity_add_hour(G, 500, messages=1)
        await self.db.activity_add_channel(G, 1, 7, 1)
        await self.db.activity_add_channel(G, 50, 7, 1)
        self.assertEqual(await self.db.activity_prune(100, 20), 2)
        self.assertEqual(len(await self.db.activity_hours_since(G, 0)), 1)
        self.assertEqual(len(await self.db.activity_top_channels(G, 0)), 1)

    async def test_a_server_can_be_forgotten(self):
        await self.db.activity_add_hour(G, 10, messages=1)
        await self.db.activity_add_channel(G, 1, 7, 1)
        await self.db.activity_delete_guild(G)
        self.assertEqual(await self.db.activity_hours_since(G, 0), [])
        self.assertEqual(await self.db.activity_top_channels(G, 0), [])


class FakeVoiceChannel:
    def __init__(self, channel_id, members=()):
        self.id, self.members = channel_id, list(members)


class ActivityCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Activity")
        self.cog.flush_loop.cancel()
        self.guild = SimpleNamespace(id=G, afk_channel=SimpleNamespace(id=999), voice_channels=[])

    async def asyncTearDown(self):
        await self.bot.close()

    def message(self, *, channel=None, guild=True, bot=False, webhook=None):
        message = MagicMock()
        message.guild = self.guild if guild else None
        message.author.bot = bot
        message.webhook_id = webhook
        message.channel = channel or SimpleNamespace(id=50)
        return message

    def member(self, user_id=1, bot=False):
        return SimpleNamespace(id=user_id, bot=bot, guild=self.guild)

    def state(self, channel_id):
        return SimpleNamespace(channel=SimpleNamespace(id=channel_id) if channel_id else None)

    async def test_messages_are_counted_per_channel(self):
        await self.cog.on_message(self.message())
        await self.cog.on_message(self.message())
        hours, channels = self.cog.tally.take()
        self.assertEqual(sum(v[0] for v in hours.values()), 2)
        self.assertEqual(list(channels.values()), [2])
        self.assertEqual(next(iter(channels))[2], 50)

    async def test_a_message_in_a_thread_counts_for_the_channel_it_belongs_to(self):
        thread = MagicMock(spec=discord.Thread)
        thread.id, thread.parent_id = 77, 50
        await self.cog.on_message(self.message(channel=thread))
        _, channels = self.cog.tally.take()
        self.assertEqual(next(iter(channels))[2], 50)

    async def test_bots_webhooks_and_direct_messages_are_not_counted(self):
        await self.cog.on_message(self.message(bot=True))
        await self.cog.on_message(self.message(webhook=5))
        await self.cog.on_message(self.message(guild=False))
        self.assertTrue(self.cog.tally.empty())

    async def test_people_joining_and_leaving_are_counted_but_not_bots(self):
        await self.cog.on_member_join(self.member())
        await self.cog.on_member_join(self.member(bot=True))
        await self.cog.on_member_remove(self.member(2))
        await self.cog.on_member_remove(self.member(3, bot=True))
        hours, _ = self.cog.tally.take()
        row_ = next(iter(hours.values()))
        self.assertEqual((row_[1], row_[2]), (1, 1))

    async def test_time_in_voice_runs_from_joining_to_leaving_and_moving_is_one_stay(self):
        member = self.member()
        await self.cog.on_voice_state_update(member, self.state(None), self.state(10))
        self.assertIn((G, 1), self.cog.sitting)
        self.cog.sitting[(G, 1)] = time.time() - 1800
        await self.cog.on_voice_state_update(member, self.state(10), self.state(11))  # moved
        self.assertIn((G, 1), self.cog.sitting)
        self.assertTrue(self.cog.tally.empty())
        await self.cog.on_voice_state_update(member, self.state(11), self.state(None))
        self.assertNotIn((G, 1), self.cog.sitting)
        hours, _ = self.cog.tally.take()
        self.assertAlmostEqual(sum(v[3] for v in hours.values()), 1800, delta=5)

    async def test_the_afk_channel_and_bots_do_not_count(self):
        await self.cog.on_voice_state_update(self.member(), self.state(None), self.state(999))
        await self.cog.on_voice_state_update(self.member(2, bot=True), self.state(None), self.state(10))
        self.assertEqual(self.cog.sitting, {})

    async def test_going_afk_ends_the_stay(self):
        member = self.member()
        await self.cog.on_voice_state_update(member, self.state(None), self.state(10))
        self.cog.sitting[(G, 1)] = time.time() - 600
        await self.cog.on_voice_state_update(member, self.state(10), self.state(999))
        self.assertEqual(self.cog.sitting, {})
        hours, _ = self.cog.tally.take()
        self.assertAlmostEqual(sum(v[3] for v in hours.values()), 600, delta=5)

    async def test_leaving_the_server_ends_the_stay(self):
        await self.cog.on_voice_state_update(self.member(), self.state(None), self.state(10))
        self.cog.sitting[(G, 1)] = time.time() - 120
        await self.cog.on_member_remove(self.member())
        self.assertEqual(self.cog.sitting, {})
        hours, _ = self.cog.tally.take()
        self.assertAlmostEqual(sum(v[3] for v in hours.values()), 120, delta=5)

    async def test_people_already_in_voice_when_the_bot_starts_are_counted_from_then(self):
        here = self.member(5)
        robot = self.member(6, bot=True)
        afk = FakeVoiceChannel(999, [self.member(7)])
        self.guild.voice_channels = [FakeVoiceChannel(10, [here, robot]), afk]
        self.bot.get_guild = lambda gid: self.guild
        from unittest.mock import PropertyMock, patch

        with patch.object(ModBot, "guilds", new_callable=PropertyMock, return_value=[self.guild]):
            self.cog.seed_voice()
        self.assertEqual(set(self.cog.sitting), {(G, 5)})

    async def test_flush_writes_to_the_database_and_credits_a_long_stay_a_minute_at_a_time(self):
        self.cog.sitting[(G, 1)] = time.time() - 90
        await self.cog.on_message(self.message())
        await self.cog.flush()
        rows = await self.bot.db.activity_hours_since(G, 0)
        self.assertEqual(sum(r["messages"] for r in rows), 1)
        self.assertAlmostEqual(sum(r["voice_seconds"] for r in rows), 90, delta=5)
        self.assertEqual(len(await self.bot.db.activity_top_channels(G, 0)), 1)
        self.assertTrue(self.cog.tally.empty())
        self.assertGreater(self.cog.sitting[(G, 1)], time.time() - 5)  # the stay carries on from now

    async def test_if_saving_fails_the_numbers_are_kept_for_the_next_try(self):
        await self.cog.on_message(self.message())
        real = self.bot.db.activity_add_hour
        self.bot.db.activity_add_hour = AsyncMock(side_effect=RuntimeError("disk full"))
        with self.assertRaises(RuntimeError):
            await self.cog.flush()
        self.bot.db.activity_add_hour = real
        await self.cog.flush()
        rows = await self.bot.db.activity_hours_since(G, 0)
        self.assertEqual(sum(r["messages"] for r in rows), 1)

    async def test_the_loop_survives_a_failed_save(self):
        self.cog.flush = AsyncMock(side_effect=RuntimeError("boom"))
        await self.cog.flush_loop.coro(self.cog)

    async def test_old_numbers_are_pruned_about_once_a_day(self):
        await self.bot.db.activity_add_hour(G, 1, messages=1)
        await self.cog.on_message(self.message())
        await self.cog.flush()
        self.assertEqual(len(await self.bot.db.activity_hours_since(G, 0)), 1)  # the old hour was pruned, today's stays
        self.bot.db.activity_prune = AsyncMock()
        await self.cog.on_message(self.message())
        await self.cog.flush()
        self.bot.db.activity_prune.assert_not_awaited()  # not again within the day
