"""Version 16: /translate and /remind outside servers, and long text that keeps its line breaks."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modbot import poll_engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

import test_prestige as base  # noqa: E402
from modbot.installs import home_guild_id, set_install_places  # noqa: E402
from modbot.utils import ModError  # noqa: E402

G, USER = base.G, base.USER


def test_poll_choices_can_be_typed_one_per_line():
    assert poll_engine.parse_options("Pizza\nTacos, spicy\nSushi").values == ("Pizza", "Tacos, spicy", "Sushi")
    assert poll_engine.parse_options("a | b\nc").values == ("a", "b", "c")
    assert poll_engine.parse_options("a, b").values == ("a", "b")


class InstallPlaceTests(base.CogCase):
    def command(self, name, kind=discord.AppCommandType.chat_input):
        return next(c for c in self.bot.tree.get_commands(type=kind) if c.name == name)

    def payload(self, name, kind=discord.AppCommandType.chat_input):
        return self.command(name, kind).to_dict(self.bot.tree)

    def test_without_user_install_they_work_in_servers_and_private_messages(self):
        set_install_places(self.bot.tree, user_install=False)
        for name, kind in (("translate", discord.AppCommandType.chat_input), ("remind", discord.AppCommandType.chat_input),
                           ("Translate", discord.AppCommandType.message)):
            data = self.payload(name, kind)
            self.assertEqual(data["integration_types"], [0], name)
            self.assertEqual(sorted(data["contexts"]), [0, 1], name)
        self.assertIsNone(self.payload("balance")["integration_types"])  # everything else is left as it was

    def test_with_user_install_only_those_go_along_with_a_person(self):
        set_install_places(self.bot.tree, user_install=True)
        self.assertEqual(sorted(self.payload("translate")["integration_types"]), [0, 1])
        self.assertEqual(sorted(self.payload("remind")["contexts"]), [0, 1, 2])
        for command in self.bot.tree.get_commands():
            if command.name not in ("translate", "remind", "Translate"):
                self.assertEqual(command.to_dict(self.bot.tree)["integration_types"], [0], command.name)

    def test_outside_a_server_of_the_bot_means_home_zero(self):
        inside = SimpleNamespace(guild=self.guild)
        self.assertEqual(home_guild_id(self.bot, inside), G)
        self.assertEqual(home_guild_id(self.bot, SimpleNamespace(guild=None)), 0)
        self.assertEqual(home_guild_id(self.bot, SimpleNamespace(guild=SimpleNamespace(id=5))), 0)


class PrivateRemindTests(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Reminders")

    def interaction(self, guild=None, send=None, channel_id=77):
        user = SimpleNamespace(id=USER, send=send or AsyncMock())
        return SimpleNamespace(guild=guild, user=user, channel_id=channel_id,
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                               followup=SimpleNamespace(send=AsyncMock()))

    async def test_a_reminder_from_private_messages_arrives_as_one(self):
        interaction = self.interaction()
        await self.cog.remind_me.callback(self.cog, interaction, "5m", "tea\nand biscuits")
        (saved,) = await self.bot.db.remind_list(0, USER)
        self.assertEqual(saved.text, "tea\nand biscuits")
        target = SimpleNamespace(send=AsyncMock())
        self.bot.get_user = lambda uid: target
        self.assertEqual(await self.cog.deliver(int(time.time()) + 600), 1)
        self.assertIn("tea\nand biscuits", target.send.await_args.args[0])

    async def test_refused_when_private_messages_are_closed(self):
        closed = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=403, reason="no"), "closed"))
        with self.assertRaises(ModError):
            await self.cog.remind_me.callback(self.cog, self.interaction(send=closed), "5m", "tea")
        self.assertEqual(await self.bot.db.remind_list(0, USER), [])

    async def test_in_a_server_line_breaks_are_kept_and_shown_as_a_quote(self):
        interaction = self.interaction(guild=self.guild, channel_id=50)
        await self.cog.remind_me.callback(self.cog, interaction, "5m", "one\ntwo")
        await self.cog.deliver(int(time.time()) + 600)
        self.assertIn(">>> one\ntwo", self.channel.send.await_args.args[0])


class TranslateOutsideTests(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Translate")

    def interaction(self):
        return SimpleNamespace(guild=None, user=SimpleNamespace(id=USER), locale=discord.Locale.american_english,
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                               followup=SimpleNamespace(send=AsyncMock()))

    async def test_without_text_it_says_what_to_do(self):
        with self.assertRaisesRegex(ModError, "text"):
            await self.cog.translate.callback(self.cog, self.interaction())

    async def test_a_saved_language_works_in_private_messages(self):
        interaction = self.interaction()
        await self.cog.translate.callback(self.cog, interaction, to="fr", remember=True)
        self.assertEqual(await self.cog.language_for(self.interaction()), "fr")
