"""Putting an old backup back as the bot's database.

The running bot has its database open, so it can't swap the file under its own feet. Instead the dashboard *stages* the chosen
backup next to the database (`restore-pending.db`) and restarts the bot; the very first thing the new start does, before the
database is opened, is `apply_pending`: the staged copy is checked once more, the current database is kept as
`before-restore-….db` (so a restore can itself be undone), and the staged copy takes its place. If anything looks wrong the
current database is left exactly as it was."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path

log = logging.getLogger(__name__)

STAGED = "restore-pending.db"
KEEP_SAFETY_COPIES = 3
SAFETY_PREFIX = "before-restore-"


class RestoreError(Exception):
    """Something in the way: the message is written for the person who pressed the button."""


def _folder(database_path: str) -> Path | None:
    if not database_path or database_path == ":memory:":
        return None
    return Path(database_path).resolve().parent


def staged_path(database_path: str) -> Path | None:
    folder = _folder(database_path)
    return folder / STAGED if folder else None


def problem_with(path: Path) -> str | None:
    """Opens a database file and checks it is healthy and is one of this bot's (None when all is well; otherwise what is wrong)."""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as error:
        return f"it can't be opened ({error})"
    try:
        answer = connection.execute("PRAGMA quick_check").fetchone()
        if not answer or answer[0] != "ok":
            return "the database check failed"
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "cases" not in tables or "guild_settings" not in tables:
            return "it is not a database of this bot (it has no server settings or cases in it)"
    except sqlite3.Error as error:
        return f"the database check failed ({error})"
    finally:
        connection.close()
    return None


def is_pending(database_path: str) -> bool:
    path = staged_path(database_path)
    return bool(path and path.exists())


def stage(database_path: str, backup: Path) -> Path:
    """Copies a checked backup next to the database, ready for the next start. Raises RestoreError when it can't."""
    target = staged_path(database_path)
    if target is None:
        raise RestoreError("The database isn't a file on disk, so there is nothing to put a backup into.")
    bad = problem_with(backup)
    if bad:
        raise RestoreError(f"That backup can't be used: {bad}.")
    part = target.with_name(target.name + ".part")
    try:
        free = shutil.disk_usage(target.parent).free
        if free < backup.stat().st_size * 2 + 5 * 1024 * 1024:
            raise RestoreError("There isn't enough free disk space to put that backup in place.")
        shutil.copyfile(backup, part)
        os.replace(part, target)
    except OSError as error:
        raise RestoreError(f"The backup couldn't be copied ({error.strerror or error}).") from error
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
    return target


def cancel(database_path: str) -> bool:
    path = staged_path(database_path)
    if path is not None and path.exists():
        path.unlink()
        return True
    return False


def _checkpoint(path: Path) -> None:
    """Folds the write-ahead file into the main file, so that the main file alone holds everything."""
    try:
        connection = sqlite3.connect(str(path))
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            connection.close()
    except sqlite3.Error:
        pass


def _tidy_safety_copies(folder: Path) -> None:
    copies = sorted(p for p in folder.glob(SAFETY_PREFIX + "*.db"))
    for old in copies[:-KEEP_SAFETY_COPIES]:
        try:
            old.unlink()
        except OSError:
            pass


def apply_pending(database_path: str, now: float | None = None) -> str | None:
    """Called at the very start of the bot, before the database is opened. Returns a sentence about what happened (None when
    nothing was waiting). Never raises: a restore that can't happen must not stop the bot from starting."""
    staged = staged_path(database_path)
    if staged is None or not staged.exists():
        return None
    try:
        bad = problem_with(staged)
        if bad:
            staged.unlink()
            message = f"The backup that was waiting to be put back was thrown away because {bad}. The database was not changed."
            log.error(message)
            return message
        live = Path(database_path).resolve()
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time() if now is None else now))
        kept = None
        if live.exists():
            _checkpoint(live)
            kept = live.with_name(f"{SAFETY_PREFIX}{stamp}.db")
            shutil.copyfile(live, kept)
        for suffix in ("-wal", "-shm"):
            leftover = Path(str(live) + suffix)
            if leftover.exists():
                leftover.unlink()
        os.replace(staged, live)
        _tidy_safety_copies(live.parent)
        message = "The chosen backup was put back as the database." + (f" The database from before is kept as {kept.name}." if kept else "")
        log.warning(message)
        return message
    except Exception as error:  # nothing here may stop the bot from starting
        log.exception("Putting the backup back failed; starting with the database as it was")
        try:
            if staged.exists():
                staged.unlink()
        except OSError:
            pass
        return f"Putting the backup back did not work ({error}). The database was not changed."
