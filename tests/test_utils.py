from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from modbot.utils import (
    MAX_TIMEOUT_SECONDS,
    ModError,
    format_duration,
    hierarchy_error,
    parse_duration,
    require_duration,
    require_postable,
    role_error,
    truncate,
    ts,
)

# --------------------------------------------------------------------------- durations


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("90s", 90),
        ("30m", 1800),
        ("2h", 7200),
        ("1d", 86400),
        ("1w", 604800),
        ("2h30m", 9000),
        ("1w2d", 604800 + 2 * 86400),
        ("15", 900),  # a bare number means minutes
        ("  1h 30m  ", 5400),
        ("1h,30m", 5400),
        ("2H", 7200),
    ],
)
def test_parse_duration_valid(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "   ", "abc", "0m", "0", "-5m", "10x", "1.5h", "h", "5 minutes", "1h garbage"])
def test_parse_duration_invalid(text):
    assert parse_duration(text) is None


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0, "0s"), (-5, "0s"), (59, "59s"), (60, "1m"), (3661, "1h 1m 1s"), (93784, "1d 2h 3m"), (604800, "1w"), (86400 * 8, "1w 1d")],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


def test_require_duration_returns_seconds():
    assert require_duration("10m") == 600


def test_require_duration_rejects_gibberish_with_a_helpful_message():
    with pytest.raises(ModError, match="couldn't read that duration"):
        require_duration("soon")


def test_require_duration_enforces_the_maximum():
    assert require_duration("28d", MAX_TIMEOUT_SECONDS) == MAX_TIMEOUT_SECONDS
    with pytest.raises(ModError, match="too long"):
        require_duration("29d", MAX_TIMEOUT_SECONDS)


# --------------------------------------------------------------------------- small helpers


def test_truncate():
    assert truncate("short", 10) == "short"
    assert truncate("exactly10!", 10) == "exactly10!"
    assert truncate("this is far too long", 10) == "this is f…"
    assert len(truncate("x" * 5000, 1024)) == 1024


def test_ts_accepts_numbers_and_datetimes():
    assert ts(1700000000) == "<t:1700000000:f>"
    assert ts(1700000000.9, "R") == "<t:1700000000:R>"
    assert ts(datetime(2023, 11, 14, 22, 13, 20, tzinfo=timezone.utc), "d") == "<t:1700000000:d>"


# --------------------------------------------------------------------------- permission hierarchy


class FakeRole:
    def __init__(self, position, *, default=False, managed=False):
        self.position = position
        self.managed = managed
        self._default = default

    def is_default(self):
        return self._default

    def __ge__(self, other):
        return self.position >= other.position


def member(user_id, position):
    fake = MagicMock(spec=discord.Member)
    fake.id = user_id
    fake.top_role = FakeRole(position)
    return fake


def guild(owner_id=1, bot_position=50):
    return SimpleNamespace(me=member(999, bot_position), owner_id=owner_id)


MOD_ID, OWNER_ID = 10, 1


def test_cannot_target_yourself():
    mod = member(MOD_ID, 30)
    assert "yourself" in hierarchy_error(guild(), mod, mod)


def test_cannot_target_the_bot():
    g = guild()
    assert "myself" in hierarchy_error(g, member(MOD_ID, 30), g.me)


def test_cannot_target_the_server_owner():
    assert "owner" in hierarchy_error(guild(owner_id=OWNER_ID), member(MOD_ID, 30), member(OWNER_ID, 5))


def test_cannot_target_someone_at_or_above_your_own_role():
    g, mod = guild(), member(MOD_ID, 30)
    assert "equal to or above yours" in hierarchy_error(g, mod, member(20, 30))
    assert "equal to or above yours" in hierarchy_error(g, mod, member(20, 40))


def test_cannot_target_someone_at_or_above_the_bots_role():
    g, mod = guild(bot_position=50), member(MOD_ID, 80)
    assert "equal to or above mine" in hierarchy_error(g, mod, member(20, 60))


def test_bot_hierarchy_is_skipped_for_actions_the_bot_never_performs():
    # Warnings and notes don't make Discord change anything about the member.
    g, mod = guild(bot_position=50), member(MOD_ID, 80)
    assert hierarchy_error(g, mod, member(20, 60), bot_acts=False) is None


def test_normal_case_is_allowed():
    assert hierarchy_error(guild(bot_position=50), member(MOD_ID, 30), member(20, 10)) is None


def test_the_owner_may_act_on_roles_above_their_own_but_not_above_the_bot():
    g = guild(owner_id=OWNER_ID, bot_position=50)
    owner = member(OWNER_ID, 5)
    assert hierarchy_error(g, owner, member(20, 40)) is None
    assert "equal to or above mine" in hierarchy_error(g, owner, member(20, 60))


def test_users_who_are_not_in_the_server_have_no_roles_to_compare():
    g = guild()
    outsider = MagicMock(spec=discord.User)
    outsider.id = 555
    assert hierarchy_error(g, member(MOD_ID, 30), outsider) is None


def test_role_error_cases():
    g, mod = guild(bot_position=50), member(MOD_ID, 30)
    assert "@everyone" in role_error(g, mod, FakeRole(0, default=True))
    assert "integration" in role_error(g, mod, FakeRole(5, managed=True))
    assert "your highest role" in role_error(g, mod, FakeRole(30))
    assert role_error(g, mod, FakeRole(20)) is None
    # Owner can hand out roles above their own, but never above the bot's.
    owner_guild, owner = guild(owner_id=OWNER_ID, bot_position=50), member(OWNER_ID, 5)
    assert role_error(owner_guild, owner, FakeRole(40)) is None
    assert "my highest role" in role_error(owner_guild, owner, FakeRole(50))


# --------------------------------------------------------------------------- require_postable


def channel_with(**permissions):
    allowed = {"view_channel": True, "send_messages": True, "embed_links": True, **permissions}
    me = object()
    return SimpleNamespace(
        guild=SimpleNamespace(me=me),
        mention="#logs",
        permissions_for=lambda who: SimpleNamespace(**allowed) if who is me else None,
    )


def test_require_postable_passes_when_the_bot_can_post():
    require_postable(channel_with())


def test_require_postable_names_exactly_what_is_missing():
    with pytest.raises(ModError) as error:
        require_postable(channel_with(send_messages=False, embed_links=False))
    assert "Send Messages" in str(error.value)
    assert "Embed Links" in str(error.value)
    assert "View Channel" not in str(error.value)
    assert "#logs" in str(error.value)


def test_require_postable_can_skip_the_embed_requirement():
    require_postable(channel_with(embed_links=False), embeds=False)
