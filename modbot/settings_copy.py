"""Copy the dashboard's settings from one server to another.

It goes through the same load and save steps as the settings boxes, so everything is checked exactly as if it had been typed.
Channels, categories, voice channels and roles are different things in every server: they are matched by name, and when the
other server has no match, its own choice is left as it is.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import web_engine as w
from .web_settings import Context, Field, Group, GROUPS

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

# Settings that only make sense in their own server.
NEVER_COPIED = {("appeals", "invite")}
# Tickets post a message and modmail or appeals need their staff channel: those are left to the person when nothing matches.
PICKS = ("channel", "category", "voice", "role")


@dataclass
class Result:
    title: str
    ok: bool
    note: str  # what happened, or why it was skipped


def _names(ctx: Context, kind: str) -> dict[int, str]:
    if kind == "channel":
        return {ident: name for ident, name, _ in ctx.channels()}
    if kind == "category":
        return dict(ctx.categories())
    if kind == "voice":
        return dict(ctx.voices())
    return dict(ctx.roles())


def _match(source: Context, target: Context, field: Field, value: Any) -> int | None:
    """The same-named channel or role in the other server, or None."""
    try:
        name = _names(source, field.kind).get(int(value or 0))
    except (TypeError, ValueError):
        return None
    if name is None:
        return None
    wanted = name.casefold()
    return next((ident for ident, other in _names(target, field.kind).items() if other.casefold() == wanted), None)


def _form_value(field: Field, value: Any) -> str:
    if field.kind == "bool":
        return "on" if value else ""
    return "" if value is None else str(value)


async def copy_group(group: Group, source: Context, target: Context) -> Result:
    wanted = await group.load(source)
    if wanted is None:
        return Result(group.title, False, "Not set up in the server you copy from.")
    current = await group.load(target)
    if current is None:
        return Result(group.title, False, "Not set up in the other server yet. Set it up there first.")
    form: dict[str, str] = {}
    unmatched: list[str] = []
    for field in group.all_fields():
        value = wanted.get(field.name)
        if (group.key, field.name) in NEVER_COPIED:
            value = current.get(field.name)
        elif field.kind in PICKS:
            if value:
                found = _match(source, target, field, value)
                if found is None:
                    unmatched.append(field.label)
                    value = current.get(field.name)
                else:
                    value = found
        if field.kind != "bool" and value in (None, 0) and field.kind in PICKS:
            value = ""
        form[field.name] = _form_value(field, value)
    try:
        await group.save(target, form)
    except w.FormError as error:
        return Result(group.title, False, str(error))
    except Exception:
        log.exception("Couldn't copy %s from server %s to %s", group.key, source.guild.id, target.guild.id)
        return Result(group.title, False, "Something went wrong. The Log page has the details.")
    if unmatched:
        return Result(group.title, True, "Copied. No channel or role with the same name for: " + ", ".join(unmatched)
                      + ". Those were left as they were.")
    return Result(group.title, True, "Copied.")


async def copy_thresholds(bot: "ModBot", source_id: int, target_id: int) -> Result:
    """The automatic punishments for collecting warnings (/config warnconfig)."""
    title = "Warning punishments"
    wanted = await bot.db.list_thresholds(source_id)
    if not wanted:
        return Result(title, False, "The server you copy from has none.")
    for old in await bot.db.list_thresholds(target_id):
        await bot.db.remove_threshold(target_id, old.warn_count)
    for item in wanted:
        await bot.db.set_threshold(target_id, item.warn_count, item.action, item.duration)
    return Result(title, True, f"Copied {len(wanted)}. They replace the ones that were there.")


THRESHOLDS_KEY = "warnings"
CHOICES: tuple[tuple[str, str], ...] = tuple((group.key, group.title) for group in GROUPS) + ((THRESHOLDS_KEY, "Warning punishments"),)


async def copy_settings(bot: "ModBot", source: Any, target: Any, keys: set[str]) -> list[Result]:
    """Copy the chosen boxes, one after another. A box that can't be saved doesn't stop the others."""
    results = [await copy_group(group, Context(bot, source), Context(bot, target)) for group in GROUPS if group.key in keys]
    if THRESHOLDS_KEY in keys:
        results.append(await copy_thresholds(bot, source.id, target.id))
    return results
