"""Database tables and methods added in version 13: temporary roles, and the counts behind the website's activity page.

Like database_v12.py, `Database` inherits these, so `bot.db.temp_role_set(...)` works like every other database call. Every table is created
with `IF NOT EXISTS`, so an older database gains the new tables the first time it is opened and nothing already there is touched.

The activity tables hold counts only: how many messages were sent in an hour, how many people joined or left, how many seconds people spent
in voice channels, and how many messages each channel got on a day. They never hold who said what.
"""

from __future__ import annotations

from typing import Any

V13_SCHEMA = """
CREATE TABLE IF NOT EXISTS temp_roles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    role_id     INTEGER NOT NULL,
    given_by    INTEGER NOT NULL DEFAULT 0,
    reason      TEXT    NOT NULL DEFAULT '',
    given_at    INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    UNIQUE (guild_id, user_id, role_id)
);
CREATE INDEX IF NOT EXISTS idx_temp_roles_due ON temp_roles (expires_at);
CREATE INDEX IF NOT EXISTS idx_temp_roles_guild ON temp_roles (guild_id, expires_at);

CREATE TABLE IF NOT EXISTS activity_hours (
    guild_id       INTEGER NOT NULL,
    hour           INTEGER NOT NULL,
    messages       INTEGER NOT NULL DEFAULT 0,
    joins          INTEGER NOT NULL DEFAULT 0,
    leaves         INTEGER NOT NULL DEFAULT 0,
    voice_seconds  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, hour)
);

CREATE TABLE IF NOT EXISTS activity_channels (
    guild_id    INTEGER NOT NULL,
    day         INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    messages    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, day, channel_id)
);
"""


class V13Mixin:
    # ------------------------------------------------------------------ temporary roles

    async def temp_role_set(self, guild_id: int, user_id: int, role_id: int, given_by: int, reason: str, given_at: int, expires_at: int) -> None:
        """Remember that this member holds this role until `expires_at`. Giving it again replaces the old time."""
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO temp_roles (guild_id, user_id, role_id, given_by, reason, given_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, role_id) DO UPDATE SET given_by = excluded.given_by, reason = excluded.reason, "
            "given_at = excluded.given_at, expires_at = excluded.expires_at",
            (guild_id, user_id, role_id, given_by, reason[:300], int(given_at), int(expires_at)))

    async def temp_role_get(self, guild_id: int, user_id: int, role_id: int) -> dict[str, Any] | None:
        row = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT * FROM temp_roles WHERE guild_id = ? AND user_id = ? AND role_id = ?", (guild_id, user_id, role_id))
        return dict(row) if row else None

    async def temp_role_delete(self, guild_id: int, user_id: int, role_id: int) -> bool:
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM temp_roles WHERE guild_id = ? AND user_id = ? AND role_id = ?", (guild_id, user_id, role_id))
        return rowcount > 0

    async def temp_roles_due(self, now: int, limit: int = 200) -> list[dict[str, Any]]:
        """Every temporary role whose time is up, oldest first."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM temp_roles WHERE expires_at <= ? ORDER BY expires_at, id LIMIT ?", (int(now), max(1, int(limit))))
        return [dict(r) for r in rows]

    async def temp_roles_for_guild(self, guild_id: int, limit: int = 500) -> list[dict[str, Any]]:
        """All the temporary roles in one server, the ones ending soonest first."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM temp_roles WHERE guild_id = ? ORDER BY expires_at, id LIMIT ?", (guild_id, max(1, int(limit))))
        return [dict(r) for r in rows]

    async def temp_roles_for_member(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM temp_roles WHERE guild_id = ? AND user_id = ? ORDER BY expires_at, id", (guild_id, user_id))
        return [dict(r) for r in rows]

    async def temp_roles_delete_role(self, guild_id: int, role_id: int) -> int:
        """Forget every member's temporary hold on a role (the role was deleted)."""
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM temp_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
        return rowcount

    async def temp_roles_delete_guild(self, guild_id: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM temp_roles WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        return rowcount

    async def temp_roles_count(self, guild_id: int | None = None) -> int:
        if guild_id is None:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM temp_roles")  # type: ignore[attr-defined]
        else:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM temp_roles WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        return int(row["n"])

    # ------------------------------------------------------------------ activity counts

    async def activity_add_hour(self, guild_id: int, hour: int, messages: int = 0, joins: int = 0, leaves: int = 0, voice_seconds: int = 0) -> None:
        """Adds to the numbers of one server in one hour (hours are counted from 1970-01-01 00:00 UTC)."""
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO activity_hours (guild_id, hour, messages, joins, leaves, voice_seconds) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, hour) DO UPDATE SET messages = messages + excluded.messages, joins = joins + excluded.joins, "
            "leaves = leaves + excluded.leaves, voice_seconds = voice_seconds + excluded.voice_seconds",
            (guild_id, int(hour), int(messages), int(joins), int(leaves), int(voice_seconds)))

    async def activity_add_channel(self, guild_id: int, day: int, channel_id: int, messages: int) -> None:
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO activity_channels (guild_id, day, channel_id, messages) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, day, channel_id) DO UPDATE SET messages = messages + excluded.messages",
            (guild_id, int(day), channel_id, int(messages)))

    async def activity_hours_since(self, guild_id: int, first_hour: int) -> list[dict[str, Any]]:
        """One row per hour that has any numbers, oldest first: {hour, messages, joins, leaves, voice_seconds}."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT hour, messages, joins, leaves, voice_seconds FROM activity_hours WHERE guild_id = ? AND hour >= ? ORDER BY hour",
            (guild_id, int(first_hour)))
        return [dict(r) for r in rows]

    async def activity_top_channels(self, guild_id: int, first_day: int, limit: int = 10) -> list[dict[str, Any]]:
        """The busiest channels since `first_day`: [{channel_id, messages}], busiest first."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT channel_id, SUM(messages) AS messages FROM activity_channels WHERE guild_id = ? AND day >= ? "
            "GROUP BY channel_id HAVING SUM(messages) > 0 ORDER BY messages DESC, channel_id LIMIT ?",
            (guild_id, int(first_day), max(1, min(100, int(limit)))))
        return [dict(r) for r in rows]

    async def activity_prune(self, before_hour: int, before_day: int) -> int:
        """Forget the numbers older than this. Returns how many rows went."""
        first, _ = await self._execute("DELETE FROM activity_hours WHERE hour < ?", (int(before_hour),))  # type: ignore[attr-defined]
        second, _ = await self._execute("DELETE FROM activity_channels WHERE day < ?", (int(before_day),))  # type: ignore[attr-defined]
        return first + second

    async def activity_delete_guild(self, guild_id: int) -> None:
        await self._execute("DELETE FROM activity_hours WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        await self._execute("DELETE FROM activity_channels WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
