from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import compose
from .. import post_engine as engine
from ..ui import send_paged
from ..utils import COLOR_INFO, COLOR_NEUTRAL, ModError, guarded_sub, require_postable, truncate
from ..zone import pages_from_lines

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

# Staff can ping roles and people in these posts, but never @everyone/@here (a typo shouldn't wake the whole server).
ANNOUNCE_MENTIONS = discord.AllowedMentions(everyone=False, roles=True, users=True)
STICKY_COLOR = COLOR_NEUTRAL


class Posts(commands.Cog):
    """Staff tools that post by themselves: announcements on a schedule, and a note that stays at the bottom of a channel."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.stickies: dict[tuple[int, int], str] = {}  # (server, channel) -> text
        self._waiting: dict[tuple[int, int], tuple[float, asyncio.Task]] = {}
        self.quiet_seconds: float | None = None  # tests set this to 0 to skip the waiting

    async def cog_load(self) -> None:
        try:
            for guild_id, channel_id, text, _ in await self.bot.db.sticky_all():
                self.stickies[(guild_id, channel_id)] = text
        except Exception:
            log.exception("Couldn't load the sticky messages")
        try:
            await self.bot.db.web_post_unstick()
        except Exception:
            log.exception("Couldn't check the messages from the dashboard")
        self.send_due.start()

    async def cog_unload(self) -> None:
        self.send_due.cancel()
        for _, task in list(self._waiting.values()):
            task.cancel()
        self._waiting.clear()

    post = app_commands.Group(
        name="post",
        description="Announcements on a schedule and sticky messages",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )
    schedule = app_commands.Group(name="schedule", description="Announcements that go out by themselves", parent=post)
    sticky = app_commands.Group(name="sticky", description="A note that always stays at the bottom of a channel", parent=post)

    # ================================================================== scheduled announcements

    @tasks.loop(seconds=30)
    async def send_due(self) -> None:
        try:
            await self.run_due()
        except Exception:
            log.exception("Couldn't send the scheduled announcements")
        try:
            await self.run_once_due()
        except Exception:
            log.exception("Couldn't send the messages from the dashboard")

    @send_due.before_loop
    async def _before_due(self) -> None:
        await self.bot.wait_until_ready()

    async def run_due(self, now: datetime | None = None) -> int:
        """Send every announcement whose time has come (once). Uses the computer's own clock."""
        now = datetime.now() if now is None else now
        sent = 0
        for post in await self.bot.db.sched_all():
            key = engine.due_key(post, now)
            if key is None or not await self.bot.db.sched_claim(post["id"], key):
                continue
            guild = self.bot.get_guild(post["guild_id"])
            channel = guild.get_channel(post["channel_id"]) if guild is not None else None
            if channel is None or not hasattr(channel, "send"):
                log.info("Scheduled post %s: its channel is gone", post["id"])
                continue
            try:
                await channel.send(post["text"], allowed_mentions=ANNOUNCE_MENTIONS)
                sent += 1
            except discord.HTTPException as error:
                log.warning("Couldn't send scheduled post %s: %s", post["id"], error)
        return sent

    async def run_once_due(self, now: float | None = None) -> int:
        """Send the one-time messages written on the dashboard whose time has come."""
        now = time.time() if now is None else now
        sent = 0
        for row in await self.bot.db.web_post_due(int(now)):
            if not await self.bot.db.web_post_claim(row["id"]):
                continue
            if now - row["send_at"] > compose.LATE_GRACE:
                await self.bot.db.web_post_finish(row["id"], "missed", note="The bot wasn't running at that time.")
                continue
            guild = self.bot.get_guild(row["guild_id"])
            channel = guild.get_channel(row["channel_id"]) if guild is not None else None
            if channel is None or not hasattr(channel, "send"):
                await self.bot.db.web_post_finish(row["id"], "failed", note="The channel is gone.")
                continue
            try:
                message = await channel.send(**compose.send_kwargs(compose.loads(row["data"])))
            except discord.HTTPException as error:
                log.warning("Couldn't send message %s from the dashboard: %s", row["id"], error)
                await self.bot.db.web_post_finish(row["id"], "failed", note=str(getattr(error, "text", "") or error))
                continue
            await self.bot.db.web_post_finish(row["id"], "sent", message.id)
            sent += 1
        return sent

    @schedule.command(name="add", description="Post a message by itself every day, week or month")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        channel="Where it is posted",
        text="What to post (you can ping roles; @everyone is never used)",
        time="The time of day on the bot computer's clock, like 18:30 or 9am",
        repeat="How often",
        weekday="For weekly posts: which day",
        day="For monthly posts: which day of the month (1-31)",
    )
    @app_commands.choices(
        repeat=[app_commands.Choice(name=name.capitalize(), value=name) for name in engine.REPEATS],
        weekday=[app_commands.Choice(name=name, value=number) for number, name in enumerate(engine.WEEKDAYS)],
    )
    async def schedule_add(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
        text: app_commands.Range[str, 1, 1800],
        time: str,
        repeat: app_commands.Choice[str],
        weekday: app_commands.Choice[int] | None = None,
        day: app_commands.Range[int, 1, 31] | None = None,
    ) -> None:
        guild = interaction.guild
        clock = engine.parse_time(time)
        if clock is None:
            raise ModError("I couldn't read that time. Use a 24-hour time like `18:30`, or `9am` / `9:30pm`.")
        body = engine.clean_text(text, engine.MAX_SCHEDULED_TEXT)
        if not body:
            raise ModError("Write what the announcement should say.")
        require_postable(channel, embeds=False)
        if await self.bot.db.sched_count(guild.id) >= engine.MAX_SCHEDULED_PER_SERVER:
            raise ModError(f"A server can have {engine.MAX_SCHEDULED_PER_SERVER} scheduled announcements. Remove one with `/post schedule remove` first.")
        if repeat.value == "weekly" and weekday is None:
            raise ModError("A weekly announcement needs the **weekday** option.")
        if repeat.value == "monthly" and day is None:
            raise ModError("A monthly announcement needs the **day** option (1-31).")
        post_id = await self.bot.db.sched_add(
            guild.id, channel.id, body, clock[0], clock[1], repeat.value,
            weekday.value if weekday is not None else 0, day if day is not None else 1, interaction.user.id,
        )
        post = {"repeat": repeat.value, "hour": clock[0], "minute": clock[1], "weekday": weekday.value if weekday is not None else 0,
                "monthday": day if day is not None else 1, "last_key": ""}
        upcoming = engine.next_run(post, datetime.now())
        when = f"\nNext one: <t:{int(upcoming.timestamp())}:F>" if upcoming else ""
        await interaction.response.send_message(
            f"✅ Announcement **#{post_id}** will be posted in {channel.mention} {engine.describe(post)}.{when}\n"
            "-# Times follow the clock of the computer the bot runs on.",
            ephemeral=True,
        )

    @schedule.command(name="list", description="See the scheduled announcements")
    @guarded_sub("manage_guild", bot_perms=())
    async def schedule_list(self, interaction: discord.Interaction) -> None:
        now = datetime.now()
        lines = []
        for post in await self.bot.db.sched_list(interaction.guild.id):
            channel = interaction.guild.get_channel(post["channel_id"])
            upcoming = engine.next_run(post, now)
            nxt = f" · next <t:{int(upcoming.timestamp())}:R>" if upcoming else ""
            lines.append(
                f"**#{post['id']}** {channel.mention if channel else '*(channel deleted)*'} {engine.describe(post)}{nxt}\n> {truncate(post['text'], 120)}"
            )
        await send_paged(
            interaction, pages_from_lines("📅 Scheduled announcements", lines, color=COLOR_INFO, empty="Nothing is scheduled. Add one with `/post schedule add`."),
        )

    @schedule.command(name="remove", description="Stop a scheduled announcement")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(number="Its number from /post schedule list")
    async def schedule_remove(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 1_000_000_000]) -> None:
        if not await self.bot.db.sched_remove(interaction.guild.id, number):
            raise ModError("There is no scheduled announcement with that number here. See `/post schedule list`.")
        await interaction.response.send_message(f"✅ Announcement **#{number}** will not be posted any more.", ephemeral=True)

    # ================================================================== sticky messages

    def _embed(self, text: str) -> discord.Embed:
        embed = discord.Embed(description=text, color=STICKY_COLOR)
        embed.set_footer(text="📌 Sticky note")
        return embed

    @sticky.command(name="set", description="Keep a note at the bottom of a channel")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="The channel", text="The note (use \\n for a new line)")
    async def sticky_set(self, interaction: discord.Interaction, channel: discord.TextChannel, text: app_commands.Range[str, 1, 1800]) -> None:
        body = engine.clean_text(text, engine.MAX_STICKY_TEXT)
        if not body:
            raise ModError("Write what the note should say.")
        require_postable(channel)
        key = (interaction.guild.id, channel.id)
        if key not in self.stickies and sum(1 for guild_id, _ in self.stickies if guild_id == interaction.guild.id) >= engine.MAX_STICKY_PER_SERVER:
            raise ModError(f"A server can have {engine.MAX_STICKY_PER_SERVER} sticky notes. Remove one with `/post sticky remove` first.")
        await self.bot.db.sticky_set(interaction.guild.id, channel.id, body)
        self.stickies[key] = body
        await interaction.response.defer(ephemeral=True)
        await self._repost(interaction.guild.id, channel.id)
        await interaction.followup.send(f"✅ The note stays at the bottom of {channel.mention} now.", ephemeral=True)

    @sticky.command(name="remove", description="Stop keeping a note in a channel")
    @app_commands.describe(channel="The channel whose sticky note should go")
    @guarded_sub("manage_guild", bot_perms=())
    async def sticky_remove(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        key = (interaction.guild.id, channel.id)
        last = await self.bot.db.sticky_remove(*key)
        if last is None:
            raise ModError(f"{channel.mention} has no sticky note.")
        self.stickies.pop(key, None)
        waiting = self._waiting.pop(key, None)
        if waiting is not None:
            waiting[1].cancel()
        if last:
            try:
                await channel.get_partial_message(last).delete()
            except discord.HTTPException:
                pass
        await interaction.response.send_message(f"✅ {channel.mention} has no sticky note any more.", ephemeral=True)

    @sticky.command(name="list", description="See the sticky notes")
    @guarded_sub("manage_guild", bot_perms=())
    async def sticky_list(self, interaction: discord.Interaction) -> None:
        lines = []
        for channel_id, text in await self.bot.db.sticky_list(interaction.guild.id):
            channel = interaction.guild.get_channel(channel_id)
            lines.append(f"{channel.mention if channel else '*(channel deleted)*'}\n> {truncate(text, 150)}")
        await send_paged(
            interaction, pages_from_lines("📌 Sticky notes", lines, color=COLOR_INFO, empty="No channel has a sticky note. Add one with `/post sticky set`.")
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or not self.stickies:
            return
        key = (message.guild.id, message.channel.id)
        if key not in self.stickies:
            return
        now = time.monotonic()
        waiting = self._waiting.get(key)
        first = waiting[0] if waiting is not None else now
        if waiting is not None:
            waiting[1].cancel()
        delay = self.quiet_seconds if self.quiet_seconds is not None else engine.sticky_delay(first, now)
        self._waiting[key] = (first, asyncio.ensure_future(self._after_quiet(key, delay)))

    async def _after_quiet(self, key: tuple[int, int], delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            self._waiting.pop(key, None)
            await self._repost(*key)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't move a sticky note")

    async def _repost(self, guild_id: int, channel_id: int) -> None:
        """Delete the note's old copy and post it again at the bottom."""
        text = self.stickies.get((guild_id, channel_id))
        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(channel_id) if guild is not None else None
        if text is None or channel is None:
            return
        row = await self.bot.db.sticky_get(guild_id, channel_id)
        if row is not None and row[1]:
            try:
                await channel.get_partial_message(row[1]).delete()
            except discord.HTTPException:
                pass  # already gone
        try:
            sent = await channel.send(embed=self._embed(text), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as error:
            log.warning("Couldn't post the sticky note in channel %s: %s", channel_id, error)
            return
        await self.bot.db.sticky_set_message(guild_id, channel_id, sent.id)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Posts(bot))
