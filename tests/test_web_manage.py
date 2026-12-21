"""The version-12 dashboard: tickets, self-assign roles and live alerts managed on the website."""

import html
import itertools
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modbot import notify_engine as engine
from modbot.cogs.selfroles import MAX_ROLES, SELFROLES_KEY
from modbot.cogs.tickets import DEFAULT_PANEL_TEXT, DEFAULT_PANEL_TITLE, TICKET_KEY
from modbot.notify_engine import NotifyError, Status
from modbot.notify_sources import Resolved
from modbot.ranks import STAFF_KEY
from modbot.utils import ModError
from test_web import GUILD_ID, FakeRole, WebCase


def gone():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


def refused(text="Missing Access"):
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), text)


class SiteCase(WebCase):
    """A logged-in dashboard whose channels record what the bot posts and edits."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.numbers = itertools.count(9000)
        self.sent: list[tuple[str, dict]] = []  # (channel name, what was sent)
        self.edits: list[tuple[str, int, dict]] = []  # (channel name, message id, what it was changed to)
        self.deleted_messages: set[int] = set()
        for channel in self.guild.text_channels:
            channel.send = AsyncMock(side_effect=self._sender(channel))
            channel.get_partial_message = self._partial(channel)

    def _sender(self, channel):
        async def send(content=None, **kwargs):
            self.sent.append((channel.name, {"content": content, **kwargs}))
            return SimpleNamespace(id=next(self.numbers), channel=channel)

        return send

    def _partial(self, channel):
        def partial(message_id):
            async def edit(**kwargs):
                if message_id in self.deleted_messages:
                    raise gone()
                self.edits.append((channel.name, message_id, kwargs))

            return SimpleNamespace(id=message_id, edit=edit)

        return partial

    async def follow(self, reply):
        """The page a redirect leads to, as the person reads it (the flash message is on it)."""
        self.assertEqual(reply.status, 303, await reply.text())
        _, text = await self.get(reply.headers["Location"])
        return html.unescape(text)

    async def tickets(self):
        return await self.bot.db.get_json(GUILD_ID, TICKET_KEY)

    async def save_tickets(self, data=None, **kwargs):
        form = {"support_role": "11", "category": "31", "panel_channel": "21", "panel_title": "Help desk", "panel_text": "Press the button."}
        form.update(data or {})
        form.update(kwargs)
        return await self.post(f"/servers/{GUILD_ID}/settings/tickets", form)


class TicketSiteTests(SiteCase):
    async def test_the_group_and_its_buttons_are_on_the_server_page(self):
        text = await self.settings_page()
        self.assertIn('id="tickets"', text)
        self.assertIn("Save and send the ticket message", text)
        self.assertIn("Switch tickets off", text)
        self.assertIn('name="do"', text)
        self.assertIn('<option value="31"', text)  # the categories are offered

    async def test_save_keeps_the_settings_without_sending_anything(self):
        reply, _ = await self.save_tickets()
        self.assertEqual(reply.status, 303)
        config = await self.tickets()
        self.assertEqual((config["support_role_id"], config["category_id"], config["panel_channel_id"]), (11, 31, 21))
        self.assertEqual((config["panel_title"], config["panel_text"]), ("Help desk", "Press the button."))
        self.assertNotIn("panel_message_id", config)
        self.assertEqual(self.sent, [])

    async def test_send_posts_the_button_message_and_remembers_it(self):
        reply, _ = await self.save_tickets(do="send")
        self.assertEqual(reply.status, 303)
        self.assertEqual([name for name, _ in self.sent], ["general"])
        message = self.sent[0][1]
        self.assertEqual((message["embed"].title, message["embed"].description), ("Help desk", "Press the button."))
        self.assertEqual(type(message["view"]).__name__, "TicketPanel")  # the cog module is loaded again by the bot, so compare by name
        config = await self.tickets()
        self.assertEqual((config["panel_channel_id"], config["panel_message_id"]), (21, 9000))
        self.assertEqual(config["support_role_id"], 11)
        _, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("ticket message was sent to #general", text)

    async def test_sending_again_edits_the_same_message(self):
        await self.save_tickets(do="send")
        reply, _ = await self.save_tickets(do="send", panel_title="Support", panel_text="New words.")
        self.assertEqual(reply.status, 303)
        self.assertEqual(len(self.sent), 1)  # no second message
        (name, message_id, change), = self.edits
        self.assertEqual((name, message_id), ("general", 9000))
        self.assertEqual(change["embed"].title, "Support")
        self.assertEqual(type(change["view"]).__name__, "TicketPanel")
        config = await self.tickets()
        self.assertEqual((config["panel_message_id"], config["panel_title"]), (9000, "Support"))
        _, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("ticket message in #general was updated", text)

    async def test_a_deleted_ticket_message_is_replaced(self):
        await self.save_tickets(do="send")
        self.deleted_messages.add(9000)
        await self.save_tickets(do="send")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual((await self.tickets())["panel_message_id"], 9001)

    async def test_a_different_channel_gets_a_new_message(self):
        await self.save_tickets(do="send")
        await self.save_tickets(do="send", panel_channel="23")
        self.assertEqual([name for name, _ in self.sent], ["general", "welcome"])
        self.assertEqual(self.edits, [])
        config = await self.tickets()
        self.assertEqual((config["panel_channel_id"], config["panel_message_id"]), (23, 9001))

    async def test_saving_without_sending_keeps_the_message_for_later_edits(self):
        await self.save_tickets(do="send")
        await self.save_tickets(panel_title="Quietly changed")
        self.assertEqual((await self.tickets())["panel_message_id"], 9000)
        await self.save_tickets(do="send")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.edits), 1)

    async def test_picking_another_channel_without_sending_forgets_the_old_message(self):
        await self.save_tickets(do="send")
        await self.save_tickets(panel_channel="23")
        config = await self.tickets()
        self.assertEqual(config["panel_channel_id"], 23)
        self.assertNotIn("panel_message_id", config)

    async def test_ticket_numbers_carry_on(self):
        await self.bot.db.set_json(GUILD_ID, TICKET_KEY, {"support_role_id": 12, "category_id": None, "counter": 41})
        await self.save_tickets(do="send")
        self.assertEqual((await self.tickets())["counter"], 41)

    async def test_the_staff_role_is_needed(self):
        reply, text = await self.save_tickets(support_role="")
        self.assertEqual(reply.status, 400)
        self.assertIn("choose the role that answers tickets", text)
        self.assertIsNone(await self.tickets())

    async def test_sending_needs_a_channel(self):
        reply, text = await self.save_tickets(do="send", panel_channel="")
        self.assertEqual(reply.status, 400)
        self.assertIn("choose where the message goes", text)
        self.assertIsNone(await self.tickets())
        self.assertEqual(self.sent, [])

    async def test_made_up_choices_are_refused(self):
        for field, value in (("support_role", "999"), ("panel_channel", "999"), ("category", "21"), ("category", "abc")):
            reply, _ = await self.save_tickets(**{field: value})
            self.assertEqual(reply.status, 400, (field, value))
        self.assertIsNone(await self.tickets())

    async def test_a_category_is_optional(self):
        reply, _ = await self.save_tickets(category="")
        self.assertEqual(reply.status, 303)
        self.assertIsNone((await self.tickets())["category_id"])

    async def test_empty_words_fall_back_to_the_defaults(self):
        await self.save_tickets(do="send", panel_title="", panel_text="")
        embed = self.sent[0][1]["embed"]
        self.assertEqual((embed.title, embed.description), (DEFAULT_PANEL_TITLE, DEFAULT_PANEL_TEXT))

    async def test_too_long_words_are_refused(self):
        reply, text = await self.save_tickets(panel_title="x" * 101)
        self.assertEqual(reply.status, 400)
        self.assertIn("at most 100", text)
        reply, _ = await self.save_tickets(panel_text="x" * 1501)
        self.assertEqual(reply.status, 400)

    async def test_the_channel_must_let_the_bot_post(self):
        for channel in self.guild.text_channels:
            channel.permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=False, embed_links=True)
        reply, text = await self.save_tickets(do="send")
        self.assertEqual(reply.status, 400)
        self.assertIn("Send Messages", text)
        self.assertIsNone(await self.tickets())

    async def test_when_discord_refuses_nothing_is_saved(self):
        self.guild.text_channels[0].send = AsyncMock(side_effect=refused("Missing Permissions"))
        reply, text = await self.save_tickets(do="send")
        self.assertEqual(reply.status, 400)
        self.assertIn("let me post the ticket message there (Missing Permissions)", text)
        self.assertIn("Nothing was changed", text)
        self.assertIsNone(await self.tickets())

    async def test_switching_off_removes_the_settings(self):
        await self.save_tickets(do="send")
        reply, _ = await self.save_tickets(do="off")
        self.assertEqual(reply.status, 303)
        self.assertIsNone(await self.tickets())
        _, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("Tickets are switched off", text)
        reply, _ = await self.save_tickets(do="off")
        _, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("Tickets were not switched on", text)

    async def test_the_saved_settings_are_shown_again(self):
        await self.save_tickets(do="send", panel_title="Help <b>desk</b>")
        text = await self.settings_page()
        self.assertIn("Help &lt;b&gt;desk&lt;/b&gt;", text)
        self.assertNotIn("Help <b>desk</b>", text)
        self.assertRegex(text, r'<option value="11"[^>]*selected')

    async def test_a_deleted_category_is_pointed_out(self):
        await self.save_tickets()
        self.guild.categories = [c for c in self.guild.categories if c.id != 31]
        text = await self.settings_page()
        self.assertIn("saved category no longer exists", text)

    async def test_changes_go_into_the_history(self):
        await self.save_tickets(do="send")
        _, text = await self.get("/history")
        self.assertIn("tickets", text.lower())

    async def test_a_csrf_token_is_needed(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/tickets", {"support_role": "11", "do": "send"}, token=False)
        self.assertIn(reply.status, (400, 403))
        self.assertEqual(self.sent, [])

    async def test_the_slash_command_records_its_panel_too(self):
        cog = self.bot.get_cog("Tickets")
        await self.bot.db.set_json(GUILD_ID, TICKET_KEY, {"support_role_id": 12, "category_id": None, "counter": 7})
        channel = self.guild.get_channel(22)
        message = await cog.configure(self.guild, channel, self.guild.get_role(11), None, "T", "D")
        self.assertEqual(message.id, 9000)
        config = await self.tickets()
        self.assertEqual((config["counter"], config["panel_channel_id"], config["panel_message_id"], config["panel_title"]), (7, 22, 9000, "T"))
        self.assertIsNone(await cog.configure(self.guild, channel, self.guild.get_role(11), None, "T", "D", post=False))


# --------------------------------------------------------------------------- the role menu


class RoleSiteTests(SiteCase):
    base = f"/servers/{GUILD_ID}/roles"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.guild.roles += [FakeRole(14, "Admins", 8, administrator=True), FakeRole(15, "Boss", 60), FakeRole(16, "Gamers", 3), FakeRole(17, "Artists", 3)]
        self.cog = self.bot.get_cog("SelfRoles")
        self.cog.refresh_panel = AsyncMock(return_value=True)
        self.cog.configure = AsyncMock(return_value=(self.guild.get_channel(21), True, []))

    async def set_up(self, *entries, channel=21):
        roles = [{"role_id": rid, "label": name, "emoji": None, "description": None} for rid, name in entries]
        await self.bot.db.set_json(GUILD_ID, SELFROLES_KEY, {"channel_id": channel, "message_id": 500, "roles": roles, "defaults_added": True})

    async def menu(self):
        return (await self.bot.db.get_json(GUILD_ID, SELFROLES_KEY) or {}).get("roles")

    async def test_the_page_offers_to_set_the_menu_up(self):
        _, text = await self.get(self.base)
        self.assertIn("isn&#x27;t set up yet", text)
        self.assertIn("Gamers", text)  # the starter roles are named
        self.assertIn("Set up the role menu", text)
        self.assertIn('<option value="22">#mod-log</option>', text)
        self.assertNotIn("Add a role", text)

    async def test_setup_makes_a_channel_and_hands_the_free_games_role_over(self):
        await self.bot.db.set_json(GUILD_ID, "freegames", {"role_id": 12})
        text = await self.follow((await self.post(f"{self.base}/setup", {"channel": ""}))[0])
        self.assertIn("The role menu is in #general (I made the channel).", text)
        args, kwargs = self.cog.configure.call_args
        self.assertEqual(args[1], None)
        self.assertEqual(kwargs["extra_role"].id, 12)

    async def test_setup_in_a_chosen_channel_and_with_a_warning(self):
        self.cog.configure = AsyncMock(return_value=(self.guild.get_channel(22), False, ["Couldn't create the 🎮 Gamers role: Missing Permissions"]))
        text = await self.follow((await self.post(f"{self.base}/setup", {"channel": "22"}))[0])
        self.assertIn("The role menu is in #mod-log.", text)
        self.assertIn("Couldn't create the 🎮 Gamers role", text)
        self.assertEqual(self.cog.configure.call_args.args[1].id, 22)

    async def test_setup_refuses_a_channel_that_is_not_there(self):
        text = await self.follow((await self.post(f"{self.base}/setup", {"channel": "999"}))[0])
        self.assertIn("isn't available on this server any more", text)
        self.cog.configure.assert_not_called()

    async def test_setup_says_so_when_discord_refuses(self):
        self.cog.configure = AsyncMock(side_effect=refused("Missing Permissions"))
        text = await self.follow((await self.post(f"{self.base}/setup", {"channel": ""}))[0])
        self.assertIn("Discord wouldn't let me do that (Missing Permissions)", text)

    async def test_a_crash_is_reported_without_details(self):
        self.cog.configure = AsyncMock(side_effect=RuntimeError("secret detail"))
        text = await self.follow((await self.post(f"{self.base}/setup", {"channel": ""}))[0])
        self.assertIn("something went wrong", text)
        self.assertNotIn("secret detail", text)

    async def test_the_menu_is_listed_and_only_fitting_roles_can_be_added(self):
        await self.bot.db.set_json(GUILD_ID, "setup", {STAFF_KEY: 11})  # Staff is a staff role: never in the menu
        await self.set_up((12, "Members"))
        _, text = await self.get(self.base)
        self.assertIn("In the menu (1 of 25)", text)
        self.assertIn("The menu is in <strong>#general</strong>", text)
        add_form = text[text.index("Add a role"):]
        for name in ("Gamers", "Artists"):
            self.assertIn(f">{name}</option>", add_form)
        for name in ("Staff", "Members", "Admins", "Boss", "Booster"):  # staff role, already in, powerful, above the bot, managed
            self.assertNotIn(f">{name}</option>", add_form)

    async def test_adding_a_role(self):
        await self.set_up((12, "Members"))
        reply, _ = await self.post(f"{self.base}/add", {"role": "16", "label": "Gaming", "emoji": "🎮", "description": "Find players"})
        text = await self.follow(reply)
        self.assertIn("Gamers is in the role menu.", text)
        entry = next(e for e in await self.menu() if e["role_id"] == 16)
        self.assertEqual((entry["label"], entry["emoji"], entry["description"]), ("Gaming", "🎮", "Find players"))
        self.cog.refresh_panel.assert_awaited()

    async def test_empty_words_use_the_role_name(self):
        await self.set_up()
        await self.post(f"{self.base}/add", {"role": "16", "label": "", "emoji": "", "description": ""})
        entry = (await self.menu())[0]
        self.assertEqual((entry["label"], entry["emoji"], entry["description"]), ("Gamers", None, None))

    async def test_a_powerful_role_is_refused(self):
        await self.set_up()
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "14"}))[0])
        self.assertIn("powerful permissions (administrator)", text)
        self.assertEqual(await self.menu(), [])

    async def test_a_role_above_the_bot_is_refused(self):
        await self.set_up()
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "15"}))[0])
        self.assertIn("above my highest role", text)
        self.assertEqual(await self.menu(), [])

    async def test_a_staff_role_is_refused(self):
        await self.bot.db.set_json(GUILD_ID, "setup", {STAFF_KEY: 11})
        await self.set_up()
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "11"}))[0])
        self.assertIn("staff or restriction roles", text)

    async def test_nonsense_is_refused(self):
        await self.set_up()
        for data, words in (({"role": "999"}, "isn't available"), ({"role": ""}, "pick the role to add"), ({"role": "16", "emoji": "notanemoji"}, "understand that emoji"),
                            ({"role": "16", "label": "x" * 61}, "at most 60"), ({"role": "16", "emoji": "x" * 41}, "at most 40"), ({"role": "16", "description": "x" * 81}, "at most 80")):
            text = await self.follow((await self.post(f"{self.base}/add", data))[0])
            self.assertIn(words, text, data)
        self.assertEqual(await self.menu(), [])

    async def test_adding_needs_a_menu(self):
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "16"}))[0])
        self.assertIn("isn't set up yet", text)

    async def test_a_full_menu_takes_no_more(self):
        await self.set_up(*[(1000 + n, f"R{n}") for n in range(MAX_ROLES)])
        _, text = await self.get(self.base)
        self.assertIn("The menu is full", text)
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "16"}))[0])
        self.assertIn("The menu is full", text)
        self.assertEqual(len(await self.menu()), MAX_ROLES)

    async def test_when_discord_refuses_the_menu_stays_as_it_was(self):
        await self.set_up((12, "Members"))
        self.cog.refresh_panel = AsyncMock(side_effect=refused("Missing Access"))
        text = await self.follow((await self.post(f"{self.base}/add", {"role": "16"}))[0])
        self.assertIn("Discord wouldn't accept that change (I don't have permission for that.", text)
        self.assertIn("so the menu was left as it was", text)
        self.assertEqual([e["role_id"] for e in await self.menu()], [12])

    async def test_removing_a_role(self):
        await self.set_up((12, "Members"), (16, "Gamers"))
        text = await self.follow((await self.post(f"{self.base}/remove", {"role": "12"}))[0])
        self.assertIn("Members is no longer in the menu. Members keep the role.", text)
        self.assertEqual([e["role_id"] for e in await self.menu()], [16])
        self.cog.refresh_panel.assert_awaited()

    async def test_removing_a_role_that_is_not_there(self):
        await self.set_up((12, "Members"))
        text = await self.follow((await self.post(f"{self.base}/remove", {"role": "16"}))[0])
        self.assertIn("isn't in the menu", text)
        text = await self.follow((await self.post(f"{self.base}/remove", {"role": "abc"}))[0])
        self.assertIn("Pick a role to remove", text)

    async def test_a_role_deleted_in_discord_can_still_be_removed(self):
        await self.set_up((12, "Members"), (555, "Ghost"))
        _, text = await self.get(self.base)
        self.assertIn("role 555 (deleted in Discord)", text)
        await self.follow((await self.post(f"{self.base}/remove", {"role": "555"}))[0])
        self.assertEqual([e["role_id"] for e in await self.menu()], [12])

    async def test_removing_when_the_menu_cannot_be_redrawn(self):
        await self.set_up((12, "Members"))
        self.cog.refresh_panel = AsyncMock(side_effect=refused("Missing Access"))
        text = await self.follow((await self.post(f"{self.base}/remove", {"role": "12"}))[0])
        self.assertIn("out of the list, but Discord wouldn't let me redraw", text)
        self.assertEqual(await self.menu(), [])

    async def test_drawing_the_menu_again(self):
        await self.set_up((12, "Members"))
        text = await self.follow((await self.post(f"{self.base}/redraw", {}))[0])
        self.assertIn("The menu was drawn again.", text)
        self.cog.refresh_panel.assert_awaited_once()
        self.cog.refresh_panel = AsyncMock(return_value=False)
        text = await self.follow((await self.post(f"{self.base}/redraw", {}))[0])
        self.assertIn("There is no menu to redraw", text)
        self.cog.refresh_panel = AsyncMock(side_effect=refused("Missing Access"))
        text = await self.follow((await self.post(f"{self.base}/redraw", {}))[0])
        self.assertIn("wouldn't let me redraw the menu (Missing Access)", text)

    async def test_a_menu_whose_channel_is_gone_can_be_put_back(self):
        await self.set_up((12, "Members"), channel=999)
        _, text = await self.get(self.base)
        self.assertIn("The channel of the menu is gone", text)
        self.assertIn("Put the menu back", text)
        self.assertNotIn("Draw the menu again", text)

    async def test_changes_go_into_the_history(self):
        await self.set_up()
        await self.post(f"{self.base}/add", {"role": "16"})
        await self.post(f"{self.base}/remove", {"role": "16"})
        _, text = await self.get("/history?kind=settings")
        self.assertIn("role menu: added Gamers", text)
        self.assertIn("role menu: removed Gamers", text)

    async def test_every_change_needs_the_csrf_token(self):
        await self.set_up((12, "Members"))
        for action, data in (("setup", {}), ("redraw", {}), ("add", {"role": "16"}), ("remove", {"role": "12"})):
            reply, _ = await self.post(f"{self.base}/{action}", data, token=False)
            self.assertIn(reply.status, (400, 403), action)
        self.assertEqual([e["role_id"] for e in await self.menu()], [12])
        self.cog.configure.assert_not_called()

    async def test_an_unknown_server_is_not_found(self):
        reply, _ = await self.get("/servers/999/roles")
        self.assertEqual(reply.status, 404)
        reply, _ = await self.post("/servers/999/roles/add", {"role": "16"})
        self.assertEqual(reply.status, 404)

    async def test_the_server_page_links_to_the_new_pages(self):
        text = await self.settings_page()
        for path in ("roles", "alerts", "cases"):
            self.assertIn(f'href="/servers/{GUILD_ID}/{path}"', text)

    async def test_the_cog_checks_work_without_the_website(self):
        await self.set_up()
        owner = SimpleNamespace(id=self.guild.owner_id, top_role=None)
        self.assertIsNone(await self.cog.add_role(self.guild, owner, self.guild.get_role(16), "  Gaming ", " 🎮 ", "  "))
        entry = (await self.menu())[0]
        self.assertEqual((entry["label"], entry["emoji"], entry["description"]), ("Gaming", "🎮", None))
        with self.assertRaises(ModError):
            await self.cog.remove_role(self.guild, 17)
        await self.cog.remove_role(self.guild, 16)
        self.assertEqual(await self.menu(), [])


# --------------------------------------------------------------------------- live alerts


class FakeSources:
    def __init__(self):
        self.working = True
        self.asked = []

    def capabilities(self):
        return [("YouTube uploads", True, "works without a key"), ("Twitch", False, "backup checker only")]

    async def resolve(self, target):
        self.asked.append(target)
        if target.value == "nobody":
            raise NotifyError("I couldn't find that Twitch channel.")
        if target.value == "boom":
            raise RuntimeError("the network is down")
        return Resolved(target.platform, target.value, target.value.title(), Status(name=target.value.title()))

    async def close(self):
        pass


class LiveSiteTests(SiteCase):
    base = f"/servers/{GUILD_ID}/alerts"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("Notify")
        self.cog.sources = FakeSources()
        self.cog.configure = AsyncMock(return_value=(self.guild.get_channel(21), True, []))

    async def set_up(self, *feeds, role_id=12, channel=21):
        await self.cog._save(GUILD_ID, {"channel_id": channel, "role_id": role_id, "feeds": list(feeds)})

    async def feeds(self):
        return [f["key"] for f in (await self.cog.config(GUILD_ID) or {}).get("feeds", [])]

    async def test_the_page_offers_to_set_alerts_up(self):
        _, text = await self.get(self.base)
        self.assertIn("aren&#x27;t set up yet", text)
        self.assertIn("Set up live alerts", text)
        self.assertNotIn("Follow a creator", text)

    async def test_setup(self):
        text = await self.follow((await self.post(f"{self.base}/setup", {}))[0])
        self.assertIn("Live alerts are in #general (I made the channel).", text)
        self.cog.configure = AsyncMock(return_value=(self.guild.get_channel(22), False, ["I couldn't post the how-to in <#22>."]))
        text = await self.follow((await self.post(f"{self.base}/setup", {}))[0])
        self.assertIn("Live alerts are in #mod-log.", text)
        self.assertIn("I couldn't post the how-to", text)
        self.cog.configure = AsyncMock(side_effect=refused("Missing Permissions"))
        text = await self.follow((await self.post(f"{self.base}/setup", {}))[0])
        self.assertIn("Discord wouldn't let me do that (Missing Permissions)", text)

    async def test_the_page_shows_the_checks_and_who_is_followed(self):
        await self.set_up(engine.new_feed("twitch", "shroud", "Shroud"), {**engine.new_feed("youtube", "UC" + "a" * 22, "Cool"), "live_id": "x"})
        _, text = await self.get(self.base)
        text = html.unescape(text)
        self.assertIn("Following 2 of 25", text)
        self.assertIn('href="https://www.twitch.tv/shroud"', text)
        self.assertIn("live now", text)
        self.assertIn("✅ <strong>Alerts channel</strong> — #general", text)
        self.assertIn("✅ <strong>Ping role</strong> — Members", text)
        self.assertIn("⚠️ <strong>Twitch</strong> — backup checker only", text)
        self.assertIn("none yet", text)
        self.cog.last_cycle = (1_700_000_000.0, 3, 4)
        _, text = await self.get(self.base)
        self.assertIn("3 of 4 creators answered", text)

    async def test_the_checks_name_what_is_missing(self):
        await self.set_up(role_id=999, channel=999)
        _, text = await self.get(self.base)
        self.assertIn("❌ <strong>Alerts channel</strong> — missing", text)
        await self.set_up(role_id=999)
        _, text = await self.get(self.base)
        self.assertIn("⚠️ <strong>Ping role</strong> — missing", text)
        await self.set_up()
        self.guild.text_channels[0].permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=False, embed_links=False)
        _, text = await self.get(self.base)
        self.assertIn("missing Send Messages, Embed Links there", html.unescape(text))

    async def test_following_a_creator(self):
        await self.set_up()
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "twitch.tv/shroud"}))[0])
        self.assertIn("Following Shroud on Twitch.", text)
        self.assertEqual(await self.feeds(), ["shroud"])
        feed = (await self.cog.config(GUILD_ID))["feeds"][0]
        self.assertEqual((feed["platform"], feed["name"]), ("twitch", "Shroud"))
        _, history = await self.get("/history?kind=settings")
        self.assertIn("live alerts: followed twitch.tv/shroud", html.unescape(history))

    async def test_the_same_creator_twice(self):
        await self.set_up()
        await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "shroud"})
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "shroud"}))[0])
        self.assertIn("Shroud is already followed on Twitch.", text)
        self.assertEqual(await self.feeds(), ["shroud"])

    async def test_a_creator_that_does_not_exist_or_cannot_be_reached(self):
        await self.set_up()
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "nobody"}))[0])
        self.assertIn("I couldn't find that Twitch channel.", text)
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "boom"}))[0])
        self.assertIn("couldn't reach Twitch just now", text)
        self.assertEqual(await self.feeds(), [])

    async def test_nonsense_is_refused(self):
        await self.set_up()
        for data, words in (({"platform": "myspace", "creator": "x"}, "pick YouTube, Twitch or Kick"), ({"platform": "twitch", "creator": ""}, "type who to follow"),
                            ({"platform": "twitch", "creator": "x" * 201}, "at most 200"), ({"platform": "twitch", "creator": "!!!"}, "")):
            text = await self.follow((await self.post(f"{self.base}/add", data))[0])
            self.assertIn(words, text, data)
        self.assertEqual(await self.feeds(), [])

    async def test_following_needs_alerts_to_be_set_up(self):
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "shroud"}))[0])
        self.assertIn("aren't set up yet", text)

    async def test_the_limit(self):
        await self.set_up(*[engine.new_feed("twitch", f"user{n}", f"User{n}") for n in range(engine.MAX_FEEDS)])
        _, text = await self.get(self.base)
        self.assertIn("which is the most the bot keeps", text)
        text = await self.follow((await self.post(f"{self.base}/add", {"platform": "twitch", "creator": "shroud"}))[0])
        self.assertIn("the most I keep", text)

    async def test_unfollowing(self):
        await self.set_up(engine.new_feed("twitch", "shroud", "Shroud"), engine.new_feed("kick", "xqc", "xQc"))
        text = await self.follow((await self.post(f"{self.base}/remove", {"creator": "twitch:shroud"}))[0])
        self.assertIn("No longer following Shroud on Twitch.", text)
        self.assertEqual(await self.feeds(), ["xqc"])
        text = await self.follow((await self.post(f"{self.base}/remove", {"creator": "twitch:shroud"}))[0])
        self.assertIn("not following anyone by that name", text)
        text = await self.follow((await self.post(f"{self.base}/remove", {"creator": ""}))[0])
        self.assertIn("Pick who to stop following", text)

    async def test_the_remove_buttons_carry_the_feed_id(self):
        await self.set_up(engine.new_feed("twitch", "shroud", "Shroud"))
        _, text = await self.get(self.base)
        self.assertIn('name="creator" value="twitch:shroud"', text)

    async def test_a_name_from_the_internet_cannot_break_the_page(self):
        await self.set_up(engine.new_feed("twitch", "shroud", '<script>alert(1)</script>'))
        _, text = await self.get(self.base)
        self.assertNotIn("<script>alert", text)
        self.assertIn("&lt;script&gt;", text)

    async def test_every_change_needs_the_csrf_token(self):
        await self.set_up(engine.new_feed("twitch", "shroud", "Shroud"))
        for action, data in (("setup", {}), ("add", {"platform": "twitch", "creator": "x"}), ("remove", {"creator": "twitch:shroud"})):
            reply, _ = await self.post(f"{self.base}/{action}", data, token=False)
            self.assertIn(reply.status, (400, 403), action)
        self.assertEqual(await self.feeds(), ["shroud"])
        self.cog.configure.assert_not_called()

    async def test_the_cog_checks_work_without_the_website(self):
        await self.set_up()
        self.assertIn("Following **Shroud**", await self.cog.add_feed(self.guild, "twitch", "shroud"))
        self.assertIn("No longer following **Shroud**", await self.cog.remove_feed(self.guild, "shroud"))
        with self.assertRaises(ModError):
            await self.cog.remove_feed(self.guild, "shroud")


# --------------------------------------------------------------------------- invites, the member page and the two small switches


def make_member(user_id, name, display=None, roles=(), joined_days=30, created_days=800, bot=False):
    now = time.time()
    return SimpleNamespace(id=user_id, name=name, display_name=display or name, global_name=None, bot=bot, roles=list(roles), avatar=None, timed_out_until=None,
                           top_role=max(roles, key=lambda r: r.position, default=FakeRole(1, "@everyone", 0)), guild_permissions=SimpleNamespace(administrator=False),
                           joined_at=datetime.fromtimestamp(now - joined_days * 86400, timezone.utc), created_at=datetime.fromtimestamp(now - created_days * 86400, timezone.utc))


class PeopleCase(SiteCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        everyone = self.guild.default_role
        self.alice = make_member(1001, "alice", "Alice", roles=[everyone, self.guild.get_role(11)])
        self.bob = make_member(1002, "bob", "Bobby", roles=[everyone])
        self.members = {m.id: m for m in (self.alice, self.bob)}
        self.guild.members = list(self.members.values())
        self.guild.get_member = lambda uid: self.members.get(uid)


class InvitesSiteTests(PeopleCase):
    base = f"/servers/{GUILD_ID}/invites"

    async def test_an_empty_page(self):
        _, text = await self.get(self.base)
        self.assertIn("Nobody has joined since tracking started", text)
        self.assertIn("Nobody yet.", text)

    async def test_the_tables(self):
        now = int(time.time())
        db = self.bot.db
        await db.invite_join_add(GUILD_ID, 1002, 1001, "abc", True, now - 3600)
        await db.invite_join_add(GUILD_ID, 2001, 1001, "abc", False, now - 7200)
        await db.invite_join_add(GUILD_ID, 2002, 0, "", False, now - 100)
        await db.invite_join_add(GUILD_ID, 2003, 1002, "old", True, now - 90 * 86400)
        _, text = await self.get(self.base)
        text = html.unescape(text)
        self.assertIn("Latest joins (4 written down)", text)
        self.assertIn(f'href="/servers/{GUILD_ID}/members/1001">Alice</a>', text)
        self.assertIn("couldn't tell", text)
        self.assertEqual(text.count(">guess<"), 1)  # the uncertain one that still names an inviter
        month = text[text.index("Last 30 days"):text.index("All time")]
        self.assertIn("Alice", month)
        self.assertNotIn("Bobby", month)  # Bobby's one invite was 90 days ago
        self.assertIn("Bobby", text[text.index("All time"):])

    async def test_it_says_what_is_wrong(self):
        cog = self.bot.get_cog("Invites")
        self.guild.me.guild_permissions = SimpleNamespace(manage_guild=False)
        _, text = await self.get(self.base)
        self.assertIn("can&#x27;t read this server&#x27;s invites", text)
        await cog.save_config(GUILD_ID, {"enabled": False})
        _, text = await self.get(self.base)
        self.assertIn("switched off", text)

    async def test_a_name_from_the_internet_cannot_break_the_page(self):
        self.alice.display_name = "<script>x</script>"
        await self.bot.db.invite_join_add(GUILD_ID, 1002, 1001, "abc", True, int(time.time()))
        _, text = await self.get(self.base)
        self.assertNotIn("<script>x", text)

    async def test_the_switch_on_the_server_page(self):
        cog = self.bot.get_cog("Invites")
        cog.refresh = AsyncMock(return_value=True)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/invites", {})
        self.assertEqual((await cog.config(GUILD_ID))["enabled"], False)
        self.assertIn("invite tracking is off", await self.follow(reply))
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/invites", {"enabled": "on"})
        self.assertIn("Saved: invite tracking is on", await self.follow(reply))
        cog.refresh.assert_awaited()
        self.guild.me.guild_permissions = SimpleNamespace(manage_guild=False)
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/invites", {"enabled": "on"})
        self.assertIn("give its role the Manage Server permission", await self.follow(reply))


class EvasionSiteTests(SiteCase):
    async def test_the_switch_and_the_channel(self):
        cog = self.bot.get_cog("Evasion")
        self.assertIn('id="evasion"', await self.settings_page())
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/evasion", {"enabled": "on", "channel": "22"})
        self.assertEqual(reply.status, 303)
        self.assertEqual(await cog.config(GUILD_ID), {"enabled": True, "channel_id": 22})
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/evasion", {"channel": ""})
        self.assertEqual(await cog.config(GUILD_ID), {"enabled": False, "channel_id": 0})

    async def test_a_channel_that_is_not_there_is_refused(self):
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/evasion", {"enabled": "on", "channel": "999"})
        self.assertEqual(reply.status, 400)

    async def test_a_channel_the_bot_cannot_post_in_is_refused(self):
        self.guild.text_channels[1].permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=False, embed_links=True)
        reply, text = await self.post(f"/servers/{GUILD_ID}/settings/evasion", {"enabled": "on", "channel": "22"})
        self.assertEqual(reply.status, 400)
        self.assertIn("Send Messages", text)


class MemberSiteTests(PeopleCase):
    base = f"/servers/{GUILD_ID}/members"

    async def test_the_search_page(self):
        _, text = await self.get(self.base)
        self.assertIn("The bot knows 2 members by name", text)

    async def test_searching_by_name(self):
        _, text = await self.get(f"{self.base}?q=ali")
        self.assertIn(f'href="{self.base}/1001">Alice (@alice)</a>', html.unescape(text))
        self.assertNotIn("Bobby", text)
        _, text = await self.get(f"{self.base}?q=BOB")  # capitals do not matter and the display name is searched too
        self.assertIn("Bobby", text)
        _, text = await self.get(f"{self.base}?q=nobody")
        self.assertIn("Nobody here has a name like that", text)

    async def test_an_id_goes_straight_to_the_page(self):
        reply, _ = await self.get(f"{self.base}?q=123456789012345678")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, f"{self.base}/123456789012345678"))

    async def test_many_matches_are_cut_off(self):
        for n in range(40):
            self.guild.members.append(make_member(3000 + n, f"visitor{n}"))
        _, text = await self.get(f"{self.base}?q=visitor")
        self.assertEqual(text.count(f'href="{self.base}/3'), 25)
        self.assertIn("Only the first matches are shown", text)

    async def test_everything_about_one_member(self):
        db = self.bot.db
        await db.create_case(GUILD_ID, 1001, 1002, "warn", "spamming links")
        await db.create_case(GUILD_ID, 1001, 1002, "mute", "still spamming")
        await db.add_note(GUILD_ID, 1001, 1002, "Talked to them on the phone")
        await db.xp_add(GUILD_ID, 1001, 250)
        await db.invite_join_add(GUILD_ID, 1001, 1002, "abc", True, int(time.time()) - 86400)
        appeal = await db.appeal_create(GUILD_ID, 1001, 1, "Please let me back, I was hacked")
        await db.modmail_open(777, GUILD_ID, 1001)
        reply, text = await self.get(f"{self.base}/1001")
        self.assertEqual(reply.status, 200)
        text = html.unescape(text)
        for words in ("Alice (@alice)", "ID 1001 · in the server", "Staff", "invited by Bobby with the invite abc", "Cases (2) · 1 active warning",
                      "spamming links", "still spamming", "Talked to them on the phone", "Staff notes (1)", "Please let me back, I was hacked", "Modmail",
                      "250 XP", "1 messages"):
            self.assertIn(words, text)
        self.assertNotIn("@everyone", text)
        self.assertIn(f'href="/servers/{GUILD_ID}/cases?user=1001"', text)
        self.assertTrue(appeal)

    async def test_somebody_who_left(self):
        db = self.bot.db
        await db.create_case(GUILD_ID, 5555, 1002, "ban", "raid")
        await db.mark_add(GUILD_ID, 5555, "Gone\nGonzo", "hash", 1_700_000_000)
        await db.netban_add(5555, "spam bot", 99, 0)
        _, text = await self.get(f"{self.base}/5555")
        text = html.unescape(text)
        self.assertIn("Gone", text)
        self.assertIn("not in the server", text)
        self.assertIn("banned here", text)
        self.assertIn("on the shared ban list", text)
        self.assertIn("spam bot", text)
        self.assertIn("Gone, Gonzo", text)  # the names they had when they were banned

    async def test_an_id_nobody_knows(self):
        reply, text = await self.get(f"{self.base}/424242")
        self.assertEqual(reply.status, 200)
        self.assertIn("user 424242", text)
        self.assertIn("No cases.", text)
        self.assertIn("No notes.", text)
        self.assertNotIn("Appeals and modmail", text)

    async def test_looking_does_not_make_an_account(self):
        await self.get(f"{self.base}/1001")
        self.assertIsNone(await self.bot.db.eco_peek(GUILD_ID, 1001))

    async def test_a_member_who_has_coins_and_a_timeout(self):
        await self.bot.db.eco_adjust(GUILD_ID, 1001, wallet=50, bank=7)
        self.alice.timed_out_until = datetime.fromtimestamp(time.time() + 3600, timezone.utc)
        _, text = await self.get(f"{self.base}/1001")
        self.assertIn("50 in the wallet, 7 in the bank", text)
        self.assertIn("timed out now", text)

    async def test_bad_ids_are_not_found(self):
        for path in ("abc", "0", "99999999999999999999999"):
            reply, _ = await self.get(f"{self.base}/{path}")
            self.assertEqual(reply.status, 404, path)
        reply, _ = await self.get("/servers/999/members/1001")
        self.assertEqual(reply.status, 404)

    async def test_text_from_members_cannot_break_the_page(self):
        await self.bot.db.add_note(GUILD_ID, 1001, 1002, "<script>alert(1)</script>")
        await self.bot.db.create_case(GUILD_ID, 1001, 1002, "warn", "<img src=x onerror=alert(1)>")
        _, text = await self.get(f"{self.base}/1001")
        self.assertNotIn("<script>alert", text)
        self.assertNotIn("<img src=x", text)

    async def test_the_pages_need_a_login(self):
        reply = await self.client.get("/logout", allow_redirects=False)  # no-op: just make sure the next client is a stranger
        stranger = self.client.__class__(self.server)
        await stranger.start_server()
        try:
            for path in (self.base, f"{self.base}/1001", f"/servers/{GUILD_ID}/invites"):
                answer = await stranger.get(path, allow_redirects=False)
                self.assertEqual((answer.status, answer.headers.get("Location")), (303, "/login"), path)
        finally:
            await stranger.close()
        self.assertTrue(reply)


class MusicSiteTests(SiteCase):
    """The Music box on the server page: vote-to-skip and the 24/7 voice channel."""

    base = f"/servers/{GUILD_ID}/settings/music"

    async def set_up(self, **extra):
        await self.bot.db.set_json(GUILD_ID, "music", {"channel_id": 21, "message_id": 1, **extra})

    async def test_not_set_up_says_what_to_do(self):
        text = html.unescape(await self.settings_page())
        self.assertIn('id="music"', text)
        self.assertIn("music bot isn't set up in this server yet", text)
        reply, _ = await self.post(self.base, {"vote_skip": "on"})
        self.assertEqual(reply.status, 400)

    async def test_the_box_shows_the_voice_channels_and_what_is_saved(self):
        await self.set_up(vote_skip=True, stay_channel_id=42)
        text = html.unescape(await self.settings_page())
        box = text[text.index('id="music"'):]
        box = box[:box.index("</section>")]
        self.assertIn("Skipping needs a vote", box)
        self.assertRegex(box, r'name="vote_skip"[^>]* checked')
        self.assertIn("🔊 Lounge", box)
        self.assertRegex(box, r'<option value="42" selected[^>]*>🔊 Music room')
        self.assertIn("— none —", box)
        self.assertNotIn("general", box)  # text channels are not offered

    async def test_a_channel_that_was_deleted_is_pointed_out(self):
        await self.set_up(stay_channel_id=777)
        text = html.unescape(await self.settings_page())
        self.assertIn("The saved voice channel no longer exists", text)

    async def test_saving_hands_the_choices_to_the_music_bot(self):
        await self.set_up()
        cog = self.bot.get_cog("Music")
        cog.save_options = AsyncMock(return_value=[])
        reply, _ = await self.post(self.base, {"vote_skip": "on", "stay": "41"})
        cog.save_options.assert_awaited_once_with(self.guild, vote_skip=True, stay_channel_id=41)
        text = await self.follow(reply)
        self.assertIn("Saved: music. The bot is joining the voice channel now", text)
        cog.save_options.reset_mock()
        reply, _ = await self.post(self.base, {"stay": ""})
        cog.save_options.assert_awaited_once_with(self.guild, vote_skip=False, stay_channel_id=0)
        self.assertIn("Saved: music.", await self.follow(reply))

    async def test_a_note_from_the_bot_is_shown(self):
        await self.set_up()
        cog = self.bot.get_cog("Music")
        cog.save_options = AsyncMock(return_value=["Discord wouldn't let me into the channel."])
        reply, _ = await self.post(self.base, {"stay": "41"})
        self.assertIn("Discord wouldn't let me into the channel.", await self.follow(reply))

    async def test_a_channel_that_is_not_a_voice_channel_is_refused(self):
        await self.set_up()
        cog = self.bot.get_cog("Music")
        cog.save_options = AsyncMock()
        for wrong in ("21", "999", "abc"):
            reply, _ = await self.post(self.base, {"stay": wrong})
            self.assertEqual(reply.status, 400, wrong)
        cog.save_options.assert_not_awaited()

    async def test_a_refusal_from_the_bot_reads_as_plain_words(self):
        await self.set_up()
        cog = self.bot.get_cog("Music")
        cog.save_options = AsyncMock(side_effect=ModError("I need the **Connect** permission in <#41> to play music there."))
        reply, text = await self.post(self.base, {"stay": "41"})
        text = html.unescape(text)
        self.assertEqual(reply.status, 400)
        self.assertIn("I need the Connect permission in #Lounge to play music there.", text)
        self.assertNotIn("<#41>", text)
        self.assertNotIn("**", text)

    async def test_the_real_thing_end_to_end(self):
        """No pretend music bot: the saved settings really change (the voice channel is only a stand-in, so the bot refuses it politely)."""
        await self.set_up()
        reply, text = await self.post(self.base, {"vote_skip": "on", "stay": ""})
        self.assertEqual(reply.status, 303)
        self.assertTrue((await self.bot.db.get_json(GUILD_ID, "music"))["vote_skip"])
        reply, _ = await self.post(self.base, {"stay": "41"})
        self.assertEqual(reply.status, 400)  # the stand-in isn't a real voice channel, so nothing is saved
        config = await self.bot.db.get_json(GUILD_ID, "music")
        self.assertNotIn("stay_channel_id", config)
        self.assertEqual(config["vote_skip"], True)


if __name__ == "__main__":
    unittest.main()
