from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..antinuke_engine import CONFIG_KEY as ANTINUKE_KEY
from ..antinuke_engine import merge_config
from ..gate_engine import GATE_KEY
from ..utils import COLOR_INFO, guarded_sub, require_postable

if TYPE_CHECKING:
    from ..bot import ModBot

# Permission -> what it's needed for. Shown by /config show so a missing one is obvious.
PERMISSION_CHECKLIST: tuple[tuple[str, str], ...] = (
    ("moderate_members", "timeouts"),
    ("kick_members", "kicks"),
    ("ban_members", "bans, tempbans, softbans"),
    ("manage_messages", "purge and AutoMod deletes"),
    ("manage_roles", "role commands, autorole, verification, tickets"),
    ("manage_channels", "lock, slowmode, tickets"),
    ("manage_nicknames", "/nick"),
    ("view_audit_log", "recording bans/kicks by hand, and anti-nuke"),
    ("move_members", "moving people into their own voice rooms"),
    ("connect", "voice rooms and the member counter"),
    ("speak", "blocking the Muted role from talking in voice"),
    ("add_reactions", "blocking the Muted role from reacting"),
    ("pin_messages", "pinning the economy guide (optional; needs a recent discord.py)"),
)


def _channel(channel_id: int | None, guild: discord.Guild) -> str:
    if not channel_id:
        return "not set"
    channel = guild.get_channel(channel_id)
    return channel.mention if channel else f"⚠️ deleted channel (`{channel_id}`)"


class Settings(commands.Cog):
    """Server-wide settings: where logs go, DMs to punished users, warning expiry."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    config = app_commands.Group(
        name="config",
        description="Bot settings for this server",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @config.command(name="show", description="Show every setting and check that I have the permissions I need")
    @guarded_sub("manage_guild", bot_perms=())
    async def show(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        settings = await self.bot.db.get_settings(guild.id)
        thresholds = await self.bot.db.list_thresholds(guild.id)
        days = settings["warn_expiry_days"]

        embed = discord.Embed(title=f"Settings for {guild.name}", color=COLOR_INFO)
        embed.add_field(name="Mod-log channel", value=_channel(settings["modlog_channel_id"], guild))
        embed.add_field(name="Event-log channel", value=_channel(settings["log_channel_id"], guild))
        embed.add_field(name="DM users on action", value="on" if settings["dm_on_action"] else "off")
        embed.add_field(name="Warnings expire", value=f"after {days} day(s)" if days else "never")
        embed.add_field(name="Warning thresholds", value=f"{len(thresholds)} configured")
        embed.add_field(name="Welcome channel", value=_channel(settings["welcome_channel_id"], guild))
        autorole = guild.get_role(settings["autorole_id"]) if settings["autorole_id"] else None
        embed.add_field(name="Autorole", value=autorole.mention if autorole else "not set")
        gate = await self.bot.db.get_json(guild.id, GATE_KEY)
        if gate is None:
            gate_text = "off"
        elif gate["state"] == "granting":
            gate_text = "⏳ starting"
        else:
            gate_text = "🔒 on"
        embed.add_field(name="Verification gate", value=gate_text)
        antinuke = merge_config(await self.bot.db.get_json(guild.id, ANTINUKE_KEY))
        embed.add_field(name="Anti-nuke", value=f"✅ on ({antinuke['punishment']})" if antinuke["enabled"] else "off")

        my_permissions = guild.me.guild_permissions
        checklist = [
            f"{'✅' if getattr(my_permissions, name) else '❌'} {name.replace('_', ' ').title()} — {purpose}"
            for name, purpose in PERMISSION_CHECKLIST
            if hasattr(my_permissions, name)  # an older discord.py doesn't know the newest permissions
        ]
        embed.add_field(name="My permissions", value="\n".join(checklist), inline=False)
        if guild.me.top_role.is_default():
            embed.set_footer(text="I have no role of my own yet — create one and move it above the members I should moderate.")
        else:
            embed.set_footer(text=f"My highest role is {guild.me.top_role.name}. I can only moderate members below it.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @config.command(name="modlog", description="Set the channel where cases (bans, warns, …) are posted")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The mod-log channel. Leave empty to turn mod-log posts off")
    async def modlog(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        if channel is not None:
            require_postable(channel)
        await self.bot.db.update_settings(interaction.guild.id, modlog_channel_id=channel.id if channel else None)
        text = f"✅ Cases and mod alerts will be posted in {channel.mention}." if channel else "✅ Mod-log posts are off."
        await interaction.response.send_message(text, ephemeral=True)

    @config.command(name="eventlog", description="Set the channel for message, member, role and channel events")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The event-log channel. Leave empty to turn event logging off")
    async def eventlog(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        if channel is not None:
            require_postable(channel)
        await self.bot.db.update_settings(interaction.guild.id, log_channel_id=channel.id if channel else None)
        text = (
            f"✅ Events will be logged in {channel.mention}. Choose what's logged with `/config logging toggle`."
            if channel
            else "✅ Event logging is off."
        )
        await interaction.response.send_message(text, ephemeral=True)

    @config.command(name="dm", description="Choose whether punished members get a DM explaining what happened")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(enabled="True to DM members when they're warned, timed out, kicked or banned")
    async def dm(self, interaction: discord.Interaction, enabled: bool) -> None:
        await self.bot.db.update_settings(interaction.guild.id, dm_on_action=int(enabled))
        await interaction.response.send_message(
            f"✅ DMs to punished members are now **{'on' if enabled else 'off'}**.", ephemeral=True
        )

    @config.command(name="warnexpiry", description="Make warnings stop counting toward thresholds after some days")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(days="Days until a warning stops counting (0 = warnings never expire)")
    async def warnexpiry(self, interaction: discord.Interaction, days: app_commands.Range[int, 0, 365]) -> None:
        await self.bot.db.update_settings(interaction.guild.id, warn_expiry_days=days)
        text = (
            f"✅ Warnings now stop counting toward thresholds after **{days}** day(s). They stay in `/history`."
            if days
            else "✅ Warnings never expire."
        )
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Settings(bot))
