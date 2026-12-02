"""The version-13 dashboard pages: a server's activity, temporary roles, and the status text."""

import html
import time
import unittest
from unittest.mock import AsyncMock

from modbot import activity_engine as act
from modbot import status_engine as status
from modbot.utils import ModError
from test_web import GUILD_ID, WebCase


class SiteCase(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    async def page(self, path):
        reply, text = await self.get(path)
        self.assertEqual(reply.status, 200, text[:300])
        return html.unescape(text)

    async def follow(self, reply):
        self.assertEqual(reply.status, 303, await reply.text())
        return await self.page(reply.headers["Location"])

    def assert_safe_page(self, text):
        self.assertNotIn("<script", text)  # the page's rules forbid inline script and inline style
        self.assertNotIn("style=", text)


# --------------------------------------------------------------------------- activity


class ActivityPageTests(SiteCase):
    async def put(self, hours_ago, **numbers):
        await self.bot.db.activity_add_hour(GUILD_ID, act.hour_of(self.now) - hours_ago, **numbers)

    async def test_the_page_says_so_when_nothing_has_been_counted(self):
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("No numbers yet", text)
        self.assertNotIn("<svg", text)

    async def test_numbers_show_as_tiles_charts_and_tables(self):
        await self.put(1, messages=30, joins=2, leaves=1, voice_seconds=7200)
        await self.put(30, messages=10, joins=1)
        await self.bot.db.activity_add_channel(GUILD_ID, act.local_day(self.now), 21, 25)
        await self.bot.db.activity_add_channel(GUILD_ID, act.local_day(self.now), 404, 5)
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("Messages", text)
        self.assertIn(">40<", text)  # total messages
        self.assertIn("2 hours", text)
        self.assertEqual(text.count("<svg"), 5 + 2)  # five charts and the two legend swatches
        self.assertIn("Busiest channels", text)
        self.assertIn("#general", text)
        self.assertIn("a deleted channel", text)
        self.assertIn("Show the numbers", text)
        self.assertIn("Joined", text)
        self.assertIn("Left", text)
        self.assert_safe_page(text)

    async def test_every_chart_has_a_title_for_screen_readers_and_a_table(self):
        await self.put(1, messages=5, joins=1, leaves=1, voice_seconds=3600)
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        for label in ("Messages per day", "Messages by hour of the day", "People joining and leaving per day", "Hours in voice channels per day"):
            self.assertIn(f'aria-label="{label}"', text)
        self.assertGreaterEqual(text.count("<table"), 4)

    async def test_the_ranges_change_how_far_back_it_looks_and_bad_ones_fall_back(self):
        await self.put(24 * 20, messages=7)  # twenty days ago
        week = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("No numbers yet", week)
        month = await self.page(f"/servers/{GUILD_ID}/activity?range=30d")
        self.assertIn("Last 30 days", month)
        self.assertNotIn("No numbers yet", month)
        weeks = await self.page(f"/servers/{GUILD_ID}/activity?range=13w")
        self.assertIn("per week", weeks)
        self.assertIn("Last 13 weeks", weeks)
        fallback = await self.page(f"/servers/{GUILD_ID}/activity?range=%3Cscript%3E")
        self.assertIn("No numbers yet", fallback)
        self.assertNotIn("<script>", fallback)

    async def test_it_says_when_counting_began(self):
        await self.put(2, messages=3)
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("Counting began on", text)

    async def test_the_server_page_links_to_it(self):
        text = await self.page(f"/servers/{GUILD_ID}")
        self.assertIn(f"/servers/{GUILD_ID}/activity", text)
        self.assertIn(f"/servers/{GUILD_ID}/temproles", text)

    async def test_an_unknown_server_is_not_found_and_a_missing_cog_is_explained(self):
        reply, _ = await self.get("/servers/5/activity")
        self.assertEqual(reply.status, 404)
        await self.bot.remove_cog("Activity")
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("Counting is switched off", text)

    async def test_the_numbers_still_in_memory_are_saved_first(self):
        cog = self.bot.get_cog("Activity")
        cog.flush = AsyncMock()
        await self.page(f"/servers/{GUILD_ID}/activity")
        cog.flush.assert_awaited()

    async def test_a_failing_save_does_not_break_the_page(self):
        cog = self.bot.get_cog("Activity")
        cog.flush = AsyncMock(side_effect=RuntimeError("disk"))
        text = await self.page(f"/servers/{GUILD_ID}/activity")
        self.assertIn("No numbers yet", text)

    async def test_you_must_be_signed_in(self):
        from aiohttp.test_utils import TestClient, TestServer

        stranger = TestClient(TestServer(self.dash.app))
        await stranger.start_server()
        try:
            for path in (f"/servers/{GUILD_ID}/activity", f"/servers/{GUILD_ID}/temproles", "/status"):
                reply = await stranger.get(path, allow_redirects=False)
                self.assertEqual(reply.status, 303, path)
                self.assertIn("/login", reply.headers["Location"])
        finally:
            await stranger.close()


# --------------------------------------------------------------------------- temporary roles


class TempRolesPageTests(SiteCase):
    async def add(self, user=7, role=12, ends=None, reason="event"):
        await self.bot.db.temp_role_set(GUILD_ID, user, role, 99, reason, 0, ends or int(time.time()) + 86400)

    async def test_an_empty_page_says_how_to_give_one(self):
        text = await self.page(f"/servers/{GUILD_ID}/temproles")
        self.assertIn("Nobody has a temporary role right now", text)
        self.assertIn("/temprole give", text)

    async def test_the_list_shows_who_what_and_when(self):
        await self.add(7, 12, reason="beta tester")
        await self.add(8, 404)
        text = await self.page(f"/servers/{GUILD_ID}/temproles")
        self.assertIn("2 temporary roles", text)
        self.assertIn("Members", text)
        self.assertIn("beta tester", text)
        self.assertIn("role 404", text)
        self.assertIn("(deleted)", text)
        self.assertIn("(not in the server)", text)
        self.assertEqual(text.count("Remove"), 2)
        self.assert_safe_page(text)

    async def test_remove_asks_the_bot_to_take_it_away(self):
        await self.add()
        cog = self.bot.get_cog("TempRoles")
        cog.end_now = AsyncMock(return_value="Took the role away.")
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"})
        text = await self.follow(reply)
        self.assertIn("Took the role away.", text)
        cog.end_now.assert_awaited_once()
        self.assertEqual(cog.end_now.await_args.args[1:], (7, 12))
        self.assertEqual(await self.bot.db.history_count("temprole"), 1)

    async def test_remove_for_real_forgets_the_row(self):
        await self.add()
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"})
        text = await self.follow(reply)
        self.assertIn("isn't in the server any more", text)  # the pretend server has no such member, so there is nothing to take
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_a_refusal_from_discord_is_shown(self):
        cog = self.bot.get_cog("TempRoles")
        cog.end_now = AsyncMock(side_effect=ModError("I'm not allowed to take that role away."))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"})
        self.assertIn("not allowed", await self.follow(reply))

    async def test_a_crash_is_reported_without_details(self):
        cog = self.bot.get_cog("TempRoles")
        cog.end_now = AsyncMock(side_effect=RuntimeError("secret internals"))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"})
        text = await self.follow(reply)
        self.assertIn("something went wrong", text)
        self.assertNotIn("secret internals", text)

    async def test_a_bad_form_is_refused(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "x", "role": ""})
        self.assertIn("Pick which temporary role", await self.follow(reply))

    async def test_it_needs_the_token(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"}, token=False)
        self.assertEqual(reply.status, 403)

    async def test_a_missing_cog_is_explained(self):
        await self.bot.remove_cog("TempRoles")
        self.assertIn("switched off", await self.page(f"/servers/{GUILD_ID}/temproles"))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/temproles/remove", {"user": "7", "role": "12"})
        self.assertIn("isn't loaded", await self.follow(reply))


# --------------------------------------------------------------------------- the status text


class StatusPageTests(SiteCase):
    async def save(self, **form):
        data = {"kind": "watching", "seconds": "10", "messages": "", **form}
        if data.pop("enabled", True):
            data["enabled"] = "on"
        return await self.post("/status", data)

    async def test_the_page_is_in_the_menu_and_shows_the_usual_text(self):
        text = await self.page("/status")
        self.assertIn('href="/status"', text)
        self.assertIn("Right now", text)
        self.assertIn("usual text", text)
        self.assertIn("{servers}", text)
        self.assert_safe_page(text)

    async def test_saving_stores_it_tells_the_bot_and_writes_history(self):
        cog = self.bot.get_cog("Status")
        reply, _ = await self.save(messages="Hello there\n{servers} servers\n\n", kind="playing", seconds="20")
        text = await self.follow(reply)
        self.assertIn("2 messages", text)
        self.assertIn("every 20 seconds", text)
        saved = await self.bot.db.get_json(0, status.STATUS_KEY)
        self.assertEqual(saved, {"enabled": True, "kind": "playing", "seconds": 20, "messages": ["Hello there", "{servers} servers"]})
        self.assertEqual(cog.config.messages, ["Hello there", "{servers} servers"])
        entry = (await self.bot.db.history_list(5, 0, "status"))[0]
        self.assertIn("Playing, every 20s: Hello there | {servers} servers", entry["detail"])
        self.assertIn("before: off", entry["detail"])
        self.assertIn("Playing Hello there", text)  # the preview lists the messages

    async def test_the_form_comes_back_filled_in_and_the_preview_fills_the_placeholders(self):
        await self.save(messages="{servers} server and {members} people")
        text = await self.page("/status")
        self.assertIn("{servers} server and {members} people", text)  # in the box, as typed
        self.assertIn("Watching 1 server and 42 people", text)  # in the preview, filled in
        self.assertIn('value="10"', text)

    async def test_too_quick_a_change_is_refused_and_what_was_typed_stays(self):
        reply, text = await self.save(messages="keep me", seconds="5")
        self.assertEqual(reply.status, 400)
        text = html.unescape(text)
        self.assertIn("at least 10 seconds", text)
        self.assertIn("keep me", text)
        self.assertIsNone(await self.bot.db.get_json(0, status.STATUS_KEY))

    async def test_other_mistakes_are_explained(self):
        for form, words in (({"seconds": "soon", "messages": "a"}, "whole number"),
                            ({"seconds": "10", "messages": "x" * 101}, "Message 1"),
                            ({"seconds": "10", "messages": "\n".join("m" for _ in range(21))}, "21 messages"),
                            ({"seconds": "10", "messages": ""}, "no messages"),
                            ({"seconds": "10", "messages": "a", "kind": "singing"}, "pick one")):
            reply, text = await self.save(**form)
            self.assertEqual(reply.status, 400, form)
            self.assertIn(words, html.unescape(text), form)

    async def test_switching_it_off_keeps_the_messages_but_shows_the_usual_text(self):
        await self.save(messages="one\ntwo")
        reply, _ = await self.save(messages="one\ntwo", enabled=False)
        text = await self.follow(reply)
        self.assertIn("usual status text", text)
        self.assertEqual((await self.bot.db.get_json(0, status.STATUS_KEY))["messages"], ["one", "two"])
        self.assertIn("one\ntwo", await self.page("/status"))

    async def test_a_typo_in_a_placeholder_is_pointed_out(self):
        await self.save(messages="{sevrers} servers")
        self.assertIn("{sevrers}", (await self.page("/status")).split("aren't known")[1][:80])

    async def test_a_script_in_a_message_is_just_text(self):
        await self.save(messages="<script>alert(1)</script>")
        reply, raw = await self.get("/status")  # the page as it is sent, before a browser reads it
        self.assertNotIn("<script>alert(1)", raw)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", raw)

    async def test_it_needs_the_token(self):
        reply, _ = await self.post("/status", {"kind": "watching", "seconds": "10", "messages": "a", "enabled": "on"}, token=False)
        self.assertEqual(reply.status, 403)

    async def test_a_failing_save_is_reported_and_nothing_is_lost(self):
        self.bot.get_cog("Status").save = AsyncMock(side_effect=RuntimeError("disk full"))
        reply, text = await self.save(messages="a")
        self.assertEqual(reply.status, 500)
        text = html.unescape(text)
        self.assertIn("something went wrong", text)
        self.assertNotIn("disk full", text)

    async def test_without_the_cog_it_still_saves_and_says_nothing_will_change(self):
        await self.bot.remove_cog("Status")
        reply, _ = await self.save(messages="a")
        self.assertIn("isn't loaded", await self.follow(reply))
        self.assertTrue((await self.bot.db.get_json(0, status.STATUS_KEY))["enabled"])

    async def test_right_now_shows_what_the_bot_is_really_showing(self):
        cog = self.bot.get_cog("Status")
        cog.applied = ("listening", "something nice")
        self.assertIn("Listening to something nice", await self.page("/status"))


class HistoryLabelTests(unittest.TestCase):
    def test_the_new_kinds_have_names(self):
        from modbot.web_pages_more import KIND_LABELS

        self.assertEqual(KIND_LABELS["status"], "Status text")
        self.assertEqual(KIND_LABELS["temprole"], "Temporary role")
