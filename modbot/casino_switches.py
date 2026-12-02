"""Which `/casino` games a server has switched off (no Discord objects here, so it is easy to test).

Staff open the panel with `/casino games` and press a button per game. A game that is off cannot be started by
anybody (staff included) until it is switched on again. The list is kept per server: one record holding the keys of
the games that are off. Anything unknown in the record (a game that was removed in a later version) is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

ROOT = "casino"  # every game is a subcommand (or a subgroup) of /casino
KV_KEY = "casino_off"


@dataclass(frozen=True)
class Game:
    key: str  # the name used in the command: `/casino <key> ...`
    emoji: str
    label: str
    blurb: str


GAMES: tuple[Game, ...] = (
    Game("coinflip", "🪙", "Coin flip", "heads or tails"),
    Game("slots", "🎰", "Slots", "the slot machine"),
    Game("roulette", "🎡", "Roulette", "red, black or a number"),
    Game("blackjack", "🃏", "Blackjack", "beat the dealer"),
    Game("cups", "🥤", "Cups", "find the ball"),
    Game("mines", "💣", "Mines", "open tiles, avoid mines"),
    Game("duel", "⚔️", "Duels", "tic-tac-toe, connect 4, rock-paper-scissors"),
    Game("rob", "🦹", "Robberies", "rob a place or a member"),
    Game("heist", "💰", "Heists", "a bank job with a crew"),
)
BY_KEY = {game.key: game for game in GAMES}
KEYS = tuple(BY_KEY)


def game_for_path(path: str) -> Game | None:
    """The game a command belongs to: 'casino rob person' -> Robberies. None for /casino odds, /casino games and anything else."""
    parts = path.split()
    if len(parts) >= 2 and parts[0] == ROOT:
        return BY_KEY.get(parts[1])
    return None


def switched_off(record: Mapping[str, Any] | None) -> frozenset[str]:
    """The keys of the games that are off, from the saved record (None or a broken record means nothing is off)."""
    if not isinstance(record, Mapping):
        return frozenset()
    names = record.get("off")
    if not isinstance(names, (list, tuple)):
        return frozenset()
    return frozenset(name for name in names if isinstance(name, str) and name in BY_KEY)


def to_record(off: Iterable[str]) -> dict[str, Any]:
    """What to save: the keys in the order the panel shows them."""
    wanted = set(off)
    return {"off": [key for key in KEYS if key in wanted]}


def toggled(off: Iterable[str], key: str) -> frozenset[str]:
    """The list after the game `key` was switched the other way round."""
    if key not in BY_KEY:
        raise KeyError(key)
    current = set(off)
    current.symmetric_difference_update({key})
    return frozenset(current)


def refusal(game: Game) -> str:
    return f"🚫 {game.emoji} **{game.label}** is switched off on this server. Staff can switch it back on with `/casino games`."
