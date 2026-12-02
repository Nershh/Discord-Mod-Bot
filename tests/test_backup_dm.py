"""The backup message to the owner: one private message, edited every night, switched on by itself."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.cogs import ops as ops_module  # noqa: E402
from modbot.cogs.ops import BackupResult  # noqa: E402
from modbot.config import Config  # noqa: E402


def http_error(kind, status):
    return kind(SimpleNamespace(status=status, reason="x"), "problem")


class DmCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Ops")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.folder.iterdir()] and self.folder.rmdir())
        self.file = self.folder / "modbot-2026-11-27_040000.db"
        self.file.write_bytes(b"SQLite format 3\0" + b"x" * 2000)
        self.result = BackupResult(self.file, 2016, 1, 0)
        self.cog.last_backup_time = datetime(2026, 11, 27, 4, 0)
        self.partial = SimpleNamespace(edit=AsyncMock())
        self.channel = MagicMock()
        self.channel.id = 77
        self.channel.send = AsyncMock(return_value=SimpleNamespace(id=1001))
        self.channel.get_partial_message = MagicMock(return_value=self.partial)
        self.owner = MagicMock(spec=discord.User)
        self.owner.dm_channel = self.channel
        self.bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=self.owner, team=None))

    async def asyncTearDown(self):
        self.cog.backup_tick.cancel()
        self.cog.heartbeat_tick.cancel()
        await self.bot.close()

    async def state(self):
        return await self.bot.db.get_json(0, ops_module.DM_KEY, {})


class SwitchTests(DmCase):
    async def test_it_is_on_by_itself_and_that_is_remembered(self):
        self.assertIsNone(await self.bot.db.get_json(0, ops_module.DM_KEY, None))
        self.assertTrue((await self.cog.dm_state())["on"])
        self.assertEqual(await self.state(), {"on": True})

    async def test_switching_off_stays_off_and_keeps_the_message_it_knows(self):
        await self.cog.send_to_owner(self.result)
        await self.cog.set_dm(False)
        state = await self.cog.dm_state()
        self.assertFalse(state["on"])
        self.assertEqual(state["message_id"], 1001)
        await self.cog.set_dm(True)
        self.assertTrue((await self.cog.dm_state())["on"])

    async def test_a_damaged_saved_value_means_on_again(self):
        await self.bot.db.set_json(0, ops_module.DM_KEY, "garbage")
        self.assertTrue((await self.cog.dm_state())["on"])


class SendingTests(DmCase):
    async def test_the_first_night_sends_one_message_with_the_zip(self):
        text = await self.cog.send_to_owner(self.result)
        self.channel.send.assert_awaited_once()
        sent = self.channel.send.await_args
        self.assertIn("modbot-2026-11-27_040000.db", sent.args[0])
        self.assertTrue(sent.kwargs["file"].filename.endswith(".zip"))
        self.partial.edit.assert_not_awaited()
        state = await self.state()
        self.assertEqual((state["channel_id"], state["message_id"], state["name"]), (77, 1001, "modbot-2026-11-27_040000.db"))
        self.assertIn("edited every night", text)
        self.assertFalse(self.file.with_suffix(".zip").exists())  # the temporary zip is removed

    async def test_the_next_night_edits_that_message_and_sends_nothing_new(self):
        await self.cog.send_to_owner(self.result)
        self.channel.send.reset_mock()
        newer = self.folder / "modbot-2026-11-28_040000.db"
        newer.write_bytes(b"SQLite format 3\0" + b"y" * 3000)
        self.cog.last_backup_time = datetime(2026, 11, 28, 4, 0)
        text = await self.cog.send_to_owner(BackupResult(newer, 3016, 2, 0))
        self.channel.send.assert_not_awaited()
        self.channel.get_partial_message.assert_called_with(1001)
        edit = self.partial.edit.await_args.kwargs
        self.assertIn("modbot-2026-11-28_040000.db", edit["content"])
        self.assertEqual(len(edit["attachments"]), 1)
        self.assertTrue(edit["attachments"][0].filename.endswith(".zip"))
        state = await self.state()
        self.assertEqual((state["message_id"], state["name"]), (1001, "modbot-2026-11-28_040000.db"))
        self.assertIn("updated", text)
        newer.unlink()

    async def test_a_deleted_message_is_replaced_by_a_new_one(self):
        await self.cog.send_to_owner(self.result)
        self.partial.edit.side_effect = http_error(discord.NotFound, 404)
        self.channel.send.return_value = SimpleNamespace(id=2002)
        await self.cog.send_to_owner(self.result)
        self.assertEqual(self.channel.send.await_count, 2)
        self.assertEqual((await self.state())["message_id"], 2002)

    async def test_a_message_in_another_private_chat_is_not_edited(self):
        await self.bot.db.set_json(0, ops_module.DM_KEY, {"on": True, "channel_id": 5, "message_id": 9})  # another owner's chat
        await self.cog.send_to_owner(self.result)
        self.partial.edit.assert_not_awaited()
        self.channel.send.assert_awaited_once()
        self.assertEqual(((await self.state())["channel_id"], (await self.state())["message_id"]), (77, 1001))

    async def test_a_backup_that_is_too_big_is_not_sent_and_the_old_message_stays(self):
        await self.cog.send_to_owner(self.result)
        self.channel.send.reset_mock()
        with patch.dict(type(self.cog).send_to_owner.__globals__, {"SEND_LIMIT": 10}):  # the cog module is loaded again by load_extension
            text = await self.cog.send_to_owner(self.result)
        self.assertIn("too big", text)
        self.channel.send.assert_not_awaited()
        self.partial.edit.assert_not_awaited()
        self.assertEqual((await self.state())["message_id"], 1001)

    async def test_closed_private_messages_are_said_plainly(self):
        self.channel.send.side_effect = http_error(discord.Forbidden, 403)
        self.assertIn("couldn't send it to you", await self.cog.send_to_owner(self.result))
        self.assertNotIn("message_id", await self.state())

    async def test_when_discord_cannot_say_who_the_owner_is(self):
        self.bot.application_info = AsyncMock(side_effect=http_error(discord.HTTPException, 500))
        self.assertIn("who owns the bot", await self.cog.send_to_owner(self.result))
        self.channel.send.assert_not_awaited()

    async def test_the_owner_of_a_team_gets_it(self):
        member = MagicMock(spec=discord.User)
        member.dm_channel = self.channel
        self.bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=MagicMock(), team=SimpleNamespace(owner=member)))
        await self.cog.send_to_owner(self.result)
        self.channel.send.assert_awaited_once()

    async def test_no_dm_channel_yet_is_created(self):
        self.owner.dm_channel = None
        self.owner.create_dm = AsyncMock(return_value=self.channel)
        await self.cog.send_to_owner(self.result)
        self.owner.create_dm.assert_awaited_once()
        self.channel.send.assert_awaited_once()


class NightlyTests(DmCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog.backup_dir = lambda: self.folder
        self.cog.make_backup = AsyncMock(return_value=self.result)
        self.cog.send_to_owner = AsyncMock()
        self.now = datetime(2026, 11, 28, 12, 0)  # the day after the backup that is already in the folder

    async def test_the_nightly_backup_is_sent_when_the_switch_is_on(self):
        self.assertIs(await self.cog.run_due_backup(self.now), self.result)
        self.cog.send_to_owner.assert_awaited_once_with(self.result)

    async def test_and_not_when_it_is_off(self):
        await self.cog.set_dm(False)
        self.assertIs(await self.cog.run_due_backup(self.now), self.result)
        self.cog.send_to_owner.assert_not_awaited()

    async def test_a_failing_message_never_spoils_the_backup(self):
        self.cog.send_to_owner.side_effect = RuntimeError("boom")
        self.assertIs(await self.cog.run_due_backup(self.now), self.result)


if __name__ == "__main__":
    unittest.main()
