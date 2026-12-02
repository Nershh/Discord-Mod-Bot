"""Ban evasion, the thinking part: does a member who just joined look like somebody who was banned? No Discord and no database in here.

Nothing here decides anything: the cog only tells the staff, who look and decide. So the rules lean towards "worth a look".
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, Sequence

SIMILAR = 0.86  # how alike two names must be (1.0 is the same)
MIN_NAME = 4  # shorter names (after tidying) only count when they are exactly the same: "Al" and "Ali" are not the same person
NEW_ACCOUNT_DAYS = 7  # an account younger than this is "brand new"
RIGHT_AFTER = 1800  # seconds: a ban this recent makes a brand-new account who joins worth a look
LOOKALIKES = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i", "|": "l"})


def tidy(name: str) -> str:
    """A name with the disguises taken off: no accents, no capitals, no spaces or marks, and look-alike digits turned into letters."""
    text = unicodedata.normalize("NFKD", name or "").casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).translate(LOOKALIKES)
    return re.sub(r"[^a-z0-9Ͱ-ϿЀ-ӿ぀-ヿ一-鿿가-힯]", "", text)


def _forms(name: str) -> tuple[str, str]:
    """The tidied name, and the tidied name without the number or marks people tack on the end (Bob_1234 -> bob)."""
    return tidy(name), tidy(re.sub(r"[\d_\-.\s]+$", "", name or ""))


def _alike(x: str, y: str) -> bool:
    if min(len(x), len(y)) < MIN_NAME:
        return False
    if x == y or SequenceMatcher(None, x, y).ratio() >= SIMILAR:
        return True
    short, long = sorted((x, y), key=len)
    return len(short) >= 6 and short in long and len(short) / len(long) >= 0.6  # xXDarkLordXx still holds DarkLord


def names_alike(first: str, second: str) -> bool:
    """True when two names are the same person's name with a few changes (a number on the end, a swapped letter, different capitals)."""
    (a, a_bare), (b, b_bare) = _forms(first), _forms(second)
    if not a or not b:
        return False
    if a == b:
        return len(a) >= 3
    return _alike(a, b) or _alike(a_bare, b_bare)


def avatar_same(first: str | None, second: str | None) -> bool:
    return bool(first) and first == second


def split_names(stored: str) -> list[str]:
    return [line for line in (stored or "").split("\n") if line.strip()]


@dataclass(frozen=True)
class Mark:
    """What a banned person looked like when they were banned."""

    guild_id: int
    user_id: int
    names: tuple[str, ...]
    avatar: str
    banned_at: int


@dataclass(frozen=True)
class Finding:
    kind: str  # "avatar", "name" or "new"
    mark: Mark | None
    text: str


def marks_from_rows(rows: Iterable[dict]) -> list[Mark]:
    return [Mark(r["guild_id"], r["user_id"], tuple(split_names(r["names"])), r.get("avatar") or "", int(r["banned_at"])) for r in rows]


def judge(names: Sequence[str], avatar: str | None, created_at: float, now: float, marks: Sequence[Mark], last_ban_here: int | None,
          member_id: int = 0) -> list[Finding]:
    """What is worth a look about somebody who just joined. `names` are the ones they go by (username, display name), `avatar` is the hash of
    their profile picture ("" for the default one), `created_at` when the account was made, `last_ban_here` when this server last banned somebody."""
    findings: list[Finding] = []
    seen: set[tuple[str, int]] = set()
    for mark in marks:
        if mark.user_id == member_id:
            continue  # the same account is not "evading"
        if avatar_same(avatar, mark.avatar) and ("avatar", mark.user_id) not in seen:
            seen.add(("avatar", mark.user_id))
            findings.append(Finding("avatar", mark, "the same profile picture"))
        if ("name", mark.user_id) not in seen:
            for mine in names:
                alike = next((theirs for theirs in mark.names if names_alike(mine, theirs)), None)
                if alike is not None:
                    seen.add(("name", mark.user_id))
                    findings.append(Finding("name", mark, f"a name like “{alike}”" if tidy(alike) != tidy(mine) else f"the same name (“{alike}”)"))
                    break
    age_days = (now - created_at) / 86400 if created_at else 9999.0
    if last_ban_here is not None and 0 <= now - last_ban_here <= RIGHT_AFTER and age_days < NEW_ACCOUNT_DAYS:
        findings.append(Finding("new", None, f"an account only {max(age_days, 0):.1f} days old that joined right after a ban"))
    return findings
