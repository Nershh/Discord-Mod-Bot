"""Pure logic for the daily quests (no Discord objects, so it is easy to unit test).

Every server gets three quests a day, the same for everybody there, picked from a list. Finishing one pays coins and
XP at once. Finishing all three pays a bonus that grows with the number of days in a row.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

DAY_SECONDS = 24 * 60 * 60
QUESTS_PER_DAY = 3
STREAK_BONUS_BASE = 300
STREAK_BONUS_STEP = 50
STREAK_BONUS_CAP_DAYS = 14
MESSAGE_GAP_SECONDS = 15  # a message only counts for the "send messages" quests this long after the last counted one
VOICE_MINIMUM_PEOPLE = 2  # time in voice only counts when somebody else is there too


@dataclass(frozen=True, slots=True)
class Quest:
    key: str
    emoji: str
    text: str
    kind: str  # the kind of thing that counts towards it
    target: int
    coins: int
    xp: int


QUESTS: tuple[Quest, ...] = (
    Quest("chat20", "💬", "Send 20 chat messages", "message", 20, 250, 80),
    Quest("chat50", "💬", "Send 50 chat messages", "message", 50, 600, 200),
    Quest("work1", "💼", "Work a shift with /work", "work", 1, 200, 50),
    Quest("work3", "💼", "Work 3 shifts with /work", "work", 3, 500, 120),
    Quest("fish3", "🎣", "Go fishing 3 times with /gather fish", "fish", 3, 300, 60),
    Quest("mine3", "⛏️", "Go mining 3 times with /gather mine", "mine", 3, 300, 60),
    Quest("hunt3", "🏹", "Go hunting 3 times with /gather hunt", "hunt", 3, 300, 60),
    Quest("casino3", "🎰", "Play 3 casino games", "casino", 3, 300, 50),
    Quest("daily1", "🎁", "Collect your /daily reward", "daily", 1, 150, 30),
    Quest("sell1", "💰", "Sell something with /sell", "sell", 1, 150, 30),
    Quest("trivia1", "🧠", "Answer a trivia question correctly", "trivia", 1, 250, 60),
    Quest("voice15", "🎧", "Spend 15 minutes in a voice channel with someone", "voice", 15, 400, 100),
    Quest("vote1", "🗳️", "Vote in a poll or on a suggestion", "vote", 1, 150, 30),
)
QUESTS_BY_KEY = {quest.key: quest for quest in QUESTS}
KINDS = tuple(dict.fromkeys(quest.kind for quest in QUESTS))


def day_number(now: float) -> int:
    """Quests change at midnight UTC: this counts the days since 1 January 1970."""
    return int(now // DAY_SECONDS)


def next_reset(day: int) -> int:
    """The unix time the next set of quests starts."""
    return (day + 1) * DAY_SECONDS


def quests_for(guild_id: int, day: int) -> list[Quest]:
    """The quests of one day in one server: always the same three for the same server and day, from three different kinds."""
    rng = random.Random(f"quests:{guild_id}:{day}")
    kinds = rng.sample(KINDS, QUESTS_PER_DAY)
    return [rng.choice([quest for quest in QUESTS if quest.kind == kind]) for kind in kinds]


def streak_bonus(streak: int) -> int:
    """Coins for finishing all of a day's quests, after `streak` days in a row (1 = just today)."""
    return STREAK_BONUS_BASE + STREAK_BONUS_STEP * (min(max(streak, 1), STREAK_BONUS_CAP_DAYS) - 1)


def streak_after(streak: int, last_day: int, day: int) -> int:
    """The streak you'd have after finishing everything on `day` (what the bonus will be based on)."""
    if last_day == day:
        return max(streak, 1)
    return streak + 1 if last_day == day - 1 and streak > 0 else 1


def streak_now(streak: int, last_day: int, day: int) -> int:
    """The streak to show today: it is gone once a whole day was skipped."""
    return streak if last_day >= day - 1 else 0


def bar(progress: int, target: int, width: int = 10) -> str:
    done = max(0, min(width, round(width * progress / target))) if target > 0 else width
    return "▰" * done + "▱" * (width - done)


def counts_message(content: str, last_counted: float | None, now: float) -> bool:
    """Does this chat message count for the "send messages" quests? Tiny messages and rapid-fire ones don't."""
    from .xp_engine import eligible

    return eligible(content) and (last_counted is None or now - last_counted >= MESSAGE_GAP_SECONDS)
