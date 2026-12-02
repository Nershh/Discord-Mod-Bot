"""The rotating status text: what the person types, what is saved, and the loop that puts it up."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot import status_engine as engine  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402


class EngineTests(unittest.TestCase):
    def test_one_message_per_line_and_empty_lines_are_skipped(self):
        self.assertEqual(engine.parse_messages("hello\r\n\n  world  \n"), ["hello", "world"])
        self.assertEqual(engine.parse_messages(""), [])

    def test_too_many_or_too_long_is_refused_with_a_sentence(self):
        with self.assertRaises(engine.StatusError) as many:
            engine.parse_messages("\n".join(str(n) for n in range(engine.MAX_MESSAGES + 1)))
        self.assertIn(str(engine.MAX_MESSAGES), str(many.exception))
        with self.assertRaises(engine.StatusError) as long:
            engine.parse_messages("ok\n" + "x" * (engine.MAX_LENGTH + 1))
        self.assertIn("Message 2", str(long.exception))
        self.assertEqual(len(engine.parse_messages("x" * engine.MAX_LENGTH)[0]), engine.MAX_LENGTH)

    def test_the_time_between_changes_cannot_be_quicker_than_discord_allows(self):
        self.assertEqual(engine.parse_seconds("10"), 10)
        self.assertEqual(engine.parse_seconds(" 45 "), 45)
        for bad in ("9", "0", "-5", "ten", "", "1.5", str(engine.MAX_SECONDS + 1)):
            with self.assertRaises(engine.StatusError, msg=bad):
                engine.parse_seconds(bad)
        self.assertEqual(engine.MIN_SECONDS, 10)  # 5 changes per 20 seconds is Discord's limit; this is 2

    def test_saved_settings_are_made_safe(self):
        self.assertFalse(engine.normalize(None).enabled)
        self.assertFalse(engine.normalize("nonsense").rotating)
        config = engine.normalize({"enabled": True, "kind": "dancing", "seconds": 1, "messages": ["a", "", 5, "b" * 500]})
        self.assertEqual((config.kind, config.seconds), ("watching", engine.MIN_SECONDS))
        self.assertEqual(config.messages, ["a", "b" * engine.MAX_LENGTH])
        self.assertEqual(engine.normalize({"seconds": "abc"}).seconds, engine.DEFAULT_SECONDS)
        self.assertEqual(engine.normalize({"seconds": 10 ** 9}).seconds, engine.MAX_SECONDS)
        self.assertEqual(len(engine.normalize({"messages": [str(n) for n in range(100)]}).messages), engine.MAX_MESSAGES)
        self.assertEqual(engine.normalize({"messages": "not a list"}).messages, [])

    def test_it_only_rotates_when_on_and_there_is_something_to_show(self):
        self.assertFalse(engine.StatusConfig(True, messages=[]).rotating)
        self.assertFalse(engine.StatusConfig(False, messages=["a"]).rotating)
        self.assertTrue(engine.StatusConfig(True, messages=["a"]).rotating)
        config = engine.StatusConfig(True, messages=["a", "b", "c"])
        self.assertEqual([engine.current_text(config, n) for n in range(5)], ["a", "b", "c", "a", "b"])
        self.assertIsNone(engine.current_text(engine.StatusConfig(False, messages=["a"]), 0))

    def test_placeholders(self):
        text = engine.render("{servers} servers, {members} people, it is {time} {nope} {", servers=3, members=12345, clock="3:45 PM")
        self.assertEqual(text, "3 servers, 12,345 people, it is 3:45 PM {nope} {")
        self.assertEqual(len(engine.render("x" * 500, servers=1, members=1, clock="")), 128)
        self.assertEqual(engine.unknown_placeholders(["{servers} ok", "{sevrers} typo", "{x}"]), ["{sevrers}", "{x}"])

    def test_the_four_kinds(self):
        self.assertEqual([k for k, _ in engine.KINDS], ["watching", "playing", "listening", "competing"])
        self.assertEqual(engine.kind_word("listening"), "Listening to")
        self.assertEqual(engine.kind_word("???"), "Watching")


class StatusCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Status")
        self.cog.rotate.cancel()
        self.bot.change_presence = AsyncMock()
        guilds = [SimpleNamespace(member_count=10), SimpleNamespace(member_count=5)]
        self.patch = patch.object(ModBot, "guilds", new_callable=PropertyMock, return_value=guilds)
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        await self.bot.close()

    def shown(self):
        activity = self.bot.change_presence.await_args.kwargs["activity"]
        return activity.type, activity.name

    async def test_with_nothing_set_it_shows_the_usual_text_once(self):
        await self.cog.show()
        await self.cog.show()
        self.assertEqual(self.shown(), (discord.ActivityType.watching, "the server · /help"))
        self.assertEqual(self.bot.change_presence.await_count, 1)

    async def test_it_goes_through_the_messages_in_order_and_starts_over(self):
        self.cog.config = engine.StatusConfig(True, "playing", 10, ["one", "two", "{servers} servers · {members} people"])
        seen = []
        for _ in range(4):
            await self.cog.show()
            seen.append(self.shown())
        self.assertEqual(seen, [(discord.ActivityType.playing, "one"), (discord.ActivityType.playing, "two"),
                                (discord.ActivityType.playing, "2 servers · 15 people"), (discord.ActivityType.playing, "one")])

    async def test_one_message_is_sent_once_not_every_ten_seconds(self):
        self.cog.config = engine.StatusConfig(True, "watching", 10, ["only this"])
        for _ in range(5):
            await self.cog.show()
        self.assertEqual(self.bot.change_presence.await_count, 1)

    async def test_the_time_placeholder_changes_with_the_clock(self):
        self.cog.config = engine.StatusConfig(True, "watching", 10, ["it is {time}"])
        with patch("modbot.cogs.status.clock_text", return_value="1:00 PM"):
            await self.cog.show()
        with patch("modbot.cogs.status.clock_text", return_value="1:01 PM"):
            await self.cog.show()
        self.assertEqual(self.bot.change_presence.await_count, 2)
        self.assertEqual(self.shown()[1], "it is 1:01 PM")

    async def test_switching_it_off_brings_back_the_usual_text(self):
        self.cog.config = engine.StatusConfig(True, "listening", 10, ["music"])
        await self.cog.show()
        self.cog.config = engine.StatusConfig(False, "listening", 10, ["music"])
        await self.cog.show()
        self.assertEqual(self.shown(), (discord.ActivityType.watching, "the server · /help"))

    async def test_saving_stores_it_and_a_fresh_read_gets_the_same_thing_back(self):
        config = engine.StatusConfig(True, "competing", 30, ["a", "b"])
        await self.cog.save(config)
        self.cog.config = engine.StatusConfig()
        loaded = await self.cog.load()
        self.assertEqual((loaded.enabled, loaded.kind, loaded.seconds, loaded.messages), (True, "competing", 30, ["a", "b"]))
        self.assertEqual(await self.bot.db.get_json(0, engine.STATUS_KEY), config.to_json())

    async def test_saving_restarts_the_loop_with_the_new_time_so_it_shows_at_once(self):
        self.cog.rotate = unittest_loop_stub()
        await self.cog.save(engine.StatusConfig(True, "watching", 45, ["x"]))
        self.cog.rotate.change_interval.assert_called_once_with(seconds=45)
        self.cog.rotate.restart.assert_called_once()
        self.assertEqual(self.cog.step, 0)

    async def test_a_broken_save_cannot_stop_the_loop(self):
        self.bot.change_presence = AsyncMock(side_effect=RuntimeError("gateway closed"))
        self.cog.config = engine.StatusConfig(True, "watching", 10, ["x"])
        await self.cog.rotate.coro(self.cog)  # must not raise

    async def test_the_first_round_reads_what_was_saved_and_uses_its_timing(self):
        await self.bot.db.set_json(0, engine.STATUS_KEY, engine.StatusConfig(True, "playing", 25, ["hi"]).to_json())
        self.cog.rotate = unittest_loop_stub(current_loop=0, seconds=10)
        await type(self.cog).rotate.coro(self.cog)
        self.cog.rotate.change_interval.assert_called_once_with(seconds=25)
        self.assertEqual(self.shown(), (discord.ActivityType.playing, "hi"))

    async def test_an_unreadable_saved_value_means_the_usual_text(self):
        await self.bot.db.set_json(0, engine.STATUS_KEY, "garbage")
        config = await self.cog.load()
        self.assertFalse(config.rotating)

    def test_the_clock_reads_like_a_clock(self):
        from modbot.cogs.status import clock_text

        with patch("modbot.cogs.status.time.localtime", return_value=SimpleNamespace(tm_hour=15, tm_min=5)):
            self.assertEqual(clock_text(), "3:05 PM")
        with patch("modbot.cogs.status.time.localtime", return_value=SimpleNamespace(tm_hour=0, tm_min=30)):
            self.assertEqual(clock_text(), "12:30 AM")


def unittest_loop_stub(current_loop=1, seconds=10):
    from unittest.mock import MagicMock

    stub = MagicMock()
    stub.is_running.return_value = True
    stub.current_loop = current_loop
    stub.seconds = seconds
    return stub
