from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..embed_engine import EmbedInputError, check_link, check_size, parse_color
from ..utils import COLOR_INFO, ModError, guarded, require_postable, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)


class EmbedModal(discord.ui.Modal, title="Create an embed"):
    heading = discord.ui.TextInput(label="Title (optional)", max_length=256, required=False)
    body = discord.ui.TextInput(
        label="Message", style=discord.TextStyle.paragraph, max_length=4000, placeholder="Supports **bold**, *italics* and links"
    )
    color = discord.ui.TextInput(label="Colour (hex like #5865F2, or a name)", max_length=20, required=False, placeholder="#5865F2")
    image = discord.ui.TextInput(label="Image link (optional, https://…)", max_length=500, required=False)
    footer = discord.ui.TextInput(label="Footer (optional)", max_length=200, required=False)

    def __init__(self, cog: "Embeds", channel: discord.abc.Messageable) -> None:
        super().__init__(timeout=900)
        self.cog = cog
        self.channel = channel

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            color = parse_color(self.color.value)
            image = check_link(self.image.value, "image link")
            check_size(self.heading.value, self.body.value, self.footer.value)
        except EmbedInputError as error:
            await interaction.response.send_message(f"⚠️ {error}\nYour text wasn't posted — run `/embed` to try again.", ephemeral=True)
            return

        embed = discord.Embed(description=self.body.value, color=color)
        if self.heading.value.strip():
            embed.title = self.heading.value.strip()
        if image:
            embed.set_image(url=image)
        if self.footer.value.strip():
            embed.set_footer(text=self.footer.value.strip())

        await interaction.response.defer(ephemeral=True)  # the reply below is private, so nobody sees who did this
        try:
            message = await self.channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            await interaction.followup.send(
                f"⚠️ Discord wouldn't post that: {truncate(error.text or str(error), 200)}\n"
                "Check that the image link works and try again.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(f"✅ Posted in {self.channel.mention}: {message.jump_url}", ephemeral=True)
        await self.cog.log_post(interaction, message, embed)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("The embed form failed", exc_info=error)
        if interaction.response.is_done():
            await interaction.followup.send("Something went wrong posting that embed.", ephemeral=True)
        else:
            await interaction.response.send_message("Something went wrong posting that embed.", ephemeral=True)


class Embeds(commands.Cog):
    """/embed: staff post a nicely formatted message as the bot, without members seeing who wrote it."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def log_post(self, interaction: discord.Interaction, message: discord.Message, embed: discord.Embed) -> None:
        """Members can't see who posted it, but the moderators can (private mod-log), so it can't be abused."""
        entry = discord.Embed(title="📝 Embed posted", color=COLOR_INFO)
        entry.add_field(name="By", value=interaction.user.mention, inline=True)
        entry.add_field(name="Channel", value=message.channel.mention, inline=True)
        entry.add_field(name="Message", value=f"[Jump to it]({message.jump_url})", inline=True)
        preview = embed.title or embed.description or ""
        entry.add_field(name="Starts with", value=truncate(preview, 200) or "—", inline=False)
        await self.bot.actions.send_modlog(interaction.guild, entry)

    @app_commands.command(name="embed", description="Post an embed as the bot. Members can't see who made it")
    @guarded("manage_messages", bot_perms=())
    @app_commands.describe(channel="Where to post it (this channel if empty)")
    async def embed(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            raise ModError("I can only post embeds in text channels and threads.")
        require_postable(target)
        yours = target.permissions_for(interaction.user)
        if not (yours.view_channel and yours.send_messages and yours.embed_links):
            raise ModError(f"You can't post embeds in {target.mention} yourself, so I won't do it for you.")
        await interaction.response.send_modal(EmbedModal(self, target))


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Embeds(bot))
