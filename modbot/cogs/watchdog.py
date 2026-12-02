from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

from .. import health
from ..config import EXIT_STUCK_OFFLINE

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

HARD_STOP_SECONDS = 40  # how long a proper close may take before the program is cut off anyway


class Watchdog(commands.Cog):
    """Keeps the bot from staying offline: tells systemd it is alive, and restarts the bot when Discord stays out of reach."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.limit = health.watchdog_limit()  # None unless the Raspberry Pi service is watching
        self.supervised = health.under_systemd()
        minutes = health.clamp_offline_minutes(getattr(bot.config, "offline_restart_minutes", health.DEFAULT_OFFLINE_MINUTES))
        self.restart_minutes = minutes
        self.tracker = health.OfflineTracker(minutes * 60, time.monotonic())
        self.path = health.state_path(getattr(bot.config, "database_path", ""))
        self.previous: health.Previous | None = None
        self.restart_requested = False
        self._last_touch = 0.0
        self._announced_online = False
        self._hard_stop: asyncio.TimerHandle | None = None

    # ------------------------------------------------------------------ start and stop

    async def cog_load(self) -> None:
        now = time.time()
        self.previous = health.begin_run(self.path, now, health.current_boot_id())
        story = health.describe_previous(self.previous, now)
        if story:
            (log.info if self.previous and self.previous.clean else log.warning)("%s", story)
        if self.limit:
            log.info("systemd is watching: a \"still alive\" message goes out every %.0f s (it waits up to %.0f s)", health.tick_seconds(self.limit), self.limit)
        self.tick.change_interval(seconds=health.tick_seconds(self.limit))
        self.tick.start()
        # Only now may systemd start counting: the service file says Type=notify, and until this message the bot is "starting".
        health.notify_systemd("READY=1\nSTATUS=Starting up")

    async def cog_unload(self) -> None:
        self.tick.cancel()

    # ------------------------------------------------------------------ the check

    def connected(self) -> bool:
        bot = self.bot
        return health.looks_connected(bot.is_ready(), bot.is_closed(), bot.latency)

    async def check(self, mono: float | None = None, wall: float | None = None) -> str:
        """One round of checking. Returns what happened: 'ok', 'offline', 'restarting' (used by the tests)."""
        mono = time.monotonic() if mono is None else mono
        wall = time.time() if wall is None else wall
        connected = self.connected()
        self.tracker.update(connected, mono)
        if connected and not self._announced_online:
            self._announced_online = True
            log.info("Connected to Discord.")
        if self.restart_requested:
            return "restarting"  # no more "still alive" messages: if closing hangs, systemd ends the bot too
        if self.supervised and self.tracker.should_restart(mono):
            await self.restart(f"it has been cut off from Discord for {self.tracker.offline_for(mono) / 60:.0f} minutes", wall)
            return "restarting"
        offline = self.tracker.offline_for(mono)
        if connected:
            status = f"Connected to Discord · {len(self.bot.guilds)} server(s)"
        else:
            status = f"Cut off from Discord for {offline:.0f} s" + (f" (restarts at {self.tracker.limit:.0f} s)" if self.tracker.limit and self.supervised else "")
        health.notify_systemd(f"WATCHDOG=1\nSTATUS={status}")
        if wall - self._last_touch >= health.TOUCH_SECONDS:
            self._last_touch = wall
            health.touch_run(self.path, wall)
        return "ok" if connected else "offline"

    async def restart(self, why: str, wall: float | None = None, *, code: int = EXIT_STUCK_OFFLINE, reason: str = "stuck",
                      level: int = logging.CRITICAL) -> None:
        """Ends the bot properly and on purpose. The service starts it again, which gets a stuck connection going.

        The watchdog uses the defaults. A restart that somebody asked for (the dashboard's button) passes code=0 and reason="stop":
        the service starts the bot again after any stop, and the next start then reports an ordinary, proper stop."""
        self.restart_requested = True
        log.log(level, "Restarting the bot: %s.", why)
        self.bot.exit_code = code
        self.bot.stop_reason = reason
        health.notify_systemd("STOPPING=1\nSTATUS=Restarting: " + why)
        loop = asyncio.get_running_loop()
        # If a proper close hangs as well, this ends the program anyway, so the service can start it again.
        self._hard_stop = loop.call_later(HARD_STOP_SECONDS, os._exit, code)
        self.bot.stop_task = loop.create_task(self.bot.close())

    @tasks.loop(seconds=health.TICK_SECONDS)
    async def tick(self) -> None:
        try:
            await self.check()
        except Exception:  # the checker must never be the thing that stops the bot
            log.exception("The watchdog check failed")

    # ------------------------------------------------------------------ for /botstatus

    def summary(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        return health.watchdog_summary(
            self.limit, self.restart_minutes, self.supervised, self.tracker.offline_for(time.monotonic()),
            health.read_runs(self.path), now, health.describe_previous(self.previous, now),
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Watchdog(bot))
