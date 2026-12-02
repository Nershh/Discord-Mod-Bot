import random

import pytest

from modbot import xp_engine as xp


def test_max_level_is_100_and_nobody_goes_past_it():
    assert xp.MAX_LEVEL == 100
    top = xp.total_xp_for_level(100)
    assert xp.level_for_xp(top) == 100
    assert xp.level_for_xp(top * 50) == 100
    assert xp.xp_needed(100) == 0
    assert xp.progress(top * 3).maxed


def test_levels_line_up_exactly_with_their_thresholds():
    for level in range(0, 101):
        needed = xp.total_xp_for_level(level)
        assert xp.level_for_xp(needed) == level
        if level > 0:
            assert xp.level_for_xp(needed - 1) == level - 1


def test_each_level_needs_more_xp_than_the_one_before():
    costs = [xp.xp_needed(level) for level in range(100)]
    assert costs == sorted(costs)
    assert len(set(costs)) == len(costs)
    assert costs[0] == 50


def test_progress_reports_where_a_member_is_between_levels():
    needed = xp.xp_needed(4)
    info = xp.progress(xp.total_xp_for_level(4) + needed // 2)
    assert info.level == 4
    assert info.into == needed // 2
    assert info.needed == needed
    assert info.fraction == pytest.approx((needed // 2) / needed)
    assert xp.progress(-50).level == 0


def test_negative_level_is_rejected():
    with pytest.raises(ValueError):
        xp.xp_needed(-1)


def test_progress_bar_always_has_the_same_width():
    for fraction in (-1, 0, 0.01, 0.5, 0.99, 1, 7):
        assert len(xp.progress_bar(fraction, 12)) == 12
    assert xp.progress_bar(0.5, 10) == "█████░░░░░"


def test_tiny_messages_dont_count_and_the_cooldown_is_45_seconds():
    assert not xp.eligible("k")
    assert not xp.eligible("   lol   ")
    assert xp.eligible("hello there")
    assert xp.ready(None, 1000)
    assert not xp.ready(1000, 1044)
    assert xp.ready(1000, 1045)
    assert xp.COOLDOWN_SECONDS == 45


def test_xp_is_easier_to_earn_than_before():
    # It used to be 15-25 XP at most once a minute (20 XP per minute at best on average); members found that too slow.
    assert (xp.XP_MIN, xp.XP_MAX) == (25, 35)
    per_minute = (xp.XP_MIN + xp.XP_MAX) / 2 * 60 / xp.COOLDOWN_SECONDS
    assert per_minute >= 40
    # ... and still a real climb: level 10 takes dozens of messages, level 100 takes thousands.
    assert 20 <= xp.total_xp_for_level(10) / ((xp.XP_MIN + xp.XP_MAX) / 2) <= 80
    assert xp.total_xp_for_level(100) / ((xp.XP_MIN + xp.XP_MAX) / 2) > 5000


def test_xp_roll_stays_in_range_and_the_multiplier_scales_it():
    rng = random.Random(7)
    rolls = {xp.roll_xp(rng) for _ in range(500)}
    assert min(rolls) >= xp.XP_MIN and max(rolls) <= xp.XP_MAX
    doubled = {xp.roll_xp(random.Random(3), 2.0) for _ in range(1)}
    single = xp.roll_xp(random.Random(3), 1.0)
    assert doubled == {single * 2}
    assert xp.roll_xp(random.Random(1), 0) >= 1  # even a silly multiplier never gives 0 XP
    assert xp.clamp_multiplier(500) == xp.MAX_MULTIPLIER
    assert xp.clamp_multiplier(-3) == xp.MIN_MULTIPLIER


def test_coin_rewards_grow_with_every_level():
    assert xp.level_reward(0) == 0
    rewards = [xp.level_reward(level) for level in range(1, 101)]
    assert all(later > earlier for earlier, later in zip(rewards, rewards[1:], strict=False))
    assert rewards[0] == 176
    assert rewards[-1] == 12650


def test_rewards_between_pays_each_new_level_once():
    assert xp.rewards_between(0, 0) == []
    assert xp.rewards_between(4, 4) == []
    assert xp.rewards_between(4, 3) == []
    assert xp.rewards_between(0, 1) == [(1, xp.level_reward(1))]
    assert [level for level, _ in xp.rewards_between(7, 10)] == [8, 9, 10]
    assert [level for level, _ in xp.rewards_between(98, 500)] == [99, 100]  # capped at the maximum
    assert sum(coins for _, coins in xp.rewards_between(0, 100)) == 479_600


def test_there_are_thirteen_cool_roles_ending_at_level_100():
    tiers = xp.LEVEL_TIERS
    assert len(tiers) == 13
    assert [t.level for t in tiers] == sorted(t.level for t in tiers)
    assert tiers[0].level == 1 and tiers[-1].level == 100
    assert len({t.role_name for t in tiers}) == 13
    assert all(len(t.role_name) <= 100 for t in tiers)
    assert all(0 <= t.color <= 0xFFFFFF for t in tiers)


def test_the_best_unlocked_role_is_chosen():
    assert xp.tier_for_level(0) is None
    assert xp.tier_for_level(1).name == "Newcomer"
    assert xp.tier_for_level(4).name == "Newcomer"
    assert xp.tier_for_level(5).name == "Rookie"
    assert xp.tier_for_level(29).name == "Warrior"
    assert xp.tier_for_level(99).name == "Immortal"
    assert xp.tier_for_level(100).name == "The One and Only"


def test_next_tier_points_at_the_following_role():
    assert xp.next_tier(0).level == 1
    assert xp.next_tier(5).level == 10
    assert xp.next_tier(99).level == 100
    assert xp.next_tier(100) is None
