from __future__ import annotations

import asyncio
import io
import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import ranks, welcome_card
from ..gate_engine import GATE_KEY, gate_active
from ..helpers import render_template
from ..utils import (
    COLOR_INFO,
    COLOR_SUCCESS,
    ModError,
    guarded_sub,
    require_postable,
    role_error,
)

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

WELCOME_CARD_KEY = "welcome_card"  # {"enabled": bool, "accent": "#rrggbb"}: the picture that goes with the welcome message
VERIFY_KEY = "verification"
VERIFY_BUTTON_ID = "modbot:verify"
DEFAULT_WELCOME = "Welcome to **{server}**, {user}! You're member #{count}. 🎉"
GOODBYE_KEY = "goodbye"  # {"channel_id": int, "message": str | None}
DEFAULT_GOODBYE = "👋 **{username}** left **{server}**. We're now {count} members."
GOODBYE_HELP = "{username}, {server}, {count} (members now), {user}"
GOODBYE_BURST, GOODBYE_WINDOW = 5, 30.0  # at most this many goodbyes in this many seconds, so a raid being cleared can't flood a channel
PLACEHOLDER_HELP = "{user} (mention), {username}, {server}, {count} (member number)"
DEFAULT_VERIFY_TITLE = "Verify to enter"
DEFAULT_VERIFY_TEXT = "Press the button below to confirm you've read the rules and get access."


class VerifyView(discord.ui.View):
    """The persistent 'Verify' button. Registered at startup so it keeps working after restarts."""

    def __init__(self, bot: "ModBot") -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Verify", emoji="✅", style=discord.ButtonStyle.success, custom_id=VERIFY_BUTTON_ID)
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message("This only works inside a server.", ephemeral=True)
            return

        config = await self.bot.db.get_json(guild.id, VERIFY_KEY)
        role = guild.get_role(config["role_id"]) if config else None
        if role is None:
            await interaction.response.send_message(
                "Verification isn't set up any more. Please ask a moderator for help.", ephemeral=True
            )
            return
        if role in member.roles:
            await interaction.response.send_message("You're already verified. ✅", ephemeral=True)
            return
        if await ranks.cannot_hand_out(guild, role):
            await interaction.response.send_message(
                "I can't give out that role right now (it's above my own role). Please tell a moderator.",
                ephemeral=True,
            )
            return

        try:
            await member.add_roles(role, reason="Verified with the verification button")
        except discord.HTTPException:
            await interaction.response.send_message(
                "Something went wrong giving you the role. Please tell a moderator.", ephemeral=True
            )
            return
        await interaction.response.send_message(f"✅ You're verified! You now have **{role.name}**.", ephemeral=True)


class Welcome(commands.Cog):
    """Welcome messages, an automatic role for new members, and a click-to-verify gate."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._goodbyes: dict[int, list[float]] = {}

    async def cog_load(self) -> None:
        self.bot.add_view(VerifyView(self.bot))

    # ------------------------------------------------------------------ events

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        # Give anti-raid a moment to remove raiders first, so they don't get a warm welcome.
        await asyncio.sleep(3)
        guild = member.guild
        if guild.get_member(member.id) is None:
            return

        settings = await self.bot.db.get_settings(guild.id)
        if settings["autorole_id"] and not member.pending:
            await self._give_autorole(member, settings["autorole_id"])
        await self._send_welcome(member, settings)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        try:
            await self.say_goodbye(member)
        except Exception:
            log.exception("Couldn't say goodbye in server %s", member.guild.id)

    async def say_goodbye(self, member: discord.Member) -> bool:
        guild = member.guild
        config = await self.bot.db.get_json(guild.id, GOODBYE_KEY) or {}
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            return False
        now = time.monotonic()
        recent = [stamp for stamp in self._goodbyes.get(guild.id, []) if now - stamp < GOODBYE_WINDOW]
        if len(recent) >= GOODBYE_BURST:
            self._goodbyes[guild.id] = recent
            return False
        self._goodbyes[guild.id] = [*recent, now]
        try:
            await channel.send(self.render_goodbye(config.get("message"), member), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Couldn't send the goodbye message in server %s", guild.id)
            return False
        return True

    @staticmethod
    def render_goodbye(template: str | None, member: discord.Member) -> str:
        return render_template(
            template or DEFAULT_GOODBYE,
            {
                "user": member.mention,
                "username": discord.utils.escape_markdown(member.display_name),
                "server": member.guild.name,
                "count": member.guild.member_count,
            },
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        # Members who have to accept the server rules first get the autorole once they've accepted.
        if before.pending and not after.pending and not after.bot:
            settings = await self.bot.db.get_settings(after.guild.id)
            if settings["autorole_id"]:
                await self._give_autorole(after, settings["autorole_id"])

    async def _give_autorole(self, member: discord.Member, role_id: int) -> None:
        role = member.guild.get_role(role_id)
        if role is None:
            return
        if await ranks.cannot_hand_out(member.guild, role):
            log.warning("Autorole %s in guild %s is above my role; can't assign it", role_id, member.guild.id)
            return
        try:
            await member.add_roles(role, reason="Autorole")
        except discord.HTTPException:
            log.warning("Couldn't give autorole %s to %s in guild %s", role_id, member.id, member.guild.id)

    @staticmethod
    def render(template: str | None, member: discord.Member) -> str:
        return render_template(
            template or DEFAULT_WELCOME,
            {
                "user": member.mention,
                "username": discord.utils.escape_markdown(member.display_name),
                "server": member.guild.name,
                "count": member.guild.member_count,
            },
        )

    async def card_settings(self, guild_id: int) -> dict:
        stored = await self.bot.db.get_json(guild_id, WELCOME_CARD_KEY) or {}
        return {"enabled": bool(stored.get("enabled")), "accent": str(stored.get("accent") or "")}

    async def card_file(self, member: discord.Member) -> discord.File | None:
        """The welcome picture for a member, or None (switched off, no Pillow, or anything going wrong: the message goes out without it)."""
        try:
            card = await self.card_settings(member.guild.id)
            if not card["enabled"]:
                return None
            avatar = None
            try:
                avatar = await member.display_avatar.replace(size=256, format="png").read()
            except (discord.HTTPException, ValueError):
                pass
            accent = welcome_card.parse_color(card["accent"]) or welcome_card.DEFAULT_ACCENT
            png = await asyncio.to_thread(welcome_card.render, member.display_name, member.guild.name, member.guild.member_count, avatar, accent)
            return discord.File(io.BytesIO(png), filename="welcome.png")
        except welcome_card.CardUnavailable:
            log.info("The welcome picture needs the Pillow library, so the welcome message goes out without it")
        except Exception:
            log.warning("Could not draw the welcome picture", exc_info=True)
        return None

    async def _send_welcome(self, member: discord.Member, settings: dict) -> None:
        channel_id = settings["welcome_channel_id"]
        channel = member.guild.get_channel(channel_id) if channel_id else None
        if channel is None:
            return
        picture = await self.card_file(member)
        try:
            await channel.send(
                self.render(settings["welcome_message"], member),
                allowed_mentions=discord.AllowedMentions(users=[member]),
                **({"file": picture} if picture else {}),
            )
        except discord.HTTPException:
            log.warning("Couldn't send the welcome message in guild %s", member.guild.id)

    # ------------------------------------------------------------------ /config welcome

    welcome = app_commands.Group(
        name="welcome",
        description="Welcome messages and the automatic role for new members",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @welcome.command(name="set", description="Greet new members in a channel")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        channel="Where to post the welcome message",
        message="You can use {user} {username} {server} {count}",
    )
    async def welcome_set(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message: app_commands.Range[str, 1, 1000] | None = None,
    ) -> None:
        require_postable(channel, embeds=False)
        fields: dict = {"welcome_channel_id": channel.id}
        if message is not None:
            fields["welcome_message"] = message
        await self.bot.db.update_settings(interaction.guild.id, **fields)
        await interaction.response.send_message(
            f"✅ New members will be welcomed in {channel.mention}. See how it looks with `/config welcome preview`.",
            ephemeral=True,
        )

    @welcome.command(name="preview", description="See the welcome message as it will look for you")
    @guarded_sub("manage_guild", bot_perms=())
    async def welcome_preview(self, interaction: discord.Interaction) -> None:
        settings = await self.bot.db.get_settings(interaction.guild.id)
        rendered = self.render(settings["welcome_message"], interaction.user)
        where = f"<#{settings['welcome_channel_id']}>" if settings["welcome_channel_id"] else "*no channel set yet*"
        embed = discord.Embed(title="Welcome message preview", description=rendered, color=COLOR_INFO)
        embed.set_footer(text="Placeholders: " + PLACEHOLDER_HELP)
        picture = await self.card_file(interaction.user) if isinstance(interaction.user, discord.Member) else None
        await interaction.response.send_message(f"Posts in {where}:", embed=embed, ephemeral=True, **({"file": picture} if picture else {}))

    @welcome.command(name="picture", description="Add a picture to the welcome message")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(enabled="Put the picture on or off", color="Colour of the picture as a hex code, like #5865F2")
    async def welcome_picture(self, interaction: discord.Interaction, enabled: bool, color: app_commands.Range[str, 3, 9] | None = None) -> None:
        card = await self.card_settings(interaction.guild.id)
        card["enabled"] = enabled
        if color is not None:
            if welcome_card.parse_color(color) is None:
                raise ModError("That doesn't look like a colour. Write it like #5865F2.")
            card["accent"] = color if color.startswith("#") else "#" + color
        await self.bot.db.set_json(interaction.guild.id, WELCOME_CARD_KEY, card)
        note = ""
        if enabled:
            try:
                welcome_card.render("Test", "Test", 1)
            except welcome_card.CardUnavailable:
                note = "\n⚠️ The picture library (Pillow) is not installed on this computer, so no picture is drawn yet. The welcome message still works."
        await interaction.response.send_message(f"✅ The welcome picture is **{'on' if enabled else 'off'}**. See it with `/config welcome preview`.{note}", ephemeral=True)

    @welcome.command(name="off", description="Stop welcoming new members")
    @guarded_sub("manage_guild", bot_perms=())
    async def welcome_off(self, interaction: discord.Interaction) -> None:
        await self.bot.db.update_settings(interaction.guild.id, welcome_channel_id=None)
        await interaction.response.send_message("✅ Welcome messages are off.", ephemeral=True)

    @welcome.command(name="goodbye", description="Post a message when somebody leaves")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="Where to post it", message="Your own words: {username} {server} {count} {user}")
    async def welcome_goodbye(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        message: app_commands.Range[str, 1, 1000] | None = None,
    ) -> None:
        require_postable(channel, embeds=False)
        config = dict(await self.bot.db.get_json(interaction.guild.id, GOODBYE_KEY) or {})
        config["channel_id"] = channel.id
        if message is not None:
            config["message"] = message
        await self.bot.db.set_json(interaction.guild.id, GOODBYE_KEY, config)
        sample = self.render_goodbye(config.get("message"), interaction.user)
        await interaction.response.send_message(
            f"✅ Goodbyes go to {channel.mention}. It will look like this:\n\n{sample}", ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @welcome.command(name="goodbye-off", description="Stop posting goodbye messages")
    @guarded_sub("manage_guild", bot_perms=())
    async def welcome_goodbye_off(self, interaction: discord.Interaction) -> None:
        await self.bot.db.delete_json(interaction.guild.id, GOODBYE_KEY)
        await interaction.response.send_message("✅ Goodbye messages are off.", ephemeral=True)

    @welcome.command(name="autorole", description="Give new members a role (empty = off)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(role="Role for new members (empty = off)")
    async def welcome_autorole(self, interaction: discord.Interaction, role: discord.Role | None = None) -> None:
        if role is not None:
            problem = role_error(interaction.guild, interaction.user, role)
            if problem:
                raise ModError(problem)
        await self.bot.db.update_settings(interaction.guild.id, autorole_id=role.id if role else None)
        text = f"✅ New members will get {role.mention}." if role else "✅ Autorole is off."
        await interaction.response.send_message(text, ephemeral=True)

    # ------------------------------------------------------------------ /config verification

    async def configure_verification(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        role: discord.Role,
        title: str = DEFAULT_VERIFY_TITLE,
        description: str = DEFAULT_VERIFY_TEXT,
        *,
        post: bool = True,
        message_id: int | None = None,
    ) -> discord.Message | None:
        """Remember which role the button gives and where it lives, and (unless `post` is False) post the button.

        `message_id` is the button message that is already there when `post` is False. The verification
        gate uses the channel and message to check that new members have a button to press.
        """
        previous = await self.bot.db.get_json(guild.id, VERIFY_KEY) or {}
        config: dict = {"role_id": role.id, "channel_id": channel.id}
        if not post:
            known = message_id or (previous.get("message_id") if previous.get("channel_id") == channel.id else None)
            if known:
                config["message_id"] = known
        await self.bot.db.set_json(guild.id, VERIFY_KEY, config)  # saved first, so a failed post still keeps the settings
        if not post:
            return None
        embed = discord.Embed(title=title, description=description, color=COLOR_SUCCESS)
        message = await channel.send(embed=embed, view=VerifyView(self.bot))
        config["message_id"] = message.id
        await self.bot.db.set_json(guild.id, VERIFY_KEY, config)
        return message

    async def _refuse_while_gate_is_on(
        self, guild: discord.Guild, role: discord.Role | None = None, channel: discord.TextChannel | None = None
    ) -> None:
        """Changing or removing the button while the gate is on would lock new members out of the server."""
        state = await self.bot.db.get_json(guild.id, GATE_KEY)
        if not gate_active(state):
            return
        if role is not None and channel is not None and role.id == state["role_id"] and channel.id == state["channel_id"]:
            return  # the same button for the same role: harmless (it just posts it again)
        raise ModError(
            "The verification gate is on, and new members rely on this button. "
            "Turn the gate off first with `/gate off`, then change the button."
        )

    verification = app_commands.Group(
        name="verification",
        description="A button new members press to get access",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @verification.command(name="setup", description="Post a Verify button that gives members a role")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    @app_commands.describe(
        channel="Where to post the button",
        role="The role members get when they press it",
        title="Heading of the message",
        description="Text of the message (rules, instructions…)",
    )
    async def verification_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        role: discord.Role,
        title: app_commands.Range[str, 1, 100] = DEFAULT_VERIFY_TITLE,
        description: app_commands.Range[str, 1, 1500] = DEFAULT_VERIFY_TEXT,
    ) -> None:
        problem = role_error(interaction.guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        require_postable(channel)
        await self._refuse_while_gate_is_on(interaction.guild, role, channel)

        await interaction.response.defer(ephemeral=True)
        await self.configure_verification(interaction.guild, channel, role, title, description)
        await interaction.followup.send(
            f"✅ Posted the verification button in {channel.mention}. Members who press it get {role.mention}.\n"
            "Tip: `/gate on` hides the rest of the server from anyone who hasn't pressed it.",
            ephemeral=True,
        )

    @verification.command(name="disable", description="Stop the verification button from giving out its role")
    @guarded_sub("manage_guild", bot_perms=())
    async def verification_disable(self, interaction: discord.Interaction) -> None:
        if await self.bot.db.get_json(interaction.guild.id, VERIFY_KEY) is None:
            raise ModError("Verification isn't set up.")
        await self._refuse_while_gate_is_on(interaction.guild)
        await self.bot.db.delete_json(interaction.guild.id, VERIFY_KEY)
        await interaction.response.send_message(
            "✅ The button no longer gives a role. You can delete the message it's on.", ephemeral=True
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Welcome(bot))
