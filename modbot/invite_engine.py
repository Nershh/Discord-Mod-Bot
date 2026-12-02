"""Invite tracking, the thinking part: which invite did a new member use? Discord does not say, so the bot compares how often each invite
had been used before and after the join. No Discord and no database in here.

This is a good guess, not a proof: two people joining in the same second, an invite that used up its last use, the server's custom link,
and joins while the bot was off are the cases where it can only say "I couldn't tell".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Collection, Iterable, Mapping


@dataclass(frozen=True)
class Snap:
    code: str
    uses: int
    max_uses: int  # 0 = no limit
    inviter_id: int  # 0 = not known (the server's own link has no inviter)


@dataclass(frozen=True)
class Result:
    code: str
    inviter_id: int
    certain: bool
    note: str  # a sentence for the website when it is not certain


def snapshot(invites: Iterable[Any]) -> dict[str, Snap]:
    """Turn discord.py's Invite objects into plain numbers."""
    out: dict[str, Snap] = {}
    for invite in invites:
        inviter = getattr(invite, "inviter", None)
        out[invite.code] = Snap(invite.code, int(invite.uses or 0), int(invite.max_uses or 0), int(getattr(inviter, "id", 0) or 0))
    return out


def attribute(before: Mapping[str, Snap], after: Mapping[str, Snap], gone: Collection[str] = ()) -> Result:
    """Which invite did the person who just joined use? `gone` are the invites that were deleted just now (an invite with a limit is deleted
    when its last use is taken, so it is missing from `after`)."""
    candidates: list[Snap] = []
    for code, now in after.items():
        was = before.get(code)
        if was is None:
            if now.uses > 0:
                candidates.append(now)  # made and used since the last look
        elif now.uses > was.uses:
            candidates.append(now)
    for code in gone:
        was = before.get(code)
        if was is not None and code not in after and was.max_uses and was.uses + 1 >= was.max_uses:
            candidates.append(Snap(code, was.uses + 1, was.max_uses, was.inviter_id))
    if len(candidates) == 1:
        only = candidates[0]
        return Result(only.code, only.inviter_id, True, "")
    if not candidates:
        return Result("", 0, False, "no invite was used that I could see (the server's custom link, Server Discovery, or the bot was off)")
    return Result("", 0, False, f"{len(candidates)} invites were used at the same moment, so I can't tell which one this person used")
