from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..ui import ask_confirmation
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, ModError, guarded_sub, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

NETBAN_KEY = "netban"
MODES = (("off", "Off: do nothing when someone on the list joins"),
         ("alert", "Alert: tell the staff when someone on the list joins"),
         ("ban", "Ban: ban them as soon as they join"))
DEFAULT = {"mode": "off", "share": False, "channel_id": 0}
IMPORT_LIMIT = 2000


def merge(stored: dict | None) -> dict:
    config = dict(DEFAULT)
    if isinstance(stored, dict):
        config.update({k: v for k, v in stored.items() if k in DEFAULT})
    if config["mode"] not in {m for m, _ in MODES}:
        config["mode"] = "off"
    config["share"] = bool(config["share"])
    config["channel_id"] = int(config["channel_id"] or 0)
    return config


def describe_mode(config: dict) -> str:
    return {"off": "off", "alert": "alert the staff", "ban": "ban them"}[config["mode"]]


class NetBan(commands.Cog):
    """A ban list shared between the servers this bot is in. Both halves are opt-in: a server chooses whether its bans go on the list
    (share) and what happens when somebody on the list joins (off, alert or ban)."""

    netban = app_commands.Group(
        name="netban",
        description="The ban list shared between servers",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int) -> dict:
        return merge(await self.bot.db.get_json(guild_id, NETBAN_KEY))

    async def save_config(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_json(guild_id, NETBAN_KEY, merge(config))

    async def _alert_channel(self, guild: discord.Guild, config: dict) -> discord.abc.Messageable | None:
        channel_id = config["channel_id"] or (await self.bot.db.get_settings(guild.id))["modlog_channel_id"]
        return guild.get_channel(channel_id) if channel_id else None

    # ------------------------------------------------------------------ the events

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.abc.User) -> None:
        if getattr(user, "bot", False):
            return
        if self.bot.take_quiet_ban(guild.id, user.id):
            return  # a temporary ban or a softban: not something to warn other servers about
        config = await self.config(guild.id)
        if not config["share"]:
            return
        reason = ""
        try:
            entry = await guild.fetch_ban(user)
            reason = entry.reason or ""
        except discord.HTTPException:
            pass
        reason = reason.split("]", 1)[-1].strip() if reason.startswith("[") else reason  # drop the "[Moderator (id)]" prefix the bot writes
        if await self.bot.db.netban_add(user.id, reason or "Banned in another server", guild.id, 0):
            log.info("Added %s to the shared ban list (banned in %s)", user.id, guild.id)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.abc.User) -> None:
        entry = await self.bot.db.netban_get(user.id)
        if entry is not None and entry.source_guild_id == guild.id:
            await self.bot.db.netban_remove(user.id)  # the server that put them on the list changed its mind

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        config = await self.config(member.guild.id)
        if config["mode"] == "off":
            return
        entry = await self.bot.db.netban_get(member.id)
        if entry is None or entry.source_guild_id == member.guild.id:
            return
        source = self.bot.get_guild(entry.source_guild_id)
        embed = discord.Embed(title="Someone on the shared ban list joined", color=COLOR_DANGER)
        embed.add_field(name="Member", value=f"{member.mention} ({member.id})", inline=False)
        embed.add_field(name="Banned", value=f"in **{source.name if source else 'another server'}** {ts(entry.created_at, 'R')}", inline=False)
        embed.add_field(name="Reason there", value=truncate(entry.reason or "No reason given", 1000), inline=False)
        if config["mode"] == "ban":
            try:
                await self.bot.actions.ban(member.guild, member, member.guild.me, truncate(f"Shared ban list: {entry.reason or 'banned in another server'}", 400))
                embed.set_footer(text="They were banned automatically.")
            except discord.HTTPException:
                embed.set_footer(text="I tried to ban them but could not (check my role and permissions). Please look at this.")
        else:
            embed.set_footer(text="Nothing was done. Use /ban if you want them gone.")
        channel = await self._alert_channel(member.guild, config)
        if channel is not None:
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                log.warning("Could not post the shared-ban alert in guild %s", member.guild.id)

    # ------------------------------------------------------------------ commands

    @netban.command(name="status", description="Show how this server uses the shared ban list")
    @guarded_sub("manage_guild", bot_perms=())
    async def status(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        embed = discord.Embed(title="Shared ban list", color=COLOR_INFO)
        embed.add_field(name="When someone on the list joins", value=describe_mode(config).capitalize())
        embed.add_field(name="Share this server's bans", value="Yes" if config["share"] else "No")
        embed.add_field(name="Alerts go to", value=f"<#{config['channel_id']}>" if config["channel_id"] else "The mod-log channel")
        embed.add_field(name="People on the list", value=str(await self.bot.db.netban_count()))
        embed.set_footer(text="Change it with /config netban setup")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @netban.command(name="setup", description="Choose what happens when someone on the shared list joins, and whether to share your bans")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(mode="What to do when someone on the list joins", share="Put this server's new bans on the list for the others",
                           channel="Where the alerts go (the mod-log channel if left out)")
    @app_commands.choices(mode=[app_commands.Choice(name=label, value=value) for value, label in MODES])
    async def setup(self, interaction: discord.Interaction, mode: str | None = None, share: bool | None = None,
                    channel: discord.TextChannel | None = None) -> None:
        config = await self.config(interaction.guild.id)
        changes = []
        if mode is not None:
            config["mode"] = mode
            changes.append(f"when someone on the list joins: **{describe_mode(config)}**")
        if share is not None:
            config["share"] = share
            changes.append(f"sharing this server's bans: **{'on' if share else 'off'}**")
        if channel is not None:
            permissions = channel.permissions_for(interaction.guild.me)
            if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
                raise ModError(f"I can't post embeds in {channel.mention}. Give me View Channel, Send Messages and Embed Links there.")
            config["channel_id"] = channel.id
            changes.append(f"alerts go to {channel.mention}")
        if not changes:
            raise ModError("Choose at least one thing to change (mode, share or channel). /config netban status shows the current settings.")
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("✅ " + "; ".join(changes), ephemeral=True)

    @netban.command(name="add", description="Put someone on the shared ban list by hand")
    @guarded_sub("ban_members", bot_perms=())
    @app_commands.describe(user="The person", reason="Why (the other servers see this)")
    async def add(self, interaction: discord.Interaction, user: discord.User, reason: app_commands.Range[str, 3, 300]) -> None:
        if user.bot or user.id == interaction.user.id or user.id == self.bot.user.id:
            raise ModError("That person can't be put on the list.")
        added = await self.bot.db.netban_add(user.id, reason, interaction.guild.id, interaction.user.id)
        await interaction.response.send_message(f"✅ {user.mention} is on the shared ban list." if added else f"{user.mention} was on the list already.", ephemeral=True)

    @netban.command(name="remove", description="Take someone off the shared ban list (only if your server put them there)")
    @guarded_sub("ban_members", bot_perms=())
    @app_commands.describe(user="The person to take off the list")
    async def remove(self, interaction: discord.Interaction, user: discord.User) -> None:
        entry = await self.bot.db.netban_get(user.id)
        if entry is None:
            raise ModError("That person is not on the list.")
        if entry.source_guild_id != interaction.guild.id and not await self.bot.is_owner(interaction.user):
            raise ModError("Only the server that put them on the list (or the bot's owner) can take them off.")
        await self.bot.db.netban_remove(user.id)
        await interaction.response.send_message(f"✅ {user.mention} is off the shared ban list.", ephemeral=True)

    @netban.command(name="check", description="See whether someone is on the shared ban list")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(user="The person to look up")
    async def check(self, interaction: discord.Interaction, user: discord.User) -> None:
        entry = await self.bot.db.netban_get(user.id)
        if entry is None:
            await interaction.response.send_message(f"{user.mention} is not on the shared ban list.", ephemeral=True)
            return
        source = self.bot.get_guild(entry.source_guild_id)
        embed = discord.Embed(title="On the shared ban list", color=COLOR_DANGER)
        embed.add_field(name="Person", value=f"{user.mention} ({user.id})", inline=False)
        embed.add_field(name="Banned in", value=source.name if source else "another server")
        embed.add_field(name="When", value=ts(entry.created_at, "R"))
        embed.add_field(name="Reason", value=truncate(entry.reason or "No reason given", 1000), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @netban.command(name="list", description="Show the newest people on the shared ban list")
    @guarded_sub("manage_guild", bot_perms=())
    async def list_(self, interaction: discord.Interaction) -> None:
        entries = await self.bot.db.netban_list(15)
        if not entries:
            await interaction.response.send_message("The shared ban list is empty.", ephemeral=True)
            return
        lines = [f"<@{e.user_id}> · {ts(e.created_at, 'd')} · {truncate(e.reason or 'no reason', 60)}" for e in entries]
        embed = discord.Embed(title=f"Shared ban list ({await self.bot.db.netban_count()} in all)", description="\n".join(lines), color=COLOR_NEUTRAL)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @netban.command(name="import", description="Put everyone this server has banned on the shared ban list")
    @guarded_sub("ban_members", bot_perms=("ban_members",))
    async def import_(self, interaction: discord.Interaction) -> None:
        confirmed = await ask_confirmation(
            interaction, f"This puts up to {IMPORT_LIMIT} of this server's current bans on the list that your other servers can see. Go on?")
        if not confirmed:
            return
        added = seen = 0
        async for entry in interaction.guild.bans(limit=IMPORT_LIMIT):
            seen += 1
            if entry.user.bot:
                continue
            if await self.bot.db.netban_add(entry.user.id, truncate((entry.reason or "").split("]", 1)[-1].strip() or "Banned in another server", 300),
                                           interaction.guild.id, interaction.user.id):
                added += 1
        await interaction.followup.send(f"✅ Looked at {seen} bans: {added} are new on the list.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(NetBan(bot))
