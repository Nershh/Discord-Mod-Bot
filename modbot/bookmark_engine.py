"""Bookmarks ("Save for later"): the small pure helpers behind the right-click menu and the /bookmark commands.

Only what a member chose to save is kept, and only for them. A message from an age-restricted channel is saved as a link alone, without its text.
"""

from __future__ import annotations

from typing import Iterable

MAX_PER_USER = 50
MAX_TEXT = 1500  # characters of a saved message that are kept
MAX_FILES = 10
LIST_TEXT = 110  # characters of each saved message shown in /bookmark list


def jump_url(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"


def clean_text(text: str | None, limit: int = MAX_TEXT) -> str:
    """The text that is kept: no stray whitespace at the ends, cut (with …) when it is long."""
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def one_line(text: str, limit: int = LIST_TEXT) -> str:
    """A saved message squeezed onto one line for the list."""
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def file_names(names: Iterable[str]) -> str:
    """Names of the attached files, one per line (the links to them stop working after a while, so only the names are kept)."""
    kept = [" ".join(name.split())[:80] for name in names if name and name.strip()]
    return "\n".join(kept[:MAX_FILES])


def describe(row: dict, *, with_text: bool = True) -> str:
    """The saved message as the list shows it (one entry, without its number)."""
    text = one_line(row.get("content", ""))
    files = [line for line in (row.get("files") or "").splitlines() if line]
    if not text and files:
        text = f"📎 {files[0]}" + (f" (+{len(files) - 1} more)" if len(files) > 1 else "")
    elif text and files:
        text += f"  📎×{len(files)}"
    if not text:
        text = "*(no text)*" if with_text else ""
    who = row.get("author_name") or "someone"
    place = " · ".join(part for part in (row.get("guild_name"), f"#{row['channel_name']}" if row.get("channel_name") else "") if part)
    url = jump_url(row["guild_id"], row["channel_id"], row["message_id"])
    return f"{text}\n↳ by **{who}** · {place} · saved <t:{row['saved_at']}:R> · [jump to it]({url})"
