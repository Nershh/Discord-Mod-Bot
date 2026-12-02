"""The link to the small appeals server: checked, saved, put in the ban message, and made by `/config appeals prepare`."""

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from test_v10_features import BotCase, http_error, make_guild, make_interaction, make_text_channel, make_user  # noqa: E402

from modbot.actions import ModActions  # noqa: E402
from modbot.cogs import appeals as appeals_module  # noqa: E402
from modbot.utils import ModError  # noqa: E402

LINK = "https://discord.gg/abc123"


class ParseTests(unittest.TestCase):
    def test_real_invite_links_in_their_usual_forms(self):
        for text in ("https://discord.gg/abc123", "discord.gg/abc123", "http://www.discord.gg/abc123/", "  <https://discord.gg/abc123>  ",
                     "https://discord.com/invite/abc123", "https://discordapp.com/invite/abc123", "HTTPS://DISCORD.GG/abc123"):
            self.assertEqual(appeals_module.parse_invite(text), LINK, text)
        self.assertEqual(appeals_module.parse_invite("https://discord.gg/a-b-c"), "https://discord.gg/a-b-c")

    def test_anything_else_is_refused(self):
        for text in (None, "", "   ", "abc123", "https://discord.gg/", "https://discord.gg/a", "https://discord.gg/abc 123", "https://discord.gg/abc123?x=1",
                     "https://example.com/discord.gg/abc123", "https://discord.gg.evil.com/abc123", "https://notdiscord.gg/abc123",
                     "javascript:alert(1)", "https://discord.com/channels/1/2", "https://discord.gg/abc123 and more", "https://discord.gg/" + "a" * 40):
            self.assertEqual(appeals_module.parse_invite(text), "", text)

    def test_the_stored_settings_cannot_carry_a_foreign_link(self):
        self.assertEqual(appeals_module.merge({"invite": "https://evil.example/x", "home_id": 5}), {**appeals_module.DEFAULT, "invite": "", "home_id": 0})
        self.assertEqual(appeals_module.merge({"invite": 12}), appeals_module.DEFAULT)
        self.assertEqual(appeals_module.merge({"invite": LINK, "home_id": "x"})["home_id"], 0)
        kept = appeals_module.merge({"invite": "discord.gg/abc123", "home_id": "77"})
        self.assertEqual((kept["invite"], kept["home_id"]), (LINK, 77))
        self.assertEqual(appeals_module.merge(None)["invite"], "")  # an old stored setting without the new keys still works
        self.assertEqual(appeals_module.merge({"enabled": True, "channel_id": 4})["invite"], "")

    def test_the_steps_name_the_word_and_the_link(self):
        text = appeals_module.appeal_steps(LINK)
        self.assertIn("appeal", text)
        self.assertIn(LINK, text)


class InviteCase(BotCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bot._connection.user = SimpleNamespace(id=999, mention="<@999>")
        self.cog = self.bot.get_cog("Appeals")
        self.channel = make_text_channel(80)
        self.home = self.add(make_guild(1, "Home", {80: self.channel}))
        self.small = make_guild(2, "Appeals")
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=2), expires_at=None))

    def reply(self, interaction):
        return interaction.response.send_message.await_args.args[0]


class CheckInviteTests(InviteCase):
    async def test_a_good_link_to_a_server_the_bot_is_in(self):
        self.add(self.small)
        url, home, warnings = await self.cog.check_invite(self.home, "<discord.gg/abc123>")
        self.assertEqual((url, home, warnings), (LINK, 2, []))
        self.bot.fetch_invite.assert_awaited_once()
        self.assertEqual(self.bot.fetch_invite.await_args.args[0], LINK)

    async def test_a_server_the_bot_is_not_in_yet_is_a_warning_not_a_refusal(self):
        url, home, warnings = await self.cog.check_invite(self.home, LINK)
        self.assertEqual(home, 2)
        self.assertEqual(len(warnings), 1)
        self.assertIn("not in that server", warnings[0])

    async def test_a_link_that_runs_out_is_a_warning(self):
        self.add(self.small)
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(
            guild=SimpleNamespace(id=2), expires_at=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)))
        _, _, warnings = await self.cog.check_invite(self.home, LINK)
        self.assertEqual(len(warnings), 1)
        self.assertIn("stops working", warnings[0])

    async def test_the_same_server_is_refused_because_the_banned_cannot_join_it(self):
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=1), expires_at=None))
        with self.assertRaisesRegex(ModError, "different"):
            await self.cog.check_invite(self.home, LINK)

    async def test_a_link_that_is_not_for_a_server_is_refused(self):
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=None, expires_at=None))
        with self.assertRaisesRegex(ModError, "doesn't lead to a server"):
            await self.cog.check_invite(self.home, LINK)

    async def test_what_is_not_a_link_never_reaches_discord(self):
        with self.assertRaisesRegex(ModError, "doesn't look like"):
            await self.cog.check_invite(self.home, "https://evil.example/x")
        self.bot.fetch_invite.assert_not_awaited()

    async def test_a_dead_link_and_a_failing_lookup_are_said_plainly(self):
        self.bot.fetch_invite = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        with self.assertRaisesRegex(ModError, "doesn't exist"):
            await self.cog.check_invite(self.home, LINK)
        self.bot.fetch_invite = AsyncMock(side_effect=http_error(discord.HTTPException, 500))
        with self.assertRaisesRegex(ModError, "couldn't check"):
            await self.cog.check_invite(self.home, LINK)


class CommandTests(InviteCase):
    async def test_setup_with_a_link_saves_both(self):
        self.add(self.small)
        interaction = make_interaction(self.home)
        await self.cog.setup.callback(self.cog, interaction, self.channel, 5, "discord.gg/abc123")
        config = await self.cog.config(1)
        self.assertEqual((config["enabled"], config["channel_id"], config["cooldown_days"], config["invite"], config["home_id"]), (True, 80, 5, LINK, 2))
        self.assertIn("ban message carries your link", self.reply(interaction))

    async def test_setup_with_a_bad_link_saves_nothing(self):
        interaction = make_interaction(self.home)
        with self.assertRaises(ModError):
            await self.cog.setup.callback(self.cog, interaction, self.channel, 5, "https://evil.example/x")
        self.assertEqual(await self.cog.config(1), appeals_module.DEFAULT)

    async def test_setup_without_a_link_points_to_the_easy_fix(self):
        interaction = make_interaction(self.home)
        await self.cog.setup.callback(self.cog, interaction, self.channel, 7)
        self.assertIn("/config appeals prepare", self.reply(interaction))

    async def test_a_later_setup_keeps_the_saved_link(self):
        self.add(self.small)
        await self.cog.setup.callback(self.cog, make_interaction(self.home), self.channel, 7, LINK)
        interaction = make_interaction(self.home)
        await self.cog.setup.callback(self.cog, interaction, self.channel, 3)
        self.assertEqual((await self.cog.config(1))["invite"], LINK)
        self.assertIn("carries your link", self.reply(interaction))

    async def test_the_invite_command_sets_and_removes(self):
        self.add(self.small)
        interaction = make_interaction(self.home)
        await self.cog.invite_cmd.callback(self.cog, interaction, LINK)
        config = await self.cog.config(1)
        self.assertEqual((config["invite"], config["home_id"]), (LINK, 2))
        self.assertIn("once appeals are on", self.reply(interaction))
        await self.cog.invite_cmd.callback(self.cog, make_interaction(self.home), None)
        config = await self.cog.config(1)
        self.assertEqual((config["invite"], config["home_id"]), ("", 0))

    async def test_the_invite_command_says_when_the_bot_is_not_in_that_server(self):
        interaction = make_interaction(self.home)
        await self.cog.invite_cmd.callback(self.cog, interaction, LINK)
        self.assertIn("not in that server", self.reply(interaction))

    async def test_status_shows_the_link_and_whether_the_bot_is_in_it(self):
        interaction = make_interaction(self.home)
        await self.cog.status.callback(self.cog, interaction)
        field = {f.name: f.value for f in interaction.response.send_message.await_args.kwargs["embed"].fields}["Appeals server"]
        self.assertIn("/config appeals prepare", field)
        await self.cog.invite_cmd.callback(self.cog, make_interaction(self.home), LINK)  # saved while the bot is not in it
        interaction = make_interaction(self.home)
        await self.cog.status.callback(self.cog, interaction)
        field = {f.name: f.value for f in interaction.response.send_message.await_args.kwargs["embed"].fields}["Appeals server"]
        self.assertIn(LINK, field)
        self.assertIn("not", field)
        self.add(self.small)
        interaction = make_interaction(self.home)
        await self.cog.status.callback(self.cog, interaction)
        field = {f.name: f.value for f in interaction.response.send_message.await_args.kwargs["embed"].fields}["Appeals server"]
        self.assertIn("Appeals", field)
        self.assertNotIn("not", field)


class BanMessageTests(InviteCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.actions = ModActions(self.bot)
        self.person = make_user(5)

    async def sent(self, action="ban"):
        self.person.send.reset_mock()
        await self.actions._notify(self.home, self.person, action, "being rude")
        return self.person.send.await_args.kwargs["embed"]

    async def test_with_a_link_the_message_says_what_to_do_and_carries_it(self):
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80, "invite": LINK, "home_id": 2})
        embed = await self.sent()
        fields = {f.name: f.value for f in embed.fields}
        self.assertIn(LINK, fields["How to appeal"])
        self.assertIn("appeal", fields["How to appeal"])
        self.assertIsNone(embed.footer.text)
        self.assertIn("being rude", fields["Reason"])

    async def test_without_a_link_it_is_the_old_footer(self):
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80})
        embed = await self.sent()
        self.assertIn("appeal", embed.footer.text)
        self.assertNotIn("How to appeal", [f.name for f in embed.fields])

    async def test_a_temporary_ban_gets_it_too_and_other_actions_do_not(self):
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80, "invite": LINK, "home_id": 2})
        self.assertIn("How to appeal", [f.name for f in (await self.sent("tempban")).fields])
        for action in ("kick", "warn", "timeout"):
            embed = await self.sent(action)
            self.assertNotIn("How to appeal", [f.name for f in embed.fields], action)
            self.assertIsNone(embed.footer.text, action)

    async def test_appeals_off_means_no_link_even_if_one_is_saved(self):
        await self.cog.save_config(1, {"enabled": False, "channel_id": 80, "invite": LINK, "home_id": 2})
        embed = await self.sent()
        self.assertNotIn("How to appeal", [f.name for f in embed.fields])
        self.assertIsNone(embed.footer.text)

    async def test_a_failure_in_the_appeals_part_never_stops_the_message(self):
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80, "invite": LINK, "home_id": 2})
        self.cog.steps_for = AsyncMock(side_effect=RuntimeError("boom"))
        embed = await self.sent()
        self.assertIn("being rude", {f.name: f.value for f in embed.fields}["Reason"])


class PrepareTests(InviteCase):
    """/config appeals prepare, run inside the small server."""

    def small_server(self, others=2, members=1, existing=None):
        guild = make_guild(2, "Appeals")
        guild.member_count = members
        guild.default_role = MagicMock(name="everyone")
        guild.me = MagicMock(name="me")
        self.new_channel = make_text_channel(500)
        self.new_channel.name = appeals_module.HELP_CHANNEL
        self.new_channel.mention = "<#500>"
        self.new_channel.edit = AsyncMock()
        self.new_channel.create_invite = AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/NEWCODE"))
        guild.create_text_channel = AsyncMock(return_value=self.new_channel)
        self.others = []
        for number in range(others):
            other = make_text_channel(600 + number)
            other.name = f"general{number}"
            other.set_permissions = AsyncMock()
            self.others.append(other)
        guild.text_channels = [existing] if existing else []
        guild.channels = [*self.others, *([existing] if existing else [])]
        return guild

    def say(self, interaction):
        return interaction.response.send_message.await_args.args[0]

    async def test_it_makes_the_read_only_channel_the_help_message_and_the_link(self):
        guild = self.small_server()
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction)
        args = guild.create_text_channel.await_args
        self.assertEqual(args.args[0], appeals_module.HELP_CHANNEL)
        overwrites = args.kwargs["overwrites"]
        everyone, me = overwrites[guild.default_role], overwrites[guild.me]
        self.assertEqual((everyone.view_channel, everyone.read_message_history), (True, True))
        for denied in ("send_messages", "add_reactions", "create_public_threads", "create_private_threads", "send_messages_in_threads",
                       "use_application_commands", "attach_files", "embed_links"):
            self.assertIs(getattr(everyone, denied), False, denied)
        self.assertEqual((me.view_channel, me.send_messages, me.embed_links), (True, True, True))
        help_embed = self.new_channel.send.await_args.kwargs["embed"]
        self.assertIn("<@999>", help_embed.description)
        self.assertIn("appeal", help_embed.description)
        self.new_channel.create_invite.assert_awaited_once()
        self.assertEqual((self.new_channel.create_invite.await_args.kwargs["max_age"], self.new_channel.create_invite.await_args.kwargs["max_uses"]), (0, 0))
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        text = self.say(interaction)
        self.assertIn("https://discord.gg/NEWCODE", text)
        self.assertIn("/config appeals invite link:https://discord.gg/NEWCODE", text)

    async def test_the_other_channels_are_hidden_from_newcomers(self):
        guild = self.small_server(others=3)
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction)
        for other in self.others:
            other.set_permissions.assert_awaited_once()
            self.assertIs(other.set_permissions.await_args.args[0], guild.default_role)
            self.assertIs(other.set_permissions.await_args.kwargs["view_channel"], False)
        self.assertIn("3 other channel", self.say(interaction))

    async def test_a_channel_that_cannot_be_hidden_is_named_and_the_rest_still_works(self):
        guild = self.small_server(others=2)
        self.others[0].set_permissions = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction)
        text = self.say(interaction)
        self.assertIn("couldn't hide", text)
        self.assertIn("#general0", text)
        self.assertIn("discord.gg/NEWCODE", text)
        self.others[1].set_permissions.assert_awaited_once()

    async def test_without_locking_it_only_names_the_open_channels(self):
        guild = self.small_server(others=2)
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction, False)
        for other in self.others:
            other.set_permissions.assert_not_awaited()
        self.assertIn("#general0", self.say(interaction))
        self.assertIn("still see", self.say(interaction))

    async def test_running_it_again_reuses_the_channel(self):
        existing = make_text_channel(500)
        existing.name = appeals_module.HELP_CHANNEL
        existing.mention = "<#500>"
        existing.edit = AsyncMock()
        existing.create_invite = AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/NEWCODE"))
        guild = self.small_server(existing=existing)
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction)
        guild.create_text_channel.assert_not_awaited()
        existing.edit.assert_awaited_once()
        existing.send.assert_not_awaited()  # the help message is not posted twice
        existing.create_invite.assert_awaited_once()
        self.assertEqual(existing.create_invite.await_args.kwargs["unique"], False)  # the same link comes back

    async def test_the_channel_itself_is_never_hidden(self):
        existing = make_text_channel(500)
        existing.name = appeals_module.HELP_CHANNEL
        existing.mention = "<#500>"
        existing.edit = AsyncMock()
        existing.set_permissions = AsyncMock()
        existing.create_invite = AsyncMock(return_value=SimpleNamespace(url="https://discord.gg/NEWCODE"))
        guild = self.small_server(others=1, existing=existing)
        await self.cog.prepare.callback(self.cog, make_interaction(guild))
        existing.set_permissions.assert_not_awaited()
        self.others[0].set_permissions.assert_awaited_once()

    async def test_it_refuses_in_the_server_where_bans_are_decided(self):
        guild = self.small_server()
        await self.cog.save_config(2, {"enabled": True, "channel_id": 5})
        with self.assertRaisesRegex(ModError, "different, small server"):
            await self.cog.prepare.callback(self.cog, make_interaction(guild))
        guild.create_text_channel.assert_not_awaited()
        for other in self.others:
            other.set_permissions.assert_not_awaited()

    async def test_it_does_not_hide_the_channels_of_a_big_server(self):
        guild = self.small_server(members=appeals_module.MAX_LOCK_MEMBERS + 1)
        with self.assertRaisesRegex(ModError, "doesn't look like a server only for appeals"):
            await self.cog.prepare.callback(self.cog, make_interaction(guild))
        for other in self.others:
            other.set_permissions.assert_not_awaited()
        interaction = make_interaction(guild)
        await self.cog.prepare.callback(self.cog, interaction, False)  # without hiding anything it is allowed
        self.assertIn("discord.gg/NEWCODE", self.say(interaction))

    async def test_the_link_it_shows_is_accepted_by_the_invite_command(self):
        self.add(self.small)
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=2), expires_at=None))
        guild = self.small_server()
        await self.cog.prepare.callback(self.cog, make_interaction(guild))
        shown = self.new_channel.create_invite.return_value.url
        interaction = make_interaction(self.home)
        await self.cog.invite_cmd.callback(self.cog, interaction, shown)
        self.assertEqual((await self.cog.config(1))["invite"], shown)


if __name__ == "__main__":
    unittest.main()
