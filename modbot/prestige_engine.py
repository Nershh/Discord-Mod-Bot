"""Prestige: what a member gets for going past level 100, as plain numbers (no Discord, no database).

Level 100 is the top of the level list. Past it there is one more climb, the size of a "level 101": when a member has earned that much
extra XP they **prestige**. Their level starts again from the bottom and they keep a prestige count. Every prestige adds
`PERCENT_PER_PRESTIGE` percent to the XP they earn and to the coins the bot pays them for jobs, quests, heists and the like
(never to gambling winnings or to coins that other members pay them, which would change the published odds or just move coins around).

A prestiged member counts as level 100 for everything that unlocks with level (the jobs, the daily bonus), so prestiging is never a step down.
"""

from __future__ import annotations

from . import xp_engine

MAX_LEVEL = xp_engine.MAX_LEVEL
PERCENT_PER_PRESTIGE = 10
# The size of the climb past level 100: the same curve as every other level, carried on one more step.
PRESTIGE_XP = 50 + 15 * MAX_LEVEL + 2 * MAX_LEVEL * MAX_LEVEL
# All the XP of one lap: from nothing up to level 100, then the climb past it.
CYCLE_XP = xp_engine.total_xp_for_level(MAX_LEVEL) + PRESTIGE_XP
MAX_AT_ONCE = 1000  # a staff member handing out millions of XP at once can't make this loop forever


def bonus_percent(prestige: int) -> int:
    """The boost a member has: 0 without prestige, 10 after one, 20 after two ..."""
    return PERCENT_PER_PRESTIGE * max(0, int(prestige))


def extra(amount: int, prestige: int) -> int:
    """How much more than `amount` the prestige boost adds (rounded to the nearest whole number, halves up). Never negative."""
    if amount <= 0 or prestige <= 0:
        return 0
    return (amount * bonus_percent(prestige) + 50) // 100


def boosted(amount: int, prestige: int) -> int:
    return amount + extra(amount, prestige)


def cycles(xp: int) -> tuple[int, int]:
    """(how many times this much XP prestiges, the XP that is left over afterwards)."""
    xp = max(0, int(xp))
    times = min(xp // CYCLE_XP, MAX_AT_ONCE)
    return times, xp - times * CYCLE_XP


def toward_prestige(xp: int) -> tuple[int, int, float]:
    """(XP earned past level 100, the XP the climb needs, how far along it is from 0.0 to 1.0). Zero progress below level 100."""
    into = max(0, int(xp) - xp_engine.total_xp_for_level(MAX_LEVEL))
    into = min(into, PRESTIGE_XP)
    return into, PRESTIGE_XP, into / PRESTIGE_XP


def effective_level(level: int, prestige: int) -> int:
    """The level that jobs, bonuses and badges go by: a prestiged member keeps level 100's perks."""
    return MAX_LEVEL if prestige > 0 else level


def label(prestige: int) -> str:
    return f"✨ Prestige {prestige}"
