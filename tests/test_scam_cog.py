"""The scam guard inside AutoMod's cog: a hacked account's copies in other channels are removed too."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot import automod_engine as engine  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402


class FakeChannel:
    def __init__(self, channel_id):
        self.id = channel_id
        self.deleted = []
        self.sent = []

    def get_partial_message(self, message_id):
        channel = self

        class Partial:
            async def delete(self):
                channel.deleted.append(message_id)

        return Partial()

    async def send(self, *args, **kwargs):
        self.sent.append(args)


class ScamCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("AutoMod")
        self.channels = {10: FakeChannel(10), 11: FakeChannel(11), 12: FakeChannel(12)}
        self.guild = SimpleNamespace(id=1, me=object(), get_channel_or_thread=lambda cid: self.channels.get(cid))
        self.bot.actions = SimpleNamespace(timeout=AsyncMock(), warn=AsyncMock())

    async def asyncTearDown(self):
        await self.bot.close()

    def message(self, channel_id, message_id):
        message = MagicMock()
        message.id = message_id
        message.guild = self.guild
        message.channel = self.channels[channel_id]
        message.delete = AsyncMock()
        return message

    async def test_the_other_copies_are_deleted_and_the_person_is_timed_out(self):
        config = engine.merge_config({"enabled": True})
        message = self.message(12, 102)
        author = MagicMock()
        author.id = 5
        author.is_timed_out.return_value = False
        violation = engine.Violation("scam", "The same message in 3 channels", "x", also_delete=((10, 100), (11, 101), (12, 102), (99, 1)))
        await self.cog._punish(message, author, violation, config)
        message.delete.assert_awaited_once()
        self.assertEqual(self.channels[10].deleted, [100])
        self.assertEqual(self.channels[11].deleted, [101])
        self.assertEqual(self.channels[12].deleted, [])  # this one is the message itself
        self.bot.actions.timeout.assert_awaited_once()
        self.assertTrue({100, 101} <= self.bot.suppress_delete_log)  # the event log does not report these a second time

    async def test_a_copy_that_cannot_be_deleted_does_not_stop_the_rest(self):
        class Broken(FakeChannel):
            def get_partial_message(self, message_id):
                class Partial:
                    async def delete(self_inner):
                        raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "boom")

                return Partial()

        self.channels[10] = Broken(10)
        message = self.message(12, 102)
        author = MagicMock()
        author.id = 5
        author.is_timed_out.return_value = False
        violation = engine.Violation("scam", "x", "x", also_delete=((10, 100), (11, 101)))
        await self.cog._punish(message, author, violation, engine.merge_config({"enabled": True}))
        self.assertEqual(self.channels[11].deleted, [101])
        self.assertNotIn(100, self.bot.suppress_delete_log)


if __name__ == "__main__":
    unittest.main()
