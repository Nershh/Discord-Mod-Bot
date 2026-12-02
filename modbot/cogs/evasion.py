from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands, tasks

from .. import evasion_engine as engine
from ..utils import COLOR_DANGER, COLOR_WARN, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

EVASION_KEY = "evasion"
BACKFILLED_KEY = "evasion_marks_done"
DEFAULT = {"enabled": True, "channel_id": 0}
BACKFILL_LIMIT = 1000


def merge(stored: Any) -> dict[str, Any]:
    config = dict(DEFAULT)
    if isinstance(stored, dict):
        config.update({k: v for k, v in stored.items() if k in DEFAULT})
    config["enabled"] = bool(config["enabled"])
    config["channel_id"] = int(config["channel_id"] or 0)
    return config


def names_of(user: Any) -> list[str]:
    """The names a person goes by: their username, their display name and (in a server) their nickname, without repeats."""
    seen, out = set(), []
    for name in (getattr(user, "name", None), getattr(user, "global_name", None), getattr(user, "nick", None)):
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(str(name))
    return out


def avatar_of(user: Any) -> str:
    avatar = getattr(user, "avatar", None)
    return str(getattr(avatar, "key", "") or "") if avatar else ""


class Evasion(commands.Cog):
    """Tells the staff when somebody who just joined looks like a person who was banned: the same profile picture, a name like theirs, or a
    brand-new account right after a ban. It only tells; it never bans anyone. It looks at this server's bans and, when the server uses the
    shared ban list, at the people on it."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.backfill_loop.start()

    async def cog_unload(self) -> None:
        self.backfill_loop.cancel()

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int) -> dict[str, Any]:
        return merge(await self.bot.db.get_json(guild_id, EVASION_KEY))

    async def save_config(self, guild_id: int, config: dict[str, Any]) -> None:
        await self.bot.db.set_json(guild_id, EVASION_KEY, merge(config))

    # ------------------------------------------------------------------ remembering what banned people looked like

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.abc.User) -> None:
        if getattr(user, "bot", False):
            return
        try:
            await self.bot.db.mark_add(guild.id, user.id, "\n".join(names_of(user)), avatar_of(user), int(time.time()))
        except Exception:
            log.exception("Could not remember what a banned person looked like")

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.abc.User) -> None:
        try:
            await self.bot.db.mark_remove(guild.id, user.id)
        except Exception:
            log.exception("Could not forget a banned person")

    async def backfill(self, guild: discord.Guild) -> int:
        """Once per server: remember what the people banned BEFORE this feature existed looked like. Returns how many were added."""
        if await self.bot.db.get_json(guild.id, BACKFILLED_KEY):
            return 0
        if not guild.me.guild_permissions.ban_members:
            return 0  # try again at the next start, when the bot may have the permission
        added = 0
        try:
            async for entry in guild.bans(limit=BACKFILL_LIMIT):
                user = entry.user
                if getattr(user, "bot", False) or await self.bot.db.mark_get(guild.id, user.id):
                    continue
                await self.bot.db.mark_add(guild.id, user.id, "\n".join(names_of(user)), avatar_of(user), 0)  # 0: when is not known
                added += 1
        except discord.HTTPException:
            log.warning("Could not read the ban list of guild %s", guild.id)
            return added
        await self.bot.db.set_json(guild.id, BACKFILLED_KEY, {"done": True, "added": added})
        return added

    @tasks.loop(count=1)
    async def backfill_loop(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.backfill(guild)
            except Exception:
                log.exception("Could not look at the old bans of guild %s", guild.id)

    @backfill_loop.before_loop
    async def _before_backfill(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ somebody joined

    async def look(self, member: discord.Member, now: float | None = None) -> list[engine.Finding]:
        """What is worth a look about this new member (nothing is sent)."""
        now = time.time() if now is None else now
        shared = (await self.bot.db.get_json(member.guild.id, "netban") or {}).get("mode", "off") != "off"
        marks = engine.marks_from_rows(await self.bot.db.marks_for(member.guild.id, include_shared=shared))
        created = member.created_at.timestamp() if getattr(member, "created_at", None) else 0
        return engine.judge(names_of(member), avatar_of(member), created, now, marks, await self.bot.db.mark_last_ban(member.guild.id), member.id)

    async def _channel(self, guild: discord.Guild, config: dict[str, Any]) -> discord.abc.Messageable | None:
        channel_id = config["channel_id"] or (await self.bot.db.get_settings(guild.id))["modlog_channel_id"]
        return guild.get_channel(channel_id) if channel_id else None

    def alert_embed(self, member: discord.Member, findings: list[engine.Finding]) -> discord.Embed:
        strong = any(f.kind != "new" for f in findings)
        embed = discord.Embed(title="Possible ban evasion" if strong else "A brand-new account right after a ban", color=COLOR_DANGER if strong else COLOR_WARN)
        embed.add_field(name="Member", value=f"{member.mention} ({member.id})\nAccount made {ts(member.created_at, 'R')}", inline=False)
        embed.add_field(name="Why this is worth a look", value=truncate("\n".join(f"• {f.text}" for f in findings), 1000), inline=False)
        lines = []
        for finding in findings:
            mark = finding.mark
            if mark is None:
                continue
            where = "here" if mark.guild_id == member.guild.id else f"in **{(self.bot.get_guild(mark.guild_id).name if self.bot.get_guild(mark.guild_id) else 'another server')}**"
            when = f" {ts(mark.banned_at, 'R')}" if mark.banned_at else ""
            lines.append(f"<@{mark.user_id}> ({mark.user_id}), banned {where}{when}")
        if lines:
            embed.add_field(name="Looks like", value=truncate("\n".join(dict.fromkeys(lines)), 1000), inline=False)
        embed.set_footer(text="Nothing was done. Look at them, and use /ban if you agree.")
        return embed

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        try:
            config = await self.config(member.guild.id)
            if not config["enabled"]:
                return
            findings = await self.look(member)
            if not findings:
                return
            channel = await self._channel(member.guild, config)
            if channel is not None:
                await channel.send(embed=self.alert_embed(member, findings))
        except discord.HTTPException:
            log.warning("Could not post a ban-evasion alert in guild %s", member.guild.id)
        except Exception:
            log.exception("The ban-evasion check failed")


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Evasion(bot))
