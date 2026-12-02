from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

FLUSH_SECONDS = 60
KEEP_DAYS = 30
OPEN_LIMIT = 500  # commands that are running at the same moment, at most (the rest are not timed)
GIVE_UP_AFTER = 900.0  # a command that was started and never ended (a failed check, say) is forgotten after this many seconds


def day_of(timestamp: float) -> int:
    """Days since 1970-01-01 (UTC): the unit the numbers are kept in."""
    return int(timestamp // 86400)


class Tally:
    """Adds up what commands took until it is time to write the numbers down."""

    def __init__(self) -> None:
        self.rows: dict[tuple[int, str], list[int]] = {}  # (day, command) -> [calls, errors, total ms, slowest ms]

    def add(self, day: int, command: str, milliseconds: int, ok: bool) -> None:
        row = self.rows.setdefault((day, command), [0, 0, 0, 0])
        row[0] += 1
        row[1] += 0 if ok else 1
        row[2] += milliseconds
        row[3] = max(row[3], milliseconds)

    def take(self) -> dict[tuple[int, str], list[int]]:
        rows, self.rows = self.rows, {}
        return rows


class Timing(commands.Cog):
    """Times every slash command (from the moment the bot starts on it to the moment it is done), for the Health page of the website.

    Only the command's name and how long it took are kept, never who used it or what they typed."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.tally = Tally()
        self.starts: dict[int, float] = {}  # interaction id -> time.monotonic() when it started
        self._last_prune = 0

    async def cog_load(self) -> None:
        self.flush_loop.start()

    async def cog_unload(self) -> None:
        self.flush_loop.cancel()
        await self.flush()

    def started(self, interaction: discord.Interaction) -> None:
        """Called by the command tree before it runs a command (not for autocomplete, which is not a command).
        Timing is only a measurement: whatever goes wrong in here must never stop a command from running."""
        try:
            if interaction.type is not discord.InteractionType.application_command:
                return
            now = time.monotonic()
            if len(self.starts) >= OPEN_LIMIT:
                self.starts = {i: t for i, t in self.starts.items() if now - t < GIVE_UP_AFTER}
                if len(self.starts) >= OPEN_LIMIT:
                    return
            self.starts[interaction.id] = now
        except Exception:
            log.debug("Couldn't start timing a command", exc_info=True)

    def finished(self, interaction: discord.Interaction, ok: bool = True) -> None:
        try:
            began = self.starts.pop(interaction.id, None)
            command = getattr(interaction, "command", None)
            if began is None or command is None:
                return
            milliseconds = max(0, int((time.monotonic() - began) * 1000))
            self.tally.add(day_of(time.time()), command.qualified_name[:100], milliseconds, ok)
        except Exception:
            log.debug("Couldn't finish timing a command", exc_info=True)

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command: object) -> None:
        self.finished(interaction)

    async def flush(self, now: float | None = None) -> int:
        """Writes the numbers collected so far into the database. Returns how many rows were written."""
        now = time.time() if now is None else now
        rows = self.tally.take()
        written = 0
        try:
            for (day, command), (calls, errors, total, slowest) in rows.items():
                await self.bot.db.stats_add(day, command, calls, errors, total, slowest)
                written += 1
            if day_of(now) != self._last_prune:
                self._last_prune = day_of(now)
                await self.bot.db.stats_prune(day_of(now) - KEEP_DAYS)
        except Exception:
            log.exception("Could not write down how long commands took")
        return written

    @tasks.loop(seconds=FLUSH_SECONDS)
    async def flush_loop(self) -> None:
        await self.flush()

    @flush_loop.before_loop
    async def _before_flush(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Timing(bot))
