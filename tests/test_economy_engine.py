import random

import pytest

from modbot import economy_engine as eco
from modbot.economy_engine import AmountError, parse_amount


# --------------------------------------------------------------------------- typing amounts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("250", 250),
        ("1,000", 1000),
        ("1_000", 1000),
        (" 42 ", 42),
        ("1k", 1000),
        ("1.5k", 1500),
        ("2K", 2000),
        ("all", 7000),
        ("ALL", 7000),
        ("max", 7000),
        ("half", 3500),
        ("50%", 3500),
        ("100%", 7000),
        ("10 %", 700),
    ],
)
def test_amounts_people_type(text, expected):
    assert parse_amount(text, 7000) == expected


def test_millions_can_be_typed_with_an_m():
    assert parse_amount("0.5m", 10**6) == 500_000
    assert parse_amount("2m", 10**7) == 2_000_000


@pytest.mark.parametrize("text", ["", "   ", "abc", "-5", "0", "1.2.3", "12e3", "1x", "k", "%", "101%", "0%", "x" * 40])
def test_nonsense_amounts_are_refused_with_a_message(text):
    with pytest.raises(AmountError) as error:
        parse_amount(text, 7000)
    assert str(error.value)


def test_you_cant_use_more_than_you_have():
    with pytest.raises(AmountError, match="only have"):
        parse_amount("7001", 7000)
    with pytest.raises(AmountError):
        parse_amount("all", 0)
    with pytest.raises(AmountError):
        parse_amount("5", 0)


def test_minimum_and_maximum_are_enforced_and_all_stops_at_the_maximum():
    with pytest.raises(AmountError, match="smallest"):
        parse_amount("5", 1000, minimum=10)
    with pytest.raises(AmountError, match="biggest"):
        parse_amount("600", 1000, maximum=500)
    assert parse_amount("all", 1000, maximum=500) == 500
    assert parse_amount("half", 1000, maximum=300) == 300
    assert parse_amount("100%", 1000, maximum=500) == 500
    with pytest.raises(AmountError):
        parse_amount("half", 1, minimum=1)  # half of 1 rounds down to 0


def test_a_huge_number_is_refused_not_crashed_on():
    with pytest.raises(AmountError):
        parse_amount("9" * 19, 10**12)


# --------------------------------------------------------------------------- levels, daily


def test_the_level_bonus_goes_from_x1_to_x2():
    assert eco.level_multiplier(0) == 1.0
    assert eco.level_multiplier(50) == 1.5
    assert eco.level_multiplier(100) == 2.0
    assert eco.level_multiplier(500) == 2.0
    assert eco.level_multiplier(-5) == 1.0


def test_daily_streaks():
    day = 24 * 3600
    assert eco.next_streak(0, 0, 1000) == 1  # first ever
    assert eco.next_streak(3, 1000, 1000 + day) == 4  # next day
    assert eco.next_streak(3, 1000, 1000 + 2 * day) == 4  # exactly 48h still counts
    assert eco.next_streak(3, 1000, 1000 + 2 * day + 1) == 1  # missed it
    assert eco.next_streak(5, 1000, 500) == 1  # a clock going backwards doesn't build a streak


def test_daily_reward_grows_with_streak_and_level_but_the_streak_bonus_stops():
    assert eco.daily_reward(1, 0) == 200
    assert eco.daily_reward(2, 0) == 225
    assert eco.daily_reward(30, 0) == 200 + 25 * 29
    assert eco.daily_reward(500, 0) == eco.daily_reward(30, 0)
    assert eco.daily_reward(0, 0) == 200
    assert eco.daily_reward(1, 100) == 400
    assert eco.daily_reward(10, 40) > eco.daily_reward(10, 0)


# --------------------------------------------------------------------------- work


def test_jobs_unlock_with_level_and_pay_more_the_higher_they_are():
    assert [job.key for job in eco.unlocked_jobs(0)] == ["pizza", "janitor"]
    assert len(eco.unlocked_jobs(100)) == len(eco.JOBS)
    levels = [job.min_level for job in eco.JOBS]
    assert levels == sorted(levels)
    for job in eco.JOBS:
        assert 0 < job.low < job.high
        assert all("{pay}" in line for line in job.lines)
    assert eco.JOBS_BY_KEY["ceo"].low > eco.JOBS_BY_KEY["pizza"].high


def test_work_pay_varies_and_stays_inside_the_range():
    job = eco.JOBS_BY_KEY["pizza"]
    rng = random.Random(11)
    pays = [eco.work(job, 0, rng) for _ in range(2000)]
    assert len({p.pay for p in pays}) > 30  # genuinely variable
    for result in pays:
        assert job.low <= result.base <= job.high
        ceiling = job.high * (1 + eco.LUCKY_BONUS)
        assert job.low <= result.pay <= ceiling
        assert result.lucky or result.pay == result.base
    lucky = sum(p.lucky for p in pays) / len(pays)
    assert 0.06 < lucky < 0.14


def test_work_pays_more_at_a_higher_level():
    job = eco.JOBS_BY_KEY["chef"]
    plain = [eco.work(job, 0, random.Random(5)).pay for _ in range(1)]
    high = [eco.work(job, 100, random.Random(5)).pay for _ in range(1)]
    assert high[0] == plain[0] * 2


def test_work_story_mentions_the_pay():
    result = eco.work(eco.JOBS_BY_KEY["coder"], 0, random.Random(1))
    assert eco.coins(result.pay) in result.story(random.Random(2))


# --------------------------------------------------------------------------- robbing


def test_every_place_has_sensible_numbers():
    chances = [place.chance for place in eco.PLACES]
    assert chances == sorted(chances, reverse=True)  # the riskier, the lower the chance
    for place in eco.PLACES:
        assert 0 < place.chance < 1
        assert place.low <= place.high and place.fine_low <= place.fine_high
        assert place.needs == place.fine_high  # you can always pay the worst fine
        assert place.chance_percent == round(place.chance * 100)
        assert "{amount}" in place.win_lines[0] and "{amount}" in place.lose_lines[0]
    loot = [place.high for place in eco.PLACES]
    assert loot == sorted(loot)


def test_no_place_is_a_money_pit_or_a_free_lunch():
    for place in eco.PLACES:
        expected = place.chance * (place.low + place.high) / 2 - (1 - place.chance) * (place.fine_low + place.fine_high) / 2
        assert -1 <= expected / ((place.low + place.high) / 2) <= 1
        assert expected > -0.1 * place.high  # risky, but not a guaranteed loss


@pytest.mark.parametrize("place", eco.PLACES, ids=lambda p: p.key)
def test_robbing_a_place_works_about_as_often_as_promised(place):
    rng = random.Random(2024)
    trials = 6000
    results = [eco.rob_place(place, rng) for _ in range(trials)]
    wins = [r for r in results if r.success]
    assert abs(len(wins) / trials - place.chance) < 0.03
    assert all(place.low <= r.amount <= place.high for r in wins)
    assert all(place.fine_low <= r.amount <= place.fine_high for r in results if not r.success)


def test_robbing_a_person_has_rules():
    assert "at least" in eco.rob_player_problem(5000, 10)  # robber too poor
    assert "not worth" in eco.rob_player_problem(10, 5000)  # victim too poor
    assert eco.rob_player_problem(eco.ROB_PLAYER_MIN_VICTIM, eco.ROB_PLAYER_MIN_ROBBER) is None


def test_robbing_a_person_takes_a_share_and_failing_costs_a_share():
    rng = random.Random(99)
    victim, robber = 10_000, 4_000
    outcomes = [eco.rob_player(victim, robber, rng) for _ in range(4000)]
    wins = [o for o in outcomes if o.success]
    losses = [o for o in outcomes if not o.success]
    assert abs(len(wins) / len(outcomes) - eco.ROB_PLAYER_CHANCE) < 0.03
    assert all(1000 <= o.amount <= 3000 for o in wins)  # 10-30% of 10,000
    assert all(600 <= o.amount <= 1200 for o in losses)  # 15-30% of 4,000


def test_robbery_amounts_never_exceed_what_exists():
    rng = random.Random(4)
    for _ in range(500):
        outcome = eco.rob_player(250, 300, rng)
        assert 1 <= outcome.amount <= (250 if outcome.success else 300)
    rich = [eco.rob_player(10**9, 300, random.Random(i)) for i in range(200)]
    assert all(o.amount <= eco.ROB_STEAL_CAP for o in rich if o.success)


def test_coins_formatting():
    assert eco.coins(1234567) == "🪙 1,234,567"
