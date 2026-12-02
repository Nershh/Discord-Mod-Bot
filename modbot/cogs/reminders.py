from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..ui import send_paged
from ..utils import COLOR_INFO, ModError, format_duration, parse_duration, truncate, ts
from ..zone import pages_from_lines

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

MAX_PER_MEMBER = 25
MIN_SECONDS = 30
MAX_SECONDS = 365 * 24 * 60 * 60
MAX_TEXT = 500
LATE_AFTER = 5 * 60  # a reminder delivered this long after its time says so


class Reminders(commands.Cog):
    """Tell the bot what to remind you of and when. It pings you in the same channel, or in a message if it can't."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.deliver_due.start()

    async def cog_unload(self) -> None:
        self.deliver_due.cancel()

    # ------------------------------------------------------------------ delivering

    @tasks.loop(seconds=15)
    async def deliver_due(self) -> None:
        try:
            await self.deliver()
        except Exception:
            log.exception("Couldn't deliver reminders")

    @deliver_due.before_loop
    async def _before_deliver(self) -> None:
        await self.bot.wait_until_ready()

    async def deliver(self, now: int | None = None) -> int:
        now = int(time.time()) if now is None else now
        delivered = 0
        for reminder in await self.bot.db.remind_due(now):
            if not await self.bot.db.remind_claim(reminder.id):  # taken off the list first: never delivered twice
                continue
            try:
                if await self._send(reminder, now):
                    delivered += 1
            except Exception:
                log.exception("Couldn't deliver reminder %s", reminder.id)
        return delivered

    async def _send(self, reminder, now: int) -> bool:
        guild = self.bot.get_guild(reminder.guild_id)
        if guild is None:
            return False
        late = f"\n*(This is late: it was for {ts(reminder.due_at, 'R')}, but I was offline.)*" if now - reminder.due_at > LATE_AFTER else ""
        text = f"⏰ <@{reminder.user_id}> you asked me to remind you: **{discord.utils.escape_markdown(reminder.text)}**{late}"
        channel = guild.get_channel(reminder.channel_id)
        if channel is not None:
            try:
                await channel.send(  # only the reminded member can be pinged, whatever the text says
                    text, allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=reminder.user_id)])
                )
                return True
            except discord.HTTPException:
                log.info("Couldn't post reminder %s in channel %s; trying a message", reminder.id, reminder.channel_id)
        member = guild.get_member(reminder.user_id)
        if member is None:
            return False
        try:
            await member.send(f"⏰ Reminder from **{guild.name}**: {reminder.text}{late}")
        except discord.HTTPException:
            return False
        return True

    # ------------------------------------------------------------------ commands

    remind = app_commands.Group(name="remind", description="Reminders", guild_only=True)

    @remind.command(name="me", description="Remind yourself of something later")
    @app_commands.describe(when="In how long: 30m, 2h, 1d, 1w ... (a bare number means minutes)", what="What to remind you of")
    async def remind_me(self, interaction: discord.Interaction, when: str, what: app_commands.Range[str, 1, MAX_TEXT]) -> None:
        seconds = parse_duration(when)
        if seconds is None or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise ModError("Tell me how long to wait, from 30 seconds to a year, like `45m`, `2h`, `1d` or `1w`.")
        text = " ".join(what.split())
        if len(await self.bot.db.remind_list(interaction.guild.id, interaction.user.id)) >= MAX_PER_MEMBER:
            raise ModError(f"You already have {MAX_PER_MEMBER} reminders. Cancel one with `/remind cancel` first.")
        due = int(time.time()) + seconds
        reminder = await self.bot.db.remind_add(interaction.guild.id, interaction.user.id, interaction.channel_id, text, due)
        await interaction.response.send_message(
            f"⏰ Okay! I'll remind you {ts(due, 'R')} ({format_duration(seconds)}). Reminder number: **{reminder.id}**.", ephemeral=True
        )

    @remind.command(name="list", description="See your reminders")
    async def remind_list(self, interaction: discord.Interaction) -> None:
        reminders = await self.bot.db.remind_list(interaction.guild.id, interaction.user.id)
        lines = [f"**#{r.id}** {ts(r.due_at, 'R')} · {truncate(r.text, 120)}" for r in reminders]
        await send_paged(
            interaction, pages_from_lines("⏰ Your reminders", lines, color=COLOR_INFO, empty="You have no reminders. Make one with `/remind me`.")
        )

    @remind.command(name="cancel", description="Cancel a reminder")
    @app_commands.describe(number="The reminder number (see /remind list)")
    async def remind_cancel(self, interaction: discord.Interaction, number: int) -> None:
        if not await self.bot.db.remind_cancel(interaction.guild.id, interaction.user.id, number):
            raise ModError("You don't have a reminder with that number. Check `/remind list`.")
        await interaction.response.send_message(f"✅ Reminder #{number} is cancelled.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Reminders(bot))
