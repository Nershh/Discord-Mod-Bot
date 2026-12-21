"""Starts the dashboard (the local website, see web.py) when the settings ask for it."""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import TYPE_CHECKING

from discord.ext import commands

from .. import logbuffer
from .. import update_engine as engine
from .. import web_engine as w
from ..web import PROJECT, Dashboard

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEEP_UPDATE_AFTER = 60  # seconds the bot must run well after an update before the update counts as good


class DashboardCog(commands.Cog):
    """The local website. Off unless WEB_ENABLED=true and WEB_PASSWORD is set in the .env file."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.server: Dashboard | None = None
        self._confirm: asyncio.Task | None = None

    async def _confirm_update(self) -> None:
        """After an update from the Update page: once the bot has run well for a minute, tell update-guard.sh that all is fine."""
        updates = engine.updates_dir(PROJECT)
        await self.bot.wait_until_ready()
        await asyncio.sleep(KEEP_UPDATE_AFTER)
        if engine.mark_good(updates):
            log.info("The bot has been running well for a minute since its update, so the update is kept.")

    async def cog_load(self) -> None:
        config = self.bot.config
        updates = engine.updates_dir(PROJECT)
        if (updates / "pending").exists():
            log.warning("The bot was just updated from the dashboard: if it does not start properly 3 times, the earlier version is put back.")
            self._confirm = asyncio.get_running_loop().create_task(self._confirm_update())
        note = engine.peek_rollback_note(updates)
        if note:
            log.error("%s (The Update page in the dashboard shows this too.)", note)
        if not getattr(config, "web_enabled", False):
            return
        problem = w.password_problem(getattr(config, "web_password", ""))
        if problem:
            log.error("The dashboard (the local website) is NOT started: %s. Set a better password in the .env file and restart the bot. "
                      "The bot itself keeps running.", problem)
            return
        logbuffer.install().hide_secrets_of(config)
        server = Dashboard(self.bot, password=config.web_password, host=config.web_host, port=config.web_port,
                           updates=getattr(config, "web_updates", True), login_alerts=getattr(config, "web_login_alerts", True),
                           update_repo=getattr(config, "update_check_repo", ""))
        try:
            await server.start()
        except OSError as error:
            log.error("The dashboard could not start on port %s (%s). Another program may be using that port: choose another WEB_PORT in "
                      "the .env file. The bot itself keeps running.", config.web_port, error)
            return
        self.server = server
        name = socket.gethostname()
        where = "from this computer only" if config.web_host in ("127.0.0.1", "localhost", "::1") else f"from your network: http://{name}.local:{config.web_port}"
        log.info("The dashboard is running (%s; on this computer: http://localhost:%s).", where, config.web_port)

    async def cog_unload(self) -> None:
        if self._confirm is not None:
            self._confirm.cancel()
            self._confirm = None
        if self.server is not None:
            await self.server.stop()
            self.server = None


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(DashboardCog(bot))
