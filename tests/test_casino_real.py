"""Cups and Mines as the real discord.py sees them: the commands' shape, the 5x5 grid against Discord's limits, real buttons."""

import random
import unittest
from types import SimpleNamespace
from unittest import mock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot import casino_engine as engine  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.cogs.casino import CupsView, MinesSession, _cups_embed, _mines_embed  # noqa: E402
from modbot.config import Config  # noqa: E402

BUTTON, ACTION_ROW = 2, 1
STYLE = {"primary": 1, "secondary": 2, "success": 3, "danger": 4}


class Laid(random.Random):
    def __init__(self, *tiles):
        super().__init__(0)
        self.tiles = list(tiles)

    def sample(self, population, k, **kwargs):
        return list(self.tiles)


class Hidden(random.Random):
    def __init__(self, cup):
        super().__init__(0)
        self.cup = cup

    def randrange(self, *args, **kwargs):
        return self.cup


def press():
    """A stand-in for what Discord sends when a button is pressed: only the answers the bot gives are recorded."""
    response = SimpleNamespace(
        edit_message=mock.AsyncMock(), send_message=mock.AsyncMock(), defer=mock.AsyncMock(), is_done=lambda: False
    )
    return SimpleNamespace(user=SimpleNamespace(id=5), response=response)


class CasinoWithRealLibrary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Casino")
        self.group = next(c for c in self.bot.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "casino")
        self.user = SimpleNamespace(id=5, guild=SimpleNamespace(id=9), display_name="Sam")
        await self.bot.db.eco_adjust(9, 5, wallet=10_000)

    async def asyncTearDown(self):
        await self.bot.close()

    async def wallet(self):
        return (await self.bot.db.eco_get(9, 5)).wallet

    def sub(self, name):
        return next(c for c in self.group.commands if c.name == name)

    async def new_session(self, mines=3, laid=(0, 1, 2), bet=1000):
        await self.bot.db.eco_adjust(9, 5, wallet=-bet)
        game = engine.Mines(bet, mines, Laid(*laid))
        channel = SimpleNamespace(get_partial_message=lambda message_id: SimpleNamespace(edit=mock.AsyncMock()))
        session = MinesSession(self.cog, self.user, game, channel)
        session.board_message = SimpleNamespace(id=1, edit=mock.AsyncMock())
        session.cash_message = SimpleNamespace(id=2, edit=mock.AsyncMock())
        self.cog.active[(9, 5)] = session
        return session

    # ---- the commands

    def test_both_games_are_casino_commands(self):
        self.assertIsInstance(self.group, app_commands.Group)
        self.assertIsNone(self.group.default_permissions)  # everyone may play
        names = {c.name for c in self.group.commands}
        self.assertTrue({"cups", "mines", "odds", "blackjack"} <= names)
        for command in self.group.commands:
            self.assertTrue(1 <= len(command.description) <= 100, command.name)
        self.assertLessEqual(len(self.group.description), 100)

    def test_cups_takes_only_a_bet(self):
        parameters = self.sub("cups").parameters
        self.assertEqual([p.name for p in parameters], ["bet"])
        self.assertTrue(parameters[0].required)

    def test_mines_takes_a_bet_and_one_to_twenty_four_mines(self):
        options = {p.name: p for p in self.sub("mines").parameters}
        self.assertEqual(list(options), ["bet", "mines"])
        self.assertTrue(options["bet"].required and options["mines"].required)
        self.assertEqual(options["mines"].type, discord.AppCommandOptionType.integer)
        self.assertEqual((options["mines"].min_value, options["mines"].max_value), (1, 24))
        for parameter in options.values():
            self.assertTrue(0 < len(parameter.description) <= 100, parameter.name)

    # ---- the buttons

    async def test_the_mines_board_is_a_5x5_grid_with_the_cash_out_button_in_its_own_message(self):
        session = await self.new_session()
        rows = session.board_view.to_components()
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(row["type"], ACTION_ROW)
            self.assertEqual(len(row["components"]), 5)
            for button in row["components"]:
                self.assertEqual((button["type"], button["style"]), (BUTTON, STYLE["secondary"]))
                self.assertFalse(button.get("disabled", False))
                self.assertEqual(button["emoji"]["name"], "⬜")
        self.assertEqual(sum(len(row["components"]) for row in rows), 25)  # exactly what a Discord message can hold
        custom_ids = [b["custom_id"] for row in rows for b in row["components"]]
        self.assertEqual(len(set(custom_ids)), 25)
        (cash_row,) = session.cash_view.to_components()
        (cash,) = cash_row["components"]
        self.assertEqual((cash["label"], cash["style"]), ("Cash out", STYLE["success"]))
        self.assertIsNone(session.cash_view.timeout)

    async def test_the_cups_are_three_buttons_in_order(self):
        game = engine.Cups(100, Hidden(1))
        view = CupsView(self.cog, self.user, game)
        (row,) = view.to_components()
        self.assertEqual([b["label"] for b in row["components"]], ["Cup 1", "Cup 2", "Cup 3"])
        self.assertTrue(all(b["style"] == STYLE["primary"] and b["emoji"]["name"] == "🥤" for b in row["components"]))

    async def test_real_buttons_change_as_tiles_are_opened(self):
        session = await self.new_session(3, (0, 1, 2))
        interaction = press()
        await session.board_view.tiles[10].callback(interaction)
        interaction.response.edit_message.assert_awaited_once()
        shown = interaction.response.edit_message.await_args.kwargs
        self.assertIs(shown["view"], session.board_view)
        button = session.board_view.to_components()[2]["components"][0]  # tile 10: row 2, first column
        self.assertEqual((button["style"], button["disabled"], button["emoji"]["name"]), (STYLE["success"], True, "💎"))
        self.assertFalse(session.board_view.to_components()[2]["components"][1].get("disabled", False))
        self.assertEqual(await self.wallet(), 9_000)

    async def test_the_end_of_a_real_game_shows_every_mine_and_pays_correctly(self):
        session = await self.new_session(3, (0, 1, 2))
        await session.board_view.tiles[10].callback(press())
        last = press()
        await session.board_view.tiles[1].callback(last)  # a mine
        rows = session.board_view.to_components()
        flat = [b for row in rows for b in row["components"]]
        self.assertTrue(all(b["disabled"] for b in flat))
        self.assertEqual([flat[i]["emoji"]["name"] for i in (0, 1, 2)], ["💣", "💥", "💣"])
        self.assertTrue(all(flat[i]["style"] == STYLE["danger"] for i in (0, 1, 2)))
        self.assertEqual((flat[10]["style"], flat[10]["emoji"]["name"]), (STYLE["success"], "💎"))
        self.assertEqual((flat[20]["style"], flat[20]["emoji"]["name"]), (STYLE["secondary"], "💎"))
        self.assertEqual(await self.wallet(), 9_000)
        self.assertNotIn((9, 5), self.cog.active)
        session.cash_message.edit.assert_awaited_once()

    async def test_cashing_out_with_real_views_pays_and_ends_the_game(self):
        session = await self.new_session(3, (0, 1, 2))
        for tile in (10, 11, 12):
            await session.board_view.tiles[tile].callback(press())
        interaction = press()
        await session.cash_view.cash_out.callback(interaction)
        self.assertEqual(await self.wallet(), 9_000 + 1_440)
        shown = interaction.response.edit_message.await_args.kwargs
        self.assertEqual(shown["content"], "💰 Cashed out.")
        self.assertIn("Play again", shown["view"].again.label)  # (the Cash out button is replaced)
        board_edit = session.board_message.edit.await_args.kwargs
        self.assertIn("Cashed out at 1.44x", board_edit["embed"].description)
        self.assertTrue(session.board_view.is_finished() and session.cash_view.is_finished())

    async def test_a_real_cups_game_pays_three_times(self):
        await self.bot.db.eco_adjust(9, 5, wallet=-100)
        view = CupsView(self.cog, self.user, engine.Cups(100, Hidden(2)))
        self.cog.active[(9, 5)] = view
        interaction = press()
        await view.cup_three.callback(interaction)
        self.assertEqual(await self.wallet(), 10_200)
        kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertEqual(kwargs["view"].again.label, "Play again (100)")
        self.assertIn("You won", kwargs["embed"].description)

    # ---- real embeds

    async def test_the_embeds_are_valid_for_discord(self):
        session = await self.new_session(24, tuple(range(1, 25)))
        embeds = [_mines_embed(session.game, self.user), _cups_embed(engine.Cups(100, Hidden(0)), self.user)]
        session.game.reveal(0)
        embeds.append(_mines_embed(session.game, self.user, description="x" * 200))
        for embed in embeds:
            data = embed.to_dict()
            self.assertLess(len(embed), 6000)
            self.assertLessEqual(len(data["title"]), 256)
            self.assertTrue(all(len(f["name"]) <= 256 and 0 < len(f["value"]) <= 1024 for f in data.get("fields", [])))

    async def test_the_odds_screen_fits_in_discord(self):
        interaction = SimpleNamespace(guild=SimpleNamespace(id=9), response=SimpleNamespace(send_message=mock.AsyncMock()))
        await self.cog.odds.callback(self.cog, interaction)
        embed = interaction.response.send_message.await_args.kwargs["embed"]
        self.assertLess(len(embed), 6000)
        self.assertLessEqual(len(embed.fields), 25)
        self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))
        self.assertEqual([f.name for f in embed.fields][-2:], ["🥤 Cups", "💣 Mines"])
