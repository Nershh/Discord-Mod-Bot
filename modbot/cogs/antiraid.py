from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..ui import ask_confirmation
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_SUCCESS, ModError, guarded_sub, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

CONFIG_KEY = "antiraid"
RAID_KEY = "raid_until"
LOCKDOWN_KEY = "lockdown"

DEFAULTS: dict[str, Any] = {
    "enabled": False,  # automatic raid detection
    "join_threshold": 8,  # this many joins...
    "join_interval": 10,  # ...within this many seconds triggers raid mode
    "action": "kick",  # what happens to joiners during raid mode: kick or ban
    "duration_minutes": 15,  # how long raid mode lasts once triggered
    "min_account_age_days": 0,  # reject accounts younger than this (0 = off)
}


class AntiRaid(commands.Cog):
    """Raid detection, raid mode, minimum account age and full-server lockdown."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._joins: dict[int, deque[tuple[float, int]]] = defaultdict(deque)
        self._raid_until: dict[int, float] = {}

    async def cog_load(self) -> None:
        self.raid_watchdog.start()

    async def cog_unload(self) -> None:
        self.raid_watchdog.cancel()

    # ------------------------------------------------------------------ helpers

    async def _config(self, guild_id: int) -> dict[str, Any]:
        stored = await self.bot.db.get_json(guild_id, CONFIG_KEY, {})
        return {**DEFAULTS, **stored}

    def _in_raid_mode(self, guild_id: int) -> bool:
        return self._raid_until.get(guild_id, 0) > time.time()

    async def _start_raid_mode(self, guild: discord.Guild, minutes: int) -> float:
        until = time.time() + minutes * 60
        self._raid_until[guild.id] = until
        await self.bot.db.set_json(guild.id, RAID_KEY, until)
        return until

    async def _end_raid_mode(self, guild_id: int) -> None:
        self._raid_until.pop(guild_id, None)
        await self.bot.db.delete_json(guild_id, RAID_KEY)

    async def _turn_away(self, member: discord.Member, config: dict[str, Any], reason: str) -> None:
        """Remove a joiner during raid mode. No per-user mod-log spam; callers send one summary."""
        me = member.guild.me
        try:
            if config["action"] == "ban":
                await self.bot.actions.ban(member.guild, member, me, reason, modlog=False)
            else:
                await self.bot.actions.kick(member.guild, member, me, reason, modlog=False)
        except discord.HTTPException:
            log.warning("Anti-raid couldn't remove %s from guild %s", member.id, member.guild.id)

    # ------------------------------------------------------------------ events

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        guild = member.guild
        config = await self._config(guild.id)
        now = time.time()

        minimum_age = config["min_account_age_days"]
        if minimum_age:
            age_days = (discord.utils.utcnow() - member.created_at).days
            if age_days < minimum_age:
                await self._turn_away(
                    member, config, f"Anti-raid: account is {age_days} day(s) old (minimum {minimum_age})"
                )
                return

        if self._in_raid_mode(guild.id):
            await self._turn_away(member, config, "Anti-raid: server is in raid mode")
            return

        if not config["enabled"]:
            return

        window = self._joins[guild.id]
        window.append((now, member.id))
        while window and now - window[0][0] > config["join_interval"]:
            window.popleft()

        if len(window) >= config["join_threshold"]:
            joiners = [user_id for _, user_id in window]
            window.clear()
            await self._trigger_raid(guild, config, joiners)

    async def _trigger_raid(self, guild: discord.Guild, config: dict[str, Any], joiner_ids: list[int]) -> None:
        until = await self._start_raid_mode(guild, config["duration_minutes"])
        removed = 0
        for user_id in joiner_ids:
            member = guild.get_member(user_id)
            if member is not None:
                await self._turn_away(member, config, "Anti-raid: join flood detected")
                removed += 1

        embed = discord.Embed(
            title="🚨 Raid detected — raid mode ON",
            description=(
                f"**{len(joiner_ids)}** accounts joined within {config['join_interval']}s.\n"
                f"Removed **{removed}** ({config['action']}). New joiners will be removed until {ts(until, 'R')}.\n"
                "Use `/raid disable` to end it early, or `/lockdown start` to freeze every channel."
            ),
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        await self.bot.actions.send_modlog(guild, embed)

    @tasks.loop(seconds=30)
    async def raid_watchdog(self) -> None:
        now = time.time()
        for guild_id, until in list(self._raid_until.items()):
            if until <= now:
                await self._end_raid_mode(guild_id)
                guild = self.bot.get_guild(guild_id)
                if guild:
                    embed = discord.Embed(
                        title="✅ Raid mode ended",
                        description="The raid-mode timer expired. New members can join normally again.",
                        color=COLOR_SUCCESS,
                        timestamp=discord.utils.utcnow(),
                    )
                    await self.bot.actions.send_modlog(guild, embed)

    @raid_watchdog.before_loop
    async def _before_watchdog(self) -> None:
        await self.bot.wait_until_ready()
        # Restore raid mode that was active before a restart.
        for guild_id in await self.bot.db.guilds_with_key(RAID_KEY):
            until = await self.bot.db.get_json(guild_id, RAID_KEY)
            if until:
                self._raid_until[guild_id] = float(until)

    # ------------------------------------------------------------------ /raid

    raid = app_commands.Group(
        name="raid",
        description="Raid protection",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @raid.command(name="status", description="Show raid protection settings and whether raid mode is active")
    @guarded_sub("manage_guild", bot_perms=())
    async def raid_status(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        config = await self._config(guild.id)
        active = self._in_raid_mode(guild.id)
        embed = discord.Embed(
            title="Raid protection",
            color=COLOR_DANGER if active else COLOR_INFO,
            description=(
                f"🚨 **Raid mode is ACTIVE** until {ts(self._raid_until[guild.id], 'R')}" if active else "Raid mode is not active."
            ),
        )
        embed.add_field(
            name="Auto-detection",
            value=(
                f"{'✅ on' if config['enabled'] else '❌ off'}\n"
                f"{config['join_threshold']} joins in {config['join_interval']}s"
            ),
        )
        embed.add_field(name="Joiners get", value=f"`{config['action']}`\nfor {config['duration_minutes']} min")
        age = config["min_account_age_days"]
        embed.add_field(name="Minimum account age", value=f"{age} day(s)" if age else "off")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @raid.command(name="enable", description="Manually turn raid mode on (new joiners are removed)")
    @guarded_sub("manage_guild", bot_perms=("kick_members", "ban_members"))
    @app_commands.describe(minutes="How long it lasts (default: your configured duration)")
    async def raid_enable(self, interaction: discord.Interaction, minutes: app_commands.Range[int, 1, 1440] | None = None) -> None:
        config = await self._config(interaction.guild.id)
        until = await self._start_raid_mode(interaction.guild, minutes or config["duration_minutes"])
        await interaction.response.send_message(
            f"🚨 Raid mode **ON** until {ts(until, 'R')}. New members will be {config['action']}ed on join.",
        )

    @raid.command(name="disable", description="Turn raid mode off")
    @guarded_sub("manage_guild", bot_perms=())
    async def raid_disable(self, interaction: discord.Interaction) -> None:
        if not self._in_raid_mode(interaction.guild.id):
            raise ModError("Raid mode isn't active.")
        await self._end_raid_mode(interaction.guild.id)
        await interaction.response.send_message("✅ Raid mode is **off**.")

    @raid.command(name="config", description="Change raid protection settings (leave options blank to keep them)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        auto_detect="Automatically enter raid mode on a join flood",
        joins="Number of joins that counts as a flood",
        seconds="…within this many seconds",
        action="What to do with joiners while raid mode is on",
        duration_minutes="How long raid mode lasts once triggered",
        min_account_age_days="Remove accounts younger than this many days on join (0 = off)",
    )
    @app_commands.choices(
        action=[app_commands.Choice(name="Kick", value="kick"), app_commands.Choice(name="Ban", value="ban")]
    )
    async def raid_config(
        self,
        interaction: discord.Interaction,
        auto_detect: bool | None = None,
        joins: int | None = None,
        seconds: int | None = None,
        action: str | None = None,
        duration_minutes: int | None = None,
        min_account_age_days: int | None = None,
    ) -> None:
        config = await self._config(interaction.guild.id)

        def bounded(name: str, value: int | None, low: int, high: int, key: str) -> None:
            if value is None:
                return
            if not low <= value <= high:
                raise ModError(f"`{name}` must be between {low} and {high}.")
            config[key] = value

        bounded("joins", joins, 2, 100, "join_threshold")
        bounded("seconds", seconds, 2, 300, "join_interval")
        bounded("duration_minutes", duration_minutes, 1, 1440, "duration_minutes")
        bounded("min_account_age_days", min_account_age_days, 0, 365, "min_account_age_days")
        if auto_detect is not None:
            config["enabled"] = auto_detect
        if action is not None:
            config["action"] = action

        await self.bot.db.set_json(interaction.guild.id, CONFIG_KEY, config)
        await interaction.response.send_message("✅ Raid protection updated. See it with `/raid status`.", ephemeral=True)

    # ------------------------------------------------------------------ /lockdown

    lockdown = app_commands.Group(
        name="lockdown",
        description="Lock every text channel at once",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @lockdown.command(name="start", description="Stop @everyone from sending messages in all text channels")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    @app_commands.describe(reason="Shown in the audit log")
    async def lockdown_start(self, interaction: discord.Interaction, reason: str = "Server lockdown") -> None:
        guild = interaction.guild
        if await self.bot.db.get_json(guild.id, LOCKDOWN_KEY):
            raise ModError("A lockdown is already active. End it with `/lockdown end`.")

        if not await ask_confirmation(
            interaction, f"Lock **{len(guild.text_channels)}** text channels so @everyone can't send messages?"
        ):
            return

        default_role = guild.default_role
        audit = f"Lockdown by {interaction.user} ({interaction.user.id}): {reason}"[:512]
        previous: dict[str, str] = {}  # channel id -> what send_messages was for @everyone
        skipped = 0

        status = await interaction.followup.send("🔒 Locking channels…", wait=True)
        for channel in guild.text_channels:
            if not channel.permissions_for(guild.me).manage_roles:
                skipped += 1
                continue
            overwrite = channel.overwrites_for(default_role)
            if overwrite.send_messages is False:
                continue  # already locked on purpose; leave it alone when the lockdown ends
            previous[str(channel.id)] = "allow" if overwrite.send_messages else "none"
            overwrite.send_messages = False
            try:
                await channel.set_permissions(default_role, overwrite=overwrite, reason=audit)
            except discord.HTTPException:
                previous.pop(str(channel.id), None)
                skipped += 1

        await self.bot.db.set_json(guild.id, LOCKDOWN_KEY, {"channels": previous, "by": interaction.user.id, "at": int(time.time())})

        embed = discord.Embed(
            title="🔒 Server lockdown",
            description=f"{reason}\n\nLocked **{len(previous)}** channel(s)."
            + (f" Couldn't change {skipped} (missing permission)." if skipped else "")
            + "\nA moderator will lift this with `/lockdown end`.",
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        await status.edit(content=None, embed=embed)
        await self.bot.actions.send_modlog(guild, embed)

    @lockdown.command(name="end", description="Restore the channels locked by /lockdown start")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    async def lockdown_end(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        state = await self.bot.db.get_json(guild.id, LOCKDOWN_KEY)
        if not state:
            raise ModError("There's no active lockdown.")

        await interaction.response.defer()
        default_role = guild.default_role
        audit = f"Lockdown lifted by {interaction.user} ({interaction.user.id})"
        restored = failed = 0

        for channel_id, before in state["channels"].items():
            channel = guild.get_channel(int(channel_id))
            if channel is None:
                continue
            overwrite = channel.overwrites_for(default_role)
            overwrite.send_messages = True if before == "allow" else None
            try:
                await channel.set_permissions(
                    default_role, overwrite=None if overwrite.is_empty() else overwrite, reason=audit
                )
                restored += 1
            except discord.HTTPException:
                failed += 1

        await self.bot.db.delete_json(guild.id, LOCKDOWN_KEY)
        embed = discord.Embed(
            title="🔓 Lockdown lifted",
            description=f"Restored **{restored}** channel(s)." + (f" {failed} couldn't be restored — check them manually." if failed else ""),
            color=COLOR_SUCCESS,
            timestamp=discord.utils.utcnow(),
        )
        await interaction.followup.send(embed=embed)
        await self.bot.actions.send_modlog(guild, embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(AntiRaid(bot))
