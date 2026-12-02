from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import ranks
from .. import xp_engine as engine
from ..economy_engine import coins
from ..shop_engine import BOOST_FACTOR
from ..ui import send_paged
from ..utils import COLOR_INFO, ModError, guarded_sub
from ..zone import REASON, ensure_category, ensure_channel, pages_from_lines, pause, why
from ..zone import XP as XP_CHANNEL

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

XP_KEY = engine.XP_KEY
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
MAX_REMEMBERED_MEMBERS = 20_000  # the in-memory cooldown table is cleaned up when it gets this big


@dataclass
class XpSetup:
    channel: discord.TextChannel | None = None
    channel_created: bool = False
    roles_created: int = 0
    roles_reused: int = 0
    problems: list[str] = field(default_factory=list)


class XP(commands.Cog):
    """Chat to earn XP, level up to 100, unlock cool roles, and get coins for every level."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()
        self._last_gain: dict[tuple[int, int], float] = {}
        self._last_text: dict[tuple[int, int], str] = {}
        self._configs: dict[int, dict | None] = {}
        self._warned_hierarchy: set[int] = set()

    # ------------------------------------------------------------------ settings

    async def config(self, guild_id: int) -> dict | None:
        """The XP settings, or None when XP isn't set up in this server. Cached; changes go through save_config."""
        if guild_id not in self._configs:
            self._configs[guild_id] = await self.bot.db.get_json(guild_id, XP_KEY)
        return self._configs[guild_id]

    async def save_config(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_json(guild_id, XP_KEY, config)
        self._configs[guild_id] = config

    async def require_config(self, guild_id: int) -> dict:
        config = await self.config(guild_id)
        if config is None:
            raise ModError("The XP system isn't set up yet. An admin can start it with `/xp setup`.")
        return config

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def configure(self, guild: discord.Guild, channel: discord.TextChannel | None = None) -> XpSetup:
        """Create (or reuse) the XP channel and the 13 level roles, and switch XP on."""
        result = XpSetup()
        config = dict(await self.config(guild.id) or {"enabled": True, "multiplier": 1.0, "ignored": [], "roles": {}})
        config.setdefault("roles", {})
        config.setdefault("ignored", [])
        config.setdefault("multiplier", 1.0)
        config["enabled"] = True
        # Only a channel the bot makes itself is kept to its own commands; one the admin picks is left alone.
        config["commands_only"] = channel is None

        if channel is None:
            category, _ = await ensure_category(self.bot, guild)
            channel, result.channel_created, problems = await ensure_channel(
                guild, XP_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
            result.problems += problems
        config["channel_id"] = channel.id
        result.channel = channel

        # Highest tier first: Discord puts each new role at the bottom, so this leaves the best role on top.
        for tier in reversed(engine.LEVEL_TIERS):
            role = guild.get_role(config["roles"].get(str(tier.level)) or 0) or discord.utils.get(
                guild.roles, name=tier.role_name
            )
            if role is not None:
                config["roles"][str(tier.level)] = role.id
                result.roles_reused += 1
                continue
            if len(guild.roles) >= 245:
                result.problems.append("The server is close to Discord's limit of 250 roles, so I stopped creating level roles.")
                break
            try:
                role = await guild.create_role(
                    name=tier.role_name,
                    colour=discord.Colour(tier.color),
                    permissions=discord.Permissions.none(),
                    reason=REASON,
                )
            except discord.HTTPException as error:
                result.problems.append(f"Couldn't create the {tier.role_name} role: {why(error)}")
                break
            config["roles"][str(tier.level)] = role.id
            result.roles_created += 1
            await pause()

        await self.save_config(guild.id, config)
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None:
            rules.forget(guild.id)  # after the save, so the rank commands move to the new channel straight away
        return result

    # ------------------------------------------------------------------ earning XP

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        member = message.author
        if not isinstance(member, discord.Member) or not engine.eligible(message.content):
            return
        config = await self.config(message.guild.id)
        if not config or not config.get("enabled", True) or message.channel.id in config.get("ignored", ()):
            return
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None and await rules.is_commands_only(message.guild.id, message.channel.id):
            return  # nothing typed there stays, so nothing typed there earns XP
        counting = self.bot.get_cog("Counting")
        if counting is not None and await counting.is_counting_channel(message.guild.id, message.channel.id):
            return  # counting out loud isn't chatting

        key = (message.guild.id, member.id)
        now = time.time()
        if not engine.ready(self._last_gain.get(key), now):
            return
        text = message.content.strip().casefold()
        if self._last_text.get(key) == text:
            return  # repeating the same message doesn't count
        self._last_gain[key] = now
        self._last_text[key] = text
        if len(self._last_gain) > MAX_REMEMBERED_MEMBERS:
            self._prune(now)

        amount = engine.roll_xp(self.rng, config.get("multiplier", 1.0))
        try:
            if await self.bot.db.boost_until(message.guild.id, member.id) > now:
                amount = int(round(amount * BOOST_FACTOR))  # a double-XP boost bought in the shop
            before, after = await self.bot.db.xp_add(message.guild.id, member.id, amount)
            await self._after_gain(member, before, after, config, message.channel)
        except Exception:
            log.exception("Couldn't record XP for %s in guild %s", member.id, message.guild.id)

    def _prune(self, now: float) -> None:
        for key in [k for k, stamp in self._last_gain.items() if now - stamp > engine.COOLDOWN_SECONDS]:
            self._last_gain.pop(key, None)
            self._last_text.pop(key, None)

    async def award_xp(self, guild_id: int, user_id: int, amount: int) -> bool:
        """Give XP for something other than chatting (a trivia streak). False when XP is not set up or is switched off."""
        guild = self.bot.get_guild(guild_id)
        config = await self.config(guild_id)
        if guild is None or not config or not config.get("enabled", True) or amount <= 0:
            return False
        before, after = await self.bot.db.xp_add(guild_id, user_id, amount)
        member = guild.get_member(user_id)
        if member is not None:
            try:
                await self._after_gain(member, before, after, config, None)
            except Exception:
                log.exception("Couldn't finish the level-up after awarding XP to %s", user_id)
        return True

    async def _after_gain(
        self, member: discord.Member, before: int, after: int, config: dict, fallback: discord.abc.Messageable | None
    ) -> None:
        """Everything that follows XP going up: coins for new levels, the role, and the announcement."""
        old_level, new_level = engine.level_for_xp(before), engine.level_for_xp(after)
        if new_level <= old_level:
            return
        paid = await self.bot.db.claim_level_rewards(
            member.guild.id,
            member.id,
            new_level,
            lambda old, new: sum(amount for _, amount in engine.rewards_between(old, new)),
        )
        coins_earned = paid[1] if paid else 0
        old_tier, new_tier = engine.tier_for_level(old_level), engine.tier_for_level(new_level)
        gave_role = await self.sync_roles(member, new_level, config)
        await self._announce(member, new_level, coins_earned, new_tier if new_tier != old_tier else None, gave_role, config, fallback)

    async def sync_roles(self, member: discord.Member, level: int, config: dict) -> discord.Role | None:
        """Give the member the role for their level and take away the other level roles. Returns the new role."""
        mapping = {int(k): v for k, v in (config.get("roles") or {}).items()}
        if not mapping:
            return None
        tier = engine.tier_for_level(level)
        wanted_id = mapping.get(tier.level) if tier else None
        ours = set(mapping.values())
        guild = member.guild
        wanted = guild.get_role(wanted_id) if wanted_id else None
        stale = [role for role in member.roles if role.id in ours and role.id != wanted_id]
        problem = [role for role in ([wanted] if wanted else []) + stale if role >= guild.me.top_role or role.managed]
        if problem and [role for role in problem if await ranks.cannot_hand_out(guild, role)]:
            if guild.id not in self._warned_hierarchy:
                self._warned_hierarchy.add(guild.id)
                log.warning("Level roles in guild %s are above my highest role, so I can't hand them out", guild.id)
            return None
        gave = None
        try:
            if stale:
                await member.remove_roles(*stale, reason="Level roles: moved up")
            if wanted is not None and wanted not in member.roles:
                await member.add_roles(wanted, reason=f"Reached level {level}")
                gave = wanted
        except discord.HTTPException:
            log.warning("Couldn't update the level role of %s in guild %s", member.id, guild.id)
        return gave

    async def _announce(
        self,
        member: discord.Member,
        level: int,
        coins_earned: int,
        new_tier: engine.Tier | None,
        gave_role: discord.Role | None,
        config: dict,
        fallback: discord.abc.Messageable | None,
    ) -> None:
        channel = member.guild.get_channel(config.get("channel_id") or 0) or fallback
        if channel is None:
            return
        if level >= engine.MAX_LEVEL:
            title, lead = "🏆 MAX LEVEL!", f"{member.mention} reached **level {engine.MAX_LEVEL}** — the very top!"
        else:
            title, lead = "⬆️ Level up!", f"{member.mention} reached **level {level}**!"
        lines = [lead]
        if coins_earned:
            lines.append(f"{coins(coins_earned)} added to their wallet.")
        if new_tier is not None:
            lines.append(f"New rank: **{new_tier.role_name}**" + (f" ({gave_role.mention})" if gave_role else ""))
        nxt = engine.next_tier(level)
        if nxt is not None:
            lines.append(f"Next rank: {nxt.role_name} at level {nxt.level}")
        tier = engine.tier_for_level(level)
        embed = discord.Embed(title=title, description="\n".join(lines), color=tier.color if tier else COLOR_INFO)
        embed.set_thumbnail(url=member.display_avatar.url)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Couldn't post a level-up message in guild %s", member.guild.id)

    # ------------------------------------------------------------------ member commands

    @app_commands.command(name="rank", description="See your level, XP and rank (or someone else's)")
    @app_commands.guild_only()
    @app_commands.describe(member="Whose rank to show (yourself if empty)")
    async def rank(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        if member.bot:
            raise ModError("Bots don't earn XP.")
        config = await self.require_config(interaction.guild.id)
        record = await self.bot.db.xp_get(interaction.guild.id, member.id)
        xp = record.xp if record else 0
        info = engine.progress(xp)
        position = await self.bot.db.xp_rank(interaction.guild.id, member.id)
        tier = engine.tier_for_level(info.level)
        nxt = engine.next_tier(info.level)

        embed = discord.Embed(title=f"{member.display_name}'s rank", color=tier.color if tier else COLOR_INFO)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Level", value=f"**{info.level}** / {engine.MAX_LEVEL}", inline=True)
        embed.add_field(name="Server rank", value=f"#{position}" if position else "—", inline=True)
        embed.add_field(name="Total XP", value=f"{xp:,}", inline=True)
        if info.maxed:
            bar = f"`{engine.progress_bar(1.0)}` MAX LEVEL 🏆"
        else:
            bar = f"`{engine.progress_bar(info.fraction)}` {info.into:,} / {info.needed:,} XP"
        embed.add_field(name="Progress", value=bar, inline=False)
        embed.add_field(name="Role", value=tier.role_name if tier else "None yet — keep chatting!", inline=True)
        if nxt is not None:
            embed.add_field(name="Next role", value=f"{nxt.role_name} (level {nxt.level})", inline=True)
        if not info.maxed:
            embed.add_field(
                name=f"Reward for level {info.level + 1}", value=coins(engine.level_reward(info.level + 1)), inline=True
            )
        if not config.get("enabled", True):
            embed.set_footer(text="XP gain is paused in this server right now.")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="leaderboard", description="The members with the most XP")
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction) -> None:
        await self.require_config(interaction.guild.id)
        top = await self.bot.db.xp_top(interaction.guild.id, 100)
        lines = []
        for place, record in enumerate(top, start=1):
            level = engine.level_for_xp(record.xp)
            lines.append(f"{MEDALS.get(place, f'`{place}.`')} <@{record.user_id}> — level **{level}** · {record.xp:,} XP")
        pages = pages_from_lines("📈 XP leaderboard", lines, empty="Nobody has any XP yet. Start chatting!", color=COLOR_INFO)
        await send_paged(interaction, pages, ephemeral=False)

    @app_commands.command(name="levels", description="See the level roles and the coin rewards")
    @app_commands.guild_only()
    async def levels(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id) or {}
        roles = {int(k): v for k, v in (config.get("roles") or {}).items()}
        lines = []
        for tier in engine.LEVEL_TIERS:
            role = interaction.guild.get_role(roles.get(tier.level) or 0)
            lines.append(f"`Lv {tier.level:>3}` {role.mention if role else tier.role_name}")
        embed = discord.Embed(title="🎖️ Level roles", description="\n".join(lines), color=COLOR_INFO)
        samples = (1, 10, 25, 50, 75, 100)
        embed.add_field(
            name="🪙 Coins for reaching a level",
            value="\n".join(f"Level {level}: {coins(engine.level_reward(level))}" for level in samples)
            + "\n*Every level pays more than the one before, and each level pays once.*",
            inline=False,
        )
        embed.add_field(
            name="How to earn XP",
            value=f"Chat! You get {engine.XP_MIN}-{engine.XP_MAX} XP from a message, at most once every {engine.COOLDOWN_SECONDS} seconds. "
            f"Your work and daily coins also grow +1% with every level. Check your progress with `/rank`.",
            inline=False,
        )
        await interaction.response.send_message(embed=embed)

    # ------------------------------------------------------------------ /xp (staff)

    xp = app_commands.Group(
        name="xp",
        description="Set up and manage the XP and level system",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @xp.command(name="setup", description="Start the XP system: creates the XP channel and the level roles")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(channel="Use this channel for level-ups instead of creating a new one")
    async def xp_setup(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        result = await self.configure(interaction.guild, channel)
        lines = [
            f"✅ XP is on. Level-ups are announced in {result.channel.mention}"
            + (" (I created it)." if result.channel_created else "."),
            f"🎖️ Level roles: {result.roles_created} created, {result.roles_reused} already there.",
            "Members earn XP by chatting; check it with `/rank`, `/leaderboard` and `/levels`.",
        ]
        lines += [f"⚠️ {problem}" for problem in result.problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @xp.command(name="status", description="Show the XP settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def xp_status(self, interaction: discord.Interaction) -> None:
        config = await self.require_config(interaction.guild.id)
        guild = interaction.guild
        channel = guild.get_channel(config.get("channel_id") or 0)
        roles = {int(k): guild.get_role(v) for k, v in (config.get("roles") or {}).items()}
        missing = [t.role_name for t in engine.LEVEL_TIERS if roles.get(t.level) is None]
        ignored = [f"<#{c}>" for c in config.get("ignored", [])]
        embed = discord.Embed(title="XP settings", color=COLOR_INFO)
        embed.add_field(name="Status", value="🟢 on" if config.get("enabled", True) else "⏸️ paused", inline=True)
        embed.add_field(name="XP multiplier", value=f"x{config.get('multiplier', 1.0):g}", inline=True)
        embed.add_field(name="Level-up channel", value=channel.mention if channel else "*none*", inline=True)
        embed.add_field(name="Ignored channels", value=", ".join(ignored) or "*none*", inline=False)
        if missing:
            embed.add_field(name="Missing roles", value=", ".join(missing) + "\nRun `/xp setup` to create them.", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @xp.command(name="off", description="Pause XP gain (levels and roles stay)")
    @guarded_sub("manage_guild", bot_perms=())
    async def xp_off(self, interaction: discord.Interaction) -> None:
        config = dict(await self.require_config(interaction.guild.id))
        config["enabled"] = False
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("⏸️ XP gain is paused. `/xp on` starts it again.", ephemeral=True)

    @xp.command(name="on", description="Resume XP gain")
    @guarded_sub("manage_guild", bot_perms=())
    async def xp_on(self, interaction: discord.Interaction) -> None:
        config = dict(await self.require_config(interaction.guild.id))
        config["enabled"] = True
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("🟢 XP gain is on.", ephemeral=True)

    @xp.command(name="multiplier", description="Make XP gain faster or slower (like a double-XP weekend)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(value="1 is normal, 2 is double XP, 0.5 is half")
    async def xp_multiplier(self, interaction: discord.Interaction, value: app_commands.Range[float, 0.1, 10.0]) -> None:
        config = dict(await self.require_config(interaction.guild.id))
        config["multiplier"] = engine.clamp_multiplier(value)
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ XP gain is now **x{config['multiplier']:g}**.", ephemeral=True)

    @xp.command(name="ignore", description="Stop a channel from giving XP")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The channel that stops giving XP")
    async def xp_ignore(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        config = dict(await self.require_config(interaction.guild.id))
        ignored = list(config.get("ignored", []))
        if channel.id not in ignored:
            ignored.append(channel.id)
        config["ignored"] = ignored
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ Messages in {channel.mention} no longer give XP.", ephemeral=True)

    @xp.command(name="unignore", description="Let a channel give XP again")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The channel that gives XP again")
    async def xp_unignore(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        config = dict(await self.require_config(interaction.guild.id))
        config["ignored"] = [c for c in config.get("ignored", []) if c != channel.id]
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ Messages in {channel.mention} give XP again.", ephemeral=True)

    @xp.command(name="give", description="Give a member XP (like earning it - level-ups pay coins)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Who gets the XP", amount="How much XP to give")
    async def xp_give(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 10_000_000]
    ) -> None:
        config = await self.require_config(interaction.guild.id)
        if member.bot:
            raise ModError("Bots don't earn XP.")
        await interaction.response.defer(ephemeral=True)
        before, after = await self.bot.db.xp_add(interaction.guild.id, member.id, amount)
        await self._after_gain(member, before, after, config, None)
        await interaction.followup.send(
            f"✅ Gave {member.mention} **{amount:,} XP** — now level **{engine.level_for_xp(after)}**.", ephemeral=True
        )

    @xp.command(name="take", description="Take XP away from a member")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Who loses XP", amount="How much XP to take")
    async def xp_take(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 10_000_000]
    ) -> None:
        config = await self.require_config(interaction.guild.id)
        await interaction.response.defer(ephemeral=True)
        record = await self.bot.db.xp_get(interaction.guild.id, member.id)
        new_xp = max(0, (record.xp if record else 0) - amount)
        level = engine.level_for_xp(new_xp)
        await self.bot.db.xp_set(interaction.guild.id, member.id, new_xp, level)
        await self.sync_roles(member, level, config)
        await interaction.followup.send(
            f"✅ Took XP from {member.mention} — now level **{level}** ({new_xp:,} XP).", ephemeral=True
        )

    @xp.command(name="setlevel", description="Set a member's level (no coins are paid for levels set this way)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Whose level to set", level="The new level, 0 to 100")
    async def xp_setlevel(
        self, interaction: discord.Interaction, member: discord.Member, level: app_commands.Range[int, 0, engine.MAX_LEVEL]
    ) -> None:
        config = await self.require_config(interaction.guild.id)
        if member.bot:
            raise ModError("Bots don't earn XP.")
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.xp_set(interaction.guild.id, member.id, engine.total_xp_for_level(level), level)
        await self.sync_roles(member, level, config)
        await interaction.followup.send(f"✅ {member.mention} is now level **{level}**.", ephemeral=True)

    @xp.command(name="reset", description="Reset a member's XP to zero")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Whose XP to reset")
    async def xp_reset(self, interaction: discord.Interaction, member: discord.Member) -> None:
        config = await self.require_config(interaction.guild.id)
        await interaction.response.defer(ephemeral=True)
        await self.bot.db.xp_reset(interaction.guild.id, member.id)
        await self.sync_roles(member, 0, config)
        await interaction.followup.send(f"✅ {member.mention}'s XP is back to 0.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(XP(bot))
