from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ranks
from ..actions import MUTE_KEY, ActionResult, case_embed
from ..helpers import parse_ticket_topic
from ..utils import DEFAULT_REASON, ModError, ensure_actionable, guarded, guarded_sub
from ..zone import pause

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

MUTE_ROLE_NAME = "Muted"
MAX_MUTE_SECONDS = 365 * 24 * 60 * 60

Reason = app_commands.Range[str, 1, 512]

# What the Muted role is blocked from doing in every channel.
MUTED_PERMISSIONS: dict[str, bool] = {
    "send_messages": False,
    "send_messages_in_threads": False,
    "create_public_threads": False,
    "create_private_threads": False,
    "add_reactions": False,
    "speak": False,
    "stream": False,
    "use_application_commands": False,
}


def _result_embed(result: ActionResult, member: discord.Member, moderator: discord.abc.Snowflake) -> discord.Embed:
    embed = case_embed(result.case, member, moderator)
    if result.dm_sent is True:
        embed.set_footer(text="The member was notified by DM.")
    elif result.dm_sent is False:
        embed.set_footer(text="Couldn't DM the member (their DMs are closed).")
    return embed


class Mute(commands.Cog):
    """Role-based mutes with a timer: `/mute @member 600` mutes for 600 seconds, then lifts itself."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expire_mutes.start()

    async def cog_unload(self) -> None:
        self.expire_mutes.cancel()

    @tasks.loop(seconds=5)
    async def expire_mutes(self) -> None:
        try:
            await self.bot.actions.process_expired_mutes()
        except Exception:
            log.exception("Failed while processing expired mutes")

    @expire_mutes.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ the Muted role

    async def get_role(self, guild: discord.Guild) -> discord.Role | None:
        stored = await self.bot.db.get_json(guild.id, MUTE_KEY)
        return guild.get_role(stored["role_id"]) if stored else None

    async def ensure_role(self, guild: discord.Guild) -> tuple[discord.Role, bool]:
        """Find (or create) the Muted role and remember it. Returns (role, was_created)."""
        role = await self.get_role(guild)
        if role is None:
            role = discord.utils.get(guild.roles, name=MUTE_ROLE_NAME)  # adopt one the server already has
        created = False
        if role is None:
            role = await guild.create_role(
                name=MUTE_ROLE_NAME,
                permissions=discord.Permissions.none(),
                colour=discord.Colour.dark_grey(),
                reason="Muted role for /mute",
            )
            created = True
        await self.bot.db.set_json(guild.id, MUTE_KEY, {"role_id": role.id})
        return role, created

    @staticmethod
    def blockable(guild: discord.Guild) -> list[str]:
        """Discord only lets me deny a permission I hold myself, so only those can go in the Muted overwrite."""
        mine = guild.me.guild_permissions
        return [name for name in MUTED_PERMISSIONS if getattr(mine, name)]

    @staticmethod
    def unblockable(guild: discord.Guild) -> list[str]:
        """Human-readable names of the permissions the Muted role can't be stopped from using."""
        mine = guild.me.guild_permissions
        return [name.replace("_", " ").title() for name in MUTED_PERMISSIONS if not getattr(mine, name)]

    def _needs_block(self, channel: discord.abc.GuildChannel, role: discord.Role) -> bool:
        if parse_ticket_topic(getattr(channel, "topic", None)) is not None:
            return False  # tickets stay open to muted members so they can still talk to staff
        overwrite = channel.overwrites_for(role)
        return not all(getattr(overwrite, name) is False for name in self.blockable(channel.guild))

    async def apply_to_channel(self, channel: discord.abc.GuildChannel, role: discord.Role) -> bool:
        """Block the Muted role in one channel. Returns False only if it should have worked but didn't."""
        if not self._needs_block(channel, role):
            return True
        if not channel.permissions_for(channel.guild.me).manage_roles:
            return False
        overwrite = channel.overwrites_for(role)
        overwrite.update(**{name: False for name in self.blockable(channel.guild)})  # keeps anything else an admin set for this role here
        try:
            await channel.set_permissions(role, overwrite=overwrite, reason="Muted role: block talking and reacting")
        except discord.HTTPException:
            return False
        return True

    async def sync_channels(self, guild: discord.Guild, role: discord.Role) -> tuple[int, int]:
        """Block the Muted role in every channel and category, slowly. Returns (channels ok, channels that failed)."""
        ok = failed = 0
        for channel in guild.channels:
            needed = self._needs_block(channel, role)
            if await self.apply_to_channel(channel, role):
                ok += 1
            else:
                failed += 1
            if needed:
                await pause()  # one edit per channel adds up on a big server; going slowly avoids a rate limit
        return ok, failed

    async def _usable_role(self, guild: discord.Guild) -> discord.Role:
        role = await self.get_role(guild)
        if role is None:
            raise ModError("There's no Muted role yet. An admin can create it with `/setup` or `/muterole setup`.")
        if await ranks.cannot_hand_out(guild, role):
            raise ModError("The Muted role is above my highest role, so I can't hand it out. Move my role higher.")
        return role

    # ------------------------------------------------------------------ keeping mutes in force

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        role = await self.get_role(channel.guild)
        if role is not None:
            await self.apply_to_channel(channel, role)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Leaving and rejoining doesn't get anyone out of a mute."""
        if member.bot:
            return
        case = await self.bot.db.get_active_mute(member.guild.id, member.id, int(time.time()))
        if case is None:
            return
        role = await self.get_role(member.guild)
        if role is None or await ranks.cannot_hand_out(member.guild, role):
            return
        try:
            await member.add_roles(role, reason=f"Re-applying mute from case #{case.case_number}")
        except discord.HTTPException:
            log.warning("Couldn't re-apply the mute to %s in guild %s", member.id, member.guild.id)

    # ------------------------------------------------------------------ commands

    @app_commands.command(name="mute", description="Mute a member for a number of seconds (no talking or reacting)")
    @guarded("moderate_members", bot_perms=("manage_roles",))
    @app_commands.describe(
        member="Who to mute",
        seconds="How many seconds to mute them for (for example 600 = 10 minutes)",
        reason="Why",
    )
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        seconds: app_commands.Range[int, 1, MAX_MUTE_SECONDS],
        reason: Reason = DEFAULT_REASON,
    ) -> None:
        role = await self._usable_role(interaction.guild)
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.mute(interaction.guild, member, interaction.user, reason, seconds, role)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    @app_commands.command(name="unmute", description="Lift a member's mute early")
    @guarded("moderate_members", bot_perms=("manage_roles",))
    @app_commands.describe(member="Who to unmute", reason="Why")
    async def unmute(
        self, interaction: discord.Interaction, member: discord.Member, reason: Reason = DEFAULT_REASON
    ) -> None:
        role = await self._usable_role(interaction.guild)
        still_tracked = await self.bot.db.get_active_mute(interaction.guild.id, member.id, int(time.time()))
        if role not in member.roles and still_tracked is None:
            raise ModError(f"{member} isn't muted.")
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.unmute(interaction.guild, member, interaction.user, reason, role)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    muterole = app_commands.Group(
        name="muterole",
        description="The role that /mute hands out",
        guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    @muterole.command(name="setup", description="Create the Muted role if needed and block it in every channel")
    @guarded_sub("manage_roles", bot_perms=("manage_roles",))
    async def muterole_setup(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        await interaction.response.defer(ephemeral=True)
        role, created = await self.ensure_role(guild)
        ok, failed = await self.sync_channels(guild, role)
        lines = [
            f"✅ {'Created' if created else 'Using the existing'} {role.mention}.",
            f"It can't talk, react or speak in **{ok}** channel(s)/categories.",
        ]
        if failed:
            lines.append(f"⚠️ I couldn't change **{failed}** — I'm missing *Manage Permissions* there.")
        missing = self.unblockable(guild)
        if missing:
            lines.append(
                f"⚠️ I can't block **{', '.join(missing)}** because Discord only lets me deny permissions I have myself. "
                "Re-invite me with the link in the README to fix that."
            )
        if await ranks.cannot_hand_out(guild, role):
            lines.append("⚠️ That role is above my highest role, so I can't give it out. Move my role higher.")
        lines.append("Mute someone with `/mute`. Channels created later are handled automatically.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Mute(bot))
