from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

from .. import error_report
from ..owner import find_owner
from ..utils import COLOR_WARN

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

REPORT_KEY = "error_report"


class ErrorLog(commands.Cog):
    """Sends the bot's owner a short list of the slash commands that failed, once a week."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.config.error_report:
            self.weekly.start()

    async def cog_unload(self) -> None:
        self.weekly.cancel()

    async def owner(self) -> discord.User | None:
        return await find_owner(self.bot)

    async def send_report(self, now: float | None = None) -> bool:
        """Sends the report now if there is anything to report. True when a message went out."""
        now = now or time.time()
        since = int(now - error_report.WEEK)
        total = await self.bot.db.errors_count(since)
        if total == 0:
            return False
        summary = await self.bot.db.errors_summary(since)
        owner = await self.owner()
        if owner is None:
            return False
        embed = discord.Embed(title="Weekly error report", description=error_report.report_text(summary, total), color=COLOR_WARN)
        embed.set_footer(text="Turn this report off with ERROR_REPORT=false in the .env file.")
        try:
            await owner.send(embed=embed)
        except discord.HTTPException:
            log.info("Could not send the weekly error report (the owner's private messages are closed)")
            return False
        return True

    @tasks.loop(minutes=error_report.CHECK_EVERY_MINUTES)
    async def weekly(self) -> None:
        now = time.time()
        state = await self.bot.db.get_json(0, REPORT_KEY) or {}
        last = state.get("last_sent")
        if last is None:
            await self.bot.db.set_json(0, REPORT_KEY, {"last_sent": now})  # the first report comes a week from now
            return
        if error_report.due(float(last), now):
            try:
                await self.send_report(now)
            finally:
                await self.bot.db.set_json(0, REPORT_KEY, {"last_sent": now})

    @weekly.before_loop
    async def _before_weekly(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(ErrorLog(bot))
