"""Database tables and methods added in version 10: the shared ban list, modmail, ban appeals, the command error log, the website's
history of changes, the Raspberry Pi health samples, and searching the cases.

Like database_extras.py, `Database` inherits these, so `bot.db.netban_add(...)` works like every other database call. Every table is
created with `IF NOT EXISTS`, so an older database gains the new tables the first time it is opened and nothing already there is touched.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

V10_SCHEMA = """
CREATE TABLE IF NOT EXISTS netbans (
    user_id          INTEGER PRIMARY KEY,
    reason           TEXT    NOT NULL DEFAULT '',
    source_guild_id  INTEGER NOT NULL,
    added_by         INTEGER NOT NULL DEFAULT 0,
    created_at       INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS modmail (
    thread_id   INTEGER PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'open',
    created_at  INTEGER NOT NULL,
    closed_at   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_modmail_user ON modmail (user_id, status);

CREATE TABLE IF NOT EXISTS appeals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    case_number  INTEGER NOT NULL DEFAULT 0,
    text         TEXT    NOT NULL,
    status       TEXT    NOT NULL DEFAULT 'open',
    created_at   INTEGER NOT NULL,
    decided_by   INTEGER NOT NULL DEFAULT 0,
    decided_at   INTEGER,
    note         TEXT    NOT NULL DEFAULT '',
    channel_id   INTEGER NOT NULL DEFAULT 0,
    message_id   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_appeals_user ON appeals (guild_id, user_id, status);

CREATE TABLE IF NOT EXISTS command_errors (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        INTEGER NOT NULL,
    guild_id  INTEGER NOT NULL DEFAULT 0,
    command   TEXT    NOT NULL,
    error     TEXT    NOT NULL,
    detail    TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS dashboard_history (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       INTEGER NOT NULL,
    address  TEXT    NOT NULL DEFAULT '',
    kind     TEXT    NOT NULL,
    summary  TEXT    NOT NULL,
    detail   TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS health_samples (
    at            INTEGER PRIMARY KEY,
    temp_c        REAL,
    mem_used_mb   REAL,
    mem_total_mb  REAL,
    disk_used_gb  REAL,
    disk_total_gb REAL,
    load1         REAL,
    throttled     INTEGER NOT NULL DEFAULT 0
);
"""

MAX_ERRORS_KEPT = 500
MAX_HISTORY_KEPT = 2000


@dataclass(slots=True)
class NetBan:
    user_id: int
    reason: str
    source_guild_id: int
    added_by: int
    created_at: int


@dataclass(slots=True)
class Appeal:
    id: int
    guild_id: int
    user_id: int
    case_number: int
    text: str
    status: str
    created_at: int
    decided_by: int
    decided_at: int | None
    note: str
    channel_id: int
    message_id: int


def _appeal(row: Any) -> Appeal:
    return Appeal(row["id"], row["guild_id"], row["user_id"], row["case_number"], row["text"], row["status"], row["created_at"],
                  row["decided_by"], row["decided_at"], row["note"], row["channel_id"], row["message_id"])


class V10Mixin:
    """Mixed into Database; uses its _execute, _fetchone and _fetchall."""

    # ------------------------------------------------------------------ the shared ban list

    async def netban_add(self, user_id: int, reason: str, source_guild_id: int, added_by: int = 0) -> bool:
        """True when the person was added now, False when they were on the list already (the first entry is kept)."""
        rowcount, _ = await self._execute(
            "INSERT OR IGNORE INTO netbans (user_id, reason, source_guild_id, added_by, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, reason[:500], source_guild_id, added_by, int(time.time())))
        return rowcount > 0

    async def netban_get(self, user_id: int) -> NetBan | None:
        row = await self._fetchone("SELECT * FROM netbans WHERE user_id = ?", (user_id,))
        return NetBan(row["user_id"], row["reason"], row["source_guild_id"], row["added_by"], row["created_at"]) if row else None

    async def netban_remove(self, user_id: int) -> bool:
        rowcount, _ = await self._execute("DELETE FROM netbans WHERE user_id = ?", (user_id,))
        return rowcount > 0

    async def netban_list(self, limit: int = 25, offset: int = 0) -> list[NetBan]:
        rows = await self._fetchall("SELECT * FROM netbans ORDER BY created_at DESC, user_id LIMIT ? OFFSET ?",
                                    (max(1, min(200, int(limit))), max(0, int(offset))))
        return [NetBan(r["user_id"], r["reason"], r["source_guild_id"], r["added_by"], r["created_at"]) for r in rows]

    async def netban_count(self) -> int:
        row = await self._fetchone("SELECT COUNT(*) AS n FROM netbans")
        return int(row["n"])

    # ------------------------------------------------------------------ modmail

    async def modmail_open(self, thread_id: int, guild_id: int, user_id: int) -> None:
        await self._execute("INSERT OR REPLACE INTO modmail (thread_id, guild_id, user_id, status, created_at, closed_at) "
                            "VALUES (?, ?, ?, 'open', ?, NULL)", (thread_id, guild_id, user_id, int(time.time())))

    async def modmail_for_user(self, user_id: int) -> list[tuple[int, int]]:
        """(thread id, server id) of every open conversation this person has, newest first."""
        rows = await self._fetchall("SELECT thread_id, guild_id FROM modmail WHERE user_id = ? AND status = 'open' ORDER BY created_at DESC",
                                    (user_id,))
        return [(r["thread_id"], r["guild_id"]) for r in rows]

    async def modmail_in_guild(self, guild_id: int, user_id: int) -> int | None:
        row = await self._fetchone("SELECT thread_id FROM modmail WHERE guild_id = ? AND user_id = ? AND status = 'open' "
                                   "ORDER BY created_at DESC", (guild_id, user_id))
        return int(row["thread_id"]) if row else None

    async def modmail_thread(self, thread_id: int) -> tuple[int, int, str] | None:
        """(server id, person id, status) of the conversation that lives in this thread."""
        row = await self._fetchone("SELECT guild_id, user_id, status FROM modmail WHERE thread_id = ?", (thread_id,))
        return (row["guild_id"], row["user_id"], row["status"]) if row else None

    async def modmail_close(self, thread_id: int) -> bool:
        rowcount, _ = await self._execute("UPDATE modmail SET status = 'closed', closed_at = ? WHERE thread_id = ? AND status = 'open'",
                                          (int(time.time()), thread_id))
        return rowcount > 0

    async def modmail_counts(self, guild_id: int) -> tuple[int, int]:
        """(open, closed) conversations of a server."""
        row = await self._fetchone("SELECT SUM(status = 'open') AS o, SUM(status = 'closed') AS c FROM modmail WHERE guild_id = ?", (guild_id,))
        return int(row["o"] or 0), int(row["c"] or 0)

    # ------------------------------------------------------------------ appeals

    async def appeal_create(self, guild_id: int, user_id: int, case_number: int, text: str) -> int:
        _, appeal_id = await self._execute("INSERT INTO appeals (guild_id, user_id, case_number, text, created_at) VALUES (?, ?, ?, ?, ?)",
                                           (guild_id, user_id, case_number, text[:1900], int(time.time())))
        return int(appeal_id)

    async def appeal_get(self, appeal_id: int) -> Appeal | None:
        row = await self._fetchone("SELECT * FROM appeals WHERE id = ?", (appeal_id,))
        return _appeal(row) if row else None

    async def appeal_open_for(self, guild_id: int, user_id: int) -> Appeal | None:
        row = await self._fetchone("SELECT * FROM appeals WHERE guild_id = ? AND user_id = ? AND status = 'open' ORDER BY id DESC", (guild_id, user_id))
        return _appeal(row) if row else None

    async def appeal_last_denied(self, guild_id: int, user_id: int) -> Appeal | None:
        row = await self._fetchone("SELECT * FROM appeals WHERE guild_id = ? AND user_id = ? AND status = 'denied' "
                                   "ORDER BY decided_at DESC LIMIT 1", (guild_id, user_id))
        return _appeal(row) if row else None

    async def appeal_set_message(self, appeal_id: int, channel_id: int, message_id: int) -> None:
        await self._execute("UPDATE appeals SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, appeal_id))

    async def appeal_decide(self, appeal_id: int, status: str, decided_by: int, note: str = "") -> bool:
        """Approve or deny. Only an appeal that is still open can be decided, so two staff pressing at once cannot both win."""
        if status not in ("approved", "denied"):
            raise ValueError(status)
        rowcount, _ = await self._execute("UPDATE appeals SET status = ?, decided_by = ?, decided_at = ?, note = ? WHERE id = ? AND status = 'open'",
                                          (status, decided_by, int(time.time()), note[:500], appeal_id))
        return rowcount > 0

    async def appeal_counts(self, guild_id: int) -> dict[str, int]:
        rows = await self._fetchall("SELECT status, COUNT(*) AS n FROM appeals WHERE guild_id = ? GROUP BY status", (guild_id,))
        return {r["status"]: int(r["n"]) for r in rows}

    async def appeals_open(self) -> list[Appeal]:
        return [_appeal(r) for r in await self._fetchall("SELECT * FROM appeals WHERE status = 'open' AND message_id != 0")]

    # ------------------------------------------------------------------ the command error log

    async def error_add(self, guild_id: int, command: str, error: str, detail: str = "") -> None:
        async with self._lock:
            cursor = await self.conn.execute("INSERT INTO command_errors (at, guild_id, command, error, detail) VALUES (?, ?, ?, ?, ?)",
                                             (int(time.time()), guild_id, command[:100], error[:100], detail[:1500]))
            last = cursor.lastrowid
            await cursor.close()
            await self.conn.execute("DELETE FROM command_errors WHERE id <= ?", (int(last or 0) - MAX_ERRORS_KEPT,))
            await self.conn.commit()

    async def errors_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = await self._fetchall("SELECT * FROM command_errors ORDER BY id DESC LIMIT ?", (max(1, min(500, int(limit))),))
        return [dict(r) for r in rows]

    async def errors_summary(self, since: int) -> list[dict[str, Any]]:
        """Which commands failed how often since a time, the most frequent first."""
        rows = await self._fetchall("SELECT command, error, COUNT(*) AS n, MAX(at) AS last FROM command_errors WHERE at >= ? "
                                    "GROUP BY command, error ORDER BY n DESC, last DESC LIMIT 20", (since,))
        return [dict(r) for r in rows]

    async def errors_count(self, since: int) -> int:
        row = await self._fetchone("SELECT COUNT(*) AS n FROM command_errors WHERE at >= ?", (since,))
        return int(row["n"])

    # ------------------------------------------------------------------ what was done on the website

    async def history_add(self, kind: str, summary: str, detail: str = "", address: str = "") -> None:
        async with self._lock:
            cursor = await self.conn.execute("INSERT INTO dashboard_history (at, address, kind, summary, detail) VALUES (?, ?, ?, ?, ?)",
                                             (int(time.time()), address[:80], kind[:30], summary[:300], detail[:3000]))
            last = cursor.lastrowid
            await cursor.close()
            await self.conn.execute("DELETE FROM dashboard_history WHERE id <= ?", (int(last or 0) - MAX_HISTORY_KEPT,))
            await self.conn.commit()

    async def history_list(self, limit: int = 50, offset: int = 0, kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM dashboard_history"
        params: list[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        params += [max(1, min(200, int(limit))), max(0, int(offset))]
        return [dict(r) for r in await self._fetchall(sql, params)]

    async def history_count(self, kind: str | None = None) -> int:
        if kind:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM dashboard_history WHERE kind = ?", (kind,))
        else:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM dashboard_history")
        return int(row["n"])

    # ------------------------------------------------------------------ Raspberry Pi health samples

    async def sample_add(self, at: int, temp_c: float | None, mem_used_mb: float | None, mem_total_mb: float | None,
                         disk_used_gb: float | None, disk_total_gb: float | None, load1: float | None, throttled: int = 0) -> None:
        await self._execute("INSERT OR REPLACE INTO health_samples (at, temp_c, mem_used_mb, mem_total_mb, disk_used_gb, disk_total_gb, load1, throttled) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (int(at), temp_c, mem_used_mb, mem_total_mb, disk_used_gb, disk_total_gb, load1, int(throttled)))

    async def samples_since(self, since: int) -> list[dict[str, Any]]:
        return [dict(r) for r in await self._fetchall("SELECT * FROM health_samples WHERE at >= ? ORDER BY at", (int(since),))]

    async def samples_prune(self, before: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM health_samples WHERE at < ?", (int(before),))
        return rowcount

    # ------------------------------------------------------------------ searching the cases (the website's case browser)

    async def search_cases(self, guild_id: int, *, user_id: int | None = None, moderator_id: int | None = None,
                           action: str | None = None, text: str = "", limit: int = 25, offset: int = 0):
        """(cases, how many match) with the newest first. `text` looks inside the reason."""
        from .database import Case  # (database.py imports this file, so the import waits until it is needed)
        where, params = ["guild_id = ?"], [guild_id]  # type: list[str], list[Any]
        if user_id is not None:
            where.append("user_id = ?")
            params.append(user_id)
        if moderator_id is not None:
            where.append("moderator_id = ?")
            params.append(moderator_id)
        if action:
            where.append("action = ?")
            params.append(action)
        if text:
            where.append("reason LIKE ? ESCAPE '\\'")
            params.append("%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        clause = " AND ".join(where)
        total = await self._fetchone(f"SELECT COUNT(*) AS n FROM cases WHERE {clause}", params)
        rows = await self._fetchall(f"SELECT * FROM cases WHERE {clause} ORDER BY case_number DESC LIMIT ? OFFSET ?",
                                    [*params, max(1, min(5000, int(limit))), max(0, int(offset))])
        return [Case.from_row(row) for row in rows], int(total["n"])

    async def case_counts(self, guild_id: int, user_id: int) -> dict[str, int]:
        """How many cases of each kind a member has (for the top of their history)."""
        rows = await self._fetchall("SELECT action, COUNT(*) AS n FROM cases WHERE guild_id = ? AND user_id = ? GROUP BY action ORDER BY n DESC",
                                    (guild_id, user_id))
        return {r["action"]: int(r["n"]) for r in rows}

    async def case_actions(self, guild_id: int) -> list[str]:
        """The kinds of action that appear in a server's cases (for the filter list)."""
        rows = await self._fetchall("SELECT DISTINCT action FROM cases WHERE guild_id = ? ORDER BY action", (guild_id,))
        return [r["action"] for r in rows]
