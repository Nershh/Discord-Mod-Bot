"""Anti-nuke deletes what the attacker made: the channels, roles, webhooks and integrations (a rogue bot's leftovers too)."""

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import pytest

from modbot import antinuke_engine as engine


class Rules(unittest.TestCase):
    def test_the_default_is_to_clean_up_after_everybody(self):
        self.assertEqual(engine.merge_config(None)["cleanup"], "all")
        self.assertEqual(engine.default_config()["cleanup"], "all")

    def test_a_saved_choice_is_kept_and_a_broken_one_falls_back(self):
        for mode in ("all", "bots", "off"):
            self.assertEqual(engine.merge_config({"cleanup": mode})["cleanup"], mode)
        for broken in ("everything", None, 3, ["off"]):
            self.assertEqual(engine.merge_config({"cleanup": broken})["cleanup"], "all")

    def test_who_each_setting_covers(self):
        self.assertTrue(engine.should_clean("all", True) and engine.should_clean("all", False))
        self.assertTrue(engine.should_clean("bots", True))
        self.assertFalse(engine.should_clean("bots", False))
        self.assertFalse(engine.should_clean("off", True) or engine.should_clean("off", False))
        self.assertTrue(engine.should_clean("nonsense", False))  # an unknown setting counts as the default

    def test_a_bot_is_looked_up_a_day_back_but_a_person_only_for_the_burst(self):
        self.assertEqual(engine.lookback_seconds(True, 60), 24 * 3600)
        self.assertEqual(engine.lookback_seconds(False, 60), 60)

    def test_ids_are_joined_without_repeats_or_gaps(self):
        self.assertEqual(engine.unique_ids([3, 1, None], [1, 2], (4, 3)), [3, 1, 2, 4])
        self.assertEqual(engine.unique_ids(), [])

    def test_the_wording(self):
        self.assertEqual(engine.describe_cleanup({"channels": 2, "roles": 1, "webhooks": 3, "integrations": 0}), "2 channels, 1 role and 3 webhooks")
        self.assertEqual(engine.describe_cleanup({"channels": 1}), "1 channel")
        self.assertEqual(engine.describe_cleanup({"channels": 0}), "")

    def test_the_created_kinds_are_things_that_are_counted(self):
        for kind in engine.CREATED_KINDS:
            self.assertIn(kind, engine.DEFAULT_LIMITS)
        self.assertTrue(set(engine.CLEAN_MODES) == {"all", "bots", "off"})


discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402

BOT_ID, ME, OWNER = 700, 1, 2


class Thing:
    """A channel, role, webhook or integration that can be deleted (and remembers it)."""

    def __init__(self, thing_id, name="x", **attributes):
        self.id, self.name = thing_id, name
        self.deleted = None
        self.mention = f"<#{thing_id}>"
        self.type = attributes.pop("type", discord.ChannelType.text)
        self.managed = attributes.pop("managed", False)
        self.position = attributes.pop("position", 1)
        self.fail = attributes.pop("fail", None)
        self.channels = attributes.pop("channels", [])
        self.__dict__.update(attributes)

    async def delete(self, *, reason=None):
        if self.fail is not None:
            raise self.fail
        self.deleted = reason

    def is_default(self):
        return False

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")


class FakeGuild:
    def __init__(self):
        self.id, self.owner_id = 9, OWNER
        self.me = SimpleNamespace(id=ME, top_role=Thing(0, "me", position=10))
        self.system_channel = None
        self.rules_channel = None
        self.public_updates_channel = None
        self.channels, self.roles, self.hooks, self.integration_list = {}, {}, [], []
        self.audit = {}  # action -> [entry targets]
        self.audit_calls = []
        self.fail_audit = None
        self.fail_hooks = None
        self.members = {}
        self.owner = SimpleNamespace(id=OWNER, send=mock.AsyncMock())

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def webhooks(self):
        if self.fail_hooks:
            raise self.fail_hooks
        return list(self.hooks)

    async def integrations(self):
        return list(self.integration_list)

    async def audit_logs(self, *, limit, user, action, after):
        self.audit_calls.append((user.id, action))
        if self.fail_audit:
            raise self.fail_audit
        for target in self.audit.get(action, []):
            yield SimpleNamespace(target=SimpleNamespace(id=target))


class WithTheBot(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("AntiNuke")
        self.guild = FakeGuild()
        patch = mock.patch.object(discord.Client, "user", new_callable=mock.PropertyMock, return_value=SimpleNamespace(id=ME))
        patch.start()
        self.addCleanup(patch.stop)

    async def asyncTearDown(self):
        await self.bot.close()

    def rogue_bot_leftovers(self):
        g = self.guild
        g.channels = {101: Thing(101, "spam"), 102: Thing(102, "spam2"), 500: Thing(500, "general")}
        g.roles = {201: Thing(201, "nuker", position=3), 600: Thing(600, "Staff", position=4)}
        mine = SimpleNamespace(id=BOT_ID)
        g.hooks = [Thing(301, "hook-a", user=mine), Thing(302, "old-hook", user=mine), Thing(303, "people's hook", user=SimpleNamespace(id=55))]
        bot_integration = Thing(401, "rogue", user=SimpleNamespace(id=OWNER), application=SimpleNamespace(user=mine))
        twitch = Thing(402, "twitch", user=SimpleNamespace(id=55), application=None)
        g.integration_list = [bot_integration, twitch]
        g.audit = {
            discord.AuditLogAction.channel_create: [101, 102],
            discord.AuditLogAction.role_create: [201],
            discord.AuditLogAction.webhook_create: [301],
        }
        return bot_integration, twitch

    async def test_a_rogue_bots_channels_roles_webhooks_and_integrations_all_go(self):
        integration, twitch = self.rogue_bot_leftovers()
        g = self.guild
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertEqual(cleaned.counts, {"channels": 2, "roles": 1, "webhooks": 2, "integrations": 1})
        self.assertIsNotNone(g.channels[101].deleted)
        self.assertIsNotNone(g.channels[102].deleted)
        self.assertIsNotNone(g.roles[201].deleted)
        self.assertEqual([h.name for h in g.hooks if h.deleted], ["hook-a", "old-hook"])  # not the other people's webhook
        self.assertIsNotNone(integration.deleted)
        self.assertIsNone(twitch.deleted)
        self.assertIsNone(g.channels[500].deleted)  # what the bot did not make is untouched
        self.assertIsNone(g.roles[600].deleted)
        self.assertIn(BOT_ID, {user for user, _ in g.audit_calls})
        self.assertEqual(cleaned.problems, [])

    async def test_a_person_is_only_held_to_the_burst_not_to_the_audit_log(self):
        self.rogue_bot_leftovers()
        g = self.guild
        person = 55
        now = time.time()
        for kind, target in (("channel_create", 101), ("role_create", 201), ("webhook_create", 303)):
            self.cog.tracker.add(g.id, person, kind, now, 60, target)
        g.hooks.append(Thing(304, "their older webhook", user=SimpleNamespace(id=person)))  # made before the burst: theirs to keep
        cleaned = await self.cog._clean_up(g, person, is_bot=False, lookback=60)
        self.assertEqual(g.audit_calls, [])  # an older channel they made is theirs to keep
        self.assertEqual(cleaned.counts, {"channels": 1, "roles": 1, "webhooks": 1, "integrations": 0})
        self.assertIsNotNone(g.channels[101].deleted)
        self.assertIsNone(g.channels[102].deleted)
        self.assertEqual([h.name for h in g.hooks if h.deleted], ["people's hook"])

    async def test_nothing_the_server_needs_is_deleted(self):
        g = self.guild
        g.channels = {1: Thing(1, "rules"), 2: Thing(2, "updates"), 3: Thing(3, "system"), 4: Thing(4, "mine")}
        g.rules_channel, g.public_updates_channel, g.system_channel = g.channels[1], g.channels[2], g.channels[3]
        g.roles = {7: Thing(7, "too-high", position=11), 8: Thing(8, "integration role", managed=True), 9: Thing(9, "fine", position=2)}
        g.audit = {
            discord.AuditLogAction.channel_create: [1, 2, 3, 4],
            discord.AuditLogAction.role_create: [7, 8, 9],
        }
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertEqual([c.deleted is not None for c in g.channels.values()], [False, False, False, True])
        self.assertEqual({r.id for r in g.roles.values() if r.deleted}, {9})
        self.assertEqual(cleaned.counts["channels"], 1)
        self.assertEqual(len(cleaned.kept), 3)  # the rules, updates and system channels are named as left alone
        self.assertTrue(any("too-high" in problem for problem in cleaned.problems))

    async def test_a_category_goes_after_its_channels_and_only_when_empty(self):
        g = self.guild
        inner = Thing(11, "inside")
        full = Thing(20, "kept-category", type=discord.ChannelType.category, channels=[Thing(99, "members' channel")])
        empty = Thing(21, "empty-category", type=discord.ChannelType.category)
        g.channels = {11: inner, 20: full, 21: empty}
        g.audit = {discord.AuditLogAction.channel_create: [20, 11, 21]}
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertIsNotNone(inner.deleted)
        self.assertIsNotNone(empty.deleted)
        self.assertIsNone(full.deleted)
        self.assertEqual(cleaned.channels, 2)
        self.assertTrue(any("kept-category" in item for item in cleaned.kept))

    async def test_a_missing_permission_is_reported_and_the_rest_still_happens(self):
        self.rogue_bot_leftovers()
        g = self.guild
        g.fail_hooks = forbidden()
        g.channels[101].fail = forbidden()
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertEqual(cleaned.counts["channels"], 1)  # 102 still went
        self.assertEqual(cleaned.counts["roles"], 1)
        text = "\n".join(cleaned.problems)
        self.assertIn("Manage Webhooks", text)
        self.assertIn("spam", text)

    async def test_an_unreadable_audit_log_still_cleans_what_the_burst_counted(self):
        self.rogue_bot_leftovers()
        g = self.guild
        g.fail_audit = forbidden()
        self.cog.tracker.add(g.id, BOT_ID, "channel_create", time.time(), 60, 101)
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertEqual(cleaned.channels, 1)
        self.assertTrue(any("audit log" in problem for problem in cleaned.problems))

    async def test_nothing_is_deleted_twice_or_without_limit(self):
        g = self.guild
        count = engine.MAX_CLEAN_PER_KIND + 20
        g.channels = {i: Thing(i, f"c{i}") for i in range(1000, 1000 + count)}
        g.audit = {discord.AuditLogAction.channel_create: [*g.channels, *g.channels]}  # every id twice
        cleaned = await self.cog._clean_up(g, BOT_ID, is_bot=True, lookback=engine.BOT_LOOKBACK_SECONDS)
        self.assertEqual(cleaned.channels, engine.MAX_CLEAN_PER_KIND)

    # ------------------------------------------------------------------ the whole reaction

    async def respond(self, config_changes, *, executor=BOT_ID, bot_flag=True):
        g = self.guild
        member = SimpleNamespace(id=executor, bot=bot_flag, roles=[], mention=f"<@{executor}>")
        g.members[executor] = member
        self.bot.actions.kick = mock.AsyncMock()
        self.bot.actions.ban = mock.AsyncMock()
        self.bot.actions.record = mock.AsyncMock()
        self.bot.actions.send_modlog = mock.AsyncMock()
        config = {**engine.merge_config(None), "enabled": True, **config_changes}
        await self.cog._respond(g, executor, {"bot_add": 2}, config, time.time(), None)
        return self.bot.actions.send_modlog.await_args.args[1]

    async def test_the_alert_says_what_was_cleaned(self):
        self.rogue_bot_leftovers()
        embed = await self.respond({})
        names = [field.name for field in embed.fields]
        self.assertIn("Cleaned up what they made", names)
        text = next(field.value for field in embed.fields if field.name == "Cleaned up what they made")
        self.assertIn("2 channels, 1 role, 2 webhooks and 1 integration", text)
        self.bot.actions.kick.assert_awaited_once()  # a bot is kicked, as before
        self.assertIsNotNone(self.guild.channels[101].deleted)

    async def test_off_deletes_nothing(self):
        self.rogue_bot_leftovers()
        embed = await self.respond({"cleanup": "off"})
        self.assertNotIn("Cleaned up what they made", [field.name for field in embed.fields])
        self.assertIsNone(self.guild.channels[101].deleted)
        self.assertEqual(self.guild.audit_calls, [])

    async def test_bots_only_leaves_a_persons_things_alone(self):
        self.rogue_bot_leftovers()
        await self.respond({"cleanup": "bots"}, executor=55, bot_flag=False)
        self.assertIsNone(self.guild.channels[101].deleted)
        await self.respond({"cleanup": "bots"})
        self.assertIsNotNone(self.guild.channels[101].deleted)

    async def test_a_bug_in_the_clean_up_never_stops_the_alert(self):
        self.rogue_bot_leftovers()
        with mock.patch.object(self.cog, "_clean_up", side_effect=RuntimeError("boom")):
            embed = await self.respond({})
        text = next(field.value for field in embed.fields if field.name == "Cleaned up what they made")
        self.assertIn("something went wrong", text)
        self.bot.actions.kick.assert_awaited_once()

    async def test_something_made_while_i_am_still_reacting_is_removed_at_once(self):
        g = self.guild
        g.channels = {101: Thing(101, "late")}
        g.roles = {201: Thing(201, "late-role", position=2)}
        g.members[BOT_ID] = SimpleNamespace(id=BOT_ID, bot=True)
        config = engine.merge_config({"enabled": True})
        await self.cog._undo_late_creation(g, BOT_ID, "channel_create", 101, config)
        await self.cog._undo_late_creation(g, BOT_ID, "role_create", 201, config)
        self.assertIsNotNone(g.channels[101].deleted)
        self.assertIsNotNone(g.roles[201].deleted)
        hook = Thing(301, "late-hook")
        with mock.patch.object(ModBot, "fetch_webhook", mock.AsyncMock(return_value=hook)):
            await self.cog._undo_late_creation(g, BOT_ID, "webhook_create", 301, config)
        self.assertIsNotNone(hook.deleted)

    async def test_late_creations_respect_the_setting(self):
        g = self.guild
        g.channels = {101: Thing(101, "late")}
        g.members[55] = SimpleNamespace(id=55, bot=False)
        await self.cog._undo_late_creation(g, 55, "channel_create", 101, engine.merge_config({"cleanup": "bots"}))
        await self.cog._undo_late_creation(g, BOT_ID, "channel_create", 101, engine.merge_config({"cleanup": "off"}))
        self.assertIsNone(g.channels[101].deleted)

    async def test_the_whole_path_from_an_audit_log_entry(self):
        """A rogue bot adds channels over the limit, then keeps going: all of it is cleaned up."""
        g = self.guild
        g.id = 9
        g.channels = {i: Thing(i, f"c{i}") for i in range(101, 111)}
        g.members[BOT_ID] = SimpleNamespace(id=BOT_ID, bot=True, roles=[], mention="<@700>")
        self.bot.actions.kick = mock.AsyncMock()
        self.bot.actions.record = mock.AsyncMock()
        self.bot.actions.send_modlog = mock.AsyncMock()
        await self.cog.save_config(g.id, {"enabled": True})
        for i in range(101, 109):  # 8 created: the limit
            entry = SimpleNamespace(
                guild=g, action=discord.AuditLogAction.channel_create, user_id=BOT_ID, target=SimpleNamespace(id=i), reason=None
            )
            await self.cog._handle_entry(entry)
        self.assertTrue(all(g.channels[i].deleted for i in range(101, 109)))
        self.bot.actions.kick.assert_awaited_once()
        late = SimpleNamespace(guild=g, action=discord.AuditLogAction.channel_create, user_id=BOT_ID, target=SimpleNamespace(id=109), reason=None)
        await self.cog._handle_entry(late)  # one more while I'm still dealing with it
        self.assertIsNotNone(g.channels[109].deleted)
        self.assertIsNone(g.channels[110].deleted)

    # ------------------------------------------------------------------ the commands

    def command(self, name):
        return next(c for c in self.bot.tree.get_command("antinuke").walk_commands() if c.name == name)

    def interaction(self, user_id=OWNER):
        response = SimpleNamespace(send_message=mock.AsyncMock(), edit_message=mock.AsyncMock(), is_done=lambda: False)
        return SimpleNamespace(
            guild=self.guild, user=SimpleNamespace(id=user_id), response=response, edit_original_response=mock.AsyncMock()
        )

    async def test_the_cleanup_setting_command_saves_the_choice_for_the_owner_only(self):
        interaction = self.interaction()
        await self.command("cleanup").callback(self.cog, interaction, "bots")
        self.assertEqual((await self.cog.get_config(self.guild.id))["cleanup"], "bots")
        self.assertEqual((await self.bot.db.get_json(self.guild.id, engine.CONFIG_KEY))["cleanup"], "bots")
        from modbot.utils import ModError

        with self.assertRaises(ModError):
            await self.command("cleanup").callback(self.cog, self.interaction(user_id=55), "off")
        with self.assertRaises(ModError):
            await self.command("cleanup").callback(self.cog, interaction, "nonsense")

    async def test_the_clean_command_asks_first_and_works_through_a_bots_leftovers(self):
        self.rogue_bot_leftovers()
        user = SimpleNamespace(id=BOT_ID, bot=True, mention="<@700>")
        interaction = self.interaction()
        with mock.patch("modbot.cogs.antinuke.ask_confirmation", mock.AsyncMock(return_value=False)):
            await self.command("clean").callback(self.cog, interaction, user)
        self.assertIsNone(self.guild.channels[101].deleted)  # declined: nothing happens
        with mock.patch("modbot.cogs.antinuke.ask_confirmation", mock.AsyncMock(return_value=True)):
            await self.command("clean").callback(self.cog, interaction, user)
        self.assertIsNotNone(self.guild.channels[101].deleted)
        text = interaction.edit_original_response.await_args.kwargs["content"]
        self.assertIn("2 channels", text)

    async def test_the_clean_command_refuses_the_owner_and_the_bot_itself_and_says_when_there_is_nothing(self):
        from modbot.utils import ModError

        for target in (OWNER, ME):
            with self.assertRaises(ModError):
                await self.command("clean").callback(self.cog, self.interaction(), SimpleNamespace(id=target, bot=False, mention="x"))
        interaction = self.interaction()
        with mock.patch("modbot.cogs.antinuke.ask_confirmation", mock.AsyncMock(return_value=True)):
            await self.command("clean").callback(self.cog, interaction, SimpleNamespace(id=BOT_ID, bot=True, mention="<@700>"))
        self.assertIn("Nothing to clean", interaction.edit_original_response.await_args.kwargs["content"])

    async def test_both_new_commands_are_owner_commands_with_a_runtime_check(self):
        for name in ("cleanup", "clean"):
            self.assertTrue(self.command(name).checks, name)
            self.assertLessEqual(len(self.command(name).description), 100)

    async def test_sleeping_is_not_needed(self):
        await asyncio.sleep(0)


if __name__ == "__main__":
    unittest.main()
