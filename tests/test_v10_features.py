"""The shared ban list, modmail and ban appeals, run against the real cogs with pretend Discord objects."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.cogs import appeals as appeals_module  # noqa: E402
from modbot.cogs import modmail as modmail_module  # noqa: E402
from modbot.cogs import netban as netban_module  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.utils import ModError  # noqa: E402


def http_error(cls, status):
    return cls(SimpleNamespace(status=status, reason="x"), "x")


def make_guild(guild_id=1, name="Home", channels=None, members=()):
    guild = MagicMock(spec=discord.Guild)
    guild.id, guild.name = guild_id, name
    guild.me = MagicMock()
    guild.default_role = MagicMock()
    channels = channels or {}
    guild.get_channel = lambda cid: channels.get(cid)
    guild.get_channel_or_thread = lambda cid: channels.get(cid)
    guild.get_member = lambda uid: SimpleNamespace(id=uid, joined_at=None) if uid in members else None
    guild.get_role = lambda rid: None
    guild.get_thread = lambda tid: channels.get(tid)
    guild.fetch_ban = AsyncMock(side_effect=http_error(discord.NotFound, 404))
    guild.unban = AsyncMock()
    return guild


def make_text_channel(channel_id):
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.send = AsyncMock()
    channel.create_thread = AsyncMock()
    permissions = discord.Permissions.all()
    channel.permissions_for = lambda who: permissions
    return channel


def make_thread(thread_id):
    thread = MagicMock(spec=discord.Thread)
    thread.id = thread_id
    thread.archived = False
    thread.send = AsyncMock()
    thread.edit = AsyncMock()
    return thread


def make_user(user_id=5, name="person"):
    user = MagicMock(spec=discord.User)
    user.id, user.name, user.display_name, user.bot = user_id, name, name, False
    user.mention = f"<@{user_id}>"
    user.display_avatar = SimpleNamespace(url="http://x/a.png")
    user.created_at = discord.utils.utcnow()
    user.send = AsyncMock()
    return user


def make_interaction(guild, user=None, permissions=None):
    interaction = MagicMock()
    interaction.guild = guild
    interaction.user = user or make_user(9, "staff")
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    interaction.response.is_done = lambda: False
    interaction.followup.send = AsyncMock()
    return interaction


class BotCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.bot.actions = SimpleNamespace(ban=AsyncMock(), unban=AsyncMock(), timeout=AsyncMock(), warn=AsyncMock())
        self.guilds = {}
        patcher = patch.object(ModBot, "guilds", new_callable=PropertyMock, side_effect=lambda: list(self.guilds.values()))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bot.get_guild = lambda guild_id: self.guilds.get(guild_id)
        self.bot._connection.user = SimpleNamespace(id=999)

    async def asyncTearDown(self):
        await self.bot.close()

    def add(self, guild):
        self.guilds[guild.id] = guild
        return guild


# --------------------------------------------------------------------------- the shared ban list


class NetBanTests(BotCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("NetBan")
        self.alerts = make_text_channel(50)
        self.here = self.add(make_guild(1, "Here", {50: self.alerts}))
        self.there = self.add(make_guild(2, "There"))

    async def share(self, guild_id=1, **settings):
        await self.cog.save_config(guild_id, {"share": True, **settings})

    def test_settings_are_made_safe(self):
        self.assertEqual(netban_module.merge(None), {"mode": "off", "share": False, "channel_id": 0})
        self.assertEqual(netban_module.merge({"mode": "nonsense", "share": 1, "channel_id": "7", "extra": 1})["mode"], "off")
        self.assertTrue(netban_module.merge({"share": 1})["share"])
        self.assertEqual(netban_module.merge({"channel_id": "7"})["channel_id"], 7)

    async def test_a_ban_in_a_sharing_server_goes_on_the_list_without_the_moderators_tag(self):
        await self.share()
        self.here.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason="[Mod (9)] posting scams"))
        await self.cog.on_member_ban(self.here, make_user(77))
        entry = await self.bot.db.netban_get(77)
        self.assertEqual((entry.reason, entry.source_guild_id), ("posting scams", 1))

    async def test_a_ban_without_a_reason_still_goes_on(self):
        await self.share()
        self.here.fetch_ban = AsyncMock(side_effect=http_error(discord.HTTPException, 500))
        await self.cog.on_member_ban(self.here, make_user(77))
        self.assertEqual((await self.bot.db.netban_get(77)).reason, "Banned in another server")

    async def test_nothing_is_shared_unless_the_server_chose_to(self):
        await self.cog.on_member_ban(self.here, make_user(77))
        self.assertIsNone(await self.bot.db.netban_get(77))

    async def test_bots_temporary_bans_and_softbans_are_not_shared(self):
        await self.share()
        bot_user = make_user(78)
        bot_user.bot = True
        await self.cog.on_member_ban(self.here, bot_user)
        self.bot.quiet_ban(1, 79)
        await self.cog.on_member_ban(self.here, make_user(79))
        self.assertIsNone(await self.bot.db.netban_get(78))
        self.assertIsNone(await self.bot.db.netban_get(79))
        await self.cog.on_member_ban(self.here, make_user(79))  # the marker is used up: a later real ban is shared
        self.assertIsNotNone(await self.bot.db.netban_get(79))

    async def test_an_unban_in_the_server_that_added_them_takes_them_off(self):
        await self.bot.db.netban_add(77, "x", 1)
        await self.cog.on_member_unban(self.there, make_user(77))
        self.assertIsNotNone(await self.bot.db.netban_get(77))  # another server's unban changes nothing
        await self.cog.on_member_unban(self.here, make_user(77))
        self.assertIsNone(await self.bot.db.netban_get(77))

    def member(self, user_id=77, guild=None):
        member = MagicMock(spec=discord.Member)
        member.id, member.bot, member.guild = user_id, False, guild or self.there
        member.mention = f"<@{user_id}>"
        return member

    async def test_joining_with_the_mode_off_does_nothing(self):
        await self.bot.db.netban_add(77, "scam", 1)
        await self.cog.on_member_join(self.member())
        self.alerts.send.assert_not_awaited()
        self.bot.actions.ban.assert_not_awaited()

    async def test_the_alert_mode_tells_the_staff_and_does_not_ban(self):
        await self.bot.db.netban_add(77, "scam", 1)
        channel = make_text_channel(60)
        self.there.get_channel = lambda cid: channel if cid == 60 else None
        await self.cog.save_config(2, {"mode": "alert", "channel_id": 60})
        await self.cog.on_member_join(self.member())
        channel.send.assert_awaited_once()
        embed = channel.send.await_args.kwargs["embed"]
        self.assertIn("scam", str(embed.to_dict()))
        self.assertIn("Here", str(embed.to_dict()))  # the server that banned them
        self.bot.actions.ban.assert_not_awaited()

    async def test_the_ban_mode_bans_and_says_so(self):
        await self.bot.db.netban_add(77, "scam", 1)
        channel = make_text_channel(60)
        self.there.get_channel = lambda cid: channel if cid == 60 else None
        await self.cog.save_config(2, {"mode": "ban", "channel_id": 60})
        member = self.member()
        await self.cog.on_member_join(member)
        self.bot.actions.ban.assert_awaited_once()
        self.assertIn("Shared ban list", self.bot.actions.ban.await_args.args[3])
        self.assertIn("banned automatically", channel.send.await_args.kwargs["embed"].footer.text)

    async def test_a_failed_ban_is_reported_not_hidden(self):
        await self.bot.db.netban_add(77, "scam", 1)
        channel = make_text_channel(60)
        self.there.get_channel = lambda cid: channel if cid == 60 else None
        await self.cog.save_config(2, {"mode": "ban", "channel_id": 60})
        self.bot.actions.ban = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        await self.cog.on_member_join(self.member())
        self.assertIn("could not", channel.send.await_args.kwargs["embed"].footer.text)

    async def test_people_who_are_not_on_the_list_bots_and_the_own_server_are_ignored(self):
        await self.cog.save_config(2, {"mode": "ban"})
        await self.cog.on_member_join(self.member(78))  # not on the list
        await self.bot.db.netban_add(77, "scam", 2)
        await self.cog.on_member_join(self.member(77))  # banned by this very server
        bot_member = self.member(79)
        bot_member.bot = True
        await self.bot.db.netban_add(79, "x", 1)
        await self.cog.on_member_join(bot_member)
        self.bot.actions.ban.assert_not_awaited()

    async def test_the_commands(self):
        interaction = make_interaction(self.here)
        user = make_user(77)
        await self.cog.add.callback(self.cog, interaction, user, "scamming people")
        self.assertIsNotNone(await self.bot.db.netban_get(77))
        with self.assertRaises(ModError):  # not yourself
            await self.cog.add.callback(self.cog, interaction, interaction.user, "x")
        # another server may not take them off; the server that put them there may
        other = make_interaction(self.there)
        self.bot.is_owner = AsyncMock(return_value=False)
        with self.assertRaises(ModError):
            await self.cog.remove.callback(self.cog, other, user)
        await self.cog.remove.callback(self.cog, interaction, user)
        self.assertIsNone(await self.bot.db.netban_get(77))
        with self.assertRaises(ModError):
            await self.cog.remove.callback(self.cog, interaction, user)

    async def test_the_owner_may_take_anybody_off(self):
        await self.bot.db.netban_add(77, "x", 1)
        self.bot.is_owner = AsyncMock(return_value=True)
        await self.cog.remove.callback(self.cog, make_interaction(self.there), make_user(77))
        self.assertIsNone(await self.bot.db.netban_get(77))

    async def test_setup_needs_a_choice_and_a_channel_the_bot_can_use(self):
        interaction = make_interaction(self.here)
        with self.assertRaises(ModError):
            await self.cog.setup.callback(self.cog, interaction)
        await self.cog.setup.callback(self.cog, interaction, mode="alert", share=True, channel=self.alerts)
        config = await self.cog.config(1)
        self.assertEqual((config["mode"], config["share"], config["channel_id"]), ("alert", True, 50))
        mute = make_text_channel(61)
        mute.permissions_for = lambda who: discord.Permissions.none()
        with self.assertRaises(ModError):
            await self.cog.setup.callback(self.cog, interaction, channel=mute)

    async def test_status_check_and_list_answer(self):
        interaction = make_interaction(self.here)
        await self.cog.status.callback(self.cog, interaction)
        self.assertIn("embed", interaction.response.send_message.await_args.kwargs)
        interaction = make_interaction(self.here)
        await self.cog.check.callback(self.cog, interaction, make_user(77))
        self.assertIn("not on", interaction.response.send_message.await_args.args[0])
        await self.bot.db.netban_add(77, "x", 1)
        interaction = make_interaction(self.here)
        await self.cog.check.callback(self.cog, interaction, make_user(77))
        self.assertIn("embed", interaction.response.send_message.await_args.kwargs)
        interaction = make_interaction(self.here)
        await self.cog.list_.callback(self.cog, interaction)
        self.assertIn("embed", interaction.response.send_message.await_args.kwargs)


class QuietBanTests(BotCase):
    async def test_a_marker_works_once_and_runs_out(self):
        self.bot.quiet_ban(1, 5, seconds=60)
        self.assertTrue(self.bot.take_quiet_ban(1, 5))
        self.assertFalse(self.bot.take_quiet_ban(1, 5))
        self.bot.quiet_ban(1, 6, seconds=-1)
        self.assertFalse(self.bot.take_quiet_ban(1, 6))


# --------------------------------------------------------------------------- modmail


class ModmailHelperTests(unittest.TestCase):
    def test_settings(self):
        self.assertEqual(modmail_module.merge(None)["blocked"], [])
        config = modmail_module.merge({"enabled": 1, "channel_id": "5", "blocked": ["1", "x", 3], "junk": 1})
        self.assertEqual((config["enabled"], config["channel_id"], config["blocked"]), (True, 5, [1, 3]))
        self.assertEqual(len(modmail_module.merge({"blocked": list(range(1000))})["blocked"]), modmail_module.MAX_BLOCKED)

    def test_notes(self):
        self.assertTrue(modmail_module.is_note("// only for us"))
        self.assertTrue(modmail_module.is_note("  //x"))
        self.assertFalse(modmail_module.is_note("hello // there"))

    def test_the_text_of_a_message_links_attachments(self):
        message = SimpleNamespace(content=" hi ", attachments=[SimpleNamespace(url="http://x/a.png")], stickers=[SimpleNamespace(name="wave")])
        self.assertEqual(modmail_module.message_text(message), "hi\nhttp://x/a.png\n[sticker: wave]")
        self.assertEqual(modmail_module.message_text(SimpleNamespace(content="", attachments=[], stickers=[])), "")
        self.assertLessEqual(len(modmail_module.message_text(SimpleNamespace(content="x" * 9000, attachments=[], stickers=[]))), 3800)


class ModmailTests(BotCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Modmail")
        self.staff_channel = make_text_channel(70)
        self.thread = make_thread(900)
        self.staff_channel.create_thread = AsyncMock(return_value=self.thread)
        self.guild = self.add(make_guild(1, "Home", {70: self.staff_channel, 900: self.thread}, members=(5,)))
        self.cog_config = {"enabled": True, "channel_id": 70}
        await self.cog.save_config(1, self.cog_config)
        self.person = make_user(5)

    def dm(self, text="hello staff", user=None):
        message = MagicMock()
        message.author = user or self.person
        message.content = text
        message.attachments, message.stickers = [], []
        message.guild = None
        message.webhook_id = None
        message.channel = MagicMock()
        message.channel.send = AsyncMock()
        message.add_reaction = AsyncMock()
        return message

    async def test_a_first_message_opens_a_thread_and_arrives_in_it(self):
        message = self.dm()
        await self.cog.from_person(message)
        self.staff_channel.create_thread.assert_awaited_once()
        self.assertEqual(await self.bot.db.modmail_for_user(5), [(900, 1)])
        sent = [call.kwargs.get("embed") for call in self.thread.send.await_args_list]
        self.assertTrue(any(embed is not None and "hello staff" in (embed.description or "") for embed in sent))
        message.channel.send.assert_awaited_once()  # "your message was sent"
        message.add_reaction.assert_awaited_with("✅")

    async def test_later_messages_go_into_the_same_thread(self):
        await self.cog.from_person(self.dm("one"))
        await self.cog.from_person(self.dm("two"))
        self.staff_channel.create_thread.assert_awaited_once()
        texts = [call.kwargs["embed"].description for call in self.thread.send.await_args_list if call.kwargs.get("embed") and call.kwargs["embed"].description]
        self.assertEqual(texts, ["one", "two"])

    async def test_nobody_gets_a_conversation_when_modmail_is_off_or_they_are_blocked_or_not_a_member(self):
        await self.cog.save_config(1, {"enabled": False, "channel_id": 70})
        await self.cog.from_person(self.dm())
        await self.cog.save_config(1, {"enabled": True, "channel_id": 70, "blocked": [5]})
        await self.cog.from_person(self.dm())
        await self.cog.save_config(1, self.cog_config)
        await self.cog.from_person(self.dm(user=make_user(6)))  # does not share the server
        self.staff_channel.create_thread.assert_not_awaited()

    async def test_two_servers_means_the_person_is_asked_which(self):
        other = self.add(make_guild(2, "Other", {71: make_text_channel(71)}, members=(5,)))
        await self.cog.save_config(2, {"enabled": True, "channel_id": 71})
        message = self.dm()
        await self.cog.from_person(message)
        self.assertEqual(type(message.channel.send.await_args.kwargs["view"]).__name__, "ChooseServer")  # (the bot loads its own copy of the module)
        self.staff_channel.create_thread.assert_not_awaited()
        view = message.channel.send.await_args.kwargs["view"]
        self.assertEqual({o.value for o in view.select.options}, {"1", "2"})
        del other

    async def test_the_choice_opens_the_thread_in_that_server(self):
        message = self.dm()
        await self.cog.start(message, 1)
        self.assertEqual(await self.bot.db.modmail_for_user(5), [(900, 1)])

    async def test_two_new_conversations_in_a_row_are_slowed_down(self):
        await self.cog.start(self.dm(), 1)
        await self.bot.db.modmail_close(900)
        second = self.dm()
        await self.cog.start(second, 1)
        self.assertIn("wait", second.channel.send.await_args.args[0])
        self.assertEqual(self.staff_channel.create_thread.await_count, 1)

    async def test_a_thread_that_cannot_be_made_is_said_so(self):
        self.staff_channel.create_thread = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        message = self.dm()
        await self.cog.start(message, 1)
        self.assertIn("could not reach", message.channel.send.await_args.args[0])
        self.assertEqual(await self.bot.db.modmail_for_user(5), [])

    async def test_a_deleted_thread_closes_that_conversation_and_a_new_one_starts(self):
        await self.bot.db.modmail_open(555, 1, 5)  # the thread 555 does not exist any more
        self.guild.fetch_channel = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        await self.cog.from_person(self.dm("anyone there?"))
        self.assertEqual((await self.bot.db.modmail_thread(555))[2], "closed")
        self.staff_channel.create_thread.assert_awaited_once()

    def staff_message(self, text, channel=None):
        message = MagicMock()
        message.author = make_user(9, "staff")
        message.content = text
        message.type = discord.MessageType.default
        message.attachments, message.stickers = [], []
        message.channel = channel or self.thread
        message.guild = self.guild
        message.add_reaction = AsyncMock()
        message.reply = AsyncMock()
        return message

    async def test_staff_answers_reach_the_person_but_notes_do_not(self):
        await self.bot.db.modmail_open(900, 1, 5)
        self.bot.get_user = lambda uid: self.person
        await self.cog.from_staff(self.staff_message("we will look into it"))
        self.person.send.assert_awaited_once()
        self.assertIn("we will look into it", self.person.send.await_args.args[0])
        self.assertIn("Home", self.person.send.await_args.args[0])
        self.person.send.reset_mock()
        await self.cog.from_staff(self.staff_message("// watch out, this one is a troll"))
        self.person.send.assert_not_awaited()

    async def test_other_threads_and_closed_conversations_are_ignored(self):
        self.bot.get_user = lambda uid: self.person
        await self.cog.from_staff(self.staff_message("hello"))  # not a modmail thread
        await self.bot.db.modmail_open(900, 1, 5)
        await self.bot.db.modmail_close(900)
        await self.cog.from_staff(self.staff_message("hello"))
        self.person.send.assert_not_awaited()

    async def test_a_person_who_cannot_be_written_to_is_told_to_the_staff(self):
        await self.bot.db.modmail_open(900, 1, 5)
        self.person.send = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        self.bot.get_user = lambda uid: self.person
        message = self.staff_message("hello")
        await self.cog.from_staff(message)
        message.add_reaction.assert_awaited_with("❌")
        message.reply.assert_awaited_once()

    def close_interaction(self, *, staff=True):
        interaction = make_interaction(self.guild)
        member = MagicMock(spec=discord.Member)
        member.guild_permissions = discord.Permissions(manage_messages=staff)
        member.mention = "<@9>"
        interaction.user = member
        interaction.channel = self.thread
        return interaction

    async def test_closing(self):
        await self.bot.db.modmail_open(900, 1, 5)
        self.bot.get_user = lambda uid: self.person
        interaction = self.close_interaction()
        await self.cog.close_from_interaction(interaction)
        self.assertEqual((await self.bot.db.modmail_thread(900))[2], "closed")
        self.person.send.assert_awaited_once()  # "your conversation was closed"
        self.thread.edit.assert_awaited_with(archived=True, locked=True)
        with self.assertRaises(ModError):
            await self.cog.close_from_interaction(self.close_interaction())  # already closed

    async def test_only_staff_can_close_and_only_in_a_conversation(self):
        await self.bot.db.modmail_open(900, 1, 5)
        with self.assertRaises(ModError):
            await self.cog.close_from_interaction(self.close_interaction(staff=False))
        outside = self.close_interaction()
        outside.channel = make_text_channel(1)
        with self.assertRaises(ModError):
            await self.cog.close_from_interaction(outside)
        stranger = self.close_interaction()
        stranger.channel = make_thread(123)
        with self.assertRaises(ModError):
            await self.cog.close_from_interaction(stranger)

    async def test_setup_warns_about_a_channel_everybody_can_see_and_block_works(self):
        interaction = make_interaction(self.guild)
        await self.cog.setup.callback(self.cog, interaction, self.staff_channel, None)
        self.assertIn("Everybody can see", interaction.response.send_message.await_args.args[0])
        await self.cog.block.callback(self.cog, interaction, make_user(8))
        with self.assertRaises(ModError):
            await self.cog.block.callback(self.cog, interaction, make_user(8))
        await self.cog.unblock.callback(self.cog, interaction, make_user(8))
        with self.assertRaises(ModError):
            await self.cog.unblock.callback(self.cog, interaction, make_user(8))
        await self.cog.off.callback(self.cog, interaction)
        self.assertFalse((await self.cog.config(1))["enabled"])


# --------------------------------------------------------------------------- appeals


class AppealHelperTests(unittest.TestCase):
    def test_what_counts_as_asking_to_appeal(self):
        for text in ("appeal", "Appeal", "  APPEAL! ", "/appeal", "!appeal", "appeal."):
            self.assertTrue(appeals_module.looks_like_request(text), text)
        for text in ("I want to appeal my ban", "appeals", "", "hello", "appeal appeal"):
            self.assertFalse(appeals_module.looks_like_request(text), text)

    def test_the_wait_after_a_refusal(self):
        self.assertEqual(appeals_module.wait_left(None, 7), 0)
        self.assertEqual(appeals_module.wait_left(1000, 0), 0)
        self.assertEqual(appeals_module.wait_left(1000, 7, now=1000 + 86400), 6 * 86400)
        self.assertEqual(appeals_module.wait_left(1000, 7, now=1000 + 8 * 86400), 0)

    def test_settings(self):
        self.assertEqual(appeals_module.merge(None)["cooldown_days"], 7)
        self.assertEqual(appeals_module.merge({"cooldown_days": 9999})["cooldown_days"], 365)
        self.assertEqual(appeals_module.merge({"cooldown_days": "x"})["cooldown_days"], 7)
        self.assertEqual(appeals_module.merge({"cooldown_days": -4})["cooldown_days"], 0)


class AppealTests(BotCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Appeals")
        self.channel = make_text_channel(80)
        self.channel.send = AsyncMock(return_value=SimpleNamespace(id=801))
        self.guild = self.add(make_guild(1, "Home", {80: self.channel}))
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80, "cooldown_days": 7})
        await self.bot.db.create_case(1, 5, 9, "ban", "being rude")
        self.guild.fetch_ban = AsyncMock(return_value=SimpleNamespace(reason="x"))
        self.person = make_user(5)

    def dm(self, text):
        message = MagicMock()
        message.author = self.person
        message.content = text
        message.channel = MagicMock()
        message.channel.send = AsyncMock()
        return message

    async def test_the_ban_message_gets_the_appeal_line_only_when_appeals_are_on(self):
        self.assertIn("appeal", await self.cog.hint_for(1, "ban"))
        self.assertIn("appeal", await self.cog.hint_for(1, "tempban"))
        self.assertIsNone(await self.cog.hint_for(1, "warn"))
        self.assertIsNone(await self.cog.hint_for(2, "ban"))
        await self.cog.save_config(1, {"enabled": False, "channel_id": 80})
        self.assertIsNone(await self.cog.hint_for(1, "ban"))

    async def test_finding_the_bans_a_person_can_appeal(self):
        self.assertEqual(await self.cog.bans_of(5), [(1, "Home", 1)])
        self.guild.fetch_ban = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        self.assertEqual(await self.cog.bans_of(5), [])
        self.guild.fetch_ban = AsyncMock(side_effect=http_error(discord.HTTPException, 500))
        self.assertEqual(await self.cog.bans_of(5), [])

    async def test_a_server_that_takes_no_appeals_is_left_out(self):
        await self.cog.save_config(1, {"enabled": False, "channel_id": 80})
        self.assertEqual(await self.cog.bans_of(5), [])

    async def test_the_dm_word_opens_the_chooser_and_other_words_are_left_alone(self):
        other = self.dm("hello there")
        self.assertFalse(await self.cog.handle_dm(other))
        message = self.dm("Appeal")
        self.assertTrue(await self.cog.handle_dm(message))
        self.assertEqual(type(message.channel.send.await_args.kwargs["view"]).__name__, "Chooser")

    async def test_with_no_ban_the_person_is_told_so(self):
        self.guild.fetch_ban = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        message = self.dm("appeal")
        self.assertTrue(await self.cog.handle_dm(message))
        self.assertIn("can't find a ban", message.channel.send.await_args.args[0])

    async def test_the_slash_command_needs_a_ban(self):
        interaction = make_interaction(None, self.person)
        await self.cog.appeal.callback(self.cog, interaction)
        self.assertEqual(type(interaction.response.send_message.await_args.kwargs["view"]).__name__, "Chooser")
        self.guild.fetch_ban = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        with self.assertRaises(ModError):
            await self.cog.appeal.callback(self.cog, make_interaction(None, self.person))

    async def test_the_chooser_opens_the_form_only_for_its_owner(self):
        view = appeals_module.Chooser(self.cog, 5, [(1, "Home", 1)])
        interaction = make_interaction(None, self.person)
        await view.pressed(interaction)
        self.assertEqual(type(interaction.response.send_modal.await_args.args[0]).__name__, "AppealModal")
        stranger = make_interaction(None, make_user(6))
        await view.pressed(stranger)
        stranger.response.send_modal.assert_not_awaited()
        two = appeals_module.Chooser(self.cog, 5, [(1, "Home", 1), (2, "Other", 0)])
        self.assertEqual(len(two.select.options), 2)

    async def test_sending_an_appeal(self):
        interaction = make_interaction(None, self.person)
        await self.cog.submit(interaction, 1, 1, "I am sorry and I will not do it again, please.")
        self.channel.send.assert_awaited_once()
        appeal = await self.bot.db.appeal_open_for(1, 5)
        self.assertEqual((appeal.case_number, appeal.message_id, appeal.channel_id), (1, 801, 80))
        embed = self.channel.send.await_args.kwargs["embed"]
        self.assertIn("being rude", str(embed.to_dict()))
        self.assertEqual(len(self.channel.send.await_args.kwargs["view"].children), 2)

    async def test_a_second_appeal_while_one_waits_is_refused(self):
        await self.cog.submit(make_interaction(None, self.person), 1, 1, "x" * 30)
        with self.assertRaises(ModError):
            await self.cog.submit(make_interaction(None, self.person), 1, 1, "y" * 30)

    async def test_after_a_refusal_the_person_must_wait(self):
        appeal_id = await self.bot.db.appeal_create(1, 5, 1, "x" * 30)
        await self.bot.db.appeal_decide(appeal_id, "denied", 9)
        with self.assertRaises(ModError) as caught:
            await self.cog.submit(make_interaction(None, self.person), 1, 1, "y" * 30)
        self.assertIn("day", str(caught.exception))
        await self.cog.save_config(1, {"enabled": True, "channel_id": 80, "cooldown_days": 0})
        await self.cog.submit(make_interaction(None, self.person), 1, 1, "y" * 30)  # no wait set: allowed

    async def test_someone_who_is_not_banned_any_more_or_a_server_without_appeals_is_refused(self):
        self.guild.fetch_ban = AsyncMock(side_effect=http_error(discord.NotFound, 404))
        with self.assertRaises(ModError):
            await self.cog.submit(make_interaction(None, self.person), 1, 1, "x" * 30)
        with self.assertRaises(ModError):
            await self.cog.submit(make_interaction(None, self.person), 42, 1, "x" * 30)

    async def test_an_appeal_that_cannot_be_delivered_is_not_left_open(self):
        self.channel.send = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        with self.assertRaises(ModError):
            await self.cog.submit(make_interaction(None, self.person), 1, 1, "x" * 30)
        self.assertIsNone(await self.bot.db.appeal_open_for(1, 5))

    async def decision(self, outcome, note=""):
        await self.cog.submit(make_interaction(None, self.person), 1, 1, "x" * 30)
        appeal = await self.bot.db.appeal_open_for(1, 5)
        interaction = make_interaction(self.guild)
        interaction.message = MagicMock()
        interaction.message.embeds = [discord.Embed(title="Ban appeal")]
        interaction.message.edit = AsyncMock()
        self.bot.get_user = lambda uid: self.person
        await self.cog.decide(interaction, appeal.id, outcome, note)
        return appeal, interaction

    async def test_approving_unbans_and_tells_the_person(self):
        appeal, interaction = await self.decision("approved")
        self.bot.actions.unban.assert_awaited_once()
        self.assertEqual((await self.bot.db.appeal_get(appeal.id)).status, "approved")
        self.assertIn("approved", self.person.send.await_args.kwargs["embed"].description)
        interaction.response.edit_message.assert_awaited_once()

    async def test_denying_tells_the_person_why_and_when_they_may_try_again(self):
        appeal, interaction = await self.decision("denied", "not yet")
        self.bot.actions.unban.assert_not_awaited()
        text = self.person.send.await_args.kwargs["embed"].description
        self.assertIn("not yet", text)
        self.assertIn("7 day", text)

    async def test_the_second_decision_loses(self):
        appeal, _ = await self.decision("approved")
        late = make_interaction(self.guild)
        await self.cog.decide(late, appeal.id, "denied", "")
        self.assertIn("already decided", late.response.send_message.await_args.args[0])

    async def test_an_appeal_of_another_server_cannot_be_decided_here(self):
        appeal_id = await self.bot.db.appeal_create(2, 5, 0, "x" * 30)
        interaction = make_interaction(self.guild)
        await self.cog.decide(interaction, appeal_id, "approved", "")
        self.assertIn("can't find", interaction.response.send_message.await_args.args[0])
        self.bot.actions.unban.assert_not_awaited()

    async def test_a_failed_unban_is_said_on_the_message(self):
        self.bot.actions.unban = AsyncMock(side_effect=http_error(discord.Forbidden, 403))
        _, interaction = await self.decision("approved")
        embed = interaction.response.edit_message.await_args.kwargs["embed"]
        self.assertIn("could not unban", str(embed.to_dict()))

    async def test_the_buttons_work_after_a_restart_because_the_id_says_everything(self):
        button = appeals_module.DecisionButton("approve", 12)
        self.assertEqual(button.item.custom_id, "modbot:appeal:approve:12")
        match = appeals_module.DecisionButton.__discord_ui_compiled_template__.fullmatch("modbot:appeal:deny:77")
        rebuilt = await appeals_module.DecisionButton.from_custom_id(MagicMock(), MagicMock(), match)
        self.assertEqual((rebuilt.action, rebuilt.appeal_id), ("deny", 77))

    async def test_only_people_who_can_ban_may_press_the_buttons(self):
        button = appeals_module.DecisionButton("approve", 1)
        interaction = make_interaction(self.guild)
        member = MagicMock(spec=discord.Member)
        member.guild_permissions = discord.Permissions(ban_members=False)
        interaction.user = member
        interaction.client = self.bot
        await button.callback(interaction)
        self.assertIn("Ban Members", interaction.response.send_message.await_args.args[0])

    async def test_setup_and_off_and_status(self):
        interaction = make_interaction(self.guild)
        await self.cog.setup.callback(self.cog, interaction, self.channel, 3)
        self.assertEqual((await self.cog.config(1))["cooldown_days"], 3)
        await self.cog.status.callback(self.cog, interaction)
        await self.cog.off.callback(self.cog, interaction)
        self.assertFalse((await self.cog.config(1))["enabled"])


class DmRoutingTests(BotCase):
    """Modmail is the one that listens to private messages; the word "appeal" is handed to the appeals part first."""

    async def test_appeal_is_not_forwarded_to_the_staff(self):
        modmail = self.bot.get_cog("Modmail")
        appeals = self.bot.get_cog("Appeals")
        appeals.handle_dm = AsyncMock(return_value=True)
        modmail._servers_for = AsyncMock(side_effect=AssertionError("must not look for a server"))
        message = MagicMock()
        message.author = make_user(5)
        message.guild = None
        message.webhook_id = None
        await modmail.on_message(message)
        appeals.handle_dm.assert_awaited_once()

    async def test_bots_and_servers_are_ignored(self):
        modmail = self.bot.get_cog("Modmail")
        modmail.from_person = AsyncMock()
        modmail.from_staff = AsyncMock()
        bot_message = MagicMock()
        bot_message.author.bot = True
        await modmail.on_message(bot_message)
        modmail.from_person.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
