"""Database tables and methods added in version 14: prestige counts and saved-for-later messages (bookmarks).

Like database_v13.py, `Database` inherits these, so `bot.db.prestige_get(...)` works like every other database call. The tables are
created with `IF NOT EXISTS`, so an older database gains them the first time it is opened and nothing already there is touched.
"""

from __future__ import annotations

from typing import Any

from . import prestige_engine

V14_SCHEMA = """
CREATE TABLE IF NOT EXISTS xp_prestige (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    count     INTEGER NOT NULL DEFAULT 0 CHECK (count >= 0),
    last_at   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    guild_id      INTEGER NOT NULL,
    channel_id    INTEGER NOT NULL,
    message_id    INTEGER NOT NULL,
    author_id     INTEGER NOT NULL DEFAULT 0,
    author_name   TEXT    NOT NULL DEFAULT '',
    guild_name    TEXT    NOT NULL DEFAULT '',
    channel_name  TEXT    NOT NULL DEFAULT '',
    content       TEXT    NOT NULL DEFAULT '',
    files         TEXT    NOT NULL DEFAULT '',
    saved_at      INTEGER NOT NULL,
    UNIQUE (user_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_bookmarks_user  ON bookmarks (user_id, saved_at);
CREATE INDEX IF NOT EXISTS idx_bookmarks_guild ON bookmarks (guild_id);
"""


class V14Mixin:
    # ------------------------------------------------------------------ prestige

    async def prestige_get(self, guild_id: int, user_id: int) -> int:
        """How many times this member has prestiged in this server (0 for most people)."""
        row = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT count FROM xp_prestige WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return int(row["count"]) if row else 0

    async def prestige_extra(self, guild_id: int, user_id: int, amount: int) -> int:
        """What the member's prestige boost adds on top of `amount` (XP or coins). 0 when they have none."""
        if amount <= 0:
            return 0
        return prestige_engine.extra(amount, await self.prestige_get(guild_id, user_id))

    async def prestige_claim(self, guild_id: int, user_id: int, now: int) -> tuple[int, int, int] | None:
        """Turn a full lap of XP into prestige, in one step that can't be done twice.

        Returns (times, the new prestige count, the XP left over), or None when the member hasn't earned a prestige.
        """
        async with self._lock:  # type: ignore[attr-defined]
            try:
                async with self.conn.execute(  # type: ignore[attr-defined]
                        "SELECT xp FROM xp_members WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return None
                times, remaining = prestige_engine.cycles(row["xp"])
                if times <= 0:
                    return None
                changed = await self._run(  # type: ignore[attr-defined]
                    "UPDATE xp_members SET xp = ? WHERE guild_id = ? AND user_id = ? AND xp = ?", (remaining, guild_id, user_id, row["xp"]))
                if not changed:
                    await self.conn.rollback()  # type: ignore[attr-defined]
                    return None
                await self._run(  # type: ignore[attr-defined]
                    "INSERT INTO xp_prestige (guild_id, user_id, count, last_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (guild_id, user_id) DO UPDATE SET count = count + excluded.count, last_at = excluded.last_at",
                    (guild_id, user_id, times, int(now)))
                async with self.conn.execute(  # type: ignore[attr-defined]
                        "SELECT count FROM xp_prestige WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                    count = int((await cursor.fetchone())["count"])
                await self.conn.commit()  # type: ignore[attr-defined]
            except BaseException:
                await self.conn.rollback()  # type: ignore[attr-defined]
                raise
        return times, count, remaining

    async def prestige_set(self, guild_id: int, user_id: int, count: int, now: int = 0) -> None:
        """Staff override (and tests): set the prestige count directly. 0 removes it."""
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO xp_prestige (guild_id, user_id, count, last_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET count = excluded.count, last_at = excluded.last_at",
            (guild_id, user_id, max(0, int(count)), int(now)))

    # ------------------------------------------------------------------ bookmarks (messages saved for later)

    async def bookmark_add(self, user_id: int, guild_id: int, channel_id: int, message_id: int, *, author_id: int, author_name: str,
                           guild_name: str, channel_name: str, content: str, files: str, saved_at: int, limit: int) -> str:
        """Save a message for a member. Returns "saved", "again" (it was already saved) or "full" (they are at their limit)."""
        row = await self._fetchone("SELECT 1 AS found FROM bookmarks WHERE user_id = ? AND message_id = ?", (user_id, message_id))  # type: ignore[attr-defined]
        if row:
            return "again"
        if await self.bookmark_count(user_id) >= limit:
            return "full"
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "INSERT OR IGNORE INTO bookmarks (user_id, guild_id, channel_id, message_id, author_id, author_name, guild_name, channel_name, "
            "content, files, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, guild_id, channel_id, message_id, author_id, author_name[:100], guild_name[:100], channel_name[:100], content, files, int(saved_at)))
        return "saved" if rowcount else "again"

    async def bookmark_count(self, user_id: int) -> int:
        row = await self._fetchone("SELECT COUNT(*) AS n FROM bookmarks WHERE user_id = ?", (user_id,))  # type: ignore[attr-defined]
        return int(row["n"])

    async def bookmark_list(self, user_id: int, limit: int = 200) -> list[dict[str, Any]]:
        """The member's saved messages, newest first."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM bookmarks WHERE user_id = ? ORDER BY saved_at DESC, id DESC LIMIT ?", (user_id, max(1, int(limit))))
        return [dict(r) for r in rows]

    async def bookmark_get(self, user_id: int, bookmark_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM bookmarks WHERE user_id = ? AND id = ?", (user_id, bookmark_id))  # type: ignore[attr-defined]
        return dict(row) if row else None

    async def bookmark_remove(self, user_id: int, bookmark_id: int) -> bool:
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM bookmarks WHERE user_id = ? AND id = ?", (user_id, bookmark_id))
        return rowcount > 0

    async def bookmark_clear(self, user_id: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM bookmarks WHERE user_id = ?", (user_id,))  # type: ignore[attr-defined]
        return rowcount

    async def bookmark_delete_guild(self, guild_id: int) -> int:
        """The bot left a server: forget what was saved from it."""
        rowcount, _ = await self._execute("DELETE FROM bookmarks WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
        return rowcount
