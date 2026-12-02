from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from discord.ext import commands, tasks

from .. import ops_engine as engine

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEEP_SECONDS = 7 * 86400
PRUNE_EVERY = 60  # ticks (one a minute)


class Sampler(commands.Cog):
    """Writes down the computer's temperature, memory, disk and load once a minute, for the dashboard's Health page.
    Only runs while the dashboard is switched on; the notes are about 40 bytes a minute and a week old ones are deleted."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._ticks = 0

    async def cog_load(self) -> None:
        if getattr(self.bot.config, "web_enabled", False):
            self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()

    def _folder(self) -> str:
        path = getattr(self.bot.config, "database_path", "") or ""
        return str(Path(path).resolve().parent) if path and path != ":memory:" else "."

    async def sample(self, now: float | None = None) -> bool:
        """Takes one measurement. False when this computer can't be measured at all (nothing is written then)."""
        now = time.time() if now is None else now
        temperature = engine.cpu_temperature()
        memory = engine.system_memory()
        load = engine.load_average()
        disk = engine.disk_space(self._folder())
        if temperature is None and memory is None and load is None:
            return False
        power = await asyncio.to_thread(engine.power_state)
        megabyte, gigabyte = 1024 * 1024, 1024 ** 3
        await self.bot.db.sample_add(
            int(now), temperature,
            memory[0] / megabyte if memory else None, memory[1] / megabyte if memory else None,
            (disk[1] - disk[0]) / gigabyte if disk else None, disk[1] / gigabyte if disk else None,
            load[0] if load else None, 1 if power is not None and power[0] else 0,
        )
        self._ticks += 1
        if self._ticks % PRUNE_EVERY == 1:
            await self.bot.db.samples_prune(int(now - KEEP_SECONDS))
        return True

    @tasks.loop(seconds=60)
    async def tick(self) -> None:
        try:
            await self.sample()
        except Exception:
            log.exception("Could not take a health measurement")

    @tick.before_loop
    async def _before_tick(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Sampler(bot))
