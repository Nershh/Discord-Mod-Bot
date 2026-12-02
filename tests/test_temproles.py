"""Temporary roles: the database, the timer that takes them away, and the /temprole commands."""

import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402
from modbot.utils import ModError  # noqa: E402

G, USER, OTHER, MOD = 1000, 11, 22, 99


class FakeRole:
    def __init__(self, role_id, position=1, name="VIP", managed=False, default=False):
        self.id, self.position, self.name, self.managed, self._default = role_id, position, name, managed, default

    def is_default(self):
        return self._default

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position

    @property
    def mention(self):
        return f"<@&{self.id}>"


class FakeMember:
    def __init__(self, user_id, roles=(), bot=False, top=0):
        self.id, self.bot = user_id, bot
        self.roles = list(roles)
        self.top_role = FakeRole(0, top)
        self.add_roles = AsyncMock(side_effect=self._add)
        self.remove_roles = AsyncMock(side_effect=self._remove)

    async def _add(self, *roles, reason=None):
        self.roles.extend(r for r in roles if r not in self.roles)

    async def _remove(self, *roles, reason=None):
        self.roles = [r for r in self.roles if r not in roles]

    @property
    def mention(self):
        return f"<@{self.id}>"

    def __str__(self):
        return f"member{self.id}"


def http_error(cls):
    return cls(SimpleNamespace(status=403, reason="no"), "nope")


class TempRoleDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()

    async def test_set_replaces_the_time_and_get_returns_it(self):
        await self.db.temp_role_set(G, USER, 5, MOD, "event", 100, 200)
        await self.db.temp_role_set(G, USER, 5, MOD, "longer", 150, 900)
        row = await self.db.temp_role_get(G, USER, 5)
        self.assertEqual((row["expires_at"], row["reason"], row["given_at"]), (900, "longer", 150))
        self.assertEqual(await self.db.temp_roles_count(), 1)

    async def test_due_means_the_time_is_up_and_oldest_come_first(self):
        await self.db.temp_role_set(G, 1, 5, MOD, "", 0, 300)
        await self.db.temp_role_set(G, 2, 5, MOD, "", 0, 100)
        await self.db.temp_role_set(G, 3, 5, MOD, "", 0, 5000)
        due = await self.db.temp_roles_due(400)
        self.assertEqual([r["user_id"] for r in due], [2, 1])
        self.assertEqual(await self.db.temp_roles_due(50), [])

    async def test_lists_are_per_server_and_per_member_soonest_first(self):
        await self.db.temp_role_set(G, USER, 5, MOD, "", 0, 900)
        await self.db.temp_role_set(G, USER, 6, MOD, "", 0, 100)
        await self.db.temp_role_set(G, OTHER, 5, MOD, "", 0, 500)
        await self.db.temp_role_set(2000, USER, 5, MOD, "", 0, 50)
        self.assertEqual([r["expires_at"] for r in await self.db.temp_roles_for_guild(G)], [100, 500, 900])
        self.assertEqual([r["role_id"] for r in await self.db.temp_roles_for_member(G, USER)], [6, 5])
        self.assertEqual(await self.db.temp_roles_count(G), 3)

    async def test_delete_one_a_whole_role_or_a_whole_server(self):
        await self.db.temp_role_set(G, USER, 5, MOD, "", 0, 900)
        await self.db.temp_role_set(G, OTHER, 5, MOD, "", 0, 900)
        await self.db.temp_role_set(G, USER, 6, MOD, "", 0, 900)
        self.assertTrue(await self.db.temp_role_delete(G, USER, 5))
        self.assertFalse(await self.db.temp_role_delete(G, USER, 5))
        self.assertEqual(await self.db.temp_roles_delete_role(G, 5), 1)
        self.assertEqual(await self.db.temp_roles_delete_guild(G), 1)
        self.assertEqual(await self.db.temp_roles_count(), 0)

    async def test_the_reason_is_cut_to_a_sane_length(self):
        await self.db.temp_role_set(G, USER, 5, MOD, "x" * 1000, 0, 900)
        self.assertEqual(len((await self.db.temp_role_get(G, USER, 5))["reason"]), 300)

    async def test_a_temporary_role_survives_a_restart(self):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "bot.db")
        first = Database(path)
        await first.connect()
        await first.temp_role_set(G, USER, 5, MOD, "event", 100, 4_000_000_000)
        await first.close()
        second = Database(path)
        await second.connect()
        try:
            row = await second.temp_role_get(G, USER, 5)
            self.assertEqual(row["expires_at"], 4_000_000_000)
        finally:
            await second.close()


class TempRoleCogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("TempRoles")
        self.cog.expire_roles.cancel()
        self.role = FakeRole(5, position=2)
        self.member = FakeMember(USER)
        self.mod = FakeMember(MOD, top=10)
        self.me = SimpleNamespace(top_role=FakeRole(1000, 8))
        self.roles = {5: self.role}
        self.members = {USER: self.member}
        self.guild = SimpleNamespace(
            id=G, owner_id=12345, me=self.me,
            get_role=lambda rid: self.roles.get(rid), get_member=lambda uid: self.members.get(uid),
        )
        self.bot.get_guild = lambda gid: self.guild if gid == G else None
        self.bot.actions = SimpleNamespace(send_modlog=AsyncMock())
        self.sent = AsyncMock()
        self.interaction = SimpleNamespace(guild=self.guild, user=self.mod, response=SimpleNamespace(send_message=self.sent))

    async def asyncTearDown(self):
        await self.bot.close()

    async def give(self, duration="7d", member=None, role=None, reason="event"):
        await self.cog.temprole_give.callback(self.cog, self.interaction, member or self.member, role or self.role, duration, reason)

    def said(self):
        return self.sent.await_args.args[0] if self.sent.await_args.args else ""

    # ------------------------------------------------------------------ reading the time

    def test_the_time_must_be_at_least_a_minute_and_at_most_a_year(self):
        from modbot.cogs.temproles import clean_duration

        self.assertEqual(clean_duration("7d"), 7 * 86400)
        self.assertEqual(clean_duration("1w2d"), 9 * 86400)
        self.assertEqual(clean_duration("1m"), 60)
        for bad in ("30s", "soon", "", "0", "400d"):
            with self.assertRaises(ModError, msg=bad):
                clean_duration(bad)

    # ------------------------------------------------------------------ /temprole give

    async def test_giving_a_role_hands_it_over_and_remembers_when_it_ends(self):
        before = int(time.time())
        await self.give("7d")
        self.assertIn(self.role, self.member.roles)
        row = await self.bot.db.temp_role_get(G, USER, 5)
        self.assertGreaterEqual(row["expires_at"], before + 7 * 86400)
        self.assertLessEqual(row["expires_at"], int(time.time()) + 7 * 86400)
        self.assertEqual((row["given_by"], row["reason"]), (MOD, "event"))
        self.assertIn("**1w**", self.said())
        self.assertEqual(self.sent.await_args.kwargs["allowed_mentions"].roles, False)
        self.bot.actions.send_modlog.assert_awaited()

    async def test_giving_it_again_only_changes_the_time(self):
        await self.give("1d")
        self.member.add_roles.reset_mock()
        await self.give("3d")
        self.member.add_roles.assert_not_awaited()
        row = await self.bot.db.temp_role_get(G, USER, 5)
        self.assertGreater(row["expires_at"], int(time.time()) + 2 * 86400)
        self.assertIn("Changed the time", self.said())
        self.assertEqual(await self.bot.db.temp_roles_count(), 1)

    async def test_a_role_they_already_have_for_good_is_not_made_temporary(self):
        self.member.roles.append(self.role)
        with self.assertRaises(ModError) as caught:
            await self.give("1d")
        self.assertIn("for good", str(caught.exception))
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_bots_the_everyone_role_and_roles_too_high_are_refused(self):
        with self.assertRaises(ModError):
            await self.give(member=FakeMember(7, bot=True))
        with self.assertRaises(ModError):
            await self.give(role=FakeRole(1, 0, "@everyone", default=True))
        with self.assertRaises(ModError):
            await self.give(role=FakeRole(6, 9))  # above me (8)
        with self.assertRaises(ModError):
            await self.give(role=FakeRole(7, 1, managed=True))
        self.mod.top_role = FakeRole(0, 2)  # the moderator's own highest role is not above the role
        with self.assertRaises(ModError):
            await self.give()
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_a_bad_time_is_refused_before_anything_happens(self):
        with self.assertRaises(ModError):
            await self.give("whenever")
        self.member.add_roles.assert_not_awaited()
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_if_discord_refuses_nothing_is_left_behind(self):
        self.member.add_roles = AsyncMock(side_effect=http_error(discord.Forbidden))
        with self.assertRaises(ModError):
            await self.give()
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    # ------------------------------------------------------------------ the timer

    async def test_when_the_time_is_up_the_role_goes_and_the_note_is_forgotten(self):
        self.member.roles.append(self.role)
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) - 5)
        self.assertEqual(await self.cog.process_expired(), 1)
        self.assertNotIn(self.role, self.member.roles)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)
        self.bot.actions.send_modlog.assert_awaited()

    async def test_roles_with_time_left_are_left_alone(self):
        self.member.roles.append(self.role)
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) + 600)
        self.assertEqual(await self.cog.process_expired(), 0)
        self.assertIn(self.role, self.member.roles)
        self.assertEqual(await self.bot.db.temp_roles_count(), 1)

    async def test_someone_who_left_or_a_deleted_role_or_a_missing_server_is_tidied_up_quietly(self):
        past = int(time.time()) - 5
        await self.bot.db.temp_role_set(G, 777, 5, MOD, "", 0, past)  # left the server
        await self.bot.db.temp_role_set(G, USER, 404, MOD, "", 0, past)  # the role was deleted
        await self.bot.db.temp_role_set(3000, USER, 5, MOD, "", 0, past)  # the bot is not in that server any more
        self.member.roles.append(self.role)
        self.assertEqual(await self.cog.process_expired(), 3)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)
        self.assertIn(self.role, self.member.roles)  # the deleted-role row never touched them
        self.bot.actions.send_modlog.assert_not_awaited()

    async def test_when_the_role_was_already_taken_by_hand_nothing_is_said(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) - 5)
        self.assertEqual(await self.cog.process_expired(), 1)
        self.member.remove_roles.assert_not_awaited()
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_if_discord_forbids_it_staff_are_told_and_it_is_not_retried_forever(self):
        self.member.roles.append(self.role)
        self.member.remove_roles = AsyncMock(side_effect=http_error(discord.Forbidden))
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) - 5)
        self.assertEqual(await self.cog.process_expired(), 1)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)
        embed = self.bot.actions.send_modlog.await_args.args[1]
        self.assertIn("Couldn't", embed.title)

    async def test_if_discord_has_a_hiccup_it_tries_again_next_time(self):
        self.member.roles.append(self.role)
        self.member.remove_roles = AsyncMock(side_effect=http_error(discord.HTTPException))
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) - 5)
        self.assertEqual(await self.cog.process_expired(), 0)
        self.assertEqual(await self.bot.db.temp_roles_count(), 1)

    async def test_one_broken_row_never_stops_the_loop(self):
        self.cog.process_expired = AsyncMock(side_effect=RuntimeError("boom"))
        await self.cog.expire_roles.coro(self.cog)  # must not raise

    # ------------------------------------------------------------------ leaving, coming back, manual changes

    async def test_rejoining_before_the_end_brings_the_role_back(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) + 600)
        back = FakeMember(USER)
        back.guild = self.guild
        await self.cog.on_member_join(back)
        self.assertIn(self.role, back.roles)

    async def test_rejoining_after_the_end_gives_nothing(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) - 600)
        back = FakeMember(USER)
        back.guild = self.guild
        await self.cog.on_member_join(back)
        back.add_roles.assert_not_awaited()

    async def test_rejoining_with_a_deleted_role_or_as_a_bot_gives_nothing(self):
        await self.bot.db.temp_role_set(G, USER, 404, MOD, "", 0, int(time.time()) + 600)
        back = FakeMember(USER)
        back.guild = self.guild
        await self.cog.on_member_join(back)
        back.add_roles.assert_not_awaited()
        await self.bot.db.temp_role_set(G, 33, 5, MOD, "", 0, int(time.time()) + 600)  # a valid role this time
        robot = FakeMember(33, bot=True)
        robot.guild = self.guild
        await self.cog.on_member_join(robot)
        robot.add_roles.assert_not_awaited()

    async def test_taking_the_role_away_by_hand_stops_the_timer(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) + 600)
        before = FakeMember(USER, roles=[self.role])
        after = FakeMember(USER)
        before.guild = after.guild = self.guild
        await self.cog.on_member_update(before, after)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_other_role_changes_leave_the_timer_alone(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) + 600)
        other = FakeRole(8)
        before = FakeMember(USER, roles=[self.role])
        after = FakeMember(USER, roles=[self.role, other])
        before.guild = after.guild = self.guild
        await self.cog.on_member_update(before, after)
        self.assertEqual(await self.bot.db.temp_roles_count(), 1)

    async def test_deleting_the_role_forgets_every_timer_for_it(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, int(time.time()) + 600)
        await self.bot.db.temp_role_set(G, OTHER, 5, MOD, "", 0, int(time.time()) + 600)
        await self.cog.on_guild_role_delete(SimpleNamespace(id=5, guild=self.guild))
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    # ------------------------------------------------------------------ /temprole list and remove

    async def test_the_list_says_who_and_when(self):
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, 4_000_000_000)
        await self.bot.db.temp_role_set(G, OTHER, 404, MOD, "", 0, 4_000_000_100)
        await self.cog.temprole_list.callback(self.cog, self.interaction, None)
        text = self.sent.await_args.kwargs["embed"].description
        self.assertIn(f"<@{USER}>", text)
        self.assertIn("<@&5>", text)
        self.assertIn("deleted role 404", text)
        self.assertIn("<t:4000000000:R>", text)

    async def test_the_list_for_one_member_and_the_empty_list(self):
        await self.cog.temprole_list.callback(self.cog, self.interaction, None)
        self.assertIn("Nobody", self.said())
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, 4_000_000_000)
        await self.bot.db.temp_role_set(G, OTHER, 5, MOD, "", 0, 4_000_000_000)
        await self.cog.temprole_list.callback(self.cog, self.interaction, self.member)
        text = self.sent.await_args.kwargs["embed"].description
        self.assertNotIn(f"<@{USER}>", text)  # the member is already named by the filter
        self.assertNotIn(f"<@{OTHER}>", text)

    def test_a_long_list_is_cut_with_a_note(self):
        from modbot.cogs.temproles import describe

        rows = [{"user_id": n, "role_id": 5, "expires_at": 4_000_000_000 + n} for n in range(40)]
        text = describe(rows, None)
        self.assertEqual(len(text.splitlines()), 26)
        self.assertIn("and 15 more", text.splitlines()[-1])

    async def test_remove_takes_the_role_and_forgets_the_timer(self):
        await self.give("1d")
        await self.cog.temprole_remove.callback(self.cog, self.interaction, self.member, self.role)
        self.assertNotIn(self.role, self.member.roles)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_remove_refuses_a_role_that_was_not_temporary(self):
        self.member.roles.append(self.role)
        with self.assertRaises(ModError) as caught:
            await self.cog.temprole_remove.callback(self.cog, self.interaction, self.member, self.role)
        self.assertIn("/role remove", str(caught.exception))
        self.assertIn(self.role, self.member.roles)

    # ------------------------------------------------------------------ the website's button

    async def test_end_now_from_the_website(self):
        await self.give("1d")
        text = await self.cog.end_now(self.guild, USER, 5)
        self.assertIn("Took", text)
        self.assertNotIn(self.role, self.member.roles)
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)
        self.assertIn("already gone", await self.cog.end_now(self.guild, USER, 5))

    async def test_end_now_says_what_it_found_when_there_was_nothing_to_take(self):
        await self.bot.db.temp_role_set(G, 777, 5, MOD, "", 0, 4_000_000_000)  # not in the server
        self.assertIn("isn't in the server", await self.cog.end_now(self.guild, 777, 5))
        await self.bot.db.temp_role_set(G, USER, 404, MOD, "", 0, 4_000_000_000)  # the role is gone
        self.assertIn("doesn't exist", await self.cog.end_now(self.guild, USER, 404))
        await self.bot.db.temp_role_set(G, USER, 5, MOD, "", 0, 4_000_000_000)  # someone took it by hand
        self.assertIn("didn't have", await self.cog.end_now(self.guild, USER, 5))
        self.assertEqual(await self.bot.db.temp_roles_count(), 0)

    async def test_end_now_says_so_when_discord_refuses(self):
        await self.give("1d")
        self.member.remove_roles = AsyncMock(side_effect=http_error(discord.Forbidden))
        with self.assertRaises(ModError):
            await self.cog.end_now(self.guild, USER, 5)
        self.assertEqual(await self.bot.db.temp_roles_count(), 1)  # still tracked: nothing changed

    # ------------------------------------------------------------------ the command exists with the right guards

    def test_the_command_group_needs_manage_roles(self):
        group = next(c for c in self.bot.tree.get_commands() if c.name == "temprole")
        self.assertTrue(group.default_permissions.manage_roles)
        self.assertEqual({c.name for c in group.commands}, {"give", "list", "remove"})
        for command in group.commands:
            self.assertTrue(command.checks, f"/temprole {command.name} has no runtime permission check")
