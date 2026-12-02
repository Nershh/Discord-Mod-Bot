from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..utils import COLOR_WARN, ModError, guarded_sub, require_postable, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

REPORT_KEY = "reports"


class ReportModal(discord.ui.Modal, title="Report to the moderators"):
    reason = discord.ui.TextInput(
        label="What's the problem?",
        style=discord.TextStyle.paragraph,
        placeholder="Tell the moderators what happened. Only they will see this.",
        min_length=5,
        max_length=1000,
    )

    def __init__(
        self, cog: "Reports", user: discord.abc.User, message: discord.Message | None = None
    ) -> None:
        super().__init__()
        self.cog = cog
        self.user = user
        self.message = message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.submit(interaction, self.user, self.message, self.reason.value)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Report form failed", exc_info=error)
        text = "Something went wrong sending your report. Please try again, or message a moderator directly."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


class Reports(commands.Cog):
    """Lets members flag a message or person to the moderators privately (right-click → Apps)."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.message_menu = app_commands.ContextMenu(name="Report message", callback=self.report_message)
        self.user_menu = app_commands.ContextMenu(name="Report user", callback=self.report_user)

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.message_menu)
        self.bot.tree.add_command(self.user_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.message_menu.name, type=self.message_menu.type)
        self.bot.tree.remove_command(self.user_menu.name, type=self.user_menu.type)

    # ------------------------------------------------------------------ plumbing

    async def _destination(self, guild: discord.Guild) -> discord.abc.Messageable | None:
        """The report channel if one is set, otherwise the mod-log channel."""
        stored = await self.bot.db.get_json(guild.id, REPORT_KEY)
        channel_id = stored.get("channel_id") if stored else None
        if not channel_id:
            channel_id = (await self.bot.db.get_settings(guild.id))["modlog_channel_id"]
        return guild.get_channel(channel_id) if channel_id else None

    async def _open_form(
        self, interaction: discord.Interaction, user: discord.abc.User, message: discord.Message | None
    ) -> None:
        if user.id == interaction.user.id:
            raise ModError("You can't report yourself.")
        if user.id == self.bot.user.id:
            raise ModError("That's me — if something's wrong, report the person who prompted it.")
        # Fail now, not after the reporter has typed a whole report that has nowhere to go.
        if await self._destination(interaction.guild) is None:
            raise ModError("Reporting isn't set up on this server yet. Please message a moderator directly.")
        await interaction.response.send_modal(ReportModal(self, user, message))

    async def submit(
        self,
        interaction: discord.Interaction,
        user: discord.abc.User,
        message: discord.Message | None,
        reason: str,
    ) -> None:
        channel = await self._destination(interaction.guild)
        if channel is None:
            await interaction.response.send_message(
                "Reporting isn't set up on this server any more. Please message a moderator directly.", ephemeral=True
            )
            return

        embed = discord.Embed(
            title="🚩 New report", description=truncate(reason, 1000), color=COLOR_WARN, timestamp=discord.utils.utcnow()
        )
        embed.add_field(name="Reported", value=f"{user.mention}\n`{user.id}`")
        embed.add_field(name="Reported by", value=f"{interaction.user.mention}\n`{interaction.user.id}`")
        if message is not None:
            embed.add_field(
                name="Message",
                value=f"[Jump to it]({message.jump_url}) in {message.channel.mention}",
                inline=False,
            )
            embed.add_field(name="Content", value=truncate(message.content or "*no text*", 1024), inline=False)
            if message.attachments:
                embed.add_field(name="Attachments", value=f"{len(message.attachments)} file(s)")
        embed.set_footer(text="Act on it with /warn, /timeout, /ban … or /note add")

        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            await interaction.response.send_message(
                "I couldn't deliver your report. Please message a moderator directly.", ephemeral=True
            )
            return
        await interaction.response.send_message("✅ Thanks — your report went to the moderators.", ephemeral=True)

    # ------------------------------------------------------------------ context menus
    # One report per member per 30 seconds keeps the mod channel from being used as a spam target.

    @app_commands.guild_only()
    @app_commands.checks.cooldown(1, 30, key=lambda i: (i.guild_id, i.user.id))
    async def report_message(self, interaction: discord.Interaction, message: discord.Message) -> None:
        await self._open_form(interaction, message.author, message)

    @app_commands.guild_only()
    @app_commands.checks.cooldown(1, 30, key=lambda i: (i.guild_id, i.user.id))
    async def report_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        await self._open_form(interaction, user, None)

    # ------------------------------------------------------------------ /config reports

    reports = app_commands.Group(
        name="reports",
        description="Where member reports are sent",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @reports.command(name="channel", description="Choose the channel that receives reports")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="Report channel. Leave empty to send reports to the mod-log channel instead")
    async def reports_channel(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        if channel is None:
            await self.bot.db.delete_json(interaction.guild.id, REPORT_KEY)
            text = "✅ Reports now go to the mod-log channel (set it with `/config modlog`)."
        else:
            require_postable(channel)
            await self.bot.db.set_json(interaction.guild.id, REPORT_KEY, {"channel_id": channel.id})
            text = f"✅ Reports will be sent to {channel.mention}. Members file them via right-click → Apps → Report message / Report user."
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Reports(bot))
