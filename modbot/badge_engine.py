"""Pure rules for /profile: the badges, how they are earned, and how a bio is cleaned (no Discord objects, no database)."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Badge:
    key: str
    emoji: str
    name: str
    group: str
    stat: str  # which number is checked (see STAT_NAMES)
    needed: int  # the badge is earned when that number reaches this
    how: str  # shown to members: what to do to earn it


def _b(key: str, emoji: str, name: str, group: str, stat: str, needed: int, how: str) -> Badge:
    return Badge(key, emoji, name, group, stat, needed, how)


BADGES: tuple[Badge, ...] = (
    _b("chat_100", "💬", "Chatterbox", "Chatting", "messages", 100, "Send 100 messages"),
    _b("chat_1000", "🦋", "Social Butterfly", "Chatting", "messages", 1_000, "Send 1,000 messages"),
    _b("chat_10000", "🗣️", "Chat Legend", "Chatting", "messages", 10_000, "Send 10,000 messages"),
    _b("level_5", "🌱", "Rookie", "Levels", "level", 5, "Reach level 5"),
    _b("level_25", "⭐", "Veteran", "Levels", "level", 25, "Reach level 25"),
    _b("level_50", "💎", "Elite", "Levels", "level", 50, "Reach level 50"),
    _b("level_100", "👑", "Maxed Out", "Levels", "level", 100, "Reach level 100"),
    _b("worth_10k", "💰", "Saver", "Money", "worth", 10_000, "Have 10,000 coins in total"),
    _b("worth_100k", "🤑", "Rich", "Money", "worth", 100_000, "Have 100,000 coins in total"),
    _b("worth_1m", "🏦", "Millionaire", "Money", "worth", 1_000_000, "Have 1,000,000 coins in total"),
    _b("daily_7", "🔥", "On Fire", "Streaks", "daily_streak", 7, "Collect /daily 7 days in a row"),
    _b("daily_30", "🌋", "Unstoppable", "Streaks", "daily_streak", 30, "Collect /daily 30 days in a row"),
    _b("quests_7", "📜", "Quest Master", "Streaks", "quest_streak", 7, "Finish every daily quest 7 days in a row"),
    _b("work_50", "🔨", "Hard Worker", "Activities", "work", 50, "Use /work 50 times"),
    _b("fish_50", "🎣", "Angler", "Activities", "fish", 50, "Go fishing 50 times"),
    _b("mine_50", "⛏️", "Miner", "Activities", "mine", 50, "Go mining 50 times"),
    _b("hunt_50", "🏹", "Hunter", "Activities", "hunt", 50, "Go hunting 50 times"),
    _b("sell_25", "🛒", "Merchant", "Activities", "sell", 25, "Use /sell 25 times"),
    _b("casino_50", "🎰", "High Roller", "Activities", "casino", 50, "Play 50 casino games or heists"),
    _b("trivia_25", "🧠", "Quiz Whiz", "Activities", "trivia", 25, "Answer 25 trivia questions"),
    _b("vote_10", "🗳️", "Voter", "Activities", "vote", 10, "Vote in 10 polls"),
    _b("duel_1", "⚔️", "First Blood", "Games", "duel_wins", 1, "Win a duel"),
    _b("duel_25", "🤺", "Duelist", "Games", "duel_wins", 25, "Win 25 duels"),
    _b("wordle_1", "🔤", "Word Nerd", "Games", "wordle_won", 1, "Solve a daily word"),
    _b("wordle_25", "📚", "Wordsmith", "Games", "wordle_won", 25, "Solve 25 daily words"),
    _b("wordle_streak_7", "🧩", "Word Streak", "Games", "wordle_best_streak", 7, "Solve the daily word 7 days in a row"),
    _b("pet_1", "🐾", "Pet Parent", "Pets", "pet_level", 1, "Adopt a pet"),
    _b("pet_10", "💖", "Best Friends", "Pets", "pet_level", 10, "Raise a pet to level 10"),
    _b("boss_10", "🗡️", "Boss Fighter", "Bosses & heists", "boss", 10, "Hit the weekly boss 10 times"),
    _b("boss_kill", "🐉", "Boss Slayer", "Bosses & heists", "boss_kill", 1, "Land the last hit on a boss"),
    _b("heist_1", "🔓", "Safecracker", "Bosses & heists", "heist_win", 1, "Pull off a heist"),
    _b("heist_10", "🥷", "Master Thief", "Bosses & heists", "heist_win", 10, "Pull off 10 heists"),
    _b("weekly_1", "🏆", "Weekly Champion", "Bosses & heists", "weekly_first", 1, "Come first in the weekly contest"),
)

BY_KEY = {badge.key: badge for badge in BADGES}
GROUPS = tuple(dict.fromkeys(badge.group for badge in BADGES))

# Numbers that are counted as members use the bot (the `quest_progress` events), then stored as counters.
COUNTER_KEYS = frozenset({"work", "fish", "mine", "hunt", "sell", "casino", "trivia", "vote", "boss", "boss_kill", "heist_win", "weekly_first"})

MAX_BIO = 100
_SPACES = re.compile(r"\s+")
_LINK = re.compile(r"https?:|www\.|discord\.gg|discord(?:app)?\.com/invite|\.gg/", re.IGNORECASE)


def earned(stats: dict[str, int]) -> list[str]:
    """The keys of every badge these numbers qualify for, in the order of BADGES."""
    return [badge.key for badge in BADGES if stats.get(badge.stat, 0) >= badge.needed]


def progress(badge: Badge, stats: dict[str, int]) -> tuple[int, int]:
    """(how far along, what is needed), never past the goal."""
    return min(stats.get(badge.stat, 0), badge.needed), badge.needed


def clean_bio(text: str | None) -> str:
    """Tidy what a member typed for their bio. Raises ValueError (with a friendly message) if it can't be used."""
    bio = _SPACES.sub(" ", (text or "").replace("​", "")).strip()
    if _LINK.search(bio):
        raise ValueError("Links and invites aren't allowed in a bio.")
    if len(bio) > MAX_BIO:
        raise ValueError(f"A bio can be at most {MAX_BIO} characters (yours is {len(bio)}).")
    return bio.replace("@", "＠")  # (a bio can never ping anybody)


def counts_for(kind: str) -> bool:
    return kind in COUNTER_KEYS
