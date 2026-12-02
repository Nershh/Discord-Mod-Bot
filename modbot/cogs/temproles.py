from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ranks
from ..utils import COLOR_INFO, ModError, format_duration, guarded_sub, require_duration, role_error, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

MIN_SECONDS = 60  # the check runs every few seconds; a role for less than a minute is never what anyone wants
MAX_SECONDS = 365 * 24 * 60 * 60
CHECK_SECONDS = 10
LIST_LIMIT = 25

Reason = app_commands.Range[str, 1, 300]


def clean_duration(text: str) -> int:
    """Read '7d', '12h', '1w2d' as seconds, or raise a ModError that says what's wrong."""
    seconds = require_duration(text, MAX_SECONDS)
    if seconds < MIN_SECONDS:
        raise ModError("A temporary role has to last at least a minute. Try `30m`, `12h`, `7d` or `1w`.")
    return seconds


def describe(rows: list[dict], guild: discord.Guild | None = None, *, with_member: bool = True, limit: int = LIST_LIMIT) -> str:
    """The lines of `/temprole list`: who has which role and when it ends."""
    lines = []
    for row in rows[:limit]:
        role = guild.get_role(row["role_id"]) if guild is not None else None
        role_text = role.mention if role is not None else f"*(deleted role {row['role_id']})*"
        who = f"<@{row['user_id']}> · " if with_member else ""
        lines.append(f"{who}{role_text} · ends {ts(row['expires_at'], 'R')} ({ts(row['expires_at'], 'f')})")
    if len(rows) > limit:
        lines.append(f"…and {len(rows) - limit} more.")
    return "\n".join(lines)


class TempRoles(commands.Cog):
    """`/temprole give @member @Role 7d` hands out a role that takes itself away again, even across restarts."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expire_roles.start()

    async def cog_unload(self) -> None:
        self.expire_roles.cancel()

    # ------------------------------------------------------------------ the timer

    @tasks.loop(seconds=CHECK_SECONDS)
    async def expire_roles(self) -> None:
        try:
            await self.process_expired()
        except Exception:
            log.exception("Failed while taking away temporary roles")

    @expire_roles.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    async def process_expired(self) -> int:
        """Take every role whose time is up. Returns how many were finished (taken away or no longer needed)."""
        finished = 0
        for row in await self.bot.db.temp_roles_due(int(time.time())):
            if await self._finish(row):
                finished += 1
        return finished

    async def _finish(self, row: dict) -> bool:
        db = self.bot.db
        guild = self.bot.get_guild(row["guild_id"])
        if guild is None:
            await db.temp_role_delete(row["guild_id"], row["user_id"], row["role_id"])  # not in that server any more
            return True
        role = guild.get_role(row["role_id"])
        member = guild.get_member(row["user_id"])  # None if they left: Discord already took their roles
        took = False
        if member is not None and role is not None and role in member.roles:
            try:
                await member.remove_roles(role, reason="Temporary role ended")
                took = True
            except discord.Forbidden:
                log.warning("Missing permission to take the temporary role %s from %s in guild %s", role.id, member.id, guild.id)
                await db.temp_role_delete(row["guild_id"], row["user_id"], row["role_id"])
                await self._modlog(guild, "⚠️ Couldn't take a temporary role away",
                                   f"<@{row['user_id']}> still has {role.mention}. I'm not allowed to remove it (it may be above my highest role), so please take it off by hand.")
                return True
            except discord.HTTPException:
                log.warning("Discord error taking a temporary role; will try again")
                return False
        await db.temp_role_delete(row["guild_id"], row["user_id"], row["role_id"])
        if took:
            await self._modlog(guild, "⏳ Temporary role ended", f"<@{row['user_id']}> no longer has {role.mention}.")
        return True

    async def _modlog(self, guild: discord.Guild, title: str, text: str) -> None:
        embed = discord.Embed(title=truncate(title, 256), description=truncate(text, 2000), color=COLOR_INFO)
        try:
            await self.bot.actions.send_modlog(guild, embed)
        except Exception:
            log.debug("Couldn't post a temporary-role note to the mod-log", exc_info=True)

    # ------------------------------------------------------------------ keeping them honest

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Leaving and rejoining doesn't end a temporary role early: it comes back with the time that was left."""
        if member.bot:
            return
        now = int(time.time())
        for row in await self.bot.db.temp_roles_for_member(member.guild.id, member.id):
            if row["expires_at"] <= now:
                continue  # the timer will tidy this one up
            role = member.guild.get_role(row["role_id"])
            if role is None or await ranks.cannot_hand_out(member.guild, role) or role in member.roles:
                continue
            try:
                await member.add_roles(role, reason="Temporary role: welcome back, the time isn't up yet")
            except discord.HTTPException:
                log.warning("Couldn't give %s their temporary role back in guild %s", member.id, member.guild.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        """If someone takes the role away by hand, stop tracking it, so a role given again later for good isn't removed at the old time."""
        gone = {r.id for r in before.roles} - {r.id for r in after.roles}
        if not gone:
            return
        for row in await self.bot.db.temp_roles_for_member(after.guild.id, after.id):
            if row["role_id"] in gone:
                await self.bot.db.temp_role_delete(after.guild.id, after.id, row["role_id"])

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        await self.bot.db.temp_roles_delete_role(role.guild.id, role.id)

    # ------------------------------------------------------------------ commands

    temprole = app_commands.Group(
        name="temprole",
        description="Give a role that takes itself away after a while",
        guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    @temprole.command(name="give", description="Give a member a role for a set time, then take it back")
    @guarded_sub("manage_roles")
    @app_commands.describe(member="Who gets the role", role="The role to give", duration="How long, e.g. 12h, 7d, 2w", reason="Why (shown in the list)")
    async def temprole_give(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
        duration: str,
        reason: Reason = "No reason provided",
    ) -> None:
        seconds = clean_duration(duration)
        problem = role_error(interaction.guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        if member.bot:
            raise ModError("Temporary roles are for people, not bots.")
        if await ranks.cannot_hand_out(interaction.guild, role):
            raise ModError("That role is above my highest role, so I can't give it out. Move my role higher.")
        db = self.bot.db
        existing = await db.temp_role_get(interaction.guild.id, member.id, role.id)
        if role in member.roles and existing is None:
            raise ModError(f"{member} already has {role.name} for good. Take it off with `/role remove` first if it should be temporary.")
        now = int(time.time())
        ends = now + seconds
        await db.temp_role_set(interaction.guild.id, member.id, role.id, interaction.user.id, reason, now, ends)  # written first: a crash can't leave a role that never ends
        try:
            if role not in member.roles:
                await member.add_roles(role, reason=f"Temporary role from {interaction.user} ({interaction.user.id}) for {format_duration(seconds)}: {reason}")
        except discord.HTTPException as exc:
            await db.temp_role_delete(interaction.guild.id, member.id, role.id)
            raise ModError("Discord wouldn't let me give that role. Check that my role is above it and that I have Manage Roles.") from exc
        verb = "Changed the time for" if existing else "Gave"
        await interaction.response.send_message(
            f"✅ {verb} {member.mention} **{discord.utils.escape_markdown(role.name)}** for **{format_duration(seconds)}** — it ends {ts(ends, 'R')} ({ts(ends, 'f')}).",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await self._modlog(interaction.guild, "⏳ Temporary role given",
                           f"{interaction.user.mention} gave {member.mention} {role.mention} until {ts(ends, 'f')}.\n**Reason:** {truncate(reason, 300)}")

    @temprole.command(name="list", description="See who has a temporary role and when it ends")
    @guarded_sub("manage_roles", bot_perms=())
    @app_commands.describe(member="Only show this member (leave empty for everyone)")
    async def temprole_list(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        guild = interaction.guild
        rows = await self.bot.db.temp_roles_for_member(guild.id, member.id) if member else await self.bot.db.temp_roles_for_guild(guild.id)
        if not rows:
            await interaction.response.send_message(
                f"{member.mention} has no temporary roles." if member else "Nobody has a temporary role right now. Give one with `/temprole give`.",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        embed = discord.Embed(title="⏳ Temporary roles", description=describe(rows, guild, with_member=member is None), color=COLOR_INFO)
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @temprole.command(name="remove", description="Take a temporary role away now")
    @guarded_sub("manage_roles")
    @app_commands.describe(member="Who to take it from", role="The role")
    async def temprole_remove(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        problem = role_error(interaction.guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        row = await self.bot.db.temp_role_get(interaction.guild.id, member.id, role.id)
        if row is None:
            raise ModError(f"{member} doesn't have {role.name} as a temporary role. (For a normal role use `/role remove`.)")
        await self.bot.db.temp_role_delete(interaction.guild.id, member.id, role.id)
        if role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Temporary role ended early by {interaction.user} ({interaction.user.id})")
            except discord.HTTPException as exc:
                raise ModError("Discord wouldn't let me take that role away. Check that my role is above it.") from exc
        await interaction.response.send_message(
            f"✅ Took **{discord.utils.escape_markdown(role.name)}** from {member.mention}.", allowed_mentions=discord.AllowedMentions.none())
        await self._modlog(interaction.guild, "⏳ Temporary role ended early", f"{interaction.user.mention} took {role.mention} from {member.mention}.")

    # ------------------------------------------------------------------ for the website

    async def end_now(self, guild: discord.Guild, user_id: int, role_id: int) -> str:
        """Take a temporary role away right now (the website's Remove button). Returns a sentence saying what happened."""
        row = await self.bot.db.temp_role_get(guild.id, user_id, role_id)
        if row is None:
            return "That temporary role was already gone."
        role = guild.get_role(role_id)
        member = guild.get_member(user_id)
        if member is None or role is None or role not in member.roles:
            await self.bot.db.temp_role_delete(guild.id, user_id, role_id)
            if member is None:
                return "That member isn't in the server any more. I stopped keeping track of the role."
            if role is None:
                return "That role doesn't exist any more. I stopped keeping track of it."
            return "They didn't have that role any more. I stopped keeping track of it."
        try:
            await member.remove_roles(role, reason="Temporary role ended early from the website")
        except discord.Forbidden:
            raise ModError("I'm not allowed to take that role away (it may be above my highest role).") from None
        except discord.HTTPException as exc:
            raise ModError("Discord wouldn't let me take that role away just now. Try again in a moment.") from exc
        await self.bot.db.temp_role_delete(guild.id, user_id, role_id)
        return "Took the role away."


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(TempRoles(bot))
