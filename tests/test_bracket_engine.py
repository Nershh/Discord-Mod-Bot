import random

import pytest

from modbot import bracket_engine as br
from modbot.bracket_engine import BracketError, make_bracket, parse_names


# --------------------------------------------------------------------------- reading the names


def test_names_can_be_separated_by_commas_semicolons_or_lines():
    assert parse_names("Sam, Alex,Jo") == ["Sam", "Alex", "Jo"]
    assert parse_names("Sam;Alex;Jo") == ["Sam", "Alex", "Jo"]
    assert parse_names("Sam\nAlex\r\nJo") == ["Sam", "Alex", "Jo"]
    assert parse_names("  Sam  ,, Alex ,\n, Jo ,") == ["Sam", "Alex", "Jo"]
    assert parse_names("Mary   Ann, Bob") == ["Mary Ann", "Bob"]  # inner spaces are tidied up


def test_too_few_or_too_many_names():
    for text in ("", "   ", "Solo", "Solo,", ",,,"):
        with pytest.raises(BracketError, match="at least"):
            parse_names(text)
    names = ", ".join(f"P{i}" for i in range(br.MAX_ENTRANTS))
    assert len(parse_names(names)) == br.MAX_ENTRANTS
    with pytest.raises(BracketError, match="most"):
        parse_names(names + ", extra")


def test_duplicates_are_refused_even_with_different_capitals():
    with pytest.raises(BracketError, match="twice"):
        parse_names("Sam, Alex, sam")
    with pytest.raises(BracketError, match="(?i)alex"):
        parse_names("Alex, Jo, ALEX")


def test_very_long_names_are_refused():
    with pytest.raises(BracketError, match="characters"):
        parse_names("Sam, " + "x" * (br.MAX_NAME_LENGTH + 1))
    assert parse_names("Sam, " + "x" * br.MAX_NAME_LENGTH)


# --------------------------------------------------------------------------- the layout


@pytest.mark.parametrize("size", [2, 4, 8, 16, 32, 64])
def test_seed_order_pairs_the_best_with_the_worst(size):
    order = br.seed_order(size)
    assert sorted(order) == list(range(1, size + 1))
    for index in range(0, size, 2):
        assert order[index] + order[index + 1] == size + 1
    if size >= 4:  # seeds 1 and 2 can only meet in the final
        half = size // 2
        assert {1} <= set(order[:half]) and {2} <= set(order[half:])


def test_seed_order_for_eight_is_the_classic_layout():
    assert br.seed_order(8) == [1, 8, 4, 5, 2, 7, 3, 6]


@pytest.mark.parametrize("size", [0, 1, 3, 6, 12])
def test_seed_order_needs_a_power_of_two(size):
    with pytest.raises(ValueError):
        br.seed_order(size)


# --------------------------------------------------------------------------- drawing a bracket


@pytest.mark.parametrize("count", range(2, 65))
def test_every_entrant_plays_exactly_once_in_round_one(count):
    names = [f"P{i}" for i in range(count)]
    bracket = make_bracket(names, random.Random(count))
    seen = []
    for match in bracket.first_round:
        seen.append(match.a)
        if match.b is not None:
            seen.append(match.b)
    assert sorted(seen) == sorted(names)
    size = 1
    while size < count:
        size *= 2
    assert bracket.size == size
    assert len(bracket.first_round) == size // 2
    assert bracket.byes == size - count
    assert sum(match.b is None for match in bracket.first_round) == bracket.byes
    assert [m.number for m in bracket.first_round] == list(range(1, size // 2 + 1))


def test_a_bye_never_meets_another_bye():
    for count in range(2, 65):
        bracket = make_bracket([f"P{i}" for i in range(count)], random.Random(1))
        assert all(match.a for match in bracket.first_round)


def test_two_entrants_play_a_final_and_three_get_one_bye():
    two = make_bracket(["Sam", "Alex"], random.Random(1))
    assert len(two.first_round) == 1 and two.first_round[0].b is not None
    assert two.rounds == [("Final", 1)]
    three = make_bracket(["Sam", "Alex", "Jo"], random.Random(1))
    assert three.byes == 1
    assert three.rounds == [("Semi-finals", 2), ("Final", 1)]


def test_round_names_and_match_counts():
    bracket = make_bracket([f"P{i}" for i in range(20)], random.Random(1))
    assert bracket.rounds == [("Round of 32", 16), ("Round of 16", 8), ("Quarter-finals", 4), ("Semi-finals", 2), ("Final", 1)]
    assert sum(count for _, count in bracket.rounds) == bracket.size - 1  # a knockout has size-1 matches


def test_the_draw_is_random_but_repeatable_with_the_same_seed():
    names = [f"P{i}" for i in range(16)]
    first = make_bracket(names, random.Random(5))
    again = make_bracket(names, random.Random(5))
    other = make_bracket(names, random.Random(6))
    assert first == again
    assert first.first_round != other.first_round


def test_every_name_can_end_up_anywhere():
    names = ["a", "b", "c", "d", "e", "f", "g", "h"]
    opponents = set()
    for seed in range(300):
        bracket = make_bracket(names, random.Random(seed))
        for match in bracket.first_round:
            if "a" in (match.a, match.b):
                opponents.add(match.b if match.a == "a" else match.a)
    assert opponents == set(names) - {"a"}


def test_byes_go_to_the_first_names_drawn_and_the_input_list_is_untouched():
    names = [f"P{i}" for i in range(5)]
    snapshot = list(names)
    bracket = make_bracket(names, random.Random(3))
    assert names == snapshot
    with_bye = {match.a for match in bracket.first_round if match.b is None}
    assert with_bye == set(bracket.entrants[: bracket.byes])


def test_size_limits():
    with pytest.raises(BracketError):
        make_bracket(["only"], random.Random(1))
    with pytest.raises(BracketError):
        make_bracket([f"P{i}" for i in range(65)], random.Random(1))


def test_match_lines_show_byes_and_can_escape_names():
    bracket = make_bracket(["Sam", "Alex", "Jo"], random.Random(1))
    lines = br.first_round_lines(bracket)
    assert any("bye" in line for line in lines) and any("vs" in line for line in lines)
    shout = br.first_round_lines(bracket, lambda name: name.upper())
    assert any("SAM" in line or "ALEX" in line or "JO" in line for line in shout)
