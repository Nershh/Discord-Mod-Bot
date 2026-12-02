from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord.ext import commands, tasks

from .. import status_engine as engine

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

TYPES = {
    "watching": discord.ActivityType.watching,
    "playing": discord.ActivityType.playing,
    "listening": discord.ActivityType.listening,
    "competing": discord.ActivityType.competing,
}


def clock_text(now: float | None = None) -> str:
    """The time where the bot runs, like '3:45 PM'."""
    moment = time.localtime(now if now is not None else time.time())
    hour = moment.tm_hour % 12 or 12
    return f"{hour}:{moment.tm_min:02d} {'AM' if moment.tm_hour < 12 else 'PM'}"


class Status(commands.Cog):
    """Changes the bot's "Watching ..." text every few seconds, cycling through the messages typed in on the website's Status page."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.config = engine.StatusConfig()
        self.step = 0
        self.applied: tuple[str, str] | None = None  # (kind, text) that is showing now, so the same words are never sent twice

    async def cog_load(self) -> None:
        self.rotate.start()

    async def cog_unload(self) -> None:
        self.rotate.cancel()

    # ------------------------------------------------------------------ the saved settings

    async def load(self) -> engine.StatusConfig:
        try:
            self.config = engine.normalize(await self.bot.db.get_json(0, engine.STATUS_KEY))
        except Exception:
            log.exception("Couldn't read the saved status text")
            self.config = engine.StatusConfig()
        return self.config

    async def save(self, config: engine.StatusConfig) -> None:
        """Saves new settings, starts the new timing and shows the first message at once."""
        await self.bot.db.set_json(0, engine.STATUS_KEY, config.to_json())
        self.config = engine.normalize(config.to_json())
        self.step = 0
        if self.rotate.is_running():
            self.rotate.change_interval(seconds=self.config.seconds)
            self.rotate.restart()  # restart() runs the first tick right away, so the change shows without waiting a whole interval

    # ------------------------------------------------------------------ what is shown

    def text_now(self) -> tuple[str, str]:
        """(kind, text) for this moment: the next message in the list, or the usual one when nothing is set."""
        template = engine.current_text(self.config, self.step)
        if template is None:
            return engine.DEFAULT_KIND, engine.DEFAULT_TEXT
        guilds = list(self.bot.guilds)
        members = sum(getattr(g, "member_count", 0) or 0 for g in guilds)
        return self.config.kind, engine.render(template, servers=len(guilds), members=members, clock=clock_text())

    async def show(self) -> bool:
        """Puts the current text up if it isn't already. Returns True when something was sent to Discord."""
        kind, text = self.text_now()
        self.step += 1
        if self.applied == (kind, text):
            return False
        await self.bot.change_presence(activity=discord.Activity(type=TYPES.get(kind, discord.ActivityType.watching), name=text))
        self.applied = (kind, text)
        return True

    @tasks.loop(seconds=engine.DEFAULT_SECONDS)
    async def rotate(self) -> None:
        try:
            if self.rotate.current_loop == 0:
                await self.load()
                if self.rotate.seconds != self.config.seconds:
                    self.rotate.change_interval(seconds=self.config.seconds)
            await self.show()
        except Exception:
            log.warning("Couldn't change the status text", exc_info=True)

    @rotate.before_loop
    async def _before_rotate(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Status(bot))
