"""Leaving DEV_GUILD_ID blank: commands an older run left in single servers are removed so nothing shows twice.

Uses the real discord.py classes with the network calls replaced, so it checks the bot's own logic and how it uses
the library's call names, not what Discord answers.
"""

import asyncio
import unittest
from types import SimpleNamespace

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402


def _command_data(number: int) -> dict:
    """What Discord returns for a registered chat-input command."""
    return {
        "id": str(number), "application_id": "99", "name": f"cmd{number}", "description": "x", "type": 1,
        "version": "1", "default_member_permissions": None, "nsfw": False, "options": [],
    }


class Tree:
    """Stands in for the command tree: knows which servers still hold their own commands."""

    def __init__(self, leftovers: dict[int, int], failing: set[int] = frozenset()):
        self.leftovers = dict(leftovers)  # server id -> how many commands it holds
        self.failing = set(failing)
        self.cleared: list[int] = []
        self.synced: list[int] = []

    async def fetch_commands(self, *, guild):
        if guild.id in self.failing:
            raise discord.HTTPException(SimpleNamespace(status=500, reason="boom"), "boom")
        return [object()] * self.leftovers.get(guild.id, 0)

    def clear_commands(self, *, guild):
        self.cleared.append(guild.id)

    async def sync(self, *, guild=None):
        self.synced.append(guild.id)
        self.leftovers[guild.id] = 0
        return []


class OldServerCommandTests(unittest.IsolatedAsyncioTestCase):
    def make_bot(self, **config) -> ModBot:
        config.setdefault("dev_guild_id", None)
        return ModBot(Config(token="not-a-real-token", database_path=":memory:", **config))

    async def asyncSetUp(self):
        self.sleeps: list[float] = []
        real_sleep = asyncio.sleep

        async def fast_sleep(seconds, *args, **kwargs):
            self.sleeps.append(seconds)
            await real_sleep(0)

        self._real_sleep = asyncio.sleep
        asyncio.sleep = fast_sleep

    async def asyncTearDown(self):
        asyncio.sleep = self._real_sleep

    def use(self, bot: ModBot, tree: "Tree") -> "Tree":
        """Swaps the bot's real command tree calls for the fake's (the rest of the real tree stays)."""
        for name in ("fetch_commands", "clear_commands", "sync"):
            setattr(bot.tree, name, getattr(tree, name))
        return tree

    def servers(self, *ids):
        return [SimpleNamespace(id=i) for i in ids]

    async def test_a_server_holding_its_own_commands_gets_them_removed(self):
        bot = self.make_bot()
        tree = self.use(bot, Tree({10: 150, 20: 0, 30: 0}))
        cleaned = await bot.clear_old_server_commands(self.servers(10, 20, 30))
        self.assertEqual(cleaned, 1)
        self.assertEqual(tree.cleared, [10])
        self.assertEqual(tree.synced, [10])  # only the server that had leftovers is touched
        self.assertEqual(tree.leftovers[10], 0)

    async def test_servers_without_leftovers_are_not_changed(self):
        bot = self.make_bot()
        tree = self.use(bot, Tree({}))
        self.assertEqual(await bot.clear_old_server_commands(self.servers(1, 2)), 0)
        self.assertEqual((tree.cleared, tree.synced), ([], []))

    async def test_one_server_failing_does_not_stop_the_others(self):
        bot = self.make_bot()
        tree = self.use(bot, Tree({1: 5, 2: 5, 3: 5}, failing={2}))
        cleaned = await bot.clear_old_server_commands(self.servers(1, 2, 3))
        self.assertEqual(cleaned, 2)
        self.assertEqual(tree.synced, [1, 3])

    async def test_servers_are_handled_one_at_a_time_with_a_pause(self):
        bot = self.make_bot()
        self.use(bot, Tree({}))
        await bot.clear_old_server_commands(self.servers(1, 2, 3))
        self.assertEqual(self.sleeps, [1, 1, 1])

    async def test_it_runs_once_after_login_when_the_dev_server_line_is_blank(self):
        bot = self.make_bot()
        calls = []

        async def fake(guilds):
            calls.append(list(guilds))
            return 0

        bot.clear_old_server_commands = fake
        for _ in range(3):  # Discord can fire on_ready again after a reconnect
            await self.ready(bot)
        self.assertEqual(len(calls), 1)

    async def ready(self, bot):
        # on_ready logs the bot's name, which needs a logged-in user; give it a stand-in
        bot._connection.user = SimpleNamespace(id=1)
        await bot.on_ready()

    async def test_it_does_not_run_while_a_dev_server_is_set(self):
        bot = self.make_bot(dev_guild_id=123)
        calls = []

        async def fake(guilds):
            calls.append(1)
            return 0

        bot.clear_old_server_commands = fake
        await self.ready(bot)
        self.assertEqual(calls, [])

    async def test_it_does_not_run_when_syncing_is_switched_off(self):
        bot = self.make_bot(sync_commands=False)
        calls = []

        async def fake(guilds):
            calls.append(1)
            return 0

        bot.clear_old_server_commands = fake
        await self.ready(bot)
        self.assertEqual(calls, [])

    async def test_a_bug_while_tidying_never_stops_the_bot(self):
        bot = self.make_bot()

        async def broken(guilds):
            raise RuntimeError("boom")

        bot.clear_old_server_commands = broken
        await self.ready(bot)  # does not raise

    async def test_with_the_real_tree_the_old_copies_are_replaced_by_an_empty_list(self):
        """The library's own sync/fetch calls, with only the web requests replaced."""
        bot = self.make_bot()
        bot._connection.application_id = 99
        held = {10: [_command_data(1), _command_data(2)], 20: []}  # server id -> the commands it holds
        sent = []

        async def get_guild_commands(application_id, guild_id):
            return list(held[guild_id])

        async def bulk_upsert_guild_commands(application_id, guild_id, payload):
            sent.append((guild_id, list(payload)))
            held[guild_id] = list(payload)
            return list(payload)

        bot.http.get_guild_commands = get_guild_commands
        bot.http.bulk_upsert_guild_commands = bulk_upsert_guild_commands
        cleaned = await bot.clear_old_server_commands(self.servers(10, 20))
        self.assertEqual(cleaned, 1)
        self.assertEqual(sent, [(10, [])])  # an empty list, only for the server that had old copies
        self.assertEqual(held, {10: [], 20: []})

    async def test_the_real_tree_has_the_calls_the_cleanup_uses(self):
        tree = self.make_bot().tree
        for name in ("fetch_commands", "clear_commands", "sync"):
            self.assertTrue(callable(getattr(tree, name)), name)


if __name__ == "__main__":
    unittest.main()
