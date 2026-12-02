"""The translate feature as the real discord.py sees it: the command's shape, the right-click menu, the language list."""

import unittest

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402


class TranslateWithRealLibrary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.tree = self.bot.tree
        self.cog = self.bot.get_cog("Translate")
        self.command = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "translate")

    async def asyncTearDown(self):
        await self.bot.close()

    def test_the_right_click_menu_is_on_messages(self):
        menus = {c.name: c for c in self.tree.get_commands(type=discord.AppCommandType.message)}
        self.assertIn("Translate", menus)
        self.assertTrue(menus["Translate"].guild_only)

    def test_the_command_is_a_single_slash_command_open_to_everyone_inside_servers(self):
        self.assertIsInstance(self.command, app_commands.Command)
        self.assertIsNone(self.command.default_permissions)
        self.assertTrue(self.command.guild_only)

    def test_the_options(self):
        options = {p.name: p for p in self.command.parameters}
        self.assertEqual(list(options), ["text", "message", "to", "remember"])
        self.assertTrue(not any(p.required for p in options.values()), "every option is optional: no options translates the latest message")
        self.assertEqual(options["text"].type, discord.AppCommandOptionType.string)
        self.assertEqual((options["text"].min_value, options["text"].max_value), (1, 2000))
        self.assertEqual(options["remember"].type, discord.AppCommandOptionType.boolean)
        self.assertEqual(options["to"].type, discord.AppCommandOptionType.string)
        for parameter in options.values():
            self.assertTrue(parameter.description and len(parameter.description) <= 100, parameter.name)
            self.assertFalse(parameter.description.endswith("…"), parameter.name)

    def test_the_language_option_has_autocomplete(self):
        to = next(p for p in self.command.parameters if p.name == "to")
        self.assertTrue(to.autocomplete)

    async def test_the_autocomplete_suggests_languages_in_discords_format(self):
        choices = await self.cog.translate_to_autocomplete(None, "fre")
        self.assertIn(("French (Français)", "fr"), [(c.name, c.value) for c in choices])
        for choice in choices:
            self.assertIsInstance(choice, app_commands.Choice)
            self.assertLessEqual(len(choice.name), 100)
            self.assertLessEqual(len(choice.value), 100)
        self.assertLessEqual(len(choices), 25)

    async def test_an_empty_search_offers_the_default_first_and_stays_within_25(self):
        choices = await self.cog.translate_to_autocomplete(None, "")
        self.assertEqual(choices[0].value, "default")
        self.assertEqual(len(choices), 25)

    async def test_typing_part_of_default_offers_it(self):
        choices = await self.cog.translate_to_autocomplete(None, "def")
        self.assertEqual(choices[0].value, "default")
        self.assertNotIn("default", [c.value for c in await self.cog.translate_to_autocomplete(None, "fre")])

    async def test_nothing_matching_is_an_empty_list(self):
        self.assertEqual(await self.cog.translate_to_autocomplete(None, "zzzz"), [])

    async def test_every_language_can_be_picked_by_the_value_discord_sends_back(self):
        from modbot import translate_engine as engine

        for code in engine.LANGUAGES:
            self.assertEqual(engine.resolve_language(code), code)

    async def test_the_menu_is_removed_when_the_cog_is_unloaded(self):
        await self.bot.remove_cog("Translate")
        self.assertNotIn("Translate", {c.name for c in self.tree.get_commands(type=discord.AppCommandType.message)})


if __name__ == "__main__":
    unittest.main()
