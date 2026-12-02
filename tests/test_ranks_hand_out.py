"""Whether the bot can give a role to people, decided from Discord's own numbers (not the bot's memory of them).

Needs the real discord.py (for its error class) and skips itself without it.
"""

import asyncio
from types import SimpleNamespace

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "HTTPException"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)

from modbot.ranks import cannot_hand_out, highest_own_role  # noqa: E402


class FakeRole:
    def __init__(self, id, position, *, managed=False, bot_id=None, default=False):
        self.id, self.position, self.managed, self.default = id, position, managed, default
        self.tags = SimpleNamespace(bot_id=bot_id) if bot_id else None

    def is_default(self):
        return self.default

    def _key(self):
        return (self.position, -self.id)

    def __ge__(self, other):
        return self._key() >= other._key()


def guild(remembered_top, fresh_roles, *, mine=(), fetch_fails=False, member_fails=False):
    """A server whose cached view says `remembered_top` is the bot's top role and whose real roles are `fresh_roles`."""
    calls = SimpleNamespace(fetched=0)

    async def fetch_roles():
        calls.fetched += 1
        if fetch_fails:
            raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "x")
        return list(fresh_roles)

    async def fetch_member(member_id):
        if member_fails:
            raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "x")
        return SimpleNamespace(roles=[r for r in fresh_roles if r.id in mine])

    me = SimpleNamespace(id=1, top_role=remembered_top, roles=[remembered_top])
    return SimpleNamespace(me=me, fetch_roles=fetch_roles, fetch_member=fetch_member, calls=calls)


def run(coro):
    return asyncio.run(coro)


def test_a_role_under_the_bots_remembered_top_role_needs_no_lookup():
    top, role = FakeRole(10, 9), FakeRole(11, 3)
    g = guild(top, [top, role])
    assert run(cannot_hand_out(g, role)) is False
    assert g.calls.fetched == 0


def test_roles_nobody_can_hand_out():
    top = FakeRole(10, 9)
    g = guild(top, [top])
    everyone = FakeRole(1, 0, default=True)
    other_bot = FakeRole(12, 2, managed=True)
    assert run(cannot_hand_out(g, None)) is True
    assert run(cannot_hand_out(g, everyone)) is True
    assert run(cannot_hand_out(g, other_bot)) is True


def test_a_role_above_the_bot_is_refused():
    top, above = FakeRole(10, 5), FakeRole(11, 8)
    g = guild(top, [top, above], mine={10})
    assert run(cannot_hand_out(g, above)) is True


def test_the_bots_own_top_role_cannot_be_handed_out_either():
    top = FakeRole(10, 5)  # a normal role the bot was given, and its highest
    g = guild(top, [top], mine={10})
    assert run(cannot_hand_out(g, top)) is True


def test_a_stale_memory_saying_too_high_is_corrected_by_discord():
    top = FakeRole(10, 5)
    stale = FakeRole(11, 7)  # remembered at 7 ...
    real = FakeRole(11, 2)  # ... but Discord says it sits at 2
    g = guild(top, [top, real], mine={10})
    assert run(cannot_hand_out(g, stale)) is False


def test_when_discord_cannot_be_asked_the_answer_is_no():
    top, above = FakeRole(10, 5), FakeRole(11, 8)
    g = guild(top, [top, above], mine={10}, fetch_fails=True)
    assert run(cannot_hand_out(g, above)) is True


def test_a_role_that_is_gone_is_refused():
    top, above = FakeRole(10, 5), FakeRole(11, 8)
    g = guild(top, [top], mine={10})
    assert run(cannot_hand_out(g, above)) is True


def test_the_highest_own_role_uses_every_source():
    low = FakeRole(10, 2)
    given = FakeRole(11, 6)  # the member lookup says the bot has it
    made = FakeRole(12, 9, managed=True, bot_id=1)  # the role Discord made for the bot
    g = guild(low, [low, given, made], mine={10, 11})
    fresh = {r.id: r for r in (low, given, made)}
    assert run(highest_own_role(g, fresh)) is made
    other = FakeRole(13, 20, managed=True, bot_id=2)  # another bot's role is never ours
    fresh[13] = other
    assert run(highest_own_role(g, fresh)) is made


def test_the_member_lookup_failing_falls_back_to_what_the_bot_remembers():
    low = FakeRole(10, 2)
    g = guild(low, [low], mine={10}, member_fails=True)
    assert run(highest_own_role(g, {10: low})) is low


def test_without_any_role_found_there_is_no_answer():
    ghost = FakeRole(10, 2, default=True)
    g = guild(ghost, [ghost], mine={10})
    assert run(highest_own_role(g, {10: ghost})) is None
