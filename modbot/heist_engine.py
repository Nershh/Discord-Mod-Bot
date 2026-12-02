"""Pure rules for /casino heist: a team robbery where everybody puts in the same fee (no Discord objects, no database)."""

from __future__ import annotations

import random

MIN_CREW = 3
MAX_CREW = 10
JOIN_SECONDS = 60
MIN_FEE = 10
MAX_FEE = 1_000_000

# crew size -> (chance of success in percent, what each member gets back in percent of their fee)
# A bigger crew is a safer job but pays less. Every row returns less than the fee on average (see expected_return),
# so, like the casino, it is a gamble you lose slowly if you keep at it.
ODDS: dict[int, tuple[int, int]] = {
    3: (40, 220),
    4: (44, 210),
    5: (48, 195),
    6: (52, 180),
    7: (55, 170),
    8: (58, 160),
    9: (60, 155),
    10: (62, 150),
}

WIN_LINES = (
    "The crew slipped past the guards and cracked the vault!",
    "A perfect job. The getaway van was already running.",
    "Smooth! Nobody even noticed the missing gold.",
)
LOSE_LINES = (
    "The alarm went off and the guards caught the whole crew!",
    "Somebody sneezed at the wrong moment. The police were waiting outside.",
    "The vault was empty. Somebody tipped off the bank!",
)


def odds(crew: int) -> tuple[int, int]:
    """(chance of success in percent, payout in percent of the fee) for a crew of this size."""
    return ODDS[max(MIN_CREW, min(crew, MAX_CREW))]


def expected_return(crew: int) -> float:
    """What a member gets back on average for every coin they put in (always under 1)."""
    chance, payout = odds(crew)
    return chance * payout / 10_000


def payout(fee: int, crew: int) -> int:
    """What each member gets if the job works (their fee included)."""
    return fee * odds(crew)[1] // 100


def succeeds(rng: random.Random, crew: int) -> bool:
    return rng.randrange(100) < odds(crew)[0]


def odds_lines() -> list[str]:
    return [f"**{crew} people** — {chance}% chance · pays {payout_pct}% of the fee" for crew, (chance, payout_pct) in ODDS.items()]
