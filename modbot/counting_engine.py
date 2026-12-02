"""The rules of the counting channel, with no Discord objects in them (so they are easy to test).

Members count up together: 1, 2, 3 …  Nobody may say two numbers in a row; someone else has to say the next one.
A wrong number, or a second number in a row, breaks the count and it starts again at 1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

COUNTING_KEY = "counting"

_NUMBER = re.compile(r"[0-9]{1,15}")

# Why a count was broken.
WRONG_NUMBER = "wrong_number"
TWICE_IN_A_ROW = "twice_in_a_row"

RULES = (
    "• Count up by **1** each time: 1, 2, 3 …\n"
    "• **You can't say two numbers in a row.** Wait until somebody else says the next one.\n"
    "• A wrong number breaks the count, and we **start again at 1**.\n"
    "• Only write the number. Chat somewhere else, or after you've counted."
)


def parse_number(text: str | None) -> int | None:
    """The number a message consists of, or None when it is anything else (so people can still chat here)."""
    if not text:
        return None
    cleaned = text.strip()
    if _NUMBER.fullmatch(cleaned) is None:
        return None
    return int(cleaned)


def new_state(channel_id: int) -> dict[str, Any]:
    return {
        "channel_id": channel_id,
        "count": 0,  # the last correct number
        "last_user_id": None,  # who said it
        "last_message_id": None,
        "high_score": 0,
        "breaks": 0,  # how many times the count has been broken
        "note_id": None,  # the pinned "the count was broken" message
        "guide_id": None,  # the pinned rules message
    }


@dataclass(frozen=True, slots=True)
class Verdict:
    """What to do with a number somebody posted."""

    kind: str  # "ok", "broken" or "ignore"
    expected: int = 0  # the number that was needed
    reason: str | None = None  # WRONG_NUMBER or TWICE_IN_A_ROW when broken
    reached: int = 0  # how far the count had got when it broke


def judge(state: dict[str, Any], user_id: int, number: int) -> Verdict:
    """Decide whether `number` from `user_id` continues the count, breaks it, or doesn't matter.

    A wrong number before the first 1 doesn't break anything (there is nothing to lose yet), so it is ignored.
    """
    count = int(state.get("count") or 0)
    expected = count + 1
    twice = state.get("last_user_id") == user_id and count > 0
    if twice:
        return Verdict("broken", expected, TWICE_IN_A_ROW, count)
    if number == expected:
        return Verdict("ok", expected)
    if count == 0:
        return Verdict("ignore", expected)
    return Verdict("broken", expected, WRONG_NUMBER, count)


def apply(state: dict[str, Any], verdict: Verdict, user_id: int, message_id: int | None) -> dict[str, Any]:
    """The new state after a verdict (the input is not changed)."""
    result = dict(state)
    if verdict.kind == "ok":
        result["count"] = verdict.expected
        result["last_user_id"] = user_id
        result["last_message_id"] = message_id
        result["high_score"] = max(int(state.get("high_score") or 0), verdict.expected)
    elif verdict.kind == "broken":
        result["count"] = 0
        result["last_user_id"] = None
        result["last_message_id"] = None
        result["breaks"] = int(state.get("breaks") or 0) + 1
    return result


def broken_text(verdict: Verdict, number: int) -> str:
    """One plain sentence about what went wrong."""
    if verdict.reason == TWICE_IN_A_ROW:
        return f"counted twice in a row (**{number}**). Somebody else has to say **{verdict.expected}**."
    return f"said **{number}**, but the next number was **{verdict.expected}**."
