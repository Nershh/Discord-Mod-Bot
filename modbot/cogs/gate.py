from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ranks
from ..gate_engine import (
    GATE_KEY,
    KEEP_VISIBLE,
    VERIFY_CHANNEL,
    applied_for,
    eta_text,
    gate_active,
    needs_grant,
    pick_batch,
    remember_original,
    restore_values,
    should_give_up,
)
from ..ui import ask_confirmation
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_SUCCESS, COLOR_WARN, ModError, guarded_sub, truncate, ts
from .setup import why
from .welcome import VERIFY_KEY

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

REASON = "Verification gate"
SECONDS_PER_MEMBER = 1.0  # Discord lets a bot change about one member's roles per second


@dataclass
class Begun:
    """What `Gate.begin` did, in words the person who asked can read."""

    started: bool
    text: str


class Gate(commands.Cog):
    """New members see only the #verify channel until they press the Verify button.

    It works with roles, not with per-channel edits: everybody who is already here gets the **Member** role,
    then "View Channels" is moved from @everyone to Member. Channels created later are hidden from new
    members automatically, and channels that were already private stay private.
    """

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}
        self._failed: dict[int, set[int]] = defaultdict(set)  # members I couldn't give the role to (this run)
        self._tally: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # [successes, failures] this run
        self._warned: set[int] = set()  # servers already told that the verify channel is gone

    async def cog_load(self) -> None:
        self.hand_out.start()

    async def cog_unload(self) -> None:
        self.hand_out.cancel()

    # ------------------------------------------------------------------ state

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def _state(self, guild_id: int) -> dict[str, Any] | None:
        return await self.bot.db.get_json(guild_id, GATE_KEY)

    async def _save(self, guild_id: int, state: dict[str, Any]) -> None:
        await self.bot.db.set_json(guild_id, GATE_KEY, state)

    def _forget(self, guild_id: int) -> None:
        self._failed.pop(guild_id, None)
        self._tally.pop(guild_id, None)
        self._warned.discard(guild_id)

    async def _announce(self, guild: discord.Guild, embed: discord.Embed) -> None:
        await self.bot.actions.send_modlog(guild, embed)

    # ------------------------------------------------------------------ looking at the server

    @staticmethod
    def _joined(member: discord.Member) -> float | None:
        return member.joined_at.timestamp() if member.joined_at else None

    def _to_grant(self, guild: discord.Guild, role: discord.Role, started_at: float) -> list[int]:
        """IDs of the members the hand-out still has to give the role to."""
        return [
            member.id
            for member in guild.members
            if needs_grant(
                has_role=role in member.roles, is_bot=member.bot, joined_at=self._joined(member), started_at=started_at
            )
        ]

    @staticmethod
    def _problems(guild: discord.Guild, state: dict[str, Any]) -> list[str]:
        """Things that are wrong right now, found without asking Discord anything."""
        problems: list[str] = []
        role = guild.get_role(state["role_id"])
        channel = guild.get_channel(state["channel_id"])
        if role is None:
            problems.append("The Member role no longer exists.")
        if not isinstance(channel, discord.TextChannel):
            problems.append("The verify channel no longer exists, so new members can't verify.")
        if state["state"] != "on":
            return problems
        if guild.default_role.permissions.view_channel:
            problems.append("@everyone can see channels again (someone switched **View Channels** back on).")
        if role is not None and not role.permissions.view_channel:
            problems.append("The Member role has lost **View Channels**, so verified members can't see anything.")
        if isinstance(channel, discord.TextChannel) and not channel.permissions_for(guild.default_role).view_channel:
            problems.append(f"New members can't see {channel.mention} any more, so they can't press the button.")
        return problems

    async def _ready_to_start(
        self, guild: discord.Guild, *, fresh: bool = True
    ) -> tuple[discord.Role, discord.TextChannel, dict[str, Any]]:
        """The Member role, the verify channel and the stored settings, or a ModError saying what is missing.

        `fresh` is False when the gate has already been started: then @everyone not seeing channels is expected."""
        config = await self.bot.db.get_json(guild.id, VERIFY_KEY)
        if not config:
            raise ModError(
                "There's no Verify button yet. Run `/setup` (it builds a #verify channel with the button) "
                "or `/config verification setup` first."
            )
        role = guild.get_role(config["role_id"])
        if role is None:
            raise ModError("The Member role was deleted. Run `/setup` (or `/config verification setup`) to make a new one.")
        channel = guild.get_channel(config.get("channel_id") or 0)
        if not isinstance(channel, discord.TextChannel):
            raise ModError(
                "I don't know which channel holds the Verify button. Run `/setup` or `/config verification setup` again."
            )
        if await ranks.cannot_hand_out(guild, role):
            raise ModError(
                f"{role.mention} is above my highest role (or is a special role), so I can't hand it out. "
                "Move my role higher in Server Settings → Roles."
            )
        if fresh and not guild.default_role.permissions.view_channel:
            raise ModError(
                "@everyone already can't see channels on this server, so you already use roles to control access. "
                "The gate isn't needed (and would show every channel to the Member role)."
            )
        mine = guild.me.guild_permissions
        for needed, label in (("manage_roles", "Manage Roles"), ("view_channel", "View Channels")):
            if not getattr(mine, needed):
                raise ModError(f"I need the **{label}** permission for this. Re-invite me with the link in the README.")
        message_id = config.get("message_id")
        if message_id:
            try:
                await channel.fetch_message(message_id)
            except discord.NotFound:
                raise ModError(
                    f"The Verify button message in {channel.mention} was deleted. "
                    "Run `/setup` (or `/config verification setup`) to post it again, then try again."
                ) from None
            except discord.HTTPException:
                pass  # can't check right now; the gate itself is still safe to start
        return role, channel, config

    # ------------------------------------------------------------------ switching on

    async def begin(self, guild: discord.Guild) -> Begun:
        """Start the gate (or report on it if it is already running). Raises ModError when it can't start."""
        async with self._lock(guild.id):
            return await self._begin(guild)

    async def _begin(self, guild: discord.Guild) -> Begun:
        state = await self._state(guild.id)
        role, channel, _ = await self._ready_to_start(guild, fresh=state is None)

        if state is not None:
            if state["role_id"] != role.id or state["channel_id"] != channel.id:
                raise ModError(
                    "The gate was started with a different Member role or verify channel than the button uses now. "
                    "Run `/gate off`, then `/gate on` again."
                )
            if state["state"] == "granting":
                remaining = len(self._to_grant(guild, role, state["started_at"]))
                return Begun(False, f"⏳ The gate is already starting: {self._progress(state, remaining)}")
            if not self._problems(guild, state):
                return Begun(False, "The gate is already on. See `/gate status`.")
            await self._apply_lock(guild, state, role, channel)
            return Begun(True, "🔒 Something had been changed by hand, so I put the gate back the way it was.")

        now = int(time.time())
        mine = guild.me.guild_permissions
        settable = [name for name in VERIFY_CHANNEL if getattr(mine, name)]
        overwrite = channel.overwrites_for(guild.default_role)
        state = {
            "state": "granting",
            "role_id": role.id,
            "channel_id": channel.id,
            "started_at": now,
            "granted": 0,
            "failed": 0,
            "locked_at": None,
            "saved": {  # what to put back on /gate off
                "everyone": {"view_channel": bool(guild.default_role.permissions.view_channel)},
                "verified": {"view_channel": bool(role.permissions.view_channel)},
                "channel": {name: getattr(overwrite, name) for name in settable},
            },
            "keep": {},
        }
        await self._save(guild.id, state)
        self._forget(guild.id)
        remaining = len(self._to_grant(guild, role, now))
        if remaining:
            text = (
                f"🔒 Starting the gate. I'm giving {role.mention} to the **{remaining}** people already here "
                f"({eta_text(remaining, SECONDS_PER_MEMBER)}). When that's done, everything except {channel.mention} "
                "is hidden from anyone without it. Follow along with `/gate status`."
            )
        else:
            text = f"🔒 Starting the gate. Nobody needs {role.mention} yet, so it switches on in a few seconds."
        return Begun(True, text)

    @staticmethod
    def _progress(state: dict[str, Any], remaining: int) -> str:
        done = state["granted"]
        text = f"**{done}** given the Member role so far, **{remaining}** to go ({eta_text(remaining, SECONDS_PER_MEMBER)})."
        if state["failed"]:
            text += f" I couldn't give it to {state['failed']} member(s)."
        return text

    # ------------------------------------------------------------------ the background hand-out

    @tasks.loop(seconds=5)
    async def hand_out(self) -> None:
        for guild_id in await self.bot.db.guilds_with_key(GATE_KEY):
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            try:
                async with self._lock(guild_id):
                    state = await self._state(guild_id)
                    if state and state["state"] == "granting":
                        await self._advance(guild, state)
            except Exception:
                log.exception("Verification gate failed in guild %s", guild_id)

    @hand_out.before_loop
    async def _before_hand_out(self) -> None:
        await self.bot.wait_until_ready()

    async def _advance(self, guild: discord.Guild, state: dict[str, Any]) -> None:
        """One round: give the role to the next few members, or finish when nobody is left."""
        role = guild.get_role(state["role_id"])
        if role is None:
            await self._abort(guild, state, "The Member role was deleted before I finished.")
            return

        skip = self._failed[guild.id]
        batch = pick_batch(self._to_grant(guild, role, state["started_at"]), skip)
        if not batch:
            await self._finish(guild, state, role)
            return

        tally = self._tally[guild.id]
        for user_id in batch:
            member = guild.get_member(user_id)
            if member is None:
                continue  # left the server meanwhile
            try:
                await member.add_roles(role, reason=REASON)
            except discord.NotFound:
                continue
            except discord.HTTPException as error:
                log.warning("Gate: couldn't give %s to %s in guild %s: %s", role.id, user_id, guild.id, error)
                skip.add(user_id)
                tally[1] += 1
            else:
                tally[0] += 1
                state["granted"] += 1
            if should_give_up(*tally):
                await self._abort(
                    guild,
                    state,
                    "I can't give out the Member role at all (is my role above it, and do I have Manage Roles?).",
                )
                return
        state["failed"] = len(skip)
        await self._save(guild.id, state)

    async def _finish(self, guild: discord.Guild, state: dict[str, Any], role: discord.Role) -> None:
        channel = guild.get_channel(state["channel_id"])
        if not isinstance(channel, discord.TextChannel):
            await self._abort(guild, state, "The verify channel was deleted before I finished.")
            return
        try:
            await self._apply_lock(guild, state, role, channel)
        except discord.HTTPException as error:
            await self._abort(guild, state, f"Discord refused a change: {why(error)}")
            return
        except ModError as error:
            await self._abort(guild, state, str(error))
            return

        state["state"] = "on"
        state["locked_at"] = int(time.time())
        state["failed"] = len(self._failed[guild.id])
        await self._save(guild.id, state)

        lines = [
            f"Gave {role.mention} to **{state['granted']}** member(s).",
            f"Everything except {channel.mention} is now hidden from anyone without it.",
            "Turn it off again any time with `/gate off`.",
        ]
        if state["failed"]:
            lines.insert(1, f"⚠️ I couldn't give it to **{state['failed']}** member(s). They can press the button themselves.")
        await self._announce(
            guild,
            discord.Embed(
                title="🔒 Verification gate is ON",
                description="\n".join(lines),
                color=COLOR_SUCCESS,
                timestamp=discord.utils.utcnow(),
            ),
        )

    async def _abort(self, guild: discord.Guild, state: dict[str, Any], reason: str) -> None:
        """Something went wrong: put everything back and say so."""
        problems = await self._restore(guild, state)
        await self.bot.db.delete_json(guild.id, GATE_KEY)
        self._forget(guild.id)
        lines = [reason, "I put every setting back, so nobody is locked out. Nothing else was changed."]
        lines += [f"⚠️ {problem}" for problem in problems]
        await self._announce(
            guild,
            discord.Embed(
                title="⚠️ The verification gate did not switch on",
                description=truncate("\n".join(lines), 3500),
                color=COLOR_WARN,
                timestamp=discord.utils.utcnow(),
            ),
        )

    # ------------------------------------------------------------------ changing permissions

    def _capture_channel(self, guild: discord.Guild, channel: discord.TextChannel, wanted: dict[str, bool]) -> dict:
        """What @everyone's overwrite says about the permissions I'm about to set (only those I'm allowed to set)."""
        mine = guild.me.guild_permissions
        overwrite = channel.overwrites_for(guild.default_role)
        return {name: getattr(overwrite, name) for name in wanted if getattr(mine, name)}

    async def _set_visible(
        self, guild: discord.Guild, channel: discord.TextChannel, saved: dict, wanted: dict[str, bool]
    ) -> None:
        applied = applied_for(saved, wanted)
        overwrite = channel.overwrites_for(guild.default_role)
        if all(getattr(overwrite, name) is value for name, value in applied.items()):
            return
        if not channel.permissions_for(guild.me).manage_roles:
            raise ModError(f"I need the **Manage Permissions** permission in {channel.mention}.")
        overwrite.update(**applied)
        await channel.set_permissions(guild.default_role, overwrite=overwrite, reason=REASON)

    async def _apply_lock(
        self, guild: discord.Guild, state: dict[str, Any], role: discord.Role, channel: discord.TextChannel
    ) -> None:
        """Hide everything from people without the Member role. Every step is safe to repeat.

        The order matters: Member can see channels first, the verify channel stays visible, and only then is
        View Channels taken away from @everyone.
        """
        me = guild.me
        if role not in me.roles:
            await me.add_roles(role, reason=REASON)  # I must keep seeing the channels I post in

        if not role.permissions.view_channel:
            permissions = role.permissions
            permissions.update(view_channel=True)
            await role.edit(permissions=permissions, reason=REASON)

        await self._set_visible(guild, channel, state["saved"]["channel"], VERIFY_CHANNEL)
        for channel_id, saved in state["keep"].items():
            kept = guild.get_channel(int(channel_id))
            if isinstance(kept, discord.TextChannel):
                await self._set_visible(guild, kept, saved, KEEP_VISIBLE)

        if guild.default_role.permissions.view_channel:
            permissions = guild.default_role.permissions
            permissions.update(view_channel=False)
            await guild.default_role.edit(permissions=permissions, reason=REASON)

    async def _restore_role(
        self, role: discord.Role | None, saved: dict, applied: dict, label: str, problems: list[str]
    ) -> None:
        if role is None:
            return
        current = {name: bool(getattr(role.permissions, name)) for name in saved}
        todo = {name: value for name, value in restore_values(saved, applied, current).items() if current[name] != value}
        if not todo:
            return
        permissions = role.permissions
        permissions.update(**todo)
        try:
            await role.edit(permissions=permissions, reason=REASON)
        except discord.HTTPException as error:
            problems.append(f"Couldn't put {label} back: {why(error)}")

    async def _restore_channel(
        self, guild: discord.Guild, channel: Any, saved: dict, applied: dict, problems: list[str]
    ) -> None:
        if channel is None:
            return
        overwrite = channel.overwrites_for(guild.default_role)
        current = {name: getattr(overwrite, name) for name in saved}
        todo = {name: value for name, value in restore_values(saved, applied, current).items() if current[name] != value}
        if not todo:
            return
        overwrite.update(**todo)
        try:
            await channel.set_permissions(
                guild.default_role, overwrite=None if overwrite.is_empty() else overwrite, reason=REASON
            )
        except discord.HTTPException as error:
            problems.append(f"Couldn't put the permissions of {channel.mention} back: {why(error)}")

    async def _restore(self, guild: discord.Guild, state: dict[str, Any]) -> list[str]:
        """Undo the gate. Returns problems; each setting is only put back if nobody changed it again meanwhile."""
        problems: list[str] = []
        saved = state["saved"]
        # @everyone first, so nobody is ever locked out part-way through.
        await self._restore_role(
            guild.default_role, saved["everyone"], {"view_channel": False}, "View Channels for @everyone", problems
        )
        channel = guild.get_channel(state["channel_id"])
        await self._restore_channel(guild, channel, saved["channel"], applied_for(saved["channel"], VERIFY_CHANNEL), problems)
        for channel_id, kept_saved in state["keep"].items():
            await self._restore_channel(
                guild, guild.get_channel(int(channel_id)), kept_saved, applied_for(kept_saved, KEEP_VISIBLE), problems
            )
        await self._restore_role(
            guild.get_role(state["role_id"]), saved["verified"], {"view_channel": True}, "the Member role's permissions", problems
        )
        return problems

    async def stop(self, guild: discord.Guild) -> list[str] | None:
        """Switch the gate off. Returns the problems met (maybe none), or None if it wasn't on."""
        async with self._lock(guild.id):
            state = await self._state(guild.id)
            if state is None:
                return None
            problems = await self._restore(guild, state)
            await self.bot.db.delete_json(guild.id, GATE_KEY)
            self._forget(guild.id)
            return problems

    # ------------------------------------------------------------------ events

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        """Bots are let through (an admin had to add them); people have to press the button."""
        if not member.bot:
            return
        state = await self._state(member.guild.id)
        if not gate_active(state):
            return
        role = member.guild.get_role(state["role_id"])
        if role is None:
            return
        try:
            await member.add_roles(role, reason=f"{REASON}: bots are let through")
        except discord.HTTPException:
            log.warning("Gate: couldn't give the Member role to the new bot %s in guild %s", member.id, member.guild.id)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        """Deleting the Member role would hide every channel from every member, so the gate switches itself off."""
        guild = role.guild
        state = await self._state(guild.id)
        if not gate_active(state) or state["role_id"] != role.id:
            return
        async with self._lock(guild.id):
            state = await self._state(guild.id)
            if not gate_active(state):
                return
            problems = await self._restore(guild, state)
            await self.bot.db.delete_json(guild.id, GATE_KEY)
            self._forget(guild.id)
        lines = [
            "The **Member** role was deleted, which would have hidden every channel from every member.",
            "So I switched the gate off and put the permissions back.",
            "To use the gate again: run `/setup` (it makes a new Member role), then `/gate on`.",
        ]
        lines += [f"⚠️ {problem}" for problem in problems]
        await self._announce(
            guild,
            discord.Embed(
                title="⚠️ Verification gate switched off",
                description="\n".join(lines),
                color=COLOR_WARN,
                timestamp=discord.utils.utcnow(),
            ),
        )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        guild = channel.guild
        state = await self._state(guild.id)
        if not gate_active(state):
            return
        if str(channel.id) in state["keep"]:
            state["keep"].pop(str(channel.id))
            await self._save(guild.id, state)
        if channel.id == state["channel_id"] and guild.id not in self._warned:
            self._warned.add(guild.id)
            await self._announce(
                guild,
                discord.Embed(
                    title="⚠️ The verify channel was deleted",
                    description=(
                        "New members can't see anything now, and can't verify. "
                        "Run `/setup` to make a new #verify channel, then `/gate off` and `/gate on`. "
                        "(Or `/gate off` to open the server up again.)"
                    ),
                    color=COLOR_DANGER,
                    timestamp=discord.utils.utcnow(),
                ),
            )

    # ------------------------------------------------------------------ /gate

    gate = app_commands.Group(
        name="gate",
        description="Hide the server from new members until they press the Verify button",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @gate.command(name="on", description="New members see only #verify until they press the Verify button")
    @guarded_sub("administrator", bot_perms=())
    async def gate_on(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if await self._state(guild.id) is not None:
            result = await self.begin(guild)  # already running or on: reports, or repairs what was changed by hand
            await interaction.response.send_message(result.text, ephemeral=True)
            return

        role, channel, _ = await self._ready_to_start(guild)
        waiting = len(self._to_grant(guild, role, time.time()))
        prompt = (
            "**Turn on the verification gate?**\n"
            f"• First I give {role.mention} to the **{waiting}** people already here "
            f"({eta_text(waiting, SECONDS_PER_MEMBER)}), so nobody is locked out.\n"
            f"• Then every channel is hidden from anyone without {role.mention}. New members see only {channel.mention} "
            "until they press its button.\n"
            "• Channels that are already private stay private. Nothing is deleted.\n"
            "• Undo all of it any time with `/gate off`."
        )
        if not await ask_confirmation(interaction, prompt, timeout=60):
            return
        result = await self.begin(guild)
        await interaction.edit_original_response(content=result.text, view=None)

    @gate.command(name="off", description="Turn the gate off: everyone can see the channels again")
    @guarded_sub("administrator", bot_perms=())
    async def gate_off(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        problems = await self.stop(interaction.guild)
        if problems is None:
            raise ModError("The gate isn't on.")
        text = "✅ The gate is off. Channels look the way they did before. Members keep the Member role."
        if problems:
            text += "\n" + "\n".join(f"⚠️ {problem}" for problem in problems)
        await interaction.followup.send(text, ephemeral=True)

    @gate.command(name="status", description="Show whether the gate is on and what is wrong with it, if anything")
    @guarded_sub("administrator", bot_perms=())
    async def gate_status(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        state = await self._state(guild.id)
        if state is None:
            embed = discord.Embed(
                title="Verification gate",
                description="The gate is **off**. Turn it on with `/gate on`.",
                color=COLOR_INFO,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        role = guild.get_role(state["role_id"])
        channel = guild.get_channel(state["channel_id"])
        problems = self._problems(guild, state)
        if isinstance(channel, discord.TextChannel) and state["state"] == "on":
            config = await self.bot.db.get_json(guild.id, VERIFY_KEY) or {}
            if config.get("message_id"):
                try:
                    await channel.fetch_message(config["message_id"])
                except discord.NotFound:
                    problems.append("The Verify button message was deleted. Run `/config verification setup` to post it again.")
                except discord.HTTPException:
                    pass

        if state["state"] == "granting" and role is not None:
            remaining = len(self._to_grant(guild, role, state["started_at"]))
            title, description = "Verification gate — starting", "⏳ " + self._progress(state, remaining)
        elif problems:
            title, description = "Verification gate — needs attention", "🔒 The gate is on, but something is wrong."
        else:
            title, description = "Verification gate", f"🔒 The gate is **on** (since {ts(state['locked_at'], 'R')})."
        embed = discord.Embed(
            title=title, description=description, color=COLOR_WARN if problems else COLOR_INFO
        )
        embed.add_field(name="Member role", value=role.mention if role else "⚠️ deleted")
        embed.add_field(name="Verify channel", value=channel.mention if channel else "⚠️ deleted")
        embed.add_field(name="Given the role", value=str(state["granted"]))
        if problems:
            embed.add_field(name="Problems", value=truncate("\n".join(f"⚠️ {p}" for p in problems), 1024), inline=False)
        if state["state"] == "on":
            visible = [
                c.mention
                for c in guild.channels
                if not isinstance(c, discord.CategoryChannel) and c.permissions_for(guild.default_role).view_channel
            ]
            embed.add_field(
                name="Still visible without verifying",
                value=truncate(", ".join(visible[:15]) + (f" and {len(visible) - 15} more" if len(visible) > 15 else ""), 1024)
                if visible
                else "Nothing",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @gate.command(name="keep", description="Let people who haven't verified see a channel (such as #rules)")
    @guarded_sub("administrator", bot_perms=())
    @app_commands.describe(
        channel="The channel to show (or stop showing) to people who haven't verified",
        visible="True to show it to everyone, False to hide it again",
    )
    async def gate_keep(self, interaction: discord.Interaction, channel: discord.TextChannel, visible: bool = True) -> None:
        guild = interaction.guild
        async with self._lock(guild.id):
            state = await self._state(guild.id)
            if not gate_active(state):
                raise ModError("The gate isn't on. Turn it on with `/gate on` first.")
            if channel.id == state["channel_id"]:
                raise ModError(f"{channel.mention} is the verify channel; it always stays visible.")
            key = str(channel.id)
            problems: list[str] = []

            if visible:
                if not channel.permissions_for(guild.me).manage_roles:
                    raise ModError(f"I need the **Manage Permissions** permission in {channel.mention}.")
                saved = remember_original(state["keep"].get(key), self._capture_channel(guild, channel, KEEP_VISIBLE))
                state["keep"][key] = saved
                await self._save(guild.id, state)
                try:
                    await self._set_visible(guild, channel, saved, KEEP_VISIBLE)
                except discord.HTTPException as error:
                    raise ModError(f"Discord refused: {why(error)}") from None
                text = f"✅ People who haven't verified can now read {channel.mention}."
                if channel.permissions_for(guild.default_role).send_messages:
                    text += (
                        "\nHeads-up: they can also write there. If you don't want that, deny **Send Messages** "
                        "for @everyone in the channel's permissions."
                    )
            else:
                if key not in state["keep"]:
                    raise ModError(
                        f"I haven't made {channel.mention} visible, so there's nothing to undo. "
                        "(If it is visible anyway, its own permissions allow @everyone to see it.)"
                    )
                saved = state["keep"].pop(key)
                await self._restore_channel(guild, channel, saved, applied_for(saved, KEEP_VISIBLE), problems)
                await self._save(guild.id, state)
                text = f"✅ {channel.mention} is hidden from people who haven't verified again."
                if problems:
                    text += "\n" + "\n".join(f"⚠️ {problem}" for problem in problems)
        await interaction.response.send_message(text, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Gate(bot))
