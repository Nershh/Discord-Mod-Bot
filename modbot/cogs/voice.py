from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Iterator

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..database import VoiceRoom
from ..helpers import voice_room_name
from ..utils import COLOR_INFO, ModError, guarded_sub
from ..zone import VOICE_CATEGORY, VOICE_HUB, find_place, pause

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

VOICE_KEY = "voice"
HUB_NAME = VOICE_HUB.name
CATEGORY_NAME = VOICE_CATEGORY.name
PANEL_ID = "modbot:vc:"  # custom_id prefix of the control panel's buttons and menus


@contextlib.contextmanager
def _refusals(what: str) -> Iterator[None]:
    """Turn Discord's 'Forbidden' into a message that says what to fix."""
    try:
        yield
    except discord.Forbidden as error:
        raise ModError(
            f"I'm not allowed to {what}. Give my role **Manage Channels** and **Move Members**, "
            "and make sure it isn't blocked in that voice category."
        ) from error


async def _tell(interaction: discord.Interaction, error: BaseException) -> None:
    """Show the person a plain message when a panel button, menu or form fails."""
    if isinstance(error, ModError):
        text = str(error)
    elif isinstance(error, discord.Forbidden):
        text = "Discord refused that. Check that my role has **Manage Channels** and **Move Members**."
    else:
        log.error("Voice room control failed", exc_info=error)
        text = "Something went wrong on my end. The error has been logged."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException:
        pass


class RenameModal(discord.ui.Modal, title="Rename your voice room"):
    name = discord.ui.TextInput(label="New name", placeholder="For example: Movie night", min_length=1, max_length=100)

    def __init__(self, bot: "ModBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog = self.bot.get_cog("Voice")
        if cog is None:
            raise ModError("Voice rooms are switched off right now.")
        channel, room = cog.panel_room(interaction)
        await interaction.response.defer(ephemeral=True)
        await cog.rename_room(channel, interaction.user, str(self.name.value))
        await interaction.followup.send(f"✏️ Renamed to {channel.mention}.", ephemeral=True)
        await cog.refresh_panel(interaction.message, channel, room)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await _tell(interaction, error)


class LimitModal(discord.ui.Modal, title="Limit your voice room"):
    people = discord.ui.TextInput(label="How many people? (0 = no limit)", placeholder="0", min_length=1, max_length=2)

    def __init__(self, bot: "ModBot") -> None:
        super().__init__(timeout=300)
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        cog = self.bot.get_cog("Voice")
        if cog is None:
            raise ModError("Voice rooms are switched off right now.")
        channel, room = cog.panel_room(interaction)
        text = str(self.people.value).strip()
        if not (text.isascii() and text.isdigit()):
            raise ModError("Type a whole number from 0 to 99.")
        await cog.set_limit(channel, interaction.user, int(text))
        await cog.panel_done(interaction, channel, room, cog.limit_text(channel, int(text)))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await _tell(interaction, error)


class VoiceControlView(discord.ui.View):
    """The control panel in every temporary voice room's chat. Persistent, so it keeps working after a restart.

    Only the room's owner (or staff with Manage Channels) can use it; anyone in the room can press Claim once the
    owner has left. Every button does exactly what the matching `/vc` command does.
    """

    def __init__(self, bot: "ModBot") -> None:
        super().__init__(timeout=None)
        self.bot = bot

    def _cog(self) -> "Voice":
        cog = self.bot.get_cog("Voice")
        if cog is None:
            raise ModError("Voice rooms are switched off right now.")
        return cog

    @staticmethod
    def _picked(interaction: discord.Interaction, select: discord.ui.UserSelect) -> discord.Member:
        member = interaction.guild.get_member(select.values[0].id)
        if member is None:
            raise ModError("I can't find that person in this server.")
        return member

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await _tell(interaction, error)

    # ------------------------------------------------------------------ row 0: who can join and who can see it

    @discord.ui.button(label="Lock", emoji="🔒", style=discord.ButtonStyle.secondary, custom_id=PANEL_ID + "lock", row=0)
    async def lock(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        await cog.lock_room(channel, interaction.user)
        await cog.panel_done(interaction, channel, room, "🔒 Locked. Only people you let in can join.")

    @discord.ui.button(label="Unlock", emoji="🔓", style=discord.ButtonStyle.secondary, custom_id=PANEL_ID + "unlock", row=0)
    async def unlock(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        await cog.unlock_room(channel, interaction.user)
        await cog.panel_done(interaction, channel, room, "🔓 Open to everyone again.")

    @discord.ui.button(label="Hide", emoji="🙈", style=discord.ButtonStyle.secondary, custom_id=PANEL_ID + "hide", row=0)
    async def hide(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        await cog.hide_room(channel, interaction.user)
        await cog.panel_done(interaction, channel, room, "🙈 Hidden. Only people you let in can see this room.")

    @discord.ui.button(label="Show", emoji="👁️", style=discord.ButtonStyle.secondary, custom_id=PANEL_ID + "show", row=0)
    async def show(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        await cog.show_room(channel, interaction.user)
        await cog.panel_done(interaction, channel, room, "👁️ Visible to everyone again.")

    # ------------------------------------------------------------------ row 1: name, size, ownership

    @discord.ui.button(label="Rename", emoji="✏️", style=discord.ButtonStyle.primary, custom_id=PANEL_ID + "rename", row=1)
    async def rename(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._cog().panel_room(interaction)  # refuse before showing the form
        await interaction.response.send_modal(RenameModal(self.bot))

    @discord.ui.button(label="Limit", emoji="👥", style=discord.ButtonStyle.primary, custom_id=PANEL_ID + "limit", row=1)
    async def limit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self._cog().panel_room(interaction)
        await interaction.response.send_modal(LimitModal(self.bot))

    @discord.ui.button(label="Claim", emoji="👑", style=discord.ButtonStyle.success, custom_id=PANEL_ID + "claim", row=1)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction, owner_only=False)
        if interaction.user not in channel.members:
            raise ModError("Join this voice room first, then press Claim.")
        await cog.claim_room(channel, room, interaction.user)
        await cog.panel_done(interaction, channel, room, f"👑 You now own {channel.mention}.")

    # ------------------------------------------------------------------ rows 2-4: pick a person

    @discord.ui.select(
        cls=discord.ui.UserSelect,
        custom_id=PANEL_ID + "allow",
        placeholder="➕ Let someone in (works when locked or hidden)",
        row=2,
    )
    async def allow(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        member = self._picked(interaction, select)
        await cog.allow_member(channel, interaction.user, member)
        await cog.panel_done(interaction, channel, room, f"✅ {member.mention} can join {channel.mention}.")

    @discord.ui.select(
        cls=discord.ui.UserSelect,
        custom_id=PANEL_ID + "block",
        placeholder="⛔ Block someone (removes them if they're in)",
        row=3,
    )
    async def block(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        member = self._picked(interaction, select)
        removed = await cog.block_member(channel, room, interaction.user, member)
        await cog.panel_done(
            interaction,
            channel,
            room,
            f"⛔ {member.mention} can no longer join {channel.mention}" + (" and was removed." if removed else "."),
        )

    @discord.ui.select(
        cls=discord.ui.UserSelect,
        custom_id=PANEL_ID + "give",
        placeholder="🎁 Give the room to someone who is in it",
        row=4,
    )
    async def give(self, interaction: discord.Interaction, select: discord.ui.UserSelect) -> None:
        cog = self._cog()
        channel, room = cog.panel_room(interaction)
        member = self._picked(interaction, select)
        await cog.transfer_room(channel, room, member)
        await cog.panel_done(interaction, channel, room, f"👑 {member.mention} now owns {channel.mention}.")


class Voice(commands.Cog):
    """Join-to-create voice rooms: join the hub channel and the bot makes a room that belongs to you."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._rooms: dict[int, VoiceRoom] = {}  # channel id -> room
        self._creating: set[tuple[int, int]] = set()  # (guild, member) with a room being made right now

    async def cog_load(self) -> None:
        self._rooms = {room.channel_id: room for room in await self.bot.db.list_voice_rooms()}
        self.bot.add_view(VoiceControlView(self.bot))
        self.startup_cleanup.start()

    async def cog_unload(self) -> None:
        self.startup_cleanup.cancel()

    # ------------------------------------------------------------------ housekeeping

    @tasks.loop(count=1)
    async def startup_cleanup(self) -> None:
        """Rooms that emptied or were deleted while the bot was offline would otherwise stay forever."""
        for room in list(self._rooms.values()):
            try:
                channel = self.bot.get_channel(room.channel_id)
                if channel is None:
                    await self._forget(room.channel_id)
                elif isinstance(channel, discord.VoiceChannel) and self._is_empty(channel):
                    await self._delete_room(channel)
            except Exception:
                log.exception("Failed to clean up voice room %s", room.channel_id)

    @startup_cleanup.before_loop
    async def _before_cleanup(self) -> None:
        await self.bot.wait_until_ready()

    @staticmethod
    def _is_empty(channel: discord.VoiceChannel) -> bool:
        return not any(not member.bot for member in channel.members)

    async def _forget(self, channel_id: int) -> None:
        self._rooms.pop(channel_id, None)
        await self.bot.db.delete_voice_room(channel_id)

    async def _delete_room(self, channel: discord.VoiceChannel) -> None:
        room = self._rooms.pop(channel.id, None)
        await self.bot.db.delete_voice_room(channel.id)
        try:
            await channel.delete(reason="Temporary voice room is empty")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.warning("Couldn't delete empty voice room %s; will retry when someone next leaves it", channel.id)
            if room is not None:  # keep tracking it so it isn't orphaned
                self._rooms[channel.id] = room
                await self.bot.db.add_voice_room(room.channel_id, room.guild_id, room.owner_id)

    async def configure(
        self, guild: discord.Guild, category: discord.CategoryChannel | None = None
    ) -> tuple[discord.VoiceChannel, bool]:
        """Make sure the 'join to create' channel exists. Returns (channel, was_created).

        An existing hub is reused: the one remembered by id, else any voice channel with the hub's name (so a lost
        database never leads to a second one).
        """
        config = await self.bot.db.get_json(guild.id, VOICE_KEY)
        existing = find_place(guild, VOICE_HUB, stored_id=config.get("hub_id") if config else None).channel
        if existing is not None:
            if not config or config.get("hub_id") != existing.id:
                await self.bot.db.set_json(guild.id, VOICE_KEY, {**(config or {}), "hub_id": existing.id})
            return existing, False
        if category is None:
            category = find_place(guild, VOICE_CATEGORY).channel
        if category is None:
            category = await guild.create_category(CATEGORY_NAME, reason="Join-to-create voice rooms")
            await pause()
        hub = await guild.create_voice_channel(HUB_NAME, category=category, reason="Join-to-create voice rooms")
        await pause()
        await self.bot.db.set_json(guild.id, VOICE_KEY, {"hub_id": hub.id})
        return hub, True

    # ------------------------------------------------------------------ creating and removing rooms

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if before.channel == after.channel:
            return  # only muted/deafened/streaming changed
        try:
            if before.channel is not None and before.channel.id in self._rooms:
                if isinstance(before.channel, discord.VoiceChannel) and self._is_empty(before.channel):
                    await self._delete_room(before.channel)
            if after.channel is not None and not member.bot:
                await self._maybe_create(member, after.channel)
        except Exception:
            log.exception("Voice room handling failed for %s", member.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        if channel.id in self._rooms:
            await self._forget(channel.id)

    def _owned_room(self, guild: discord.Guild, user_id: int) -> discord.VoiceChannel | None:
        for room in list(self._rooms.values()):
            if room.guild_id == guild.id and room.owner_id == user_id:
                channel = guild.get_channel(room.channel_id)
                if isinstance(channel, discord.VoiceChannel):
                    return channel
        return None

    async def _maybe_create(self, member: discord.Member, joined: discord.abc.GuildChannel) -> None:
        guild = member.guild
        config = await self.bot.db.get_json(guild.id, VOICE_KEY)
        if not config or config.get("hub_id") != joined.id or not isinstance(joined, discord.VoiceChannel):
            return

        key = (guild.id, member.id)
        if key in self._creating:
            return
        self._creating.add(key)
        try:
            existing = self._owned_room(guild, member.id)
            if existing is not None:  # one room each, so hopping in and out can't flood the server
                await member.move_to(existing, reason="Back to their own voice room")
                return
            await self._create_room(member, joined)
        except discord.HTTPException:
            log.warning("Couldn't set up a voice room for %s in guild %s", member.id, guild.id, exc_info=True)
        finally:
            self._creating.discard(key)

    async def _create_room(self, member: discord.Member, hub: discord.VoiceChannel) -> None:
        guild = member.guild
        overwrites = dict(hub.overwrites)  # the room follows whatever rules the hub's category has
        # Explicit access for the bot: locking a room denies @everyone, which would otherwise lock the bot out too.
        overwrites[guild.me] = discord.PermissionOverwrite(view_channel=True, connect=True)
        overwrites[member] = discord.PermissionOverwrite(view_channel=True, connect=True)

        room = await guild.create_voice_channel(
            voice_room_name(member.display_name),
            category=hub.category,
            overwrites=overwrites,
            reason=f"Voice room for {member} ({member.id})",
        )
        record = VoiceRoom(channel_id=room.id, guild_id=guild.id, owner_id=member.id)
        self._rooms[room.id] = record
        await self.bot.db.add_voice_room(room.id, guild.id, member.id)
        try:
            await member.move_to(room, reason="Moved into their new voice room")
        except discord.HTTPException:
            # They left (or can't be moved) before we got there: don't leave an empty room behind.
            await self._delete_room(room)
            return
        await self.post_panel(room, record)

    # ------------------------------------------------------------------ helpers for the commands

    def _room_for(self, interaction: discord.Interaction) -> tuple[discord.VoiceChannel, VoiceRoom]:
        """The room this command applies to: the one you're in, or else the one you own."""
        member = interaction.user
        voice = getattr(member, "voice", None)
        in_channel = voice.channel if voice else None
        room = self._rooms.get(in_channel.id) if in_channel else None
        if room is None:
            room = next(
                (r for r in self._rooms.values() if r.guild_id == interaction.guild.id and r.owner_id == member.id),
                None,
            )
        if room is None:
            raise ModError("You don't have a voice room. Join the **➕ Create your room** channel to get one.")
        channel = interaction.guild.get_channel(room.channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            raise ModError("That voice room no longer exists.")
        if room.owner_id != member.id and not member.guild_permissions.manage_channels:
            raise ModError(f"This room belongs to <@{room.owner_id}>. Only they (or staff) can change it.")
        return channel, room

    @staticmethod
    async def _set_overwrite(
        channel: discord.VoiceChannel,
        target: discord.abc.Snowflake,
        *,
        reason: str,
        connect: bool | None,
        view_channel: bool | None = None,
    ) -> None:
        """Change a target's access while keeping any other settings they have in this channel."""
        overwrite = channel.overwrites_for(target)
        overwrite.connect = connect
        if view_channel is not None:
            overwrite.view_channel = view_channel
        with _refusals("change who can join that room"):
            await channel.set_permissions(target, overwrite=None if overwrite.is_empty() else overwrite, reason=reason)

    async def _make_owner(self, channel: discord.VoiceChannel, room: VoiceRoom, member: discord.Member) -> None:
        await self._set_overwrite(
            channel, member, connect=True, view_channel=True, reason=f"New voice room owner: {member}"
        )
        await self.bot.db.set_voice_room_owner(room.channel_id, member.id)
        room.owner_id = member.id

    @staticmethod
    async def _set_view(
        channel: discord.VoiceChannel, target: discord.abc.Snowflake, view: bool | None, *, reason: str
    ) -> None:
        """Show or hide the room for a target while keeping any other settings they have in this channel."""
        overwrite = channel.overwrites_for(target)
        overwrite.view_channel = view
        with _refusals("change who can see that room"):
            await channel.set_permissions(target, overwrite=None if overwrite.is_empty() else overwrite, reason=reason)

    # ------------------------------------------------------------------ what the owner can do (used by /vc and the panel)

    async def lock_room(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake) -> None:
        await self._set_overwrite(channel, channel.guild.default_role, connect=False, reason=f"Locked by {actor}")

    async def unlock_room(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake) -> None:
        await self._set_overwrite(channel, channel.guild.default_role, connect=None, reason=f"Unlocked by {actor}")

    async def hide_room(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake) -> None:
        await self._set_view(channel, channel.guild.default_role, False, reason=f"Hidden by {actor}")

    async def show_room(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake) -> None:
        await self._set_view(channel, channel.guild.default_role, None, reason=f"Shown by {actor}")

    async def allow_member(
        self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake, member: discord.Member
    ) -> None:
        if member.bot:
            raise ModError("Bots don't need an invitation.")
        await self._set_overwrite(channel, member, connect=True, view_channel=True, reason=f"Allowed by {actor}")

    async def block_member(
        self, channel: discord.VoiceChannel, room: VoiceRoom, actor: discord.abc.Snowflake, member: discord.Member
    ) -> bool:
        """Block someone from the room. Returns True if they were in it and got removed."""
        permissions = member.guild_permissions
        if member.id in (actor.id, room.owner_id):
            raise ModError("You can't block the owner of the room.")
        if member.bot or permissions.administrator or permissions.manage_channels or permissions.move_members:
            raise ModError("You can't block bots or staff from a voice room.")
        await self._set_overwrite(channel, member, connect=False, reason=f"Blocked by {actor}")
        removed = member in channel.members
        if removed:
            with _refusals("disconnect them"):
                await member.move_to(None, reason=f"Blocked from the room by {actor}")
        return removed

    async def set_limit(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake, people: int) -> None:
        with _refusals("change that room"):
            await channel.edit(user_limit=people, reason=f"Limit set by {actor}")

    @staticmethod
    def limit_text(channel: discord.VoiceChannel, people: int) -> str:
        text = f"limited to **{people}** people" if people else "no longer limited"
        return f"👥 {channel.mention} is now {text}."

    async def rename_room(self, channel: discord.VoiceChannel, actor: discord.abc.Snowflake, name: str) -> None:
        name = name.strip()
        if not name:
            raise ModError("The name can't be empty.")
        try:
            with _refusals("rename that room"):
                # Discord allows two renames per channel every 10 minutes; don't wait around for the third.
                await asyncio.wait_for(channel.edit(name=name, reason=f"Renamed by {actor}"), timeout=10)
        except asyncio.TimeoutError:
            raise ModError("Discord only lets a channel be renamed twice every 10 minutes. Try again in a bit.") from None

    async def transfer_room(self, channel: discord.VoiceChannel, room: VoiceRoom, member: discord.Member) -> None:
        if member.bot or member.id == room.owner_id:
            raise ModError("Pick someone else — a person who isn't already the owner.")
        if member not in channel.members:
            raise ModError(f"{member.display_name} needs to be in the room first.")
        await self._make_owner(channel, room, member)

    async def claim_room(self, channel: discord.VoiceChannel, room: VoiceRoom, member: discord.Member) -> None:
        if room.owner_id == member.id:
            raise ModError("You already own this room.")
        if any(person.id == room.owner_id for person in channel.members):
            raise ModError("The owner is still in the room.")
        await self._make_owner(channel, room, member)

    # ------------------------------------------------------------------ the control panel

    def panel_room(
        self, interaction: discord.Interaction, *, owner_only: bool = True
    ) -> tuple[discord.VoiceChannel, VoiceRoom]:
        """The room whose chat a panel button was pressed in. Raises ModError unless this person may use it."""
        room = self._rooms.get(interaction.channel_id or 0)
        channel = interaction.guild.get_channel(room.channel_id) if room else None
        if room is None or not isinstance(channel, discord.VoiceChannel):
            raise ModError("This voice room doesn't exist any more.")
        member = interaction.user
        if owner_only and room.owner_id != member.id and not member.guild_permissions.manage_channels:
            raise ModError(
                f"This room belongs to <@{room.owner_id}>. Only they (or staff) can use these controls. "
                "If they've left, join the room and press **Claim**."
            )
        return channel, room

    def panel_embed(self, channel: discord.VoiceChannel, room: VoiceRoom) -> discord.Embed:
        everyone = channel.overwrites_for(channel.guild.default_role)
        embed = discord.Embed(
            title="🎛️ Your voice room",
            description=(
                f"Owner: <@{room.owner_id}>\n"
                "Use the buttons to change this room. Only the owner (and staff) can. "
                "The room deletes itself when everyone has left."
            ),
            color=COLOR_INFO,
        )
        embed.add_field(name="Who can join", value="🔒 Invited people only" if everyone.connect is False else "🔓 Everyone")
        embed.add_field(name="Who can see it", value="🙈 Invited people only" if everyone.view_channel is False else "👁️ Everyone")
        embed.add_field(name="Size limit", value=str(channel.user_limit) if channel.user_limit else "No limit")
        return embed

    async def post_panel(self, channel: discord.VoiceChannel, room: VoiceRoom) -> discord.Message | None:
        """Post the control panel in the room's own chat. Quietly skipped if the bot may not write there."""
        try:
            return await channel.send(embed=self.panel_embed(channel, room), view=VoiceControlView(self.bot))
        except discord.HTTPException:
            log.info("Couldn't post the control panel in voice room %s (the /vc commands still work)", channel.id)
            return None

    async def refresh_panel(self, message: discord.Message | None, channel: discord.VoiceChannel, room: VoiceRoom) -> None:
        """Update the panel's status line after a change (best effort)."""
        if message is None:
            return
        try:
            await message.edit(embed=self.panel_embed(channel, room))
        except discord.HTTPException:
            log.info("Couldn't refresh the control panel in voice room %s", channel.id)

    async def panel_done(
        self, interaction: discord.Interaction, channel: discord.VoiceChannel, room: VoiceRoom, text: str
    ) -> None:
        await interaction.response.send_message(text, ephemeral=True)
        await self.refresh_panel(interaction.message, channel, room)

    # ------------------------------------------------------------------ /vc

    # No default_permissions on this group: every member needs /vc for their own room.
    # The admin-only subcommands (setup, disable) enforce Manage Server at runtime instead.
    vc = app_commands.Group(name="vc", description="Control your own temporary voice room", guild_only=True)

    @vc.command(name="lock", description="Stop new people from joining your voice room")
    async def vc_lock(self, interaction: discord.Interaction) -> None:
        channel, _ = self._room_for(interaction)
        await self.lock_room(channel, interaction.user)
        await interaction.response.send_message(
            f"🔒 {channel.mention} is locked. Only people you `/vc allow` can join.", ephemeral=True
        )

    @vc.command(name="unlock", description="Let everyone join your voice room again")
    async def vc_unlock(self, interaction: discord.Interaction) -> None:
        channel, _ = self._room_for(interaction)
        await self.unlock_room(channel, interaction.user)
        await interaction.response.send_message(f"🔓 {channel.mention} is open to everyone again.", ephemeral=True)

    @vc.command(name="allow", description="Let one member join your voice room, even when it's locked")
    @app_commands.describe(member="Who to let in")
    async def vc_allow(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel, _ = self._room_for(interaction)
        await self.allow_member(channel, interaction.user, member)
        await interaction.response.send_message(f"✅ {member.mention} can join {channel.mention}.", ephemeral=True)

    @vc.command(name="deny", description="Block one member from your voice room (and remove them if they're in it)")
    @app_commands.describe(member="Who to block")
    async def vc_deny(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel, room = self._room_for(interaction)
        removed = await self.block_member(channel, room, interaction.user, member)
        await interaction.response.send_message(
            f"⛔ {member.mention} can no longer join {channel.mention}" + (" and was removed." if removed else "."),
            ephemeral=True,
        )

    @vc.command(name="limit", description="Set how many people can be in your voice room (0 = no limit)")
    @app_commands.describe(people="Maximum number of people, 0 for no limit")
    async def vc_limit(self, interaction: discord.Interaction, people: app_commands.Range[int, 0, 99]) -> None:
        channel, _ = self._room_for(interaction)
        await self.set_limit(channel, interaction.user, people)
        await interaction.response.send_message(self.limit_text(channel, people), ephemeral=True)

    @vc.command(name="rename", description="Rename your voice room")
    @app_commands.describe(name="The new name")
    async def vc_rename(self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100]) -> None:
        channel, _ = self._room_for(interaction)
        name = name.strip()
        if not name:
            raise ModError("The name can't be empty.")
        await interaction.response.defer(ephemeral=True)
        await self.rename_room(channel, interaction.user, name)
        await interaction.followup.send(f"✏️ Renamed to {channel.mention}.", ephemeral=True)

    @vc.command(name="transfer", description="Give your voice room to someone who is in it")
    @app_commands.describe(member="The new owner (they must be in the room)")
    async def vc_transfer(self, interaction: discord.Interaction, member: discord.Member) -> None:
        channel, room = self._room_for(interaction)
        await self.transfer_room(channel, room, member)
        await interaction.response.send_message(f"👑 {member.mention} now owns {channel.mention}.", ephemeral=True)

    @vc.command(name="claim", description="Take over a voice room whose owner has left it")
    async def vc_claim(self, interaction: discord.Interaction) -> None:
        member = interaction.user
        voice = getattr(member, "voice", None)
        channel = voice.channel if voice else None
        room = self._rooms.get(channel.id) if channel else None
        if room is None or not isinstance(channel, discord.VoiceChannel):
            raise ModError("Join a temporary voice room first, then use this.")
        await self.claim_room(channel, room, member)
        await interaction.response.send_message(f"👑 You now own {channel.mention}.", ephemeral=True)

    @vc.command(name="panel", description="Post the control panel (buttons) in your voice room's chat")
    async def vc_panel(self, interaction: discord.Interaction) -> None:
        channel, room = self._room_for(interaction)
        await interaction.response.defer(ephemeral=True)
        message = await self.post_panel(channel, room)
        if message is None:
            raise ModError(f"I couldn't post in {channel.mention}. Give my role **Send Messages** there.")
        await interaction.followup.send(f"🎛️ Posted the control panel in {channel.mention}'s chat.", ephemeral=True)

    @vc.command(name="setup", description="Create the 'join to create' voice channel")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "move_members"))
    @app_commands.describe(category="Where to put it (a new category is made if you leave this empty)")
    async def vc_setup(
        self, interaction: discord.Interaction, category: discord.CategoryChannel | None = None
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        hub, created = await self.configure(interaction.guild, category)
        if created:
            text = f"✅ Created {hub.mention}. Anyone who joins it gets a voice room of their own."
        else:
            text = f"✅ Already set up: {hub.mention}."
        await interaction.followup.send(
            f"{text}\nEvery new room gets a control panel with buttons in its chat, so the owner can lock, hide, "
            "rename and limit it or let people in. The `/vc` commands do the same. Empty rooms delete themselves.",
            ephemeral=True,
        )

    @vc.command(name="disable", description="Stop creating new voice rooms")
    @guarded_sub("manage_guild", bot_perms=())
    async def vc_disable(self, interaction: discord.Interaction) -> None:
        if await self.bot.db.get_json(interaction.guild.id, VOICE_KEY) is None:
            raise ModError("Voice rooms aren't set up.")
        await self.bot.db.delete_json(interaction.guild.id, VOICE_KEY)
        await interaction.response.send_message(
            "✅ No new rooms will be created. Existing rooms delete themselves once empty; "
            "delete the 'create' channel yourself.",
            ephemeral=True,
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Voice(bot))
