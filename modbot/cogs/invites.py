from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands, tasks

from .. import invite_engine as engine

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

INVITES_KEY = "invites"
DEFAULT = {"enabled": True}
DELETED_MEANS_USED_UP = 60.0  # seconds: an invite deleted this recently may have been deleted by the join that is being looked at
KEEP_DAYS = 365
REFRESH_MINUTES = 10


def merge(stored: Any) -> dict[str, Any]:
    config = dict(DEFAULT)
    if isinstance(stored, dict):
        config.update({k: v for k, v in stored.items() if k in DEFAULT})
    config["enabled"] = bool(config["enabled"])
    return config


class Invites(commands.Cog):
    """Writes down which invite each new member used and who made it (the website shows it). Needs the Manage Server permission, because
    that is what Discord asks for before it lets a bot read the invites. The answer is a good guess, not a proof: see invite_engine.py."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.cache: dict[int, dict[str, engine.Snap]] = {}
        self.deleted: dict[tuple[int, str], float] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.refresh_loop.start()

    async def cog_unload(self) -> None:
        self.refresh_loop.cancel()

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def config(self, guild_id: int) -> dict[str, Any]:
        return merge(await self.bot.db.get_json(guild_id, INVITES_KEY))

    async def save_config(self, guild_id: int, config: dict[str, Any]) -> None:
        await self.bot.db.set_json(guild_id, INVITES_KEY, merge(config))

    @staticmethod
    def can_look(guild: discord.Guild) -> bool:
        return bool(guild.me.guild_permissions.manage_guild)

    async def _fetch(self, guild: discord.Guild) -> dict[str, engine.Snap] | None:
        """How often every invite of the server has been used right now (None when Discord won't say)."""
        if not self.can_look(guild):
            return None
        try:
            return engine.snapshot(await guild.invites())
        except discord.HTTPException:
            return None

    async def refresh(self, guild: discord.Guild) -> bool:
        """Look at the invites now and remember them as the starting point for the next join."""
        async with self._lock(guild.id):
            fresh = await self._fetch(guild)
            if fresh is None:
                self.cache.pop(guild.id, None)
                return False
            self.cache[guild.id] = fresh
            return True

    @tasks.loop(minutes=REFRESH_MINUTES)
    async def refresh_loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                if (await self.config(guild.id))["enabled"]:
                    await self.refresh(guild)
            except Exception:
                log.exception("Could not look at the invites of guild %s", guild.id)
        try:
            await self.bot.db.invite_joins_prune(int(time.time()) - KEEP_DAYS * 86400)
        except Exception:
            log.exception("Could not clear out old invite records")
        cutoff = time.time() - DELETED_MEANS_USED_UP
        self.deleted = {key: when for key, when in self.deleted.items() if when >= cutoff}

    @refresh_loop.before_loop
    async def _before_refresh(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ the events

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        guild = getattr(invite, "guild", None)
        if guild is None or guild.id not in self.cache:
            return
        self.cache[guild.id].update(engine.snapshot([invite]))

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        guild = getattr(invite, "guild", None)
        if guild is not None:
            self.deleted[(guild.id, invite.code)] = time.time()  # kept in the cache until the join that may have used it up is looked at

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        guild = member.guild
        try:
            if not (await self.config(guild.id))["enabled"]:
                return
            await self.track(member)
        except Exception:
            log.exception("Could not tell which invite %s used", member.id)

    async def track(self, member: discord.Member, now: float | None = None) -> engine.Result | None:
        """Work out which invite this new member used and write it down. None when the invites can't be read."""
        now = time.time() if now is None else now
        guild = member.guild
        async with self._lock(guild.id):
            after = await self._fetch(guild)
            before = self.cache.get(guild.id)
            if after is None:
                self.cache.pop(guild.id, None)
                return None
            self.cache[guild.id] = after
            if before is None:
                result = engine.Result("", 0, False, "the bot had not looked at the invites yet (it was just started or just got the permission)")
            else:
                gone = [code for code in before if code not in after and now - self.deleted.get((guild.id, code), 0.0) <= DELETED_MEANS_USED_UP]
                result = engine.attribute(before, after, gone)
        await self.bot.db.invite_join_add(guild.id, member.id, result.inviter_id, result.code, result.certain, int(now))
        return result


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Invites(bot))
