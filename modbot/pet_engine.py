"""Pure rules for /pet: species, hunger and fun that fade with time, levels, and the bonus a happy pet adds to /sell."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

MAX_LEVEL = 20
FOOD_HOURS = 48  # a full pet is hungry after this long without food
FUN_HOURS = 24  # ...and bored after this long without play
READY_BELOW = 90  # a pet can be fed / played with again once its bar has dropped under this (about every 5 / 2.5 hours)
FEED_COST = 50
FEED_XP = 20
PLAY_XP = 15
MAX_NAME = 20
XP_PER_STEP = 50  # level n needs XP_PER_STEP * (n - 1)^2 in total
BONUS_HEAD_START = 4  # a new pet already adds 5/24 of its top bonus; it grows to the full amount at level 20


@dataclass(frozen=True)
class Species:
    key: str
    name: str
    emoji: str
    price: int
    cap_bp: int  # the most it can add to /sell, in hundredths of a percent (600 = 6%), reached at level 20
    sound: str


SPECIES = (
    Species("goldfish", "Goldfish", "🐟", 500, 300, "blub blub"),
    Species("hamster", "Hamster", "🐹", 1_000, 400, "squeak"),
    Species("rabbit", "Rabbit", "🐰", 1_500, 500, "thump thump"),
    Species("cat", "Cat", "🐱", 2_500, 600, "meow"),
    Species("dog", "Dog", "🐶", 2_500, 600, "woof"),
    Species("parrot", "Parrot", "🦜", 4_000, 800, "squawk"),
    Species("fox", "Fox", "🦊", 6_000, 900, "yip yip"),
    Species("dragon", "Dragon", "🐉", 25_000, 1000, "ROAR"),
)
BY_KEY = {species.key: species for species in SPECIES}


def find_species(text: str | None) -> Species | None:
    wanted = (text or "").strip().casefold()
    return BY_KEY.get(wanted) or next((s for s in SPECIES if s.name.casefold() == wanted), None)


# --------------------------------------------------------------------------- levels


def xp_for_level(level: int) -> int:
    """Total XP needed to be this level (level 1 needs none)."""
    return XP_PER_STEP * (max(level, 1) - 1) ** 2


def level_for(xp: int) -> int:
    return min(MAX_LEVEL, int(math.isqrt(max(xp, 0) // XP_PER_STEP)) + 1)


def progress(xp: int) -> tuple[int, int]:
    """(XP gained towards the next level, XP that level needs). At the top level: (0, 0)."""
    level = level_for(xp)
    if level >= MAX_LEVEL:
        return 0, 0
    return xp - xp_for_level(level), xp_for_level(level + 1) - xp_for_level(level)


# --------------------------------------------------------------------------- needs that fade with time


def current(value: int, at: int, now: int, hours: int) -> int:
    """A 0-100 bar as it is now: it was `value` at time `at` and drains to 0 over `hours` (whole numbers only, so it is exact)."""
    lost = -((-max(now - at, 0) * 100) // (hours * 3600))  # rounded up: a bar shows 99 the moment it starts to drain
    return max(0, value - lost)


def food_now(pet: dict, now: int) -> int:
    return current(pet["food"], pet["food_at"], now, FOOD_HOURS)


def fun_now(pet: dict, now: int) -> int:
    return current(pet["fun"], pet["fun_at"], now, FUN_HOURS)


def can_feed(pet: dict, now: int) -> bool:
    return food_now(pet, now) < READY_BELOW


def can_play(pet: dict, now: int) -> bool:
    return fun_now(pet, now) < READY_BELOW


def seconds_until_ready(value: int, at: int, now: int, hours: int) -> int:
    """How long until a bar that was `value` at time `at` has drained under READY_BELOW (0 when it already has)."""
    if value < READY_BELOW:
        return 0
    needed = ((value - READY_BELOW) * hours * 3600) // 100 + 1  # the first whole second at which it is under
    return max(0, needed - max(now - at, 0))


def mood(food: int, fun: int) -> str:
    if food <= 0:
        return "😫 Starving"
    if fun <= 0:
        return "😢 Lonely"
    if food < 25:
        return "🥺 Hungry"
    if fun < 25:
        return "😐 Bored"
    return "😊 Happy"


def bar(value: int, width: int = 10) -> str:
    filled = round(max(0, min(value, 100)) * width / 100)
    return "█" * filled + "░" * (width - filled)


# --------------------------------------------------------------------------- the bonus


def bonus_bp(species_key: str, xp: int, food: int, fun: int) -> int:
    """How much the pet adds to what you sell, in hundredths of a percent. Zero while it is starving or lonely."""
    species = BY_KEY.get(species_key)
    if species is None or food <= 0 or fun <= 0:
        return 0
    return species.cap_bp * (BONUS_HEAD_START + level_for(xp)) // (BONUS_HEAD_START + MAX_LEVEL)


def bonus_for(pet: dict | None, total: int, now: int) -> int:
    """The extra coins a pet adds to a sale of `total` coins."""
    if not pet or total <= 0:
        return 0
    return total * bonus_bp(pet["species"], pet["xp"], food_now(pet, now), fun_now(pet, now)) // 10_000


def percent_text(bp: int) -> str:
    return f"{bp / 100:.1f}%".replace(".0%", "%")


# --------------------------------------------------------------------------- names

_SPACES = re.compile(r"\s+")


def clean_name(text: str | None, default: str) -> str:
    """A pet name: one line, no pings, at most MAX_NAME letters. Falls back to the default when nothing is left."""
    cleaned = _SPACES.sub(" ", (text or "").replace("@", "").replace("<", "").replace(">", "")).strip()
    cleaned = "".join(char for char in cleaned if char.isprintable())[:MAX_NAME].strip()
    return cleaned or default
