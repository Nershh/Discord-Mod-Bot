"""Invite tracking: the comparison (no Discord needed), the database records and the cog with a real bot."""

import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modbot import invite_engine as e
from modbot.bot import ModBot
from modbot.cogs.invites import DELETED_MEANS_USED_UP, INVITES_KEY, KEEP_DAYS, merge
from modbot.config import Config
from modbot.database import Database


def snap(code, uses, max_uses=0, inviter=7):
    return e.Snap(code, uses, max_uses, inviter)


def book(*snaps):
    return {s.code: s for s in snaps}


class AttributeTests(unittest.TestCase):
    def test_the_invite_that_was_used_once_more(self):
        result = e.attribute(book(snap("a", 3), snap("b", 1, inviter=8)), book(snap("a", 3), snap("b", 2, inviter=8)))
        self.assertEqual((result.code, result.inviter_id, result.certain), ("b", 8, True))

    def test_an_invite_made_and_used_since_the_last_look(self):
        result = e.attribute(book(snap("a", 3)), book(snap("a", 3), snap("new", 1, inviter=9)))
        self.assertEqual((result.code, result.inviter_id, result.certain), ("new", 9, True))

    def test_an_unused_new_invite_proves_nothing(self):
        self.assertFalse(e.attribute(book(snap("a", 3)), book(snap("a", 3), snap("new", 0))).certain)

    def test_the_last_use_of_a_limited_invite_deletes_it(self):
        result = e.attribute(book(snap("once", 0, 1, inviter=4), snap("a", 3)), book(snap("a", 3)), gone=["once"])
        self.assertEqual((result.code, result.inviter_id, result.certain), ("once", 4, True))

    def test_an_invite_that_vanished_without_being_used_up_is_not_blamed(self):
        self.assertFalse(e.attribute(book(snap("old", 0, 5), snap("a", 3)), book(snap("a", 3)), gone=["old"]).certain)  # 4 uses were left
        self.assertFalse(e.attribute(book(snap("nolimit", 9)), book(), gone=["nolimit"]).certain)

    def test_two_at_once_cannot_be_told_apart(self):
        result = e.attribute(book(snap("a", 1), snap("b", 1)), book(snap("a", 2), snap("b", 2)))
        self.assertEqual((result.code, result.inviter_id, result.certain), ("", 0, False))
        self.assertIn("2 invites", result.note)

    def test_nothing_changed(self):
        result = e.attribute(book(snap("a", 1)), book(snap("a", 1)))
        self.assertFalse(result.certain)
        self.assertIn("custom link", result.note)

    def test_discord_objects_become_plain_numbers(self):
        invite = SimpleNamespace(code="x", uses=None, max_uses=None, inviter=None)
        other = SimpleNamespace(code="y", uses=4, max_uses=5, inviter=SimpleNamespace(id=12))
        self.assertEqual(e.snapshot([invite, other]), {"x": e.Snap("x", 0, 0, 0), "y": e.Snap("y", 4, 5, 12)})


class InviteDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()
        self.addAsyncCleanup(self.db.close)

    async def test_joins_are_kept_and_found_again(self):
        await self.db.invite_join_add(1, 100, 7, "abc", True, 1000)
        await self.db.invite_join_add(1, 101, 7, "abc", True, 2000)
        await self.db.invite_join_add(1, 102, 8, "def", False, 3000)
        await self.db.invite_join_add(2, 100, 9, "zzz", True, 4000)
        row = await self.db.invite_join_for(1, 100)
        self.assertEqual((row["inviter_id"], row["code"], row["certain"]), (7, "abc", 1))
        self.assertEqual([r["user_id"] for r in await self.db.invite_joins_recent(1)], [102, 101, 100])
        self.assertEqual(await self.db.invite_joins_count(1), 3)
        self.assertIsNone(await self.db.invite_join_for(1, 555))

    async def test_the_latest_join_of_a_returning_member_counts(self):
        await self.db.invite_join_add(1, 100, 7, "old", True, 1000)
        await self.db.invite_join_add(1, 100, 8, "new", True, 2000)
        self.assertEqual((await self.db.invite_join_for(1, 100))["code"], "new")

    async def test_the_top_inviters(self):
        for n, inviter, certain in ((1, 7, True), (2, 7, True), (3, 7, False), (4, 8, True), (5, 0, False)):
            await self.db.invite_join_add(1, 100 + n, inviter, "c", certain, 1000 * n)
        top = await self.db.invite_top_inviters(1)
        self.assertEqual([(t["inviter_id"], t["joins"], t["sure"]) for t in top], [(7, 3, 2), (8, 1, 1)])  # the unknown (0) is not an inviter
        self.assertEqual([t["inviter_id"] for t in await self.db.invite_top_inviters(1, since=3500)], [8])
        self.assertEqual([r["user_id"] for r in await self.db.invite_joins_by(1, 7)], [103, 102, 101])

    async def test_pruning(self):
        await self.db.invite_join_add(1, 100, 7, "a", True, 100)
        await self.db.invite_join_add(1, 101, 7, "a", True, 900)
        self.assertEqual(await self.db.invite_joins_prune(500), 1)
        self.assertEqual(await self.db.invite_joins_count(1), 1)


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.addAsyncCleanup(self.bot.close)
        self.cog = self.bot.get_cog("Invites")
        self.invites = [self.invite("a", 1, inviter=7)]
        self.guild = SimpleNamespace(id=1, me=SimpleNamespace(guild_permissions=SimpleNamespace(manage_guild=True)))
        self.guild.invites = AsyncMock(side_effect=lambda: list(self.invites))
        self.bot.get_guild = lambda gid: self.guild if gid == 1 else None

    @staticmethod
    def invite(code, uses, max_uses=0, inviter=7):
        return SimpleNamespace(code=code, uses=uses, max_uses=max_uses, inviter=SimpleNamespace(id=inviter), guild=SimpleNamespace(id=1))

    def member(self, user_id=100, bot=False):
        return SimpleNamespace(id=user_id, bot=bot, guild=self.guild)

    def test_settings(self):
        self.assertEqual(merge(None), {"enabled": True})
        self.assertEqual(merge({"enabled": 0, "junk": 3}), {"enabled": False})

    async def test_a_join_is_attributed_to_the_invite_that_went_up(self):
        await self.cog.refresh(self.guild)
        self.invites = [self.invite("a", 2, inviter=7)]
        result = await self.cog.track(self.member(100))
        self.assertEqual((result.code, result.inviter_id, result.certain), ("a", 7, True))
        row = await self.bot.db.invite_join_for(1, 100)
        self.assertEqual((row["inviter_id"], row["code"], row["certain"]), (7, "a", 1))

    async def test_the_next_join_starts_from_the_last_look(self):
        await self.cog.refresh(self.guild)
        self.invites = [self.invite("a", 2)]
        await self.cog.track(self.member(100))
        self.invites = [self.invite("a", 3)]
        result = await self.cog.track(self.member(101))
        self.assertEqual((result.code, result.certain), ("a", True))  # not "two invites": the first join was taken into account

    async def test_without_a_first_look_it_says_so(self):
        result = await self.cog.track(self.member(100))
        self.assertFalse(result.certain)
        self.assertIn("had not looked", result.note)
        row = await self.bot.db.invite_join_for(1, 100)
        self.assertEqual((row["inviter_id"], row["certain"]), (0, 0))
        self.invites = [self.invite("a", 2)]  # but now there is a starting point
        self.assertTrue((await self.cog.track(self.member(101))).certain)

    async def test_a_used_up_invite(self):
        self.invites = [self.invite("once", 0, 1, inviter=4)]
        await self.cog.refresh(self.guild)
        self.invites = []
        await self.cog.on_invite_delete(SimpleNamespace(code="once", guild=SimpleNamespace(id=1)))
        result = await self.cog.track(self.member(100))
        self.assertEqual((result.code, result.inviter_id, result.certain), ("once", 4, True))

    async def test_an_invite_deleted_long_ago_is_not_blamed(self):
        self.invites = [self.invite("once", 0, 1, inviter=4)]
        await self.cog.refresh(self.guild)
        self.invites = []
        self.cog.deleted[(1, "once")] = time.time() - DELETED_MEANS_USED_UP - 5
        self.assertFalse((await self.cog.track(self.member(100))).certain)

    async def test_an_invite_made_after_the_last_look_is_added_by_its_event(self):
        await self.cog.refresh(self.guild)
        await self.cog.on_invite_create(self.invite("fresh", 0, inviter=3))
        self.invites = [self.invite("a", 1), self.invite("fresh", 1, inviter=3)]
        result = await self.cog.track(self.member(100))
        self.assertEqual((result.code, result.inviter_id), ("fresh", 3))

    async def test_no_permission_means_no_record(self):
        self.guild.me.guild_permissions.manage_guild = False
        self.assertFalse(await self.cog.refresh(self.guild))
        self.assertIsNone(await self.cog.track(self.member(100)))
        self.assertEqual(await self.bot.db.invite_joins_count(1), 0)

    async def test_discord_refusing_means_no_record(self):
        self.guild.invites = AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no"))
        self.assertIsNone(await self.cog.track(self.member(100)))

    async def test_the_join_event_respects_the_switch_and_ignores_bots(self):
        await self.cog.refresh(self.guild)
        self.invites = [self.invite("a", 2)]
        await self.cog.on_member_join(self.member(100, bot=True))
        await self.bot.db.set_json(1, INVITES_KEY, {"enabled": False})
        await self.cog.on_member_join(self.member(101))
        self.assertEqual(await self.bot.db.invite_joins_count(1), 0)
        await self.bot.db.set_json(1, INVITES_KEY, {"enabled": True})
        await self.cog.on_member_join(self.member(102))
        self.assertEqual(await self.bot.db.invite_joins_count(1), 1)

    async def test_a_crash_does_not_escape_the_join_event(self):
        self.bot.db.invite_join_add = AsyncMock(side_effect=RuntimeError("boom"))
        await self.cog.refresh(self.guild)
        with self.assertLogs("modbot.cogs.invites", "ERROR"):
            await self.cog.on_member_join(self.member(100))

    async def test_the_refresh_loop_looks_and_clears_old_records(self):
        self.bot.get_cog("Invites").bot = SimpleNamespace(**{"db": self.bot.db, "guilds": [self.guild], "wait_until_ready": AsyncMock()})
        await self.bot.db.invite_join_add(1, 100, 7, "a", True, int(time.time()) - (KEEP_DAYS + 5) * 86400)
        await self.bot.db.invite_join_add(1, 101, 7, "a", True, int(time.time()))
        await self.cog.refresh_loop.coro(self.cog)
        self.assertIn(1, self.cog.cache)
        self.assertEqual([r["user_id"] for r in await self.bot.db.invite_joins_recent(1)], [101])


if __name__ == "__main__":
    unittest.main()
