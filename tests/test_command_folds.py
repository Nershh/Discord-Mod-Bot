"""The command layout: /rob, /duel, /fish ... live inside bigger commands so the bot stays well below Discord's 100 slots."""

import unittest
import unittest.mock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot.bot import ModBot  # noqa: E402
from modbot.cogs.channelrules import HOMES, ChannelRules  # noqa: E402
from modbot.command_folds import FOLDS, SIZE_LIMIT, Fold, apply_folds, command_size, find_command, oversized  # noqa: E402
from modbot.config import Config  # noqa: E402

CHAT = discord.AppCommandType.chat_input


class FoldedLayout(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.tree = self.bot.tree

    async def asyncTearDown(self):
        await self.bot.close()

    def tops(self):
        return {c.name: c for c in self.tree.get_commands(type=CHAT)}

    def test_everything_was_moved_and_the_bot_has_room_to_grow(self):
        tops = self.tops()
        for fold in FOLDS:
            self.assertIn(fold.into, tops)
            for name in fold.members:
                self.assertNotIn(name, tops, f"/{name} should not be a top-level command any more")
                self.assertIsNotNone(tops[fold.into].get_command(name), f"/{fold.into} {name}")
        # Discord allows 100; keep a comfortable gap so a new feature never needs a rearrangement.
        self.assertLessEqual(len(tops), 90)

    def test_no_command_is_too_big_for_discord(self):
        """Over 8,000 characters in one command, Discord refuses the whole list and the bot can't start (version 16 did this)."""
        sizes = {c.name: command_size(c.to_dict(self.tree)) for c in self.tree.get_commands(type=CHAT)}
        self.assertEqual(oversized(self.tree), [])
        biggest = max(sizes, key=sizes.get)
        self.assertLessEqual(sizes[biggest], SIZE_LIMIT - 400, f"/{biggest} is getting close to the limit: shorten some descriptions")

    async def test_the_bot_refuses_to_start_with_a_command_that_is_too_big(self):
        """This is what lets the Update page's trial start say no before it swaps any files."""
        with unittest.mock.patch("modbot.bot.oversized", return_value=["/config (8104 of 8000 characters)"]):
            bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
            with self.assertRaisesRegex(RuntimeError, "8104"):
                await bot.setup_hook()
            await bot.close()

    def test_the_new_names_are_what_the_guides_say(self):
        names = {c.qualified_name for c in self.tree.walk_commands(type=CHAT) if isinstance(c, app_commands.Command)}
        self.assertTrue(
            {
                "casino rob place", "casino rob person", "casino rob odds",
                "casino duel tictactoe", "casino duel connect4", "casino duel rps", "casino duel stats",
                "casino heist start", "casino heist odds",
                "gather fish", "gather mine", "gather hunt",
                "economy shopadmin add", "config welcome set", "config verification setup", "config logging toggle",
                "config counting setup", "config warnconfig add", "config notify setup",
            }
            <= names
        )
        for old in ("rob place", "duel rps", "heist start", "fish", "mine", "hunt", "welcome set", "notify setup"):
            self.assertNotIn(old, names)

    def test_a_moved_command_keeps_its_cog_and_its_permission_check(self):
        rob = find_command(self.tree, "rob").get_command("person")
        self.assertIs(rob.binding, self.bot.get_cog("Economy"))
        welcome_set = find_command(self.tree, "welcome").get_command("set")
        self.assertTrue(welcome_set.checks)
        self.assertTrue(self.tops()["config"].default_permissions.manage_guild)

    def test_a_moved_game_command_is_still_in_the_economy_channel(self):
        homed = {name for _, _, names in HOMES for name in names}
        self.assertTrue({"casino", "gather"} <= homed)
        for old in ("rob", "duel", "heist", "fish", "mine", "hunt"):
            self.assertNotIn(old, homed)

    async def test_the_channel_rule_follows_the_whole_group(self):
        rules = ChannelRules(self.bot)
        await self.bot.db.set_json(1, "economy", {"channel_id": 55})

        class Channel:
            id = 7

        class Guild:
            id = 1

            @staticmethod
            def get_channel(channel_id):
                return type("C", (), {"id": channel_id, "mention": "#economy"})() if channel_id == 55 else None

        interaction = type("I", (), {"guild": Guild, "channel_id": 7, "channel": Channel})()
        for path in ("casino rob person", "casino duel rps", "casino heist start", "gather fish"):
            self.assertIsNotNone(await rules._wrong_channel(interaction, path), path)
        for path in ("config welcome set", "economy shopadmin add", "balance"):
            home = await rules._wrong_channel(interaction, path)
            if path == "balance":
                self.assertIsNotNone(home)
            else:
                self.assertIsNone(home, f"/{path} is a staff command and works anywhere")

    def test_help_shows_a_folded_command_under_its_own_cog_with_its_new_name(self):
        from modbot.cogs.utility import command_lines

        text = "\n".join(command_lines(self.bot.get_cog("Heists"), discord.Permissions.all()))
        self.assertIn("/casino heist start", text)
        self.assertNotIn("/heist start", text)


class FoldRules(unittest.IsolatedAsyncioTestCase):
    def tree(self):
        tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))

        async def callback(interaction):
            pass

        tree.add_command(app_commands.Command(name="one", description="1", callback=callback))
        tree.add_command(app_commands.Command(name="two", description="2", callback=callback))
        group = app_commands.Group(name="box", description="a box")
        group.add_command(app_commands.Command(name="inside", description="3", callback=callback))
        tree.add_command(group)
        return tree

    def test_a_missing_group_is_made_and_the_members_move_in(self):
        tree = self.tree()
        self.assertEqual(apply_folds(tree, (Fold("new", ("one", "two"), "made here"),)), [])
        self.assertIsNone(tree.get_command("one"))
        made = tree.get_command("new")
        self.assertEqual({c.qualified_name for c in made.walk_commands()}, {"new one", "new two"})
        self.assertTrue(made.guild_only)

    def test_a_group_can_move_into_another_group(self):
        tree = self.tree()
        self.assertEqual(apply_folds(tree, (Fold("big", ("box",), "x"),)), [])
        self.assertEqual([c.qualified_name for c in tree.get_command("big").walk_commands() if isinstance(c, app_commands.Command)], ["big box inside"])

    def test_problems_are_reported_and_nothing_is_lost(self):
        tree = self.tree()
        problems = apply_folds(tree, (Fold("box", ("nothere",)), Fold("one", ("two",))))
        self.assertEqual(len(problems), 2)
        self.assertIsNotNone(tree.get_command("two"))  # still there


if __name__ == "__main__":
    unittest.main()
