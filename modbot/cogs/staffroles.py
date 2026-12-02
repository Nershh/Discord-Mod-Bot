from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import ranks
from ..helpers import parse_ticket_topic
from ..utils import ModError
from ..zone import pause

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)


class StaffRoles(commands.Cog):
    """The two special roles `/setup` makes: **AutoMod Bypass** (staff give it) and **No Embeds/GIFs** (given by hand)."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    # ------------------------------------------------------------------ No Embeds/GIFs

    @staticmethod
    def blockable(guild: discord.Guild) -> list[str]:
        """Discord only lets me deny a permission I hold myself, so only those can go in the role's overwrite."""
        mine = guild.me.guild_permissions
        return [name for name in ranks.NO_EMBEDS_DENIED if getattr(mine, name, False)]

    @staticmethod
    def unblockable(guild: discord.Guild) -> list[str]:
        mine = guild.me.guild_permissions
        return [name.replace("_", " ").title() for name in ranks.NO_EMBEDS_DENIED if not getattr(mine, name, False)]

    def _needs_block(self, channel: discord.abc.GuildChannel, role: discord.Role) -> bool:
        if parse_ticket_topic(getattr(channel, "topic", None)) is not None:
            return False  # in their own ticket a member can still show staff a screenshot
        overwrite = channel.overwrites_for(role)
        return not all(getattr(overwrite, name) is False for name in self.blockable(channel.guild))

    async def apply_to_channel(self, channel: discord.abc.GuildChannel, role: discord.Role) -> bool:
        """Stop the role from posting embeds and uploads in one channel. Returns False only if it should have worked but didn't."""
        if not self._needs_block(channel, role):
            return True
        if not channel.permissions_for(channel.guild.me).manage_roles:
            return False
        overwrite = channel.overwrites_for(role)
        overwrite.update(**{name: False for name in self.blockable(channel.guild)})  # keeps anything else set for the role here
        try:
            await channel.set_permissions(role, overwrite=overwrite, reason="No Embeds/GIFs: no embeds or uploads")
        except discord.HTTPException:
            return False
        return True

    async def sync_channels(self, guild: discord.Guild, role: discord.Role) -> tuple[int, int]:
        """Apply it to every channel and category, slowly. Returns (channels ok, channels that failed)."""
        ok = failed = 0
        for channel in guild.channels:
            needed = self._needs_block(channel, role)
            if await self.apply_to_channel(channel, role):
                ok += 1
            else:
                failed += 1
            if needed:
                await pause()
        return ok, failed

    async def no_embeds_role(self, guild: discord.Guild) -> discord.Role | None:
        state = await self.bot.db.get_json(guild.id, ranks.SETUP_KEY) or {}
        return guild.get_role(state.get(ranks.NO_EMBEDS_KEY) or 0)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        """Channels made later (by anyone) get the same rule, so the role can't be dodged with a new channel."""
        role = await self.no_embeds_role(channel.guild)
        if role is not None:
            await self.apply_to_channel(channel, role)

    # ------------------------------------------------------------------ /bypass (staff only, decided when it runs)

    # No default_permissions on purpose: Staff has no Discord permissions of its own, so a permission-based
    # rule would hide the command from the very people who should use it. Staff are checked when it runs.
    bypass = app_commands.Group(name="bypass", description="Let a member skip AutoMod (staff only)", guild_only=True)

    async def _require_staff(self, interaction: discord.Interaction) -> discord.Role:
        if not await ranks.is_staff(self.bot.db, interaction.user):
            raise ModError("Only staff can give or take away AutoMod Bypass.")
        state = await self.bot.db.get_json(interaction.guild.id, ranks.SETUP_KEY) or {}
        role = interaction.guild.get_role(state.get(ranks.BYPASS_KEY) or 0)
        if role is None:
            raise ModError("There's no AutoMod Bypass role yet. An admin can create it by running `/setup`.")
        return role

    @staticmethod
    async def _usable(guild: discord.Guild, role: discord.Role) -> None:
        if await ranks.cannot_hand_out(guild, role):
            raise ModError(f"{role.mention} is above my highest role, so I can't hand it out. Move my role higher.")

    @bypass.command(name="give", description="Give a member the AutoMod Bypass role")
    @app_commands.describe(member="The member AutoMod should leave alone")
    async def bypass_give(self, interaction: discord.Interaction, member: discord.Member) -> None:
        role = await self._require_staff(interaction)
        await self._usable(interaction.guild, role)
        if member.bot:
            raise ModError("Bots don't need it.")
        if role in member.roles:
            raise ModError(f"{member.mention} already has {role.mention}.")
        await member.add_roles(role, reason=self.bot.actions.audit_reason(interaction.user, "AutoMod Bypass given"))
        await interaction.response.send_message(
            f"✅ {member.mention} now has {role.mention}: AutoMod won't touch their messages.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bypass.command(name="remove", description="Take the AutoMod Bypass role away from a member")
    @app_commands.describe(member="The member AutoMod should check again")
    async def bypass_remove(self, interaction: discord.Interaction, member: discord.Member) -> None:
        role = await self._require_staff(interaction)
        await self._usable(interaction.guild, role)
        if role not in member.roles:
            raise ModError(f"{member.mention} doesn't have {role.mention}.")
        await member.remove_roles(role, reason=self.bot.actions.audit_reason(interaction.user, "AutoMod Bypass removed"))
        await interaction.response.send_message(
            f"✅ {member.mention} no longer has {role.mention}: AutoMod checks them again.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @bypass.command(name="list", description="Show who has the AutoMod Bypass role")
    async def bypass_list(self, interaction: discord.Interaction) -> None:
        role = await self._require_staff(interaction)
        holders = [member for member in interaction.guild.members if role in member.roles]
        if not holders:
            text = f"Nobody has {role.mention} right now. Give it with `/bypass give`."
        else:
            shown = ", ".join(member.mention for member in holders[:40])
            more = f" … and {len(holders) - 40} more" if len(holders) > 40 else ""
            text = f"**{role.mention}** ({len(holders)}): {shown}{more}"
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(StaffRoles(bot))
