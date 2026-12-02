from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..utils import COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, ModError, guarded_sub, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

MODMAIL_KEY = "modmail"
CLOSE_BUTTON_ID = "modbot:modmail:close"
DEFAULT = {"enabled": False, "channel_id": 0, "role_id": 0, "blocked": []}
NOTE_PREFIX = "//"  # a staff message that starts with this stays in the thread and is not sent to the person
OPEN_COOLDOWN = 20  # seconds between two new conversations from the same person
MAX_BLOCKED = 200


def merge(stored: dict | None) -> dict:
    config = {**DEFAULT, "blocked": []}
    if isinstance(stored, dict):
        config.update({k: v for k, v in stored.items() if k in DEFAULT})
    config["enabled"] = bool(config["enabled"])
    config["channel_id"] = int(config["channel_id"] or 0)
    config["role_id"] = int(config["role_id"] or 0)
    config["blocked"] = [int(x) for x in config["blocked"] if str(x).isdigit()][:MAX_BLOCKED]
    return config


def is_note(text: str) -> bool:
    """A staff message meant for the staff only."""
    return text.lstrip().startswith(NOTE_PREFIX)


def message_text(message: discord.Message, limit: int = 3800) -> str:
    """What a message says, with its attachments as links (they are not copied, only linked)."""
    parts = [message.content.strip()] if message.content.strip() else []
    parts += [attachment.url for attachment in message.attachments]
    parts += [f"[sticker: {sticker.name}]" for sticker in message.stickers]
    return truncate("\n".join(parts), limit) if parts else ""


class CloseButton(discord.ui.View):
    """The persistent button at the top of every conversation."""

    def __init__(self, cog: "Modmail") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.danger, custom_id=CLOSE_BUTTON_ID)
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.cog.close_from_interaction(interaction)
        except ModError as error:
            text = str(error)
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)


class ChooseServer(discord.ui.View):
    """Shown in the DM when the person shares several servers that take modmail."""

    def __init__(self, cog: "Modmail", message: discord.Message, options: list[tuple[int, str]]) -> None:
        super().__init__(timeout=120)
        self.cog, self.message = cog, message
        select = discord.ui.Select(placeholder="Which server is this for?", options=[
            discord.SelectOption(label=truncate(name, 100), value=str(guild_id)) for guild_id, name in options[:25]])
        select.callback = self.picked
        self.select = select
        self.add_item(select)

    async def picked(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.message.author.id:
            await interaction.response.send_message("This is not yours.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content="Thank you, sending it now.", view=None)
        await self.cog.start(self.message, int(self.select.values[0]))

    async def on_timeout(self) -> None:
        self.stop()


class Modmail(commands.Cog):
    """Members write to the bot in a private message; the staff answer in a thread; the bot carries the words both ways."""

    modmail = app_commands.Group(
        name="modmail",
        description="Let members write to the staff by messaging the bot",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._last_open: dict[int, float] = {}

    async def cog_load(self) -> None:
        self.bot.add_view(CloseButton(self))

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int) -> dict:
        return merge(await self.bot.db.get_json(guild_id, MODMAIL_KEY))

    async def save_config(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_json(guild_id, MODMAIL_KEY, merge(config))

    async def _servers_for(self, user: discord.abc.User) -> list[tuple[int, str]]:
        """The servers this person shares with the bot that take modmail and have not blocked them."""
        found = []
        for guild in self.bot.guilds:
            if guild.get_member(user.id) is None:
                continue
            config = await self.config(guild.id)
            if config["enabled"] and user.id not in config["blocked"] and isinstance(guild.get_channel(config["channel_id"]), discord.TextChannel):
                found.append((guild.id, guild.name))
        return found

    # ------------------------------------------------------------------ messages

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.webhook_id is not None:
            return
        if message.guild is None:
            await self.from_person(message)
        elif isinstance(message.channel, discord.Thread):
            await self.from_staff(message)

    async def from_person(self, message: discord.Message) -> None:
        user = message.author
        appeals = self.bot.get_cog("Appeals")
        if appeals is not None and await appeals.handle_dm(message):
            return  # "appeal" is answered by the appeals part
        for thread_id, guild_id in await self.bot.db.modmail_for_user(user.id):
            if await self._relay_to_thread(message, thread_id, guild_id):
                return
        servers = await self._servers_for(user)
        if not servers:
            return
        if len(servers) == 1:
            await self.start(message, servers[0][0])
            return
        await message.channel.send("You share more than one server with me. Which one is your message for?", view=ChooseServer(self, message, servers))

    async def _relay_to_thread(self, message: discord.Message, thread_id: int, guild_id: int) -> bool:
        """Sends a person's message into their open thread. False when the thread is gone (then that conversation is closed)."""
        guild = self.bot.get_guild(guild_id)
        thread = guild.get_thread(thread_id) if guild else None
        if thread is None and guild is not None:
            try:
                thread = await guild.fetch_channel(thread_id)
            except discord.HTTPException:
                thread = None
        if thread is None:
            await self.bot.db.modmail_close(thread_id)
            return False
        text = message_text(message)
        if not text:
            return True
        try:
            if getattr(thread, "archived", False):
                await thread.edit(archived=False)
            embed = discord.Embed(description=text, color=COLOR_INFO)
            embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
            await thread.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await message.add_reaction("❌")
            return True
        try:
            await message.add_reaction("✅")
        except discord.HTTPException:
            pass
        return True

    async def start(self, message: discord.Message, guild_id: int) -> None:
        """A person writes to a server for the first time: open a thread there and put the message in it."""
        user = message.author
        guild = self.bot.get_guild(guild_id)
        config = await self.config(guild_id) if guild else None
        if guild is None or not config["enabled"] or user.id in config["blocked"]:
            await message.channel.send("I can't take messages for that server any more.")
            return
        if self._last_open.get(user.id, 0) > time.time() - OPEN_COOLDOWN:
            await message.channel.send("Please wait a moment before you start another conversation.")
            return
        existing = await self.bot.db.modmail_in_guild(guild_id, user.id)
        if existing is not None and await self._relay_to_thread(message, existing, guild_id):
            return
        channel = guild.get_channel(config["channel_id"])
        if not isinstance(channel, discord.TextChannel):
            await message.channel.send("That server's staff channel is not available right now. Please try again later.")
            return
        self._last_open[user.id] = time.time()
        try:
            thread = await channel.create_thread(name=truncate(f"{user.name} · {user.id % 10000:04d}", 90), type=discord.ChannelType.public_thread,
                                                 auto_archive_duration=10080, reason="Modmail conversation")
        except discord.HTTPException:
            log.warning("Could not make a modmail thread in guild %s", guild_id, exc_info=True)
            await message.channel.send("I could not reach the staff right now. Please try again later.")
            return
        await self.bot.db.modmail_open(thread.id, guild_id, user.id)
        member = guild.get_member(user.id)
        cases = await self.bot.db.get_user_cases(guild_id, user.id)
        embed = discord.Embed(title=f"{user.display_name} wrote to the staff", color=COLOR_SUCCESS)
        embed.add_field(name="Person", value=f"{user.mention} ({user.id})", inline=False)
        embed.add_field(name="Account made", value=ts(user.created_at, "R"))
        if member and member.joined_at:
            embed.add_field(name="Joined", value=ts(member.joined_at, "R"))
        embed.add_field(name="Cases here", value=str(len(cases)))
        embed.set_footer(text=f"Type to answer. Start a message with {NOTE_PREFIX} to keep it between staff. Press Close when done.")
        role = guild.get_role(config["role_id"]) if config["role_id"] else None
        try:
            await thread.send(content=role.mention if role else None, embed=embed, view=CloseButton(self),
                              allowed_mentions=discord.AllowedMentions(roles=[role] if role else []))
        except discord.HTTPException:
            log.warning("Could not post the first message in modmail thread %s", thread.id)
        await self._relay_to_thread(message, thread.id, guild_id)
        await message.channel.send(embed=discord.Embed(
            description=f"Your message was sent to the staff of **{guild.name}**. Their answer will arrive here. Keep writing here to add more.",
            color=COLOR_SUCCESS))

    async def from_staff(self, message: discord.Message) -> None:
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        found = await self.bot.db.modmail_thread(message.channel.id)
        if found is None or found[2] != "open" or is_note(message.content):
            return
        guild_id, user_id, _ = found
        text = message_text(message, 1800)
        if not text:
            return
        user = self.bot.get_user(user_id)
        try:
            user = user or await self.bot.fetch_user(user_id)
            await user.send(f"**Staff of {message.guild.name}:** {text}", allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await message.add_reaction("❌")
            await message.reply("I could not send that: this person has closed their private messages or shares no server with me.",
                                mention_author=False, delete_after=30)
            return
        try:
            await message.add_reaction("✅")
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ closing

    async def close_from_interaction(self, interaction: discord.Interaction) -> None:
        thread = interaction.channel
        if not isinstance(thread, discord.Thread) or interaction.guild is None:
            raise ModError("This only works inside a modmail conversation.")
        member = interaction.user
        permissions = member.guild_permissions if isinstance(member, discord.Member) else None
        if permissions is None or not (permissions.manage_messages or permissions.manage_guild or permissions.administrator):
            raise ModError("Only the staff can close a conversation.")
        found = await self.bot.db.modmail_thread(thread.id)
        if found is None:
            raise ModError("This thread is not a modmail conversation.")
        if not await self.bot.db.modmail_close(thread.id):
            raise ModError("This conversation is already closed.")
        await interaction.response.send_message(f"🔒 Closed by {member.mention}.")
        user = self.bot.get_user(found[1])
        try:
            user = user or await self.bot.fetch_user(found[1])
            await user.send(embed=discord.Embed(description=f"Your conversation with **{interaction.guild.name}** was closed. "
                                                            "Write to me again if you need them.", color=COLOR_NEUTRAL))
        except discord.HTTPException:
            pass
        try:
            await thread.edit(archived=True, locked=True)
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ commands

    @modmail.command(name="setup", description="Turn modmail on: choose the channel where conversations appear")
    @guarded_sub("manage_guild", bot_perms=("create_public_threads", "send_messages_in_threads", "view_channel"))
    @app_commands.describe(channel="A staff-only channel (every conversation becomes a thread in it)", role="Staff role to mention for each new conversation")
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel, role: discord.Role | None = None) -> None:
        permissions = channel.permissions_for(interaction.guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links and permissions.create_public_threads
                and permissions.send_messages_in_threads):
            raise ModError(f"In {channel.mention} I need View Channel, Send Messages, Embed Links, Create Public Threads and Send Messages in Threads.")
        everyone = channel.permissions_for(interaction.guild.default_role)
        warning = "\n⚠️ **Everybody can see this channel**, so everybody could read the conversations. Make it staff-only." if everyone.view_channel else ""
        config = await self.config(interaction.guild.id)
        config.update(enabled=True, channel_id=channel.id, role_id=role.id if role else 0)
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ Modmail is on. Conversations appear as threads in {channel.mention}.{warning}", ephemeral=True)

    @modmail.command(name="off", description="Turn modmail off (open conversations stay where they are)")
    @guarded_sub("manage_guild", bot_perms=())
    async def off(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        config["enabled"] = False
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("Modmail is off. Members can no longer start conversations.", ephemeral=True)

    @modmail.command(name="status", description="Show the modmail settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def status(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        opened, closed = await self.bot.db.modmail_counts(interaction.guild.id)
        embed = discord.Embed(title="Modmail", color=COLOR_INFO)
        embed.add_field(name="On", value="Yes" if config["enabled"] else "No")
        embed.add_field(name="Channel", value=f"<#{config['channel_id']}>" if config["channel_id"] else "Not set")
        embed.add_field(name="Staff role", value=f"<@&{config['role_id']}>" if config["role_id"] else "None")
        embed.add_field(name="Conversations", value=f"{opened} open, {closed} closed")
        embed.add_field(name="Blocked people", value=str(len(config["blocked"])))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @modmail.command(name="block", description="Stop a person from starting modmail conversations")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(user="The person to block")
    async def block(self, interaction: discord.Interaction, user: discord.User) -> None:
        config = await self.config(interaction.guild.id)
        if user.id in config["blocked"]:
            raise ModError("That person is blocked already.")
        if len(config["blocked"]) >= MAX_BLOCKED:
            raise ModError(f"The block list is full ({MAX_BLOCKED}).")
        config["blocked"].append(user.id)
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ {user.mention} can no longer start modmail conversations.", ephemeral=True)

    @modmail.command(name="unblock", description="Let a blocked person use modmail again")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(user="The person to let back in")
    async def unblock(self, interaction: discord.Interaction, user: discord.User) -> None:
        config = await self.config(interaction.guild.id)
        if user.id not in config["blocked"]:
            raise ModError("That person is not blocked.")
        config["blocked"].remove(user.id)
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ {user.mention} can use modmail again.", ephemeral=True)

    @modmail.command(name="close", description="Close the modmail conversation in this thread")
    @guarded_sub("manage_messages", bot_perms=())
    async def close(self, interaction: discord.Interaction) -> None:
        await self.close_from_interaction(interaction)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Modmail(bot))
