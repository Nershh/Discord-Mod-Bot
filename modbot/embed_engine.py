"""Pure helpers for the /embed command (colour and link checks), kept separate so they can be unit tested."""

from __future__ import annotations

import re

MAX_TOTAL_CHARS = 6000  # Discord's limit for everything in one embed
DEFAULT_COLOR = 0x5865F2

COLOR_NAMES: dict[str, int] = {
    "blurple": 0x5865F2,
    "blue": 0x3498DB,
    "green": 0x2ECC71,
    "red": 0xE74C3C,
    "orange": 0xE67E22,
    "yellow": 0xF1C40F,
    "gold": 0xFFD700,
    "purple": 0x9B59B6,
    "pink": 0xFF69B4,
    "teal": 0x1ABC9C,
    "white": 0xFFFFFF,
    "black": 0x23272A,
    "grey": 0x95A5A6,
    "gray": 0x95A5A6,
}
_HEX = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


class EmbedInputError(ValueError):
    """Something in the embed form isn't usable. The message is safe to show to the staff member."""


def parse_color(text: str) -> int:
    """'#5865F2', '5865f2', '#fa0' or a name like 'red'. Empty means the default colour."""
    value = (text or "").strip().lower()
    if not value:
        return DEFAULT_COLOR
    if value in COLOR_NAMES:
        return COLOR_NAMES[value]
    match = _HEX.match(value)
    if match is None:
        raise EmbedInputError(
            "I don't understand that colour. Use a hex code like `#5865F2` or a name: " + ", ".join(sorted(COLOR_NAMES)) + "."
        )
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(char * 2 for char in digits)
    return int(digits, 16)


def check_link(text: str, what: str) -> str | None:
    """A web link starting with https:// (or nothing). Discord only shows https images."""
    value = (text or "").strip()
    if not value:
        return None
    if not value.startswith("https://") or " " in value or len(value) > 500:
        raise EmbedInputError(f"The {what} must be a web link that starts with `https://`.")
    return value


def check_size(title: str, description: str, footer: str) -> None:
    if len(title) + len(description) + len(footer) > MAX_TOTAL_CHARS:
        raise EmbedInputError("That embed is too long for Discord. Shorten the text a little.")
