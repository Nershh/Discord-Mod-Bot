"""Database tables and methods for the community extras: AFK, sticky messages, scheduled announcements, duels, the
daily word game, pets, the player market, the boss, heists, badges and the weekly leaderboard.

They live here instead of in database.py to keep that file readable. `Database` inherits them (see database.py), so
`bot.db.afk_set(...)` and the rest work exactly like every other database call. Every table is created with
`IF NOT EXISTS`, so an older database simply gains the new tables the first time it is opened: nothing already there
is touched.
"""

from __future__ import annotations

import json
from typing import Any

EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS afk (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    reason    TEXT    NOT NULL DEFAULT '',
    since     INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS sticky (
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    text        TEXT    NOT NULL,
    message_id  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    text        TEXT    NOT NULL,
    hour        INTEGER NOT NULL,
    minute      INTEGER NOT NULL,
    repeat      TEXT    NOT NULL,
    weekday     INTEGER NOT NULL DEFAULT 0,
    monthday    INTEGER NOT NULL DEFAULT 1,
    last_key    TEXT    NOT NULL DEFAULT '',
    created_by  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_scheduled_guild ON scheduled_posts (guild_id);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS duels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    channel_id   INTEGER NOT NULL,
    message_id   INTEGER NOT NULL DEFAULT 0,
    kind         TEXT    NOT NULL,
    p1           INTEGER NOT NULL,
    p2           INTEGER NOT NULL,
    bet          INTEGER NOT NULL DEFAULT 0 CHECK (bet >= 0),
    stake_taken  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS duel_stats (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    wins       INTEGER NOT NULL DEFAULT 0,
    losses     INTEGER NOT NULL DEFAULT 0,
    draws      INTEGER NOT NULL DEFAULT 0,
    won_coins  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS wordle_salts (
    guild_id  INTEGER PRIMARY KEY,
    salt      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS wordle_games (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    day       INTEGER NOT NULL,
    guesses   TEXT    NOT NULL DEFAULT '',
    done      INTEGER NOT NULL DEFAULT 0,
    won       INTEGER NOT NULL DEFAULT 0,
    prize     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, day)
);

CREATE TABLE IF NOT EXISTS wordle_stats (
    guild_id       INTEGER NOT NULL,
    user_id        INTEGER NOT NULL,
    played         INTEGER NOT NULL DEFAULT 0,
    won            INTEGER NOT NULL DEFAULT 0,
    streak         INTEGER NOT NULL DEFAULT 0,
    best_streak    INTEGER NOT NULL DEFAULT 0,
    last_win_day   INTEGER NOT NULL DEFAULT 0,
    total_guesses  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS pets (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    species     TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    xp          INTEGER NOT NULL DEFAULT 0,
    food        INTEGER NOT NULL DEFAULT 100,
    food_at     INTEGER NOT NULL,
    fun         INTEGER NOT NULL DEFAULT 100,
    fun_at      INTEGER NOT NULL,
    adopted_at  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS market_seq (
    guild_id     INTEGER PRIMARY KEY,
    listing_seq  INTEGER NOT NULL DEFAULT 0,
    auction_seq  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS market_listings (
    guild_id    INTEGER NOT NULL,
    num         INTEGER NOT NULL,
    seller      INTEGER NOT NULL,
    item        TEXT    NOT NULL,
    qty         INTEGER NOT NULL CHECK (qty > 0),
    price       INTEGER NOT NULL CHECK (price > 0),
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, num)
);
CREATE INDEX IF NOT EXISTS idx_market_seller ON market_listings (guild_id, seller);

CREATE TABLE IF NOT EXISTS auctions (
    guild_id     INTEGER NOT NULL,
    num          INTEGER NOT NULL,
    channel_id   INTEGER NOT NULL,
    seller       INTEGER NOT NULL,
    item         TEXT    NOT NULL,
    qty          INTEGER NOT NULL CHECK (qty > 0),
    start_price  INTEGER NOT NULL CHECK (start_price > 0),
    top_bid      INTEGER NOT NULL DEFAULT 0,
    top_bidder   INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL,
    ends_at      INTEGER NOT NULL,
    PRIMARY KEY (guild_id, num)
);
CREATE INDEX IF NOT EXISTS idx_auctions_end ON auctions (ends_at);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS boss (
    guild_id     INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL,
    emoji        TEXT    NOT NULL,
    max_hp       INTEGER NOT NULL,
    hp           INTEGER NOT NULL,
    week         INTEGER NOT NULL,
    channel_id   INTEGER NOT NULL DEFAULT 0,
    spawned_at   INTEGER NOT NULL,
    ends_at      INTEGER NOT NULL,
    state        TEXT    NOT NULL DEFAULT 'active',
    last_hit     INTEGER NOT NULL DEFAULT 0,
    finished_at  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS boss_damage (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    damage    INTEGER NOT NULL DEFAULT 0,
    hits      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS heists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    message_id  INTEGER NOT NULL DEFAULT 0,
    organizer   INTEGER NOT NULL,
    fee         INTEGER NOT NULL CHECK (fee > 0),
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_heists_guild ON heists (guild_id);

CREATE TABLE IF NOT EXISTS heist_crew (
    heist_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    PRIMARY KEY (heist_id, user_id)
);
"""

EXTRA_SCHEMA += """
CREATE TABLE IF NOT EXISTS weekly_stats (
    guild_id       INTEGER NOT NULL,
    week           INTEGER NOT NULL,
    user_id        INTEGER NOT NULL,
    messages       INTEGER NOT NULL DEFAULT 0,
    voice_minutes  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, week, user_id)
);

CREATE TABLE IF NOT EXISTS weekly_done (
    guild_id  INTEGER NOT NULL,
    week      INTEGER NOT NULL,
    summary   TEXT    NOT NULL,
    PRIMARY KEY (guild_id, week)
);

CREATE TABLE IF NOT EXISTS stat_counters (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    key       TEXT    NOT NULL,
    value     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, key)
);

CREATE TABLE IF NOT EXISTS badges (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    badge      TEXT    NOT NULL,
    earned_at  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, badge)
);

CREATE TABLE IF NOT EXISTS profiles (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    bio       TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (guild_id, user_id)
);
"""


class ExtrasMixin:
    """Mixed into `Database`: relies on its `_execute`, `_fetchone`, `_fetchall`, `_run`, `_lock` and `conn`."""

    # The names below are provided by Database; declared so type checkers and readers know where they come from.
    _lock: Any
    conn: Any

    async def _execute(self, sql: str, params: Any = ()) -> tuple[int, int | None]: ...  # pragma: no cover
    async def _run(self, sql: str, params: Any = ()) -> int: ...  # pragma: no cover
    async def _fetchone(self, sql: str, params: Any = ()) -> Any: ...  # pragma: no cover
    async def _fetchall(self, sql: str, params: Any = ()) -> list[Any]: ...  # pragma: no cover

    # ------------------------------------------------------------------ AFK

    async def afk_set(self, guild_id: int, user_id: int, reason: str, since: int) -> None:
        await self._execute(
            "INSERT INTO afk (guild_id, user_id, reason, since) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET reason = excluded.reason, since = excluded.since",
            (guild_id, user_id, reason, since),
        )

    async def afk_clear(self, guild_id: int, user_id: int) -> bool:
        rowcount, _ = await self._execute("DELETE FROM afk WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return bool(rowcount)

    async def afk_all(self) -> list[tuple[int, int, str, int]]:
        rows = await self._fetchall("SELECT guild_id, user_id, reason, since FROM afk")
        return [(row["guild_id"], row["user_id"], row["reason"], row["since"]) for row in rows]

    # ------------------------------------------------------------------ sticky messages

    async def sticky_set(self, guild_id: int, channel_id: int, text: str) -> None:
        await self._execute(
            "INSERT INTO sticky (guild_id, channel_id, text, message_id) VALUES (?, ?, ?, 0) "
            "ON CONFLICT (guild_id, channel_id) DO UPDATE SET text = excluded.text",
            (guild_id, channel_id, text),
        )

    async def sticky_set_message(self, guild_id: int, channel_id: int, message_id: int) -> None:
        await self._execute(
            "UPDATE sticky SET message_id = ? WHERE guild_id = ? AND channel_id = ?", (message_id, guild_id, channel_id)
        )

    async def sticky_remove(self, guild_id: int, channel_id: int) -> int | None:
        """Delete a sticky. Returns the id of its last message (0 if it had none), or None when there was no sticky."""
        row = await self._fetchone("SELECT message_id FROM sticky WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
        if row is None:
            return None
        await self._execute("DELETE FROM sticky WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
        return row["message_id"]

    async def sticky_get(self, guild_id: int, channel_id: int) -> tuple[str, int] | None:
        row = await self._fetchone("SELECT text, message_id FROM sticky WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))
        return (row["text"], row["message_id"]) if row else None

    async def sticky_all(self) -> list[tuple[int, int, str, int]]:
        rows = await self._fetchall("SELECT guild_id, channel_id, text, message_id FROM sticky ORDER BY guild_id, channel_id")
        return [(row["guild_id"], row["channel_id"], row["text"], row["message_id"]) for row in rows]

    async def sticky_list(self, guild_id: int) -> list[tuple[int, str]]:
        rows = await self._fetchall("SELECT channel_id, text FROM sticky WHERE guild_id = ? ORDER BY channel_id", (guild_id,))
        return [(row["channel_id"], row["text"]) for row in rows]

    # ------------------------------------------------------------------ scheduled announcements

    async def sched_add(
        self, guild_id: int, channel_id: int, text: str, hour: int, minute: int, repeat: str, weekday: int, monthday: int, created_by: int
    ) -> int:
        _, new_id = await self._execute(
            "INSERT INTO scheduled_posts (guild_id, channel_id, text, hour, minute, repeat, weekday, monthday, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, channel_id, text, hour, minute, repeat, weekday, monthday, created_by),
        )
        return int(new_id or 0)

    async def sched_list(self, guild_id: int) -> list[dict[str, Any]]:
        rows = await self._fetchall("SELECT * FROM scheduled_posts WHERE guild_id = ? ORDER BY id", (guild_id,))
        return [dict(row) for row in rows]

    async def sched_all(self) -> list[dict[str, Any]]:
        rows = await self._fetchall("SELECT * FROM scheduled_posts ORDER BY id")
        return [dict(row) for row in rows]

    async def sched_count(self, guild_id: int) -> int:
        row = await self._fetchone("SELECT COUNT(*) AS n FROM scheduled_posts WHERE guild_id = ?", (guild_id,))
        return row["n"] if row else 0

    async def sched_remove(self, guild_id: int, post_id: int) -> bool:
        rowcount, _ = await self._execute("DELETE FROM scheduled_posts WHERE guild_id = ? AND id = ?", (guild_id, post_id))
        return bool(rowcount)

    async def sched_claim(self, post_id: int, key: str) -> bool:
        """Mark this run as done. True only the first time for this key, so a post never goes out twice."""
        rowcount, _ = await self._execute(
            "UPDATE scheduled_posts SET last_key = ? WHERE id = ? AND last_key != ?", (key, post_id, key)
        )
        return bool(rowcount)

    # ------------------------------------------------------------------ roles that run out (staff-given)

    async def timed_roles_in_guild(self, guild_id: int) -> list[tuple[int, int, int]]:
        """(user id, role id, expires at) for every running timer in a server, soonest first."""
        rows = await self._fetchall(
            "SELECT user_id, role_id, expires_at FROM timed_roles WHERE guild_id = ? ORDER BY expires_at", (guild_id,)
        )
        return [(row["user_id"], row["role_id"], row["expires_at"]) for row in rows]

    # ------------------------------------------------------------------ duels (the bets are held here while a game is on)

    async def duel_create(self, guild_id: int, channel_id: int, kind: str, p1: int, p2: int, bet: int) -> int:
        _, new_id = await self._execute(
            "INSERT INTO duels (guild_id, channel_id, kind, p1, p2, bet) VALUES (?, ?, ?, ?, ?, ?)",
            (guild_id, channel_id, kind, p1, p2, bet),
        )
        return int(new_id or 0)

    async def duel_set_message(self, duel_id: int, message_id: int) -> None:
        await self._execute("UPDATE duels SET message_id = ? WHERE id = ?", (message_id, duel_id))

    async def duel_get(self, duel_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM duels WHERE id = ?", (duel_id,))
        return dict(row) if row else None

    async def duel_busy(self, guild_id: int, user_id: int) -> bool:
        """Is this member already in a duel (waiting for an answer, or playing)?"""
        row = await self._fetchone("SELECT 1 FROM duels WHERE guild_id = ? AND (p1 = ? OR p2 = ?)", (guild_id, user_id, user_id))
        return row is not None

    async def duel_cancel(self, duel_id: int) -> bool:
        """Drop a challenge nobody has accepted. A duel that is being played (bets held) can't be cancelled this way."""
        rowcount, _ = await self._execute("DELETE FROM duels WHERE id = ? AND stake_taken = 0", (duel_id,))
        return bool(rowcount)

    async def duel_escrow(self, duel_id: int) -> str:
        """Take the bet from both wallets, all or nothing. 'ok', 'p1_short', 'p2_short' or 'gone'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM duels WHERE id = ? AND stake_taken = 0", (duel_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return "gone"
                bet = row["bet"]
                if bet:
                    for who, name in ((row["p1"], "p1_short"), (row["p2"], "p2_short")):
                        taken = await self._run(
                            "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                            (bet, row["guild_id"], who, bet),
                        )
                        if not taken:
                            await self.conn.rollback()
                            return name
                await self._run("UPDATE duels SET stake_taken = 1 WHERE id = ?", (duel_id,))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return "ok"

    async def _duel_stat(self, guild_id: int, user_id: int, field: str, coins_won: int = 0) -> None:
        await self._run("INSERT OR IGNORE INTO duel_stats (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
        await self._run(
            f"UPDATE duel_stats SET {field} = {field} + 1, won_coins = won_coins + ? WHERE guild_id = ? AND user_id = ?",
            (coins_won, guild_id, user_id),
        )

    async def duel_finish(self, duel_id: int, winner: int | None) -> dict[str, Any] | None:
        """End a played duel once: pay the winner both bets (or give each their own back on a draw) and count it.

        Returns the duel, or None when it was already finished (so nobody can be paid twice).
        """
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM duels WHERE id = ? AND stake_taken = 1", (duel_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return None
                duel = dict(row)
                await self._run("DELETE FROM duels WHERE id = ?", (duel_id,))
                bet, guild_id = duel["bet"], duel["guild_id"]
                players = (duel["p1"], duel["p2"])
                if winner is not None and winner not in players:
                    raise ValueError("the winner must be one of the two players")
                pay = {}
                if bet:
                    pay = {winner: bet * 2} if winner is not None else {players[0]: bet, players[1]: bet}
                for user_id, amount in pay.items():
                    await self._run("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
                    await self._run("UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?", (amount, guild_id, user_id))
                if winner is None:
                    for user_id in players:
                        await self._duel_stat(guild_id, user_id, "draws")
                else:
                    loser = players[1] if winner == players[0] else players[0]
                    await self._duel_stat(guild_id, winner, "wins", bet)
                    await self._duel_stat(guild_id, loser, "losses")
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return duel

    async def duel_refund_all(self) -> list[dict[str, Any]]:
        """After a restart: every duel that was on is called off and each player gets their bet back."""
        refunded: list[dict[str, Any]] = []
        for row in await self._fetchall("SELECT * FROM duels"):
            duel = dict(row)
            async with self._lock:
                try:
                    gone = await self._run("DELETE FROM duels WHERE id = ?", (duel["id"],))
                    if gone and duel["stake_taken"] and duel["bet"]:
                        for user_id in (duel["p1"], duel["p2"]):
                            await self._run(
                                "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?",
                                (duel["bet"], duel["guild_id"], user_id),
                            )
                    await self.conn.commit()
                except BaseException:
                    await self.conn.rollback()
                    raise
            if gone:
                refunded.append(duel)
        return refunded

    async def duel_stats_get(self, guild_id: int, user_id: int) -> dict[str, int]:
        row = await self._fetchone("SELECT * FROM duel_stats WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        if row is None:
            return {"wins": 0, "losses": 0, "draws": 0, "won_coins": 0}
        return {key: row[key] for key in ("wins", "losses", "draws", "won_coins")}

    # ------------------------------------------------------------------ the daily word game

    async def wordle_salt(self, guild_id: int, candidate: str) -> str:
        """This server's secret that mixes up the order of the words (made once, then always the same)."""
        await self._execute("INSERT OR IGNORE INTO wordle_salts (guild_id, salt) VALUES (?, ?)", (guild_id, candidate))
        row = await self._fetchone("SELECT salt FROM wordle_salts WHERE guild_id = ?", (guild_id,))
        return row["salt"]

    async def wordle_state(self, guild_id: int, user_id: int, day: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM wordle_games WHERE guild_id = ? AND user_id = ? AND day = ?", (guild_id, user_id, day))
        if row is None:
            return None
        return {"guesses": row["guesses"].split(), "done": bool(row["done"]), "won": bool(row["won"]), "prize": row["prize"]}

    async def wordle_submit(
        self,
        guild_id: int,
        user_id: int,
        day: int,
        word: str,
        *,
        solved: bool,
        max_guesses: int,
        prizes: tuple[int, ...],
        bonus_per_day: int,
        bonus_cap: int,
    ) -> dict[str, Any] | None:
        """Record one guess. When it ends the game, the stats and the prize are settled in the same step.

        Returns None when today's game was already finished (nothing changes, nobody is paid twice). 'repeat' is true
        (and nothing changes) when the word was already tried today.
        """
        async with self._lock:
            try:
                async with self.conn.execute(
                    "SELECT * FROM wordle_games WHERE guild_id = ? AND user_id = ? AND day = ?", (guild_id, user_id, day)
                ) as cursor:
                    row = await cursor.fetchone()
                if row is not None and row["done"]:
                    await self.conn.rollback()
                    return None
                guesses = row["guesses"].split() if row else []
                if word in guesses:
                    await self.conn.rollback()
                    return {"guesses": guesses, "done": False, "won": False, "repeat": True, "prize": 0, "bonus": 0, "streak": 0}
                guesses.append(word)
                finished = solved or len(guesses) >= max_guesses
                prize = bonus = streak = 0
                if finished:
                    await self._run("INSERT OR IGNORE INTO wordle_stats (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
                    async with self.conn.execute("SELECT * FROM wordle_stats WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                        stats = await cursor.fetchone()
                    if solved:
                        streak = stats["streak"] + 1 if stats["streak"] and stats["last_win_day"] == day - 1 else 1
                        prize = prizes[len(guesses)]
                        bonus = bonus_per_day * (min(streak, bonus_cap) - 1)
                        await self._run(
                            "UPDATE wordle_stats SET played = played + 1, won = won + 1, streak = ?, best_streak = MAX(best_streak, ?), "
                            "last_win_day = ?, total_guesses = total_guesses + ? WHERE guild_id = ? AND user_id = ?",
                            (streak, streak, day, len(guesses), guild_id, user_id),
                        )
                        if prize + bonus:
                            await self._run("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
                            await self._run(
                                "UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?", (prize + bonus, guild_id, user_id)
                            )
                    else:
                        await self._run("UPDATE wordle_stats SET played = played + 1, streak = 0 WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
                await self._run(
                    "INSERT INTO wordle_games (guild_id, user_id, day, guesses, done, won, prize) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (guild_id, user_id, day) DO UPDATE SET guesses = excluded.guesses, done = excluded.done, "
                    "won = excluded.won, prize = excluded.prize",
                    (guild_id, user_id, day, " ".join(guesses), int(finished), int(finished and solved), prize + bonus),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"guesses": guesses, "done": finished, "won": finished and solved, "repeat": False, "prize": prize, "bonus": bonus, "streak": streak}

    async def wordle_stats_get(self, guild_id: int, user_id: int) -> dict[str, int]:
        row = await self._fetchone("SELECT * FROM wordle_stats WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        keys = ("played", "won", "streak", "best_streak", "last_win_day", "total_guesses")
        return {key: (row[key] if row else 0) for key in keys}

    async def wordle_top(self, guild_id: int, day: int, limit: int = 10) -> list[dict[str, Any]]:
        """Best current streaks first (a streak that has lapsed counts as 0), then best streak ever, then wins."""
        rows = await self._fetchall(
            "SELECT *, CASE WHEN streak > 0 AND last_win_day >= ? THEN streak ELSE 0 END AS live "
            "FROM wordle_stats WHERE guild_id = ? AND played > 0 ORDER BY live DESC, best_streak DESC, won DESC, user_id LIMIT ?",
            (day - 1, guild_id, limit),
        )
        return [dict(row) for row in rows]

    async def wordle_prune(self, before_day: int) -> None:
        """Old finished games are not needed any more (the stats keep the totals)."""
        await self._execute("DELETE FROM wordle_games WHERE day < ?", (before_day,))

    # ------------------------------------------------------------------ pets

    async def pet_get(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM pets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return dict(row) if row else None

    async def pet_adopt(self, guild_id: int, user_id: int, species: str, name: str, price: int, now: int) -> str:
        """Pay for a new pet and take it home. 'ok', 'has_pet' (one per member) or 'short' (not enough coins)."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT 1 FROM pets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)) as cursor:
                    if await cursor.fetchone() is not None:
                        await self.conn.rollback()
                        return "has_pet"
                taken = await self._run(
                    "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                    (price, guild_id, user_id, price),
                )
                if not taken:
                    await self.conn.rollback()
                    return "short"
                await self._run(
                    "INSERT INTO pets (guild_id, user_id, species, name, food_at, fun_at, adopted_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (guild_id, user_id, species, name, now, now, now),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return "ok"

    async def pet_feed(self, guild_id: int, user_id: int, expected_food_at: int, now: int, cost: int, xp: int) -> str:
        """Pay for food and fill the pet up. 'ok', 'short', 'changed' (it was fed a moment ago) or 'gone' (no pet)."""
        async with self._lock:
            try:
                if cost:
                    paid = await self._run(
                        "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                        (cost, guild_id, user_id, cost),
                    )
                    if not paid:
                        await self.conn.rollback()
                        return "short"
                fed = await self._run(
                    "UPDATE pets SET food = 100, food_at = ?, xp = xp + ? WHERE guild_id = ? AND user_id = ? AND food_at = ?",
                    (now, xp, guild_id, user_id, expected_food_at),
                )
                if not fed:
                    await self.conn.rollback()
                    exists = await self._fetchone("SELECT 1 FROM pets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
                    return "changed" if exists else "gone"
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return "ok"

    async def pet_play(self, guild_id: int, user_id: int, expected_fun_at: int, now: int, xp: int) -> str:
        """Play with the pet. 'ok', 'changed' (it was played with a moment ago) or 'gone'."""
        changed, _ = await self._execute(
            "UPDATE pets SET fun = 100, fun_at = ?, xp = xp + ? WHERE guild_id = ? AND user_id = ? AND fun_at = ?",
            (now, xp, guild_id, user_id, expected_fun_at),
        )
        if changed:
            return "ok"
        return "changed" if await self.pet_get(guild_id, user_id) else "gone"

    async def pet_rename(self, guild_id: int, user_id: int, name: str) -> bool:
        changed, _ = await self._execute("UPDATE pets SET name = ? WHERE guild_id = ? AND user_id = ?", (name, guild_id, user_id))
        return bool(changed)

    async def pet_release(self, guild_id: int, user_id: int) -> bool:
        changed, _ = await self._execute("DELETE FROM pets WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return bool(changed)

    async def pet_top(self, guild_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = await self._fetchall("SELECT * FROM pets WHERE guild_id = ? ORDER BY xp DESC, adopted_at, user_id LIMIT ?", (guild_id, limit))
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ the player market and auctions
    # Everything on sale is held here: the items leave the seller's inventory when they list, and a bid leaves the
    # bidder's wallet when they bid. Each step happens in one transaction, so a crash can't lose or copy anything.

    async def _market_number(self, guild_id: int, column: str) -> int:
        """The next listing / auction number for a server (always going up, never reused). Call with the lock held."""
        await self._run("INSERT OR IGNORE INTO market_seq (guild_id) VALUES (?)", (guild_id,))
        await self._run(f"UPDATE market_seq SET {column} = {column} + 1 WHERE guild_id = ?", (guild_id,))
        async with self.conn.execute(f"SELECT {column} FROM market_seq WHERE guild_id = ?", (guild_id,)) as cursor:
            row = await cursor.fetchone()
        return int(row[0])

    async def _take_items(self, guild_id: int, user_id: int, item: str, qty: int) -> bool:
        taken = await self._run(
            "UPDATE inventory SET qty = qty - ? WHERE guild_id = ? AND user_id = ? AND item = ? AND qty >= ?",
            (qty, guild_id, user_id, item, qty),
        )
        if taken:
            await self._run("DELETE FROM inventory WHERE guild_id = ? AND user_id = ? AND item = ? AND qty = 0", (guild_id, user_id, item))
        return bool(taken)

    async def _give_items(self, guild_id: int, user_id: int, item: str, qty: int) -> None:
        await self._run(
            "INSERT INTO inventory (guild_id, user_id, item, qty) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, item) DO UPDATE SET qty = qty + excluded.qty",
            (guild_id, user_id, item, qty),
        )

    async def _pay(self, guild_id: int, user_id: int, amount: int) -> None:
        if amount:
            await self._run("INSERT OR IGNORE INTO eco_accounts (guild_id, user_id) VALUES (?, ?)", (guild_id, user_id))
            await self._run("UPDATE eco_accounts SET wallet = wallet + ? WHERE guild_id = ? AND user_id = ?", (amount, guild_id, user_id))

    async def _charge(self, guild_id: int, user_id: int, amount: int) -> bool:
        return bool(
            await self._run(
                "UPDATE eco_accounts SET wallet = wallet - ? WHERE guild_id = ? AND user_id = ? AND wallet >= ?",
                (amount, guild_id, user_id, amount),
            )
        )

    async def market_list(self, guild_id: int, seller: int, item: str, qty: int, price: int, now: int, expires_at: int, max_listings: int) -> dict[str, Any]:
        """Put items up for sale at a fixed price. {'status': 'ok', 'num': n}, 'no_items' or 'too_many'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT COUNT(*) FROM market_listings WHERE guild_id = ? AND seller = ?", (guild_id, seller)) as cursor:
                    count = (await cursor.fetchone())[0]
                if count >= max_listings:
                    await self.conn.rollback()
                    return {"status": "too_many"}
                if not await self._take_items(guild_id, seller, item, qty):
                    await self.conn.rollback()
                    return {"status": "no_items"}
                num = await self._market_number(guild_id, "listing_seq")
                await self._run(
                    "INSERT INTO market_listings (guild_id, num, seller, item, qty, price, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (guild_id, num, seller, item, qty, price, now, expires_at),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "num": num}

    async def market_get(self, guild_id: int, num: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM market_listings WHERE guild_id = ? AND num = ?", (guild_id, num))
        return dict(row) if row else None

    async def market_browse(self, guild_id: int, item: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        """Open listings, cheapest per item first."""
        sql = "SELECT * FROM market_listings WHERE guild_id = ?"
        params: list[Any] = [guild_id]
        if item:
            sql += " AND item = ?"
            params.append(item)
        sql += " ORDER BY (price * 1.0 / qty), num LIMIT ?"
        params.append(limit)
        return [dict(row) for row in await self._fetchall(sql, tuple(params))]

    async def market_mine(self, guild_id: int, seller: int) -> list[dict[str, Any]]:
        rows = await self._fetchall("SELECT * FROM market_listings WHERE guild_id = ? AND seller = ? ORDER BY num", (guild_id, seller))
        return [dict(row) for row in rows]

    async def market_buy(self, guild_id: int, num: int, buyer: int, fee_bp: int) -> dict[str, Any]:
        """Buy a listing: the buyer pays, the seller gets the price minus the fee, the buyer gets the items.

        status: 'ok' (with the listing, fee and seller_gets), 'gone', 'own' (it is the buyer's own) or 'short'.
        """
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM market_listings WHERE guild_id = ? AND num = ?", (guild_id, num)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return {"status": "gone"}
                listing = dict(row)
                if listing["seller"] == buyer:
                    await self.conn.rollback()
                    return {"status": "own", "listing": listing}
                if not await self._charge(guild_id, buyer, listing["price"]):
                    await self.conn.rollback()
                    return {"status": "short", "listing": listing}
                cut = listing["price"] * fee_bp // 10_000
                await self._pay(guild_id, listing["seller"], listing["price"] - cut)
                await self._give_items(guild_id, buyer, listing["item"], listing["qty"])
                await self._run("DELETE FROM market_listings WHERE guild_id = ? AND num = ?", (guild_id, num))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "listing": listing, "fee": cut, "seller_gets": listing["price"] - cut}

    async def market_cancel(self, guild_id: int, num: int, seller: int) -> dict[str, Any]:
        """Take a listing off the market and get the items back. status: 'ok', 'gone' or 'not_yours'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM market_listings WHERE guild_id = ? AND num = ?", (guild_id, num)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return {"status": "gone"}
                listing = dict(row)
                if listing["seller"] != seller:
                    await self.conn.rollback()
                    return {"status": "not_yours", "listing": listing}
                await self._run("DELETE FROM market_listings WHERE guild_id = ? AND num = ?", (guild_id, num))
                await self._give_items(guild_id, seller, listing["item"], listing["qty"])
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "listing": listing}

    async def market_expire(self, now: int) -> list[dict[str, Any]]:
        """Listings nobody bought in time go back to their owners. Returns the ones that were returned."""
        returned: list[dict[str, Any]] = []
        for row in await self._fetchall("SELECT * FROM market_listings WHERE expires_at <= ? ORDER BY expires_at", (now,)):
            listing = dict(row)
            async with self._lock:
                try:
                    gone = await self._run("DELETE FROM market_listings WHERE guild_id = ? AND num = ?", (listing["guild_id"], listing["num"]))
                    if gone:
                        await self._give_items(listing["guild_id"], listing["seller"], listing["item"], listing["qty"])
                    await self.conn.commit()
                except BaseException:
                    await self.conn.rollback()
                    raise
            if gone:
                returned.append(listing)
        return returned

    async def auction_create(
        self, guild_id: int, channel_id: int, seller: int, item: str, qty: int, start_price: int, now: int, ends_at: int, max_auctions: int
    ) -> dict[str, Any]:
        """Start an auction (the items are held until it ends). {'status': 'ok', 'num': n}, 'no_items' or 'too_many'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT COUNT(*) FROM auctions WHERE guild_id = ? AND seller = ?", (guild_id, seller)) as cursor:
                    count = (await cursor.fetchone())[0]
                if count >= max_auctions:
                    await self.conn.rollback()
                    return {"status": "too_many"}
                if not await self._take_items(guild_id, seller, item, qty):
                    await self.conn.rollback()
                    return {"status": "no_items"}
                num = await self._market_number(guild_id, "auction_seq")
                await self._run(
                    "INSERT INTO auctions (guild_id, num, channel_id, seller, item, qty, start_price, created_at, ends_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (guild_id, num, channel_id, seller, item, qty, start_price, now, ends_at),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "num": num}

    async def auction_get(self, guild_id: int, num: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num))
        return dict(row) if row else None

    async def auction_list(self, guild_id: int) -> list[dict[str, Any]]:
        return [dict(row) for row in await self._fetchall("SELECT * FROM auctions WHERE guild_id = ? ORDER BY ends_at, num", (guild_id,))]

    async def auction_bid(self, guild_id: int, num: int, bidder: int, amount: int, now: int, step_bp: int, snipe_seconds: int) -> dict[str, Any]:
        """Place a bid. The coins are taken now; the bidder who was beaten gets theirs back at once.

        status: 'ok' (with the auction, the beaten bidder and bid, and whether the end moved), 'gone', 'ended',
        'own' (the seller can't bid), 'low' (with the smallest allowed bid) or 'short'.
        """
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return {"status": "gone"}
                auction = dict(row)
                if auction["ends_at"] <= now:
                    await self.conn.rollback()
                    return {"status": "ended", "auction": auction}
                if auction["seller"] == bidder:
                    await self.conn.rollback()
                    return {"status": "own", "auction": auction}
                top = auction["top_bid"]
                minimum = auction["start_price"] if top <= 0 else top + max(1, top * step_bp // 10_000)
                if amount < minimum:
                    await self.conn.rollback()
                    return {"status": "low", "auction": auction, "minimum": minimum}
                previous_bidder, previous_bid = auction["top_bidder"], top
                if previous_bidder:
                    await self._pay(guild_id, previous_bidder, previous_bid)  # (if it was the same member, this is their own bid coming back)
                if not await self._charge(guild_id, bidder, amount):
                    await self.conn.rollback()
                    return {"status": "short", "auction": auction}
                ends_at = auction["ends_at"]
                extended = False
                if ends_at - now <= snipe_seconds:
                    ends_at = max(ends_at, now + snipe_seconds)
                    extended = ends_at != auction["ends_at"]
                await self._run(
                    "UPDATE auctions SET top_bid = ?, top_bidder = ?, ends_at = ? WHERE guild_id = ? AND num = ?",
                    (amount, bidder, ends_at, guild_id, num),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        auction.update(top_bid=amount, top_bidder=bidder, ends_at=ends_at)
        return {"status": "ok", "auction": auction, "previous_bidder": previous_bidder, "previous_bid": previous_bid, "extended": extended}

    async def auction_cancel(self, guild_id: int, num: int, seller: int) -> dict[str, Any]:
        """Call off an auction nobody has bid on. status: 'ok', 'gone', 'not_yours' or 'has_bids'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return {"status": "gone"}
                auction = dict(row)
                if auction["seller"] != seller:
                    await self.conn.rollback()
                    return {"status": "not_yours", "auction": auction}
                if auction["top_bidder"]:
                    await self.conn.rollback()
                    return {"status": "has_bids", "auction": auction}
                await self._run("DELETE FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num))
                await self._give_items(guild_id, seller, auction["item"], auction["qty"])
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "auction": auction}

    async def auction_due(self, now: int) -> list[tuple[int, int]]:
        """(server, number) of every auction whose time is up."""
        rows = await self._fetchall("SELECT guild_id, num FROM auctions WHERE ends_at <= ? ORDER BY ends_at, num", (now,))
        return [(row["guild_id"], row["num"]) for row in rows]

    async def auction_settle(self, guild_id: int, num: int, fee_bp: int) -> dict[str, Any] | None:
        """End an auction once: the winner gets the items and the seller the money minus the fee; with no bids the
        items go back to the seller. Returns None when it was already settled (so nobody is paid twice)."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return None
                auction = dict(row)
                await self._run("DELETE FROM auctions WHERE guild_id = ? AND num = ?", (guild_id, num))
                cut = 0
                if auction["top_bidder"]:
                    cut = auction["top_bid"] * fee_bp // 10_000
                    await self._give_items(guild_id, auction["top_bidder"], auction["item"], auction["qty"])
                    await self._pay(guild_id, auction["seller"], auction["top_bid"] - cut)
                else:
                    await self._give_items(guild_id, auction["seller"], auction["item"], auction["qty"])
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {**auction, "fee": cut, "seller_gets": auction["top_bid"] - cut if auction["top_bidder"] else 0}

    # ------------------------------------------------------------------ the weekly boss

    async def boss_get(self, guild_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM boss WHERE guild_id = ?", (guild_id,))
        return dict(row) if row else None

    async def boss_damage_list(self, guild_id: int, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self._fetchall(
            "SELECT user_id, damage, hits FROM boss_damage WHERE guild_id = ? ORDER BY damage DESC, user_id LIMIT ?", (guild_id, limit)
        )
        return [dict(row) for row in rows]

    async def boss_spawn(self, guild_id: int, name: str, emoji: str, max_hp: int, week: int, channel_id: int, now: int, ends_at: int) -> bool:
        """Bring in a new boss, unless one is still being fought here. The last boss's damage list is cleared."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT state FROM boss WHERE guild_id = ?", (guild_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is not None and row["state"] == "active":
                    await self.conn.rollback()
                    return False
                await self._run("DELETE FROM boss_damage WHERE guild_id = ?", (guild_id,))
                await self._run(
                    "INSERT INTO boss (guild_id, name, emoji, max_hp, hp, week, channel_id, spawned_at, ends_at, state, last_hit, finished_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, 0) "
                    "ON CONFLICT (guild_id) DO UPDATE SET name = excluded.name, emoji = excluded.emoji, max_hp = excluded.max_hp, "
                    "hp = excluded.hp, week = excluded.week, channel_id = excluded.channel_id, spawned_at = excluded.spawned_at, "
                    "ends_at = excluded.ends_at, state = 'active', last_hit = 0, finished_at = 0",
                    (guild_id, name, emoji, max_hp, max_hp, week, channel_id, now, ends_at),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return True

    async def _boss_payout(self, guild_id: int, percent: int, max_hp: int, last_hit: int | None, bonus_percent: int) -> dict[int, int]:
        """Share a pool of coins by damage among everyone who fought (call with the lock held). Returns who got what."""
        from . import boss_engine

        async with self.conn.execute("SELECT user_id, damage FROM boss_damage WHERE guild_id = ?", (guild_id,)) as cursor:
            damage = {row["user_id"]: row["damage"] for row in await cursor.fetchall()}
        pool = boss_engine.pool_for(max_hp, percent)
        paid = boss_engine.split_pool(pool, damage, last_hit, pool * bonus_percent // 100 if last_hit else 0)
        for user_id, amount in paid.items():
            await self._pay(guild_id, user_id, amount)
        return paid

    async def boss_attack(self, guild_id: int, user_id: int, damage: int, now: int, win_percent: int, bonus_percent: int) -> dict[str, Any]:
        """Hit the boss. status: 'none' (no boss), 'over' (it is too late), or 'ok' with the damage dealt, what is left,
        and, when this hit won the fight, what everybody was paid."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM boss WHERE guild_id = ?", (guild_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None or row["state"] != "active":
                    await self.conn.rollback()
                    return {"status": "none", "boss": dict(row) if row else None}
                boss = dict(row)
                if boss["ends_at"] <= now:
                    await self.conn.rollback()
                    return {"status": "over", "boss": boss}
                dealt = min(max(damage, 0), boss["hp"])
                hp = boss["hp"] - dealt
                await self._run(
                    "INSERT INTO boss_damage (guild_id, user_id, damage, hits) VALUES (?, ?, ?, 1) "
                    "ON CONFLICT (guild_id, user_id) DO UPDATE SET damage = damage + excluded.damage, hits = hits + 1",
                    (guild_id, user_id, dealt),
                )
                paid: dict[int, int] | None = None
                if hp <= 0:
                    await self._run("UPDATE boss SET hp = 0, last_hit = ?, state = 'defeated', finished_at = ? WHERE guild_id = ?", (user_id, now, guild_id))
                    paid = await self._boss_payout(guild_id, win_percent, boss["max_hp"], user_id, bonus_percent)
                else:
                    await self._run("UPDATE boss SET hp = ?, last_hit = ? WHERE guild_id = ?", (hp, user_id, guild_id))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        boss.update(hp=hp, last_hit=user_id, state="defeated" if paid is not None else "active")
        return {"status": "ok", "boss": boss, "dealt": dealt, "defeated": paid is not None, "paid": paid or {}}

    async def boss_expire(self, guild_id: int, now: int, escape_percent: int) -> dict[str, Any] | None:
        """A boss whose time ran out gets away (once). Those who fought it still get a share of a smaller pool."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM boss WHERE guild_id = ?", (guild_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None or row["state"] != "active" or row["ends_at"] > now:
                    await self.conn.rollback()
                    return None
                boss = dict(row)
                await self._run("UPDATE boss SET state = 'escaped', finished_at = ? WHERE guild_id = ?", (now, guild_id))
                paid = await self._boss_payout(guild_id, escape_percent, boss["max_hp"], None, 0)
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        boss.update(state="escaped")
        return {"boss": boss, "paid": paid}

    # ------------------------------------------------------------------ heists (every crew member's fee is held here until the job is done)

    async def heist_active(self, guild_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM heists WHERE guild_id = ? ORDER BY id LIMIT 1", (guild_id,))
        return dict(row) if row else None

    async def heist_get(self, heist_id: int) -> dict[str, Any] | None:
        row = await self._fetchone("SELECT * FROM heists WHERE id = ?", (heist_id,))
        return dict(row) if row else None

    async def heist_crew(self, heist_id: int) -> list[int]:
        rows = await self._fetchall("SELECT user_id FROM heist_crew WHERE heist_id = ? ORDER BY rowid", (heist_id,))
        return [row["user_id"] for row in rows]

    async def heist_open(self, guild_id: int, channel_id: int, organizer: int, fee: int, now: int) -> dict[str, Any]:
        """Plan a heist: the organizer pays the fee and is the first of the crew. 'ok' (with the id), 'busy' or 'short'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT 1 FROM heists WHERE guild_id = ?", (guild_id,)) as cursor:
                    if await cursor.fetchone() is not None:
                        await self.conn.rollback()
                        return {"status": "busy"}
                if not await self._charge(guild_id, organizer, fee):
                    await self.conn.rollback()
                    return {"status": "short"}
                cursor = await self.conn.execute(
                    "INSERT INTO heists (guild_id, channel_id, organizer, fee, created_at) VALUES (?, ?, ?, ?, ?)",
                    (guild_id, channel_id, organizer, fee, now),
                )
                heist_id = cursor.lastrowid
                await cursor.close()
                await self._run("INSERT INTO heist_crew (heist_id, user_id) VALUES (?, ?)", (heist_id, organizer))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "id": heist_id}

    async def heist_set_message(self, heist_id: int, message_id: int) -> None:
        await self._execute("UPDATE heists SET message_id = ? WHERE id = ?", (message_id, heist_id))

    async def heist_join(self, heist_id: int, user_id: int, max_crew: int) -> dict[str, Any]:
        """Join a planned heist and pay the fee. status: 'ok' (with the crew size), 'gone', 'already', 'full' or 'short'."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM heists WHERE id = ?", (heist_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return {"status": "gone"}
                heist = dict(row)
                async with self.conn.execute("SELECT user_id FROM heist_crew WHERE heist_id = ?", (heist_id,)) as cursor:
                    crew = [r["user_id"] for r in await cursor.fetchall()]
                if user_id in crew:
                    await self.conn.rollback()
                    return {"status": "already"}
                if len(crew) >= max_crew:
                    await self.conn.rollback()
                    return {"status": "full"}
                if not await self._charge(heist["guild_id"], user_id, heist["fee"]):
                    await self.conn.rollback()
                    return {"status": "short", "fee": heist["fee"]}
                await self._run("INSERT INTO heist_crew (heist_id, user_id) VALUES (?, ?)", (heist_id, user_id))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {"status": "ok", "crew": len(crew) + 1}

    async def heist_cancel(self, heist_id: int) -> list[int] | None:
        """Call a heist off: every fee goes back. Returns the crew, or None when it was already over."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM heists WHERE id = ?", (heist_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return None
                heist = dict(row)
                async with self.conn.execute("SELECT user_id FROM heist_crew WHERE heist_id = ?", (heist_id,)) as cursor:
                    crew = [r["user_id"] for r in await cursor.fetchall()]
                for user_id in crew:
                    await self._pay(heist["guild_id"], user_id, heist["fee"])
                await self._run("DELETE FROM heist_crew WHERE heist_id = ?", (heist_id,))
                await self._run("DELETE FROM heists WHERE id = ?", (heist_id,))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return crew

    async def heist_resolve(self, heist_id: int, success: bool, payout: int) -> dict[str, Any] | None:
        """Finish a heist once. When it worked every member is paid `payout` (their fee included); otherwise the fees are lost.
        Returns the heist and its crew, or None when it was already finished."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT * FROM heists WHERE id = ?", (heist_id,)) as cursor:
                    row = await cursor.fetchone()
                if row is None:
                    await self.conn.rollback()
                    return None
                heist = dict(row)
                async with self.conn.execute("SELECT user_id FROM heist_crew WHERE heist_id = ? ORDER BY rowid", (heist_id,)) as cursor:
                    crew = [r["user_id"] for r in await cursor.fetchall()]
                if success:
                    for user_id in crew:
                        await self._pay(heist["guild_id"], user_id, payout)
                await self._run("DELETE FROM heist_crew WHERE heist_id = ?", (heist_id,))
                await self._run("DELETE FROM heists WHERE id = ?", (heist_id,))
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return {**heist, "crew": crew, "success": success, "payout": payout if success else 0}

    async def heist_refund_all(self) -> list[dict[str, Any]]:
        """After a restart: every heist that was being planned is called off and all fees go back."""
        called_off: list[dict[str, Any]] = []
        for row in await self._fetchall("SELECT * FROM heists ORDER BY id"):
            heist = dict(row)
            crew = await self.heist_cancel(heist["id"])
            if crew is not None:
                called_off.append({**heist, "crew": crew})
        return called_off


    # ------------------------------------------------------------------ the weekly leaderboard

    async def weekly_add(self, rows: list[tuple[int, int, int, int, int]]) -> None:
        """Add counts in one go. Each row is (guild_id, week, user_id, messages, voice_minutes)."""
        if not rows:
            return
        async with self._lock:
            try:
                for guild_id, week, user_id, messages, minutes in rows:
                    await self._run(
                        "INSERT INTO weekly_stats (guild_id, week, user_id, messages, voice_minutes) VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT (guild_id, week, user_id) DO UPDATE SET messages = messages + excluded.messages, "
                        "voice_minutes = voice_minutes + excluded.voice_minutes",
                        (guild_id, week, user_id, messages, minutes),
                    )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def weekly_top(self, guild_id: int, week: int, category: str, limit: int) -> list[dict[str, Any]]:
        """The best of one week for 'messages' or 'voice' (people with 0 are left out; ties go to the lower user id)."""
        column = "messages" if category == "messages" else "voice_minutes"
        rows = await self._fetchall(
            f"SELECT user_id, {column} AS value FROM weekly_stats WHERE guild_id = ? AND week = ? AND {column} > 0 "
            f"ORDER BY {column} DESC, user_id LIMIT ?",
            (guild_id, week, limit),
        )
        return [dict(row) for row in rows]

    async def weekly_get(self, guild_id: int, week: int, user_id: int) -> dict[str, int]:
        row = await self._fetchone(
            "SELECT messages, voice_minutes FROM weekly_stats WHERE guild_id = ? AND week = ? AND user_id = ?",
            (guild_id, week, user_id),
        )
        return {"messages": row["messages"], "voice": row["voice_minutes"]} if row else {"messages": 0, "voice": 0}

    async def weekly_settle(self, guild_id: int, week: int, prizes: tuple[int, ...], minimums: dict[str, int]) -> dict[str, list[tuple[int, int, int]]] | None:
        """Finish a week once: pay the prizes and remember the result. Returns {category: [(user_id, value, prize), ...]},
        or None when this week was already settled (so a restart can never pay twice)."""
        async with self._lock:
            try:
                async with self.conn.execute("SELECT 1 FROM weekly_done WHERE guild_id = ? AND week = ?", (guild_id, week)) as cursor:
                    if await cursor.fetchone() is not None:
                        await self.conn.rollback()
                        return None
                result: dict[str, list[tuple[int, int, int]]] = {}
                for category, column in (("messages", "messages"), ("voice", "voice_minutes")):
                    async with self.conn.execute(
                        f"SELECT user_id, {column} AS value FROM weekly_stats WHERE guild_id = ? AND week = ? AND {column} >= ? "
                        f"ORDER BY {column} DESC, user_id LIMIT ?",
                        (guild_id, week, max(1, minimums[category]), len(prizes)),
                    ) as cursor:
                        rows = await cursor.fetchall()
                    result[category] = [(row["user_id"], row["value"], prizes[place]) for place, row in enumerate(rows)]
                    for place, (user_id, _value, prize) in enumerate(result[category]):
                        await self._pay(guild_id, user_id, prize)
                        if place == 0:
                            await self._bump(guild_id, user_id, "weekly_first", 1)
                await self._run(
                    "INSERT INTO weekly_done (guild_id, week, summary) VALUES (?, ?, ?)",
                    (guild_id, week, json.dumps(result)),
                )
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return result

    async def weekly_last(self, guild_id: int) -> tuple[int, dict[str, list[list[int]]]] | None:
        """The most recent settled week that had any winners: (week, {category: [[user_id, value, prize], ...]})."""
        rows = await self._fetchall("SELECT week, summary FROM weekly_done WHERE guild_id = ? ORDER BY week DESC LIMIT 12", (guild_id,))
        for row in rows:
            summary = json.loads(row["summary"])
            if any(summary.get(category) for category in summary):
                return row["week"], summary
        return None

    async def weekly_prune(self, before_week: int) -> None:
        await self._execute("DELETE FROM weekly_stats WHERE week < ?", (before_week,))
        await self._execute("DELETE FROM weekly_done WHERE week < ?", (before_week - 40,))

    # ------------------------------------------------------------------ counters, badges and profile text

    async def _bump(self, guild_id: int, user_id: int, key: str, amount: int) -> None:
        """Add to a counter inside a transaction the caller already holds."""
        await self._run(
            "INSERT INTO stat_counters (guild_id, user_id, key, value) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (guild_id, user_id, key) DO UPDATE SET value = value + excluded.value",
            (guild_id, user_id, key, amount),
        )

    async def stat_add(self, guild_id: int, user_id: int, key: str, amount: int = 1) -> None:
        async with self._lock:
            try:
                await self._bump(guild_id, user_id, key, amount)
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def stat_all(self, guild_id: int, user_id: int) -> dict[str, int]:
        rows = await self._fetchall("SELECT key, value FROM stat_counters WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return {row["key"]: row["value"] for row in rows}

    async def badges_get(self, guild_id: int, user_id: int) -> dict[str, int]:
        rows = await self._fetchall("SELECT badge, earned_at FROM badges WHERE guild_id = ? AND user_id = ? ORDER BY earned_at, badge", (guild_id, user_id))
        return {row["badge"]: row["earned_at"] for row in rows}

    async def badges_award(self, guild_id: int, user_id: int, keys: list[str], now: int) -> list[str]:
        """Record badges. Returns the ones that were new (a badge is only ever earned once)."""
        new: list[str] = []
        async with self._lock:
            try:
                for key in keys:
                    if await self._run("INSERT OR IGNORE INTO badges (guild_id, user_id, badge, earned_at) VALUES (?, ?, ?, ?)", (guild_id, user_id, key, now)):
                        new.append(key)
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise
        return new

    async def bio_get(self, guild_id: int, user_id: int) -> str:
        row = await self._fetchone("SELECT bio FROM profiles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
        return row["bio"] if row else ""

    async def bio_set(self, guild_id: int, user_id: int, bio: str) -> None:
        if not bio:
            await self._execute("DELETE FROM profiles WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            return
        await self._execute(
            "INSERT INTO profiles (guild_id, user_id, bio) VALUES (?, ?, ?) ON CONFLICT (guild_id, user_id) DO UPDATE SET bio = excluded.bio",
            (guild_id, user_id, bio),
        )
