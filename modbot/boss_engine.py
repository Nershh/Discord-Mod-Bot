"""Pure rules for /boss, the community boss that appears every week (no Discord objects, no database)."""

from __future__ import annotations

import datetime as _dt
import random
from dataclasses import dataclass

ATTACK_COOLDOWN = 3600  # one attack an hour
MIN_HP = 5_000
MAX_HP = 200_000
HP_PER_MEMBER = 200  # a server's boss has this much health for every person in it
MIN_DURATION = 2 * 86400  # a boss that shows up late in the week still stays at least this long
POOL_PERCENT = 50  # when it is beaten, this share of its health is paid out in coins, split by damage
LAST_HIT_PERCENT = 10  # the member who lands the last hit also gets this much of that pool
ESCAPE_PERCENT = 25  # a boss that gets away still pays this share of the pool to those who fought it
LEVEL_CAP_FOR_DAMAGE = 50

_ANCHOR = _dt.date(2026, 1, 5)  # a Monday: weeks are counted from here


@dataclass(frozen=True)
class Boss:
    name: str
    emoji: str
    taunt: str


BOSSES = (
    Boss("Slime King", "🟢", "Blorp! This is MY server now!"),
    Boss("Stone Golem", "🗿", "Nothing can crack my shell…"),
    Boss("Frost Dragon", "🐲", "Winter has come to your chat."),
    Boss("Pirate Captain", "🏴‍☠️", "Hand over the loot, landlubbers!"),
    Boss("Haunted Armor", "👻", "Clank clank… I protect these halls."),
    Boss("Giant Crab", "🦀", "Snip snap! Dinner time!"),
    Boss("Storm Titan", "⛈️", "Feel the thunder!"),
    Boss("Cursed Mummy", "🧟", "Who disturbs my sleep?"),
)


def week_number(now: float) -> int:
    """Which week it is (they start on Monday at midnight, by the bot computer's clock)."""
    return (_dt.datetime.fromtimestamp(now).date() - _ANCHOR).days // 7


def week_start(week: int) -> int:
    """When week number `week` began: that Monday at midnight."""
    return int(_dt.datetime.combine(_ANCHOR + _dt.timedelta(days=7 * week), _dt.time()).timestamp())


def week_end(now: float) -> int:
    """When the current week ends: the next Monday at midnight."""
    day = _dt.datetime.fromtimestamp(now).date()
    monday = day - _dt.timedelta(days=(day - _ANCHOR).days % 7)
    return int(_dt.datetime.combine(monday + _dt.timedelta(days=7), _dt.time()).timestamp())


def ends_at(now: float) -> int:
    return max(week_end(now), int(now) + MIN_DURATION)


def boss_for(week: int) -> Boss:
    return BOSSES[week % len(BOSSES)]


def boss_hp(humans: int) -> int:
    return max(MIN_HP, min(MAX_HP, humans * HP_PER_MEMBER))


def attack_damage(rng: random.Random, level: int) -> int:
    """About 100 for a new member, more for higher levels (up to 3.5 times as much)."""
    base = rng.randint(80, 120)
    return base * (20 + min(max(level, 0), LEVEL_CAP_FOR_DAMAGE)) // 20


def pool_for(max_hp: int, percent: int = POOL_PERCENT) -> int:
    return max_hp * percent // 100


def split_pool(pool: int, damage: dict[int, int], last_hit: int | None = None, bonus: int = 0) -> dict[int, int]:
    """Share a pool of coins by damage dealt. Every coin is handed out: what is left over after rounding goes to the
    biggest damage dealer. The last hit adds `bonus` on top (it comes out of the pool too, so the total never grows)."""
    fighters = {user: dealt for user, dealt in damage.items() if dealt > 0}
    total = sum(fighters.values())
    if total <= 0 or pool <= 0:
        return {}
    bonus = min(max(bonus, 0), pool) if last_hit in fighters else 0
    shared = pool - bonus
    paid = {user: shared * dealt // total for user, dealt in fighters.items()}
    top = min(fighters, key=lambda user: (-fighters[user], user))
    paid[top] += shared - sum(paid.values())
    if bonus:
        paid[last_hit] += bonus
    return {user: amount for user, amount in paid.items() if amount > 0}


def hp_bar(hp: int, max_hp: int, width: int = 10) -> str:
    """Red blocks for the health left (a boss with any health at all shows at least one block)."""
    if max_hp <= 0 or hp <= 0:
        return "⬛" * width
    filled = min(width, -(-hp * width // max_hp))
    return "🟥" * filled + "⬛" * (width - filled)
