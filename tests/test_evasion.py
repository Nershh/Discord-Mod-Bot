"""Ban evasion: the rules (no Discord needed), then the cog with a real bot and a database."""

import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from modbot import evasion_engine as e
from modbot.bot import ModBot
from modbot.cogs.evasion import BACKFILLED_KEY, EVASION_KEY, avatar_of, merge, names_of
from modbot.config import Config

NOW = 1_800_000_000.0
DAY = 86400


def mark(user_id=900, names=("DarkLord",), avatar="", banned_at=int(NOW) - 5 * DAY, guild_id=1):
    return e.Mark(guild_id, user_id, tuple(names), avatar, banned_at)


class NameTests(unittest.TestCase):
    def test_the_same_name_in_a_different_costume(self):
        for a, b in (("Bob_the_Builder", "bob.the.builder"), ("DarkLord123", "DarkLord456"), ("Mike", "Mike2"), ("xXDarkLordXx", "DarkL0rd"), ("Ｂ0b the Builder", "bob the builder")):
            self.assertTrue(e.names_alike(a, b), (a, b))

    def test_different_people_are_left_alone(self):
        for a, b in (("Alice", "Bob"), ("Al", "Ali"), ("coolguy", "coolgirl"), ("", "Bob"), ("Sam", "Pam")):
            self.assertFalse(e.names_alike(a, b), (a, b))

    def test_a_very_short_name_must_be_exactly_the_same(self):
        self.assertFalse(e.names_alike("Al", "Al"))  # two letters: too common to mean anything
        self.assertTrue(e.names_alike("Sam", "sam"))
        self.assertFalse(e.names_alike("Sam", "Sami"))

    def test_look_alike_digits_and_accents_are_read_as_letters(self):
        self.assertEqual(e.tidy("Ｄ4rk L0rd!"), "darklordi")
        self.assertEqual(e.tidy("Zoë"), "zoe")
        self.assertEqual(e.tidy("日本語 name"), "日本語name")

    def test_the_avatar_must_be_a_real_one(self):
        self.assertTrue(e.avatar_same("abc", "abc"))
        self.assertFalse(e.avatar_same("abc", "abd"))
        self.assertFalse(e.avatar_same("", ""))  # nobody has a custom picture: that proves nothing
        self.assertFalse(e.avatar_same(None, None))


class JudgeTests(unittest.TestCase):
    def judge(self, names=("Newcomer",), avatar="", created_days=400, marks=(), last_ban=None, member_id=5):
        return e.judge(names, avatar, NOW - created_days * DAY, NOW, list(marks), last_ban, member_id)

    def test_nobody_special(self):
        self.assertEqual(self.judge(marks=[mark()]), [])

    def test_the_same_profile_picture(self):
        (finding,) = self.judge(avatar="hash1", marks=[mark(avatar="hash1")])
        self.assertEqual((finding.kind, finding.mark.user_id), ("avatar", 900))

    def test_a_name_like_theirs(self):
        (finding,) = self.judge(names=("darklord_99",), marks=[mark(names=("DarkLord",))])
        self.assertEqual(finding.kind, "name")
        self.assertIn("DarkLord", finding.text)

    def test_the_exact_same_name_is_said_so(self):
        (finding,) = self.judge(names=("DarkLord",), marks=[mark(names=("DarkLord",))])
        self.assertIn("the same name", finding.text)

    def test_both_signs_from_one_person_are_two_findings_but_a_name_is_only_listed_once(self):
        found = self.judge(names=("DarkLord", "Darklord1"), avatar="h", marks=[mark(avatar="h")])
        self.assertEqual(sorted(f.kind for f in found), ["avatar", "name"])

    def test_the_same_account_is_not_evading(self):
        self.assertEqual(self.judge(names=("DarkLord",), avatar="h", marks=[mark(user_id=5, avatar="h")]), [])

    def test_a_brand_new_account_right_after_a_ban(self):
        (finding,) = self.judge(created_days=1, last_ban=int(NOW) - 600)
        self.assertEqual((finding.kind, finding.mark), ("new", None))

    def test_not_new_or_not_right_after(self):
        self.assertEqual(self.judge(created_days=30, last_ban=int(NOW) - 600), [])  # an old account
        self.assertEqual(self.judge(created_days=1, last_ban=int(NOW) - e.RIGHT_AFTER - 1), [])  # the ban was long ago
        self.assertEqual(self.judge(created_days=1, last_ban=None), [])  # nobody was banned
        self.assertEqual(self.judge(created_days=1, last_ban=int(NOW) + 100), [])  # a clock that is wrong is not "right after"

    def test_a_ban_from_before_the_feature_has_no_time(self):
        self.assertEqual(self.judge(created_days=1, last_ban=0), [])  # banned_at 0 = unknown: never "right after"

    def test_an_unknown_account_age_is_not_new(self):
        self.assertEqual(e.judge(("x" * 5,), "", 0, NOW, [], int(NOW) - 5, 1), [])


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.addAsyncCleanup(self.bot.close)
        self.cog = self.bot.get_cog("Evasion")
        self.sent = []
        self.channel = SimpleNamespace(id=50, send=AsyncMock(side_effect=lambda **kw: self.sent.append(kw)))
        self.guild = SimpleNamespace(id=1, name="Home", get_channel=lambda cid: self.channel if cid == 50 else None,
                                     me=SimpleNamespace(guild_permissions=SimpleNamespace(ban_members=True)))
        self.bot.get_guild = lambda gid: {1: self.guild, 2: SimpleNamespace(id=2, name="Other")}.get(gid)
        await self.bot.db.set_json(1, EVASION_KEY, {"enabled": True, "channel_id": 50})

    def user(self, user_id=900, name="DarkLord", avatar="", bot=False, global_name=None):
        return SimpleNamespace(id=user_id, name=name, global_name=global_name, nick=None, bot=bot, avatar=SimpleNamespace(key=avatar) if avatar else None)

    def member(self, user_id=5, name="Newcomer", avatar="", age_days=400, **kw):
        created = datetime.fromtimestamp(time.time() - age_days * DAY, timezone.utc)
        base = self.user(user_id, name, avatar, **kw)
        return SimpleNamespace(**{**vars(base), "guild": self.guild, "mention": f"<@{user_id}>", "created_at": created})

    def test_settings_are_tidied(self):
        self.assertEqual(merge(None), {"enabled": True, "channel_id": 0})
        self.assertEqual(merge({"enabled": 0, "channel_id": "7", "junk": 1}), {"enabled": False, "channel_id": 7})

    def test_names_and_avatars(self):
        self.assertEqual(names_of(SimpleNamespace(name="Bob", global_name="bob", nick="Bobby")), ["Bob", "Bobby"])
        self.assertEqual(avatar_of(self.user(avatar="abc")), "abc")
        self.assertEqual(avatar_of(self.user()), "")

    async def test_a_ban_is_remembered_and_an_unban_forgets_it(self):
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "hash1", global_name="Dark"))
        row = await self.bot.db.mark_get(1, 900)
        self.assertEqual((row["names"], row["avatar"]), ("DarkLord\nDark", "hash1"))
        self.assertAlmostEqual(row["banned_at"], time.time(), delta=5)
        await self.cog.on_member_unban(self.guild, self.user(900))
        self.assertIsNone(await self.bot.db.mark_get(1, 900))

    async def test_bots_are_not_remembered(self):
        await self.cog.on_member_ban(self.guild, self.user(901, "Robot", bot=True))
        self.assertIsNone(await self.bot.db.mark_get(1, 901))

    async def test_a_look_alike_joining_is_reported(self):
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "hash1"))
        await self.cog.on_member_join(self.member(5, "Someone Else", avatar="hash1"))
        (message,) = self.sent
        embed = message["embed"]
        self.assertEqual(embed.title, "Possible ban evasion")
        text = " ".join(f.value for f in embed.fields)
        self.assertIn("the same profile picture", text)
        self.assertIn("<@900>", text)
        self.assertIn("Nothing was done", embed.footer.text)

    async def test_an_ordinary_member_is_left_alone(self):
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "hash1"))
        await self.cog.on_member_join(self.member(5, "Newcomer", avatar="other"))
        self.assertEqual(self.sent, [])

    async def test_a_new_account_right_after_a_ban_gets_a_softer_alert(self):
        await self.cog.on_member_ban(self.guild, self.user(900, "Zed"))
        await self.cog.on_member_join(self.member(5, "Newcomer", age_days=1))
        (message,) = self.sent
        self.assertEqual(message["embed"].title, "A brand-new account right after a ban")

    async def test_it_can_be_switched_off(self):
        await self.bot.db.set_json(1, EVASION_KEY, {"enabled": False, "channel_id": 50})
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "h"))
        await self.cog.on_member_join(self.member(5, "DarkLord", avatar="h"))
        self.assertEqual(self.sent, [])
        self.assertIsNotNone(await self.bot.db.mark_get(1, 900))  # it still remembers: switching it back on works at once

    async def test_bots_that_join_are_ignored(self):
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "h"))
        await self.cog.on_member_join(self.member(6, "DarkLord", avatar="h", bot=True))
        self.assertEqual(self.sent, [])

    async def test_the_shared_list_is_used_only_when_the_server_uses_it(self):
        await self.bot.db.mark_add(2, 900, "DarkLord", "h", int(time.time()) - 5 * DAY)
        await self.bot.db.netban_add(900, "bad", 2, 0)
        await self.cog.on_member_join(self.member(5, "Someone", avatar="h"))
        self.assertEqual(self.sent, [])  # this server does not use the shared list
        await self.bot.db.set_json(1, "netban", {"mode": "alert"})
        await self.cog.on_member_join(self.member(5, "Someone", avatar="h"))
        (message,) = self.sent
        self.assertIn("in **Other**", message["embed"].fields[2].value)

    async def test_another_servers_bans_that_are_not_on_the_shared_list_stay_private(self):
        await self.bot.db.mark_add(2, 900, "DarkLord", "h", int(time.time()) - 5 * DAY)
        await self.bot.db.set_json(1, "netban", {"mode": "alert"})
        await self.cog.on_member_join(self.member(5, "Someone", avatar="h"))
        self.assertEqual(self.sent, [])

    async def test_the_alert_goes_to_the_modlog_channel_when_none_is_chosen(self):
        await self.bot.db.set_json(1, EVASION_KEY, {"enabled": True, "channel_id": 0})
        await self.bot.db.update_settings(1, modlog_channel_id=50)
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "h"))
        await self.cog.on_member_join(self.member(5, "X", avatar="h"))
        self.assertEqual(len(self.sent), 1)

    async def test_a_channel_that_refuses_does_not_crash_the_join(self):
        self.channel.send = AsyncMock(side_effect=discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no"))
        await self.cog.on_member_ban(self.guild, self.user(900, "DarkLord", "h"))
        with self.assertLogs("modbot.cogs.evasion", "WARNING"):
            await self.cog.on_member_join(self.member(5, "X", avatar="h"))

    async def test_a_bug_does_not_crash_the_join(self):
        self.bot.db.marks_for = AsyncMock(side_effect=RuntimeError("boom"))
        with self.assertLogs("modbot.cogs.evasion", "ERROR"):
            await self.cog.on_member_join(self.member(5, "X"))

    async def test_old_bans_are_looked_up_once(self):
        entries = [SimpleNamespace(user=self.user(910, "Old One", "oh")), SimpleNamespace(user=self.user(911, "Robot", bot=True))]

        async def bans(limit=None):
            for entry in entries:
                yield entry

        self.guild.bans = bans
        self.assertEqual(await self.cog.backfill(self.guild), 1)
        row = await self.bot.db.mark_get(1, 910)
        self.assertEqual((row["names"], row["avatar"], row["banned_at"]), ("Old One", "oh", 0))
        self.assertIsNotNone(await self.bot.db.get_json(1, BACKFILLED_KEY))
        self.assertEqual(await self.cog.backfill(self.guild), 0)  # not again

    async def test_old_bans_wait_for_the_permission(self):
        self.guild.me.guild_permissions.ban_members = False
        self.assertEqual(await self.cog.backfill(self.guild), 0)
        self.assertIsNone(await self.bot.db.get_json(1, BACKFILLED_KEY))  # asked again next time

    async def test_old_bans_that_cannot_be_read(self):
        async def bans(limit=None):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "no")
            yield  # pragma: no cover

        self.guild.bans = bans
        with self.assertLogs("modbot.cogs.evasion", "WARNING"):
            self.assertEqual(await self.cog.backfill(self.guild), 0)
        self.assertIsNone(await self.bot.db.get_json(1, BACKFILLED_KEY))

    async def test_an_old_ban_does_not_trigger_the_new_account_rule(self):
        async def bans(limit=None):
            yield SimpleNamespace(user=self.user(910, "Old One"))

        self.guild.bans = bans
        await self.cog.backfill(self.guild)
        await self.cog.on_member_join(self.member(5, "Newcomer", age_days=1))
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
