from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import aiosqlite

from .database_extras import EXTRA_SCHEMA, ExtrasMixin
from .database_v10 import V10_SCHEMA, V10Mixin
from .database_v12 import V12_SCHEMA, V12Mixin
from .database_v13 import V13_SCHEMA, V13Mixin
from .database_v14 import V14_SCHEMA, V14Mixin
from .database_v16 import V16_SCHEMA, V16Mixin

SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_settings (
    guild_id            INTEGER PRIMARY KEY,
    modlog_channel_id   INTEGER,
    log_channel_id      INTEGER,
    welcome_channel_id  INTEGER,
    welcome_message     TEXT,
    autorole_id         INTEGER,
    dm_on_action        INTEGER NOT NULL DEFAULT 1,
    warn_expiry_days    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cases (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    case_number   INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    moderator_id  INTEGER NOT NULL,
    action        TEXT    NOT NULL,
    reason        TEXT,
    created_at    INTEGER NOT NULL,
    expires_at    INTEGER,
    active        INTEGER NOT NULL DEFAULT 1,
    UNIQUE (guild_id, case_number)
);
CREATE INDEX IF NOT EXISTS idx_cases_user      ON cases (guild_id, user_id);
CREATE INDEX IF NOT EXISTS idx_cases_moderator ON cases (guild_id, moderator_id);
CREATE INDEX IF NOT EXISTS idx_cases_expiry    ON cases (action, active, expires_at);

CREATE TABLE IF NOT EXISTS notes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    moderator_id  INTEGER NOT NULL,
    content       TEXT    NOT NULL,
    created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notes_user ON notes (guild_id, user_id);

CREATE TABLE IF NOT EXISTS warn_thresholds (
    guild_id    INTEGER NOT NULL,
    warn_count  INTEGER NOT NULL,
    action      TEXT    NOT NULL,
    duration    INTEGER,
    PRIMARY KEY (guild_id, warn_count)
);

CREATE TABLE IF NOT EXISTS kv_config (
    guild_id  INTEGER NOT NULL,
    key       TEXT    NOT NULL,
    value     TEXT    NOT NULL,
    PRIMARY KEY (guild_id, key)
);

CREATE TABLE IF NOT EXISTS giveaways (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    channel_id    INTEGER NOT NULL,
    message_id    INTEGER,
    host_id       INTEGER NOT NULL,
    prize         TEXT    NOT NULL,
    winner_count  INTEGER NOT NULL DEFAULT 1,
    ends_at       INTEGER NOT NULL,
    ended         INTEGER NOT NULL DEFAULT 0,
    winners       TEXT    NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_giveaways_due   ON giveaways (ended, ends_at);
CREATE INDEX IF NOT EXISTS idx_giveaways_guild ON giveaways (guild_id, ended);
CREATE INDEX IF NOT EXISTS idx_giveaways_msg   ON giveaways (message_id);

CREATE TABLE IF NOT EXISTS giveaway_entries (
    giveaway_id  INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    PRIMARY KEY (giveaway_id, user_id)
);

CREATE TABLE IF NOT EXISTS voice_rooms (
    channel_id  INTEGER PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    owner_id    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS xp_members (
    guild_id        INTEGER NOT NULL,
    user_id         INTEGER NOT NULL,
    xp              INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
    messages        INTEGER NOT NULL DEFAULT 0,
    rewarded_level  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_xp_rank ON xp_members (guild_id, xp DESC);

CREATE TABLE IF NOT EXISTS eco_accounts (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    wallet      INTEGER NOT NULL DEFAULT 0 CHECK (wallet >= 0),
    bank        INTEGER NOT NULL DEFAULT 0 CHECK (bank >= 0),
    streak      INTEGER NOT NULL DEFAULT 0,
    last_daily  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS eco_cooldowns (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    action    TEXT    NOT NULL,
    until     INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, action)
);

CREATE TABLE IF NOT EXISTS inventory (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    item      TEXT    NOT NULL,
    qty       INTEGER NOT NULL DEFAULT 0 CHECK (qty >= 0),
    PRIMARY KEY (guild_id, user_id, item)
);

CREATE TABLE IF NOT EXISTS tools (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    tool      TEXT    NOT NULL,
    tier      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, tool)
);

CREATE TABLE IF NOT EXISTS xp_boosts (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    until     INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS timed_roles (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    role_id     INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, role_id)
);
CREATE INDEX IF NOT EXISTS idx_timed_roles_due ON timed_roles (expires_at);

CREATE TABLE IF NOT EXISTS shop_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    name         TEXT    NOT NULL COLLATE NOCASE,
    description  TEXT    NOT NULL DEFAULT '',
    price        INTEGER NOT NULL CHECK (price > 0),
    role_id      INTEGER NOT NULL,
    hours        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (guild_id, name)
);

CREATE TABLE IF NOT EXISTS quest_progress (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    day       INTEGER NOT NULL,
    quest     TEXT    NOT NULL,
    progress  INTEGER NOT NULL DEFAULT 0,
    done      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, day, quest)
);

CREATE TABLE IF NOT EXISTS quest_streaks (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    streak    INTEGER NOT NULL DEFAULT 0,
    last_day  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS polls (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    message_id  INTEGER,
    kind        TEXT    NOT NULL DEFAULT 'poll',
    number      INTEGER NOT NULL DEFAULT 0,
    author_id   INTEGER NOT NULL,
    title       TEXT    NOT NULL,
    options     TEXT    NOT NULL,
    ends_at     INTEGER NOT NULL DEFAULT 0,
    closed      INTEGER NOT NULL DEFAULT 0,
    status      TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_polls_message ON polls (message_id);
CREATE INDEX IF NOT EXISTS idx_polls_due     ON polls (closed, ends_at);

CREATE TABLE IF NOT EXISTS poll_votes (
    poll_id  INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    choice   INTEGER NOT NULL,
    PRIMARY KEY (poll_id, user_id)
);

CREATE TABLE IF NOT EXISTS starboard (
    guild_id         INTEGER NOT NULL,
    message_id       INTEGER NOT NULL,
    channel_id       INTEGER NOT NULL,
    author_id        INTEGER NOT NULL,
    star_message_id  INTEGER,
    stars            INTEGER NOT NULL DEFAULT 0,
    rewarded         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, message_id)
);

CREATE TABLE IF NOT EXISTS birthdays (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    month     INTEGER NOT NULL,
    day       INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    text        TEXT    NOT NULL,
    due_at      INTEGER NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reminders_due  ON reminders (due_at);
CREATE INDEX IF NOT EXISTS idx_reminders_user ON reminders (guild_id, user_id);

CREATE TABLE IF NOT EXISTS lfg_posts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    message_id  INTEGER,
    host_id     INTEGER NOT NULL,
    game        TEXT    NOT NULL,
    size        INTEGER NOT NULL,
    note        TEXT    NOT NULL DEFAULT '',
    members     TEXT    NOT NULL DEFAULT '[]',
    status      TEXT    NOT NULL DEFAULT 'open',
    expires_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lfg_message ON lfg_posts (message_id);
CREATE INDEX IF NOT EXISTS idx_lfg_due     ON lfg_posts (status, expires_at);

CREATE TABLE IF NOT EXISTS trivia_posts (
    message_id  INTEGER PRIMARY KEY,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    question    TEXT    NOT NULL,
    day         INTEGER NOT NULL,
    choices     TEXT    NOT NULL,
    closed      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trivia_guild ON trivia_posts (guild_id, closed);

CREATE TABLE IF NOT EXISTS trivia_answers (
    message_id  INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    choice      INTEGER NOT NULL,
    correct     INTEGER NOT NULL,
    PRIMARY KEY (message_id, user_id)
);

CREATE TABLE IF NOT EXISTS trivia_streaks (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    streak    INTEGER NOT NULL DEFAULT 0,
    best      INTEGER NOT NULL DEFAULT 0,
    last_day  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""

SETTING_COLUMNS = frozenset(
    {
        "modlog_channel_id",
        "log_channel_id",
        "welcome_channel_id",
        "welcome_message",
        "autorole_id",
        "dm_on_action",
        "warn_expiry_days",
    }
)


@dataclass(slots=True)
class Case:
    id: int
    guild_id: int
    case_number: int
    user_id: int
    moderator_id: int
    action: str
    reason: str | None
    created_at: int
    expires_at: int | None
    active: bool

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Case":
        return cls(
            id=row["id"],
            guild_id=row["guild_id"],
            case_number=row["case_number"],
            user_id=row["user_id"],
            moderator_id=row["moderator_id"],
            action=row["action"],
            reason=row["reason"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            active=bool(row["active"]),
        )


@dataclass(slots=True)
class Note:
    id: int
    guild_id: int
    user_id: int
    moderator_id: int
    content: str
    created_at: int

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Note":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class Threshold:
    guild_id: int
    warn_count: int
    action: str
    duration: int | None

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Threshold":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class Giveaway:
    id: int
    guild_id: int
    channel_id: int
    message_id: int | None
    host_id: int
    prize: str
    winner_count: int
    ends_at: int
    ended: bool
    winners: list[int]

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Giveaway":
        return cls(
            id=row["id"],
            guild_id=row["guild_id"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            host_id=row["host_id"],
            prize=row["prize"],
            winner_count=row["winner_count"],
            ends_at=row["ends_at"],
            ended=bool(row["ended"]),
            winners=json.loads(row["winners"]),
        )


@dataclass(slots=True)
class VoiceRoom:
    channel_id: int
    guild_id: int
    owner_id: int

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "VoiceRoom":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class XpMember:
    guild_id: int
    user_id: int
    xp: int
    messages: int
    rewarded_level: int  # the highest level whose coin reward has already been paid
    prestige: int = 0  # how many times they went past level 100 (only filled in by xp_top)

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "XpMember":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class Account:
    guild_id: int
    user_id: int
    wallet: int
    bank: int
    streak: int
    last_daily: int

    @property
    def total(self) -> int:
        return self.wallet + self.bank

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Account":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class ShopItem:
    id: int
    guild_id: int
    name: str
    description: str
    price: int
    role_id: int
    hours: int  # 0 = the role is kept for good

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "ShopItem":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class Poll:
    id: int
    guild_id: int
    channel_id: int
    message_id: int | None
    kind: str  # "poll" or "suggestion"
    number: int  # suggestions are numbered per server (#1, #2, ...); polls use the id
    author_id: int
    title: str
    options: list[str]
    ends_at: int  # 0 = never closes by itself
    closed: bool
    status: str  # suggestions: "", "approved", "denied" or "considering"
    note: str  # the staff's reason

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Poll":
        return cls(
            id=row["id"],
            guild_id=row["guild_id"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            kind=row["kind"],
            number=row["number"],
            author_id=row["author_id"],
            title=row["title"],
            options=json.loads(row["options"]),
            ends_at=row["ends_at"],
            closed=bool(row["closed"]),
            status=row["status"],
            note=row["note"],
        )


@dataclass(slots=True)
class StarPost:
    guild_id: int
    message_id: int
    channel_id: int
    author_id: int
    star_message_id: int | None
    stars: int
    rewarded: bool

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "StarPost":
        return cls(
            guild_id=row["guild_id"],
            message_id=row["message_id"],
            channel_id=row["channel_id"],
            author_id=row["author_id"],
            star_message_id=row["star_message_id"],
            stars=row["stars"],
            rewarded=bool(row["rewarded"]),
        )


@dataclass(slots=True)
class Reminder:
    id: int
    guild_id: int
    user_id: int
    channel_id: int
    text: str
    due_at: int
    created_at: int

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Reminder":
        return cls(**{key: row[key] for key in row.keys()})


@dataclass(slots=True)
class LfgPost:
    id: int
    guild_id: int
    channel_id: int
    message_id: int | None
    host_id: int
    game: str
    size: int
    note: str
    members: list[int]
    status: str  # "open", "full" or "closed"
    expires_at: int

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "LfgPost":
        return cls(
            id=row["id"],
            guild_id=row["guild_id"],
            channel_id=row["channel_id"],
            message_id=row["message_id"],
            host_id=row["host_id"],
            game=row["game"],
            size=row["size"],
            note=row["note"],
            members=json.loads(row["members"]),
            status=row["status"],
            expires_at=row["expires_at"],
        )


class Database(ExtrasMixin, V10Mixin, V12Mixin, V13Mixin, V14Mixin, V16Mixin):
    """Thin async wrapper around SQLite. All writes are serialised through one lock."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._settings: dict[int, dict[str, Any]] = {}

    # ------------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        if self.path != ":memory:":
            await self._conn.execute("PRAGMA journal_mode=WAL")
            # With the write-ahead log, "NORMAL" waits for the memory card only at the checkpoints and not after every single save, which is
            # much faster on a Raspberry Pi. The file can never be damaged by it; a power cut can lose the last second or so of changes.
            await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.execute("PRAGMA temp_store=MEMORY")
        await self._conn.execute("PRAGMA cache_size=-16384")  # up to 16 MB of the database kept in memory (the number is in KB, negative)
        await self._conn.executescript(SCHEMA + EXTRA_SCHEMA + V10_SCHEMA + V12_SCHEMA + V13_SCHEMA + V14_SCHEMA + V16_SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ primitives

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() has not been called")
        return self._conn

    async def _execute(self, sql: str, params: Sequence[Any] = ()) -> tuple[int, int | None]:
        """Run a write and return (rowcount, lastrowid)."""
        async with self._lock:
            cursor = await self.conn.execute(sql, params)
            rowcount, lastrowid = cursor.rowcount, cursor.lastrowid
            await cursor.close()
            await self.conn.commit()
        return rowcount, lastrowid

    async def _run(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a write inside a lock the caller already holds, without committing. Returns the row count."""
        cursor = await self.conn.execute(sql, params)
        rowcount = cursor.rowcount
        await cursor.close()
        return rowcount

    async def _fetchone(self, sql: str, params: Sequence[Any] = ()) -> aiosqlite.Row | None:
        async with self.conn.execute(sql, params) as cursor:
            return await cursor.fetchone()

    async def _fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, params) as cursor:
            return list(await cursor.fetchall())

    # ------------------------------------------------------------------ guild settings

    async def get_settings(self, guild_id: int) -> dict[str, Any]:
        cached = self._settings.get(guild_id)
        if cached is None:
            await self._execute("INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)", (guild_id,))
            row = await self._fetchone("SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,))
            cached = dict(row)
            self._settings[guild_id] = cached
        return dict(cached)

    async def update_settings(self, guild_id: int, **fields: Any) -> None:
        unknown = set(fields) - SETTING_COLUMNS
        if unknown:
            raise ValueError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
        if not fields:
            return
        await self.get_settings(guild_id)  # make sure the row exists
        assignments = ", ".join(f"{column} = ?" for column in fields)
        await self._execute(
            f"UPDATE guild_settings SET {assignments} WHERE guild_id = ?",
            (*fields.values(), guild_id),
        )
        self._settings.pop(guild_id, None)

    # ------------------------------------------------------------------ cases

    async def create_case(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        action: str,
        reason: str | None,
        expires_at: int | None = None,
    ) -> Case:
        # The per-guild case number is computed inside the INSERT so two simultaneous
        # actions can never be handed the same number.
        _, case_id = await self._execute(
            """
            INSERT INTO cases (guild_id, case_number, user_id, moderator_id, action, reason, created_at, expires_at)
            VALUES (
                ?,
                (SELECT COALESCE(MAX(case_number), 0) + 1 FROM cases WHERE guild_id = ?),
                ?, ?, ?, ?, ?, ?
            )
            """,
            (guild_id, guild_id, user_id, moderator_id, action, reason, int(time.time()), expires_at),
        )
        row = await self._fetchone("SELECT * FROM cases WHERE id = ?", (case_id,))
        return Case.from_row(row)

    async def get_case(self, guild_id: int, case_number: int) -> Case | None:
        row = await self._fetchone(
            "SELECT * FROM cases WHERE guild_id = ? AND case_number = ?", (guild_id, case_number)
        )
        return Case.from_row(row) if row else None

    async def get_user_cases(
        self, guild_id: int, user_id: int, actions: Sequence[str] | None = None
    ) -> list[Case]:
        sql = "SELECT * FROM cases WHERE guild_id = ? AND user_id = ?"
        params: list[Any] = [guild_id, user_id]
        if actions:
            sql += f" AND action IN ({', '.join('?' for _ in actions)})"
            params.extend(actions)
        sql += " ORDER BY case_number DESC"
        return [Case.from_row(row) for row in await self._fetchall(sql, params)]

    async def get_user_warnings(
        self, guild_id: int, user_id: int, *, since: int | None = None, only_active: bool = True
    ) -> list[Case]:
        sql = "SELECT * FROM cases WHERE guild_id = ? AND user_id = ? AND action = 'warn'"
        params: list[Any] = [guild_id, user_id]
        if only_active:
            sql += " AND active = 1"
        if since is not None:
            sql += " AND created_at >= ?"
            params.append(since)
        sql += " ORDER BY case_number DESC"
        return [Case.from_row(row) for row in await self._fetchall(sql, params)]

    async def recent_cases(self, guild_id: int, limit: int = 15) -> list[Case]:
        """The newest cases of a server (the dashboard shows them)."""
        rows = await self._fetchall(
            "SELECT * FROM cases WHERE guild_id = ? ORDER BY case_number DESC LIMIT ?", (guild_id, max(1, min(100, int(limit))))
        )
        return [Case.from_row(row) for row in rows]

    async def count_active_warnings(self, guild_id: int, user_id: int, since: int | None = None) -> int:
        return len(await self.get_user_warnings(guild_id, user_id, since=since, only_active=True))

    async def update_case_reason(self, guild_id: int, case_number: int, reason: str) -> bool:
        rowcount, _ = await self._execute(
            "UPDATE cases SET reason = ? WHERE guild_id = ? AND case_number = ?",
            (reason, guild_id, case_number),
        )
        return rowcount > 0

    async def set_case_active(self, guild_id: int, case_number: int, active: bool) -> bool:
        rowcount, _ = await self._execute(
            "UPDATE cases SET active = ? WHERE guild_id = ? AND case_number = ?",
            (int(active), guild_id, case_number),
        )
        return rowcount > 0

    async def clear_warnings(self, guild_id: int, user_id: int) -> int:
        rowcount, _ = await self._execute(
            "UPDATE cases SET active = 0 WHERE guild_id = ? AND user_id = ? AND action = 'warn' AND active = 1",
            (guild_id, user_id),
        )
        return rowcount

    async def due_tempbans(self, now: int) -> list[Case]:
        rows = await self._fetchall(
            "SELECT * FROM cases WHERE action = 'tempban' AND active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        )
        return [Case.from_row(row) for row in rows]

    async def cancel_tempbans(self, guild_id: int, user_id: int) -> int:
        rowcount, _ = await self._execute(
            "UPDATE cases SET active = 0 WHERE guild_id = ? AND user_id = ? AND action = 'tempban' AND active = 1",
            (guild_id, user_id),
        )
        return rowcount

    async def get_moderator_stats(self, guild_id: int, moderator_id: int) -> dict[str, int]:
        rows = await self._fetchall(
            "SELECT action, COUNT(*) AS total FROM cases WHERE guild_id = ? AND moderator_id = ? GROUP BY action",
            (guild_id, moderator_id),
        )
        return {row["action"]: row["total"] for row in rows}

    async def get_guild_stats(self, guild_id: int) -> dict[str, int]:
        rows = await self._fetchall(
            "SELECT action, COUNT(*) AS total FROM cases WHERE guild_id = ? GROUP BY action", (guild_id,)
        )
        return {row["action"]: row["total"] for row in rows}

    # ------------------------------------------------------------------ notes

    async def add_note(self, guild_id: int, user_id: int, moderator_id: int, content: str) -> Note:
        _, note_id = await self._execute(
            "INSERT INTO notes (guild_id, user_id, moderator_id, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (guild_id, user_id, moderator_id, content, int(time.time())),
        )
        row = await self._fetchone("SELECT * FROM notes WHERE id = ?", (note_id,))
        return Note.from_row(row)

    async def get_notes(self, guild_id: int, user_id: int) -> list[Note]:
        rows = await self._fetchall(
            "SELECT * FROM notes WHERE guild_id = ? AND user_id = ? ORDER BY id DESC", (guild_id, user_id)
        )
        return [Note.from_row(row) for row in rows]

    async def delete_note(self, guild_id: int, note_id: int) -> bool:
        rowcount, _ = await self._execute(
            "DELETE FROM notes WHERE guild_id = ? AND id = ?", (guild_id, note_id)
        )
        return rowcount > 0

    # ------------------------------------------------------------------ warn thresholds

    async def set_threshold(self, guild_id: int, warn_count: int, action: str, duration: int | None) -> None:
        await self._execute(
            """
            INSERT INTO warn_thresholds (guild_id, warn_count, action, duration) VALUES (?, ?, ?, ?)
            ON CONFLICT (guild_id, warn_count) DO UPDATE SET action = excluded.action, duration = excluded.duration
            """,
            (guild_id, warn_count, action, duration),
        )

    async def remove_threshold(self, guild_id: int, warn_count: int) -> bool:
        rowcount, _ = await self._execute(
            "DELETE FROM warn_thresholds WHERE guild_id = ? AND warn_count = ?", (guild_id, warn_count)
        )
        return rowcount > 0

    async def get_threshold(self, guild_id: int, warn_count: int) -> Threshold | None:
        row = await self._fetchone(
            "SELECT * FROM warn_thresholds WHERE guild_id = ? AND warn_count = ?", (guild_id, warn_count)
        )
        return Threshold.from_row(row) if row else None

    async def list_thresholds(self, guild_id: int) -> list[Threshold]:
        rows = await self._fetchall(
            "SELECT * FROM warn_thresholds WHERE guild_id = ? ORDER BY warn_count", (guild_id,)
        )
        return [Threshold.from_row(row) for row in rows]

    # ------------------------------------------------------------------ generic JSON config

    async def get_json(self, guild_id: int, key: str, default: Any = None) -> Any:
        row = await self._fetchone(
            "SELECT value FROM kv_config WHERE guild_id = ? AND key = ?", (guild_id, key)
        )
        return json.loads(row["value"]) if row else default

    async def set_json(self, guild_id: int, key: str, value: Any) -> None:
        await self._execute(
            """
            INSERT INTO kv_config (guild_id, key, value) VALUES (?, ?, ?)
            ON CONFLICT (guild_id, key) DO UPDATE SET value = excluded.value
            """,
            (guild_id, key, json.dumps(value)),
        )

    async def delete_json(self, guild_id: int, key: str) -> None:
        await self._execute("DELETE FROM kv_config WHERE guild_id = ? AND key = ?", (guild_id, key))

    async def guilds_with_key(self, key: str) -> list[int]:
        rows = await self._fetchall("SELECT guild_id FROM kv_config WHERE key = ?", (key,))
        return [row["guild_id"] for row in rows]

    # ------------------------------------------------------------------ mutes (role-based, timed)

    async def due_mutes(self, now: int) -> list[Case]:
        rows = await self._fetchall(
            "SELECT * FROM cases WHERE action = 'mute' AND active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        )
        return [Case.from_row(row) for row in rows]

    async def cancel_mutes(self, guild_id: int, user_id: int) -> int:
        rowcount, _ = await self._execute(
            "UPDATE cases SET active = 0 WHERE guild_id = ? AND user_id = ? AND action = 'mute' AND active = 1",
            (guild_id, user_id),
        )
        return rowcount

    async def get_active_mute(self, guild_id: int, user_id: int, now: int) -> Case | None:
        """The member's current, unexpired mute — used to re-apply it if they leave and rejoin."""
        row = await self._fetchone(
            """
            SELECT * FROM cases
            WHERE guild_id = ? AND user_id = ? AND action = 'mute' AND active = 1 AND expires_at > ?
            ORDER BY case_number DESC LIMIT 1
            """,
            (guild_id, user_id, now),
        )
        return Case.from_row(row) if row else None

    # ------------------------------------------------------------------ giveaways

    async def create_giveaway(
        self, guild_id: int, channel_id: int, host_id: int, prize: str, winner_count: int, ends_at: int
    ) -> Giveaway:
        _, giveaway_id = await self._execute(
            """
            INSERT INTO giveaways (guild_id, channel_id, host_id, prize, winner_count, ends_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, channel_id, host_id, prize, winner_count, ends_at),
        )
        row = await self._fetchone("SELECT * FROM giveaways WHERE id = ?", (giveaway_id,))
        return Giveaway.from_row(row)

    async def set_giveaway_message(self, giveaway_id: int, message_id: int) -> None:
        await self._execute("UPDATE giveaways SET message_id = ? WHERE id = ?", (message_id, giveaway_id))

    async def delete_giveaway(self, giveaway_id: int) -> None:
        await self._execute("DELETE FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,))
        await self._execute("DELETE FROM giveaways WHERE id = ?", (giveaway_id,))

    async def get_giveaway(self, guild_id: int, giveaway_id: int) -> Giveaway | None:
        row = await self._fetchone(
            "SELECT * FROM giveaways WHERE id = ? AND guild_id = ?", (giveaway_id, guild_id)
        )
        return Giveaway.from_row(row) if row else None

    async def get_giveaway_by_message(self, message_id: int) -> Giveaway | None:
        row = await self._fetchone("SELECT * FROM giveaways WHERE message_id = ?", (message_id,))
        return Giveaway.from_row(row) if row else None

    async def list_active_giveaways(self, guild_id: int) -> list[Giveaway]:
        rows = await self._fetchall(
            "SELECT * FROM giveaways WHERE guild_id = ? AND ended = 0 ORDER BY ends_at", (guild_id,)
        )
        return [Giveaway.from_row(row) for row in rows]

    async def due_giveaways(self, now: int) -> list[Giveaway]:
        rows = await self._fetchall(
            "SELECT * FROM giveaways WHERE ended = 0 AND ends_at <= ? ORDER BY ends_at", (now,)
        )
        return [Giveaway.from_row(row) for row in rows]

    async def toggle_giveaway_entry(self, giveaway_id: int, user_id: int) -> bool:
        """Enter the giveaway, or leave it if already in. Returns True when the user is now entered."""
        removed, _ = await self._execute(
            "DELETE FROM giveaway_entries WHERE giveaway_id = ? AND user_id = ?", (giveaway_id, user_id)
        )
        if removed:
            return False
        await self._execute(
            "INSERT OR IGNORE INTO giveaway_entries (giveaway_id, user_id) VALUES (?, ?)", (giveaway_id, user_id)
        )
        return True

    async def get_giveaway_entries(self, giveaway_id: int) -> list[int]:
        rows = await self._fetchall(
            "SELECT user_id FROM giveaway_entries WHERE giveaway_id = ? ORDER BY user_id", (giveaway_id,)
        )
        return [row["user_id"] for row in rows]

    async def count_giveaway_entries(self, giveaway_id: int) -> int:
        row = await self._fetchone(
            "SELECT COUNT(*) AS total FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,)
        )
        return row["total"]

    async def claim_giveaway_end(self, giveaway_id: int) -> bool:
        """Mark the giveaway ended. Only one caller can win this, so a giveaway is never drawn twice."""
        rowcount, _ = await self._execute(
            "UPDATE giveaways SET ended = 1 WHERE id = ? AND ended = 0", (giveaway_id,)
        )
        return rowcount > 0

    async def set_giveaway_winners(self, giveaway_id: int, winners: list[int]) -> None:
        await self._execute("UPDATE giveaways SET winners = ? WHERE id = ?", (json.dumps(winners), giveaway_id))

    # ------------------------------------------------------------------ temporary voice rooms

    async def add_voice_room(self, channel_id: int, guild_id: int, owner_id: int) -> None:
        await self._execute(
            "INSERT OR REPLACE INTO voice_rooms (channel_id, guild_id, owner_id) VALUES (?, ?, ?)",
            (channel_id, guild_id, owner_id),
        )

    async def list_voice_rooms(self) -> list[VoiceRoom]:
        return [VoiceRoom.from_row(row) for row in await self._fetchall("SELECT * FROM voice_rooms")]

    async def set_voice_room_owner(self, channel_id: int, owner_id: int) -> bool:
        rowcount, _ = await self._execute(
            "UPDATE voice_rooms SET owner_id = ? WHERE channel_id = ?", (owner_id, channel_id)
        )
        return rowcount > 0

    async def delete_voice_room(self, channel_id: int) -> None:
        await self._execute("DELETE FROM voice_rooms WHERE channel_id = ?", (channel_id,))

    # ------------------------------------------------------------------ XP

    async def xp_add(self, guild_id: int, user_id: int, amount: int, *, message: bool = True) -> tuple[int, int]:
        """Add XP, counting it as one chat message unless `message` is False (voice time). Returns (xp_before, xp_after)."""
        async with self._lock:
            await self._run(
                "INSERT OR IGNORE INTO xp_members (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id)
            )
            async with self.conn.execute(
                "SELECT xp FROM xp_members WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
            ) as cursor:
                before = (await cursor.fetchone())["xp"]
            await self._run(
                "UPDATE xp_members SET xp = xp + ?, messages = messages + ? WHERE guild_id = ? AND user_id = ?",
                (amount, int(message), guild_id, user_id),
            )
            await self.conn.commit()
        return before, before + amount

    async def xp_get(self, guild_id: int, user_id: int) -> XpMember | None:
        row = await self._fetchone("SELECT * FROM xp_members WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return XpMember.from_row(row) if row else None

    async def xp_set(self, guild_id: int, user_id: int, xp: int, level: int) -> None:
        """Staff override. The coin reward of levels already paid for is never paid twice, and levels set by
        staff are marked as paid so they don't suddenly pay out on the member's next message."""
        await self._execute(
            "INSERT OR IGNORE INTO xp_members (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id)
        )
        await self._execute(
            "UPDATE xp_members SET xp = ?, rewarded_level = MAX(rewarded_level, ?) WHERE guild_id = ? AND user_id = ?",
            (max(0, xp), level, guild_id, user_id),
        )

    async def xp_reset(self, guild_id: int, user_id: int) -> bool:
        """Back to zero XP. `rewarded_level` is kept on purpose: levels already paid for can't be farmed again."""
        rowcount, _ = await self._execute(
            "UPDATE xp_members SET xp = 0, messages = 0 WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return rowcount > 0

    async def xp_top(self, guild_id: int, limit: int, offset: int = 0) -> list[XpMember]:
        """The leaderboard: most prestiges first, then most XP (a member who prestiged starts from low XP again but still ranks higher)."""
        rows = await self._fetchall(
            "SELECT m.*, COALESCE(p.count, 0) AS prestige FROM xp_members m "
            "LEFT JOIN xp_prestige p ON p.guild_id = m.guild_id AND p.user_id = m.user_id "
            "WHERE m.guild_id = ? AND (m.xp > 0 OR COALESCE(p.count, 0) > 0) "
            "ORDER BY prestige DESC, m.xp DESC, m.user_id LIMIT ? OFFSET ?",
            (guild_id, limit, offset),
        )
        return [XpMember.from_row(row) for row in rows]

    async def xp_count(self, guild_id: int) -> int:
        row = await self._fetchone(
            "SELECT COUNT(*) AS total FROM xp_members m LEFT JOIN xp_prestige p ON p.guild_id = m.guild_id AND p.user_id = m.user_id "
            "WHERE m.guild_id = ? AND (m.xp > 0 OR COALESCE(p.count, 0) > 0)", (guild_id,))
        return row["total"]

    async def xp_rank(self, guild_id: int, user_id: int) -> int | None:
        """1 = the most prestiges, then the most XP. None when the member has no XP yet."""
        mine = await self.xp_get(guild_id, user_id)
        mine_prestige = await self.prestige_get(guild_id, user_id)
        if mine is None or (mine.xp <= 0 and mine_prestige <= 0):
            return None
        row = await self._fetchone(
            "SELECT COUNT(*) AS ahead FROM xp_members m LEFT JOIN xp_prestige p ON p.guild_id = m.guild_id AND p.user_id = m.user_id "
            "WHERE m.guild_id = ? AND (COALESCE(p.count, 0) > ? OR (COALESCE(p.count, 0) = ? AND m.xp > ?))",
            (guild_id, mine_prestige, mine_prestige, mine.xp),
        )
        return row["ahead"] + 1

    async def claim_level_rewards(self, guild_id: int, user_id: int, level: int, reward_fn) -> tuple[int, int] | None:
        """Pay the coins for every level up to `level` that hasn't been paid yet, exactly once.

        `reward_fn(old_level, new_level)` returns the coins. XP and wallet are changed in one transaction.
        Returns (previously_paid_level, coins), or None when there was nothing new to pay.
        """
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT rewarded_level FROM xp_members WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None or row["rewarded_level"] >= level:
                    return None
                old = row["rewarded_level"]
                coins = max(0, int(reward_fn(old, level)))
                changed = await self._run(
                    "UPDATE xp_members SET rewarded_level = ? WHERE guild_id = ? AND user_id = ? AND rewarded_level = ?",
                    (level, guild_id, user_id, old),
                )
                if not changed:
                    await self.conn.rollback()
                    return None
                await self._run(
                    "INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id)
                )
                await self._run(
                    "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?",
                    (coins, guild_id, user_id),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return old, coins

    # ------------------------------------------------------------------ economy

    async def eco_get(self, guild_id: int, user_id: int) -> Account:
        await self._execute("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        row = await self._fetchone("SELECT * FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return Account.from_row(row)

    async def eco_adjust(self, guild_id: int, user_id: int, wallet: int = 0, bank: int = 0) -> Account | None:
        """Add (or, with negative numbers, take) coins in one step.

        Returns the new account, or None, changing nothing, when the wallet or bank would drop below zero.
        Because the check and the change happen in a single statement, two commands at the same moment can
        never spend the same coins twice.
        """
        await self._execute("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        rowcount, _ = await self._execute(
            "UPDATE eco_accounts SET wallet = wallet + ?, bank = bank + ? "
            "WHERE guild_id = ? AND user_id = ? AND wallet + ? >= 0 AND bank + ? >= 0",
            (wallet, bank, guild_id, user_id, wallet, bank),
        )
        if not rowcount:
            return None
        return await self.eco_get(guild_id, user_id)

    async def eco_transfer(self, guild_id: int, from_id: int, to_id: int, amount: int) -> bool:
        """Move coins from one wallet to another. All or nothing."""
        if amount <= 0 or from_id == to_id:
            return False
        async with self._lock:
            try:
                moved = await self._run(
                    "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                    (amount, guild_id, from_id, amount),
                )
                if not moved:
                    await self.conn.rollback()
                    return False
                await self._run(
                    "INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, to_id)
                )
                await self._run(
                    "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?",
                    (amount, guild_id, to_id),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return True

    async def eco_take_up_to(self, guild_id: int, user_id: int, amount: int) -> int:
        """Take up to `amount` from a wallet (less if that's all there is). Returns what was really taken."""
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT wallet FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                taken = min(max(0, amount), row["wallet"]) if row else 0
                if taken:
                    await self._run(
                        "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ?",
                        (taken, guild_id, user_id),
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return taken

    async def eco_transfer_up_to(self, guild_id: int, from_id: int, to_id: int, amount: int) -> int:
        """Move up to `amount` between wallets (less if the sender has less). Returns what was really moved."""
        if from_id == to_id:
            return 0
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT wallet FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, from_id)
                ) as cursor:
                    row = await cursor.fetchone()
                moved = min(max(0, amount), row["wallet"]) if row else 0
                if moved:
                    await self._run(
                        "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ?",
                        (moved, guild_id, from_id),
                    )
                    await self._run(
                        "INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, to_id)
                    )
                    await self._run(
                        "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?",
                        (moved, guild_id, to_id),
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return moved

    async def eco_take_total(self, guild_id: int, user_id: int, amount: int) -> int:
        """Staff removal: take `amount` from the wallet first, then the bank. Returns what was really taken."""
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT wallet, bank FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return 0
                taken = min(max(0, amount), row["wallet"] + row["bank"])
                from_wallet = min(taken, row["wallet"])
                from_bank = taken - from_wallet
                if taken:
                    await self._run(
                        "UPDATE eco_accounts SET wallet = wallet - ?, bank = bank - ? WHERE guild_id = ? AND user_id = ?",
                        (from_wallet, from_bank, guild_id, user_id),
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return taken

    async def eco_set(self, guild_id: int, user_id: int, wallet: int | None = None, bank: int | None = None) -> Account:
        """Staff override: set the wallet and/or bank to an exact amount."""
        await self._execute("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        if wallet is not None:
            await self._execute(
                "UPDATE eco_accounts SET wallet = ? WHERE guild_id = ? AND user_id = ?", (max(0, wallet), guild_id, user_id)
            )
        if bank is not None:
            await self._execute(
                "UPDATE eco_accounts SET bank = ? WHERE guild_id = ? AND user_id = ?", (max(0, bank), guild_id, user_id)
            )
        return await self.eco_get(guild_id, user_id)

    async def eco_reset(self, guild_id: int, user_id: int) -> None:
        await self._execute("DELETE FROM eco_accounts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        await self._execute("DELETE FROM eco_cooldowns WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def eco_record_daily(self, guild_id: int, user_id: int, coins: int, streak: int, now: int) -> Account:
        await self._execute("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        await self._execute(
            "UPDATE eco_accounts SET wallet = wallet + ?, streak = ?, last_daily = ? WHERE guild_id = ? AND user_id = ?",
            (coins, streak, now, guild_id, user_id),
        )
        return await self.eco_get(guild_id, user_id)

    async def eco_top(self, guild_id: int, limit: int, offset: int = 0) -> list[Account]:
        rows = await self._fetchall(
            "SELECT * FROM eco_accounts WHERE guild_id = ? AND wallet + bank > 0 "
            "ORDER BY wallet + bank DESC, user_id LIMIT ? OFFSET ?",
            (guild_id, limit, offset),
        )
        return [Account.from_row(row) for row in rows]

    async def eco_count(self, guild_id: int) -> int:
        row = await self._fetchone(
            "SELECT COUNT(*) AS total FROM eco_accounts WHERE guild_id = ? AND wallet + bank > 0", (guild_id,)
        )
        return row["total"]

    async def eco_rank(self, guild_id: int, user_id: int) -> int | None:
        mine = await self.eco_get(guild_id, user_id)
        if mine.total <= 0:
            return None
        row = await self._fetchone(
            "SELECT COUNT(*) AS ahead FROM eco_accounts WHERE guild_id = ? AND wallet + bank > ?", (guild_id, mine.total)
        )
        return row["ahead"] + 1

    # ------------------------------------------------------------------ economy cooldowns

    async def claim_cooldown(self, guild_id: int, user_id: int, action: str, now: int, seconds: int) -> int:
        """Start a cooldown unless one is already running. Returns 0 when it started, otherwise the seconds left.

        It is one statement, so two commands typed at the same instant can't both get through.
        """
        rowcount, _ = await self._execute(
            "INSERT INTO eco_cooldowns (guild_id, user_id, action, until) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, action) DO UPDATE SET until = excluded.until "
            "WHERE eco_cooldowns.until <= ?",
            (guild_id, user_id, action, now + seconds, now),
        )
        if rowcount:
            return 0
        return max(1, await self.cooldown_left(guild_id, user_id, action, now))

    async def cooldown_left(self, guild_id: int, user_id: int, action: str, now: int) -> int:
        row = await self._fetchone(
            "SELECT until FROM eco_cooldowns WHERE guild_id = ? AND user_id = ? AND action = ?",
            (guild_id, user_id, action),
        )
        return max(0, row["until"] - now) if row else 0

    async def set_cooldown(self, guild_id: int, user_id: int, action: str, until: int) -> None:
        await self._execute(
            "INSERT INTO eco_cooldowns (guild_id, user_id, action, until) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, action) DO UPDATE SET until = excluded.until",
            (guild_id, user_id, action, until),
        )

    async def clear_cooldown(self, guild_id: int, user_id: int, action: str) -> None:
        await self._execute(
            "DELETE FROM eco_cooldowns WHERE guild_id = ? AND user_id = ? AND action = ?", (guild_id, user_id, action)
        )

    async def prune_cooldowns(self, now: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM eco_cooldowns WHERE until <= ?", (now,))
        return rowcount

    # ------------------------------------------------------------------ inventory, tools and boosts

    async def inv_add(self, guild_id: int, user_id: int, item: str, qty: int = 1) -> int:
        """Add `qty` of an item to the member's inventory. Returns how many they have now."""
        if qty <= 0:
            return await self.inv_count(guild_id, user_id, item)
        await self._execute(
            "INSERT INTO inventory (guild_id, user_id, item, qty) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, item) DO UPDATE SET qty = qty + excluded.qty",
            (guild_id, user_id, item, qty),
        )
        return await self.inv_count(guild_id, user_id, item)

    async def inv_count(self, guild_id: int, user_id: int, item: str) -> int:
        row = await self._fetchone(
            "SELECT qty FROM inventory WHERE guild_id = ? AND user_id = ? AND item = ?", (guild_id, user_id, item)
        )
        return row["qty"] if row else 0

    async def inv_take(self, guild_id: int, user_id: int, item: str, qty: int) -> bool:
        """Remove `qty` of an item. All or nothing: False (and nothing changes) when they have fewer."""
        if qty <= 0:
            return False
        async with self._lock:
            try:
                taken = await self._run(
                    "UPDATE inventory SET qty = qty - ? WHERE guild_id = ? AND user_id = ? AND item = ? AND qty >= ?",
                    (qty, guild_id, user_id, item, qty),
                )
                if taken:
                    await self._run(
                        "DELETE FROM inventory WHERE guild_id = ? AND user_id = ? AND item = ? AND qty = 0",
                        (guild_id, user_id, item),
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return bool(taken)

    async def inv_take_all(self, guild_id: int, user_id: int, item: str) -> int:
        """Remove every one of an item and return how many there were."""
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT qty FROM inventory WHERE guild_id = ? AND user_id = ? AND item = ?", (guild_id, user_id, item)
                ) as cursor:
                    row = await cursor.fetchone()
                had = row["qty"] if row else 0
                if had:
                    await self._run(
                        "DELETE FROM inventory WHERE guild_id = ? AND user_id = ? AND item = ?", (guild_id, user_id, item)
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return had

    async def inv_list(self, guild_id: int, user_id: int) -> dict[str, int]:
        rows = await self._fetchall(
            "SELECT item, qty FROM inventory WHERE guild_id = ? AND user_id = ? AND qty > 0 ORDER BY item",
            (guild_id, user_id),
        )
        return {row["item"]: row["qty"] for row in rows}

    async def tool_tier(self, guild_id: int, user_id: int, tool: str) -> int:
        row = await self._fetchone(
            "SELECT tier FROM tools WHERE guild_id = ? AND user_id = ? AND tool = ?", (guild_id, user_id, tool)
        )
        return row["tier"] if row else 0

    async def tools_get(self, guild_id: int, user_id: int) -> dict[str, int]:
        rows = await self._fetchall("SELECT tool, tier FROM tools WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return {row["tool"]: row["tier"] for row in rows}

    async def tool_set(self, guild_id: int, user_id: int, tool: str, tier: int) -> None:
        await self._execute(
            "INSERT INTO tools (guild_id, user_id, tool, tier) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, tool) DO UPDATE SET tier = excluded.tier",
            (guild_id, user_id, tool, tier),
        )

    async def boost_until(self, guild_id: int, user_id: int) -> int:
        """When the member's double-XP boost ends (a past time or 0 when they have none)."""
        row = await self._fetchone("SELECT until FROM xp_boosts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return row["until"] if row else 0

    async def boost_extend(self, guild_id: int, user_id: int, seconds: int, now: int) -> int:
        """Add time to the double-XP boost (it starts now, or continues after the time left). Returns when it ends."""
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT until FROM xp_boosts WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                until = max(row["until"] if row else 0, now) + seconds
                await self._run(
                    "INSERT INTO xp_boosts (guild_id, user_id, until) VALUES (?, ?, ?) "
                    "ON CONFLICT (guild_id, user_id) DO UPDATE SET until = excluded.until",
                    (guild_id, user_id, until),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return until

    # ------------------------------------------------------------------ roles that run out

    async def timed_role_set(self, guild_id: int, user_id: int, role_id: int, expires_at: int) -> None:
        await self._execute(
            "INSERT INTO timed_roles (guild_id, user_id, role_id, expires_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, role_id) DO UPDATE SET expires_at = excluded.expires_at",
            (guild_id, user_id, role_id, expires_at),
        )

    async def timed_role_get(self, guild_id: int, user_id: int, role_id: int) -> int | None:
        row = await self._fetchone(
            "SELECT expires_at FROM timed_roles WHERE guild_id = ? AND user_id = ? AND role_id = ?",
            (guild_id, user_id, role_id),
        )
        return row["expires_at"] if row else None

    async def timed_roles_due(self, now: int) -> list[tuple[int, int, int]]:
        """(guild id, user id, role id) of every role whose time is up."""
        rows = await self._fetchall(
            "SELECT guild_id, user_id, role_id FROM timed_roles WHERE expires_at <= ? ORDER BY expires_at LIMIT 200",
            (now,),
        )
        return [(row["guild_id"], row["user_id"], row["role_id"]) for row in rows]

    async def timed_role_delete(self, guild_id: int, user_id: int, role_id: int) -> bool:
        removed, _ = await self._execute(
            "DELETE FROM timed_roles WHERE guild_id = ? AND user_id = ? AND role_id = ?", (guild_id, user_id, role_id)
        )
        return removed > 0

    # ------------------------------------------------------------------ the server's own shop items

    async def shop_add(self, guild_id: int, name: str, description: str, price: int, role_id: int, hours: int) -> ShopItem | None:
        """Add a role to the shop. None when an item with that name already exists."""
        try:
            _, item_id = await self._execute(
                "INSERT INTO shop_items (guild_id, name, description, price, role_id, hours) VALUES (?, ?, ?, ?, ?, ?)",
                (guild_id, name, description, price, role_id, hours),
            )
        except Exception as error:  # sqlite3.IntegrityError: the name is taken
            if "UNIQUE" in str(error).upper():
                return None
            raise
        row = await self._fetchone("SELECT * FROM shop_items WHERE id = ?", (item_id,))
        return ShopItem.from_row(row)

    async def shop_list(self, guild_id: int) -> list[ShopItem]:
        rows = await self._fetchall("SELECT * FROM shop_items WHERE guild_id = ? ORDER BY price, id", (guild_id,))
        return [ShopItem.from_row(row) for row in rows]

    async def shop_get(self, guild_id: int, item_id: int) -> ShopItem | None:
        row = await self._fetchone("SELECT * FROM shop_items WHERE guild_id = ? AND id = ?", (guild_id, item_id))
        return ShopItem.from_row(row) if row else None

    async def shop_find(self, guild_id: int, name: str) -> ShopItem | None:
        row = await self._fetchone("SELECT * FROM shop_items WHERE guild_id = ? AND name = ?", (guild_id, name))
        return ShopItem.from_row(row) if row else None

    async def shop_remove(self, guild_id: int, item_id: int) -> bool:
        removed, _ = await self._execute("DELETE FROM shop_items WHERE guild_id = ? AND id = ?", (guild_id, item_id))
        return removed > 0

    # ------------------------------------------------------------------ daily quests

    async def quest_add(self, guild_id: int, user_id: int, day: int, quest: str, amount: int, target: int) -> tuple[int, bool]:
        """Count progress on a quest. Returns (progress now, True if this very step finished it)."""
        async with self._lock:
            try:
                key = (guild_id, user_id, day, quest)
                await self._run(
                    "INSERT OR IGNORE INTO quest_progress (guild_id, user_id, day, quest) VALUES (?, ?, ?, ?)", key
                )
                await self._run(
                    "UPDATE quest_progress SET progress = MIN(progress + ?, ?) "
                    "WHERE guild_id = ? AND user_id = ? AND day = ? AND quest = ? AND done = 0",
                    (amount, target, *key),
                )
                async with self.conn.execute(
                    "SELECT progress, done FROM quest_progress WHERE guild_id = ? AND user_id = ? AND day = ? AND quest = ?",
                    key,
                ) as cursor:
                    row = await cursor.fetchone()
                finished = False
                if row["progress"] >= target and not row["done"]:
                    await self._run(
                        "UPDATE quest_progress SET done = 1 WHERE guild_id = ? AND user_id = ? AND day = ? AND quest = ?",
                        key,
                    )
                    finished = True
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return row["progress"], finished

    async def quest_rows(self, guild_id: int, user_id: int, day: int) -> dict[str, tuple[int, bool]]:
        rows = await self._fetchall(
            "SELECT quest, progress, done FROM quest_progress WHERE guild_id = ? AND user_id = ? AND day = ?",
            (guild_id, user_id, day),
        )
        return {row["quest"]: (row["progress"], bool(row["done"])) for row in rows}

    async def quest_streak(self, guild_id: int, user_id: int) -> tuple[int, int]:
        """(streak, the last day on which every quest was finished)."""
        row = await self._fetchone(
            "SELECT streak, last_day FROM quest_streaks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return (row["streak"], row["last_day"]) if row else (0, 0)

    async def quest_streak_record(self, guild_id: int, user_id: int, day: int) -> tuple[int, bool]:
        """All quests were finished on `day`. A day after the last one extends the streak, any other day starts at 1.

        Returns (the streak, True the first time this is recorded for `day`). Only that first time may pay the bonus.
        """
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT streak, last_day FROM quest_streaks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                if row and row["last_day"] == day:
                    await self.conn.commit()
                    return row["streak"], False
                streak = row["streak"] + 1 if row and row["last_day"] == day - 1 else 1
                await self._run(
                    "INSERT INTO quest_streaks (guild_id, user_id, streak, last_day) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (guild_id, user_id) DO UPDATE SET streak = excluded.streak, last_day = excluded.last_day",
                    (guild_id, user_id, streak, day),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return streak, True

    async def quest_prune(self, before_day: int) -> int:
        rowcount, _ = await self._execute("DELETE FROM quest_progress WHERE day < ?", (before_day,))
        return rowcount

    # ------------------------------------------------------------------ polls and suggestions

    async def poll_create(
        self, guild_id: int, channel_id: int, kind: str, author_id: int, title: str, options: list[str], ends_at: int
    ) -> Poll:
        _, poll_id = await self._execute(
            """
            INSERT INTO polls (guild_id, channel_id, kind, number, author_id, title, options, ends_at)
            VALUES (?, ?, ?, (SELECT COALESCE(MAX(number), 0) + 1 FROM polls WHERE guild_id = ? AND kind = ?), ?, ?, ?, ?)
            """,
            (guild_id, channel_id, kind, guild_id, kind, author_id, title, json.dumps(options), ends_at),
        )
        row = await self._fetchone("SELECT * FROM polls WHERE id = ?", (poll_id,))
        return Poll.from_row(row)

    async def poll_set_message(self, poll_id: int, message_id: int) -> None:
        await self._execute("UPDATE polls SET message_id = ? WHERE id = ?", (message_id, poll_id))

    async def poll_delete(self, poll_id: int) -> None:
        await self._execute("DELETE FROM poll_votes WHERE poll_id = ?", (poll_id,))
        await self._execute("DELETE FROM polls WHERE id = ?", (poll_id,))

    async def poll_get(self, poll_id: int) -> Poll | None:
        row = await self._fetchone("SELECT * FROM polls WHERE id = ?", (poll_id,))
        return Poll.from_row(row) if row else None

    async def poll_by_message(self, message_id: int) -> Poll | None:
        row = await self._fetchone("SELECT * FROM polls WHERE message_id = ?", (message_id,))
        return Poll.from_row(row) if row else None

    async def poll_by_number(self, guild_id: int, kind: str, number: int) -> Poll | None:
        row = await self._fetchone(
            "SELECT * FROM polls WHERE guild_id = ? AND kind = ? AND number = ?", (guild_id, kind, number)
        )
        return Poll.from_row(row) if row else None

    async def polls_open(self, guild_id: int, kind: str = "poll") -> list[Poll]:
        rows = await self._fetchall(
            "SELECT * FROM polls WHERE guild_id = ? AND kind = ? AND closed = 0 ORDER BY id", (guild_id, kind)
        )
        return [Poll.from_row(row) for row in rows]

    async def polls_due(self, now: int) -> list[Poll]:
        rows = await self._fetchall(
            "SELECT * FROM polls WHERE closed = 0 AND ends_at > 0 AND ends_at <= ? ORDER BY ends_at LIMIT 50", (now,)
        )
        return [Poll.from_row(row) for row in rows]

    async def poll_close(self, poll_id: int) -> bool:
        """Close the poll. Only one caller can win this, so a poll's result is never posted twice."""
        rowcount, _ = await self._execute("UPDATE polls SET closed = 1 WHERE id = ? AND closed = 0", (poll_id,))
        return rowcount > 0

    async def poll_reopen(self, poll_id: int) -> None:
        await self._execute("UPDATE polls SET closed = 0 WHERE id = ?", (poll_id,))

    async def poll_set_status(self, poll_id: int, status: str, note: str) -> None:
        await self._execute("UPDATE polls SET status = ?, note = ? WHERE id = ?", (status, note, poll_id))

    async def poll_cast(self, poll_id: int, user_id: int, choice: int) -> str:
        """Record a vote. "added", "changed" (a different choice than before) or "removed" (the same choice again)."""
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT choice FROM poll_votes WHERE poll_id = ? AND user_id = ?", (poll_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self._run("INSERT INTO poll_votes (poll_id, user_id, choice) VALUES (?, ?, ?)", (poll_id, user_id, choice))
                    result = "added"
                elif row["choice"] == choice:
                    await self._run("DELETE FROM poll_votes WHERE poll_id = ? AND user_id = ?", (poll_id, user_id))
                    result = "removed"
                else:
                    await self._run("UPDATE poll_votes SET choice = ? WHERE poll_id = ? AND user_id = ?", (choice, poll_id, user_id))
                    result = "changed"
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return result

    async def poll_counts(self, poll_id: int, size: int) -> list[int]:
        rows = await self._fetchall("SELECT choice, COUNT(*) AS total FROM poll_votes WHERE poll_id = ? GROUP BY choice", (poll_id,))
        counts = [0] * size
        for row in rows:
            if 0 <= row["choice"] < size:
                counts[row["choice"]] = row["total"]
        return counts

    # ------------------------------------------------------------------ starboard

    async def star_get(self, guild_id: int, message_id: int) -> StarPost | None:
        row = await self._fetchone("SELECT * FROM starboard WHERE guild_id = ? AND message_id = ?", (guild_id, message_id))
        return StarPost.from_row(row) if row else None

    async def star_by_copy(self, guild_id: int, star_message_id: int) -> StarPost | None:
        row = await self._fetchone(
            "SELECT * FROM starboard WHERE guild_id = ? AND star_message_id = ?", (guild_id, star_message_id)
        )
        return StarPost.from_row(row) if row else None

    async def star_save(
        self, guild_id: int, message_id: int, channel_id: int, author_id: int, star_message_id: int | None, stars: int
    ) -> None:
        await self._execute(
            "INSERT INTO starboard (guild_id, message_id, channel_id, author_id, star_message_id, stars) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (guild_id, message_id) DO UPDATE SET "
            "star_message_id = excluded.star_message_id, stars = excluded.stars",
            (guild_id, message_id, channel_id, author_id, star_message_id, stars),
        )

    async def star_claim_reward(self, guild_id: int, message_id: int) -> bool:
        """The author's coin reward is paid once per message: only the first caller gets True."""
        rowcount, _ = await self._execute(
            "UPDATE starboard SET rewarded = 1 WHERE guild_id = ? AND message_id = ? AND rewarded = 0", (guild_id, message_id)
        )
        return rowcount > 0

    # ------------------------------------------------------------------ birthdays

    async def bday_set(self, guild_id: int, user_id: int, month: int, day: int) -> None:
        await self._execute(
            "INSERT INTO birthdays (guild_id, user_id, month, day) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET month = excluded.month, day = excluded.day",
            (guild_id, user_id, month, day),
        )

    async def bday_get(self, guild_id: int, user_id: int) -> tuple[int, int] | None:
        row = await self._fetchone("SELECT month, day FROM birthdays WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return (row["month"], row["day"]) if row else None

    async def bday_remove(self, guild_id: int, user_id: int) -> bool:
        removed, _ = await self._execute("DELETE FROM birthdays WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return removed > 0

    async def bday_all(self, guild_id: int) -> list[tuple[int, int, int]]:
        """(user id, month, day) for everyone in the server who shared a birthday."""
        rows = await self._fetchall(
            "SELECT user_id, month, day FROM birthdays WHERE guild_id = ? ORDER BY month, day, user_id", (guild_id,)
        )
        return [(row["user_id"], row["month"], row["day"]) for row in rows]

    # ------------------------------------------------------------------ reminders

    async def remind_add(self, guild_id: int, user_id: int, channel_id: int, text: str, due_at: int) -> Reminder:
        _, reminder_id = await self._execute(
            "INSERT INTO reminders (guild_id, user_id, channel_id, text, due_at, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, channel_id, text, due_at, int(time.time())),
        )
        row = await self._fetchone("SELECT * FROM reminders WHERE id = ?", (reminder_id,))
        return Reminder.from_row(row)

    async def remind_due(self, now: int) -> list[Reminder]:
        rows = await self._fetchall("SELECT * FROM reminders WHERE due_at <= ? ORDER BY due_at LIMIT 50", (now,))
        return [Reminder.from_row(row) for row in rows]

    async def remind_claim(self, reminder_id: int) -> bool:
        """Take a reminder off the list before delivering it, so it can never be delivered twice."""
        removed, _ = await self._execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
        return removed > 0

    async def remind_list(self, guild_id: int, user_id: int) -> list[Reminder]:
        rows = await self._fetchall(
            "SELECT * FROM reminders WHERE guild_id = ? AND user_id = ? ORDER BY due_at", (guild_id, user_id)
        )
        return [Reminder.from_row(row) for row in rows]

    async def remind_cancel(self, guild_id: int, user_id: int, reminder_id: int) -> bool:
        removed, _ = await self._execute(
            "DELETE FROM reminders WHERE guild_id = ? AND user_id = ? AND id = ?", (guild_id, user_id, reminder_id)
        )
        return removed > 0

    # ------------------------------------------------------------------ looking for group

    async def lfg_create(self, guild_id: int, channel_id: int, host_id: int, game: str, size: int, note: str, expires_at: int) -> LfgPost:
        _, post_id = await self._execute(
            "INSERT INTO lfg_posts (guild_id, channel_id, host_id, game, size, note, members, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, channel_id, host_id, game, size, note, json.dumps([host_id]), expires_at),
        )
        row = await self._fetchone("SELECT * FROM lfg_posts WHERE id = ?", (post_id,))
        return LfgPost.from_row(row)

    async def lfg_set_message(self, post_id: int, message_id: int) -> None:
        await self._execute("UPDATE lfg_posts SET message_id = ? WHERE id = ?", (message_id, post_id))

    async def lfg_by_message(self, message_id: int) -> LfgPost | None:
        row = await self._fetchone("SELECT * FROM lfg_posts WHERE message_id = ?", (message_id,))
        return LfgPost.from_row(row) if row else None

    async def lfg_get(self, post_id: int) -> LfgPost | None:
        row = await self._fetchone("SELECT * FROM lfg_posts WHERE id = ?", (post_id,))
        return LfgPost.from_row(row) if row else None

    async def lfg_open(self, guild_id: int) -> list[LfgPost]:
        rows = await self._fetchall(
            "SELECT * FROM lfg_posts WHERE guild_id = ? AND status != 'closed' ORDER BY id", (guild_id,)
        )
        return [LfgPost.from_row(row) for row in rows]

    async def lfg_due(self, now: int) -> list[LfgPost]:
        rows = await self._fetchall(
            "SELECT * FROM lfg_posts WHERE status != 'closed' AND expires_at <= ? ORDER BY expires_at LIMIT 50", (now,)
        )
        return [LfgPost.from_row(row) for row in rows]

    async def lfg_join(self, post_id: int, user_id: int) -> tuple[str, LfgPost | None]:
        """Join a group. ("joined" | "already" | "full" | "closed" | "missing", the post as it is now)."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM lfg_posts WHERE id = ?", (post_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return "missing", None
                post = LfgPost.from_row(row)
                if post.status == "closed":
                    return "closed", post
                if user_id in post.members:
                    return "already", post
                if len(post.members) >= post.size:
                    return "full", post
                post.members.append(user_id)
                if len(post.members) >= post.size:
                    post.status = "full"
                await self._run(
                    "UPDATE lfg_posts SET members = ?, status = ? WHERE id = ?",
                    (json.dumps(post.members), post.status, post_id),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return "joined", post

    async def lfg_leave(self, post_id: int, user_id: int) -> tuple[str, LfgPost | None]:
        """Leave a group. ("left" | "not_in" | "closed" | "missing", the post as it is now)."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM lfg_posts WHERE id = ?", (post_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    return "missing", None
                post = LfgPost.from_row(row)
                if post.status == "closed":
                    return "closed", post
                if user_id not in post.members:
                    return "not_in", post
                post.members.remove(user_id)
                if post.status == "full" and len(post.members) < post.size:
                    post.status = "open"
                await self._run(
                    "UPDATE lfg_posts SET members = ?, status = ? WHERE id = ?",
                    (json.dumps(post.members), post.status, post_id),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return "left", post

    async def lfg_close(self, post_id: int) -> bool:
        rowcount, _ = await self._execute("UPDATE lfg_posts SET status = 'closed' WHERE id = ? AND status != 'closed'", (post_id,))
        return rowcount > 0

    # ------------------------------------------------------------------ trivia

    async def trivia_add(self, guild_id: int, channel_id: int, message_id: int, question: str, day: int, choices: list[str]) -> None:
        await self._execute(
            "INSERT OR REPLACE INTO trivia_posts (message_id, guild_id, channel_id, question, day, choices) VALUES (?, ?, ?, ?, ?, ?)",
            (message_id, guild_id, channel_id, question, day, json.dumps(choices)),
        )

    async def trivia_get(self, message_id: int) -> dict | None:
        """{"guild_id", "channel_id", "question" (its key), "day", "choices" (in the order shown), "closed"}"""
        row = await self._fetchone("SELECT * FROM trivia_posts WHERE message_id = ?", (message_id,))
        if row is None:
            return None
        return {
            "message_id": row["message_id"],
            "guild_id": row["guild_id"],
            "channel_id": row["channel_id"],
            "question": row["question"],
            "day": row["day"],
            "choices": json.loads(row["choices"]),
            "closed": bool(row["closed"]),
        }

    async def trivia_answer(self, message_id: int, user_id: int, choice: int, correct: bool) -> bool:
        """Record an answer. Only a member's first answer counts: False when they had already answered."""
        rowcount, _ = await self._execute(
            "INSERT OR IGNORE INTO trivia_answers (message_id, user_id, choice, correct) VALUES (?, ?, ?, ?)",
            (message_id, user_id, choice, int(correct)),
        )
        return rowcount > 0

    async def trivia_totals(self, message_id: int) -> tuple[int, int]:
        """(everyone who answered, how many were right)."""
        row = await self._fetchone(
            "SELECT COUNT(*) AS total, COALESCE(SUM(correct), 0) AS right FROM trivia_answers WHERE message_id = ?", (message_id,)
        )
        return row["total"], row["right"]

    async def trivia_close(self, message_id: int) -> bool:
        rowcount, _ = await self._execute("UPDATE trivia_posts SET closed = 1 WHERE message_id = ? AND closed = 0", (message_id,))
        return rowcount > 0

    async def trivia_is_first_of_day(self, message_id: int, guild_id: int, day: int) -> bool:
        """Only the first question of a day counts for streaks (a staff member can post extra ones with /trivia post)."""
        row = await self._fetchone("SELECT MIN(message_id) AS first FROM trivia_posts WHERE guild_id = ? AND day = ?", (guild_id, day))
        return row is not None and row["first"] == message_id

    async def trivia_day_before(self, guild_id: int, day: int) -> int | None:
        """The day of the newest question posted before `day` (None if there was none)."""
        row = await self._fetchone("SELECT MAX(day) AS day FROM trivia_posts WHERE guild_id = ? AND day < ?", (guild_id, day))
        return None if row is None or row["day"] is None else row["day"]

    async def trivia_latest_day(self, guild_id: int) -> int | None:
        row = await self._fetchone("SELECT MAX(day) AS day FROM trivia_posts WHERE guild_id = ?", (guild_id,))
        return None if row is None or row["day"] is None else row["day"]

    async def trivia_streak_get(self, guild_id: int, user_id: int) -> dict | None:
        """{"streak", "best", "last_day"} as saved, or None if the member never answered a question of the day."""
        row = await self._fetchone(
            "SELECT streak, best, last_day FROM trivia_streaks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        return None if row is None else {"streak": row["streak"], "best": row["best"], "last_day": row["last_day"]}

    async def trivia_streak_record(
        self, guild_id: int, user_id: int, day: int, previous_day: int | None, correct: bool
    ) -> tuple[int, int, int]:
        """A member answered the question of `day`. Returns (the streak they had until now, the streak now, the best streak).

        "Had until now" is what was still alive: a streak that was already ended by a skipped question counts as 0."""
        from .trivia_engine import streak_after

        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT streak, best, last_day FROM trivia_streaks WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
                ) as cursor:
                    row = await cursor.fetchone()
                before = row["streak"] if row else 0
                best = row["best"] if row else 0
                last_day = row["last_day"] if row else 0
                if row and last_day == day:  # already counted for this day: nothing changes
                    await self.conn.commit()
                    return before, before, best
                after = streak_after(before, last_day, previous_day, correct)
                best = max(best, after)
                if previous_day is None or last_day != previous_day:
                    before = 0
                await self._run(
                    "INSERT INTO trivia_streaks (guild_id, user_id, streak, best, last_day) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (guild_id, user_id) DO UPDATE SET streak = excluded.streak, best = excluded.best, "
                    "last_day = excluded.last_day",
                    (guild_id, user_id, after, best, day),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return before, after, best

    async def trivia_prune(self, before_day: int) -> int:
        old = await self._fetchall("SELECT message_id FROM trivia_posts WHERE day < ? AND closed = 1", (before_day,))
        for row in old:
            await self._execute("DELETE FROM trivia_answers WHERE message_id = ?", (row["message_id"],))
            await self._execute("DELETE FROM trivia_posts WHERE message_id = ?", (row["message_id"],))
        return len(old)

    # ------------------------------------------------------------------ backups

    async def backup_to(self, destination: str) -> None:
        """Write a complete, consistent copy of the database to `destination` (a path that does not exist yet).

        Uses SQLite's own `VACUUM INTO`, so the copy is safe to make while the bot is running and everything is in
        a single file (no -wal leftovers).
        """
        async with self._lock:
            await self.conn.commit()
            cursor = await self.conn.execute("VACUUM INTO ?", (destination,))
            await cursor.close()
