"""Pure logic for looking-for-group posts and random teams (no Discord objects, so it is easy to unit test)."""

from __future__ import annotations

import random
from typing import Sequence, TypeVar

T = TypeVar("T")

MIN_SIZE = 2
MAX_SIZE = 25
MAX_GAME = 60
MAX_NOTE = 200
DEFAULT_HOURS = 2
MAX_HOURS = 24
MAX_OPEN_PER_MEMBER = 2
MAX_TEAMS = 10


def split_teams(people: Sequence[T], count: int, rng: random.Random) -> list[list[T]]:
    """Deal people into `count` random teams whose sizes differ by at most one.

    There are never more teams than people, and never fewer than one.
    """
    pool = list(people)
    rng.shuffle(pool)
    count = max(1, min(count, len(pool))) if pool else 1
    teams: list[list[T]] = [[] for _ in range(count)]
    for index, person in enumerate(pool):
        teams[index % count].append(person)
    return teams


def team_lines(teams: Sequence[Sequence[int]]) -> list[str]:
    return [f"**Team {number}** ({len(team)}): " + ", ".join(f"<@{user_id}>" for user_id in team) for number, team in enumerate(teams, start=1)]


def spots_text(joined: int, size: int) -> str:
    left = size - joined
    if left <= 0:
        return "Full!"
    return f"{left} spot{'s' if left != 1 else ''} left"
