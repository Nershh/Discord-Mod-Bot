from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import ranks
from ..freegames_engine import FREEGAMES_KEY
from ..gate_engine import GATE_KEY, gate_active
from ..helpers import parse_color
from ..utils import COLOR_INFO, ModError, guarded_sub, role_error, truncate
from ..zone import REASON, ROLES as ROLES_CHANNEL
from ..zone import ensure_category, ensure_channel, find_bot_message, pause, why

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

SELFROLES_KEY = "selfroles"
SELECT_ID = "modbot:selfroles"
PANEL_TITLE = "🎭 Pick your roles"
REJOIN_KEY = "rejoin_roles"  # {"on": bool}: do people who come back get their self-picked roles again? (on unless switched off)
MAX_ROLES = 25  # one select menu holds 25 options

# A role with any of these can't be handed out by the menu: someone with Manage Server could otherwise
# make themselves (or anybody) powerful through it.
RISKY_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_messages",
    "manage_webhooks",
    "manage_nicknames",
    "manage_expressions",
    "kick_members",
    "ban_members",
    "moderate_members",
    "mention_everyone",
    "view_audit_log",
)

# Made the first time the roles channel is set up (a "🎁 Free Games" role is added from the free-games feature).
DEFAULT_ROLES = (
    ("📢 Announcements", "📢", "Server news and updates", 0x3498DB),
    ("🎉 Giveaways", "🎉", "Get pinged when a giveaway starts", 0xE91E63),
    ("🎮 Gamers", "🎮", "Find people to play with", 0x2ECC71),
)


def risky_permissions(role: discord.Role) -> list[str]:
    return [name.replace("_", " ") for name in RISKY_PERMISSIONS if getattr(role.permissions, name, False)]


CUSTOM_EMOJI = re.compile(r"^<a?:\w{2,32}:\d{15,20}>$")


def _emoji(text: str | None) -> discord.PartialEmoji | None:
    """A real emoji, or None. (discord.py's PartialEmoji.from_str accepts any text, and Discord then refuses the
    whole menu, so the text is checked here first.)"""
    text = (text or "").strip()
    if not text:
        return None
    if CUSTOM_EMOJI.match(text):
        return discord.PartialEmoji.from_str(text)
    if len(text) > 16 or any(ch.isspace() for ch in text):
        return None
    if text.isascii():  # every normal emoji has non-ASCII characters in it
        return None
    if any(ch.isascii() and ch.isalnum() for ch in text) and "\u20e3" not in text:  # letters mixed in; only keycaps (1️⃣) may hold a digit
        return None
    return discord.PartialEmoji(name=text)


class RolesView(discord.ui.View):
    """The persistent role menu. Picking a role you don't have gives it; picking one you have removes it."""

    def __init__(self, cog: "SelfRoles", options: list[discord.SelectOption] | None = None) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        options = options or [discord.SelectOption(label="Roles", value="0")]
        self.select = discord.ui.Select(
            custom_id=SELECT_ID,
            placeholder="Pick roles to get or remove…",
            min_values=1,
            max_values=len(options),
            options=options,
        )
        self.select.callback = self.on_pick
        self.add_item(self.select)

    async def on_pick(self, interaction: discord.Interaction) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            await interaction.response.send_message("This only works inside a server.", ephemeral=True)
            return
        config = await self.cog.bot.db.get_json(guild.id, SELFROLES_KEY) or {}
        allowed = {entry["role_id"] for entry in config.get("roles", [])}
        protected = await ranks.protected_role_ids(self.cog.bot.db, guild.id)  # staff ranks, bypass, no-embeds
        add: list[discord.Role] = []
        remove: list[discord.Role] = []
        skipped: list[str] = []
        for value in self.select.values:
            if not value.isdigit() or int(value) not in allowed:
                continue
            role = guild.get_role(int(value))
            if role is None:
                continue
            if await ranks.cannot_hand_out(guild, role) or risky_permissions(role) or role.id in protected:
                skipped.append(role.name)
            elif role in member.roles:
                remove.append(role)
            else:
                add.append(role)
        try:
            if add:
                await member.add_roles(*add, reason="Role menu")
            if remove:
                await member.remove_roles(*remove, reason="Role menu")
        except discord.HTTPException:
            await interaction.response.send_message("Something went wrong changing your roles. Please tell a moderator.", ephemeral=True)
            return
        lines = [f"✅ Added {role.mention}" for role in add] + [f"➖ Removed {role.mention}" for role in remove]
        if skipped:
            lines.append(f"⚠️ I can't hand out: {', '.join(skipped)}. Please tell a moderator.")
        await interaction.response.send_message("\n".join(lines) or "Nothing changed.", ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("The role menu failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong. Please try again.", ephemeral=True)


class SelfRoles(commands.Cog):
    """A channel with a menu where members pick their own roles (pings, interests…)."""

    settle_seconds = 3.0

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(RolesView(self))

    # ------------------------------------------------------------------ roles for people who come back

    async def keeps_roles(self, guild_id: int) -> bool:
        return bool((await self.bot.db.get_json(guild_id, REJOIN_KEY) or {}).get("on", True))

    async def picked_role_ids(self, guild_id: int) -> set[int]:
        """The roles members choose for themselves here: the ones in the role menu and the ones sold in the shop."""
        config = await self.bot.db.get_json(guild_id, SELFROLES_KEY) or {}
        picked = {entry["role_id"] for entry in config.get("roles", [])}
        return picked | {item.role_id for item in await self.bot.db.shop_list(guild_id)}

    async def _may_give_back(self, guild: discord.Guild, role: discord.Role | None, protected: set[int]) -> bool:
        """Never anything that carries power, a staff rank, or that the bot can't hand out."""
        if role is None or role.is_default() or role.managed or role.id in protected or risky_permissions(role):
            return False
        return not await ranks.cannot_hand_out(guild, role)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        try:
            guild = member.guild
            if not await self.keeps_roles(guild.id):
                return
            picked = await self.picked_role_ids(guild.id)
            protected = await ranks.protected_role_ids(self.bot.db, guild.id)
            keep = [role.id for role in member.roles if role.id in picked and role.id not in protected and not risky_permissions(role)]
            if keep:  # nothing to keep leaves an earlier note alone (they may have left again before getting it back)
                await self.bot.db.rejoin_save(guild.id, member.id, keep, int(time.time()))
        except Exception:
            log.exception("Couldn't note the roles of %s, who left", member.id)

    async def give_back(self, member: discord.Member) -> list[discord.Role]:
        """Hand a returning member the roles they had picked. Waits while they still have rules or verification to pass."""
        guild = member.guild
        if member.bot or member.pending or not await self.keeps_roles(guild.id):
            return []
        saved = await self.bot.db.rejoin_get(guild.id, member.id)
        if not saved:
            return []
        gate = await self.bot.db.get_json(guild.id, GATE_KEY)
        if gate_active(gate) and member.get_role(gate.get("role_id") or 0) is None:
            return []  # they haven't pressed Verify yet: a role must not be a way round it
        picked = await self.picked_role_ids(guild.id)
        protected = await ranks.protected_role_ids(self.bot.db, guild.id)
        timed = {item.role_id for item in await self.bot.db.shop_list(guild.id) if item.hours}
        now = int(time.time())
        roles: list[discord.Role] = []
        for role_id in saved:
            role = guild.get_role(role_id)
            if role_id not in picked or role in member.roles or not await self._may_give_back(guild, role, protected):
                continue
            if role_id in timed:  # a shop role that was rented comes back only while the rent still runs
                until = await self.bot.db.timed_role_get(guild.id, member.id, role_id)
                if until is None or until <= now:
                    continue
            roles.append(role)
        if roles:
            try:
                await member.add_roles(*roles, reason="Welcome back: the roles they had picked")
            except discord.HTTPException:
                log.warning("Couldn't give %s their roles back in server %s", member.id, guild.id)
                return []
        await self.bot.db.rejoin_forget(guild.id, member.id)
        return roles

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        await asyncio.sleep(self.settle_seconds)  # let anti-raid remove raiders first
        if member.guild.get_member(member.id) is None:
            return
        try:
            await self.give_back(member.guild.get_member(member.id))
        except Exception:
            log.exception("Couldn't give %s their roles back", member.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        accepted_rules = before.pending and not after.pending
        got_a_role = len(after.roles) > len(before.roles)
        if after.bot or not (accepted_rules or got_a_role):
            return
        if got_a_role and not accepted_rules:  # only the verification role matters here
            gate = await self.bot.db.get_json(after.guild.id, GATE_KEY)
            if not gate_active(gate):
                return
            role_id = gate.get("role_id") or 0
            if before.get_role(role_id) is not None or after.get_role(role_id) is None:
                return
        try:
            await self.give_back(after)
        except Exception:
            log.exception("Couldn't give %s their roles back", after.id)

    # ------------------------------------------------------------------ the panel

    @staticmethod
    def _options(guild: discord.Guild, config: dict) -> list[discord.SelectOption]:
        options = []
        for entry in config.get("roles", []):
            role = guild.get_role(entry["role_id"])
            if role is None:
                continue
            options.append(
                discord.SelectOption(
                    label=truncate(entry.get("label") or role.name, 100),
                    value=str(role.id),
                    description=truncate(entry["description"], 100) if entry.get("description") else None,
                    emoji=_emoji(entry.get("emoji")),
                )
            )
        return options

    @staticmethod
    def _panel_embed(guild: discord.Guild, config: dict) -> discord.Embed:
        lines = []
        for entry in config.get("roles", []):
            role = guild.get_role(entry["role_id"])
            if role is None:
                continue
            extra = f" — {entry['description']}" if entry.get("description") else ""
            lines.append(f"{entry.get('emoji') or '▫️'} {role.mention}{extra}")
        embed = discord.Embed(
            title=PANEL_TITLE,
            description="Choose from the menu below. Pick a role you don't have to **get** it, pick one you have to **remove** it.\n\n"
            + ("\n".join(lines) or "*No roles yet.*"),
            color=COLOR_INFO,
        )
        return embed

    async def refresh_panel(self, guild: discord.Guild) -> bool:
        """Re-draw the menu message after the role list changed. Returns False if there is no panel to update."""
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        if not config:
            return False
        channel = guild.get_channel(config.get("channel_id") or 0)
        if not isinstance(channel, discord.TextChannel):
            return False
        options = self._options(guild, config)
        embed = self._panel_embed(guild, config)
        view = RolesView(self, options) if options else None
        message = None
        if config.get("message_id"):
            try:
                message = await channel.fetch_message(config["message_id"])
            except discord.NotFound:
                message = None
        if message is None:
            # Not remembered (say the database was lost): take over the menu the bot posted here earlier, not a second one.
            message = await find_bot_message(channel, self.bot.user.id, titles=(PANEL_TITLE,))
            if message is not None:
                config["message_id"] = message.id
                await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        if message is not None:
            await message.edit(embed=embed, view=view)
        else:
            message = await channel.send(embed=embed, view=view)
            config["message_id"] = message.id
            await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        return True

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def configure(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel | None = None,
        category: discord.CategoryChannel | None = None,
        extra_role: discord.Role | None = None,
    ):
        """Create (or reuse) the roles channel, add the starter roles once, and post the menu.

        Returns (channel, created, problems). `extra_role` is added to the menu too (the Free Games role).
        """
        config = dict(await self.bot.db.get_json(guild.id, SELFROLES_KEY) or {})
        config.setdefault("roles", [])
        problems: list[str] = []
        created = False
        if channel is None:
            if category is None:
                category, _ = await ensure_category(self.bot, guild)
            channel, created, problems = await ensure_channel(
                guild, ROLES_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
        config["channel_id"] = channel.id

        if not config.get("defaults_added"):
            if extra_role is not None:
                self._add_entry(config, extra_role, "Free Games", "🎁", "Get pinged when a game becomes free")
            for name, emoji, description, color in DEFAULT_ROLES:
                role = discord.utils.get(guild.roles, name=name)
                if role is None:
                    try:
                        role = await guild.create_role(
                            name=name, colour=discord.Colour(color), permissions=discord.Permissions.none(), reason=REASON
                        )
                    except discord.HTTPException as error:
                        problems.append(f"Couldn't create the {name} role: {why(error)}")
                        continue
                    await pause()
                self._add_entry(config, role, name.split(" ", 1)[-1], emoji, description)
            config["defaults_added"] = True
        await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        try:
            await self.refresh_panel(guild)
        except discord.HTTPException as error:
            problems.append(f"Couldn't post the role menu in {channel.mention}: {why(error)}")
        return channel, created, problems

    # ------------------------------------------------------------------ used by other features (the live alerts)

    async def add_to_menu(
        self, guild: discord.Guild, role: discord.Role, label: str, emoji: str | None, description: str | None
    ) -> list[str]:
        """Put `role` in the role menu, making the menu first if the server has none. Returns problems to tell the admin."""
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        problems: list[str] = []
        if not config or not config.get("channel_id"):
            _, _, problems = await self.configure(guild)
            config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        if not config:
            return problems + ["I couldn't set up the role menu, so the role isn't in it."]
        config.setdefault("roles", [])
        if not any(entry["role_id"] == role.id for entry in config["roles"]):
            if not self._add_entry(config, role, label, emoji, description):
                return problems + [f"The role menu is full ({MAX_ROLES} roles), so {role.name} isn't in it."]
            await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        try:
            await self.refresh_panel(guild)
        except discord.HTTPException as error:
            problems.append(f"Couldn't update the role menu: {why(error)}")
        return problems

    async def remove_from_menu(self, guild: discord.Guild, role_id: int) -> None:
        """Take a role out of the menu (nothing happens if it isn't there or there is no menu)."""
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        if not config or all(entry["role_id"] != role_id for entry in config.get("roles", [])):
            return
        config["roles"] = [entry for entry in config["roles"] if entry["role_id"] != role_id]
        await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        try:
            await self.refresh_panel(guild)
        except discord.HTTPException as error:
            log.info("Couldn't update the role menu after removing a role: %s", error)

    async def add_role(
        self,
        guild: discord.Guild,
        actor: discord.abc.Snowflake,
        role: discord.Role,
        label: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
    ) -> str | None:
        """Put `role` in the menu after the safety checks (used by /config selfroles add and by the website).

        Raises ModError when the role isn't allowed. Returns a warning when Discord wouldn't accept the new menu
        (the menu is then left as it was), otherwise None."""
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        if not config:
            raise ModError("The role menu isn't set up yet. Run `/config selfroles setup` first.")
        problem = role_error(guild, actor, role)
        if problem:
            raise ModError(problem)
        if role.id in await ranks.protected_role_ids(self.bot.db, guild.id):
            raise ModError(f"{role.mention} is one of the staff or restriction roles, so members can't pick it themselves.")
        risky = risky_permissions(role)
        if risky:
            raise ModError(f"{role.mention} has powerful permissions ({', '.join(risky[:4])}), so I won't let members pick it themselves.")
        emoji = emoji.strip() if emoji else None
        if emoji and _emoji(emoji) is None:
            raise ModError("I don't understand that emoji. Use a normal emoji like 🎮.")
        if len(config["roles"]) >= MAX_ROLES and all(e["role_id"] != role.id for e in config["roles"]):
            raise ModError(f"The menu is full ({MAX_ROLES} roles is Discord's limit).")
        previous = copy.deepcopy(config)
        config["roles"] = [e for e in config["roles"] if e["role_id"] != role.id]
        self._add_entry(config, role, (label or "").strip() or role.name, emoji, (description or "").strip() or None)
        await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        try:
            await self.refresh_panel(guild)
        except discord.HTTPException as error:
            await self.bot.db.set_json(guild.id, SELFROLES_KEY, previous)  # don't keep an entry that breaks the menu
            return f"Discord wouldn't accept that change ({why(error)}), so the menu was left as it was."
        return None

    async def remove_role(self, guild: discord.Guild, role_id: int) -> None:
        """Take a role out of the menu and redraw it (used by /config selfroles remove and the website). Raises ModError if it isn't there."""
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        if not config or all(e["role_id"] != role_id for e in config["roles"]):
            raise ModError("That role isn't in the menu.")
        config["roles"] = [e for e in config["roles"] if e["role_id"] != role_id]
        await self.bot.db.set_json(guild.id, SELFROLES_KEY, config)
        await self.refresh_panel(guild)

    @staticmethod
    def _add_entry(config: dict, role: discord.Role, label: str, emoji: str | None, description: str | None) -> bool:
        if any(entry["role_id"] == role.id for entry in config["roles"]) or len(config["roles"]) >= MAX_ROLES:
            return False
        config["roles"].append({"role_id": role.id, "label": label, "emoji": emoji, "description": description})
        return True

    # ------------------------------------------------------------------ /config selfroles (staff)

    selfroles = app_commands.Group(
        name="selfroles",
        description="The channel where members pick their own roles",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @selfroles.command(name="setup", description="Create the roles channel with a menu members can pick from")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(channel="Use this channel instead of creating a new one")
    async def selfroles_setup(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        free_games = await self.bot.db.get_json(interaction.guild.id, FREEGAMES_KEY) or {}
        extra = interaction.guild.get_role(free_games.get("role_id") or 0)
        channel, created, problems = await self.configure(interaction.guild, channel, extra_role=extra)
        lines = [f"✅ The role menu is in {channel.mention}" + (" (I created it)." if created else ".")]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @selfroles.command(name="rejoin", description="Give people who come back the roles they had picked")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(enabled="Give self-picked and shop roles back? (never staff roles)")
    async def selfroles_rejoin(self, interaction: discord.Interaction, enabled: bool) -> None:
        await self.bot.db.set_json(interaction.guild.id, REJOIN_KEY, {"on": enabled})
        text = ("✅ People who leave and come back get their menu and shop roles again. Staff roles are never given back this way."
                if enabled else "✅ Returning members start without their old roles.")
        await interaction.response.send_message(text, ephemeral=True)

    @selfroles.command(name="create", description="Make a brand-new role and put it in the role menu")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    @app_commands.describe(
        name="What the role is called",
        color="A name like blue, or a code like #ff8800",
        emoji="An emoji to show next to it in the menu",
        description="A few words about the role, shown in the menu",
        separate="Show members who have it in their own group in the member list",
    )
    async def selfroles_create(
        self,
        interaction: discord.Interaction,
        name: app_commands.Range[str, 1, 100],
        color: app_commands.Range[str, 1, 20] | None = None,
        emoji: app_commands.Range[str, 1, 40] | None = None,
        description: app_commands.Range[str, 1, 80] | None = None,
        separate: bool = False,
    ) -> None:
        guild = interaction.guild
        name = " ".join(name.split())
        if not name:
            raise ModError("Give the role a name.")
        if any(role.name.casefold() == name.casefold() for role in guild.roles):
            raise ModError(
                f"A role called **{name}** already exists. Put it in the menu with `/config selfroles add`, or pick another name."
            )
        value = parse_color(color) if color else None
        if color and value is None:
            raise ModError("I don't know that colour. Use a name like `blue`, `pink` or `gold`, or a hex code like `#ff8800`.")
        if emoji and _emoji(emoji) is None:
            raise ModError("I don't understand that emoji. Use a normal emoji like 🎮.")
        if len(guild.roles) >= 245:
            raise ModError("The server is close to Discord's limit of 250 roles, so I can't make another one.")
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY) or {}
        if len(config.get("roles", [])) >= MAX_ROLES:
            raise ModError(f"The menu is full ({MAX_ROLES} roles is Discord's limit). Remove one with `/config selfroles remove` first.")
        await interaction.response.defer(ephemeral=True)
        try:
            role = await guild.create_role(
                name=name,
                colour=discord.Colour(value or 0),  # (0 is Discord's "no colour")
                permissions=discord.Permissions.none(),
                hoist=separate,
                reason=f"Custom role made by {interaction.user} with /config selfroles create",
            )
        except discord.HTTPException as error:
            await interaction.followup.send(f"❌ I couldn't create the role: {why(error)}", ephemeral=True)
            return
        problems = await self.add_to_menu(guild, role, truncate(name, 60), emoji.strip() if emoji else None, description)
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY) or {}
        channel = guild.get_channel(config.get("channel_id") or 0)
        where = f"the role menu in {channel.mention}" if channel is not None else "the role menu"
        lines = [f"✅ Created {role.mention} and put it in {where}. Members pick it from the menu."]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @selfroles.command(name="add", description="Add a role to the menu")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        role="The role members can pick",
        label="Short name shown in the menu (the role's name if empty)",
        emoji="An emoji to show next to it",
        description="A few words about the role",
    )
    async def selfroles_add(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
        label: app_commands.Range[str, 1, 60] | None = None,
        emoji: app_commands.Range[str, 1, 40] | None = None,
        description: app_commands.Range[str, 1, 80] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        warning = await self.add_role(interaction.guild, interaction.user, role, label, emoji, description)
        if warning:
            await interaction.followup.send(f"⚠️ {warning}", ephemeral=True)
            return
        await interaction.followup.send(f"✅ {role.mention} is in the role menu.", ephemeral=True)

    @selfroles.command(name="remove", description="Take a role out of the menu")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(role="The role to remove from the menu")
    async def selfroles_remove(self, interaction: discord.Interaction, role: discord.Role) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.remove_role(interaction.guild, role.id)
        await interaction.followup.send(f"✅ {role.mention} is no longer in the menu. (Members keep the role.)", ephemeral=True)

    @selfroles.command(name="list", description="Show the roles in the menu")
    @guarded_sub("manage_guild", bot_perms=())
    async def selfroles_list(self, interaction: discord.Interaction) -> None:
        config = await self.bot.db.get_json(interaction.guild.id, SELFROLES_KEY)
        if not config:
            raise ModError("The role menu isn't set up yet. Run `/config selfroles setup` first.")
        await interaction.response.send_message(embed=self._panel_embed(interaction.guild, config), ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(SelfRoles(bot))
