"""Version 16: private "it's ready" messages (/notifications and the "Remind me" button)."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

import test_prestige as base  # noqa: E402

from modbot.cogs import ready  # noqa: E402

G, USER, OTHER = base.G, base.USER, base.OTHER


class ReadyCase(base.CogCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.cog = self.bot.get_cog("ReadyPings")
        self.cog.send_gap = 0
        self.member.send = AsyncMock()
        self.now = int(time.time())

    async def want(self, *kinds, since=None):
        await self.bot.db.ready_set(G, USER, set(kinds), since if since is not None else self.now)

    async def cooldown(self, action, ends_in):
        await self.bot.db.set_cooldown(G, USER, action, self.now + ends_in)

    def sent_text(self):
        return self.member.send.await_args.kwargs["embed"].description


class SendingTests(ReadyCase):
    async def test_nothing_without_asking(self):
        await self.cooldown("work", 60)
        self.assertEqual(await self.cog.send_due(self.now + 120), 0)
        self.member.send.assert_not_awaited()

    async def test_one_message_when_the_wait_ends_and_no_repeat(self):
        await self.want("work", "daily")
        await self.cooldown("work", 60)
        await self.cooldown("daily", 90)
        self.assertEqual(await self.cog.send_due(self.now + 30), 0)
        self.assertEqual(await self.cog.send_due(self.now + 120), 1)  # both in one message
        self.assertIn("/work", self.sent_text())
        self.assertIn("/daily", self.sent_text())
        self.assertEqual(await self.cog.send_due(self.now + 150), 0)

    async def test_the_next_use_is_announced_again(self):
        await self.want("work")
        await self.cooldown("work", 60)
        await self.cog.send_due(self.now + 61)
        await self.cooldown("work", 1900)
        self.assertEqual(await self.cog.send_due(self.now + 1901), 1)

    async def test_something_already_finished_is_not_announced_on_switching_on(self):
        await self.cooldown("daily", -500)
        await self.want("daily")
        self.assertEqual(await self.cog.send_due(self.now + 60), 0)

    async def test_old_news_is_dropped(self):
        await self.want("work", since=self.now - 100_000)
        await self.cooldown("work", -ready.STALE_AFTER - 60)
        self.assertEqual(await self.cog.send_due(self.now), 0)

    async def test_closed_private_messages_do_not_retry_forever(self):
        self.member.send = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=403, reason="no"), "closed"))
        await self.want("work")
        await self.cooldown("work", 60)
        self.assertEqual(await self.cog.send_due(self.now + 61), 0)
        self.assertEqual(await self.cog.send_due(self.now + 62), 0)
        self.assertEqual(self.member.send.await_count, 1)

    async def test_the_boss_is_only_mentioned_while_there_is_one(self):
        await self.want("boss")
        await self.cooldown("boss", 60)
        self.assertEqual(await self.cog.send_due(self.now + 61), 0)

    async def test_someone_who_left_gets_nothing(self):
        await self.want("work")
        await self.cooldown("work", 60)
        del self.members[USER]
        self.assertEqual(await self.cog.send_due(self.now + 61), 0)

    async def test_the_daily_cleanup_keeps_what_has_just_run_out(self):
        await self.want("work")
        await self.cooldown("work", -600)
        await self.bot.get_cog("Economy").cleanup()
        self.assertEqual(len(await self.bot.db.ready_due(self.now, self.now - ready.STALE_AFTER)), 0)  # (switched on after it ran out)
        self.assertGreater(await self.bot.db.cooldown_left(G, USER, "work", self.now - 700), 0)  # still on file


class ChoosingTests(ReadyCase):
    def interaction(self, user_id=USER):
        user = self.member if user_id == USER else base.FakeMember(user_id, self.guild)
        return SimpleNamespace(
            guild=self.guild, user=user, response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock())

    async def test_the_button_is_offered_until_the_reminder_is_on(self):
        view = await self.cog.button_for(G, USER, "work")
        self.assertEqual([item.custom_id for item in view.children], [f"modbot:ready:on:work:{USER}"])
        await self.want("work")
        self.assertIsNone(await self.cog.button_for(G, USER, "work"))

    async def test_pressing_it_switches_that_one_on_and_checks_private_messages(self):
        interaction = self.interaction()
        await ready.RemindButton("work", USER).callback(SimpleNamespace(**vars(interaction), client=self.bot))
        self.assertEqual(await self.bot.db.ready_kinds(G, USER), {"work"})
        self.assertEqual(self.member.send.await_count, 1)  # the hello message

    async def test_somebody_elses_button_does_nothing(self):
        interaction = self.interaction(OTHER)
        await ready.RemindButton("work", USER).callback(SimpleNamespace(**vars(interaction), client=self.bot))
        self.assertEqual(await self.bot.db.ready_kinds(G, OTHER), set())
        self.assertEqual(await self.bot.db.ready_kinds(G, USER), set())

    async def test_the_menu_saves_the_choice_and_says_when_messages_are_closed(self):
        self.member.send = AsyncMock(side_effect=discord.HTTPException(SimpleNamespace(status=403, reason="no"), "closed"))
        menu = ready.ReadyMenu(self.cog, G, USER, set())
        self.assertEqual(menu.choose.max_values, len(ready.KINDS))
        interaction = self.interaction()
        await menu.apply(interaction, {"work", "fish"})
        self.assertEqual(await self.bot.db.ready_kinds(G, USER), {"work", "fish"})
        embed = interaction.edit_original_response.await_args.kwargs["embed"]
        self.assertIn("couldn't send you a private message", embed.description)

    async def test_the_stop_button_turns_everything_off(self):
        await self.want("work", "daily")
        interaction = self.interaction()
        await ready.StopButton(G).callback(SimpleNamespace(**vars(interaction), client=self.bot))
        self.assertEqual(await self.bot.db.ready_kinds(G, USER), set())
