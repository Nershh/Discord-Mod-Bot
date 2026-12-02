"""Pure logic for random tournament brackets (no Discord objects, so it is easy to unit test)."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

MIN_ENTRANTS = 2
MAX_ENTRANTS = 64
MAX_NAME_LENGTH = 40


class BracketError(ValueError):
    """Something is wrong with the list of names. The message is safe to show to the member."""


_SPLIT = re.compile(r"[,;\n\r]+")


def parse_names(text: str) -> list[str]:
    """Names separated by commas, semicolons or new lines. Blank entries are ignored."""
    names = [" ".join(part.split()) for part in _SPLIT.split(text or "")]
    names = [name for name in names if name]
    if len(names) < MIN_ENTRANTS:
        raise BracketError(f"I need at least {MIN_ENTRANTS} names, separated by commas. Example: `Sam, Alex, Jo, Max`.")
    if len(names) > MAX_ENTRANTS:
        raise BracketError(f"That's {len(names)} names. {MAX_ENTRANTS} is the most I can fit in one bracket.")
    too_long = [name for name in names if len(name) > MAX_NAME_LENGTH]
    if too_long:
        raise BracketError(f"Names can be at most {MAX_NAME_LENGTH} characters. Too long: **{too_long[0][:60]}…**")
    seen: dict[str, str] = {}
    for name in names:
        key = name.casefold()
        if key in seen:
            raise BracketError(f"**{name}** is in the list twice. Give each entrant a different name (for example `Sam 1`, `Sam 2`).")
        seen[key] = name
    return names


def seed_order(size: int) -> list[int]:
    """The classic bracket layout: with 8 slots it's 1v8, 4v5, 2v7, 3v6 - so the top seeds meet as late as possible."""
    if size < 2 or size & (size - 1):
        raise ValueError("size must be a power of two, at least 2")
    order = [1, 2]
    while len(order) < size:
        total = len(order) * 2 + 1
        order = [seed for pair in zip(order, [total - s for s in order], strict=True) for seed in pair]
    return order


def round_name(players: int) -> str:
    """Name of the round with this many players still in it."""
    return {2: "Final", 4: "Semi-finals", 8: "Quarter-finals"}.get(players, f"Round of {players}")


@dataclass(frozen=True, slots=True)
class Match:
    number: int
    a: str
    b: str | None  # None: `a` has a bye and goes straight through


@dataclass(frozen=True, slots=True)
class Bracket:
    entrants: list[str]  # in the random order they were drawn (seed 1 first)
    size: int  # next power of two
    first_round: list[Match]

    @property
    def byes(self) -> int:
        return self.size - len(self.entrants)

    @property
    def rounds(self) -> list[tuple[str, int]]:
        """[(round name, number of matches)] from the first round to the final."""
        result = []
        players = self.size
        while players >= 2:
            result.append((round_name(players), players // 2))
            players //= 2
        return result


def make_bracket(names: list[str], rng: random.Random) -> Bracket:
    if not MIN_ENTRANTS <= len(names) <= MAX_ENTRANTS:
        raise BracketError(f"A bracket needs between {MIN_ENTRANTS} and {MAX_ENTRANTS} entrants.")
    drawn = list(names)
    rng.shuffle(drawn)
    size = 1
    while size < len(drawn):
        size *= 2
    order = seed_order(size)
    matches = []
    for index in range(0, size, 2):
        high, low = order[index], order[index + 1]  # seeds, 1-based
        first = drawn[high - 1]  # the better seed always exists: byes are only ever the highest numbers
        second = drawn[low - 1] if low <= len(drawn) else None
        matches.append(Match(index // 2 + 1, first, second))
    return Bracket(drawn, size, matches)


def match_line(match: Match, escape=lambda text: text) -> str:
    if match.b is None:
        return f"`{match.number:>2}.` {escape(match.a)} — *bye, goes through*"
    return f"`{match.number:>2}.` {escape(match.a)} **vs** {escape(match.b)}"


def first_round_lines(bracket: Bracket, escape=lambda text: text) -> list[str]:
    return [match_line(match, escape) for match in bracket.first_round]
