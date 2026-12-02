"""Switching casino games off: the pure rules, and the panel and the check with the real discord.py."""

import unittest
from types import SimpleNamespace
from unittest import mock

import pytest

from modbot import casino_switches as sw


class Rules(unittest.TestCase):
    def test_every_game_maps_to_its_command(self):
        cases = {
            "casino coinflip": "coinflip", "casino slots": "slots", "casino roulette": "roulette",
            "casino blackjack": "blackjack", "casino cups": "cups", "casino mines": "mines",
            "casino duel tictactoe": "duel", "casino duel stats": "duel", "casino rob person": "rob",
            "casino rob odds": "rob", "casino heist start": "heist", "casino heist odds": "heist",
        }
        for path, key in cases.items():
            self.assertEqual(sw.game_for_path(path).key, key, path)

    def test_the_info_and_staff_commands_can_never_be_switched_off(self):
        for path in ("casino odds", "casino games", "casino", "balance", "gather fish", "rob person", "config welcome set", ""):
            self.assertIsNone(sw.game_for_path(path), path)

    def test_a_saved_list_round_trips_in_panel_order(self):
        record = sw.to_record({"mines", "coinflip", "rob"})
        self.assertEqual(record, {"off": ["coinflip", "mines", "rob"]})
        self.assertEqual(sw.switched_off(record), {"coinflip", "mines", "rob"})

    def test_a_missing_or_broken_record_means_everything_is_on(self):
        for record in (None, {}, {"off": None}, {"off": "slots"}, [], "x", 5):
            self.assertEqual(sw.switched_off(record), frozenset(), record)

    def test_unknown_games_in_the_record_are_ignored(self):
        self.assertEqual(sw.switched_off({"off": ["slots", "bingo", 7, None]}), {"slots"})

    def test_toggling_switches_the_other_way_and_back(self):
        off = sw.toggled(frozenset(), "slots")
        self.assertEqual(off, {"slots"})
        self.assertEqual(sw.toggled(off, "slots"), frozenset())
        with self.assertRaises(KeyError):
            sw.toggled(off, "bingo")

    def test_the_games_are_unique_and_described(self):
        self.assertEqual(len(sw.KEYS), len(set(sw.KEYS)))
        for game in sw.GAMES:
            self.assertTrue(game.emoji and game.label and game.blurb)
            self.assertLessEqual(len(game.label) + len(": off"), 80)  # a button label is at most 80 characters

    def test_the_refusal_names_the_game_and_the_way_back(self):
        text = sw.refusal(sw.BY_KEY["rob"])
        self.assertIn("Robberies", text)
        self.assertIn("/casino games", text)


discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.cogs.casino import GamesPanel, games_embed  # noqa: E402
from modbot.config import Config  # noqa: E402


def slash(path, guild_id=9):
    """What Discord sends for a slash command: 'casino rob person' is a group, a subgroup and a subcommand."""
    names = path.split()
    options = []
    for index, name in reversed(list(enumerate(names[1:], start=1))):
        options = [{"name": name, "type": 1 if index == len(names) - 1 else 2, "options": options}]
    data = {"name": names[0], "type": 1, "options": options}
    response = SimpleNamespace(send_message=mock.AsyncMock(), edit_message=mock.AsyncMock(), is_done=lambda: False)
    return SimpleNamespace(guild=SimpleNamespace(id=guild_id), data=data, response=response, channel_id=1)


def staff(user_id=5, manage_guild=True):
    permissions = SimpleNamespace(manage_guild=manage_guild)
    return SimpleNamespace(id=user_id, guild_permissions=permissions)


class WithTheBot(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Casino")

    async def asyncTearDown(self):
        await self.bot.close()

    async def test_the_slash_helper_builds_the_shape_the_check_reads(self):
        from modbot.cogs.channelrules import command_path

        self.assertEqual(command_path(slash("casino rob person").data), "casino rob person")
        self.assertEqual(command_path(slash("casino slots").data), "casino slots")

    async def test_games_are_open_until_staff_switch_them_off(self):
        for path in ("casino slots", "casino rob person", "casino duel rps", "casino heist start"):
            self.assertTrue(await self.cog.allow(slash(path)), path)

    async def test_a_switched_off_game_is_refused_with_a_private_message(self):
        await self.cog.toggle_game(9, "rob")
        interaction = slash("casino rob person")
        self.assertFalse(await self.cog.allow(interaction))
        message = interaction.response.send_message.await_args
        self.assertIn("Robberies", message.args[0])
        self.assertTrue(message.kwargs["ephemeral"])

    async def test_only_that_game_and_only_that_server_are_affected(self):
        await self.cog.toggle_game(9, "slots")
        self.assertFalse(await self.cog.allow(slash("casino slots", guild_id=9)))
        self.assertTrue(await self.cog.allow(slash("casino slots", guild_id=10)))
        self.assertTrue(await self.cog.allow(slash("casino coinflip", guild_id=9)))
        self.assertTrue(await self.cog.allow(slash("casino odds", guild_id=9)))
        self.assertTrue(await self.cog.allow(slash("casino games", guild_id=9)))
        self.assertTrue(await self.cog.allow(slash("balance", guild_id=9)))

    async def test_the_choice_is_kept_in_the_database_and_survives_a_restart(self):
        await self.cog.toggle_game(9, "mines")
        await self.cog.toggle_game(9, "duel")
        self.assertEqual(await self.bot.db.get_json(9, sw.KV_KEY), {"off": ["mines", "duel"]})
        self.cog._off.clear()  # a fresh start reads it back
        self.assertEqual(await self.cog.switched_off(9), {"mines", "duel"})
        self.assertFalse(await self.cog.allow(slash("casino duel stats")))

    async def test_switching_everything_on_leaves_nothing_saved(self):
        await self.cog.set_all_games(9, on=False)
        self.assertEqual(await self.cog.switched_off(9), frozenset(sw.KEYS))
        self.assertEqual(await self.cog.set_all_games(9, on=True), frozenset())
        self.assertIsNone(await self.bot.db.get_json(9, sw.KV_KEY))

    async def test_two_staff_members_pressing_at_once_do_not_undo_each_other(self):
        import asyncio

        await asyncio.gather(self.cog.toggle_game(9, "slots"), self.cog.toggle_game(9, "cups"), self.cog.toggle_game(9, "mines"))
        self.assertEqual(await self.cog.switched_off(9), {"slots", "cups", "mines"})

    async def test_a_bug_in_the_check_never_blocks_the_games(self):
        interaction = slash("casino slots")
        with mock.patch.object(self.cog, "switched_off", side_effect=RuntimeError("boom")):
            self.assertTrue(await self.cog.allow(interaction))

    async def test_right_click_menus_and_private_messages_are_not_touched(self):
        menu = slash("casino slots")
        menu.data["type"] = 2
        self.assertTrue(await self.cog.allow(menu))
        private = slash("casino slots")
        private.guild = None
        self.assertTrue(await self.cog.allow(private))

    async def test_the_command_tree_asks_the_casino_after_the_channel_rule(self):
        await self.cog.toggle_game(9, "cups")
        interaction = slash("casino cups")
        interaction.user = staff()
        interaction.guild.get_channel = lambda channel_id: None
        self.assertFalse(await self.bot.tree.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once()

    async def test_the_panel_has_a_button_per_game_and_fits_discords_limits(self):
        view = GamesPanel(self.cog, 9, 5, frozenset())
        self.assertEqual(len(view.children), len(sw.GAMES) + 2)
        self.assertLessEqual(len(view.children), 25)
        self.assertLessEqual(max(child.row for child in view.children), 4)
        rows = {}
        for child in view.children:
            rows[child.row] = rows.get(child.row, 0) + 1
        self.assertLessEqual(max(rows.values()), 5)
        for child in view.children:
            self.assertLessEqual(len(child.label), 80)
        self.assertTrue(all(child.style == discord.ButtonStyle.success for child in view.children[: len(sw.GAMES)]))
        view.to_components()  # builds with the real library

    async def test_pressing_a_button_switches_the_game_and_redraws_the_panel(self):
        view = GamesPanel(self.cog, 9, 5, frozenset())
        interaction = slash("casino games")
        interaction.user = staff()
        index = sw.KEYS.index("blackjack")
        await view.children[index].callback(interaction)
        self.assertEqual(await self.cog.switched_off(9), {"blackjack"})
        self.assertEqual(view.children[index].style, discord.ButtonStyle.danger)
        self.assertIn("off", view.children[index].label)
        kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertIn("🚫 **off**", kwargs["embed"].description)
        await view.children[index].callback(interaction)  # and back on
        self.assertEqual(await self.cog.switched_off(9), frozenset())
        self.assertEqual(view.children[index].style, discord.ButtonStyle.success)

    async def test_the_switch_all_buttons(self):
        view = GamesPanel(self.cog, 9, 5, frozenset())
        interaction = slash("casino games")
        interaction.user = staff()
        await view.children[-1].callback(interaction)  # switch all off
        self.assertEqual(await self.cog.switched_off(9), frozenset(sw.KEYS))
        await view.children[-2].callback(interaction)  # switch all on
        self.assertEqual(await self.cog.switched_off(9), frozenset())

    async def test_the_panel_is_for_the_staff_member_who_opened_it(self):
        view = GamesPanel(self.cog, 9, 5, frozenset())
        for user in (staff(user_id=6), staff(user_id=5, manage_guild=False)):
            interaction = slash("casino games")
            interaction.user = user
            self.assertFalse(await view.interaction_check(interaction))
            interaction.response.send_message.assert_awaited_once()
        interaction = slash("casino games")
        interaction.user = staff()
        self.assertTrue(await view.interaction_check(interaction))

    async def test_the_games_command_is_for_staff_only_and_the_embed_lists_every_game(self):
        command = next(
            c for c in self.bot.tree.get_command("casino").walk_commands() if c.qualified_name == "casino games"
        )
        self.assertTrue(command.checks)
        description = games_embed(frozenset({"rob"})).description
        for game in sw.GAMES:
            self.assertIn(game.label, description)
        self.assertEqual(description.count("🚫 **off**"), 1)

    async def test_the_games_command_opens_the_panel_privately(self):
        interaction = slash("casino games")
        interaction.user = staff()
        await self.cog.toggle_game(9, "slots")
        command = next(c for c in self.bot.tree.get_command("casino").walk_commands() if c.qualified_name == "casino games")
        interaction.guild.me = SimpleNamespace()
        await command.callback(self.cog, interaction)
        kwargs = interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(type(kwargs["view"]).__name__, "GamesPanel")
        self.assertIn("Slots", kwargs["embed"].description)

    async def test_the_odds_page_says_which_games_are_off(self):
        await self.cog.toggle_game(9, "roulette")
        command = next(c for c in self.bot.tree.get_command("casino").walk_commands() if c.qualified_name == "casino odds")
        interaction = slash("casino odds")
        await command.callback(self.cog, interaction)
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        self.assertTrue(any("Switched off" in field.name and "Roulette" in field.value for field in embed.fields))


if __name__ == "__main__":
    unittest.main()
