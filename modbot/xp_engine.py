"""Pure logic for the XP system (no Discord objects, so it is easy to unit test).

Members earn XP for chatting (a random amount, at most once every 45 seconds). XP turns into levels 0-100, and every
level gives coins that grow as the level grows. Some levels also unlock a "cool" role.
"""

from __future__ import annotations

import bisect
import random
from dataclasses import dataclass

MAX_LEVEL = 100
XP_MIN, XP_MAX = 25, 35  # XP per eligible message, before the server's multiplier
COOLDOWN_SECONDS = 45  # a member earns XP from at most one message every 45 seconds
MIN_MESSAGE_LENGTH = 4  # "k", "lol" and other tiny messages don't count
MIN_MULTIPLIER, MAX_MULTIPLIER = 0.1, 10.0

XP_KEY = "xp"  # where the XP settings are stored (kv_config)

# Time in a voice channel (see cogs/xp.py for who counts)
VOICE_XP_PER_MINUTE = 10  # before the server's multiplier; chatting pays about 40 a minute at most
VOICE_MINIMUM_PEOPLE = 2  # nobody earns XP sitting alone

# Where level-up messages go, and what they may say
ANNOUNCE_XP, ANNOUNCE_HERE, ANNOUNCE_CHANNEL, ANNOUNCE_OFF = "xp", "here", "channel", "off"
ANNOUNCE_MODES: tuple[tuple[str, str], ...] = (
    (ANNOUNCE_XP, "In the XP channel (usual)"),
    (ANNOUNCE_HERE, "Where the member was chatting or talking"),
    (ANNOUNCE_CHANNEL, "In one channel you pick"),
    (ANNOUNCE_OFF, "Off: no level-up messages"),
)
ANNOUNCE_TEXT_MAX = 500
ANNOUNCE_PLACEHOLDERS = "{user} {username} {level} {server} {coins}"


def voice_xp(multiplier: float = 1.0) -> int:
    """XP for one minute in voice, before boosts and prestige."""
    return max(1, round(VOICE_XP_PER_MINUTE * clamp_multiplier(multiplier)))


def announce_mode(config: dict) -> str:
    mode = config.get("announce")
    return mode if mode in {m for m, _ in ANNOUNCE_MODES} else ANNOUNCE_XP


# --------------------------------------------------------------------------- the level curve


def xp_needed(level: int) -> int:
    """XP needed to go from `level` to the next one. Gets steeper as you climb; 0 at the maximum level."""
    if level < 0:
        raise ValueError("level can't be negative")
    if level >= MAX_LEVEL:
        return 0
    return 50 + 15 * level + 2 * level * level


def _build_thresholds() -> list[int]:
    totals = [0]
    for level in range(MAX_LEVEL):
        totals.append(totals[-1] + xp_needed(level))
    return totals


_THRESHOLDS = _build_thresholds()  # _THRESHOLDS[n] = total XP needed to reach level n


def total_xp_for_level(level: int) -> int:
    """Total XP a member needs to have reached `level`."""
    return _THRESHOLDS[max(0, min(level, MAX_LEVEL))]


def level_for_xp(xp: int) -> int:
    return min(MAX_LEVEL, bisect.bisect_right(_THRESHOLDS, max(0, xp)) - 1)


@dataclass(frozen=True, slots=True)
class Progress:
    level: int
    into: int  # XP earned since reaching this level
    needed: int  # XP between this level and the next (0 at the maximum)
    fraction: float  # 0.0 - 1.0 of the way to the next level (1.0 at the maximum)

    @property
    def maxed(self) -> bool:
        return self.level >= MAX_LEVEL


def progress(xp: int) -> Progress:
    xp = max(0, xp)
    level = level_for_xp(xp)
    if level >= MAX_LEVEL:
        return Progress(level, xp - total_xp_for_level(level), 0, 1.0)
    into = xp - total_xp_for_level(level)
    needed = xp_needed(level)
    return Progress(level, into, needed, into / needed)


def progress_bar(fraction: float, width: int = 12) -> str:
    filled = max(0, min(width, int(fraction * width)))
    return "█" * filled + "░" * (width - filled)


# --------------------------------------------------------------------------- earning XP


def eligible(content: str) -> bool:
    """Does this message count at all? (Length only; cooldowns and channels are checked elsewhere.)"""
    return len(content.strip()) >= MIN_MESSAGE_LENGTH


def ready(last_gain: float | None, now: float, cooldown: float = COOLDOWN_SECONDS) -> bool:
    return last_gain is None or now - last_gain >= cooldown


def roll_xp(rng: random.Random, multiplier: float = 1.0) -> int:
    return max(1, round(rng.randint(XP_MIN, XP_MAX) * clamp_multiplier(multiplier)))


def clamp_multiplier(value: float) -> float:
    return max(MIN_MULTIPLIER, min(MAX_MULTIPLIER, float(value)))


# --------------------------------------------------------------------------- coins for levelling up


def level_reward(level: int) -> int:
    """Coins paid for reaching `level`. Always more than the level before it."""
    if level < 1:
        return 0
    return 150 + 25 * level + level * level


def rewards_between(old_level: int, new_level: int) -> list[tuple[int, int]]:
    """[(level, coins), ...] for every level above `old_level` up to and including `new_level`."""
    return [(level, level_reward(level)) for level in range(max(0, old_level) + 1, min(new_level, MAX_LEVEL) + 1)]


# --------------------------------------------------------------------------- the cool roles


@dataclass(frozen=True, slots=True)
class Tier:
    level: int  # the level that unlocks it
    emoji: str
    name: str
    color: int

    @property
    def role_name(self) -> str:
        return f"{self.emoji} {self.name}"


LEVEL_TIERS: tuple[Tier, ...] = (
    Tier(1, "🌱", "Newcomer", 0x9BA3AF),
    Tier(5, "⚡", "Rookie", 0x57F287),
    Tier(10, "🔥", "Regular", 0x1ABC9C),
    Tier(15, "🛡️", "Guardian", 0x3498DB),
    Tier(20, "⚔️", "Warrior", 0x5865F2),
    Tier(30, "🏹", "Ranger", 0x9B59B6),
    Tier(40, "🔮", "Mystic", 0xE91E63),
    Tier(50, "💎", "Diamond", 0x00D9FF),
    Tier(60, "👑", "Elite", 0xF1C40F),
    Tier(70, "🌟", "Legend", 0xE67E22),
    Tier(80, "🐉", "Mythic", 0xE74C3C),
    Tier(90, "☄️", "Immortal", 0xFF4D94),
    Tier(100, "🏆", "The One and Only", 0xFFD700),
)


def tier_for_level(level: int) -> Tier | None:
    """The best role a member of this level has earned (None below level 1)."""
    best = None
    for tier in LEVEL_TIERS:
        if tier.level <= level:
            best = tier
    return best


def next_tier(level: int) -> Tier | None:
    for tier in LEVEL_TIERS:
        if tier.level > level:
            return tier
    return None


def tier_index(tier: Tier) -> int:
    return LEVEL_TIERS.index(tier)
