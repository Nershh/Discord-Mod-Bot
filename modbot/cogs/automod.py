from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ranks
from ..automod_engine import (
    INTERVAL_BOUNDS,
    LIMIT_BOUNDS,
    RULE_LABELS,
    VALID_ACTIONS,
    AutoModEngine,
    MessageInfo,
    Violation,
    merge_config,
)
from ..utils import COLOR_INFO, ModError, guarded_sub, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

CONFIG_KEY = "automod"

RULE_CHOICES = [app_commands.Choice(name=label, value=key) for key, label in RULE_LABELS.items()]
ACTION_CHOICES = [
    app_commands.Choice(name="Delete the message only", value="delete"),
    app_commands.Choice(name="Delete + warn", value="warn"),
    app_commands.Choice(name="Delete + timeout", value="timeout"),
]


class AutoMod(commands.Cog):
    """Automatically removes and punishes spam, invites, links, blocked words and more."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.engine = AutoModEngine()
        self._config_cache: dict[int, dict[str, Any]] = {}
        self._notice_cooldown: dict[tuple[int, str], float] = {}
        self._exempt_roles: dict[int, tuple[float, set[int]]] = {}

    async def cog_load(self) -> None:
        self.cleanup.start()

    async def cog_unload(self) -> None:
        self.cleanup.cancel()

    @tasks.loop(minutes=5)
    async def cleanup(self) -> None:
        now = time.time()
        self.engine.prune(now)
        self._notice_cooldown = {k: t for k, t in self._notice_cooldown.items() if t > now}

    # ------------------------------------------------------------------ config storage

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        cached = self._config_cache.get(guild_id)
        if cached is None:
            cached = merge_config(await self.bot.db.get_json(guild_id, CONFIG_KEY))
            self._config_cache[guild_id] = cached
        return cached

    async def save_config(self, guild_id: int, config: dict[str, Any]) -> None:
        self._config_cache[guild_id] = config
        await self.bot.db.set_json(guild_id, CONFIG_KEY, config)

    async def exempt_role_ids(self, guild_id: int) -> set[int]:
        """Roles AutoMod never acts on: Staff, Admin, Owner and AutoMod Bypass (as /setup made them)."""
        cached = self._exempt_roles.get(guild_id)
        if cached is not None and cached[0] > time.time():
            return cached[1]
        ids = await ranks.exempt_role_ids(self.bot.db, guild_id)
        self._exempt_roles[guild_id] = (time.time() + 300, ids)
        return ids

    def forget(self, guild_id: int) -> None:
        """Read the exempt roles again next time (called when /setup changed them)."""
        self._exempt_roles.pop(guild_id, None)

    # ------------------------------------------------------------------ message handling

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        await self._process(message, track=True)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if before.content != after.content:
            await self._process(after, track=False)

    def _is_exempt(
        self,
        message: discord.Message,
        author: discord.Member,
        config: dict[str, Any],
        exempt_roles: set[int] | frozenset[int] = frozenset(),
    ) -> bool:
        permissions = author.guild_permissions
        if permissions.administrator or permissions.manage_messages:
            return True
        if any(role.id in exempt_roles for role in author.roles):
            return True  # staff can't be punished by AutoMod, and neither can anyone with AutoMod Bypass
        channel = message.channel
        ignored_channels = set(config["ignored_channels"])
        channel_ids = {channel.id, getattr(channel, "parent_id", None), getattr(channel, "category_id", None)}
        if ignored_channels & channel_ids:
            return True
        ignored_roles = set(config["ignored_roles"])
        return any(role.id in ignored_roles for role in author.roles)

    async def _process(self, message: discord.Message, *, track: bool) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        author = message.author
        if not isinstance(author, discord.Member):
            return

        config = await self.get_config(message.guild.id)
        if not config["enabled"]:
            return
        if self._is_exempt(message, author, config, await self.exempt_role_ids(message.guild.id)):
            return

        info = MessageInfo(
            guild_id=message.guild.id,
            user_id=author.id,
            content=message.content,
            mention_count=len(message.mentions) + len(message.role_mentions),
            timestamp=message.created_at.timestamp(),
            channel_id=message.channel.id,
            message_id=message.id,
        )
        violation = self.engine.evaluate(info, config, track=track)
        if violation is not None:
            await self._punish(message, author, violation, config)

    async def _punish(
        self, message: discord.Message, author: discord.Member, violation: Violation, config: dict[str, Any]
    ) -> None:
        guild = message.guild
        rule_options = config["rules"][violation.rule]
        action = rule_options.get("action", "delete")
        reason = f"AutoMod: {violation.reason}"

        # Start the user's counters over so the same burst isn't punished again message-by-message.
        self.engine.reset(guild.id, author.id)

        self.bot.suppress_delete_log.add(message.id)
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.Forbidden:
            log.warning("AutoMod can't delete messages in #%s (guild %s)", message.channel, guild.id)
            self.bot.suppress_delete_log.discard(message.id)
        except discord.HTTPException:
            self.bot.suppress_delete_log.discard(message.id)

        if violation.rule == "spam":
            await self._clear_recent(message, author, rule_options["interval"])
        for channel_id, message_id in violation.also_delete:  # a hacked account: the copies in the other channels go too
            if message_id == message.id:
                continue
            channel = guild.get_channel_or_thread(channel_id)
            if channel is None or not hasattr(channel, "get_partial_message"):
                continue
            self.bot.suppress_delete_log.add(message_id)
            try:
                await channel.get_partial_message(message_id).delete()
            except discord.HTTPException:
                self.bot.suppress_delete_log.discard(message_id)

        try:
            if action == "warn":
                await self.bot.actions.warn(guild, author, guild.me, reason)
            elif action == "timeout" and not author.is_timed_out():
                await self.bot.actions.timeout(guild, author, guild.me, reason, config["timeout_minutes"] * 60)
        except discord.HTTPException:
            log.warning("AutoMod couldn't apply '%s' to %s in guild %s", action, author.id, guild.id)

        # One short public notice per user per rule every 10s, so a burst doesn't create more noise.
        cooldown_key = (author.id, violation.rule)
        now = time.time()
        if self._notice_cooldown.get(cooldown_key, 0) <= now:
            self._notice_cooldown[cooldown_key] = now + 10
            try:
                await message.channel.send(
                    f"{author.mention}, {violation.notice}",
                    delete_after=8,
                    allowed_mentions=discord.AllowedMentions(users=[author]),
                )
            except discord.HTTPException:
                pass

    async def _clear_recent(self, message: discord.Message, author: discord.Member, interval: int) -> None:
        """For spam, also sweep up the rest of the burst."""
        cutoff = discord.utils.utcnow() - timedelta(seconds=interval + 2)
        self.bot.recent_purges[message.channel.id] = time.time() + 15
        try:
            await message.channel.purge(limit=25, check=lambda m: m.author.id == author.id, after=cutoff)
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ commands

    automod = app_commands.Group(
        name="automod",
        description="Configure automatic moderation",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )
    words = app_commands.Group(name="words", description="Manage the blocked-word list", parent=automod)

    @automod.command(name="status", description="Show every AutoMod rule and its settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def status(self, interaction: discord.Interaction) -> None:
        config = await self.get_config(interaction.guild.id)
        embed = discord.Embed(
            title="AutoMod settings",
            description=("✅ **AutoMod is ON**" if config["enabled"] else "⛔ **AutoMod is OFF** — turn it on with `/automod enable`")
            + f"\nTimeout length: **{config['timeout_minutes']} min**",
            color=COLOR_INFO,
        )
        for key, label in RULE_LABELS.items():
            options = config["rules"][key]
            details = [f"action: `{options['action']}`"]
            if "limit" in options:
                unit = LIMIT_BOUNDS[key][0]
                details.append(f"limit: `{options['limit']}` {unit}")
            if "interval" in options:
                details.append(f"window: `{options['interval']}s`")
            embed.add_field(
                name=f"{'✅' if options['enabled'] else '❌'} {label}", value="\n".join(details), inline=True
            )

        def mention_list(ids: list[int], prefix: str) -> str:
            return ", ".join(f"<{prefix}{i}>" for i in ids) if ids else "none"

        embed.add_field(name="Ignored channels", value=truncate(mention_list(config["ignored_channels"], "#"), 1000), inline=False)
        embed.add_field(name="Ignored roles", value=truncate(mention_list(config["ignored_roles"], "@&"), 1000), inline=False)
        embed.add_field(
            name="Allowed link domains",
            value=truncate(", ".join(config["allowed_domains"]) or "none", 1000),
            inline=False,
        )
        embed.add_field(name="Blocked words", value=f"{len(config['banned_words'])} (see `/automod words list`)", inline=False)
        embed.set_footer(
            text="Always exempt: Manage Messages / Administrator, and the Staff, Admin, Owner and AutoMod Bypass roles."
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @automod.command(name="enable", description="Turn AutoMod on")
    @guarded_sub("manage_guild", bot_perms=("manage_messages",))
    async def enable(self, interaction: discord.Interaction) -> None:
        config = await self.get_config(interaction.guild.id)
        config["enabled"] = True
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("✅ AutoMod is now **on**. Review rules with `/automod status`.", ephemeral=True)

    @automod.command(name="disable", description="Turn AutoMod off")
    @guarded_sub("manage_guild", bot_perms=())
    async def disable(self, interaction: discord.Interaction) -> None:
        config = await self.get_config(interaction.guild.id)
        config["enabled"] = False
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("⛔ AutoMod is now **off**.", ephemeral=True)

    @automod.command(name="rule", description="Turn a rule on/off or change its action and limits")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        rule="Which rule",
        enabled="Turn the rule on or off",
        action="What happens when someone breaks it",
        limit="Maximum allowed (e.g. mentions per message, messages per window, % caps)",
        interval="Time window in seconds (spam and repeated-message rules)",
    )
    @app_commands.choices(rule=RULE_CHOICES, action=ACTION_CHOICES)
    async def rule(
        self,
        interaction: discord.Interaction,
        rule: str,
        enabled: bool | None = None,
        action: str | None = None,
        limit: int | None = None,
        interval: int | None = None,
    ) -> None:
        config = await self.get_config(interaction.guild.id)
        options = config["rules"][rule]
        changes: list[str] = []

        if enabled is not None:
            options["enabled"] = enabled
            changes.append(f"enabled → **{'on' if enabled else 'off'}**")

        if action is not None:
            if action not in VALID_ACTIONS:
                raise ModError("Unknown action.")
            options["action"] = action
            changes.append(f"action → **{action}**")

        if limit is not None:
            if "limit" not in options:
                raise ModError(f"**{RULE_LABELS[rule]}** doesn't have a numeric limit.")
            label, low, high = LIMIT_BOUNDS[rule]
            if not low <= limit <= high:
                raise ModError(f"The limit ({label}) must be between {low} and {high}.")
            options["limit"] = limit
            changes.append(f"limit → **{limit}** {label}")

        if interval is not None:
            if "interval" not in options:
                raise ModError(f"**{RULE_LABELS[rule]}** doesn't use a time window.")
            low, high = INTERVAL_BOUNDS[rule]
            if not low <= interval <= high:
                raise ModError(f"The window must be between {low} and {high} seconds.")
            options["interval"] = interval
            changes.append(f"window → **{interval}s**")

        if changes:
            await self.save_config(interaction.guild.id, config)
            text = f"✅ **{RULE_LABELS[rule]}**: " + ", ".join(changes)
        else:
            summary = ", ".join(f"{k}={v}" for k, v in options.items())
            text = f"**{RULE_LABELS[rule]}** is currently: `{summary}`"
        await interaction.response.send_message(text, ephemeral=True)

    @automod.command(name="timeout", description="Set how long AutoMod timeouts last")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(minutes="Timeout length in minutes (1-40320)")
    async def timeout_length(self, interaction: discord.Interaction, minutes: app_commands.Range[int, 1, 40320]) -> None:
        config = await self.get_config(interaction.guild.id)
        config["timeout_minutes"] = minutes
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ AutoMod timeouts now last **{minutes}** minute(s).", ephemeral=True)

    @automod.command(name="ignore_channel", description="Exempt (or re-include) a channel or category from AutoMod")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="Run again on the same channel to undo")
    async def ignore_channel(
        self, interaction: discord.Interaction, channel: discord.TextChannel | discord.VoiceChannel | discord.CategoryChannel | discord.ForumChannel
    ) -> None:
        config = await self.get_config(interaction.guild.id)
        ignored: list[int] = config["ignored_channels"]
        if channel.id in ignored:
            ignored.remove(channel.id)
            text = f"✅ AutoMod will check {channel.mention} again."
        else:
            ignored.append(channel.id)
            text = f"✅ AutoMod will ignore {channel.mention}."
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(text, ephemeral=True)

    @automod.command(name="ignore_role", description="Exempt (or re-include) a role from AutoMod")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(role="Run again on the same role to undo")
    async def ignore_role(self, interaction: discord.Interaction, role: discord.Role) -> None:
        config = await self.get_config(interaction.guild.id)
        ignored: list[int] = config["ignored_roles"]
        if role.id in ignored:
            ignored.remove(role.id)
            text = f"✅ AutoMod will check members with **{role.name}** again."
        else:
            ignored.append(role.id)
            text = f"✅ AutoMod will ignore members with **{role.name}**."
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(text, ephemeral=True)

    @automod.command(name="allow_domain", description="Allow (or stop allowing) a domain when the link rule is on")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(domain="e.g. youtube.com — subdomains are included. Run again to undo")
    async def allow_domain(self, interaction: discord.Interaction, domain: app_commands.Range[str, 3, 100]) -> None:
        cleaned = domain.strip().lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0]
        if "." not in cleaned:
            raise ModError("That doesn't look like a domain. Try something like `youtube.com`.")
        config = await self.get_config(interaction.guild.id)
        allowed: list[str] = config["allowed_domains"]
        if cleaned in allowed:
            allowed.remove(cleaned)
            text = f"✅ `{cleaned}` is no longer allowed."
        else:
            allowed.append(cleaned)
            text = f"✅ Links to `{cleaned}` are now allowed. (The **Links** rule must be on for this to matter.)"
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(text, ephemeral=True)

    # ---- blocked words

    @words.command(name="add", description="Add a blocked word or phrase")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(word="Matches whole words. Use *word* to match inside other words, word* for prefixes")
    async def words_add(self, interaction: discord.Interaction, word: app_commands.Range[str, 2, 60]) -> None:
        entry = word.strip().lower()
        config = await self.get_config(interaction.guild.id)
        if entry in config["banned_words"]:
            raise ModError("That's already on the list.")
        if len(config["banned_words"]) >= 500:
            raise ModError("The list is full (500 entries).")
        config["banned_words"].append(entry)
        await self.save_config(interaction.guild.id, config)
        # Ephemeral on purpose: the list itself shouldn't be announced in a public channel.
        await interaction.response.send_message("✅ Added to the blocked-word list.", ephemeral=True)

    @words.command(name="remove", description="Remove a blocked word")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(word="Exactly as it appears in the list")
    async def words_remove(self, interaction: discord.Interaction, word: app_commands.Range[str, 2, 60]) -> None:
        entry = word.strip().lower()
        config = await self.get_config(interaction.guild.id)
        if entry not in config["banned_words"]:
            raise ModError("That isn't on the list.")
        config["banned_words"].remove(entry)
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("✅ Removed from the blocked-word list.", ephemeral=True)

    @words.command(name="list", description="Show the blocked words (only visible to you)")
    @guarded_sub("manage_guild", bot_perms=())
    async def words_list(self, interaction: discord.Interaction) -> None:
        config = await self.get_config(interaction.guild.id)
        entries = sorted(config["banned_words"])
        if not entries:
            text = "The blocked-word list is empty. Add entries with `/automod words add`."
        else:
            text = "**Blocked words** (only you can see this):\n||" + truncate(", ".join(entries), 1800) + "||"
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(AutoMod(bot))
