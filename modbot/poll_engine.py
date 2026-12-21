"""Pure logic for polls and suggestions (no Discord objects, so it is easy to unit test)."""

from __future__ import annotations

from dataclasses import dataclass

MIN_OPTIONS = 2
MAX_OPTIONS = 10
MAX_OPTION_LENGTH = 70  # a button label may be 80 characters; the number in front takes some
MAX_QUESTION_LENGTH = 250
MAX_OPEN_PER_MEMBER = 3
MAX_OPEN_PER_SERVER = 25
MIN_SECONDS = 60
MAX_SECONDS = 30 * 24 * 60 * 60
BAR_WIDTH = 12

SUGGESTION_OPTIONS = ("Support", "Oppose")
SUGGESTION_EMOJIS = ("👍", "👎")

# What staff can decide about a suggestion: status -> (label, colour, closes the voting)
STATUSES: dict[str, tuple[str, int, bool]] = {
    "": ("Waiting for staff", 0x5865F2, False),
    "considering": ("Being considered", 0xF1C40F, False),
    "approved": ("Approved", 0x2ECC71, True),
    "denied": ("Denied", 0xE74C3C, True),
}
STATUS_EMOJI = {"": "🕐", "considering": "🤔", "approved": "✅", "denied": "❌"}

NUMBER_EMOJIS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟")


@dataclass(frozen=True, slots=True)
class Options:
    values: tuple[str, ...]
    problem: str | None = None


def parse_options(text: str) -> Options:
    """Split "Pizza | Tacos | Sushi" (or "Pizza, Tacos, Sushi", or one choice on each line) into the choices of a poll."""
    text = (text or "").strip()
    if "|" in text:
        parts = text.replace("\n", "|").split("|")
    elif "\n" in text:
        parts = text.split("\n")  # one per line: a choice may then have a comma in it
    else:
        parts = text.split(",")
    seen: set[str] = set()
    values: list[str] = []
    for part in parts:
        option = " ".join(part.split())
        if not option or option.casefold() in seen:
            continue
        seen.add(option.casefold())
        values.append(option)
    if len(values) < MIN_OPTIONS:
        return Options((), f"Give me at least {MIN_OPTIONS} different choices, separated with | (like `Pizza | Tacos`).")
    if len(values) > MAX_OPTIONS:
        return Options((), f"A poll can have at most {MAX_OPTIONS} choices (you gave {len(values)}).")
    too_long = [value for value in values if len(value) > MAX_OPTION_LENGTH]
    if too_long:
        return Options((), f"Each choice can be at most {MAX_OPTION_LENGTH} characters long.")
    return Options(tuple(values))


def percent(count: int, total: int) -> int:
    return round(100 * count / total) if total > 0 else 0


def bar(count: int, total: int, width: int = BAR_WIDTH) -> str:
    filled = round(width * count / total) if total > 0 else 0
    return "█" * filled + "░" * (width - filled)


def result_lines(options: list[str] | tuple[str, ...], counts: list[int], emojis: tuple[str, ...] | None = None) -> list[str]:
    """One line per choice: its marker, text, a bar, the votes and the share."""
    total = sum(counts)
    marks = emojis or NUMBER_EMOJIS
    lines = []
    for index, option in enumerate(options):
        count = counts[index] if index < len(counts) else 0
        lines.append(f"{marks[index]} **{option}**\n`{bar(count, total)}` {count} vote{'s' if count != 1 else ''} ({percent(count, total)}%)")
    return lines


def winners(options: list[str] | tuple[str, ...], counts: list[int]) -> list[str]:
    """The choice(s) with the most votes. Nobody voted: no winner."""
    top = max(counts, default=0)
    if top <= 0:
        return []
    return [option for option, count in zip(options, counts) if count == top]


def verdict(options: list[str] | tuple[str, ...], counts: list[int]) -> str:
    won = winners(options, counts)
    if not won:
        return "Nobody voted."
    if len(won) == 1:
        return f"**{won[0]}** won with {max(counts)} vote{'s' if max(counts) != 1 else ''}."
    return f"It's a tie between {', '.join(f'**{name}**' for name in won)} with {max(counts)} vote{'s' if max(counts) != 1 else ''} each."


def button_label(index: int, option: str) -> str:
    return f"{index + 1}. {option}"[:80]
