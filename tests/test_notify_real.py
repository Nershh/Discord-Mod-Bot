"""Live alerts as the real discord.py sees them: the command's shape, real embeds, and the optional keys in the settings."""

import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot import notify_engine as engine  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.cogs.notify import alert_content, alert_embed  # noqa: E402
from modbot.command_folds import find_command  # noqa: E402
from modbot.config import Config  # noqa: E402

UC = "UCabcdefghijklmnopqrstuv"


class NotifyWithRealLibrary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.tree = self.bot.tree
        self.cog = self.bot.get_cog("Notify")
        self.group = find_command(self.tree, "notify")

    async def asyncTearDown(self):
        await self.bot.close()

    def sub(self, name):
        return next(c for c in self.group.commands if c.name == name)

    def test_the_whole_group_is_for_people_who_can_manage_the_server(self):
        self.assertIsInstance(self.group, app_commands.Group)
        self.assertTrue(self.group.guild_only)
        self.assertTrue(self.group.default_permissions.manage_guild)
        for command in self.group.commands:
            self.assertTrue(command.checks, f"/notify {command.name} has no permission check at runtime")

    def test_the_subcommands(self):
        self.assertEqual(sorted(c.name for c in self.group.commands), ["add", "check", "list", "off", "remove", "setup"])
        for command in self.group.commands:
            self.assertTrue(1 <= len(command.description) <= 100, command.name)

    def test_add_offers_the_three_platforms(self):
        options = {p.name: p for p in self.sub("add").parameters}
        self.assertEqual(list(options), ["platform", "channel"])
        self.assertEqual([(c.name, c.value) for c in options["platform"].choices],
                         [("YouTube (uploads and live)", "youtube"), ("Twitch (live)", "twitch"), ("Kick (live)", "kick")])
        self.assertTrue(options["platform"].required and options["channel"].required)
        self.assertEqual((options["channel"].min_value, options["channel"].max_value), (1, 200))
        for parameter in options.values():
            self.assertTrue(parameter.description and len(parameter.description) <= 100, parameter.name)
            self.assertFalse(parameter.description.endswith("…"), parameter.name)

    def test_remove_picks_from_the_followed_creators(self):
        creator = next(p for p in self.sub("remove").parameters if p.name == "creator")
        self.assertTrue(creator.autocomplete)
        self.assertTrue(creator.required)

    async def test_the_remove_menu_with_real_choices(self):
        await self.bot.db.set_json(77, engine.NOTIFY_KEY, {"feeds": [
            engine.new_feed("twitch", "shroud", "Shroud"), engine.new_feed("youtube", UC, "Cool Channel"),
            engine.new_feed("kick", "x" * 90, "N" * 150)]})
        interaction = SimpleNamespace(guild=SimpleNamespace(id=77))
        choices = await self.cog.notify_remove_autocomplete(interaction, "")
        self.assertEqual(len(choices), 3)
        for choice in choices:
            self.assertIsInstance(choice, app_commands.Choice)
            self.assertLessEqual(len(choice.name), 100)
            self.assertLessEqual(len(choice.value), 100)
        self.assertEqual(choices[0].value, "twitch:shroud")
        self.assertEqual([c.value for c in await self.cog.notify_remove_autocomplete(interaction, "cool")], [f"youtube:{UC}"])
        self.assertEqual(await self.cog.notify_remove_autocomplete(SimpleNamespace(guild=None), ""), [])

    def test_real_embeds_are_valid(self):
        feed = engine.new_feed("twitch", "shroud", "N" * 400)
        stream = engine.Stream(id="1", title="t" * 2000, url="https://www.twitch.tv/shroud", name="x", game="g" * 500, viewers=12,
                               thumbnail="https://img/x.jpg", started=datetime(2026, 10, 12, 10, tzinfo=timezone.utc))
        embed = alert_embed(feed, engine.Event("live", stream=stream), 1_700_000_000)
        self.assertIsInstance(embed, discord.Embed)
        self.assertLessEqual(len(embed), 6000)
        self.assertLessEqual(len(embed.title), 256)
        self.assertLessEqual(len(embed.description), 4096)
        self.assertEqual(embed.image.url, "https://img/x.jpg?t=1700000000")
        self.assertEqual(embed.timestamp, datetime(2026, 10, 12, 10, tzinfo=timezone.utc))
        self.assertEqual(embed.colour.value, 0x9146FF)

        video = engine.Video(id="abcdefghijk", title="v" * 1000, url=engine.watch_url("abcdefghijk"),
                             published=datetime(2026, 10, 12, 9, tzinfo=timezone.utc), thumbnail="https://img/v.jpg")
        embed = alert_embed(engine.new_feed("youtube", UC, "Cool"), engine.Event("upload", video=video), 1)
        self.assertLessEqual(len(embed), 6000)
        self.assertEqual(embed.url, video.url)

    def test_the_ping_text_uses_a_real_roles_mention_format(self):
        role = SimpleNamespace(mention="<@&123456789012345678>")
        text = alert_content(role, engine.new_feed("kick", "xqc", "xQc"), engine.Event("live", stream=engine.Stream(id="1")))
        self.assertTrue(text.startswith("<@&123456789012345678> "))

    async def test_the_cog_starts_and_stops_its_loop(self):
        self.assertIn(self.cog.check_loop.seconds, (240.0, 240))
        self.assertFalse(self.cog.check_loop.is_running())


class Settings(unittest.TestCase):
    KEYS = {"YOUTUBE_API_KEY": "yt-key", "TWITCH_CLIENT_ID": "tw-id", "TWITCH_CLIENT_SECRET": "tw-secret",
            "KICK_CLIENT_ID": "k-id", "KICK_CLIENT_SECRET": "k-secret"}

    def load(self, env):
        with mock.patch.dict(os.environ, {"DISCORD_TOKEN": "tok", "DEV_GUILD_ID": "", **env}, clear=False), \
                mock.patch("modbot.config.load_dotenv"):
            for name in self.KEYS:
                if name not in env:
                    os.environ.pop(name, None)
            return Config.from_env()

    def test_the_keys_are_optional(self):
        config = self.load({})
        self.assertEqual((config.youtube_api_key, config.twitch_client_id, config.twitch_client_secret,
                          config.kick_client_id, config.kick_client_secret), ("", "", "", "", ""))

    def test_the_keys_are_read_and_trimmed(self):
        config = self.load({name: f"  {value}  " for name, value in self.KEYS.items()})
        self.assertEqual((config.youtube_api_key, config.twitch_client_id, config.twitch_client_secret,
                          config.kick_client_id, config.kick_client_secret), tuple(self.KEYS.values()))

    def test_secrets_never_show_up_when_the_settings_are_printed(self):
        text = repr(self.load(self.KEYS))
        for value in [*self.KEYS.values(), "tok"]:
            self.assertNotIn(value, text)

    def test_an_empty_line_in_the_env_file_means_no_key(self):
        self.assertEqual(self.load({"TWITCH_CLIENT_ID": "", "TWITCH_CLIENT_SECRET": "   "}).twitch_client_secret, "")


if __name__ == "__main__":
    unittest.main()
