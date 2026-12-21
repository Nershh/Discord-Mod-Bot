"""The dashboard, run for real: a real bot (without Discord), the real website on a test server, and a pretend Discord server."""

import asyncio
import logging
import os
import re
import tempfile
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from modbot import logbuffer, web
from modbot import web_engine as w
from modbot.bot import ModBot
from modbot.config import Config
from modbot.web import Dashboard

PASSWORD = "correct-horse-battery"
GUILD_ID = 1000


class Perms:
    view_channel = send_messages = embed_links = mention_everyone = manage_roles = manage_guild = ban_members = moderate_members = True


class FakeRole:
    def __init__(self, id, name, position=1, managed=False, **permissions):
        self.id, self.name, self.position, self.managed = id, name, position, managed
        self.mention, self.mentionable = f"<@&{id}>", True
        self.permissions = SimpleNamespace(**permissions)

    def is_assignable(self):
        return not self.managed

    def is_default(self):
        return self.position == 0

    def __ge__(self, other):
        return self.position >= other.position


class FakeChannel:
    def __init__(self, guild, id, name, category=None):
        self.guild, self.id, self.name = guild, id, name
        self.category = SimpleNamespace(name=category) if category else None
        self.mention = f"<#{id}>"

    def permissions_for(self, member):
        return Perms()


class FakeGuild:
    def __init__(self, id=GUILD_ID, name="Test Server"):
        self.id, self.name = id, name
        self.member_count, self.icon, self.owner, self.owner_id = 42, None, None, 5
        self.created_at = datetime(2024, 1, 2)
        self.me = SimpleNamespace(id=1, top_role=FakeRole(99, "Bot", 50), guild_permissions=Perms())
        self.default_role = FakeRole(id, "@everyone", 0)
        self.roles = [self.default_role, FakeRole(11, "Staff", 5), FakeRole(12, "Members", 2), FakeRole(13, "Booster", 3, managed=True)]
        self.text_channels = [FakeChannel(self, 21, "general", "Text"), FakeChannel(self, 22, "mod-log", "Staff"), FakeChannel(self, 23, "welcome")]
        self.categories = [SimpleNamespace(id=31, name="Support"), SimpleNamespace(id=32, name="Staff")]
        self.voice_channels = [SimpleNamespace(id=41, name="Lounge"), SimpleNamespace(id=42, name="Music room")]

    def get_channel(self, channel_id):
        return next((c for c in [*self.text_channels, *self.categories, *self.voice_channels] if c.id == channel_id), None)

    def get_role(self, role_id):
        return next((r for r in self.roles if r.id == role_id), None)

    def get_member(self, user_id):
        return None


class WebCase(unittest.IsolatedAsyncioTestCase):
    file_database = False

    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        path = str(Path(self.directory.name) / "data" / "modbot.db") if self.file_database else ":memory:"
        self.bot = ModBot(Config(token="not-a-real-token", database_path=path, sync_commands=False))
        await self.bot.setup_hook()
        self.guild = FakeGuild()
        for patcher in (
            unittest.mock.patch.object(ModBot, "guilds", new_callable=unittest.mock.PropertyMock, return_value=[self.guild]),
            unittest.mock.patch.object(self.bot, "get_guild", side_effect=lambda gid: self.guild if gid == GUILD_ID else None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = 1_000_000.0
        self.dash = Dashboard(self.bot, password=PASSWORD, fail_delay=0, clock=lambda: self.now, **self.dashboard_options())
        self.server = TestServer(self.dash.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.bot.close()

    def dashboard_options(self):
        return {}

    # ---- helpers

    async def login(self, client=None):
        reply = await (client or self.client).post("/login", data={"password": PASSWORD}, allow_redirects=False)
        self.assertEqual(reply.status, 303, await reply.text())
        return reply

    async def get(self, path, client=None, **kwargs):
        reply = await (client or self.client).get(path, allow_redirects=False, **kwargs)
        return reply, await reply.text()

    async def csrf(self, client=None):
        _, text = await self.get("/servers", client)
        found = re.search(r'name="csrf" value="([^"]+)"', text)
        self.assertIsNotNone(found, text[:500])
        return found.group(1)

    async def post(self, path, data=None, client=None, token=True, **kwargs):
        data = dict(data or {})
        if token:
            data["csrf"] = await self.csrf(client)
        reply = await (client or self.client).post(path, data=data, allow_redirects=False, **kwargs)
        return reply, await reply.text()

    async def settings_page(self):
        reply, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertEqual(reply.status, 200)
        return text


# --------------------------------------------------------------------------- who gets in


class LoginTests(WebCase):
    async def test_every_page_needs_the_login(self):
        for path in ("/", "/servers", f"/servers/{GUILD_ID}", "/logs", "/restart", "/backup/download"):
            reply, _ = await self.get(path)
            self.assertEqual(reply.status, 303, path)
            self.assertEqual(reply.headers["Location"], "/login", path)

    async def test_every_button_needs_the_login(self):
        for path in ("/restart", "/backup/now", "/logout", f"/servers/{GUILD_ID}/settings/general"):
            reply = await self.client.post(path, data={"csrf": "anything"}, allow_redirects=False)
            self.assertEqual(reply.status, 303, path)
            self.assertEqual(reply.headers["Location"], "/login", path)

    async def test_the_login_page(self):
        reply, text = await self.get("/login")
        self.assertEqual(reply.status, 200)
        self.assertIn('type="password"', text)
        self.assertNotIn("Servers", text)  # no menu before logging in

    async def test_a_wrong_password_is_refused(self):
        reply = await self.client.post("/login", data={"password": "wrong"}, allow_redirects=False)
        self.assertEqual(reply.status, 401)
        self.assertIn("isn&#x27;t the password", await reply.text())
        self.assertNotIn(w.COOKIE_NAME, reply.cookies)
        self.assertEqual((await self.get("/"))[0].status, 303)

    async def test_the_right_password_opens_the_door(self):
        reply = await self.login()
        cookie = reply.cookies[w.COOKIE_NAME]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual((await self.get("/"))[0].status, 200)
        self.assertEqual((await self.get("/login"))[0].status, 303)  # already in: straight to the overview

    async def test_five_wrong_passwords_lock_the_address_out_even_for_the_right_one(self):
        for _ in range(5):
            await self.client.post("/login", data={"password": "nope"}, allow_redirects=False)
        reply = await self.client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        self.assertEqual(reply.status, 429)
        self.assertIn("Too many wrong passwords", await reply.text())
        self.assertEqual((await self.get("/"))[0].status, 303)
        self.now += 601
        await self.login()  # the lock is over

    async def test_logging_out_ends_the_session(self):
        await self.login()
        reply, _ = await self.post("/logout")
        self.assertEqual(reply.status, 303)
        self.assertEqual((await self.get("/"))[0].status, 303)

    async def test_a_session_ends_by_itself(self):
        await self.login()
        self.assertEqual((await self.get("/"))[0].status, 200)
        self.now += w.SESSION_SECONDS + 1
        self.assertEqual((await self.get("/"))[0].status, 303)

    async def test_another_browser_has_its_own_session(self):
        await self.login()
        other = TestClient(self.server)
        await other.start_server()
        self.addAsyncCleanup(other.close)
        reply, _ = await self.get("/", other)
        self.assertEqual(reply.status, 303)

    async def test_a_made_up_session_cookie_gets_nowhere(self):
        self.client.session.cookie_jar.update_cookies({w.COOKIE_NAME: "a" * 43})
        self.assertEqual((await self.get("/"))[0].status, 303)


class ForgeryTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    async def test_a_button_without_the_secret_number_does_nothing(self):
        for token in ("", "wrong"):
            reply = await self.client.post("/backup/now", data={"csrf": token}, allow_redirects=False)
            self.assertEqual(reply.status, 403)
            self.assertIn("expired", await reply.text())
        reply = await self.client.post("/backup/now", data={}, allow_redirects=False)
        self.assertEqual(reply.status, 403)

    async def test_a_button_pressed_from_another_website_does_nothing(self):
        token = await self.csrf()
        for origin in ("http://evil.example", "null", "https://127.0.0.1.evil.example"):
            reply = await self.client.post("/backup/now", data={"csrf": token}, headers={"Origin": origin}, allow_redirects=False)
            self.assertEqual(reply.status, 403, origin)
        own = f"http://127.0.0.1:{self.server.port}"
        reply = await self.client.post("/backup/now", data={"csrf": token}, headers={"Origin": own}, allow_redirects=False)
        self.assertEqual(reply.status, 303)

    async def test_the_login_form_also_checks_where_it_came_from(self):
        reply = await self.client.post("/login", data={"password": PASSWORD}, headers={"Origin": "http://evil.example"}, allow_redirects=False)
        self.assertEqual(reply.status, 403)

    async def test_other_host_names_are_refused(self):
        for host in ("evil.example.com", "botpi.local.evil.com"):
            reply = await self.client.get("/login", headers={"Host": host}, allow_redirects=False)
            self.assertEqual(reply.status, 400, host)
        reply = await self.client.get("/login", headers={"Host": "botpi.local:8080"}, allow_redirects=False)
        self.assertIn(reply.status, (200, 303))


class SafetyHeaderTests(WebCase):
    async def test_every_page_carries_the_safety_headers(self):
        await self.login()
        for path in ("/", "/servers", "/logs", "/login", "/no-such-page"):
            reply, _ = await self.get(path)
            headers = reply.headers
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"], path)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"], path)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff", path)
            self.assertEqual(headers["X-Frame-Options"], "DENY", path)
            self.assertEqual(headers["Referrer-Policy"], "same-origin", path)  # "no-referrer" makes browsers send Origin: null on forms
        self.assertEqual((await self.get("/"))[0].headers["Cache-Control"], "no-store")

    async def test_the_style_sheet_and_script_need_no_login(self):
        reply, text = await self.get("/static/dashboard.css")
        self.assertEqual(reply.status, 200)
        self.assertIn("text/css", reply.headers["Content-Type"])
        self.assertIn("--gold", text)
        reply, text = await self.get("/static/restarting.js")
        self.assertEqual(reply.status, 200)
        self.assertIn("javascript", reply.headers["Content-Type"])

    async def test_unknown_pages_are_a_plain_error(self):
        await self.login()
        reply, text = await self.get("/nothing-here")
        self.assertEqual(reply.status, 404)
        self.assertIn("no such page", text)
        for path in ("/servers/999", "/servers/abc", "/servers/" + "9" * 40):
            self.assertEqual((await self.get(path))[0].status, 404, path)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/nonsense")
        self.assertEqual(reply.status, 404)

    async def test_a_page_that_breaks_shows_a_plain_error_and_the_log_has_the_story(self):
        await self.login()
        with unittest.mock.patch.object(web.pages, "servers_page", side_effect=RuntimeError("kaboom")), self.assertLogs("modbot.web", "ERROR"):
            reply, text = await self.get("/servers")
        self.assertEqual(reply.status, 500)
        self.assertNotIn("kaboom", text)  # the details stay in the log


# --------------------------------------------------------------------------- the pages


class PageTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    async def test_overview(self):
        reply, text = await self.get("/")
        self.assertEqual(reply.status, 200)
        for word in ("Overview", "Uptime", "Ping", "Servers", "Members", "Controls", "Back up now"):
            self.assertIn(word, text)
        self.assertIn('http-equiv="refresh"', text)  # it keeps itself up to date
        self.assertIn("Staying online", text)  # the status cards come from the same code as /botstatus
        self.assertIn("Memory", text)

    async def test_restart_is_switched_off_when_nothing_would_start_the_bot_again(self):
        _, text = await self.get("/")
        self.assertIn("btn danger disabled", text)
        self.assertIn("started by hand", text)

    async def test_restart_is_offered_under_the_service(self):
        self.bot.get_cog("Watchdog").supervised = True
        _, text = await self.get("/")
        self.assertIn('href="/restart"', text)
        self.assertNotIn("disabled", text.split("Controls")[1].split("Status")[0])

    async def test_servers_page(self):
        await self.bot.db.set_json(GUILD_ID, "automod", {"enabled": True})
        reply, text = await self.get("/servers")
        self.assertEqual(reply.status, 200)
        self.assertIn("Test Server", text)
        self.assertIn(f'href="/servers/{GUILD_ID}"', text)
        self.assertIn("42 members", text)
        self.assertIn("1 features on", text)

    async def test_names_from_discord_can_not_run_code_in_the_page(self):
        evil = '<script>alert(1)</script>'
        self.guild.name = evil
        self.guild.text_channels[0].name = '<img src=x onerror=alert(2)>'
        self.guild.roles[1].name = '"><b>bold</b>'
        for path in ("/servers", f"/servers/{GUILD_ID}", "/"):
            _, text = await self.get(path)
            self.assertNotIn("<script", text.lower(), path)
            self.assertNotIn("<img src=x", text, path)
            self.assertNotIn("<b>bold</b>", text, path)
        _, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", text)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", text)

    async def test_server_page_shows_forms_features_and_cases(self):
        await self.bot.db.create_case(GUILD_ID, 77, 88, "warn", "spamming <b>x</b>")
        text = await self.settings_page()
        for word in ("What&#x27;s on", "Logs, welcome and warnings", "AutoMod", "Raid protection", "XP and levels", "Casino games", "Recent cases"):
            self.assertIn(word, text)
        for group in ("general", "automod", "antiraid", "xp", "casino"):
            self.assertIn(f'action="/servers/{GUILD_ID}/settings/{group}"' if group != "xp" else 'id="xp"', text)
        self.assertIn("#1", text)
        self.assertIn("warn", text)
        self.assertIn("user 77", text)
        self.assertIn("spamming &lt;b&gt;x&lt;/b&gt;", text)
        self.assertIn("# general", text)  # channel pickers
        self.assertIn("@ Staff", text)
        self.assertNotIn("@ Booster", text)  # a bot's or booster's role can't be handed out
        self.assertNotIn("@ @everyone", text)

    async def test_xp_that_is_not_set_up_says_so(self):
        text = await self.settings_page()
        self.assertIn("Run <code>/xp setup</code> in Discord first", text)

    async def test_logs_page_shows_the_newest_lines_and_filters(self):
        buffer = logbuffer.install()
        logger = logging.getLogger("modbot.test_web_marker")
        logger.setLevel(logging.INFO)
        logger.info("marker line one")
        logger.warning("marker line <two>")
        _, text = await self.get("/logs")
        self.assertIn("marker line one", text)
        self.assertIn("marker line &lt;two&gt;", text)
        self.assertLess(text.index("marker line &lt;two&gt;"), text.index("marker line one"))  # newest first
        _, text = await self.get("/logs?level=warning&q=marker")
        self.assertNotIn("marker line one", text)
        self.assertIn("marker line &lt;two&gt;", text)
        _, text = await self.get("/logs?level=bogus&n=abc&q=" + "x" * 500)
        self.assertEqual(text.count("Nothing matches"), 1)
        _, text = await self.get("/logs?refresh=1")
        self.assertIn('http-equiv="refresh"', text)
        self.assertGreater(len(buffer), 0)


# --------------------------------------------------------------------------- saving settings


class GeneralSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    def form(self, **changes):
        base = {"modlog_channel": "22", "log_channel": "21", "welcome_channel": "23", "welcome_message": "Hi {user}!", "autorole": "12",
                "dm_on_action": "on", "warn_expiry_days": "30"}
        base.update(changes)
        return {k: v for k, v in base.items() if v is not None}

    async def test_saving_changes_the_bots_settings(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        self.assertEqual(reply.status, 303)
        self.assertEqual(reply.headers["Location"], f"/servers/{GUILD_ID}#general")
        s = await self.bot.db.get_settings(GUILD_ID)
        self.assertEqual((s["modlog_channel_id"], s["log_channel_id"], s["welcome_channel_id"], s["autorole_id"]), (22, 21, 23, 12))
        self.assertEqual((s["welcome_message"], s["dm_on_action"], s["warn_expiry_days"]), ("Hi {user}!", 1, 30))
        text = await self.settings_page()
        self.assertIn("Saved: logs, welcome and warnings.", text)
        self.assertNotIn("Saved: logs", await self.settings_page())  # shown once

    async def test_the_saved_values_are_in_the_form_afterwards(self):
        await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        text = await self.settings_page()
        self.assertRegex(text, r'<option value="22" selected>')
        self.assertIn(">Hi {user}!</textarea>", text)
        self.assertRegex(text, r'name="warn_expiry_days" value="30"')
        self.assertRegex(text, r'name="dm_on_action" checked')

    async def test_empty_choices_clear_the_setting_and_unticked_means_off(self):
        await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        await self.post(f"/servers/{GUILD_ID}/settings/general", self.form(modlog_channel="", autorole="", welcome_message="", dm_on_action=None, warn_expiry_days="0"))
        s = await self.bot.db.get_settings(GUILD_ID)
        self.assertIsNone(s["modlog_channel_id"])
        self.assertIsNone(s["autorole_id"])
        self.assertIsNone(s["welcome_message"])
        self.assertEqual((s["dm_on_action"], s["warn_expiry_days"]), (0, 0))

    async def test_a_mistake_saves_nothing_and_keeps_what_was_typed(self):
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form(warn_expiry_days="9999", welcome_message="Keep me <3"))
        self.assertEqual(reply.status, 400)
        self.assertIn("Warnings stop counting after: use a number from 0 to 365", text)
        self.assertIn("Keep me &lt;3", text)  # typed text stays, escaped
        s = await self.bot.db.get_settings(GUILD_ID)
        self.assertIsNone(s["modlog_channel_id"])  # nothing at all was saved, not even the good fields

    async def test_a_channel_from_another_server_is_refused(self):
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form(modlog_channel="999"))
        self.assertEqual(reply.status, 400)
        self.assertIn("isn&#x27;t available on this server", text)

    async def test_a_role_the_bot_can_not_give_is_refused(self):
        with unittest.mock.patch.object(FakeRole, "is_assignable", return_value=False):
            reply, text = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        self.assertEqual(reply.status, 400)
        self.assertIn("my own role must be above it", text)

    async def test_a_channel_the_bot_can_not_post_in_is_refused_like_the_command_does(self):
        class Muted(Perms):
            send_messages = False

        with unittest.mock.patch.object(FakeChannel, "permissions_for", return_value=Muted()):
            reply, text = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        self.assertEqual(reply.status, 400)
        self.assertIn("Send Messages", text)

    async def test_a_deleted_channel_is_pointed_out(self):
        await self.bot.db.update_settings(GUILD_ID, modlog_channel_id=4040)
        text = await self.settings_page()
        self.assertIn("The saved channel no longer exists", text)

    async def test_a_save_that_breaks_changes_nothing_and_says_so(self):
        with unittest.mock.patch.object(self.bot.db, "update_settings", side_effect=RuntimeError("disk full")), self.assertLogs("modbot.web", "ERROR"):
            reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/general", self.form())
        self.assertEqual(reply.status, 303)
        self.assertIn("Nothing was changed", await self.settings_page())


class AutoModSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.cog = self.bot.get_cog("AutoMod")

    async def form(self, **changes):
        values = await self.current_form()
        values.update(changes)
        return {k: v for k, v in values.items() if v is not None}

    async def current_form(self):
        """The form as the page sends it when nothing was touched."""
        from modbot import automod_engine as engine

        config = await self.cog.get_config(GUILD_ID)
        form = {"timeout_minutes": str(config["timeout_minutes"]), "banned_words": "\n".join(config["banned_words"]),
                "allowed_domains": "\n".join(config["allowed_domains"])}
        if config["enabled"]:
            form["enabled"] = "on"
        for rule, options in config["rules"].items():
            if options["enabled"]:
                form[f"{rule}_enabled"] = "on"
            form[f"{rule}_action"] = options["action"]
            if "limit" in options:
                form[f"{rule}_limit"] = str(options["limit"])
            if "interval" in options:
                form[f"{rule}_interval"] = str(options["interval"])
        self.assertEqual(set(engine.RULE_LABELS), set(config["rules"]))
        return form

    async def test_saving_changes_automod_at_once(self):
        form = await self.form(enabled="on", mentions_limit="9", spam_action="warn", links_enabled="on", timeout_minutes="30",
                               banned_words="Bad\n  WORSE \nbad\n", allowed_domains="https://www.YouTube.com/watch?v=1\nexample.org")
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/automod", form)
        self.assertEqual(reply.status, 303)
        config = await self.cog.get_config(GUILD_ID)  # the copy the bot uses while it runs
        self.assertTrue(config["enabled"])
        self.assertEqual(config["timeout_minutes"], 30)
        self.assertEqual(config["rules"]["mentions"]["limit"], 9)
        self.assertEqual(config["rules"]["spam"]["action"], "warn")
        self.assertTrue(config["rules"]["links"]["enabled"])
        self.assertEqual(config["banned_words"], ["bad", "worse"])
        self.assertEqual(config["allowed_domains"], ["youtube.com", "example.org"])
        stored = await self.bot.db.get_json(GUILD_ID, "automod")  # and the copy that survives a restart
        self.assertEqual(stored["banned_words"], ["bad", "worse"])

    async def test_ticks_that_are_removed_switch_rules_off(self):
        await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(enabled="on"))
        self.assertTrue((await self.cog.get_config(GUILD_ID))["rules"]["invites"]["enabled"])
        await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(enabled=None, invites_enabled=None))
        config = await self.cog.get_config(GUILD_ID)
        self.assertFalse(config["enabled"])
        self.assertFalse(config["rules"]["invites"]["enabled"])

    async def test_what_the_page_does_not_edit_is_kept(self):
        config = await self.cog.get_config(GUILD_ID)
        config["ignored_channels"] = [21]
        config["ignored_roles"] = [11]
        await self.cog.save_config(GUILD_ID, config)
        await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(enabled="on"))
        config = await self.cog.get_config(GUILD_ID)
        self.assertEqual((config["ignored_channels"], config["ignored_roles"]), ([21], [11]))

    async def test_bad_numbers_save_nothing(self):
        before = await self.bot.db.get_json(GUILD_ID, "automod")
        for field, value, message in (("mentions_limit", "500", "mentions per message: use a number from 1 to 50"), ("spam_interval", "1", "seconds: use a number from 2 to 60"),
                                      ("timeout_minutes", "0", "A timeout lasts"), ("caps_limit", "abc", "type a whole number")):
            reply, text = await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(enabled="on", **{field: value}))
            self.assertEqual(reply.status, 400, field)
            self.assertIn(message, text)
        self.assertEqual(await self.bot.db.get_json(GUILD_ID, "automod"), before)
        self.assertFalse((await self.cog.get_config(GUILD_ID))["enabled"])  # the remembered copy was not touched either

    async def test_an_unknown_action_is_refused(self):
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(spam_action="ban"))
        self.assertEqual(reply.status, 400)
        self.assertIn("what happens: pick one of the choices", text)

    async def test_bad_words_and_websites_are_checked(self):
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(banned_words="a"))
        self.assertEqual(reply.status, 400)
        self.assertIn("too short", text)
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(allowed_domains="notawebsite"))
        self.assertEqual(reply.status, 400)
        self.assertIn("doesn&#x27;t look like a website", text)
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/automod", await self.form(banned_words="\n".join(f"word{n}" for n in range(501))))
        self.assertEqual(reply.status, 400)
        self.assertIn("at most 500", text)

    async def test_the_page_shows_the_rules(self):
        text = await self.settings_page()
        for label in ("Discord invites", "Mass mentions", "Message spam", "Zalgo / glitch text"):
            self.assertIn(label, text)
        self.assertRegex(text, r'name="mentions_limit" value="5"')
        self.assertIn("Blocked words", text)


class AntiRaidSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    def form(self, **changes):
        base = {"enabled": "on", "join_threshold": "12", "join_interval": "20", "action": "ban", "duration_minutes": "30", "min_account_age_days": "7"}
        base.update(changes)
        return {k: v for k, v in base.items() if v is not None}

    async def test_saving(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/antiraid", self.form())
        self.assertEqual(reply.status, 303)
        stored = await self.bot.db.get_json(GUILD_ID, "antiraid")
        self.assertEqual(stored, {"enabled": True, "join_threshold": 12, "join_interval": 20, "action": "ban", "duration_minutes": 30, "min_account_age_days": 7})

    async def test_other_stored_keys_are_kept(self):
        await self.bot.db.set_json(GUILD_ID, "antiraid", {"enabled": False, "future_option": "keep me"})
        await self.post(f"/servers/{GUILD_ID}/settings/antiraid", self.form(enabled=None))
        stored = await self.bot.db.get_json(GUILD_ID, "antiraid")
        self.assertEqual(stored["future_option"], "keep me")
        self.assertFalse(stored["enabled"])

    async def test_mistakes(self):
        for field, value in (("join_threshold", "1"), ("join_interval", "301"), ("action", "nuke"), ("duration_minutes", "0"), ("min_account_age_days", "366")):
            reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/antiraid", self.form(**{field: value}))
            self.assertEqual(reply.status, 400, field)
        self.assertIsNone(await self.bot.db.get_json(GUILD_ID, "antiraid"))


class XpSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.cog = self.bot.get_cog("XP")

    async def test_without_setup_nothing_can_be_saved(self):
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/xp", {"multiplier": "2"})
        self.assertEqual(reply.status, 400)
        self.assertIn("isn&#x27;t set up", text)
        self.assertIsNone(await self.bot.db.get_json(GUILD_ID, "xp"))

    async def test_saving_keeps_the_rest_of_the_xp_settings(self):
        await self.cog.save_config(GUILD_ID, {"enabled": True, "multiplier": 1.0, "ignored": [21], "roles": {"1": 99}})
        text = await self.settings_page()
        self.assertRegex(text, r'name="multiplier" value="1\.0"')
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/xp", {"multiplier": "2,5"})
        self.assertEqual(reply.status, 303)
        config = await self.cog.config(GUILD_ID)  # the copy the bot uses
        self.assertEqual((config["enabled"], config["multiplier"], config["ignored"], config["roles"]), (False, 2.5, [21], {"1": 99}))
        self.assertEqual((await self.bot.db.get_json(GUILD_ID, "xp"))["multiplier"], 2.5)

    async def test_the_speed_is_limited(self):
        await self.cog.save_config(GUILD_ID, {"enabled": True, "multiplier": 1.0, "ignored": [], "roles": {}})
        for value in ("0", "11", "fast", ""):
            reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/xp", {"enabled": "on", "multiplier": value})
            self.assertEqual(reply.status, 400, value)
        self.assertEqual((await self.cog.config(GUILD_ID))["multiplier"], 1.0)


class CasinoSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.cog = self.bot.get_cog("Casino")

    async def test_unticked_games_are_switched_off_at_once(self):
        from modbot import casino_switches as switches

        form = {f"game_{game.key}": "on" for game in switches.GAMES if game.key not in ("slots", "rob")}
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/casino", form)
        self.assertEqual(reply.status, 303)
        self.assertEqual(await self.cog.switched_off(GUILD_ID), frozenset({"slots", "rob"}))  # what the command tree checks
        self.assertEqual((await self.bot.db.get_json(GUILD_ID, "casino_off"))["off"], ["slots", "rob"])
        text = await self.settings_page()
        self.assertRegex(text, r'name="game_coinflip" checked')
        self.assertNotRegex(text, r'name="game_slots" checked')

    async def test_everything_ticked_clears_the_list(self):
        from modbot import casino_switches as switches

        await self.cog.set_games_off(GUILD_ID, ["slots"])
        await self.post(f"/servers/{GUILD_ID}/settings/casino", {f"game_{game.key}": "on" for game in switches.GAMES})
        self.assertEqual(await self.cog.switched_off(GUILD_ID), frozenset())
        self.assertIsNone(await self.bot.db.get_json(GUILD_ID, "casino_off"))

    async def test_nothing_ticked_switches_everything_off(self):
        from modbot import casino_switches as switches

        await self.post(f"/servers/{GUILD_ID}/settings/casino", {})
        self.assertEqual(await self.cog.switched_off(GUILD_ID), frozenset(switches.KEYS))


# --------------------------------------------------------------------------- the controls


class RestartTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.watchdog = self.bot.get_cog("Watchdog")
        self.restart = unittest.mock.AsyncMock()
        self.watchdog.restart = self.restart

    async def test_it_refuses_when_nothing_would_start_the_bot_again(self):
        self.watchdog.supervised = False
        reply, text = await self.get("/restart")
        self.assertIn("isn&#x27;t possible", text)
        reply, _ = await self.post("/restart")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/"))
        self.assertIn("started by hand", (await self.get("/"))[1])
        await asyncio.sleep(0.05)
        self.restart.assert_not_called()

    async def test_it_asks_first(self):
        self.watchdog.supervised = True
        _, text = await self.get("/restart")
        self.assertIn("Restart the bot?", text)
        self.assertIn("Yes, restart now", text)
        await asyncio.sleep(0.05)
        self.restart.assert_not_called()  # looking at the question does nothing

    async def test_confirming_restarts_the_bot_after_the_answer_has_gone_out(self):
        self.watchdog.supervised = True
        with unittest.mock.patch.object(web, "RESTART_DELAY", 0.01), self.assertLogs("modbot.web", "WARNING"):
            self.dash.restart_delay = 0.01
            reply, _ = await self.post("/restart")
            self.assertEqual((reply.status, reply.headers["Location"]), (303, "/restarting"))
            self.restart.assert_not_called()
            for _ in range(100):
                if self.restart.called:
                    break
                await asyncio.sleep(0.02)
        self.restart.assert_awaited_once()
        args, kwargs = self.restart.call_args
        self.assertEqual((kwargs["code"], kwargs["reason"], kwargs["level"]), (0, "stop", logging.WARNING))
        self.assertIn("dashboard", args[0])

    async def test_a_forged_restart_does_nothing(self):
        self.watchdog.supervised = True
        reply = await self.client.post("/restart", data={"csrf": "forged"}, allow_redirects=False)
        self.assertEqual(reply.status, 403)
        await asyncio.sleep(0.05)
        self.restart.assert_not_called()

    async def test_the_waiting_page_works_without_a_login(self):
        other = TestClient(self.server)
        await other.start_server()
        self.addAsyncCleanup(other.close)
        reply, text = await self.get("/restarting", other)
        self.assertEqual(reply.status, 200)
        self.assertIn("Restarting", text)
        self.assertIn('src="/static/restarting.js"', text)
        self.assertNotIn("Servers", text)

    async def test_a_second_restart_while_one_is_going_is_not_offered(self):
        self.watchdog.supervised = True
        self.watchdog.restart_requested = True
        _, text = await self.get("/")
        self.assertIn("already restarting", text)
        self.assertIn("btn danger disabled", text)

    async def test_the_watchdog_itself_understands_a_requested_restart(self):
        from modbot.cogs.watchdog import Watchdog

        cog = Watchdog(SimpleNamespace(config=SimpleNamespace(database_path=":memory:", offline_restart_minutes=15), is_ready=lambda: True,
                                       is_closed=lambda: False, latency=0.1, guilds=[], close=unittest.mock.AsyncMock(), exit_code=-1,
                                       stop_reason="?", stop_task=None))
        with unittest.mock.patch("modbot.cogs.watchdog.os._exit"), self.assertLogs("modbot.cogs.watchdog", "WARNING"):
            await cog.restart("it was restarted from the dashboard", code=0, reason="stop", level=logging.WARNING)
        cog._hard_stop.cancel()
        await cog.bot.stop_task
        self.assertEqual((cog.bot.exit_code, cog.bot.stop_reason), (0, "stop"))
        self.assertTrue(cog.restart_requested)
        cog.bot.close.assert_awaited_once()


class BackupTests(WebCase):
    file_database = True

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    async def test_nothing_to_download_before_the_first_backup(self):
        reply, _ = await self.get("/backup/download")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/"))
        self.assertIn("no backup to download", (await self.get("/"))[1])
        self.assertNotIn("Download the newest backup", (await self.get("/"))[1])

    async def test_backing_up_and_downloading_the_result(self):
        await self.bot.db.update_settings(GUILD_ID, welcome_message="remember me")
        reply, _ = await self.post("/backup/now")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/"))
        _, text = await self.get("/")
        self.assertIn("Backed up: modbot-", text)
        self.assertIn("Download the newest backup", text)
        reply = await self.client.get("/backup/download", allow_redirects=False)
        body = await reply.read()
        self.assertEqual(reply.status, 200)
        self.assertTrue(body.startswith(b"SQLite format 3"))
        self.assertIn(b"remember me", body)
        self.assertRegex(reply.headers["Content-Disposition"], r'^attachment; filename="modbot-[\d_-]+\.db"$')
        self.assertEqual(reply.headers["Cache-Control"], "no-store")

    async def test_the_download_needs_the_login(self):
        await self.post("/backup/now")
        other = TestClient(self.server)
        await other.start_server()
        self.addAsyncCleanup(other.close)
        reply, _ = await self.get("/backup/download", other)
        self.assertEqual(reply.status, 303)

    async def test_a_backup_that_fails_says_why(self):
        from modbot.cogs.ops import BackupError

        with unittest.mock.patch.object(self.bot.get_cog("Ops"), "make_backup", side_effect=BackupError("The disk is full.")):
            reply, _ = await self.post("/backup/now")
        self.assertEqual(reply.status, 303)
        self.assertIn("The backup didn&#x27;t work. The disk is full.", (await self.get("/"))[1])

    async def test_a_backup_that_crashes_says_so_without_the_details(self):
        with unittest.mock.patch.object(self.bot.get_cog("Ops"), "make_backup", side_effect=RuntimeError("secret detail")), self.assertLogs("modbot.web", "ERROR"):
            await self.post("/backup/now")
        text = (await self.get("/"))[1]
        self.assertIn("didn&#x27;t work", text)
        self.assertNotIn("secret detail", text)


class MemoryDatabaseBackupTests(WebCase):
    async def test_a_database_that_is_not_a_file_can_not_be_backed_up(self):
        await self.login()
        await self.post("/backup/now")
        self.assertIn("isn&#x27;t a file on disk", (await self.get("/"))[1])


# --------------------------------------------------------------------------- starting it from the settings


class StartTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, **settings):
        from modbot.cogs.dashboard import DashboardCog

        config = SimpleNamespace(web_enabled=True, web_password=PASSWORD, web_host="127.0.0.1", web_port=0, **settings)
        cog = DashboardCog(SimpleNamespace(config=config))
        self.addAsyncCleanup(cog.cog_unload)
        return cog

    async def test_off_by_default(self):
        from modbot.cogs.dashboard import DashboardCog

        cog = DashboardCog(SimpleNamespace(config=SimpleNamespace(web_enabled=False, web_password=PASSWORD)))
        await cog.cog_load()
        self.assertIsNone(cog.server)

    async def test_a_weak_password_keeps_it_off_but_not_the_bot(self):
        cog = await self.start()
        cog.bot.config.web_password = "password"
        with self.assertLogs("modbot.cogs.dashboard", "ERROR") as logs:
            await cog.cog_load()
        self.assertIsNone(cog.server)
        self.assertIn("NOT started", logs.output[0])
        self.assertIn("well-known", logs.output[0])
        self.assertNotIn("password\"", logs.output[0])

    async def test_a_port_that_is_taken_keeps_it_off_but_not_the_bot(self):
        blocker = await asyncio.start_server(lambda r, w_: None, "127.0.0.1", 0)
        self.addAsyncCleanup(self._close, blocker)
        cog = await self.start()
        cog.bot.config.web_port = blocker.sockets[0].getsockname()[1]
        with self.assertLogs("modbot.cogs.dashboard", "ERROR") as logs:
            await cog.cog_load()
        self.assertIsNone(cog.server)
        self.assertIn("another WEB_PORT", logs.output[0])

    @staticmethod
    async def _close(server):
        server.close()
        await server.wait_closed()

    async def test_it_starts_and_stops(self):
        cog = await self.start()
        with self.assertLogs("modbot.cogs.dashboard", "INFO") as logs:
            await cog.cog_load()
        self.assertIsNotNone(cog.server)
        self.assertIn("The dashboard is running", logs.output[0])
        self.assertNotIn(PASSWORD, logs.output[0])
        await cog.cog_unload()
        self.assertIsNone(cog.server)

    async def test_the_real_cog_is_part_of_the_bot_and_does_nothing_unless_switched_on(self):
        bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await bot.setup_hook()
        try:
            self.assertIn("modbot.cogs.dashboard", bot.extensions)
            self.assertIsNone(bot.get_cog("DashboardCog").server)
        finally:
            await bot.close()


class ConfigTests(unittest.TestCase):
    def test_the_settings_come_from_the_environment(self):
        env = {"DISCORD_TOKEN": "t" * 30, "WEB_ENABLED": "true", "WEB_PASSWORD": "  my-long-password ", "WEB_HOST": "127.0.0.1", "WEB_PORT": "9000"}
        with unittest.mock.patch.dict(os.environ, env, clear=True), unittest.mock.patch("modbot.config.load_dotenv"):
            config = Config.from_env()
        self.assertEqual((config.web_enabled, config.web_password, config.web_host, config.web_port), (True, "my-long-password", "127.0.0.1", 9000))
        self.assertNotIn("my-long-password", repr(config))

    def test_the_defaults_keep_it_off_and_private_to_the_network(self):
        with unittest.mock.patch.dict(os.environ, {"DISCORD_TOKEN": "t" * 30}, clear=True), unittest.mock.patch("modbot.config.load_dotenv"):
            config = Config.from_env()
        self.assertEqual((config.web_enabled, config.web_password, config.web_host, config.web_port), (False, "", "0.0.0.0", 8080))

    def test_a_silly_port_is_put_in_range_and_a_word_is_a_setup_problem(self):
        with unittest.mock.patch.dict(os.environ, {"DISCORD_TOKEN": "t" * 30, "WEB_PORT": "22"}, clear=True), unittest.mock.patch("modbot.config.load_dotenv"):
            self.assertEqual(Config.from_env().web_port, 1024)
        with unittest.mock.patch.dict(os.environ, {"DISCORD_TOKEN": "t" * 30, "WEB_PORT": "http"}, clear=True), unittest.mock.patch("modbot.config.load_dotenv"):
            with self.assertRaises(SystemExit):
                Config.from_env()


if __name__ == "__main__":
    unittest.main()
