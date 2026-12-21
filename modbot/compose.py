"""Messages written on the dashboard: checking what was typed and turning it into what Discord takes.

A draft is a plain dict (so it can be saved as JSON): content, title, text, color, image, footer, role.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

import discord

from .embed_engine import EmbedInputError, check_link, parse_color

CONTENT_MAX = 2000
TITLE_MAX, TEXT_MAX, FOOTER_MAX, EMBED_TOTAL_MAX = 256, 4000, 2048, 6000
DEFAULT_COLOR = 0x5865F2
MAX_WAITING = 25  # per server
LATE_GRACE = 2 * 3600  # a message that is later than this (the bot was off) is not sent
AHEAD_MAX = 366 * 86400
FIELDS = ("content", "title", "text", "color", "image", "footer", "role")


class DraftError(ValueError):
    """Something typed in the form can't be sent. The message says what."""


def _clean(value: Any) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def read_draft(form: Mapping[str, Any], role_ids: set[int], *, allow_empty: bool = False) -> dict[str, Any]:
    """Check the typed values. Raises DraftError with a sentence for the person."""
    draft: dict[str, Any] = {name: _clean(form.get(name)) for name in FIELDS}
    role = draft["role"]
    if role and not (role.isdigit() and int(role) in role_ids):
        raise DraftError("Role to ping: pick one from the list.")
    for name, label, limit in (("title", "Box heading", TITLE_MAX), ("text", "Box text", TEXT_MAX), ("footer", "Box footer", FOOTER_MAX)):
        if len(draft[name]) > limit:
            raise DraftError(f"{label}: at most {limit} characters (this is {len(draft[name])}).")
    try:
        parse_color(draft["color"])
        check_link(draft["image"], "picture link")
    except EmbedInputError as error:
        raise DraftError(str(error)) from None
    content = full_content(draft)
    if len(content) > CONTENT_MAX:
        raise DraftError(f"Message: at most {CONTENT_MAX} characters (this is {len(content)}).")
    if len(draft["title"]) + len(draft["text"]) + len(draft["footer"]) > EMBED_TOTAL_MAX:
        raise DraftError(f"The box is too long: heading, text and footer together can have {EMBED_TOTAL_MAX} characters.")
    if not allow_empty and not content and not has_box(draft):
        raise DraftError("Write a message, or fill in the box.")
    if (draft["footer"] or draft["color"]) and not has_box(draft) and not allow_empty:  # a box of fields only still counts
        raise DraftError("The box needs a heading, some text or a picture.")
    return draft


def full_content(draft: Mapping[str, Any]) -> str:
    ping = f"<@&{draft['role']}>" if draft.get("role") else ""
    return " ".join(part for part in (ping, draft.get("content") or "") if part)


def has_box(draft: Mapping[str, Any]) -> bool:
    return bool(draft.get("title") or draft.get("text") or draft.get("image"))


def color_of(draft: Mapping[str, Any]) -> int:
    """The colour of the box as a number (an empty field means the standard blue)."""
    text = draft.get("color") or ""
    if not text:
        return DEFAULT_COLOR
    try:
        return parse_color(text)
    except EmbedInputError:
        return DEFAULT_COLOR


def build_embed(draft: Mapping[str, Any], old: discord.Embed | None = None) -> discord.Embed | None:
    """The box of a draft. When an existing message is edited, what the form doesn't show (fields, author, small picture)
    is kept from the old box."""
    keep_old = old is not None and bool(old.fields or old.author.name or old.thumbnail.url)
    if not has_box(draft) and not keep_old:
        return None
    embed = discord.Embed.from_dict(old.to_dict()) if old is not None else discord.Embed()
    embed.title = draft.get("title") or None
    embed.description = draft.get("text") or None
    if draft.get("color") or old is None:
        embed.color = discord.Color(color_of(draft))
    image = draft.get("image") or ""
    if image:
        embed.set_image(url=image)
    else:
        embed.set_image(url=None)
    footer = draft.get("footer") or ""
    if not footer:
        embed.remove_footer()
    elif old is None or old.footer.text != footer:
        embed.set_footer(text=footer)
    return embed


def draft_from_message(content: str, embed: discord.Embed | None) -> dict[str, Any]:
    """What the edit form starts with."""
    draft: dict[str, Any] = {name: "" for name in FIELDS}
    draft["content"] = content or ""
    if embed is not None:
        draft["title"] = embed.title or ""
        draft["text"] = embed.description or ""
        draft["color"] = f"#{embed.color.value:06X}" if embed.color is not None else ""
        draft["image"] = embed.image.url or ""
        draft["footer"] = embed.footer.text or ""
    return draft


def dumps(draft: Mapping[str, Any]) -> str:
    return json.dumps({name: draft.get(name) or "" for name in FIELDS})


def loads(data: str) -> dict[str, Any]:
    try:
        found = json.loads(data)
    except (TypeError, ValueError):
        found = {}
    return {name: str(found.get(name) or "") if isinstance(found, dict) else "" for name in FIELDS}


def summary(draft: Mapping[str, Any], limit: int = 80) -> str:
    text = " ".join((draft.get("content") or draft.get("title") or draft.get("text") or "picture").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def send_kwargs(draft: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments of channel.send. @everyone and @here never ping; roles and people do."""
    kwargs: dict[str, Any] = {"allowed_mentions": discord.AllowedMentions(everyone=False, roles=True, users=True)}
    content = full_content(draft)
    if content:
        kwargs["content"] = content
    embed = build_embed(draft)
    if embed is not None:
        kwargs["embed"] = embed
    return kwargs
