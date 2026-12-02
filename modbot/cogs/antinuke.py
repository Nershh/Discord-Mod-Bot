from __future__ import annotations

import asyncio
import datetime
import logging
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from ..antinuke_engine import (
    BOT_LOOKBACK_SECONDS,
    CLEAN_MODES,
    CONFIG_KEY,
    CREATED_KINDS,
    DANGEROUS_PERMISSIONS,
    DEFAULT_LIMITS,
    INCIDENT_KEY,
    INCIDENT_KINDS,
    MAX_CLEAN_PER_KIND,
    MAX_LIMIT,
    MAX_WINDOW,
    MIN_LIMIT,
    MIN_WINDOW,
    PHRASES,
    PUNISHMENTS,
    REMAP_KEYS,
    REMAP_SETTING_FIELDS,
    BurstTracker,
    Cooldowns,
    channel_restore_order,
    dangerous_added,
    describe_cleanup,
    describe_counts,
    lookback_seconds,
    merge_config,
    reached,
    remap_ids,
    role_restore_order,
    should_clean,
    unique_ids,
)
from ..helpers import parse_audit_reason
from ..ui import ask_confirmation
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_SUCCESS, ModError, guarded_sub, truncate, try_dm, ts
from .setup import why

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

REASON = "Anti-nuke"
CACHE_SIZE = 300  # how many recently deleted channels/roles are remembered, per server

# audit-log action -> the kind of thing being counted
WATCHED: dict[Any, str] = {
    discord.AuditLogAction.channel_delete: "channel_delete",
    discord.AuditLogAction.channel_create: "channel_create",
    discord.AuditLogAction.role_delete: "role_delete",
    discord.AuditLogAction.role_create: "role_create",
    discord.AuditLogAction.ban: "ban",
    discord.AuditLogAction.kick: "kick",
    discord.AuditLogAction.webhook_create: "webhook_create",
    discord.AuditLogAction.bot_add: "bot_add",
}

PUNISHMENT_TEXT = {
    "alert": "only warn — take no action",
    "strip": "remove all their roles (recommended)",
    "kick": "kick them",
    "ban": "ban them",
}


# --------------------------------------------------------------------------- snapshots of deleted things


def snapshot_channel(channel: discord.abc.GuildChannel) -> dict[str, Any] | None:
    """Everything needed to build a channel again. None for kinds that can't be rebuilt (forums, stages, threads)."""
    if isinstance(channel, discord.CategoryChannel):
        kind = "category"
    elif isinstance(channel, discord.TextChannel):
        kind = "text"
    elif isinstance(channel, discord.VoiceChannel):
        kind = "voice"
    else:
        return None
    overwrites = []
    for target, overwrite in channel.overwrites.items():
        target_type = getattr(target, "type", None)
        if isinstance(target, discord.Role) or target_type is discord.Role:
            who = "role"
        elif isinstance(target, (discord.Member, discord.User)) or target_type in (discord.Member, discord.User):
            who = "member"
        else:
            continue
        allow, deny = overwrite.pair()
        overwrites.append({"id": target.id, "kind": who, "allow": allow.value, "deny": deny.value})
    category = getattr(channel, "category", None)
    return {
        "id": channel.id,
        "type": kind,
        "name": channel.name,
        "position": getattr(channel, "position", 0) or 0,
        "category_id": category.id if category is not None else None,
        "topic": getattr(channel, "topic", None) if kind == "text" else None,
        "nsfw": bool(getattr(channel, "nsfw", False)),
        "slowmode": getattr(channel, "slowmode_delay", 0) or 0,
        "bitrate": getattr(channel, "bitrate", None) if kind == "voice" else None,
        "user_limit": getattr(channel, "user_limit", 0) or 0,
        "overwrites": overwrites,
    }


def snapshot_role(role: discord.Role) -> dict[str, Any] | None:
    """Everything needed to make a role again. None for @everyone and for roles that belong to a bot or integration."""
    if role.is_default() or role.managed:
        return None
    return {
        "id": role.id,
        "name": role.name,
        "colour": getattr(getattr(role, "colour", None), "value", 0),
        "hoist": bool(getattr(role, "hoist", False)),
        "mentionable": bool(getattr(role, "mentionable", False)),
        "permissions": role.permissions.value,
        "position": getattr(role, "position", 0) or 0,
    }


@dataclass
class Outcome:
    """What was done to the person who tripped a limit, in words for the alert."""

    text: str
    removed_roles: list[int] = field(default_factory=list)


@dataclass
class Rebuilt:
    roles: int = 0
    channels: int = 0
    settings: int = 0
    problems: list[str] = field(default_factory=list)


@dataclass
class Cleaned:
    """What was deleted because the attacker made it (see AntiNuke._clean_up)."""

    channels: int = 0
    roles: int = 0
    webhooks: int = 0
    integrations: int = 0
    kept: list[str] = field(default_factory=list)  # things that were left alone, with the reason
    problems: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return {"channels": self.channels, "roles": self.roles, "webhooks": self.webhooks, "integrations": self.integrations}

    @property
    def total(self) -> int:
        return self.channels + self.roles + self.webhooks + self.integrations


class AntiNuke(commands.Cog):
    """Stops a hijacked admin account or a rogue bot from wrecking the server.

    It counts how fast each person deletes channels or roles, mass-bans, makes webhooks and so on. Going over
    a limit inside the time window removes their roles (or kicks/bans them, as you choose) and alerts you.
    What they deleted can be rebuilt with `/antinuke restore`. Only the server owner can change the settings.
    """

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.tracker = BurstTracker()
        self.cooldowns = Cooldowns()
        self._configs: dict[int, dict[str, Any]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._deleted_channels: dict[int, OrderedDict[int, dict]] = defaultdict(OrderedDict)
        self._deleted_roles: dict[int, OrderedDict[int, dict]] = defaultdict(OrderedDict)
        self._last_purge = 0.0

    # ------------------------------------------------------------------ settings

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def get_config(self, guild_id: int) -> dict[str, Any]:
        if guild_id not in self._configs:
            self._configs[guild_id] = merge_config(await self.bot.db.get_json(guild_id, CONFIG_KEY))
        return self._configs[guild_id]

    async def save_config(self, guild_id: int, config: dict[str, Any]) -> None:
        config = merge_config(config)
        await self.bot.db.set_json(guild_id, CONFIG_KEY, config)
        self._configs[guild_id] = config

    async def enable(self, guild: discord.Guild) -> dict[str, Any]:
        config = dict(await self.get_config(guild.id))
        config["enabled"] = True
        await self.save_config(guild.id, config)
        return config

    def _exempt(self, guild: discord.Guild, user_id: int, config: dict[str, Any]) -> bool:
        """The owner can't be stopped, I never stop myself, and trusted people/bots are left alone."""
        return user_id == guild.owner_id or user_id == self.bot.user.id or user_id in config["trusted"]

    def _executor(self, entry: discord.AuditLogEntry, kind: str | None) -> int | None:
        """Who to count this audit-log entry against (None = nobody).

        My own actions are ignored, except bans and kicks that a moderator asked me to do: those are counted
        against that moderator, whose ID is in the reason I wrote.
        """
        user_id = entry.user_id
        if user_id is None:
            return None
        if user_id != self.bot.user.id:
            return user_id
        if kind not in ("ban", "kick"):
            return None
        moderator = parse_audit_reason(entry.reason)
        return None if moderator is None or moderator == self.bot.user.id else moderator

    # ------------------------------------------------------------------ watching

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        try:
            await self._handle_entry(entry)
        except Exception:
            log.exception("Anti-nuke failed on an audit-log entry")

    async def _handle_entry(self, entry: discord.AuditLogEntry) -> None:
        guild = entry.guild
        if guild is None or self.bot.user is None:
            return
        kind = WATCHED.get(entry.action)
        is_role_update = entry.action == discord.AuditLogAction.role_update
        if kind is None and not is_role_update:
            return
        config = await self.get_config(guild.id)
        if not config["enabled"]:
            return
        executor_id = self._executor(entry, kind)
        if executor_id is None or self._exempt(guild, executor_id, config):
            return

        if is_role_update:
            await self._check_everyone_escalation(entry, guild, executor_id, config)
            return

        now = time.time()
        target_id = getattr(entry.target, "id", None)
        count = self.tracker.add(guild.id, executor_id, kind, now, config["window"], target_id)
        if now - self._last_purge > 300:
            self.tracker.purge(now, MAX_WINDOW)
            self._last_purge = now

        if self.cooldowns.active(guild.id, executor_id, now):
            # Already dealt with. Anything they delete while I'm still reacting is added to the rebuild list.
            if kind in INCIDENT_KINDS:
                await self._extend_incident(guild, executor_id, kind, target_id)
            elif kind in CREATED_KINDS:
                await self._undo_late_creation(guild, executor_id, kind, target_id, config)
            return
        if reached(count, config["limits"][kind]):
            await self._contain(guild, executor_id, config)

    async def _contain(self, guild: discord.Guild, executor_id: int, config: dict[str, Any], note: str | None = None) -> None:
        async with self._lock(guild.id):
            now = time.time()
            if self.cooldowns.active(guild.id, executor_id, now):
                return
            self.cooldowns.mark(guild.id, executor_id, now + config["window"])
            counts = self.tracker.counts(guild.id, executor_id, now, config["window"])
            await self._respond(guild, executor_id, counts, config, now, note)

    async def _check_everyone_escalation(
        self, entry: discord.AuditLogEntry, guild: discord.Guild, executor_id: int, config: dict[str, Any]
    ) -> None:
        """Giving @everyone Administrator (or similar) is the quickest way to wreck a server. It is undone at once."""
        if getattr(entry.target, "id", None) != guild.id:
            return
        after = getattr(entry.after, "permissions", None)
        if after is None:
            return
        before = getattr(entry.before, "permissions", None)

        def names(permissions: Any) -> list[str]:
            return [name for name in DANGEROUS_PERMISSIONS if permissions is not None and getattr(permissions, name)]

        added = dangerous_added(names(before), names(after))
        if not added:
            return

        role = guild.default_role
        permissions = role.permissions
        still_on = [name for name in added if getattr(permissions, name)]
        note = None
        if still_on:
            permissions.update(**{name: False for name in still_on})
            try:
                await role.edit(permissions=permissions, reason=f"{REASON}: dangerous permissions given to @everyone")
                note = "I took " + ", ".join(f"**{name.replace('_', ' ')}**" for name in still_on) + " away from @everyone again."
            except discord.HTTPException as error:
                note = f"⚠️ I couldn't take the permissions away from @everyone again: {why(error)}"

        self.tracker.add(guild.id, executor_id, "everyone_escalation", time.time(), config["window"])
        if not self.cooldowns.active(guild.id, executor_id, time.time()):
            await self._contain(guild, executor_id, config, note)
        elif note:
            await self.bot.actions.send_modlog(
                guild, discord.Embed(title="🛡️ Anti-nuke", description=note, color=COLOR_DANGER)
            )

    # ------------------------------------------------------------------ reacting

    async def _punish(
        self, guild: discord.Guild, member: discord.Member | None, user_id: int, punishment: str, summary: str
    ) -> Outcome:
        reason = truncate(f"Anti-nuke: {summary}", 400)
        me = guild.me
        if punishment == "alert":
            return Outcome("I only sent this alert — the punishment is set to `alert`.")
        if member is None:
            if punishment == "ban":
                try:
                    await self.bot.actions.ban(guild, discord.Object(id=user_id), me, reason, modlog=False)
                except discord.HTTPException as error:
                    return Outcome(f"⚠️ They already left and I couldn't ban them: {why(error)}")
                return Outcome("They had already left the server, so I banned them.")
            return Outcome("They are no longer in the server, so there was nothing to remove.")

        switched = False
        if punishment == "strip" and member.bot:
            punishment, switched = "kick", True  # a bot's power comes from its own role, which can't be taken away

        if punishment == "strip":
            normal = [role for role in member.roles if not role.is_default() and not role.managed]
            removable = [role for role in normal if role < me.top_role]
            too_high = [role for role in normal if role >= me.top_role]
            if removable:
                try:
                    await member.remove_roles(*removable, reason=reason)
                except discord.HTTPException as error:
                    return Outcome(f"⚠️ I couldn't remove their roles: {why(error)}")
            names = ", ".join(role.name for role in removable) or "none"
            await self.bot.actions.record(guild, member, me, "antinuke", truncate(f"{reason} (roles removed: {names})", 900), modlog=False)
            text = (
                "Removed their roles: " + truncate(" ".join(role.mention for role in removable), 600)
                if removable
                else "They had no roles I could remove."
            )
            if too_high:
                text += (
                    "\n⚠️ They still have " + " ".join(role.mention for role in too_high) + ", which is above my own role, so I "
                    "couldn't touch it. **Drag my role to the very top** of the list in Server Settings → Roles."
                )
            return Outcome(text, [role.id for role in removable])

        try:
            if punishment == "kick":
                await self.bot.actions.kick(guild, member, me, reason, modlog=False)
            else:
                await self.bot.actions.ban(guild, member, me, reason, modlog=False)
        except discord.HTTPException as error:
            return Outcome(f"⚠️ I couldn't {punishment} them: {why(error)} (my role must be above theirs).")
        done = "Kicked" if punishment == "kick" else "Banned"
        return Outcome(f"{done} them." + (" (A bot's roles can't be taken away, so it was kicked instead.)" if switched else ""))

    async def _respond(
        self, guild: discord.Guild, executor_id: int, counts: dict[str, int], config: dict[str, Any], now: float, note: str | None
    ) -> None:
        summary = describe_counts(counts, config["window"])
        member = guild.get_member(executor_id)
        is_bot = self._is_bot(executor_id, member)
        outcome = await self._punish(guild, member, executor_id, config["punishment"], summary)
        if note:
            outcome.text = f"{note}\n{outcome.text}"
        cleaned = None
        if should_clean(config["cleanup"], is_bot):
            try:
                cleaned = await self._clean_up(guild, executor_id, is_bot=is_bot, lookback=lookback_seconds(is_bot, config["window"]))
            except Exception:
                log.exception("Anti-nuke couldn't clean up after an attack")
                cleaned = Cleaned(problems=["I couldn't clean up what they made: something went wrong (it is in the bot's log)."])
        incident = await self._open_incident(guild, executor_id, summary, config, outcome, now)

        embed = discord.Embed(
            title="🛡️ Anti-nuke stepped in",
            description=f"<@{executor_id}> (`{executor_id}`){' — a bot' if member is not None and member.bot else ''}: **{summary}**.",
            color=COLOR_DANGER,
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="What I did", value=truncate(outcome.text, 1024), inline=False)
        if cleaned is not None and (cleaned.total or cleaned.kept or cleaned.problems):
            embed.add_field(name="Cleaned up what they made", value=truncate(self._cleanup_text(cleaned), 1024), inline=False)
        if incident is not None and (incident["channel_ids"] or incident["role_ids"]):
            embed.add_field(
                name="Rebuild what was deleted",
                value=(
                    f"**{len(incident['channel_ids'])}** channel(s) and **{len(incident['role_ids'])}** role(s). "
                    "The server owner can rebuild them with `/antinuke restore`."
                ),
                inline=False,
            )
        embed.add_field(
            name="Was this a mistake?",
            value=(
                "Give back their roles by hand, then stop it happening again with `/antinuke trust`, "
                "or raise the limit with `/antinuke limit`."
            ),
            inline=False,
        )
        await self.bot.actions.send_modlog(guild, embed)
        owner = getattr(guild, "owner", None) or guild.get_member(guild.owner_id)
        if owner is not None and owner.id != executor_id:
            await try_dm(owner, embed)

    # ------------------------------------------------------------------ cleaning up what the attacker made

    def _is_bot(self, user_id: int, member: discord.Member | None) -> bool:
        if member is not None:
            return bool(member.bot)
        user = self.bot.get_user(user_id)
        return bool(getattr(user, "bot", False))

    @staticmethod
    def _cleanup_text(cleaned: Cleaned) -> str:
        lines = []
        if cleaned.total:
            lines.append("Deleted " + describe_cleanup(cleaned.counts) + " that they made.")
        lines += [f"↪️ Left alone: {item}" for item in cleaned.kept]
        lines += [f"⚠️ {problem}" for problem in cleaned.problems]
        return "\n".join(lines)

    async def _find_created(
        self, guild: discord.Guild, executor_id: int, *, is_bot: bool, lookback: int, cleaned: Cleaned
    ) -> tuple[list[int], list[int], list[discord.Webhook], list[discord.Integration]]:
        """What this person or bot made: from the burst I counted, and (for a bot, or when asked to) from the audit log."""
        now = time.time()
        window = int(lookback)
        found: dict[str, list[int]] = {
            kind: list(self.tracker.targets(guild.id, executor_id, kind, now, window)) for kind in CREATED_KINDS
        }
        if lookback > 0 and (is_bot or lookback >= BOT_LOOKBACK_SECONDS):
            since = discord.utils.utcnow() - datetime.timedelta(seconds=lookback)
            actions = {
                "channel_create": discord.AuditLogAction.channel_create,
                "role_create": discord.AuditLogAction.role_create,
                "webhook_create": discord.AuditLogAction.webhook_create,
            }
            try:
                for kind, action in actions.items():
                    async for entry in guild.audit_logs(limit=100, user=discord.Object(id=executor_id), action=action, after=since):
                        found[kind].append(getattr(entry.target, "id", None))
            except discord.HTTPException as error:
                cleaned.problems.append(f"I couldn't read the audit log to find everything they made: {why(error)}")

        wide = is_bot or lookback >= BOT_LOOKBACK_SECONDS  # a webhook made earlier than the burst counts too
        webhooks: list[discord.Webhook] = []
        try:
            for hook in await guild.webhooks():
                creator = getattr(hook, "user", None)
                if creator is not None and creator.id == executor_id and (wide or hook.id in found["webhook_create"]):
                    webhooks.append(hook)
                elif hook.id in found["webhook_create"]:
                    webhooks.append(hook)
        except discord.HTTPException as error:
            cleaned.problems.append(f"I couldn't list the webhooks: {why(error)} (I need **Manage Webhooks**.)")

        integrations: list[discord.Integration] = []
        if wide:
            try:
                for integration in await guild.integrations():
                    adder = getattr(integration, "user", None)
                    app_user = getattr(getattr(integration, "application", None), "user", None)
                    if (adder is not None and adder.id == executor_id) or (app_user is not None and app_user.id == executor_id):
                        integrations.append(integration)
            except discord.HTTPException as error:
                cleaned.problems.append(f"I couldn't list the integrations: {why(error)}")
        return unique_ids(found["channel_create"]), unique_ids(found["role_create"]), webhooks, integrations

    async def _clean_up(self, guild: discord.Guild, executor_id: int, *, is_bot: bool, lookback: int) -> Cleaned:
        """Delete the channels, roles, webhooks (and, for a bot, integrations) that this person or bot created.

        Never touches what the server owner or I made, a role I can't manage, a channel Discord needs (rules, updates,
        the system channel), or a category that still holds other channels."""
        cleaned = Cleaned()
        channel_ids, role_ids, webhooks, integrations = await self._find_created(
            guild, executor_id, is_bot=is_bot, lookback=lookback, cleaned=cleaned
        )
        reason = truncate(f"{REASON}: removing what {executor_id} created during the attack", 400)

        protected = {
            getattr(channel, "id", None)
            for channel in (guild.system_channel, getattr(guild, "rules_channel", None), getattr(guild, "public_updates_channel", None))
        }
        channels = [guild.get_channel(channel_id) for channel_id in channel_ids[:MAX_CLEAN_PER_KIND]]
        channels = [channel for channel in channels if channel is not None]
        plain = [channel for channel in channels if channel.type is not discord.ChannelType.category]
        categories = [channel for channel in channels if channel.type is discord.ChannelType.category]
        for channel in plain:
            if channel.id in protected:
                cleaned.kept.append(f"{channel.mention} (Discord needs this channel)")
            elif await self._delete(channel, reason, f"channel **{channel.name}**", cleaned):
                cleaned.channels += 1
        for category in categories:  # last, and only when empty: members' channels may have been moved into it
            if category.id in protected:
                continue
            if getattr(guild.get_channel(category.id), "channels", None):
                cleaned.kept.append(f"the category **{category.name}** (other channels are inside it now)")
            elif await self._delete(category, reason, f"category **{category.name}**", cleaned):
                cleaned.channels += 1

        for role_id in role_ids[:MAX_CLEAN_PER_KIND]:
            role = guild.get_role(role_id)
            if role is None or role.is_default() or role.managed:
                continue
            if role >= guild.me.top_role:
                cleaned.problems.append(f"The role **{role.name}** is above mine, so I couldn't delete it. Drag my role to the top.")
                continue
            if await self._delete(role, reason, f"role **{role.name}**", cleaned):
                cleaned.roles += 1

        for hook in webhooks[:MAX_CLEAN_PER_KIND]:
            if await self._delete(hook, reason, f"webhook **{hook.name}**", cleaned):
                cleaned.webhooks += 1
        for integration in integrations[:MAX_CLEAN_PER_KIND]:
            if await self._delete(integration, reason, f"integration **{integration.name}**", cleaned):
                cleaned.integrations += 1
        return cleaned

    @staticmethod
    async def _delete(thing: Any, reason: str, label: str, cleaned: Cleaned) -> bool:
        try:
            await thing.delete(reason=reason)
        except discord.NotFound:
            return False  # already gone
        except discord.HTTPException as error:
            cleaned.problems.append(f"I couldn't delete the {label}: {why(error)}")
            return False
        return True

    async def _undo_late_creation(
        self, guild: discord.Guild, executor_id: int, kind: str, target_id: int | None, config: dict[str, Any]
    ) -> None:
        """Something was created while I was still dealing with this person: it goes too (if the setting says so)."""
        if target_id is None:
            return
        is_bot = self._is_bot(executor_id, guild.get_member(executor_id))
        if not should_clean(config["cleanup"], is_bot):
            return
        cleaned = Cleaned()
        reason = truncate(f"{REASON}: removing what {executor_id} created during the attack", 400)
        try:
            if kind == "channel_create":
                channel = guild.get_channel(target_id)
                if channel is not None and getattr(channel, "id", None) not in {
                    getattr(guild.system_channel, "id", None),
                    getattr(getattr(guild, "rules_channel", None), "id", None),
                }:
                    await self._delete(channel, reason, "channel", cleaned)
            elif kind == "role_create":
                role = guild.get_role(target_id)
                if role is not None and not role.managed and role < guild.me.top_role:
                    await self._delete(role, reason, "role", cleaned)
            elif kind == "webhook_create":
                await self._delete(await self.bot.fetch_webhook(target_id), reason, "webhook", cleaned)
        except discord.HTTPException:
            pass  # already gone, or I may not touch it
        except Exception:
            log.exception("Anti-nuke couldn't undo something created during an attack")

    # ------------------------------------------------------------------ what can be rebuilt

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        try:
            guild = channel.guild
            if not (await self.get_config(guild.id))["enabled"]:
                return
            snapshot = snapshot_channel(channel)
            if snapshot is None:
                return
            self._remember(self._deleted_channels[guild.id], channel.id, snapshot)
            await self._attach(guild.id, "channel_ids", "channels", channel.id, snapshot)
        except Exception:
            log.exception("Anti-nuke couldn't remember a deleted channel")

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        try:
            guild = role.guild
            if not (await self.get_config(guild.id))["enabled"]:
                return
            snapshot = snapshot_role(role)
            if snapshot is None:
                return
            self._remember(self._deleted_roles[guild.id], role.id, snapshot)
            await self._attach(guild.id, "role_ids", "roles", role.id, snapshot)
        except Exception:
            log.exception("Anti-nuke couldn't remember a deleted role")

    @staticmethod
    def _remember(cache: OrderedDict[int, dict], item_id: int, snapshot: dict) -> None:
        cache[item_id] = snapshot
        cache.move_to_end(item_id)
        while len(cache) > CACHE_SIZE:
            cache.popitem(last=False)

    async def _attach(self, guild_id: int, ids_key: str, snaps_key: str, item_id: int, snapshot: dict) -> None:
        """The audit-log entry can arrive before the delete event. If so, add the details to the running incident."""
        incident = await self.bot.db.get_json(guild_id, INCIDENT_KEY)
        if incident and not incident["restored"] and item_id in incident[ids_key]:
            if all(existing["id"] != item_id for existing in incident[snaps_key]):
                incident[snaps_key].append(snapshot)
                await self.bot.db.set_json(guild_id, INCIDENT_KEY, incident)

    async def _open_incident(
        self, guild: discord.Guild, executor_id: int, summary: str, config: dict[str, Any], outcome: Outcome, now: float
    ) -> dict[str, Any] | None:
        window = config["window"]
        channel_ids = self.tracker.targets(guild.id, executor_id, "channel_delete", now, window)
        role_ids = self.tracker.targets(guild.id, executor_id, "role_delete", now, window)
        if not channel_ids and not role_ids:
            return None  # nothing to rebuild; an older incident that still can be restored is kept as it is
        incident = {
            "at": int(now),
            "executor_id": executor_id,
            "summary": summary,
            "punishment": config["punishment"],
            "removed_roles": outcome.removed_roles,
            "channel_ids": channel_ids,
            "role_ids": role_ids,
            "channels": [self._deleted_channels[guild.id][i] for i in channel_ids if i in self._deleted_channels[guild.id]],
            "roles": [self._deleted_roles[guild.id][i] for i in role_ids if i in self._deleted_roles[guild.id]],
            "restored": False,
        }
        await self.bot.db.set_json(guild.id, INCIDENT_KEY, incident)
        return incident

    async def _extend_incident(self, guild: discord.Guild, executor_id: int, kind: str, target_id: int | None) -> None:
        if target_id is None:
            return
        incident = await self.bot.db.get_json(guild.id, INCIDENT_KEY)
        if not incident or incident["restored"] or incident["executor_id"] != executor_id:
            return
        ids_key, snaps_key, cache = (
            ("channel_ids", "channels", self._deleted_channels)
            if kind == "channel_delete"
            else ("role_ids", "roles", self._deleted_roles)
        )
        if target_id in incident[ids_key]:
            return
        incident[ids_key].append(target_id)
        snapshot = cache[guild.id].get(target_id)
        if snapshot is not None:
            incident[snaps_key].append(snapshot)
        await self.bot.db.set_json(guild.id, INCIDENT_KEY, incident)

    # ------------------------------------------------------------------ rebuilding

    @staticmethod
    def _overwrite_mask(guild: discord.Guild) -> int:
        """Discord only lets a bot set permissions it holds itself, and only admins may set Manage Permissions."""
        mine = guild.me.guild_permissions
        if mine.administrator:
            return mine.value
        return mine.value & ~discord.Permissions(manage_roles=True).value

    def _rebuild_overwrites(
        self, guild: discord.Guild, saved: list[dict], mapping: dict[int, int], mask: int
    ) -> tuple[dict, bool]:
        overwrites: dict = {}
        trimmed = False
        for item in saved:
            target = (
                guild.get_role(mapping.get(item["id"], item["id"]))
                if item["kind"] == "role"
                else guild.get_member(item["id"])
            )
            if target is None:
                continue
            allow, deny = item["allow"] & mask, item["deny"] & mask
            trimmed = trimmed or allow != item["allow"] or deny != item["deny"]
            overwrites[target] = discord.PermissionOverwrite.from_pair(discord.Permissions(allow), discord.Permissions(deny))
        return overwrites, trimmed

    async def _remap_settings(self, guild: discord.Guild, mapping: dict[int, int]) -> int:
        """Point this bot's own settings (mod-log, tickets, verify channel…) at the rebuilt channels and roles."""
        changed = 0
        for key in REMAP_KEYS:
            data = await self.bot.db.get_json(guild.id, key)
            if data is None:
                continue
            updated = remap_ids(data, mapping)
            if updated != data:
                await self.bot.db.set_json(guild.id, key, updated)
                changed += 1
        settings = await self.bot.db.get_settings(guild.id)
        fields = {name: mapping[settings[name]] for name in REMAP_SETTING_FIELDS if settings.get(name) in mapping}
        if fields:
            await self.bot.db.update_settings(guild.id, **fields)
            changed += len(fields)
        return changed

    async def restore(self, guild: discord.Guild) -> Rebuilt:
        """Rebuild what the latest incident deleted. Message history, webhooks and who had which role are gone for good."""
        async with self._lock(guild.id):
            incident = await self.bot.db.get_json(guild.id, INCIDENT_KEY)
            if not incident:
                raise ModError("There's nothing to restore. I only keep the details of the latest attack.")
            if incident["restored"]:
                raise ModError("The latest attack has already been restored.")
            if not incident["roles"] and not incident["channels"]:
                raise ModError(
                    "I couldn't save the details of what was deleted (the deletions were too recent for me to see them), "
                    "so there's nothing I can rebuild."
                )

            report = Rebuilt()
            mapping: dict[int, int] = {}
            mask = self._overwrite_mask(guild)

            for saved in role_restore_order(incident["roles"]):
                if guild.get_role(saved["id"]) is not None:
                    continue
                try:
                    role = await guild.create_role(
                        name=saved["name"],
                        permissions=discord.Permissions(saved["permissions"] & guild.me.guild_permissions.value),
                        colour=discord.Colour(saved["colour"]),
                        hoist=saved["hoist"],
                        mentionable=saved["mentionable"],
                        reason=f"{REASON}: rebuilding a deleted role",
                    )
                except discord.HTTPException as error:
                    report.problems.append(f"Role **{saved['name']}**: {why(error)}")
                    continue
                mapping[saved["id"]] = role.id
                report.roles += 1

            trimmed = False
            for saved in channel_restore_order(incident["channels"]):
                if guild.get_channel(saved["id"]) is not None:
                    continue
                overwrites, was_trimmed = self._rebuild_overwrites(guild, saved["overwrites"], mapping, mask)
                trimmed = trimmed or was_trimmed
                parent = guild.get_channel(mapping.get(saved["category_id"], saved["category_id"])) if saved["category_id"] else None
                parent = parent if isinstance(parent, discord.CategoryChannel) else None
                reason = f"{REASON}: rebuilding a deleted channel"
                try:
                    if saved["type"] == "category":
                        channel = await guild.create_category(saved["name"], overwrites=overwrites, reason=reason)
                    elif saved["type"] == "text":
                        channel = await guild.create_text_channel(
                            saved["name"],
                            category=parent,
                            topic=saved["topic"],
                            nsfw=saved["nsfw"],
                            slowmode_delay=saved["slowmode"],
                            overwrites=overwrites,
                            reason=reason,
                        )
                    else:
                        channel = await guild.create_voice_channel(
                            saved["name"], category=parent, user_limit=saved["user_limit"], overwrites=overwrites, reason=reason
                        )
                except discord.HTTPException as error:
                    report.problems.append(f"Channel **{saved['name']}**: {why(error)}")
                    continue
                mapping[saved["id"]] = channel.id
                report.channels += 1
            if trimmed:
                report.problems.append(
                    "Some permission settings couldn't be copied because I don't hold those permissions myself "
                    "(Discord only lets a bot pass on what it has)."
                )

            report.settings = await self._remap_settings(guild, mapping)
            incident["restored"] = True
            await self.bot.db.set_json(guild.id, INCIDENT_KEY, incident)
            return report

    # ------------------------------------------------------------------ /antinuke

    antinuke = app_commands.Group(
        name="antinuke",
        description="Stop mass deletions and mass bans by a hijacked account or rogue bot",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @staticmethod
    def _owner_only(interaction: discord.Interaction) -> None:
        if interaction.user.id != interaction.guild.owner_id:
            raise ModError(
                "Only the **server owner** can change anti-nuke. That way a hijacked admin account "
                "can't simply switch the protection off."
            )

    @antinuke.command(name="status", description="Show the anti-nuke settings and the latest incident")
    @guarded_sub("administrator", bot_perms=())
    async def antinuke_status(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        config = await self.get_config(guild.id)
        embed = discord.Embed(
            title="Anti-nuke",
            description=(
                "✅ **On.** Going over a limit means: " + PUNISHMENT_TEXT[config["punishment"]] + "."
                if config["enabled"]
                else "❌ **Off.** The server owner can turn it on with `/antinuke enable`."
            ),
            color=COLOR_SUCCESS if config["enabled"] else COLOR_INFO,
        )
        lines = [
            f"{PHRASES[kind][1].capitalize()}: **{limit}** or more"
            for kind, limit in config["limits"].items()
        ]
        embed.add_field(name=f"Limits (within {config['window']} seconds)", value="\n".join(lines), inline=False)
        embed.add_field(name="After an attack", value=f"Clean-up: {CLEAN_MODES[config['cleanup']]}.", inline=False)
        trusted = " ".join(f"<@{user_id}>" for user_id in config["trusted"]) or "nobody"
        embed.add_field(name="Trusted (never stopped)", value=truncate(trusted, 1024), inline=False)

        mine = guild.me.guild_permissions
        needs = (
            ("view_audit_log", "see what people do"),
            ("manage_roles", "remove roles / rebuild roles"),
            ("kick_members", "kick"),
            ("ban_members", "ban"),
            ("manage_channels", "rebuild channels"),
        )
        embed.add_field(
            name="My permissions",
            value="\n".join(f"{'✅' if getattr(mine, name) else '❌'} {name.replace('_', ' ').title()} — {why_}" for name, why_ in needs),
            inline=False,
        )
        incident = await self.bot.db.get_json(guild.id, INCIDENT_KEY)
        if incident:
            state = "rebuilt already" if incident["restored"] else (
                f"{len(incident['channels'])} channel(s) and {len(incident['roles'])} role(s) can be rebuilt with `/antinuke restore`"
            )
            embed.add_field(
                name="Latest incident",
                value=f"{ts(incident['at'], 'R')} — <@{incident['executor_id']}>: {incident['summary']}\n{state}",
                inline=False,
            )
        embed.set_footer(text="Only the server owner can change these settings.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @antinuke.command(name="enable", description="Turn anti-nuke on (server owner only)")
    @guarded_sub("administrator", bot_perms=())
    async def antinuke_enable(self, interaction: discord.Interaction) -> None:
        self._owner_only(interaction)
        config = await self.enable(interaction.guild)
        text = f"✅ Anti-nuke is **on**. Going over a limit means: {PUNISHMENT_TEXT[config['punishment']]}."
        if not interaction.guild.me.guild_permissions.view_audit_log:
            text += "\n⚠️ I can't see the audit log yet, so I can't notice anything. Give my role **View Audit Log**."
        await interaction.response.send_message(text + "\nSee the limits with `/antinuke status`.", ephemeral=True)

    @antinuke.command(name="disable", description="Turn anti-nuke off (server owner only)")
    @guarded_sub("administrator", bot_perms=())
    async def antinuke_disable(self, interaction: discord.Interaction) -> None:
        self._owner_only(interaction)
        config = dict(await self.get_config(interaction.guild.id))
        config["enabled"] = False
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("✅ Anti-nuke is **off**.", ephemeral=True)

    @antinuke.command(name="punishment", description="Choose what happens to someone who goes over a limit (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(action="What to do to them")
    @app_commands.choices(action=[app_commands.Choice(name=f"{name} — {text}", value=name) for name, text in PUNISHMENT_TEXT.items()])
    async def antinuke_punishment(self, interaction: discord.Interaction, action: str) -> None:
        self._owner_only(interaction)
        if action not in PUNISHMENTS:
            raise ModError("Pick one of the choices in the list.")
        config = dict(await self.get_config(interaction.guild.id))
        config["punishment"] = action
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ Going over a limit now means: {PUNISHMENT_TEXT[action]}.", ephemeral=True)

    @antinuke.command(name="limit", description="Change how many of something counts as an attack (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(kind="What to count", count="This many (or more) within the time window triggers it")
    @app_commands.choices(kind=[app_commands.Choice(name=PHRASES[kind][1].capitalize(), value=kind) for kind in DEFAULT_LIMITS])
    async def antinuke_limit(
        self, interaction: discord.Interaction, kind: str, count: app_commands.Range[int, MIN_LIMIT, MAX_LIMIT]
    ) -> None:
        self._owner_only(interaction)
        if kind not in DEFAULT_LIMITS:
            raise ModError("Pick one of the choices in the list.")
        config = dict(await self.get_config(interaction.guild.id))
        config["limits"] = {**config["limits"], kind: count}
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(
            f"✅ **{count}** or more {PHRASES[kind][1]} within {config['window']} seconds now counts as an attack.", ephemeral=True
        )

    @antinuke.command(name="window", description="Change the time span the limits are counted over (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(seconds="Seconds (10 to 600)")
    async def antinuke_window(self, interaction: discord.Interaction, seconds: app_commands.Range[int, MIN_WINDOW, MAX_WINDOW]) -> None:
        self._owner_only(interaction)
        config = dict(await self.get_config(interaction.guild.id))
        config["window"] = seconds
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ Limits are now counted over **{seconds}** seconds.", ephemeral=True)

    @antinuke.command(name="trust", description="Never stop this person or bot (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(user="A person or bot that is allowed to do a lot, such as a trusted management bot")
    async def antinuke_trust(self, interaction: discord.Interaction, user: discord.User) -> None:
        self._owner_only(interaction)
        config = dict(await self.get_config(interaction.guild.id))
        if user.id in config["trusted"]:
            raise ModError(f"{user.mention} is already trusted.")
        config["trusted"] = [*config["trusted"], user.id]
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(
            f"✅ {user.mention} will never be stopped by anti-nuke. Be careful: if their account is hijacked, nothing will stop them.",
            ephemeral=True,
        )

    @antinuke.command(name="untrust", description="Stop trusting this person or bot (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(user="Who to stop trusting")
    async def antinuke_untrust(self, interaction: discord.Interaction, user: discord.User) -> None:
        self._owner_only(interaction)
        config = dict(await self.get_config(interaction.guild.id))
        if user.id not in config["trusted"]:
            raise ModError(f"{user.mention} wasn't trusted.")
        config["trusted"] = [user_id for user_id in config["trusted"] if user_id != user.id]
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ {user.mention} is no longer trusted.", ephemeral=True)

    @antinuke.command(name="cleanup", description="Choose whether I delete what an attacker created (owner only)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(mode="What to do with the channels, roles and webhooks they made")
    @app_commands.choices(mode=[app_commands.Choice(name=f"{name} — {text}", value=name) for name, text in CLEAN_MODES.items()])
    async def antinuke_cleanup(self, interaction: discord.Interaction, mode: str) -> None:
        self._owner_only(interaction)
        if mode not in CLEAN_MODES:
            raise ModError("Pick one of the choices in the list.")
        config = dict(await self.get_config(interaction.guild.id))
        config["cleanup"] = mode
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message(f"✅ After an attack I will {CLEAN_MODES[mode]}.", ephemeral=True)

    @antinuke.command(name="clean", description="Delete the channels, roles, webhooks and integrations a bot or person made (owner only)")
    @guarded_sub("administrator", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(user="The rogue bot or person whose leftovers should go (looks back one day)")
    async def antinuke_clean(self, interaction: discord.Interaction, user: discord.User) -> None:
        self._owner_only(interaction)
        guild = interaction.guild
        if user.id == guild.owner_id or user.id == self.bot.user.id:
            raise ModError("I won't delete what the server owner or I made.")
        prompt = (
            f"**Delete everything {user.mention} created in the last day?**\n"
            "• Channels, roles and webhooks they made (from the audit log), and — for a bot — its integrations.\n"
            "• Channels that are needed by Discord (rules, updates), roles above mine and categories that still hold "
            "other channels are left alone.\n"
            "• **Messages inside deleted channels can't come back.**"
        )
        if not await ask_confirmation(interaction, prompt, timeout=60):
            return
        await interaction.edit_original_response(content="⏳ Cleaning up…", view=None)
        member = guild.get_member(user.id)
        cleaned = await self._clean_up(guild, user.id, is_bot=bool(user.bot), lookback=BOT_LOOKBACK_SECONDS)
        if not (cleaned.total or cleaned.kept or cleaned.problems):
            text = f"Nothing to clean: I found no channels, roles, webhooks or integrations made by {user.mention} in the last day."
        else:
            text = self._cleanup_text(cleaned)
        if member is not None and cleaned.total:
            text += f"\n{user.mention} is still in the server. Remove or ban them yourself if you want them gone."
        await interaction.edit_original_response(content=truncate(text, 1900), view=None)

    @antinuke.command(name="restore", description="Rebuild the channels and roles deleted in the latest attack (owner only)")
    @guarded_sub("administrator", bot_perms=("manage_channels", "manage_roles"))
    async def antinuke_restore(self, interaction: discord.Interaction) -> None:
        self._owner_only(interaction)
        incident = await self.bot.db.get_json(interaction.guild.id, INCIDENT_KEY)
        if not incident or incident["restored"]:
            raise ModError("There's nothing to restore. I only keep the details of the latest attack, and only once.")
        prompt = (
            f"**Rebuild what was deleted?** ({incident['summary']})\n"
            f"I'll make **{len(incident['channels'])}** channel(s) and **{len(incident['roles'])}** role(s) again with their old "
            "names, topics and permissions.\n"
            "• **Not** coming back: messages, pins, webhooks, and who had which role. Channel and role IDs change.\n"
            "• I'll point my own settings (mod-log, tickets, verify channel…) at the new channels."
        )
        if not await ask_confirmation(interaction, prompt, timeout=60):
            return
        await interaction.edit_original_response(content="⏳ Rebuilding…", view=None)
        report = await self.restore(interaction.guild)
        lines = [f"✅ Rebuilt **{report.channels}** channel(s) and **{report.roles}** role(s)."]
        if report.settings:
            lines.append(f"I updated {report.settings} of my own setting(s) to use the new channels and roles.")
        lines.append("Button panels (tickets, verify…) lived in the deleted messages: run `/setup` to post them again.")
        lines += [f"⚠️ {problem}" for problem in report.problems]
        await interaction.edit_original_response(content=truncate("\n".join(lines), 1900), view=None)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(AntiNuke(bot))
