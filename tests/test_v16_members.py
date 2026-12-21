"""Version 16, the member side: XP for time in voice, level-up message settings, profile card colours, goodbye messages
and self-picked roles coming back on rejoin."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modbot import xp_engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

import test_prestige as base  # noqa: E402

from modbot import profile_card  # noqa: E402
from modbot.cogs import selfroles, welcome  # noqa: E402

G, USER, OTHER = base.G, base.USER, base.OTHER


def voice(deaf=False, self_deaf=False):
    return SimpleNamespace(deaf=deaf, self_deaf=self_deaf)


def member_in_voice(user_id, guild, **kwargs):
    member = base.FakeMember(user_id, guild)
    member.voice = voice(**kwargs)
    return member


class VoiceXpTests(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.a, self.b = member_in_voice(USER, self.guild), member_in_voice(OTHER, self.guild)
        self.members.update({USER: self.a, OTHER: self.b})
        self.room = SimpleNamespace(id=60, members=[self.a, self.b], send=AsyncMock())
        self.guild.voice_channels, self.guild.stage_channels, self.guild.afk_channel = [self.room], [], None

    async def minute(self):
        return await self.xp._voice_minute_in(self.guild, time.time())

    async def xp_of(self, user):
        row = await self.bot.db.xp_get(G, user)
        return row.xp if row else 0

    async def test_two_people_talking_each_get_a_minute_of_xp(self):
        self.assertEqual(await self.minute(), 2)
        self.assertEqual(await self.xp_of(USER), xp_engine.VOICE_XP_PER_MINUTE)
        self.assertEqual((await self.bot.db.xp_get(G, USER)).messages, 0)  # voice time is not a message

    async def test_alone_or_with_only_a_bot_earns_nothing(self):
        self.room.members = [self.a]
        self.assertEqual(await self.minute(), 0)
        bot = member_in_voice(99, self.guild)
        bot.bot = True
        self.room.members = [self.a, bot]
        self.assertEqual(await self.minute(), 0)
        self.assertEqual(await self.xp_of(USER), 0)

    async def test_deafened_people_do_not_count(self):
        self.b.voice = voice(self_deaf=True)
        self.assertEqual(await self.minute(), 0)

    async def test_the_afk_channel_and_ignored_channels_give_nothing(self):
        self.guild.afk_channel = self.room
        self.assertEqual(await self.minute(), 0)
        self.guild.afk_channel = None
        await self.xp.save_config(G, {**self.config, "ignored": [60]})
        self.assertEqual(await self.minute(), 0)

    async def test_it_can_be_switched_off(self):
        await self.xp.save_config(G, {**self.config, "voice": False})
        self.assertEqual(await self.minute(), 0)


class AnnouncementTests(base.CogCase):
    def setUp(self):
        self.other = SimpleNamespace(id=70, send=AsyncMock())
        self.here = SimpleNamespace(id=80, send=AsyncMock())

    async def level_up(self, **settings):
        lookup = self.guild.get_channel
        self.guild.get_channel = lambda cid: self.other if cid == 70 else lookup(cid)
        config = {**self.config, **settings}
        await self.xp._announce(self.member, 5, 250, None, None, config, self.here)

    async def test_by_default_it_goes_to_the_level_channel(self):
        await self.level_up()
        self.assertEqual(self.channel.send.await_count, 1)

    async def test_off_means_silence(self):
        await self.level_up(announce="off")
        for channel in (self.channel, self.other, self.here):
            self.assertEqual(channel.send.await_count, 0)

    async def test_where_the_member_was_talking(self):
        await self.level_up(announce="here")
        self.assertEqual(self.here.send.await_count, 1)

    async def test_a_chosen_channel_with_own_words(self):
        await self.level_up(announce="channel", announce_channel_id=70, announce_text="GG {username}, level {level}! +{coins} {nope}")
        embed = self.other.send.await_args.kwargs["embed"]
        self.assertIn("GG member11, level 5! +250 {nope}", embed.description)


class ProfileThemeTests(base.CogCase):
    def test_every_theme_draws_and_keeps_text_readable(self):
        for key, theme in profile_card.THEMES.items():
            with self.subTest(theme=key):
                for background in (theme.top, theme.bottom):
                    self.assertGreaterEqual(profile_card.contrast(theme.text, background), 4.5)

    def test_colours_by_name_or_hex(self):
        self.assertEqual(profile_card.parse_accent("#ff8800"), (255, 136, 0))
        self.assertEqual(profile_card.parse_accent("ff8800"), (255, 136, 0))
        self.assertIsNotNone(profile_card.parse_accent("Blue"))
        self.assertIsNone(profile_card.parse_accent("not a colour"))


class GoodbyeTests(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.guild.member_count = 41
        self.cog = self.bot.get_cog("Welcome")

    async def test_nothing_is_posted_until_it_is_set_up(self):
        self.assertFalse(await self.cog.say_goodbye(self.member))
        self.assertEqual(self.channel.send.await_count, 0)

    async def test_the_standard_message(self):
        await self.bot.db.set_json(G, welcome.GOODBYE_KEY, {"channel_id": 50, "message": None})
        self.assertTrue(await self.cog.say_goodbye(self.member))
        text = self.channel.send.await_args.args[0]
        self.assertIn("member11", text)
        self.assertIn("41 members", text)

    async def test_own_words_and_nobody_is_pinged(self):
        await self.bot.db.set_json(G, welcome.GOODBYE_KEY, {"channel_id": 50, "message": "bye {user} from {server} @everyone"})
        await self.cog.say_goodbye(self.member)
        self.assertEqual(self.channel.send.await_args.args[0], "bye <@11> from Test @everyone")
        allowed = self.channel.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(allowed.everyone)
        self.assertFalse(allowed.users)

    async def test_a_burst_of_leavers_does_not_flood_the_channel(self):
        await self.bot.db.set_json(G, welcome.GOODBYE_KEY, {"channel_id": 50, "message": None})
        for _ in range(20):
            await self.cog.say_goodbye(self.member)
        self.assertEqual(self.channel.send.await_count, welcome.GOODBYE_BURST)


class RejoinTests(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("SelfRoles")
        self.cog.settle_seconds = 0
        self.pick = self.role(501)  # in the role menu
        self.shop = self.role(502)  # sold in the shop for good
        self.rented = self.role(503)  # rented in the shop by the hour
        self.other = self.role(504)  # handed out by staff
        self.powerful = self.role(505, kick_members=True)
        await self.bot.db.set_json(G, selfroles.SELFROLES_KEY, {"roles": [{"role_id": 501}, {"role_id": 505}]})
        await self.bot.db.shop_add(G, "Shiny", "", 10, 502, 0)
        await self.bot.db.shop_add(G, "Rent", "", 10, 503, 2)
        self.member.pending = False
        self.member.get_role = lambda rid: next((r for r in self.member.roles if r.id == rid), None)

    def role(self, role_id, **permissions):
        role = base.FakeRole(role_id, 3)
        role.permissions = discord.Permissions(**permissions)
        self.roles[role_id] = role
        return role

    async def leave_with(self, *roles):
        self.member.roles = list(roles)
        await self.cog.on_member_remove(self.member)
        self.member.roles = []

    async def test_only_self_picked_roles_are_remembered_and_given_back(self):
        await self.leave_with(self.pick, self.shop, self.other, self.powerful)
        self.assertEqual(sorted(await self.bot.db.rejoin_get(G, USER)), [501, 502])
        await self.cog.on_member_join(self.member)
        self.assertEqual(sorted(role.id for role in self.member.roles), [501, 502])
        self.assertEqual(await self.bot.db.rejoin_get(G, USER), [])  # once only

    async def test_a_rented_role_comes_back_only_while_the_rent_runs(self):
        await self.bot.db.timed_role_set(G, USER, 503, int(time.time()) - 5)
        await self.leave_with(self.rented)
        self.assertEqual(await self.cog.give_back(self.member), [])
        await self.bot.db.timed_role_set(G, USER, 503, int(time.time()) + 500)
        await self.leave_with(self.rented)
        self.assertEqual([r.id for r in await self.cog.give_back(self.member)], [503])

    async def test_a_role_that_gained_power_meanwhile_stays_away(self):
        await self.leave_with(self.pick)
        self.pick.permissions = discord.Permissions(ban_members=True)
        self.assertEqual(await self.cog.give_back(self.member), [])
        self.assertEqual(self.member.roles, [])

    async def test_it_waits_until_the_rules_are_accepted(self):
        await self.leave_with(self.pick)
        self.member.pending = True
        self.assertEqual(await self.cog.give_back(self.member), [])
        before = SimpleNamespace(pending=True, roles=[])
        self.member.pending = False
        await self.cog.on_member_update(before, self.member)
        self.assertEqual([r.id for r in self.member.roles], [501])

    async def test_it_waits_for_verification(self):
        gate_role = self.role(506)
        await self.leave_with(self.pick)
        from modbot import gate_engine
        state = {"state": next(iter(gate_engine.STATES_ACTIVE)), "role_id": 506}
        await self.bot.db.set_json(G, gate_engine.GATE_KEY, state)
        self.assertEqual(await self.cog.give_back(self.member), [])
        before = SimpleNamespace(pending=False, roles=[], get_role=lambda rid: None)
        self.member.roles = [gate_role]
        await self.cog.on_member_update(before, self.member)
        self.assertIn(501, [r.id for r in self.member.roles])

    async def test_switched_off_nothing_is_kept(self):
        await self.bot.db.set_json(G, selfroles.REJOIN_KEY, {"on": False})
        await self.leave_with(self.pick)
        self.assertEqual(await self.bot.db.rejoin_get(G, USER), [])
