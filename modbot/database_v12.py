"""Database tables and methods added in version 12: how long commands take, who invited whom, what banned people looked like (for the
ban-evasion alert), and a few read-only lookups for the website's member page.

Like database_v10.py, `Database` inherits these, so `bot.db.stats_add(...)` works like every other database call. Every table is created with
`IF NOT EXISTS`, so an older database gains the new tables the first time it is opened and nothing already there is touched.
"""

from __future__ import annotations

from typing import Any

V12_SCHEMA = """
CREATE TABLE IF NOT EXISTS command_stats (
    day       INTEGER NOT NULL,
    command   TEXT    NOT NULL,
    calls     INTEGER NOT NULL DEFAULT 0,
    errors    INTEGER NOT NULL DEFAULT 0,
    total_ms  INTEGER NOT NULL DEFAULT 0,
    max_ms    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, command)
);

CREATE TABLE IF NOT EXISTS invite_joins (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    inviter_id  INTEGER NOT NULL DEFAULT 0,
    code        TEXT    NOT NULL DEFAULT '',
    certain     INTEGER NOT NULL DEFAULT 1,
    joined_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invite_joins_guild ON invite_joins (guild_id, joined_at);
CREATE INDEX IF NOT EXISTS idx_invite_joins_user ON invite_joins (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_invite_joins_inviter ON invite_joins (guild_id, inviter_id);

CREATE TABLE IF NOT EXISTS ban_marks (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    names      TEXT    NOT NULL DEFAULT '',
    avatar     TEXT    NOT NULL DEFAULT '',
    banned_at  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_ban_marks_user ON ban_marks (user_id);
"""


class V12Mixin:
    # ------------------------------------------------------------------ how long commands take

    async def stats_add(self, day: int, command: str, calls: int, errors: int, total_ms: int, max_ms: int) -> None:
        """Adds to the numbers of one command on one day (days are counted from 1970-01-01)."""
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO command_stats (day, command, calls, errors, total_ms, max_ms) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(day, command) DO UPDATE SET calls = calls + excluded.calls, errors = errors + excluded.errors, "
            "total_ms = total_ms + excluded.total_ms, max_ms = MAX(max_ms, excluded.max_ms)",
            (int(day), command, int(calls), int(errors), int(total_ms), int(max_ms)))

    async def stats_since(self, day: int) -> list[dict[str, Any]]:
        """One row per command since `day`: calls, errors, total_ms and the slowest single time (max_ms), slowest average first."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT command, SUM(calls) AS calls, SUM(errors) AS errors, SUM(total_ms) AS total_ms, MAX(max_ms) AS max_ms "
            "FROM command_stats WHERE day >= ? GROUP BY command HAVING SUM(calls) > 0 ORDER BY CAST(SUM(total_ms) AS REAL) / SUM(calls) DESC, command", (int(day),))
        return [dict(r) for r in rows]

    async def stats_prune(self, before_day: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM command_stats WHERE day < ?", (int(before_day),))  # type: ignore[attr-defined]
        return rowcount

    # ------------------------------------------------------------------ who invited whom

    async def invite_join_add(self, guild_id: int, user_id: int, inviter_id: int, code: str, certain: bool, joined_at: int) -> None:
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO invite_joins (guild_id, user_id, inviter_id, code, certain, joined_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, inviter_id, code, 1 if certain else 0, int(joined_at)))

    async def invite_join_for(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        """How this member came in the last time they joined."""
        row = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT * FROM invite_joins WHERE guild_id = ? AND user_id = ? ORDER BY joined_at DESC, id DESC LIMIT 1", (guild_id, user_id))
        return dict(row) if row else None

    async def invite_joins_recent(self, guild_id: int, limit: int = 25) -> list[dict[str, Any]]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM invite_joins WHERE guild_id = ? ORDER BY joined_at DESC, id DESC LIMIT ?", (guild_id, max(1, min(200, int(limit)))))
        return [dict(r) for r in rows]

    async def invite_top_inviters(self, guild_id: int, since: int = 0, limit: int = 15) -> list[dict[str, Any]]:
        """Who brought the most people in: [{inviter_id, joins, sure}] (`sure` = the joins that were certain, not guesses)."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT inviter_id, COUNT(*) AS joins, SUM(certain) AS sure FROM invite_joins "
            "WHERE guild_id = ? AND inviter_id != 0 AND joined_at >= ? GROUP BY inviter_id ORDER BY joins DESC, inviter_id LIMIT ?",
            (guild_id, int(since), max(1, min(100, int(limit)))))
        return [dict(r) for r in rows]

    async def invite_joins_by(self, guild_id: int, inviter_id: int, limit: int = 25) -> list[dict[str, Any]]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM invite_joins WHERE guild_id = ? AND inviter_id = ? ORDER BY joined_at DESC, id DESC LIMIT ?",
            (guild_id, inviter_id, max(1, min(200, int(limit)))))
        return [dict(r) for r in rows]

    async def invite_joins_count(self, guild_id: int) -> int:
        row = await self._fetchone("SELECT COUNT(*) AS n FROM invite_joins WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        return int(row["n"])

    async def invite_joins_prune(self, before: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM invite_joins WHERE joined_at < ?", (int(before),))  # type: ignore[attr-defined]
        return rowcount

    # ------------------------------------------------------------------ what banned people looked like (the ban-evasion alert)

    async def mark_add(self, guild_id: int, user_id: int, names: str, avatar: str, banned_at: int) -> None:
        """Remember the names (one per line) and the profile picture (its hash) a banned person had."""
        await self._execute(  # type: ignore[attr-defined]
            "INSERT OR REPLACE INTO ban_marks (guild_id, user_id, names, avatar, banned_at) VALUES (?, ?, ?, ?, ?)",
            (guild_id, user_id, names[:400], avatar[:100], int(banned_at)))

    async def mark_remove(self, guild_id: int, user_id: int) -> bool:
        rowcount, _ = await self._execute("DELETE FROM ban_marks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))  # type: ignore[attr-defined]
        return rowcount > 0

    async def mark_get(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM ban_marks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))  # type: ignore[attr-defined]
        return dict(row) if row else None

    async def marks_for(self, guild_id: int, include_shared: bool = False, limit: int = 5000) -> list[dict[str, Any]]:
        """The bans of this server and, when asked, those of the people on the shared ban list (newest first)."""
        if include_shared:
            rows = await self._fetchall(  # type: ignore[attr-defined]
                "SELECT * FROM ban_marks WHERE guild_id = ? OR user_id IN (SELECT user_id FROM netbans) ORDER BY banned_at DESC LIMIT ?", (guild_id, int(limit)))
        else:
            rows = await self._fetchall("SELECT * FROM ban_marks WHERE guild_id = ? ORDER BY banned_at DESC LIMIT ?", (guild_id, int(limit)))  # type: ignore[attr-defined]
        return [dict(r) for r in rows]

    async def mark_last_ban(self, guild_id: int) -> int | None:
        """When the newest ban of this server happened."""
        row = await self._fetchone("SELECT MAX(banned_at) AS at FROM ban_marks WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        return int(row["at"]) if row and row["at"] is not None else None

    # ------------------------------------------------------------------ looking at one member (the website's member page; nothing here writes)

    async def appeals_of(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT id, case_number, text, status, created_at, decided_by, decided_at, note FROM appeals WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT 20",
            (guild_id, user_id))
        return [dict(r) for r in rows]

    async def modmail_of(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT thread_id, status, created_at, closed_at FROM modmail WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC LIMIT 20", (guild_id, user_id))
        return [dict(r) for r in rows]

    async def eco_peek(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        """The coins of a member, without making an account for somebody who has none (eco_get does)."""
        row = await self._fetchone("SELECT wallet, bank, streak FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))  # type: ignore[attr-defined]
        return dict(row) if row else None
