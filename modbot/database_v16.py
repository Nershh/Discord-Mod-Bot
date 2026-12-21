"""Database tables and methods added in version 16: reminder messages, roles kept for people who leave, the weekly lottery,
saved ticket transcripts and the messages written on the dashboard.

Like database_v14.py, `Database` inherits these. The tables are created with `IF NOT EXISTS`, so an older database gains them the first
time it is opened and nothing already there is touched.
"""

from __future__ import annotations

import json
from typing import Any

V16_SCHEMA = """
-- which "it's ready" private messages a member asked for; `notified` is the cooldown end they were last told about
CREATE TABLE IF NOT EXISTS ready_prefs (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    kind      TEXT    NOT NULL,
    notified  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, kind)
);

-- the self-picked roles of somebody who left, so they can have them back if they return
CREATE TABLE IF NOT EXISTS rejoin_roles (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    role_ids  TEXT    NOT NULL,
    left_at   INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS lottery_tickets (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    tickets   INTEGER NOT NULL CHECK (tickets > 0),
    paid      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS ticket_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id       INTEGER NOT NULL,
    channel_name   TEXT    NOT NULL DEFAULT '',
    owner_id       INTEGER NOT NULL DEFAULT 0,
    owner_name     TEXT    NOT NULL DEFAULT '',
    closed_by      INTEGER NOT NULL DEFAULT 0,
    closed_by_name TEXT    NOT NULL DEFAULT '',
    reason         TEXT    NOT NULL DEFAULT '',
    closed_at      INTEGER NOT NULL,
    messages       INTEGER NOT NULL DEFAULT 0,
    transcript     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ticket_log_guild ON ticket_log (guild_id, id);

-- messages written on the dashboard: waiting for their time, or already sent (`state`: waiting, sending, sent, missed, failed)
CREATE TABLE IF NOT EXISTS web_posts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    data        TEXT    NOT NULL,
    send_at     INTEGER NOT NULL,
    state       TEXT    NOT NULL DEFAULT 'waiting',
    message_id  INTEGER NOT NULL DEFAULT 0,
    note        TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_web_posts_due ON web_posts (state, send_at);
"""

MAX_TICKET_LOGS = 500  # per server: the oldest are dropped, so the database can't grow without end
KEPT_WEB_POSTS = 50  # sent messages remembered per server


class V16Mixin:
    # ------------------------------------------------------------------ "it's ready" messages

    async def ready_kinds(self, guild_id: int, user_id: int) -> set[str]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT kind FROM ready_prefs WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return {row["kind"] for row in rows}

    async def ready_set(self, guild_id: int, user_id: int, kinds: set[str], now: int) -> None:
        """Replace the member's choices. Newly added kinds start from `now`, so nothing already finished is announced."""
        async with self._lock:  # type: ignore[attr-defined]
            async with self.conn.execute(  # type: ignore[attr-defined]
                    "SELECT kind FROM ready_prefs WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                have = {row["kind"] for row in await cursor.fetchall()}
            for kind in have - kinds:
                await self._run(  # type: ignore[attr-defined]
                    "DELETE FROM ready_prefs WHERE guild_id = ? AND user_id = ? AND kind = ?", (guild_id, user_id, kind))
            for kind in kinds - have:
                await self._run(  # type: ignore[attr-defined]
                    "INSERT OR IGNORE INTO ready_prefs (guild_id, user_id, kind, notified) VALUES (?, ?, ?, ?)",
                    (guild_id, user_id, kind, now))
            await self.conn.commit()  # type: ignore[attr-defined]

    async def ready_due(self, now: int, oldest: int) -> list[Any]:
        """(guild_id, user_id, kind, until) for every wanted cooldown that has run out since it was last announced.

        `oldest` leaves out things that finished long ago (the bot was off): that news is stale."""
        return await self._fetchall(  # type: ignore[attr-defined]
            "SELECT p.guild_id, p.user_id, p.kind, c.until FROM ready_prefs p "
            "JOIN eco_cooldowns c ON c.guild_id = p.guild_id AND c.user_id = p.user_id AND c.action = p.kind "
            "WHERE c.until <= ? AND c.until > p.notified AND c.until >= ? ORDER BY p.guild_id, p.user_id", (now, oldest))

    async def ready_mark(self, guild_id: int, user_id: int, kind: str, until: int) -> None:
        await self._execute(  # type: ignore[attr-defined]
            "UPDATE ready_prefs SET notified = ? WHERE guild_id = ? AND user_id = ? AND kind = ?", (until, guild_id, user_id, kind))

    async def ready_forget_member(self, guild_id: int, user_id: int) -> None:
        await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM ready_prefs WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    async def ready_wanting(self, guild_id: int, kind: str) -> list[int]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT user_id FROM ready_prefs WHERE guild_id = ? AND kind = ?", (guild_id, kind))
        return [row["user_id"] for row in rows]

    # ------------------------------------------------------------------ roles for people who come back

    async def rejoin_save(self, guild_id: int, user_id: int, role_ids: list[int], now: int) -> None:
        if not role_ids:
            await self.rejoin_forget(guild_id, user_id)
            return
        await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO rejoin_roles (guild_id, user_id, role_ids, left_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET role_ids = excluded.role_ids, left_at = excluded.left_at",
            (guild_id, user_id, json.dumps(role_ids), now))

    async def rejoin_get(self, guild_id: int, user_id: int) -> list[int]:
        row = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT role_ids FROM rejoin_roles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        if row is None:
            return []
        try:
            return [int(value) for value in json.loads(row["role_ids"])]
        except (ValueError, TypeError):
            return []

    async def rejoin_forget(self, guild_id: int, user_id: int) -> None:
        await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM rejoin_roles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))

    # ------------------------------------------------------------------ lottery

    async def lottery_buy(self, guild_id: int, user_id: int, count: int, cost: int, most: int) -> str | int:
        """Pay for `count` tickets from the wallet. Returns how many the member holds now, or "full" / "poor".

        Checking, paying and writing the tickets is one step, so two purchases at once can't go past the limit."""
        async with self._lock:  # type: ignore[attr-defined]
            async with self.conn.execute(  # type: ignore[attr-defined]
                    "SELECT tickets FROM lottery_tickets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                row = await cursor.fetchone()
            held = row["tickets"] if row else 0
            if held + count > most:
                return "full"
            paid = await self._run(  # type: ignore[attr-defined]
                "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                (cost, guild_id, user_id, cost))
            if not paid:
                await self.conn.commit()  # type: ignore[attr-defined]
                return "poor"
            await self._run(  # type: ignore[attr-defined]
                "INSERT INTO lottery_tickets (guild_id, user_id, tickets, paid) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (guild_id, user_id) DO UPDATE SET tickets = tickets + excluded.tickets, paid = paid + excluded.paid",
                (guild_id, user_id, count, cost))
            await self.conn.commit()  # type: ignore[attr-defined]
            return held + count

    async def lottery_entries(self, guild_id: int) -> list[tuple[int, int]]:
        """[(user id, tickets), ...]"""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT user_id, tickets FROM lottery_tickets WHERE guild_id = ? ORDER BY user_id", (guild_id,))
        return [(row["user_id"], row["tickets"]) for row in rows]

    async def lottery_pot(self, guild_id: int) -> int:
        row = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT COALESCE(SUM(paid), 0) AS pot FROM lottery_tickets WHERE guild_id = ?", (guild_id,))
        return int(row["pot"])

    async def lottery_pay_out(self, guild_id: int, winner_id: int) -> int:
        """Give the winner the whole pot and clear every ticket, in one step. Returns the prize (0: there was nothing to draw)."""
        async with self._lock:  # type: ignore[attr-defined]
            async with self.conn.execute(  # type: ignore[attr-defined]
                    "SELECT COALESCE(SUM(paid), 0) AS pot FROM lottery_tickets WHERE guild_id = ?", (guild_id,)) as cursor:
                prize = int((await cursor.fetchone())["pot"])
            await self._run("DELETE FROM lottery_tickets WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
            if prize:
                await self._run(  # type: ignore[attr-defined]
                    "INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, winner_id))
                await self._run(  # type: ignore[attr-defined]
                    "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?", (prize, guild_id, winner_id))
            await self.conn.commit()  # type: ignore[attr-defined]
            return prize

    async def lottery_refund(self, guild_id: int) -> int:
        """Hand everybody their ticket money back (the lottery was switched off). Returns how many people got it."""
        async with self._lock:  # type: ignore[attr-defined]
            async with self.conn.execute(  # type: ignore[attr-defined]
                    "SELECT user_id, paid FROM lottery_tickets WHERE guild_id = ?", (guild_id,)) as cursor:
                rows = list(await cursor.fetchall())
            for row in rows:
                await self._run(  # type: ignore[attr-defined]
                    "INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, row["user_id"]))
                await self._run(  # type: ignore[attr-defined]
                    "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?",
                    (row["paid"], guild_id, row["user_id"]))
            await self._run("DELETE FROM lottery_tickets WHERE guild_id = ?", (guild_id,))  # type: ignore[attr-defined]
            await self.conn.commit()  # type: ignore[attr-defined]
            return len(rows)

    # ------------------------------------------------------------------ bank interest

    async def interest_pay(self, guild_id: int, percent: int, cap: int) -> int:
        """Add one day's interest to every bank balance. Returns how many accounts received something."""
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "UPDATE eco_accounts SET bank = bank + MIN(?, bank * ? / 100) WHERE guild_id = ? AND bank * ? / 100 > 0",
            (cap, percent, guild_id, percent))
        return rowcount

    # ------------------------------------------------------------------ ticket transcripts

    async def ticket_log_add(self, guild_id: int, *, channel_name: str, owner_id: int, owner_name: str, closed_by: int,
                             closed_by_name: str, reason: str, closed_at: int, messages: int, transcript: str) -> int:
        _, row_id = await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO ticket_log (guild_id, channel_name, owner_id, owner_name, closed_by, closed_by_name, reason, closed_at, "
            "messages, transcript) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, channel_name, owner_id, owner_name, closed_by, closed_by_name, reason, closed_at, messages, transcript))
        await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM ticket_log WHERE guild_id = ? AND id <= "
            "(SELECT id FROM ticket_log WHERE guild_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (guild_id, guild_id, MAX_TICKET_LOGS))
        return int(row_id or 0)

    async def ticket_log_list(self, guild_id: int, limit: int = 50, offset: int = 0) -> tuple[list[Any], int]:
        """(one page of closed tickets without their text, how many there are)."""
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT id, channel_name, owner_id, owner_name, closed_by, closed_by_name, reason, closed_at, messages "
            "FROM ticket_log WHERE guild_id = ? ORDER BY id DESC LIMIT ? OFFSET ?", (guild_id, limit, offset))
        total = await self._fetchone(  # type: ignore[attr-defined]
            "SELECT COUNT(*) AS n FROM ticket_log WHERE guild_id = ?", (guild_id,))
        return rows, int(total["n"])

    async def ticket_log_get(self, guild_id: int, log_id: int) -> Any:
        return await self._fetchone(  # type: ignore[attr-defined]
            "SELECT * FROM ticket_log WHERE guild_id = ? AND id = ?", (guild_id, log_id))

    # ------------------------------------------------------------------ messages from the dashboard

    async def web_post_add(self, guild_id: int, channel_id: int, data: str, send_at: int, state: str = "waiting",
                           message_id: int = 0) -> int:
        _, row_id = await self._execute(  # type: ignore[attr-defined]
            "INSERT INTO web_posts (guild_id, channel_id, data, send_at, state, message_id) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, channel_id, data, send_at, state, message_id))
        await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM web_posts WHERE guild_id = ? AND state != 'waiting' AND id <= (SELECT id FROM web_posts "
            "WHERE guild_id = ? AND state != 'waiting' ORDER BY id DESC LIMIT 1 OFFSET ?)", (guild_id, guild_id, KEPT_WEB_POSTS))
        return int(row_id or 0)

    async def web_post_waiting(self, guild_id: int) -> list[Any]:
        return await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM web_posts WHERE guild_id = ? AND state = 'waiting' ORDER BY send_at, id", (guild_id,))

    async def web_post_recent(self, guild_id: int, limit: int = 15) -> list[Any]:
        return await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM web_posts WHERE guild_id = ? AND state != 'waiting' ORDER BY id DESC LIMIT ?", (guild_id, limit))

    async def web_post_due(self, now: int) -> list[Any]:
        return await self._fetchall(  # type: ignore[attr-defined]
            "SELECT * FROM web_posts WHERE state = 'waiting' AND send_at <= ? ORDER BY send_at, id LIMIT 20", (now,))

    async def web_post_claim(self, post_id: int) -> bool:
        """Only one caller can take a waiting message, so it is never posted twice."""
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "UPDATE web_posts SET state = 'sending' WHERE id = ? AND state = 'waiting'", (post_id,))
        return rowcount > 0

    async def web_post_finish(self, post_id: int, state: str, message_id: int = 0, note: str = "") -> None:
        await self._execute(  # type: ignore[attr-defined]
            "UPDATE web_posts SET state = ?, message_id = ?, note = ? WHERE id = ?", (state, message_id, note[:300], post_id))

    async def web_post_cancel(self, guild_id: int, post_id: int) -> bool:
        rowcount, _ = await self._execute(  # type: ignore[attr-defined]
            "DELETE FROM web_posts WHERE guild_id = ? AND id = ? AND state = 'waiting'", (guild_id, post_id))
        return rowcount > 0

    async def web_post_unstick(self) -> None:
        """After a restart, a message that was in the middle of being sent is not sent again (it may have arrived)."""
        await self._execute(  # type: ignore[attr-defined]
            "UPDATE web_posts SET state = 'failed', note = 'The bot stopped while sending it. Check the channel.' "
            "WHERE state = 'sending'")

    # ------------------------------------------------------------------ the dashboard's giveaway list

    async def giveaway_ids_ended(self, guild_id: int, limit: int = 10) -> list[int]:
        rows = await self._fetchall(  # type: ignore[attr-defined]
            "SELECT id FROM giveaways WHERE guild_id = ? AND ended = 1 ORDER BY id DESC LIMIT ?", (guild_id, limit))
        return [row["id"] for row in rows]
