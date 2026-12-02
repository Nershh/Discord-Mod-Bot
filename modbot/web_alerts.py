"""Tells the bot's owner by private message when somebody signs in to the dashboard from an address it hasn't seen before, or gets
locked out for guessing wrong passwords. Rate-limited, so a stranger hammering the log-in page can't fill the owner's messages."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import TYPE_CHECKING, Callable

import discord

from .owner import find_owner
from .utils import COLOR_DANGER, COLOR_WARN

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

KNOWN_KEY = "web_known_addresses"
KEEP_ADDRESSES = 30
SAME_ALERT_SECONDS = 30 * 60  # the same kind of alert about the same address at most this often
MAX_PER_HOUR = 6  # ...and never more than this many in an hour, whatever the addresses


class LoginAlerts:
    def __init__(self, bot: "ModBot", *, enabled: bool = True, clock: Callable[[], float] = time.time) -> None:
        self.bot = bot
        self.enabled = enabled
        self.clock = clock
        self._last: dict[tuple[str, str], float] = {}
        self._sent: deque[float] = deque()
        self._tasks: set[asyncio.Task] = set()

    def _allowed(self, kind: str, address: str) -> bool:
        now = self.clock()
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        if len(self._sent) >= MAX_PER_HOUR or now - self._last.get((kind, address), -1e12) < SAME_ALERT_SECONDS:
            return False
        self._last[(kind, address)] = now
        self._sent.append(now)
        if len(self._last) > 200:
            for key in [k for k, t in self._last.items() if now - t > SAME_ALERT_SECONDS]:
                self._last.pop(key, None)
        return True

    def _launch(self, embed: discord.Embed) -> None:
        task = asyncio.get_running_loop().create_task(self._deliver(embed))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, embed: discord.Embed) -> None:
        try:
            owner = await find_owner(self.bot)
            if owner is not None:
                await owner.send(embed=embed)
        except discord.HTTPException:
            log.info("Could not send a dashboard alert (the owner's private messages are closed)")
        except Exception:
            log.exception("Could not send a dashboard alert")

    async def signed_in(self, address: str) -> bool:
        """Call after a good password. True when the address was new (and an alert was sent, unless that is switched off)."""
        try:
            known = [str(a) for a in (await self.bot.db.get_json(0, KNOWN_KEY) or [])]
        except Exception:
            known = []
        if address in known:
            return False
        known.append(address)
        try:
            await self.bot.db.set_json(0, KNOWN_KEY, known[-KEEP_ADDRESSES:])
        except Exception:
            log.exception("Could not remember a dashboard address")
        if self.enabled and self._allowed("new", address):
            embed = discord.Embed(title="Dashboard sign-in from a new address", color=COLOR_WARN,
                                  description=f"Somebody signed in to the bot's dashboard from **{address}**, an address that hasn't been used before.\n\n"
                                              "If that was you (a new phone or computer, or the network gave you a new address), ignore this message. "
                                              "If it was not, change `WEB_PASSWORD` in the .env file and restart the bot.")
            self._launch(embed)
        return True

    def locked_out(self, address: str) -> bool:
        """Call when an address has just been locked out. True when an alert was sent."""
        if not self.enabled or not self._allowed("lock", address):
            return False
        embed = discord.Embed(title="Dashboard: too many wrong passwords", color=COLOR_DANGER,
                              description=f"The address **{address}** typed the wrong password several times in a row and is locked out for a while.\n\n"
                                          "If that was you, wait ten minutes. If it was not, somebody on your network (or on the way in) is trying to guess "
                                          "the password: make `WEB_PASSWORD` in the .env file longer.")
        self._launch(embed)
        return True

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
