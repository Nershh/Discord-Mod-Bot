from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..actions import ActionResult, action_label, case_embed
from ..ui import build_pages, send_paged
from ..utils import (
    COLOR_INFO,
    COLOR_NEUTRAL,
    DEFAULT_REASON,
    MAX_DURATION_SECONDS,
    MAX_TIMEOUT_SECONDS,
    ModError,
    ensure_actionable,
    format_duration,
    guarded,
    guarded_sub,
    require_duration,
    role_error,
    truncate,
    ts,
)

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

Reason = app_commands.Range[str, 1, 512]


def _result_embed(result: ActionResult, target: discord.abc.Snowflake, moderator: discord.abc.Snowflake) -> discord.Embed:
    embed = case_embed(result.case, target, moderator)
    if result.dm_sent is True:
        embed.set_footer(text="The user was notified by DM.")
    elif result.dm_sent is False:
        embed.set_footer(text="Couldn't DM the user (their DMs are closed).")
    if result.auto_case is not None:
        embed.add_field(
            name="Automatic follow-up",
            value=f"Warning threshold reached → {action_label(result.auto_case.action)} (case #{result.auto_case.case_number})",
            inline=False,
        )
    return embed


def _case_line(case) -> str:
    line = f"`#{case.case_number}` {action_label(case.action)} · {ts(case.created_at, 'd')} · by <@{case.moderator_id}>"
    if case.action == "warn" and not case.active:
        line += " · *removed*"
    return f"{line}\n└ {truncate(case.reason or DEFAULT_REASON, 140)}"


class Moderation(commands.Cog):
    """Core moderation commands, case tracking, notes and channel controls."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._ban_cache: dict[int, tuple[float, list[discord.BanEntry]]] = {}

    async def cog_load(self) -> None:
        self.expire_tempbans.start()

    async def cog_unload(self) -> None:
        self.expire_tempbans.cancel()

    @tasks.loop(seconds=30)
    async def expire_tempbans(self) -> None:
        try:
            await self.bot.actions.process_expired_tempbans()
        except Exception:
            log.exception("Failed while processing expired temporary bans")

    @expire_tempbans.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    # ================================================================== warnings

    @app_commands.command(name="warn", description="Warn a member")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(member="Who to warn", reason="Why they're being warned")
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: Reason) -> None:
        ensure_actionable(interaction, member, bot_acts=False)
        await interaction.response.defer()
        result = await self.bot.actions.warn(interaction.guild, member, interaction.user, reason)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    @app_commands.command(name="warnings", description="List a member's warnings")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(member="Whose warnings to show", show_removed="Include warnings that were removed or expired")
    async def warnings(self, interaction: discord.Interaction, member: discord.User, show_removed: bool = False) -> None:
        settings = await self.bot.db.get_settings(interaction.guild.id)
        days = settings["warn_expiry_days"]
        since = int(time.time()) - days * 86400 if days and not show_removed else None
        warns = await self.bot.db.get_user_warnings(
            interaction.guild.id, member.id, since=since, only_active=not show_removed
        )
        pages = build_pages(
            f"Warnings for {member}",
            [_case_line(case) for case in warns],
            empty="No warnings on record. 🎉",
            color=COLOR_INFO,
            footer=f"{len(warns)} warning(s)",
        )
        await send_paged(interaction, pages)

    @app_commands.command(name="delwarn", description="Remove a warning by its case number")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(case_number="The case number of the warning")
    async def delwarn(self, interaction: discord.Interaction, case_number: app_commands.Range[int, 1]) -> None:
        case = await self.bot.db.get_case(interaction.guild.id, case_number)
        if case is None or case.action != "warn":
            raise ModError(f"Case #{case_number} doesn't exist or isn't a warning.")
        if not case.active:
            raise ModError(f"Warning #{case_number} was already removed.")
        await self.bot.db.set_case_active(interaction.guild.id, case_number, False)
        await interaction.response.send_message(f"✅ Removed warning **#{case_number}** from <@{case.user_id}>.")

    @app_commands.command(name="clearwarnings", description="Remove all of a member's active warnings")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(member="Whose warnings to clear")
    async def clearwarnings(self, interaction: discord.Interaction, member: discord.User) -> None:
        count = await self.bot.db.clear_warnings(interaction.guild.id, member.id)
        if not count:
            raise ModError(f"{member} has no active warnings.")
        await interaction.response.send_message(f"✅ Cleared **{count}** warning(s) for {member.mention}.")

    # ================================================================== timeouts

    @app_commands.command(name="timeout", description="Time a member out (they can't talk, react or join voice)")
    @guarded("moderate_members")
    @app_commands.describe(member="Who to time out", duration="e.g. 10m, 2h, 1d, 1w (max 28 days)", reason="Why")
    async def timeout(
        self, interaction: discord.Interaction, member: discord.Member, duration: str, reason: Reason = DEFAULT_REASON
    ) -> None:
        seconds = require_duration(duration, MAX_TIMEOUT_SECONDS)
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.timeout(interaction.guild, member, interaction.user, reason, seconds)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    @app_commands.command(name="untimeout", description="Remove a member's timeout")
    @guarded("moderate_members")
    @app_commands.describe(member="Who to release", reason="Why")
    async def untimeout(
        self, interaction: discord.Interaction, member: discord.Member, reason: Reason = DEFAULT_REASON
    ) -> None:
        if not member.is_timed_out():
            raise ModError(f"{member} isn't timed out.")
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.untimeout(interaction.guild, member, interaction.user, reason)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    # ================================================================== kick / ban

    @app_commands.command(name="kick", description="Kick a member from the server")
    @guarded("kick_members")
    @app_commands.describe(member="Who to kick", reason="Why")
    async def kick(self, interaction: discord.Interaction, member: discord.Member, reason: Reason = DEFAULT_REASON) -> None:
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.kick(interaction.guild, member, interaction.user, reason)
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    @app_commands.command(name="ban", description="Ban a user from the server")
    @guarded("ban_members")
    @app_commands.describe(user="Who to ban", reason="Why", delete_days="Days of their messages to delete (0-7)")
    async def ban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        reason: Reason = DEFAULT_REASON,
        delete_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        target = interaction.guild.get_member(user.id) or user
        ensure_actionable(interaction, target)
        await interaction.response.defer()
        result = await self.bot.actions.ban(
            interaction.guild, target, interaction.user, reason, delete_seconds=delete_days * 86400
        )
        await interaction.followup.send(embed=_result_embed(result, target, interaction.user))

    @app_commands.command(name="banid", description="Ban someone by user ID (works even if they aren't in the server)")
    @guarded("ban_members")
    @app_commands.describe(user_id="The user's numeric ID", reason="Why", delete_days="Days of their messages to delete (0-7)")
    async def banid(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: Reason = DEFAULT_REASON,
        delete_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        if not user_id.strip().isdigit():
            raise ModError("That doesn't look like a user ID. It should be a long number.")
        await interaction.response.defer()
        try:
            user = await self.bot.fetch_user(int(user_id))
        except discord.NotFound:
            await interaction.followup.send("No Discord user exists with that ID.", ephemeral=True)
            return
        target = interaction.guild.get_member(user.id) or user
        problem = None
        try:
            ensure_actionable(interaction, target)
        except ModError as error:
            problem = str(error)
        if problem:
            await interaction.followup.send(problem, ephemeral=True)
            return
        result = await self.bot.actions.ban(
            interaction.guild, target, interaction.user, reason, delete_seconds=delete_days * 86400
        )
        await interaction.followup.send(embed=_result_embed(result, target, interaction.user))

    @app_commands.command(name="tempban", description="Ban a user for a set amount of time")
    @guarded("ban_members")
    @app_commands.describe(user="Who to ban", duration="e.g. 12h, 3d, 2w", reason="Why", delete_days="Days of messages to delete (0-7)")
    async def tempban(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        duration: str,
        reason: Reason = DEFAULT_REASON,
        delete_days: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        seconds = require_duration(duration)
        target = interaction.guild.get_member(user.id) or user
        ensure_actionable(interaction, target)
        await interaction.response.defer()
        result = await self.bot.actions.tempban(
            interaction.guild, target, interaction.user, reason, seconds, delete_seconds=delete_days * 86400
        )
        await interaction.followup.send(embed=_result_embed(result, target, interaction.user))

    @app_commands.command(name="softban", description="Ban then immediately unban to wipe a user's recent messages")
    @guarded("ban_members")
    @app_commands.describe(member="Who to softban", reason="Why", delete_days="Days of messages to delete (1-7)")
    async def softban(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: Reason = DEFAULT_REASON,
        delete_days: app_commands.Range[int, 1, 7] = 1,
    ) -> None:
        ensure_actionable(interaction, member)
        await interaction.response.defer()
        result = await self.bot.actions.softban(
            interaction.guild, member, interaction.user, reason, delete_days=delete_days
        )
        await interaction.followup.send(embed=_result_embed(result, member, interaction.user))

    @app_commands.command(name="unban", description="Unban a user")
    @guarded("ban_members")
    @app_commands.describe(user="Pick from the ban list, or paste a user ID", reason="Why")
    async def unban(self, interaction: discord.Interaction, user: str, reason: Reason = DEFAULT_REASON) -> None:
        if not user.strip().isdigit():
            raise ModError("Pick someone from the suggestions, or paste their numeric user ID.")
        target = discord.Object(id=int(user))
        await interaction.response.defer()
        try:
            result = await self.bot.actions.unban(interaction.guild, target, interaction.user, reason)
        except discord.NotFound:
            await interaction.followup.send("That user isn't banned.", ephemeral=True)
            return
        self._ban_cache.pop(interaction.guild.id, None)
        await interaction.followup.send(embed=_result_embed(result, target, interaction.user))

    @unban.autocomplete("user")
    async def _unban_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        guild = interaction.guild
        if guild is None:
            return []
        cached = self._ban_cache.get(guild.id)
        if cached is None or time.monotonic() - cached[0] > 60:
            try:
                entries = [entry async for entry in guild.bans(limit=1000)]
            except discord.HTTPException:
                return []
            cached = (time.monotonic(), entries)
            self._ban_cache[guild.id] = cached

        needle = current.lower()
        choices = []
        for entry in cached[1]:
            label = f"{entry.user} ({entry.user.id})"
            if needle in label.lower():
                choices.append(app_commands.Choice(name=truncate(label, 100), value=str(entry.user.id)))
            if len(choices) == 25:
                break
        return choices

    # ================================================================== cases & history

    case = app_commands.Group(
        name="case",
        description="Look up or edit moderation cases",
        guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )

    @case.command(name="view", description="Show a case by number")
    @guarded_sub("moderate_members", bot_perms=())
    @app_commands.describe(number="The case number")
    async def case_view(self, interaction: discord.Interaction, number: app_commands.Range[int, 1]) -> None:
        found = await self.bot.db.get_case(interaction.guild.id, number)
        if found is None:
            raise ModError(f"There's no case #{number}.")
        await interaction.response.send_message(embed=case_embed(found), ephemeral=True)

    @case.command(name="reason", description="Change the reason on a case")
    @guarded_sub("moderate_members", bot_perms=())
    @app_commands.describe(number="The case number", reason="The new reason")
    async def case_reason(self, interaction: discord.Interaction, number: app_commands.Range[int, 1], reason: Reason) -> None:
        if not await self.bot.db.update_case_reason(interaction.guild.id, number, reason):
            raise ModError(f"There's no case #{number}.")
        await interaction.response.send_message(f"✅ Updated the reason for case **#{number}**.", ephemeral=True)

    @app_commands.command(name="history", description="Show a user's full moderation history")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(user="Whose history to show")
    async def history(self, interaction: discord.Interaction, user: discord.User) -> None:
        cases = await self.bot.db.get_user_cases(interaction.guild.id, user.id)
        notes = await self.bot.db.get_notes(interaction.guild.id, user.id)
        pages = build_pages(
            f"Moderation history for {user}",
            [_case_line(case) for case in cases],
            empty="Clean record — no cases.",
            color=COLOR_INFO,
            footer=f"{len(cases)} case(s) • {len(notes)} note(s)",
        )
        await send_paged(interaction, pages)

    @app_commands.command(name="modstats", description="Show how many actions a moderator (or the whole team) has taken")
    @guarded("moderate_members", bot_perms=())
    @app_commands.describe(moderator="Leave empty for the whole server")
    async def modstats(self, interaction: discord.Interaction, moderator: discord.Member | None = None) -> None:
        if moderator is None:
            stats = await self.bot.db.get_guild_stats(interaction.guild.id)
            title = f"Moderation stats — {interaction.guild.name}"
        else:
            stats = await self.bot.db.get_moderator_stats(interaction.guild.id, moderator.id)
            title = f"Moderation stats — {moderator.display_name}"

        embed = discord.Embed(title=title, color=COLOR_INFO if stats else COLOR_NEUTRAL)
        if not stats:
            embed.description = "No actions recorded yet."
        else:
            lines = [f"{action_label(action)}: **{count}**" for action, count in sorted(stats.items(), key=lambda kv: -kv[1])]
            embed.description = "\n".join(lines)
            embed.set_footer(text=f"{sum(stats.values())} total")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ================================================================== notes

    note = app_commands.Group(
        name="note",
        description="Private moderator notes about members",
        guild_only=True,
        default_permissions=discord.Permissions(moderate_members=True),
    )

    @note.command(name="add", description="Add a private note to a user")
    @guarded_sub("moderate_members", bot_perms=())
    @app_commands.describe(user="Who the note is about", text="The note")
    async def note_add(self, interaction: discord.Interaction, user: discord.User, text: app_commands.Range[str, 1, 1000]) -> None:
        saved = await self.bot.db.add_note(interaction.guild.id, user.id, interaction.user.id, text)
        await interaction.response.send_message(f"📝 Saved note **#{saved.id}** for {user.mention}.", ephemeral=True)

    @note.command(name="list", description="Show the notes on a user")
    @guarded_sub("moderate_members", bot_perms=())
    @app_commands.describe(user="Whose notes to show")
    async def note_list(self, interaction: discord.Interaction, user: discord.User) -> None:
        notes = await self.bot.db.get_notes(interaction.guild.id, user.id)
        lines = [
            f"`#{n.id}` · {ts(n.created_at, 'd')} · by <@{n.moderator_id}>\n└ {truncate(n.content, 300)}" for n in notes
        ]
        pages = build_pages(f"Notes for {user}", lines, empty="No notes yet.", color=COLOR_INFO, footer=f"{len(notes)} note(s)")
        await send_paged(interaction, pages)

    @note.command(name="remove", description="Delete a note by its ID")
    @guarded_sub("moderate_members", bot_perms=())
    @app_commands.describe(note_id="The note's ID (shown in /note list)")
    async def note_remove(self, interaction: discord.Interaction, note_id: app_commands.Range[int, 1]) -> None:
        if not await self.bot.db.delete_note(interaction.guild.id, note_id):
            raise ModError(f"There's no note #{note_id}.")
        await interaction.response.send_message(f"🗑️ Deleted note **#{note_id}**.", ephemeral=True)

    # ================================================================== warning thresholds

    warnconfig = app_commands.Group(
        name="warnconfig",
        description="Automatic punishments when members collect warnings",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @warnconfig.command(name="add", description="Take an action automatically when a member reaches N warnings")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(warnings="Warning count that triggers it", action="What to do", duration="Needed for timeout / tempban, e.g. 1h or 3d")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Timeout", value="timeout"),
            app_commands.Choice(name="Kick", value="kick"),
            app_commands.Choice(name="Temporary ban", value="tempban"),
            app_commands.Choice(name="Ban", value="ban"),
        ]
    )
    async def warnconfig_add(
        self,
        interaction: discord.Interaction,
        warnings: app_commands.Range[int, 1, 50],
        action: str,
        duration: str | None = None,
    ) -> None:
        seconds = None
        if action in {"timeout", "tempban"}:
            if duration is None:
                raise ModError(f"A duration is required for `{action}` (for example `1h` or `3d`).")
            seconds = require_duration(duration, MAX_TIMEOUT_SECONDS if action == "timeout" else MAX_DURATION_SECONDS)
        await self.bot.db.set_threshold(interaction.guild.id, warnings, action, seconds)
        extra = f" for {format_duration(seconds)}" if seconds else ""
        await interaction.response.send_message(
            f"✅ At **{warnings}** warning(s), members will automatically receive: **{action}**{extra}.", ephemeral=True
        )

    @warnconfig.command(name="remove", description="Remove the automatic action at a warning count")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(warnings="The warning count to clear")
    async def warnconfig_remove(self, interaction: discord.Interaction, warnings: app_commands.Range[int, 1, 50]) -> None:
        if not await self.bot.db.remove_threshold(interaction.guild.id, warnings):
            raise ModError(f"Nothing is configured for {warnings} warning(s).")
        await interaction.response.send_message(f"✅ Removed the automatic action at {warnings} warning(s).", ephemeral=True)

    @warnconfig.command(name="list", description="Show the configured warning thresholds")
    @guarded_sub("manage_guild", bot_perms=())
    async def warnconfig_list(self, interaction: discord.Interaction) -> None:
        thresholds = await self.bot.db.list_thresholds(interaction.guild.id)
        if not thresholds:
            description = "No thresholds yet. Add one with `/config warnconfig add`."
        else:
            description = "\n".join(
                f"**{t.warn_count}** warning(s) → {t.action}" + (f" ({format_duration(t.duration)})" if t.duration else "")
                for t in thresholds
            )
        settings = await self.bot.db.get_settings(interaction.guild.id)
        days = settings["warn_expiry_days"]
        footer = f"Warnings expire after {days} day(s)." if days else "Warnings never expire. Change with /config warnexpiry."
        embed = discord.Embed(title="Warning thresholds", description=description, color=COLOR_INFO)
        embed.set_footer(text=footer)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ================================================================== channel tools

    @app_commands.command(name="purge", description="Bulk-delete recent messages, optionally filtered")
    @guarded("manage_messages", bot_perms=("manage_messages", "read_message_history"))
    @app_commands.describe(
        amount="How many recent messages to scan (1-500)",
        member="Only delete this member's messages",
        contains="Only delete messages containing this text",
        bots="Only delete messages from bots",
        attachments="Only delete messages with attachments",
        links="Only delete messages containing links",
    )
    async def purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 500],
        member: discord.Member | None = None,
        contains: str | None = None,
        bots: bool = False,
        attachments: bool = False,
        links: bool = False,
    ) -> None:
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel, discord.StageChannel)):
            raise ModError("I can't purge messages in this kind of channel.")

        needle = contains.lower() if contains else None

        def should_delete(message: discord.Message) -> bool:
            if message.pinned:
                return False
            if member and message.author.id != member.id:
                return False
            if bots and not message.author.bot:
                return False
            if attachments and not message.attachments:
                return False
            if links and "http://" not in message.content and "https://" not in message.content:
                return False
            if needle and needle not in message.content.lower():
                return False
            return True

        await interaction.response.defer(ephemeral=True)
        self.bot.recent_purges[channel.id] = time.time() + 20
        deleted = await channel.purge(limit=amount, check=should_delete, reason=f"Purge by {interaction.user} ({interaction.user.id})")

        embed = discord.Embed(
            title="🧹 Messages purged",
            description=f"{interaction.user.mention} deleted **{len(deleted)}** message(s) in {channel.mention}.",
            color=COLOR_NEUTRAL,
            timestamp=discord.utils.utcnow(),
        )
        filters = []
        if member:
            filters.append(f"from {member.mention}")
        if contains:
            filters.append(f"containing `{truncate(contains, 50)}`")
        if bots:
            filters.append("from bots")
        if attachments:
            filters.append("with attachments")
        if links:
            filters.append("with links")
        if filters:
            embed.add_field(name="Filters", value=", ".join(filters), inline=False)
        await self.bot.actions.send_modlog(interaction.guild, embed)
        await interaction.followup.send(f"🧹 Deleted **{len(deleted)}** message(s).", ephemeral=True)

    @app_commands.command(name="slowmode", description="Set a channel's slowmode (0 turns it off)")
    @guarded("manage_channels")
    @app_commands.describe(seconds="Seconds between messages per user (0-21600)", channel="Defaults to this channel")
    async def slowmode(
        self,
        interaction: discord.Interaction,
        seconds: app_commands.Range[int, 0, 21600],
        channel: discord.TextChannel | None = None,
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            raise ModError("Slowmode only works in text channels and threads.")
        await target.edit(slowmode_delay=seconds, reason=f"Slowmode by {interaction.user} ({interaction.user.id})")
        message = "turned off" if seconds == 0 else f"set to **{format_duration(seconds)}**"
        await interaction.response.send_message(f"🐢 Slowmode in {target.mention} {message}.")

    @app_commands.command(name="lock", description="Stop @everyone from sending messages in a channel")
    @guarded("manage_channels", bot_perms=("manage_roles",))
    @app_commands.describe(channel="Defaults to this channel", reason="Why")
    async def lock(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None, reason: Reason = DEFAULT_REASON
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            raise ModError("I can only lock text channels.")
        default_role = interaction.guild.default_role
        overwrite = target.overwrites_for(default_role)
        if overwrite.send_messages is False:
            raise ModError(f"{target.mention} is already locked.")
        overwrite.send_messages = False
        overwrite.send_messages_in_threads = False
        overwrite.create_public_threads = False
        await target.set_permissions(default_role, overwrite=overwrite, reason=f"{interaction.user}: {reason}")
        await interaction.response.send_message(f"🔒 {target.mention} is now locked. Reason: {reason}")

    @app_commands.command(name="unlock", description="Let @everyone send messages in a channel again")
    @guarded("manage_channels", bot_perms=("manage_roles",))
    @app_commands.describe(channel="Defaults to this channel", reason="Why")
    async def unlock(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None, reason: Reason = DEFAULT_REASON
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            raise ModError("I can only unlock text channels.")
        default_role = interaction.guild.default_role
        overwrite = target.overwrites_for(default_role)
        if overwrite.send_messages is not False:
            raise ModError(f"{target.mention} isn't locked.")
        overwrite.send_messages = None
        overwrite.send_messages_in_threads = None
        overwrite.create_public_threads = None
        await target.set_permissions(
            default_role, overwrite=None if overwrite.is_empty() else overwrite, reason=f"{interaction.user}: {reason}"
        )
        await interaction.response.send_message(f"🔓 {target.mention} is unlocked.")

    # ================================================================== members & roles

    @app_commands.command(name="nick", description="Change or reset a member's nickname")
    @guarded("manage_nicknames")
    @app_commands.describe(member="Whose nickname to change", nickname="The new nickname (leave empty to reset)")
    async def nick(self, interaction: discord.Interaction, member: discord.Member, nickname: str | None = None) -> None:
        if nickname is not None and not 1 <= len(nickname) <= 32:
            raise ModError("Nicknames must be between 1 and 32 characters.")
        ensure_actionable(interaction, member)
        await member.edit(nick=nickname, reason=f"Nickname change by {interaction.user} ({interaction.user.id})")
        if nickname is None:
            await interaction.response.send_message(f"✅ Reset {member.mention}'s nickname.")
        else:
            await interaction.response.send_message(f"✅ Changed {member.mention}'s nickname to **{discord.utils.escape_markdown(nickname)}**.")

    role = app_commands.Group(
        name="role",
        description="Give or remove roles",
        guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    @role.command(name="add", description="Give a member a role")
    @guarded_sub("manage_roles")
    @app_commands.describe(member="Who to give the role to", role="The role")
    async def role_add(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        problem = role_error(interaction.guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        if role in member.roles:
            raise ModError(f"{member} already has {role.name}.")
        await member.add_roles(role, reason=f"Added by {interaction.user} ({interaction.user.id})")
        await interaction.response.send_message(f"✅ Gave {member.mention} the **{role.name}** role.")

    @role.command(name="remove", description="Take a role from a member")
    @guarded_sub("manage_roles")
    @app_commands.describe(member="Who to take the role from", role="The role")
    async def role_remove(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        problem = role_error(interaction.guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        if role not in member.roles:
            raise ModError(f"{member} doesn't have {role.name}.")
        await member.remove_roles(role, reason=f"Removed by {interaction.user} ({interaction.user.id})")
        await interaction.response.send_message(f"✅ Took the **{role.name}** role from {member.mention}.")


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Moderation(bot))
