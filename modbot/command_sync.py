"""Skips asking Discord to update the slash commands when they have not changed since the last start.

Every start used to send the whole list of commands to Discord, and then look in every server for leftovers of an older run. Both take
a while and use up requests that Discord rations (a bot that restarts a lot can run into the limit). The commands only change when the
bot is updated, so a small file next to the database remembers a fingerprint of the list: the same fingerprint means nothing to do.

Delete the file data/commands-synced.json to force the commands to be sent again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STAMP_NAME = "commands-synced.json"


def stamp_path(database_path: str | None) -> Path | None:
    """The file lives next to the database (None for a database that isn't a file: nothing is remembered then)."""
    if not database_path or database_path == ":memory:":
        return None
    return Path(database_path).resolve().parent / STAMP_NAME


def scope_name(dev_guild_id: int | None) -> str:
    return f"guild:{dev_guild_id}" if dev_guild_id else "global"


def fingerprint(tree: Any, *, scope: str, application_id: int | None) -> str | None:
    """A short code for exactly what would be sent to Discord, or None when it can't be worked out (then the commands are always sent)."""
    try:
        payload = []
        for command in tree.get_commands():
            try:
                payload.append(command.to_dict(tree))
            except TypeError:  # older versions of discord.py take no argument
                payload.append(command.to_dict())
        text = json.dumps({"app": application_id, "scope": scope, "commands": payload}, sort_keys=True, default=str)
    except Exception:
        log.debug("Could not work out the fingerprint of the commands", exc_info=True)
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def read_stamp(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_stamp(path: Path | None, **fields: Any) -> None:
    """Saves the stamp (merged into what is there). Never raises: a stamp that can't be written only means the next start sends again."""
    if path is None:
        return
    data = read_stamp(path)
    data.update(fields)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(data), encoding="utf-8")
        temporary.replace(path)
    except (OSError, ValueError):
        log.debug("Could not write %s", path, exc_info=True)


def is_unchanged(path: Path | None, wanted: str | None, scope: str) -> bool:
    if path is None or wanted is None:
        return False
    stamp = read_stamp(path)
    return stamp.get("hash") == wanted and stamp.get("scope") == scope


def remember_sync(path: Path | None, wanted: str | None, scope: str) -> None:
    """After a successful send. Whether the old per-server leftovers were already cleared carries over while the scope stays the same."""
    if path is None:
        return
    before = read_stamp(path)
    cleaned = bool(before.get("cleaned")) and before.get("scope") == scope
    if wanted is None:
        try:
            path.unlink()
        except OSError:
            pass
        return
    write_stamp(path, hash=wanted, scope=scope, cleaned=cleaned)


def cleanup_needed(path: Path | None) -> bool:
    """Looking for commands that an older run left in single servers: needed once, not on every start."""
    return path is None or not read_stamp(path).get("cleaned")


def remember_cleanup(path: Path | None) -> None:
    if path is not None and read_stamp(path):
        write_stamp(path, cleaned=True)
