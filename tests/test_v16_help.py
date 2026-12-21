"""Version 16: /help with categories and search."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

import test_prestige as base  # noqa: E402
from modbot.cogs import utility  # noqa: E402

EVERYTHING, NOTHING = discord.Permissions.all(), discord.Permissions.none()


class HelpTests(base.CogCase):
    def test_every_cog_with_commands_has_a_category(self):
        keys = [category.key for category, _ in utility.grouped(self.bot, EVERYTHING)]
        self.assertNotIn("other", keys)
        total = sum(len(found) for _, found in utility.grouped(self.bot, EVERYTHING))
        self.assertEqual(total, sum(len(utility.commands_of(cog, EVERYTHING)) for cog in self.bot.cogs.values()))

    def test_members_do_not_see_staff_categories_full_of_things_they_cannot_use(self):
        names = {command.qualified_name for _, found in utility.grouped(self.bot, NOTHING) for command in found}
        self.assertIn("daily", names)
        self.assertNotIn("ban", names)

    def test_search_finds_by_name_first_and_by_words(self):
        found = [c.qualified_name for c in utility.search_commands(self.bot, EVERYTHING, "remind")]
        self.assertEqual(found[0].split()[0], "remind")
        self.assertIn("notifications", [c.qualified_name for c in utility.search_commands(self.bot, EVERYTHING, "privately messages")])
        self.assertEqual(utility.search_commands(self.bot, EVERYTHING, "zzzzqqq"), [])
        self.assertNotIn("ban", [c.qualified_name for c in utility.search_commands(self.bot, NOTHING, "ban")])

    async def test_the_menu_opens_each_category_within_discords_limits(self):
        groups = utility.grouped(self.bot, EVERYTHING)
        view = utility.HelpView(groups, base.USER)
        for category, _ in groups:
            view.open(category.key)
            for page in view.pages:
                self.assertLessEqual(len(page.description), 4096)
                self.assertLessEqual(len(page), 6000)
        self.assertEqual(view.open("home").title, "📖 Help")
        self.assertLessEqual(len(view.pick.options), 25)
        self.assertEqual(len(view.to_components()), 2)

    async def run_help(self, search=None, permissions=EVERYTHING):
        cog = self.bot.get_cog("Utility")
        interaction = SimpleNamespace(permissions=permissions, user=SimpleNamespace(id=base.USER),
                                      response=SimpleNamespace(send_message=AsyncMock(), is_done=lambda: False),
                                      original_response=AsyncMock())
        await cog.help.callback(cog, interaction, search)
        return interaction.response.send_message.await_args

    async def test_an_exact_command_shows_its_options(self):
        call = await self.run_help("/remind me")
        embed = call.kwargs["embed"]
        self.assertEqual(embed.title, "/remind me")
        self.assertEqual([f.name for f in embed.fields], ["when (required)", "what (required)"])

    async def test_nothing_found_and_the_plain_menu(self):
        self.assertIn("Nothing matches", (await self.run_help("zzzzqqq")).args[0])
        self.assertEqual(type((await self.run_help()).kwargs["view"]).__name__, "HelpView")
