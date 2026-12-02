from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..helpers import chunk_lines
from ..ui import send_paged
from ..utils import COLOR_INFO, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot


def _usage(command: app_commands.Command) -> str:
    parts = [f"/{command.qualified_name}"]
    for parameter in command.parameters:
        name = parameter.display_name
        parts.append(f"<{name}>" if parameter.required else f"[{name}]")
    return " ".join(parts)


def _visible_to(command: app_commands.Command | app_commands.Group, permissions: discord.Permissions) -> bool:
    """Hide commands the person couldn't use anyway (based on each command's default permissions)."""
    required = command.default_permissions
    return required is None or permissions.administrator or permissions.is_superset(required)


def command_lines(cog: commands.Cog, permissions: discord.Permissions) -> list[str]:
    """The help lines for one cog. Commands are found through the command tree, because some commands of a cog are
    folded into another command's group (see command_folds.py); each leaf is listed under the cog that runs it."""
    lines: list[str] = []
    tops = cog.bot.tree.get_commands(type=discord.AppCommandType.chat_input)
    for top in sorted(tops, key=lambda c: c.name):
        if not _visible_to(top, permissions):
            continue
        if isinstance(top, app_commands.Group):
            leaves = [c for c in top.walk_commands() if isinstance(c, app_commands.Command)]
        else:
            leaves = [top]
        lines.extend(
            f"`{_usage(c)}`\n{c.description}"
            for c in sorted(leaves, key=lambda c: c.qualified_name)
            if c.binding is cog
        )
    return lines


class Utility(commands.Cog):
    """Help and information commands."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    @app_commands.command(name="help", description="List the commands you can use")
    async def help(self, interaction: discord.Interaction) -> None:
        permissions = interaction.permissions
        pages: list[discord.Embed] = []
        for cog in self.bot.cogs.values():
            lines = command_lines(cog, permissions)
            if not lines:
                continue
            chunks = chunk_lines(lines, limit=3600)
            for number, chunk in enumerate(chunks, start=1):
                title = cog.qualified_name + (f" ({number}/{len(chunks)})" if len(chunks) > 1 else "")
                embed = discord.Embed(title=title, description="\n\n".join(chunk), color=COLOR_INFO)
                if number == 1 and cog.description:
                    embed.set_author(name=truncate(cog.description, 256))
                pages.append(embed)

        if not pages:
            await interaction.response.send_message("There's nothing you can use here yet.", ephemeral=True)
            return
        for index, embed in enumerate(pages, start=1):
            embed.set_footer(text=f"<required> [optional] • page {index}/{len(pages)}")
        await send_paged(interaction, pages)

    @app_commands.command(name="ping", description="Check that the bot is responding")
    async def ping(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(f"🏓 Pong! {round(self.bot.latency * 1000)} ms", ephemeral=True)

    @app_commands.command(name="userinfo", description="Show information about a user")
    @app_commands.guild_only()
    @app_commands.describe(user="Who to look up (defaults to you)")
    async def userinfo(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        guild = interaction.guild
        user = user or interaction.user
        member = guild.get_member(user.id)

        embed = discord.Embed(
            title=str(user),
            description=f"{user.mention} · `{user.id}`" + (" · 🤖 bot" if user.bot else ""),
            color=(member.color if member and member.color.value else discord.Color(COLOR_INFO)),
        )
        embed.set_thumbnail(url=(member or user).display_avatar.url)
        embed.add_field(name="Account created", value=ts(user.created_at, "R"))
        if member is None:
            embed.add_field(name="In this server", value="No")
        else:
            if member.joined_at:
                embed.add_field(name="Joined", value=ts(member.joined_at, "R"))
            if member.nick:
                embed.add_field(name="Nickname", value=discord.utils.escape_markdown(member.nick))
            if member.is_timed_out():
                embed.add_field(name="Timed out until", value=ts(member.timed_out_until, "R"))
            roles = [role.mention for role in reversed(member.roles) if not role.is_default()]
            if roles:
                shown = roles[:15]
                extra = f" +{len(roles) - len(shown)} more" if len(roles) > len(shown) else ""
                embed.add_field(name=f"Roles ({len(roles)})", value=" ".join(shown) + extra, inline=False)

        # Moderation history is for moderators' eyes only; this reply is private either way.
        if interaction.permissions.moderate_members:
            warnings = await self.bot.db.count_active_warnings(guild.id, user.id)
            cases = await self.bot.db.get_user_cases(guild.id, user.id)
            notes = await self.bot.db.get_notes(guild.id, user.id)
            embed.add_field(
                name="Moderation",
                value=f"{warnings} active warning(s) · {len(cases)} case(s) · {len(notes)} note(s)\nSee `/history`.",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="serverinfo", description="Show information about this server")
    @app_commands.guild_only()
    async def serverinfo(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        total = guild.member_count or len(guild.members)
        bots = sum(1 for member in guild.members if member.bot)
        embed = discord.Embed(title=guild.name, description=guild.description, color=COLOR_INFO)
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="Owner", value=f"<@{guild.owner_id}>")
        embed.add_field(name="Created", value=ts(guild.created_at, "R"))
        embed.add_field(name="Members", value=f"{total} ({total - bots} people, {bots} bots)")
        embed.add_field(
            name="Channels",
            value=f"{len(guild.text_channels)} text · {len(guild.voice_channels)} voice · {len(guild.categories)} categories",
        )
        embed.add_field(name="Roles", value=str(len(guild.roles) - 1))
        embed.add_field(name="Boosts", value=f"Level {guild.premium_tier} ({guild.premium_subscription_count} boosts)")
        embed.add_field(name="Verification level", value=str(guild.verification_level).title())
        embed.set_footer(text=f"Server ID {guild.id}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="avatar", description="Show someone's avatar at full size")
    @app_commands.guild_only()
    @app_commands.describe(user="Whose avatar (defaults to you)")
    async def avatar(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        user = user or interaction.user
        member = interaction.guild.get_member(user.id)
        shown = (member or user).display_avatar
        embed = discord.Embed(title=f"{user.display_name}'s avatar", color=COLOR_INFO)
        embed.set_image(url=shown.with_size(1024).url)
        if member and member.guild_avatar:
            embed.set_footer(text="This is their server-specific avatar.")
        await interaction.response.send_message(embed=embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Utility(bot))
