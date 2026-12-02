"""Moderator actions in the event log, read from entries built by the real discord.py AuditLogEntry class.

That class decides which attributes exist (the target, the changes, how many people a move was about), so this checks
the log code asks for things that are really there. It does not check what Discord itself sends.
"""

import asyncio
import unittest
from types import SimpleNamespace

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord.audit_logs import AuditLogEntry  # noqa: E402

from modbot.cogs.eventlog import EventLog  # noqa: E402

GUILD_ID, MOD_ID, TARGET_ID = 111, 222, 333


class Channel:
    def __init__(self, channel_id: int, name: str = "x") -> None:
        self.id, self.name, self.mention = channel_id, name, f"<#{channel_id}>"


class Guild:
    id = GUILD_ID

    def __init__(self) -> None:
        self.channels = {7: Channel(7)}
        self._state = SimpleNamespace()  # the real entry class keeps a reference to it

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    get_channel_or_thread = get_channel

    def get_member(self, user_id):
        return None

    def get_role(self, role_id):
        return None


class Log:
    """A bot that only remembers what was posted."""

    def __init__(self, guild: Guild) -> None:
        self.guild, self.posted = guild, []
        self.db = self

    async def get_json(self, guild_id, key):
        return {"disabled": []}

    async def get_settings(self, guild_id):
        return {"log_channel_id": 5}


def entry(action_type: int, *, target_id=None, options=None, changes=None, reason=None, guild=None) -> AuditLogEntry:
    data = {"id": "999", "action_type": action_type, "user_id": str(MOD_ID)}
    if target_id is not None:
        data["target_id"] = str(target_id)
    if options is not None:
        data["options"] = options
    if changes is not None:
        data["changes"] = changes
    if reason is not None:
        data["reason"] = reason
    return AuditLogEntry(
        users={}, integrations={}, app_commands={}, automod_rules={}, webhooks={}, data=data, guild=guild or Guild()
    )


class RealEntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.guild = Guild()
        self.bot = Log(self.guild)
        self.cog = EventLog(self.bot)
        self.cog.settle_seconds = 0
        self.embeds: list = []

        async def capture(guild, category, embed):
            self.embeds.append((category, embed))

        self.cog._post = capture  # what gets posted matters here, not the channel it goes to

    def titles(self):
        return [(category, embed.title) for category, embed in self.embeds]

    async def test_a_kick_is_read_from_a_real_entry(self):
        real = entry(20, target_id=TARGET_ID, reason="spam", guild=self.guild)  # 20 = member_kick
        self.assertEqual(real.target.id, TARGET_ID)  # not in the cache: an ID-only stand-in
        await self.cog.on_audit_log_entry_create(real)
        self.assertEqual(self.titles(), [("members", "👢 Member kicked")])
        fields = dict((f.name, f.value) for f in self.embeds[0][1].fields)
        self.assertEqual(fields["Kicked by"], f"<@{MOD_ID}>")
        self.assertEqual(fields["Reason"], "spam")

    async def test_a_server_mute_is_read_from_a_real_entry(self):
        changes = [{"key": "mute", "old_value": False, "new_value": True}]
        real = entry(24, target_id=TARGET_ID, changes=changes, guild=self.guild)  # 24 = member_update
        await self.cog.on_audit_log_entry_create(real)
        self.assertEqual(self.titles(), [("voice_mod", "🤐 Server muted")])

    async def test_a_server_undeafen_is_read_from_a_real_entry(self):
        changes = [{"key": "deaf", "old_value": True, "new_value": False}]
        await self.cog.on_audit_log_entry_create(entry(24, target_id=TARGET_ID, changes=changes, guild=self.guild))
        self.assertEqual(self.titles(), [("voice_mod", "👂 Server undeafened")])

    async def test_a_nickname_change_is_not_a_voice_action(self):
        changes = [{"key": "nick", "old_value": "a", "new_value": "b"}]
        await self.cog.on_audit_log_entry_create(entry(24, target_id=TARGET_ID, changes=changes, guild=self.guild))
        self.assertEqual(self.titles(), [])

    async def test_a_move_is_read_from_a_real_entry(self):
        real = entry(26, options={"channel_id": "7", "count": "4"}, guild=self.guild)  # 26 = member_move
        self.assertEqual((real.extra.channel.id, real.extra.count), (7, 4))
        await self.cog.on_audit_log_entry_create(real)
        self.assertEqual(self.titles(), [("voice_mod", "🚚 Moved by a moderator")])
        self.assertIn("moved **4** member(s) into <#7>", self.embeds[0][1].description)

    async def test_a_move_into_a_channel_the_bot_cannot_see_is_read_too(self):
        real = entry(26, options={"channel_id": "8", "count": "1"}, guild=self.guild)
        await self.cog.on_audit_log_entry_create(real)
        self.assertIn("<#8>", self.embeds[0][1].description)

    async def test_a_disconnect_is_read_from_a_real_entry(self):
        real = entry(27, options={"count": "2"}, guild=self.guild)  # 27 = member_disconnect
        self.assertEqual(real.extra.count, 2)
        await self.cog.on_audit_log_entry_create(real)
        self.assertEqual(self.titles(), [("voice_mod", "🔌 Disconnected from voice by a moderator")])
        self.assertIn("**2** member(s)", self.embeds[0][1].description)

    async def test_a_move_is_matched_with_the_voice_changes_that_just_happened(self):
        ann = SimpleNamespace(id=1, mention="<@1>", guild=self.guild, bot=False)
        lobby, room = Channel(6, "lobby"), self.guild.channels[7]
        self.cog._remember_voice_change(ann, lobby, room)
        real = entry(26, options={"channel_id": "7", "count": "1"}, guild=self.guild)
        await self.cog.on_audit_log_entry_create(real)
        self.assertIn("<@1> · <#6> → <#7>", self.embeds[0][1].description)

    async def test_unrelated_entries_are_ignored(self):
        await self.cog.on_audit_log_entry_create(entry(10, target_id=7, guild=self.guild))  # channel_create
        self.assertEqual(self.titles(), [])

    async def test_the_numbers_used_are_the_real_ones(self):
        enum = discord.AuditLogAction
        self.assertEqual(
            (enum.kick.value, enum.member_update.value, enum.member_move.value, enum.member_disconnect.value),
            (20, 24, 26, 27),
        )

    async def test_the_cog_never_raises_from_the_listener(self):
        real = entry(26, options={"channel_id": "7", "count": "1"}, guild=self.guild)

        async def broken(*args):
            raise RuntimeError("boom")

        self.cog._post = broken
        await self.cog.on_audit_log_entry_create(real)  # must not raise


if __name__ == "__main__":
    asyncio.run(unittest.main())
