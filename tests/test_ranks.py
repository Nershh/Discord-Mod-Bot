"""Where roles sit in the list: the pure planning helpers behind /setup's role order."""

from dataclasses import dataclass

import pytest

from modbot.ranks import new_positions, plan_role_order, rank_key


@dataclass(eq=False)
class R:
    name: str
    position: int
    id: int = 0

    def __repr__(self) -> str:
        return self.name


def roles(*names: str) -> list[R]:
    """Roles named top to bottom, with positions counting down to 1 (like a server without gaps)."""
    return [R(name, len(names) - index) for index, name in enumerate(names)]


def names(plan) -> list[str]:
    return [r.name for r in plan]


class TestPlanRoleOrder:
    def test_head_goes_first_and_tail_last_with_the_rest_kept_in_between(self):
        a, b, c, d, e, f = roles("vip", "member", "owner", "artist", "staff", "gamer")
        plan = plan_role_order([a, b, c, d, e, f], head=[c, e], tail=[b, f])
        assert names(plan) == ["owner", "staff", "vip", "artist", "member", "gamer"]

    def test_the_head_and_tail_keep_the_order_they_were_given_in(self):
        a, b, c, d = roles("a", "b", "c", "d")
        plan = plan_role_order([a, b, c, d], head=[d, c], tail=[b, a])
        assert names(plan) == ["d", "c", "b", "a"]

    def test_the_rest_keeps_its_current_order(self):
        movable = roles("x1", "x2", "x3", "x4", "x5")
        plan = plan_role_order(movable, head=[movable[3]], tail=[movable[0]])
        assert names(plan) == ["x4", "x2", "x3", "x5", "x1"]

    def test_missing_roles_are_skipped(self):
        a, b = roles("a", "b")
        assert names(plan_role_order([a, b], head=[None, b], tail=[None])) == ["b", "a"]

    def test_roles_the_bot_cannot_move_are_ignored(self):
        a, b, stuck = roles("a", "b", "stuck")
        plan = plan_role_order([a, b], head=[stuck], tail=[stuck])
        assert names(plan) == ["a", "b"]

    def test_a_role_in_both_lists_goes_first_only(self):
        a, b, c = roles("a", "b", "c")
        plan = plan_role_order([a, b, c], head=[c], tail=[c, a])
        assert names(plan) == ["c", "b", "a"]

    def test_a_role_listed_twice_appears_once(self):
        a, b, c = roles("a", "b", "c")
        assert names(plan_role_order([a, b, c], head=[c, c], tail=[a, a])) == ["c", "b", "a"]

    def test_nothing_to_arrange_changes_nothing(self):
        a, b, c = roles("a", "b", "c")
        assert plan_role_order([a, b, c], head=[], tail=[]) == [a, b, c]
        assert plan_role_order([], head=[a], tail=[b]) == []

    def test_the_input_is_not_changed(self):
        movable = roles("a", "b", "c")
        before = list(movable)
        plan_role_order(movable, head=[movable[2]], tail=[])
        assert movable == before


class TestNewPositions:
    def test_a_tidy_list_needs_no_moves(self):
        plan = roles("a", "b", "c")
        assert new_positions(plan) == {}

    def test_roles_swap_among_the_places_they_already_hold(self):
        a, b, c = roles("a", "b", "c")  # a=3, b=2, c=1
        plan = [c, a, b]
        changes = new_positions(plan)
        assert changes == {c: 3, a: 2, b: 1}

    def test_only_the_roles_that_move_are_sent(self):
        a, b, c, d = roles("a", "b", "c", "d")  # 4, 3, 2, 1
        changes = new_positions([a, c, b, d])
        assert changes == {c: 3, b: 2}

    def test_gaps_in_the_list_are_kept_so_other_roles_stay_put(self):
        top, middle, low = R("top", 40), R("mid", 12), R("low", 3)
        # a role of someone else sits at 20 and 7: those places are never used
        changes = new_positions([low, top, middle])
        assert changes == {low: 40, top: 12, middle: 3}
        assert set(changes.values()) <= {40, 12, 3}

    def test_the_result_never_reuses_a_place_twice(self):
        plan = [R("e", 5), R("a", 9), R("c", 7), R("d", 6), R("b", 8)]
        changes = new_positions(plan)
        final = {r: changes.get(r, r.position) for r in plan}
        assert sorted(final.values()) == [5, 6, 7, 8, 9]
        assert [r.name for r in sorted(plan, key=lambda r: -final[r])] == ["e", "a", "c", "d", "b"]

    def test_two_roles_sharing_a_place_are_numbered_afresh(self):
        a, b, c = R("a", 4), R("b", 4), R("c", 2)
        changes = new_positions([c, a, b])
        final = {r: changes.get(r, r.position) for r in (a, b, c)}
        assert len(set(final.values())) == 3
        assert final[c] > final[a] > final[b]

    def test_roles_sharing_a_place_are_numbered_below_the_ceiling(self):
        a, b, c = R("a", 1), R("b", 1), R("c", 1)  # every new role was handed place 1
        changes = new_positions([a, b, c], ceiling=40)
        assert [changes[r] for r in (a, b, c)] == [39, 38, 37]  # just under the bot's own role, best first

    def test_a_place_level_with_the_ceiling_is_never_handed_out(self):
        a, b = R("a", 40), R("b", 7)  # a sits level with the bot's own role (40)
        changes = new_positions([b, a], ceiling=40)
        assert [changes.get(r, r.position) for r in (b, a)] == [39, 38]

    def test_places_under_the_ceiling_are_used_as_they_are(self):
        a, b = R("a", 30), R("b", 7)
        assert new_positions([b, a], ceiling=40) == {b: 30, a: 7}

    def test_without_room_under_the_ceiling_the_numbers_start_from_the_count(self):
        a, b, c = R("a", 1), R("b", 1), R("c", 1)
        changes = new_positions([a, b, c], ceiling=3)  # not enough room under 3
        assert [changes.get(r, r.position) for r in (a, b, c)] == [3, 2, 1]

    def test_the_result_is_listed_lowest_place_first_like_discord_py_sends_it(self):
        a, b, c, d = roles("a", "b", "c", "d")  # 4, 3, 2, 1
        changes = new_positions([d, c, b, a])
        assert list(changes.values()) == sorted(changes.values())
        assert list(changes) == [a, b, c, d]  # a moves to 1 first, d moves to 4 last

    def test_renumbering_is_forced_even_when_the_places_are_fine(self):
        a, b, c = roles("a", "b", "c")  # 3, 2, 1 and already in order
        assert new_positions([a, b, c]) == {}
        changes = new_positions([a, b, c], ceiling=40, renumber=True)
        assert [changes[r] for r in (a, b, c)] == [39, 38, 37]

    def test_renumbering_without_a_ceiling_counts_down_from_the_number_of_roles(self):
        a, b, c = R("a", 30), R("b", 20), R("c", 10)
        changes = new_positions([c, b, a], renumber=True)
        assert [changes[r] for r in (c, b, a)] == [3, 2, 1]

    def test_an_empty_plan_needs_nothing(self):
        assert new_positions([]) == {}

    def test_end_to_end_with_plan_role_order(self):
        # the server's current order, top to bottom, scrambled on purpose
        lvl1, owner, vip, menu, staff, member, lvl2 = current = roles("lvl1", "owner", "vip", "menu", "staff", "member", "lvl2")
        plan = plan_role_order(current, head=[owner, staff], tail=[member, lvl2, lvl1, menu])
        assert names(plan) == ["owner", "staff", "vip", "member", "lvl2", "lvl1", "menu"]
        changes = new_positions(plan)
        final = {r: changes.get(r, r.position) for r in current}
        assert [r.name for r in sorted(current, key=lambda r: -final[r])] == names(plan)


@pytest.mark.parametrize("count", [1, 2, 5, 30])
def test_any_size_ends_up_in_exactly_the_planned_order(count):
    movable = roles(*[f"r{i}" for i in range(count)])
    plan = plan_role_order(movable, head=movable[-1:], tail=movable[:1])
    changes = new_positions(plan)
    final = {r: changes.get(r, r.position) for r in movable}
    assert len(set(final.values())) == count
    assert [r.name for r in sorted(movable, key=lambda r: -final[r])] == names(plan)


class TestRankKey:
    def test_a_higher_position_is_higher(self):
        assert rank_key(R("high", 9, id=5)) > rank_key(R("low", 3, id=1))

    def test_with_the_same_position_the_older_role_is_higher(self):
        older, younger = R("older", 4, id=100), R("younger", 4, id=200)
        assert rank_key(older) > rank_key(younger)  # Discord: equal positions are sorted by id, the smaller id wins

    def test_sorting_by_it_puts_the_best_first(self):
        roles = [R("a", 2, id=1), R("b", 7, id=2), R("c", 7, id=3), R("d", 5, id=4)]
        assert [r.name for r in sorted(roles, key=rank_key, reverse=True)] == ["b", "c", "d", "a"]
