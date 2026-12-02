"""The rules of the counting game: what counts as a number, and when the count breaks."""

import pytest

from modbot import counting_engine as ce


def state(count=0, last=None, high=0, breaks=0):
    s = ce.new_state(10)
    s.update(count=count, last_user_id=last, high_score=high, breaks=breaks)
    return s


class TestParseNumber:
    @pytest.mark.parametrize("text, number", [("1", 1), ("  42 ", 42), ("007", 7), ("1000000", 1000000), ("0", 0)])
    def test_a_bare_number_counts(self, text, number):
        assert ce.parse_number(text) == number

    @pytest.mark.parametrize(
        "text",
        ["", "   ", None, "one", "5 lol", "lol 5", "5!", "-3", "3.5", "1,000", "1 2", "²", "٣", "5\n6", "12345678901234567"],
    )
    def test_anything_else_is_just_chat(self, text):
        assert ce.parse_number(text) is None


class TestJudge:
    def test_the_next_number_from_somebody_new_continues_the_count(self):
        verdict = ce.judge(state(count=4, last=1), user_id=2, number=5)
        assert (verdict.kind, verdict.expected) == ("ok", 5)

    def test_the_very_first_number_is_1(self):
        assert ce.judge(state(), 1, 1).kind == "ok"

    def test_a_wrong_number_breaks_the_count(self):
        verdict = ce.judge(state(count=4, last=1), 2, 7)
        assert (verdict.kind, verdict.reason, verdict.expected, verdict.reached) == ("broken", ce.WRONG_NUMBER, 5, 4)

    def test_repeating_the_last_number_is_wrong_too(self):
        assert ce.judge(state(count=4, last=1), 2, 4).reason == ce.WRONG_NUMBER

    def test_the_same_person_twice_in_a_row_breaks_it_even_with_the_right_number(self):
        verdict = ce.judge(state(count=4, last=1), 1, 5)
        assert (verdict.kind, verdict.reason, verdict.reached) == ("broken", ce.TWICE_IN_A_ROW, 4)

    def test_twice_in_a_row_wins_over_a_wrong_number(self):
        assert ce.judge(state(count=4, last=1), 1, 99).reason == ce.TWICE_IN_A_ROW

    def test_a_wrong_number_before_the_first_one_is_ignored(self):
        assert ce.judge(state(), 1, 5).kind == "ignore"
        assert ce.judge(state(), 1, 0).kind == "ignore"

    def test_the_person_who_broke_it_may_start_the_new_count(self):
        broken = ce.apply(state(count=4, last=1), ce.judge(state(count=4, last=1), 2, 9), 2, 50)
        assert ce.judge(broken, 2, 1).kind == "ok"


class TestApply:
    def test_a_good_number_moves_the_count_on_and_remembers_who_and_which_message(self):
        before = state(count=4, last=1, high=4)
        after = ce.apply(before, ce.judge(before, 2, 5), 2, 777)
        assert (after["count"], after["last_user_id"], after["last_message_id"], after["high_score"]) == (5, 2, 777, 5)

    def test_the_high_score_only_grows(self):
        before = state(count=2, last=1, high=50)
        assert ce.apply(before, ce.judge(before, 2, 3), 2, 1)["high_score"] == 50

    def test_a_break_starts_over_and_counts_the_break(self):
        before = state(count=9, last=1, high=9, breaks=2)
        after = ce.apply(before, ce.judge(before, 2, 4), 2, 5)
        assert (after["count"], after["last_user_id"], after["last_message_id"], after["breaks"]) == (0, None, None, 3)
        assert after["high_score"] == 9

    def test_ignored_numbers_change_nothing(self):
        before = state()
        assert ce.apply(before, ce.judge(before, 1, 8), 1, 5) == before

    def test_the_old_state_is_not_changed(self):
        before = state(count=3, last=1)
        snapshot = dict(before)
        ce.apply(before, ce.judge(before, 2, 4), 2, 9)
        assert before == snapshot


def test_a_whole_game():
    s = state()
    plays = [(1, 1, "ok"), (2, 2, "ok"), (2, 3, "broken"), (1, 1, "ok"), (3, 2, "ok"), (1, 3, "ok"), (1, 4, "broken")]
    kinds = []
    for user, number, _ in plays:
        verdict = ce.judge(s, user, number)
        kinds.append(verdict.kind)
        s = ce.apply(s, verdict, user, None)
    assert kinds == [p[2] for p in plays]
    assert (s["count"], s["high_score"], s["breaks"]) == (0, 3, 2)


def test_the_text_for_a_broken_count_names_the_number_needed():
    assert "**7**" in ce.broken_text(ce.Verdict("broken", 5, ce.WRONG_NUMBER, 4), 7)
    assert "**5**" in ce.broken_text(ce.Verdict("broken", 5, ce.WRONG_NUMBER, 4), 7)
    twice = ce.broken_text(ce.Verdict("broken", 5, ce.TWICE_IN_A_ROW, 4), 5)
    assert "twice in a row" in twice and "Somebody else" in twice


def test_the_rules_tell_players_what_matters():
    text = ce.RULES.lower()
    assert "start again at 1" in text and "two numbers in a row" in text
