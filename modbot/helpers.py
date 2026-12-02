"""Small pure-Python helpers with no Discord objects in them, so they're easy to unit test."""

from __future__ import annotations

import random
import re
from datetime import datetime, timezone
from typing import Collection, Mapping, Sequence

# --------------------------------------------------------------------------- templates

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def render_template(template: str, values: Mapping[str, object]) -> str:
    """Replace `{name}` placeholders with values.

    Unknown placeholders are left exactly as written. Only plain names are substituted (never
    attribute lookups like `{user.__class__}`), and substituted text is never expanded again,
    so a username containing `{server}` can't smuggle anything in.
    """

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(values[key]) if key in values else match.group(0)

    return _PLACEHOLDER.sub(replace, template)


# --------------------------------------------------------------------------- tickets

TICKET_TOPIC_PREFIX = "modbot-ticket-owner:"
_TICKET_TOPIC = re.compile(rf"^{re.escape(TICKET_TOPIC_PREFIX)}(\d+)")


def make_ticket_topic(owner_id: int, owner_name: str = "") -> str:
    """The channel topic that marks a channel as a ticket and records who opened it."""
    topic = f"{TICKET_TOPIC_PREFIX}{owner_id}"
    if owner_name:
        topic += f" | Ticket for {owner_name}"
    return topic[:1024]


def parse_ticket_topic(topic: str | None) -> int | None:
    """Return the ticket owner's user ID, or None if the topic doesn't belong to a ticket."""
    if not topic:
        return None
    match = _TICKET_TOPIC.match(topic)
    return int(match.group(1)) if match else None


def format_transcript_line(
    when: datetime, author: str, author_id: int, content: str, attachments: Sequence[str] = ()
) -> str:
    """One message as plain text. Continuation lines are indented so messages stay distinguishable."""
    stamp = when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    body = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    head = f"[{stamp}] {author} ({author_id}):"
    lines = [f"{head} {body.splitlines()[0]}".rstrip() if body else head]
    lines.extend(f"    {extra}" for extra in body.splitlines()[1:])
    lines.extend(f"    [attachment] {url}" for url in attachments)
    return "\n".join(lines)


# --------------------------------------------------------------------------- text layout


def chunk_lines(lines: Sequence[str], limit: int = 3800) -> list[list[str]]:
    """Group lines into pages whose joined text (newline-separated) stays within `limit` characters.

    A single line longer than the limit is cut so it still fits.
    """
    pages: list[list[str]] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if len(line) > limit:
            line = line[: limit - 1] + "…"
        extra = len(line) + (1 if current else 0)
        if current and size + extra > limit:
            pages.append(current)
            current, size, extra = [], 0, len(line)
        current.append(line)
        size += extra
    if current:
        pages.append(current)
    return pages


# --------------------------------------------------------------------------- giveaways


def pick_winners(
    candidates: Sequence[int],
    count: int,
    *,
    exclude: Collection[int] = (),
    rng: random.Random | None = None,
) -> list[int]:
    """Choose up to `count` different winners at random.

    Duplicates in `candidates` count once, anyone in `exclude` (for example earlier winners on a
    reroll) is skipped, and asking for more winners than there are people just returns everyone.
    Uses the operating system's random source unless a seeded `rng` is passed (tests do that).
    """
    skipped = set(exclude)
    pool = [candidate for candidate in dict.fromkeys(candidates) if candidate not in skipped]
    count = max(0, min(count, len(pool)))
    return (rng or random.SystemRandom()).sample(pool, count)


# --------------------------------------------------------------------------- voice / stat channel names

_WHITESPACE = re.compile(r"\s+")


def voice_room_name(display_name: str) -> str:
    """Name for a member's temporary voice room, e.g. "Sam's Room" (Discord allows 100 characters)."""
    cleaned = _WHITESPACE.sub(" ", display_name).strip()
    if not cleaned:
        return "Voice Room"
    return f"{cleaned[:80]}'s Room"


def member_count_name(count: int) -> str:
    return f"👥 Members: {max(0, count)}"


def online_count_name(count: int) -> str:
    return f"🟢 Online: {max(0, count)}"


# --------------------------------------------------------------------------- audit-log reasons

_AUDIT_REASON = re.compile(r"^[^\s()]{1,100} \((\d{1,22})\): ")


def format_audit_reason(name: str, user_id: int, reason: str) -> str:
    """The text the bot puts in Discord's audit log for something a moderator asked it to do."""
    return f"{name} ({user_id}): {reason}"


def parse_audit_reason(reason: str | None) -> int | None:
    """The ID of the moderator named in a reason written by `format_audit_reason`, or None.

    Anti-nuke uses this to blame the right person when a ban or kick went through the bot's own commands
    (Discord's audit log then names the bot, not the moderator). Only plain usernames are recognised (no
    spaces or brackets): not attributing is safer than attributing wrongly.
    """
    if not reason:
        return None
    match = _AUDIT_REASON.match(reason)
    return int(match.group(1)) if match else None


# --------------------------------------------------------------------------- colours

COLOR_NAMES: dict[str, int] = {
    "red": 0xE74C3C,
    "orange": 0xE67E22,
    "yellow": 0xF1C40F,
    "gold": 0xFFD700,
    "green": 0x2ECC71,
    "lime": 0x9BE564,
    "teal": 0x1ABC9C,
    "cyan": 0x00CEC9,
    "blue": 0x3498DB,
    "navy": 0x2C3E8F,
    "purple": 0x9B59B6,
    "violet": 0x8E44AD,
    "pink": 0xFF69B4,
    "magenta": 0xE91E63,
    "brown": 0x8B5A2B,
    "grey": 0x95A5A6,
    "gray": 0x95A5A6,
    "white": 0xFFFFFF,
    "black": 0x010101,  # (a role colour of exactly 0 means "no colour" in Discord)
}
_HEX_COLOR = re.compile(r"^(?:#|0x)?([0-9a-f]{6}|[0-9a-f]{3})$")


def parse_color(text: str | None) -> int | None:
    """A colour from `#ff8800`, `ff8800`, `0xff8800`, `#f80` or a plain colour name. None when it isn't one.

    Pure black is nudged to a nearly black colour, because a role colour of 0 means "no colour".
    """
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return None
    if cleaned in COLOR_NAMES:
        return COLOR_NAMES[cleaned]
    match = _HEX_COLOR.match(cleaned)
    if match is None:
        return None
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(character * 2 for character in digits)
    return int(digits, 16) or 0x010101
