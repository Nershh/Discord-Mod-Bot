"""Pure logic for the casino games (no Discord objects, so it is easy to unit test).

Every game returns how many times the bet comes back ("multiplier"): 0 = the bet is lost, 1 = you get your
bet back, 2 = you double it. The house always has a small edge, and the odds are shown to the players.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from math import comb

MIN_BET = 10
MAX_BET = 1_000_000


# --------------------------------------------------------------------------- coin flip

COINFLIP_CHANCE = 0.48  # a little under 50%, so the house has a small edge
COINFLIP_MULTIPLIER = 2


def coinflip(rng: random.Random) -> bool:
    """True when the player wins."""
    return rng.random() < COINFLIP_CHANCE


# --------------------------------------------------------------------------- slots

SLOT_WEIGHTS: dict[str, int] = {"🍒": 8, "🍋": 7, "🍊": 6, "🍇": 5, "🔔": 3, "⭐": 2, "💎": 1}
SLOT_TRIPLE: dict[str, int] = {"🍒": 8, "🍋": 10, "🍊": 15, "🍇": 23, "🔔": 50, "⭐": 100, "💎": 300}
SLOT_PAIR = 1  # two matching symbols give your bet back

_SLOT_SYMBOLS = tuple(SLOT_WEIGHTS)
_SLOT_WEIGHT_LIST = tuple(SLOT_WEIGHTS.values())


def spin_slots(rng: random.Random) -> tuple[str, str, str]:
    a, b, c = rng.choices(_SLOT_SYMBOLS, weights=_SLOT_WEIGHT_LIST, k=3)
    return a, b, c


def slots_multiplier(reels: tuple[str, str, str]) -> int:
    a, b, c = reels
    if a == b == c:
        return SLOT_TRIPLE[a]
    if a == b or b == c or a == c:
        return SLOT_PAIR
    return 0


def slots_return_to_player() -> float:
    """Exact long-run share of the money that comes back (used by the tests and shown in /casino odds)."""
    total = sum(SLOT_WEIGHTS.values())
    result = 0.0
    for a in _SLOT_SYMBOLS:
        for b in _SLOT_SYMBOLS:
            for c in _SLOT_SYMBOLS:
                chance = SLOT_WEIGHTS[a] * SLOT_WEIGHTS[b] * SLOT_WEIGHTS[c] / total**3
                result += chance * slots_multiplier((a, b, c))
    return result


# --------------------------------------------------------------------------- roulette (European, one zero)

RED_NUMBERS = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})


def roulette_color(number: int) -> str:
    if number == 0:
        return "green"
    return "red" if number in RED_NUMBERS else "black"


def spin_roulette(rng: random.Random) -> int:
    return rng.randint(0, 36)


@dataclass(frozen=True, slots=True)
class RouletteBet:
    key: str
    label: str
    multiplier: int
    numbers: frozenset[int] | None  # None: decided by `number` (the single-number bet)

    @property
    def chance_percent(self) -> float:
        return 100 * len(self.numbers) / 37 if self.numbers is not None else 100 / 37


_ALL = range(1, 37)
ROULETTE_BETS: tuple[RouletteBet, ...] = (
    RouletteBet("red", "🔴 Red", 2, RED_NUMBERS),
    RouletteBet("black", "⚫ Black", 2, frozenset(n for n in _ALL if n not in RED_NUMBERS)),
    RouletteBet("odd", "Odd", 2, frozenset(n for n in _ALL if n % 2 == 1)),
    RouletteBet("even", "Even", 2, frozenset(n for n in _ALL if n % 2 == 0)),
    RouletteBet("low", "Low (1-18)", 2, frozenset(range(1, 19))),
    RouletteBet("high", "High (19-36)", 2, frozenset(range(19, 37))),
    RouletteBet("dozen1", "1st dozen (1-12)", 3, frozenset(range(1, 13))),
    RouletteBet("dozen2", "2nd dozen (13-24)", 3, frozenset(range(13, 25))),
    RouletteBet("dozen3", "3rd dozen (25-36)", 3, frozenset(range(25, 37))),
    RouletteBet("green", "🟢 Green (0)", 36, frozenset({0})),
    RouletteBet("number", "A single number", 36, None),
)
ROULETTE_BY_KEY = {bet.key: bet for bet in ROULETTE_BETS}


def roulette_multiplier(bet: RouletteBet, spun: int, number: int | None = None) -> int:
    if bet.numbers is None:
        if number is None or not 0 <= number <= 36:
            raise ValueError("a single-number bet needs a number from 0 to 36")
        return bet.multiplier if spun == number else 0
    return bet.multiplier if spun in bet.numbers else 0


# --------------------------------------------------------------------------- blackjack

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("♠", "♥", "♦", "♣")
Card = tuple[str, str]  # (rank, suit)


def card_text(card: Card) -> str:
    return f"{card[0]}{card[1]}"


def hand_text(cards: list[Card], hide_second: bool = False) -> str:
    if hide_second and len(cards) >= 2:
        return f"`{card_text(cards[0])}` `??`"
    return " ".join(f"`{card_text(card)}`" for card in cards)


def hand_value(cards: list[Card]) -> int:
    """The best total that doesn't go over 21 (aces count 11 or 1)."""
    total = 0
    aces = 0
    for rank, _ in cards:
        if rank == "A":
            aces += 1
            total += 11
        elif rank in ("J", "Q", "K"):
            total += 10
        else:
            total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def is_blackjack(cards: list[Card]) -> bool:
    return len(cards) == 2 and hand_value(cards) == 21


@dataclass
class Blackjack:
    """One hand against the dealer. Dealer stands on every 17. Blackjack pays 3 to 2. No splits or insurance."""

    bet: int
    rng: random.Random
    deck: list[Card] = field(default_factory=list)
    player: list[Card] = field(default_factory=list)
    dealer: list[Card] = field(default_factory=list)
    doubled: bool = False
    finished: bool = False
    outcome: str = ""  # blackjack, win, dealer_bust, push, lose or bust

    def __post_init__(self) -> None:
        self.deck = [(rank, suit) for rank in RANKS for suit in SUITS]
        self.rng.shuffle(self.deck)
        self.player = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        if is_blackjack(self.player) or is_blackjack(self.dealer):
            self._finish()

    # ---- state

    @property
    def total_bet(self) -> int:
        return self.bet * (2 if self.doubled else 1)

    @property
    def can_double(self) -> bool:
        return not self.finished and len(self.player) == 2 and not self.doubled

    @property
    def payout(self) -> int:
        """Coins returned to the player once the hand is over (0 if lost)."""
        bet = self.total_bet
        return {
            "blackjack": bet + bet * 3 // 2,
            "win": bet * 2,
            "dealer_bust": bet * 2,
            "push": bet,
        }.get(self.outcome, 0)

    # ---- moves

    def hit(self) -> None:
        if self.finished:
            return
        self.player.append(self.deck.pop())
        if hand_value(self.player) > 21:
            self.finished, self.outcome = True, "bust"
        elif hand_value(self.player) == 21:
            self._finish()

    def stand(self) -> None:
        if not self.finished:
            self._finish()

    def double(self) -> None:
        """Double the bet, take exactly one more card, then the dealer plays. The caller takes the extra bet."""
        if not self.can_double:
            raise ValueError("you can only double on your first two cards")
        self.doubled = True
        self.player.append(self.deck.pop())
        if hand_value(self.player) > 21:
            self.finished, self.outcome = True, "bust"
        else:
            self._finish()

    def _finish(self) -> None:
        if is_blackjack(self.player) or is_blackjack(self.dealer):
            self.outcome = (
                "push" if is_blackjack(self.player) and is_blackjack(self.dealer)
                else "blackjack" if is_blackjack(self.player)
                else "lose"
            )
            self.finished = True
            return
        while hand_value(self.dealer) < 17:
            self.dealer.append(self.deck.pop())
        player, dealer = hand_value(self.player), hand_value(self.dealer)
        if dealer > 21:
            self.outcome = "dealer_bust"
        elif player > dealer:
            self.outcome = "win"
        elif player == dealer:
            self.outcome = "push"
        else:
            self.outcome = "lose"
        self.finished = True


# --------------------------------------------------------------------------- cups

CUPS = 3  # cups on the table; the ball is under exactly one of them
CUPS_MULTIPLIER = 3  # a right guess brings back 3 times the bet (so the game is fair: 1 in 3 chance, 3x)


def cups_return_to_player() -> float:
    """Exact long-run share of the money that comes back: 1.0 means the house has no edge in this game."""
    return CUPS_MULTIPLIER / CUPS


@dataclass
class Cups:
    """Three cups, one ball. The ball is hidden when the game starts and you pick a cup once."""

    bet: int
    rng: random.Random
    ball: int = field(init=False)  # which cup (0, 1 or 2) hides the ball
    picked: int | None = None

    def __post_init__(self) -> None:
        self.ball = self.rng.randrange(CUPS)

    @property
    def finished(self) -> bool:
        return self.picked is not None

    @property
    def won(self) -> bool:
        return self.picked is not None and self.picked == self.ball

    @property
    def payout(self) -> int:
        """Coins returned to the player (0 if the guess was wrong or nothing was picked)."""
        return self.bet * CUPS_MULTIPLIER if self.won else 0

    def pick(self, cup: int) -> bool:
        """Lift a cup. True when the ball is under it. Only the first pick counts."""
        if not 0 <= cup < CUPS:
            raise ValueError(f"there are only {CUPS} cups")
        if self.picked is None:
            self.picked = cup
        return self.won


# --------------------------------------------------------------------------- mines

MINES_SIDE = 5
MINES_TILES = MINES_SIDE * MINES_SIDE  # a 5x5 board
MINES_MIN = 1
MINES_MAX = MINES_TILES - 1  # at least one safe tile has to be left
MINES_KEEP_PERCENT = 97  # of the fair payout is paid out, so the house keeps about 3%
MINES_MAX_MULTIPLIER_HUNDREDTHS = 30_000  # payouts stop growing at 300x the bet (the same as the biggest slots win)


def mines_multiplier_hundredths(mines: int, safe_found: int) -> int:
    """What a cash-out pays after `safe_found` safe tiles, in hundredths of the bet (101 = 1.01x, 250 = 2.5x).

    The fair payout is the inverse of the chance of finding that many safe tiles in a row; 3% is kept by the house,
    and the result is rounded down. Nothing found yet is 1.00x (the bet back).
    """
    safe_tiles = MINES_TILES - mines
    if not MINES_MIN <= mines <= MINES_MAX:
        raise ValueError(f"mines must be {MINES_MIN} to {MINES_MAX}")
    if not 0 <= safe_found <= safe_tiles:
        raise ValueError("more safe tiles than the board has")
    if safe_found == 0:
        return 100
    value = MINES_KEEP_PERCENT * comb(MINES_TILES, safe_found) // comb(safe_tiles, safe_found)
    return min(value, MINES_MAX_MULTIPLIER_HUNDREDTHS)


def mines_payout(bet: int, mines: int, safe_found: int) -> int:
    return bet * mines_multiplier_hundredths(mines, safe_found) // 100


def mines_chance_next_is_safe(mines: int, safe_found: int) -> float:
    tiles_left = MINES_TILES - safe_found
    return (MINES_TILES - mines - safe_found) / tiles_left if tiles_left else 0.0


@dataclass
class Mines:
    """A 5x5 board with hidden mines. Tiles are numbered 0-24, row by row. Reveal safe tiles to raise the payout,
    cash out any time, and lose the bet if you reveal a mine. The mines are placed when the
    game starts."""

    bet: int
    mines: int
    rng: random.Random
    mine_tiles: frozenset[int] = field(init=False)
    revealed: set[int] = field(default_factory=set)
    state: str = "playing"  # playing, cashed, boom, cleared (every safe tile found, or the cap reached) or returned
    hit: int | None = None

    def __post_init__(self) -> None:
        if not MINES_MIN <= self.mines <= MINES_MAX:
            raise ValueError(f"mines must be {MINES_MIN} to {MINES_MAX}")
        self.mine_tiles = frozenset(self.rng.sample(range(MINES_TILES), self.mines))

    # ---- state

    @property
    def finished(self) -> bool:
        return self.state != "playing"

    @property
    def safe_found(self) -> int:
        return len(self.revealed)

    @property
    def safe_total(self) -> int:
        return MINES_TILES - self.mines

    @property
    def multiplier_hundredths(self) -> int:
        return mines_multiplier_hundredths(self.mines, self.safe_found)

    @property
    def next_multiplier_hundredths(self) -> int | None:
        """What the next safe tile would be worth (None when there is no next one)."""
        if self.finished:  # (clearing the board or reaching the cap ends the game, so those are covered too)
            return None
        return mines_multiplier_hundredths(self.mines, self.safe_found + 1)

    @property
    def chance_next_is_safe(self) -> float:
        return mines_chance_next_is_safe(self.mines, self.safe_found)

    @property
    def payout(self) -> int:
        """Coins returned to the player once the game is over (0 after a mine; the bet back if nothing was found)."""
        if self.state == "boom" or self.state == "playing":
            return 0
        if self.state == "returned":
            return self.bet
        return mines_payout(self.bet, self.mines, self.safe_found)

    # ---- moves

    def reveal(self, tile: int) -> str:
        """Turn over a tile: "mine", "safe", "already" (turned over before) or "over" (the game has ended)."""
        if not 0 <= tile < MINES_TILES:
            raise ValueError("there is no such tile")
        if self.finished:
            return "over"
        if tile in self.revealed:
            return "already"
        if tile in self.mine_tiles:
            self.state, self.hit = "boom", tile
            return "mine"
        self.revealed.add(tile)
        if self.safe_found >= self.safe_total or self.multiplier_hundredths >= MINES_MAX_MULTIPLIER_HUNDREDTHS:
            self.state = "cleared"
        return "safe"

    def cash_out(self) -> None:
        """Stop and take the payout. Before the first safe tile there is nothing to win, so the bet simply comes back.
        The same happens when the player stops playing."""
        if self.finished:
            raise ValueError("the game is already over")
        self.state = "cashed" if self.safe_found else "returned"
