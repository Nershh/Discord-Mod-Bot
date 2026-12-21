"""Version 16 dashboard: member actions, messages, giveaways and polls, tickets, "What's broken?" and copying settings."""

import html
import itertools
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modbot import checkup, compose, settings_copy
from modbot.cogs.mute import MUTE_KEY
from test_web import GUILD_ID, FakeChannel, FakeGuild, FakeRole, Perms, WebCase

MEMBER = 77


class AllPerms(Perms):
    read_message_history = attach_files = manage_messages = manage_channels = moderate_members = kick_members = True
    view_audit_log = connect = True
    administrator = False


def refused(text="Missing Permissions"):
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), text)


class Person(SimpleNamespace):
    def __str__(self):
        return self.name


class SiteCase(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.numbers = itertools.count(9000)
        self.sent: list[tuple[str, dict]] = []
        self.guild.me.guild_permissions = AllPerms()
        self.guild.me.mention = "<@1>"
        muted = FakeRole(14, "Muted", 1)
        self.guild.roles.append(muted)
        await self.bot.db.set_json(GUILD_ID, MUTE_KEY, {"role_id": 14})
        self.member = Person(
            id=MEMBER, name="sam", display_name="Sam", bot=False, top_role=self.guild.roles[2], roles=[], timed_out_until=None,
            guild_permissions=SimpleNamespace(administrator=False), created_at=None, joined_at=None, avatar=None,
            send=AsyncMock(), timeout=AsyncMock(), add_roles=AsyncMock(), remove_roles=AsyncMock(), guild=self.guild,
        )
        self.guild.get_member = lambda user_id: self.member if user_id == MEMBER else None
        for channel in self.guild.text_channels:
            channel.topic, channel.created_at = None, None
            channel.send = AsyncMock(side_effect=self._sender(channel))

    def _sender(self, channel):
        async def send(content=None, **kwargs):
            if content is not None:
                kwargs["content"] = content
            self.sent.append((channel.name, kwargs))
            return SimpleNamespace(id=next(self.numbers), channel=channel)

        return send

    async def follow(self, reply):
        self.assertEqual(reply.status, 303, await reply.text())
        _, text = await self.get(reply.headers["Location"])
        return html.unescape(text)

    async def act(self, action, user=MEMBER, **form):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/members/{user}/{action}", form)
        return await self.follow(reply)

    async def page(self, path):
        reply, text = await self.get(f"/servers/{GUILD_ID}/{path}")
        self.assertEqual(reply.status, 200, text[:400])
        return html.unescape(text)


class MemberActionTests(SiteCase):
    async def test_the_card_offers_the_actions(self):
        text = await self.page(f"members/{MEMBER}")
        for words in ("Take action", "Warn them", "Time them out", "Mute them", "Save the note"):
            self.assertIn(words, text)
        self.assertNotIn("Unmute them", text)

    async def test_warn_timeout_mute_and_note(self):
        self.assertIn("case #1", await self.act("warn", reason="spam"))
        self.assertIn("case #2", await self.act("timeout", seconds="3600", reason=""))
        self.member.timeout.assert_awaited_once()
        self.assertIn("case #3", await self.act("mute", seconds="600", reason="loud"))
        self.member.add_roles.assert_awaited_once()
        self.assertIn("note is saved", await self.act("note", text="Watch this one"))
        cases = await self.bot.db.get_user_cases(GUILD_ID, MEMBER)
        self.assertEqual({c.action for c in cases}, {"warn", "timeout", "mute"})
        self.assertTrue(all(c.moderator_id == 1 for c in cases))
        self.assertIn("spam (from the dashboard)", [c.reason for c in cases])
        self.assertEqual([n.content for n in await self.bot.db.get_notes(GUILD_ID, MEMBER)], ["Watch this one"])
        self.assertIn("Unmute them", await self.page(f"members/{MEMBER}"))
        self.assertIn("case #4", await self.act("unmute"))

    async def test_a_warning_needs_a_reason_and_a_length_must_be_from_the_list(self):
        self.assertIn("say why", await self.act("warn", reason=""))
        self.assertIn("pick one of the choices", await self.act("timeout", seconds="99999999"))
        self.assertEqual(await self.bot.db.get_user_cases(GUILD_ID, MEMBER), [])

    async def test_someone_above_the_bot_can_be_warned_but_not_muted(self):
        self.member.top_role = FakeRole(15, "Boss", 60)
        self.assertIn("equal to or above", await self.act("mute", seconds="600"))
        self.member.add_roles.assert_not_awaited()
        self.assertIn("case #1", await self.act("warn", reason="still allowed"))

    async def test_the_owner_and_people_who_left_only_get_notes(self):
        self.guild.owner_id = MEMBER
        self.assertIn("owner can't be moderated", await self.act("warn", reason="no"))
        self.assertIn("aren't in the server", await self.act("warn", user=555, reason="no"))
        self.assertIn("note is saved", await self.act("note", user=555, text="left already"))

    async def test_discord_saying_no_is_shown(self):
        self.member.timeout.side_effect = refused()
        self.assertIn("Discord refused", await self.act("timeout", seconds="600"))
        self.assertEqual(await self.bot.db.get_user_cases(GUILD_ID, MEMBER), [])


class MessageTests(SiteCase):
    async def send(self, do, **form):
        data = {"channel": "21", "content": "Hello there", "do": do}
        data.update(form)
        return await self.post(f"/servers/{GUILD_ID}/messages", data)

    async def test_preview_sends_nothing(self):
        reply, text = await self.send("preview", title="News", text="Big <b>day</b>", color="red", role="11")
        self.assertEqual(reply.status, 200)
        self.assertIn("Preview", text)
        self.assertIn('fill="#E74C3C"', text)
        self.assertIn("@Staff Hello there", html.unescape(text))
        self.assertIn("Big &lt;b&gt;day&lt;/b&gt;", text)  # what was typed stays text
        self.assertEqual(self.sent, [])

    async def test_send_now_never_pings_everyone(self):
        reply, _ = await self.send("send", title="News", role="11")
        self.assertIn("Sent in #general", await self.follow(reply))
        (name, message), = self.sent
        self.assertEqual(message["content"], "<@&11> Hello there")
        self.assertEqual(message["embed"].title, "News")
        self.assertFalse(message["allowed_mentions"].everyone)
        self.assertIn("discord.com/channels/1000/21/9000", await self.page("messages"))

    async def test_mistakes_keep_what_was_typed(self):
        for data, words in (({"content": "", "do": "send"}, "Write a message"), ({"channel": "999"}, "pick where"),
                            ({"color": "banana", "title": "x"}, "colour"), ({"image": "http://x", "title": "x"}, "https")):
            reply, text = await self.send(data.pop("do", "send"), **data)
            self.assertEqual(reply.status, 400, words)
            self.assertIn(words, html.unescape(text))
        self.assertEqual(self.sent, [])

    async def test_schedule_waits_then_is_sent_once(self):
        later = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
        reply, _ = await self.send("schedule", when=later)
        self.assertIn("will be posted in #general", await self.follow(reply))
        self.assertEqual(self.sent, [])
        posts = self.bot.get_cog("Posts")
        self.assertEqual(await posts.run_once_due(), 0)
        due = datetime.fromisoformat(later).timestamp() + 5
        self.assertEqual(await posts.run_once_due(due), 1)
        self.assertEqual(await posts.run_once_due(due), 0)
        self.assertEqual(self.sent[0][1]["content"], "Hello there")

    async def test_a_message_that_is_far_too_late_is_not_sent(self):
        await self.bot.db.web_post_add(GUILD_ID, 21, compose.dumps({"content": "old"}), int(time.time()) - compose.LATE_GRACE - 60)
        self.assertEqual(await self.bot.get_cog("Posts").run_once_due(), 0)
        self.assertEqual(self.sent, [])
        self.assertIn("wasn't running", await self.page("messages"))

    async def test_past_times_are_refused_and_waiting_ones_can_be_cancelled(self):
        reply, text = await self.send("schedule", when="2001-01-01T10:00")
        self.assertEqual(reply.status, 400)
        self.assertIn("already passed", text)
        number = await self.bot.db.web_post_add(GUILD_ID, 21, compose.dumps({"content": "soon"}), int(time.time()) + 999)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/messages/cancel", {"id": str(number)})
        self.assertIn("will not be sent", await self.follow(reply))
        self.assertEqual(await self.bot.db.web_post_waiting(GUILD_ID), [])

    def message(self, **extra):
        embed = discord.Embed(title="Rules", description="Be kind", color=0x00FF00)
        embed.add_field(name="More", value="kept")
        values = dict(id=500, content="old words", author=SimpleNamespace(id=1), components=[], embeds=[embed], poll=None,
                      edit=AsyncMock())
        values.update(extra)
        message = SimpleNamespace(**values)
        channel = self.guild.get_channel(21)
        channel.fetch_message = AsyncMock(return_value=message)
        self.guild.get_channel_or_thread = self.guild.get_channel
        return message

    LINK = "https://discord.com/channels/1000/21/500"

    async def test_editing_keeps_what_the_form_does_not_show(self):
        message = self.message()
        text = await self.page(f"messages?edit={self.LINK}")
        for words in ("Editing a message in #general", "old words", "Be kind", "#00FF00"):
            self.assertIn(words, text)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/messages/edit",
                                   {"channel": "21", "message": "500", "content": "new words", "title": "Rules 2", "text": "Be kind",
                                    "color": "#00FF00", "do": "save"})
        self.assertIn("message is changed", await self.follow(reply))
        change = message.edit.await_args.kwargs
        self.assertEqual((change["content"], change["embed"].title, change["embed"].fields[0].value), ("new words", "Rules 2", "kept"))

    async def test_only_the_bots_own_plain_messages_can_be_edited(self):
        for extra, words in (({"author": SimpleNamespace(id=2)}, "wasn't posted by the bot"), ({"components": [1]}, "buttons or a menu")):
            message = self.message(**extra)
            reply, _ = await self.get(f"/servers/{GUILD_ID}/messages?edit={self.LINK}")
            self.assertIn(words, await self.follow(reply))
            reply, _ = await self.post(f"/servers/{GUILD_ID}/messages/edit", {"channel": "21", "message": "500", "content": "x", "do": "save"})
            self.assertIn(words, await self.follow(reply))
            message.edit.assert_not_awaited()
        reply, _ = await self.get(f"/servers/{GUILD_ID}/messages?edit=https://discord.com/channels/2/21/500")
        self.assertIn("message in this server", await self.follow(reply))


class EventTests(SiteCase):
    async def test_start_and_end_a_giveaway(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/giveaways/start",
                                   {"channel": "21", "prize": "A hat", "duration": "1h", "winners": "1"})
        self.guild.get_channel(21).guild = self.guild
        self.assertIn("is running in #general", await self.follow(reply))
        (giveaway,) = await self.bot.db.list_active_giveaways(GUILD_ID)
        self.assertEqual((giveaway.prize, giveaway.host_id), ("A hat", 1))
        self.assertIn("A hat", await self.page("giveaways"))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/giveaways/{giveaway.id}/end")
        self.assertIn("Nobody had entered", await self.follow(reply))
        self.assertIn("Recently ended", await self.page("giveaways"))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/giveaways/{giveaway.id}/reroll")
        self.assertIn("nobody else left", await self.follow(reply))

    async def test_a_bad_giveaway_is_refused(self):
        for data, words in (({"prize": "x", "duration": "soon"}, "like 30m"), ({"prize": "", "duration": "1h"}, "given away")):
            reply, _ = await self.post(f"/servers/{GUILD_ID}/giveaways/start", {"channel": "21", "winners": "1", **data})
            self.assertIn(words, await self.follow(reply))
        self.assertEqual(self.sent, [])

    async def test_cancel(self):
        giveaway = await self.bot.db.create_giveaway(GUILD_ID, 21, 1, "Cake", 1, int(time.time()) + 999)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/giveaways/{giveaway.id}/cancel")
        self.assertIn("is cancelled", await self.follow(reply))
        self.assertEqual(await self.bot.db.list_active_giveaways(GUILD_ID), [])

    async def test_start_and_close_a_poll(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/polls/start",
                                   {"channel": "21", "question": "Food?", "choices": "Pizza\r\nTacos, hot", "duration": ""})
        self.assertIn("is open in #general", await self.follow(reply))
        (poll,) = await self.bot.db.polls_open(GUILD_ID)
        self.assertEqual(poll.options, ["Pizza", "Tacos, hot"])
        reply, _ = await self.post(f"/servers/{GUILD_ID}/polls/{poll.id}/close")
        self.assertIn("is closed", await self.follow(reply))
        self.assertEqual(await self.bot.db.polls_open(GUILD_ID), [])


class TicketTests(SiteCase):
    async def test_open_and_closed_tickets_and_the_transcript(self):
        self.guild.get_channel(21).topic = "modbot-ticket-owner:77 (Sam)"
        number = await self.bot.db.ticket_log_add(
            GUILD_ID, channel_name="ticket-0001", owner_id=MEMBER, owner_name="Sam", closed_by=5, closed_by_name="Boss", reason="",
            closed_at=int(time.time()), messages=2, transcript="Transcript of #ticket-0001\n<script>alert(1)</script>")
        text = await self.page("tickets")
        self.assertIn("Open now (1)", text)
        self.assertIn("Closed (1)", text)
        reply, raw = await self.get(f"/servers/{GUILD_ID}/tickets/{number}")
        self.assertNotIn("<script>alert", raw)
        reply, raw = await self.get(f"/servers/{GUILD_ID}/tickets/{number}.txt")
        self.assertEqual(reply.status, 200)
        self.assertIn("attachment", reply.headers["Content-Disposition"])
        self.assertIn("alert(1)", raw)
        self.assertEqual((await self.get(f"/servers/{GUILD_ID}/tickets/999"))[0].status, 404)

    async def test_closing_keeps_a_transcript_even_without_a_log_channel(self):
        async def history(**kwargs):
            yield SimpleNamespace(created_at=datetime(2026, 1, 1), author=SimpleNamespace(display_name="Sam", id=MEMBER),
                                  content="help me", embeds=[], attachments=[])

        channel = SimpleNamespace(name="ticket-0002", history=history, guild=self.guild)
        closer = SimpleNamespace(id=5, display_name="Boss")
        await self.bot.get_cog("Tickets")._save_transcript(None, channel, MEMBER, closer)
        (row,), total = await self.bot.db.ticket_log_list(GUILD_ID)
        self.assertEqual((total, row["messages"], row["owner_name"]), (1, 1, "Sam"))
        self.assertIn("help me", (await self.bot.db.ticket_log_get(GUILD_ID, row["id"]))["transcript"])


class BrokenTests(SiteCase):
    async def test_a_healthy_server(self):
        self.assertIn("Nothing found", await self.page("broken"))

    async def test_deleted_channels_high_roles_and_missing_permissions_are_listed(self):
        await self.bot.db.update_settings(GUILD_ID, modlog_channel_id=4040, autorole_id=16)
        self.guild.roles.append(FakeRole(16, "Too High", 80))

        class NoBan(AllPerms):
            ban_members = False

        self.guild.me.guild_permissions = NoBan()
        self.guild.me.top_role = FakeRole(99, "Bot", 50)
        found = await checkup.check_guild(self.bot, self.guild)
        words = " ".join(f"{p.feature}: {p.what}" for p in found)
        self.assertIn("Mod-log: Its channel was deleted.", words)
        self.assertIn("“Too High” is above the bot's own role", words)
        self.assertIn("Ban Members", words)
        self.assertEqual([p.level for p in found], sorted((p.level for p in found), key=lambda level: level != "bad"))
        self.assertIn("3 things to look at", await self.page("broken"))


class CopyTests(SiteCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.other = FakeGuild(2000, "Second")
        self.other.me.guild_permissions = AllPerms()
        self.other.invites = AsyncMock(return_value=[])
        self.other.text_channels = [FakeChannel(self.other, 921, "general"), FakeChannel(self.other, 922, "other-log")]
        self.other.roles = [self.other.default_role, FakeRole(911, "members", 2)]
        self.bot.guilds.append(self.other)  # the patched property hands out this very list
        self.bot.get_guild.side_effect = {GUILD_ID: self.guild, 2000: self.other}.get

    async def test_settings_are_copied_and_channels_matched_by_name(self):
        await self.bot.db.update_settings(GUILD_ID, modlog_channel_id=22, welcome_channel_id=21, welcome_message="Hi {user}",
                                          autorole_id=12, warn_expiry_days=30)
        await self.bot.db.update_settings(2000, modlog_channel_id=922)
        await self.bot.db.set_threshold(GUILD_ID, 3, "timeout", 600)
        await self.bot.db.set_threshold(2000, 5, "ban", None)
        results = await settings_copy.copy_settings(self.bot, self.guild, self.other, {"general", "warnings"})
        self.assertTrue(all(r.ok for r in results), results)
        self.assertIn("Mod-log channel", results[0].note)  # nothing called mod-log there
        settings = await self.bot.db.get_settings(2000)
        self.assertEqual((settings["welcome_channel_id"], settings["welcome_message"], settings["autorole_id"], settings["warn_expiry_days"]),
                         (921, "Hi {user}", 911, 30))
        self.assertEqual(settings["modlog_channel_id"], 922)  # its own choice stayed
        self.assertEqual([(t.warn_count, t.action) for t in await self.bot.db.list_thresholds(2000)], [(3, "timeout")])

    async def test_every_box_can_be_tried_without_an_error(self):
        results = await settings_copy.copy_settings(self.bot, self.guild, self.other, {key for key, _ in settings_copy.CHOICES})
        self.assertEqual(len(results), len(settings_copy.CHOICES))
        self.assertEqual([(r.title, r.note) for r in results if r.note.startswith("Something went wrong")], [])

    async def test_the_page_asks_you_to_be_sure(self):
        self.assertIn("Second", await self.page("copy"))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/copy", {"target": "2000", "copy_general": "on"})
        self.assertIn("want to replace", await self.follow(reply))
        reply, text = await self.post(f"/servers/{GUILD_ID}/copy", {"target": "2000", "copy_casino": "on", "sure": "on"})
        self.assertEqual(reply.status, 200)
        self.assertIn("Copied to Second", text)


class LoginNeededTests(WebCase):
    async def test_the_new_pages_need_the_login(self):
        for path in ("messages", "giveaways", "tickets", "tickets/1", "tickets/1.txt", "broken", "copy"):
            reply, _ = await self.get(f"/servers/{GUILD_ID}/{path}")
            self.assertEqual(reply.headers.get("Location"), "/login", path)
        for path in ("messages", "messages/edit", "giveaways/start", "polls/start", "members/1/warn", "copy"):
            reply = await self.client.post(f"/servers/{GUILD_ID}/{path}", data={"csrf": "x"}, allow_redirects=False)
            self.assertEqual(reply.headers.get("Location"), "/login", path)
