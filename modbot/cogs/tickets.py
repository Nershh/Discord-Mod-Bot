from __future__ import annotations

import asyncio
import io
import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import ranks
from ..helpers import format_transcript_line, make_ticket_topic, parse_ticket_topic
from ..ui import ask_confirmation
from ..utils import COLOR_INFO, COLOR_NEUTRAL, ModError, guarded_sub, require_postable

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

TICKET_KEY = "tickets"
OPEN_BUTTON_ID = "modbot:ticket:open"
CLOSE_BUTTON_ID = "modbot:ticket:close"
MAX_TRANSCRIPT_MESSAGES = 2000
MAX_KEPT_CHARS = 200_000  # of one transcript in the database (the file posted in the log channel is never cut)
DEFAULT_PANEL_TITLE = "Need help?"
DEFAULT_PANEL_TEXT = "Press the button below to open a private ticket with the staff."


async def _say(interaction: discord.Interaction, text: str) -> None:
    """Reply privately whether or not the interaction has been answered yet."""
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


class TicketPanel(discord.ui.View):
    """The persistent 'Open a ticket' button."""

    def __init__(self, cog: "Tickets") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Open a ticket", emoji="🎫", style=discord.ButtonStyle.primary, custom_id=OPEN_BUTTON_ID)
    async def open_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.open_ticket(interaction)


class TicketControls(discord.ui.View):
    """The persistent 'Close ticket' button posted inside every ticket."""

    def __init__(self, cog: "Tickets") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=CLOSE_BUTTON_ID)
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.cog.close_ticket(interaction)
        except ModError as error:
            await _say(interaction, str(error))


class Tickets(commands.Cog):
    """Private support channels between a member and the staff, with a saved transcript when closed."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._opening: set[tuple[int, int]] = set()  # (guild, user) with a ticket being created right now
        self._closing: set[int] = set()  # channel IDs being closed right now
        self._counter_lock = asyncio.Lock()

    async def cog_load(self) -> None:
        self.bot.add_view(TicketPanel(self))
        self.bot.add_view(TicketControls(self))

    # ------------------------------------------------------------------ helpers

    async def _config(self, guild_id: int) -> dict | None:
        return await self.bot.db.get_json(guild_id, TICKET_KEY)

    @staticmethod
    def _is_staff(member: discord.Member, config: dict | None) -> bool:
        permissions = member.guild_permissions
        if permissions.administrator or permissions.manage_channels:
            return True
        role_id = config.get("support_role_id") if config else None
        return bool(role_id) and any(role.id == role_id for role in member.roles)

    @staticmethod
    def _find_ticket(guild: discord.Guild, user_id: int) -> discord.TextChannel | None:
        for channel in guild.text_channels:
            if parse_ticket_topic(channel.topic) == user_id:
                return channel
        return None

    async def _transcript_channel(self, guild: discord.Guild) -> discord.abc.Messageable | None:
        settings = await self.bot.db.get_settings(guild.id)
        channel_id = settings["modlog_channel_id"] or settings["log_channel_id"]
        return guild.get_channel(channel_id) if channel_id else None

    async def _next_number(self, guild_id: int) -> int:
        async with self._counter_lock:
            config = await self._config(guild_id) or {}
            config["counter"] = config.get("counter", 0) + 1
            await self.bot.db.set_json(guild_id, TICKET_KEY, config)
            return config["counter"]

    # ------------------------------------------------------------------ opening

    async def open_ticket(self, interaction: discord.Interaction) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await _say(interaction, "Tickets only work inside a server.")
            return
        config = await self._config(guild.id)
        if not config or "support_role_id" not in config:
            await _say(interaction, "Tickets aren't set up on this server any more. Please message a moderator.")
            return

        key = (guild.id, member.id)
        if key in self._opening:
            await _say(interaction, "Hang on — I'm already opening your ticket.")
            return
        self._opening.add(key)  # no await between the check above and this line, so double-clicks can't both pass
        try:
            await interaction.response.defer(ephemeral=True)
            existing = self._find_ticket(guild, member.id)
            if existing is not None:
                await interaction.followup.send(f"You already have an open ticket: {existing.mention}", ephemeral=True)
                return
            channel = await self._create_channel(guild, member, config)
            await interaction.followup.send(f"✅ Your ticket is open: {channel.mention}", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send(
                "I don't have permission to create ticket channels. Please tell a moderator.", ephemeral=True
            )
        except discord.HTTPException:
            await interaction.followup.send(
                "Discord wouldn't let me create the channel (the ticket category may be full). Please tell a moderator.",
                ephemeral=True,
            )
        finally:
            self._opening.discard(key)

    async def _create_channel(self, guild: discord.Guild, member: discord.Member, config: dict) -> discord.TextChannel:
        number = await self._next_number(guild.id)
        support_role = guild.get_role(config["support_role_id"])
        category = guild.get_channel(config.get("category_id") or 0)
        if not isinstance(category, discord.CategoryChannel):
            category = None

        participant = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True, attach_files=True, embed_links=True
        )
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: participant,
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, embed_links=True,
                attach_files=True, manage_channels=True,
            ),
        }
        # The support role, and also Admin and Owner when /setup made them, so a higher rank can always see a ticket.
        for staff_role in [support_role, *await ranks.rank_roles(self.bot.db, guild)]:
            if staff_role is not None and staff_role not in overwrites:
                overwrites[staff_role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True, attach_files=True,
                    embed_links=True, manage_messages=True,
                )

        channel = await guild.create_text_channel(
            name=f"ticket-{number:04d}",
            category=category,
            overwrites=overwrites,
            topic=make_ticket_topic(member.id, member.display_name),
            reason=f"Ticket opened by {member} ({member.id})",
        )

        embed = discord.Embed(
            title=f"Ticket #{number}",
            description=(
                f"Thanks for reaching out, {member.mention}! Tell us what's going on and a member of staff "
                "will be with you as soon as they can.\n\nPress **Close ticket** when it's sorted out."
            ),
            color=COLOR_INFO,
        )
        mentions = member.mention + (f" {support_role.mention}" if support_role else "")
        await channel.send(
            mentions,
            embed=embed,
            view=TicketControls(self),
            allowed_mentions=discord.AllowedMentions(users=[member], roles=[support_role] if support_role else []),
        )
        return channel

    # ------------------------------------------------------------------ closing

    async def close_ticket(self, interaction: discord.Interaction) -> None:
        guild, channel, closer = interaction.guild, interaction.channel, interaction.user
        owner_id = parse_ticket_topic(getattr(channel, "topic", None))
        if guild is None or owner_id is None or not isinstance(closer, discord.Member):
            raise ModError("This isn't a ticket channel.")

        config = await self._config(guild.id)
        if closer.id != owner_id and not (self._is_staff(closer, config) or await ranks.is_staff(self.bot.db, closer)):
            raise ModError("Only the person who opened this ticket, or staff, can close it.")
        if channel.id in self._closing:
            raise ModError("This ticket is already being closed.")

        destination = await self._transcript_channel(guild)
        warning = "" if destination else (
            "\n⚠️ No mod-log or event-log channel is set, so the transcript is only kept for the bot's dashboard."
        )
        if not await ask_confirmation(
            interaction, f"Close this ticket? The channel will be deleted.{warning}"
        ):
            return

        self._closing.add(channel.id)
        try:
            await channel.send(f"🔒 {closer.mention} is closing this ticket…", allowed_mentions=discord.AllowedMentions.none())
            await self._save_transcript(destination, channel, owner_id, closer)
            await channel.delete(reason=f"Ticket closed by {closer} ({closer.id})")
        except discord.HTTPException:
            self._closing.discard(channel.id)
            await interaction.followup.send(
                "I couldn't finish closing the ticket. Check that I have **Manage Channels**.", ephemeral=True
            )
        finally:
            self._closing.discard(channel.id)

    async def _save_transcript(
        self,
        destination: discord.abc.Messageable | None,
        channel: discord.TextChannel,
        owner_id: int,
        closer: discord.Member,
    ) -> None:
        lines = [
            f"Transcript of #{channel.name}",
            f"Ticket owner: {owner_id}",
            f"Closed by: {closer} ({closer.id})",
            f"Saved: {discord.utils.utcnow():%Y-%m-%d %H:%M:%S} UTC",
            "-" * 40,
        ]
        count = 0
        async for message in channel.history(limit=MAX_TRANSCRIPT_MESSAGES, oldest_first=True):
            count += 1
            content = message.content or ("[embed]" if message.embeds else "")
            lines.append(
                format_transcript_line(
                    message.created_at,
                    message.author.display_name,
                    message.author.id,
                    content,
                    [attachment.url for attachment in message.attachments],
                )
            )

        await self._keep_transcript(channel, owner_id, closer, count, "\n".join(lines))
        if destination is None:
            return
        embed = discord.Embed(title="🎫 Ticket closed", color=COLOR_NEUTRAL, timestamp=discord.utils.utcnow())
        embed.add_field(name="Ticket", value=f"#{channel.name}")
        embed.add_field(name="Opened by", value=f"<@{owner_id}>")
        embed.add_field(name="Closed by", value=closer.mention)
        embed.add_field(name="Messages", value=str(count) + (" (most recent cut off)" if count >= MAX_TRANSCRIPT_MESSAGES else ""))
        data = "\n".join(lines).encode("utf-8")
        try:
            await destination.send(embed=embed, file=discord.File(io.BytesIO(data), filename=f"{channel.name}.txt"))
        except discord.HTTPException:
            log.warning("Couldn't post the transcript for %s in guild %s", channel.name, channel.guild.id)

    async def _keep_transcript(
        self, channel: discord.TextChannel, owner_id: int, closer: discord.Member, count: int, text: str
    ) -> None:
        """Save it in the database, where the dashboard's Tickets page reads it. A failure never stops the ticket closing."""
        if len(text) > MAX_KEPT_CHARS:
            text = "[the oldest messages are cut off here]\n" + text[-MAX_KEPT_CHARS:]
        owner = channel.guild.get_member(owner_id)
        try:
            await self.bot.db.ticket_log_add(
                channel.guild.id, channel_name=channel.name, owner_id=owner_id,
                owner_name=owner.display_name if owner else "", closed_by=closer.id, closed_by_name=closer.display_name,
                reason="", closed_at=int(time.time()), messages=count, transcript=text,
            )
        except Exception:
            log.exception("Couldn't keep the transcript of %s in guild %s", channel.name, channel.guild.id)

    @staticmethod
    def _panel_embed(title: str, description: str) -> discord.Embed:
        return discord.Embed(title=title, description=description, color=COLOR_INFO)

    async def save_and_post(
        self,
        guild: discord.Guild,
        support_role: discord.Role,
        category: discord.CategoryChannel | None,
        channel: discord.TextChannel | None,
        title: str = DEFAULT_PANEL_TITLE,
        description: str = DEFAULT_PANEL_TEXT,
        *,
        post: bool = True,
    ) -> str:
        """Save the ticket settings and, when `post` is True, put the 'Open a ticket' message in `channel`.

        If the earlier panel message is still in that channel it is edited instead of a second one being
        posted. The settings are only saved after the message went out, so a refusal from Discord changes
        nothing. Returns "posted", "edited" or "saved". Ticket numbers carry on from before."""
        previous = await self._config(guild.id) or {}
        config = dict(previous)
        config.update(
            support_role_id=support_role.id,
            category_id=category.id if category else None,
            counter=previous.get("counter", 0),
            panel_title=title,
            panel_text=description,
        )
        result = "saved"
        if channel is None:
            config.pop("panel_channel_id", None)
            config.pop("panel_message_id", None)
        elif previous.get("panel_channel_id") != channel.id:
            config["panel_channel_id"] = channel.id
            config.pop("panel_message_id", None)  # a different channel was chosen: the old message isn't that channel's
        if post and channel is not None:
            embed = self._panel_embed(title, description)
            old_id = config.get("panel_message_id")
            message_id = None
            if old_id:
                try:
                    await channel.get_partial_message(old_id).edit(embed=embed, view=TicketPanel(self))
                    message_id, result = old_id, "edited"
                except discord.NotFound:
                    pass  # the old message was deleted: send a new one below
            if message_id is None:
                sent = await channel.send(embed=embed, view=TicketPanel(self))
                message_id, result = sent.id, "posted"
            config["panel_message_id"] = message_id
        await self.bot.db.set_json(guild.id, TICKET_KEY, config)
        return result

    async def configure(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        support_role: discord.Role,
        category: discord.CategoryChannel | None = None,
        title: str = DEFAULT_PANEL_TITLE,
        description: str = DEFAULT_PANEL_TEXT,
        *,
        post: bool = True,
    ) -> discord.Message | None:
        """Save the ticket settings and (unless `post` is False) post the 'Open a ticket' panel.

        Ticket numbers carry on from before. Used by /ticket setup, which always posts a new panel."""
        previous = await self._config(guild.id) or {}
        config = dict(previous)
        config.update(
            support_role_id=support_role.id,
            category_id=category.id if category else None,
            counter=previous.get("counter", 0),
            panel_title=title,
            panel_text=description,
            panel_channel_id=channel.id,
        )
        message = None
        if post:
            message = await channel.send(embed=self._panel_embed(title, description), view=TicketPanel(self))
            config["panel_message_id"] = message.id
        await self.bot.db.set_json(guild.id, TICKET_KEY, config)
        return message

    # ------------------------------------------------------------------ /ticket
    # No default_permissions on this group: ticket owners must be able to see /ticket close.
    # Admin-only subcommands enforce Manage Server at runtime instead.

    ticket = app_commands.Group(name="ticket", description="Private support tickets", guild_only=True)

    @ticket.command(name="setup", description="Post a panel where members can open private support tickets")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(
        channel="Where to post the panel",
        support_role="Staff role that can see and answer every ticket",
        category="Category new tickets are created in (optional)",
        title="Heading of the panel",
        description="Text of the panel",
    )
    async def ticket_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        support_role: discord.Role,
        category: discord.CategoryChannel | None = None,
        title: app_commands.Range[str, 1, 100] = DEFAULT_PANEL_TITLE,
        description: app_commands.Range[str, 1, 1500] = DEFAULT_PANEL_TEXT,
    ) -> None:
        require_postable(channel)
        await interaction.response.defer(ephemeral=True)
        await self.configure(interaction.guild, channel, support_role, category, title, description)
        await interaction.followup.send(
            f"✅ Ticket panel posted in {channel.mention}. {support_role.mention} can see every ticket.\n"
            "Transcripts are saved to your mod-log channel (or event-log channel if there's no mod-log).",
            ephemeral=True,
        )

    @ticket.command(name="disable", description="Stop members from opening new tickets")
    @guarded_sub("manage_guild", bot_perms=())
    async def ticket_disable(self, interaction: discord.Interaction) -> None:
        if await self._config(interaction.guild.id) is None:
            raise ModError("Tickets aren't set up.")
        await self.bot.db.delete_json(interaction.guild.id, TICKET_KEY)
        await interaction.response.send_message(
            "✅ Tickets are disabled. Open tickets stay until they're closed; delete the panel message yourself.",
            ephemeral=True,
        )

    @ticket.command(name="close", description="Close the ticket you're in")
    async def ticket_close(self, interaction: discord.Interaction) -> None:
        await self.close_ticket(interaction)

    async def _staff_ticket(self, interaction: discord.Interaction) -> discord.TextChannel:
        channel = interaction.channel
        if parse_ticket_topic(getattr(channel, "topic", None)) is None:
            raise ModError("Run this inside a ticket channel.")
        if not self._is_staff(interaction.user, await self._config(interaction.guild.id)):
            raise ModError("Only staff can change who is in a ticket.")
        return channel

    @ticket.command(name="add", description="Let another member see and write in this ticket")
    @app_commands.describe(member="Who to add")
    async def ticket_add(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel = await self._staff_ticket(interaction)
        await channel.set_permissions(
            member, view_channel=True, send_messages=True, read_message_history=True,
            reason=f"Added to ticket by {interaction.user} ({interaction.user.id})",
        )
        await interaction.response.send_message(f"✅ Added {member.mention} to this ticket.")

    @ticket.command(name="remove", description="Take a member out of this ticket")
    @app_commands.describe(member="Who to remove")
    async def ticket_remove(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel = await self._staff_ticket(interaction)
        if parse_ticket_topic(channel.topic) == member.id:
            raise ModError("That's the person who opened the ticket — close it instead.")
        await channel.set_permissions(
            member, overwrite=None, reason=f"Removed from ticket by {interaction.user} ({interaction.user.id})"
        )
        await interaction.response.send_message(f"✅ Removed {member.mention} from this ticket.")


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Tickets(bot))
