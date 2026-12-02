"""The list of failed commands: the notes the bot keeps, and the weekly message to the bot's owner."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot import error_report  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402


class PureTests(unittest.TestCase):
    def test_the_first_report_is_never_due_at_once(self):
        self.assertFalse(error_report.due(None, 1_000_000))

    def test_a_report_is_due_after_a_week(self):
        self.assertFalse(error_report.due(1000, 1000 + error_report.WEEK - 1))
        self.assertTrue(error_report.due(1000, 1000 + error_report.WEEK))

    def test_the_note_names_the_kind_of_error_and_ends_with_the_traceback(self):
        try:
            raise ValueError("boom " * 1000)
        except ValueError as error:
            name, detail = error_report.describe_error(error, limit=300)
        self.assertEqual(name, "ValueError")
        self.assertLessEqual(len(detail), 300)
        self.assertIn("boom", detail)

    def test_the_text_counts_and_orders(self):
        rows = [{"command": "ban", "error": "KeyError", "n": 4}, {"command": "play", "error": "OSError", "n": 1}]
        text = error_report.report_text(rows, 5)
        self.assertIn("5 commands failed (2 kinds)", text)
        self.assertLess(text.index("/ban"), text.index("/play"))
        self.assertIn("4 times", text)
        self.assertIn("once", text)

    def test_the_text_is_singular_for_one(self):
        self.assertIn("1 command failed (1 kind)", error_report.report_text([{"command": "x", "error": "E", "n": 1}], 1))

    def test_a_long_list_is_cut_with_a_note(self):
        rows = [{"command": f"c{i}", "error": "E", "n": 1} for i in range(14)]
        self.assertIn("4 more kind(s)", error_report.report_text(rows, 14))


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("ErrorLog")
        self.owner = MagicMock(spec=discord.User)
        self.owner.send = AsyncMock()
        self.bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=self.owner, team=None))

    async def asyncTearDown(self):
        self.cog.weekly.cancel()
        await self.bot.close()

    def interaction(self, command="ban"):
        interaction = MagicMock()
        interaction.guild.id = 1
        interaction.command.qualified_name = command
        interaction.response.is_done = lambda: True
        interaction.followup.send = AsyncMock()
        return interaction

    async def test_an_unexpected_failure_is_noted(self):
        await self.bot.on_tree_error(self.interaction("ban"), app_commands.CommandInvokeError(MagicMock(), KeyError("x")))
        rows = await self.bot.db.errors_recent()
        self.assertEqual([(r["command"], r["error"], r["guild_id"]) for r in rows], [("ban", "KeyError", 1)])

    async def test_ordinary_refusals_are_not_noted(self):
        from modbot.utils import ModError
        await self.bot.on_tree_error(self.interaction(), ModError("no"))
        await self.bot.on_tree_error(self.interaction(), app_commands.NoPrivateMessage())
        self.assertEqual(await self.bot.db.errors_count(0), 0)

    async def test_a_failure_to_note_never_breaks_the_reply(self):
        with patch.object(self.bot.db, "error_add", AsyncMock(side_effect=RuntimeError("disk"))):
            interaction = self.interaction()
            await self.bot.on_tree_error(interaction, app_commands.CommandInvokeError(MagicMock(), KeyError("x")))
        interaction.followup.send.assert_awaited()

    async def test_nothing_is_sent_in_a_quiet_week(self):
        self.assertFalse(await self.cog.send_report())
        self.owner.send.assert_not_awaited()

    async def test_the_owner_gets_the_list(self):
        for _ in range(3):
            await self.bot.db.error_add(1, "ban", "KeyError", "tb")
        self.assertTrue(await self.cog.send_report())
        embed = self.owner.send.await_args.kwargs["embed"]
        self.assertIn("/ban", embed.description)
        self.assertIn("3 times", embed.description)

    async def test_closed_private_messages_are_not_an_error(self):
        await self.bot.db.error_add(1, "ban", "KeyError", "tb")
        self.owner.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "closed")
        self.assertFalse(await self.cog.send_report())

    async def test_the_owner_of_a_team_is_the_one_who_gets_it(self):
        member = MagicMock(spec=discord.User)
        member.send = AsyncMock()
        self.bot.application_info = AsyncMock(return_value=SimpleNamespace(owner=MagicMock(), team=SimpleNamespace(owner=member)))
        await self.bot.db.error_add(1, "ban", "KeyError", "tb")
        await self.cog.send_report()
        member.send.assert_awaited_once()

    async def test_the_first_run_only_starts_the_clock(self):
        await self.bot.db.error_add(1, "ban", "KeyError", "tb")
        await self.cog.weekly.coro(self.cog)
        self.owner.send.assert_not_awaited()
        self.assertIn("last_sent", await self.bot.db.get_json(0, "error_report"))

    async def test_a_week_later_it_sends_and_restarts_the_clock(self):
        await self.bot.db.error_add(1, "ban", "KeyError", "tb")
        await self.bot.db.set_json(0, "error_report", {"last_sent": 1.0})
        await self.cog.weekly.coro(self.cog)
        self.owner.send.assert_awaited_once()
        self.assertGreater((await self.bot.db.get_json(0, "error_report"))["last_sent"], 1.0)


class SwitchTests(unittest.TestCase):
    def test_the_report_can_be_turned_off(self):
        with patch.dict("os.environ", {"DISCORD_TOKEN": "x", "ERROR_REPORT": "false", "WEB_LOGIN_ALERTS": "off"}, clear=False):
            config = Config.from_env()
        self.assertFalse(config.error_report)
        self.assertFalse(config.web_login_alerts)


if __name__ == "__main__":
    unittest.main()
