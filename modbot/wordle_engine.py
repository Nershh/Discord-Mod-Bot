"""Pure rules for /wordle, the daily word game (no Discord objects, no database)."""

from __future__ import annotations

import datetime as _dt
import random
import re
import secrets

from .wordle_words import ANSWERS

WORD_LENGTH = 5
MAX_GUESSES = 6

# Coins for solving it, by how many guesses it took (index = guesses). A /daily is worth 200+, so this stays a treat, not a salary.
PRIZES = (0, 1000, 800, 600, 450, 350, 250)
STREAK_BONUS = 25  # extra coins for every day in a row (the first day gets none)
STREAK_BONUS_CAP = 10  # the bonus stops growing after this many days in a row

GRAY, YELLOW, GREEN = 0, 1, 2
SQUARES = {GRAY: "⬜", YELLOW: "🟨", GREEN: "🟩"}

_EPOCH = _dt.date(2026, 1, 1).toordinal()
_LETTERS = re.compile(r"^[a-z]{5}$")


class GuessError(ValueError):
    """The text isn't a usable guess. The message is safe to show to the member."""


def today(now: float) -> int:
    """The day number for a moment, by the bot computer's clock (a new word starts at its midnight)."""
    return _dt.datetime.fromtimestamp(now).date().toordinal()


def number(day: int) -> int:
    """The 'Wordle #' shown to members."""
    return day - _EPOCH + 1


def clean_guess(text: str | None) -> str:
    word = (text or "").strip().casefold()
    if not _LETTERS.match(word):
        raise GuessError(f"A guess is a word of exactly {WORD_LENGTH} letters (A to Z only). Try again!")
    return word


def new_salt() -> str:
    return secrets.token_hex(8)


def answer_for(salt: str, day: int) -> str:
    """The secret word of a day. Every word comes up once before any word repeats, in an order only this server's salt knows."""
    cycle, index = divmod(day, len(ANSWERS))
    order = random.Random(f"{salt}:{cycle}").sample(range(len(ANSWERS)), len(ANSWERS))
    return ANSWERS[order[index]]


def score(guess: str, answer: str) -> list[int]:
    """GREEN for the right letter in the right place, YELLOW for a letter that is in the word elsewhere, GRAY for neither.

    A letter is only marked as often as it really appears (guessing 'speed' for 'abide' marks one E, not two).
    """
    marks = [GRAY] * WORD_LENGTH
    left: dict[str, int] = {}
    for index in range(WORD_LENGTH):
        if guess[index] == answer[index]:
            marks[index] = GREEN
        else:
            left[answer[index]] = left.get(answer[index], 0) + 1
    for index in range(WORD_LENGTH):
        if marks[index] == GREEN:
            continue
        if left.get(guess[index], 0) > 0:
            marks[index] = YELLOW
            left[guess[index]] -= 1
    return marks


def squares(marks: list[int]) -> str:
    return "".join(SQUARES[mark] for mark in marks)


def board_lines(guesses: list[str], answer: str) -> list[str]:
    """One line per guess: the letters, then the coloured squares."""
    return [f"`{' '.join(guess.upper())}`  {squares(score(guess, answer))}" for guess in guesses]


def letter_summary(guesses: list[str], answer: str) -> tuple[str, str, str]:
    """(letters in the right place, letters in the word, letters that are not in the word) as 'A B C' strings."""
    green: set[str] = set()
    yellow: set[str] = set()
    seen: set[str] = set()
    for guess in guesses:
        for letter, mark in zip(guess, score(guess, answer)):
            seen.add(letter)
            if mark == GREEN:
                green.add(letter)
            elif mark == YELLOW:
                yellow.add(letter)
    yellow -= green
    gray = seen - green - yellow
    show = lambda letters: " ".join(sorted(letter.upper() for letter in letters))  # noqa: E731
    return show(green), show(yellow), show(gray)


def prize_for(guesses: int, streak: int) -> tuple[int, int]:
    """(coins for the solve, streak bonus) for solving it in this many guesses on this day-in-a-row."""
    base = PRIZES[guesses] if 1 <= guesses <= MAX_GUESSES else 0
    bonus = STREAK_BONUS * (min(max(streak, 1), STREAK_BONUS_CAP) - 1)
    return base, bonus


def live_streak(streak: int, last_win_day: int, day: int) -> int:
    """The streak as it stands today: it only counts if the last win was yesterday or today."""
    return streak if streak and last_win_day >= day - 1 else 0


def share_text(name: str, day: int, guesses: list[str], answer: str, won: bool, streak: int) -> str:
    """What gets posted for others to see: the pattern only, never the letters."""
    tries = len(guesses) if won else "X"
    head = f"**{name}** played Wordle #{number(day)}: **{tries}/{MAX_GUESSES}**" + (f" 🔥 {streak} in a row" if won and streak > 1 else "")
    return head + "\n" + "\n".join(squares(score(guess, answer)) for guess in guesses)
