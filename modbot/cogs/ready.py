"""Private "it's ready" messages: each member picks in `/notifications` what the bot should tell them about.

Nothing is sent to anyone who didn't ask. A cooldown is announced once, when it runs out; the next message comes only after the
member has used the command again, so nobody is nagged about the same thing twice.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..economy_engine import ECO_KEY
from ..utils import COLOR_INFO, COLOR_SUCCESS

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

STALE_AFTER = 6 * 60 * 60  # something that finished longer ago than this (the bot was off) isn't announced any more
SEND_GAP = 1.0  # seconds between two private messages, so a busy minute doesn't look like a spam burst


@dataclass(frozen=True)
class Kind:
    key: str  # the cooldown's name in the database (for "lottery" there is none)
    emoji: str
    label: str  # in the menu
    ready: str  # in the message


KINDS: tuple[Kind, ...] = (
    Kind("daily", "🎁", "Daily coins", "Your **/daily** coins are ready."),
    Kind("work", "💼", "Work", "You can **/work** again."),
    Kind("fish", "🎣", "Fishing", "You can go fishing again: **/gather fish**."),
    Kind("mine", "⛏️", "Mining", "You can go mining again: **/gather mine**."),
    Kind("hunt", "🏹", "Hunting", "You can go hunting again: **/gather hunt**."),
    Kind("crime", "🕶️", "Crime", "The coast is clear: **/crime** is ready."),
    Kind("rob", "🦹", "Robbing", "You can rob again: **/casino rob**."),
    Kind("boss", "⚔️", "Boss attack", "You can hit the boss again: **/boss attack**."),
    Kind("lottery", "🎟️", "Lottery results", "The lottery has been drawn."),
)
KINDS_BY_KEY = {kind.key: kind for kind in KINDS}


class ReadyMenu(discord.ui.View):
    """The menu inside `/notifications`. It is only shown to the person who asked."""

    def __init__(self, cog: "ReadyPings", guild_id: int, user_id: int, wanted: set[str]) -> None:
        super().__init__(timeout=300)
        self.cog, self.guild_id, self.user_id = cog, guild_id, user_id
        self.choose.options = [
            discord.SelectOption(label=kind.label, value=kind.key, emoji=kind.emoji, default=kind.key in wanted) for kind in KINDS
        ]
        self.choose.max_values = len(KINDS)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.select(placeholder="Pick what I should message you about", min_values=0, options=[])
    async def choose(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        await self.apply(interaction, {value for value in select.values if value in KINDS_BY_KEY})

    @discord.ui.button(label="Turn all off", style=discord.ButtonStyle.secondary)
    async def all_off(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.apply(interaction, set())

    async def apply(self, interaction: discord.Interaction, wanted: set[str]) -> None:
        had = await self.cog.bot.db.ready_kinds(self.guild_id, self.user_id)
        await self.cog.bot.db.ready_set(self.guild_id, self.user_id, wanted, int(time.time()))
        await interaction.response.defer()
        problem = ""
        if wanted and not had and not await self.cog.say_hello(interaction.user, interaction.guild):
            problem = self.cog.CLOSED_DMS
        view = ReadyMenu(self.cog, self.guild_id, self.user_id, wanted)
        await interaction.edit_original_response(embed=self.cog.menu_embed(wanted, problem), view=view)


class RemindButton(discord.ui.DynamicItem[discord.ui.Button], template=r"modbot:ready:on:(?P<kind>[a-z]+):(?P<user>\d+)"):
    """"Remind me" under the result of a command with a waiting time."""

    def __init__(self, kind: str, user_id: int) -> None:
        super().__init__(discord.ui.Button(label="Remind me", emoji="🔔", style=discord.ButtonStyle.secondary,
                                           custom_id=f"modbot:ready:on:{kind}:{user_id}"))
        self.kind, self.user_id = kind, user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]) -> "RemindButton":
        return cls(match["kind"], int(match["user"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog: ReadyPings | None = interaction.client.get_cog("ReadyPings")
        if cog is None or interaction.guild is None or self.kind not in KINDS_BY_KEY:
            await interaction.response.send_message("Reminders aren't available right now.", ephemeral=True)
            return
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("That button is for the person who ran the command. Pick your own "
                                                    "reminders with `/notifications`.", ephemeral=True)
            return
        await cog.remind_me(interaction, self.kind)


class StopButton(discord.ui.DynamicItem[discord.ui.Button], template=r"modbot:ready:off:(?P<guild>\d+)"):
    """Under every reminder message, so turning them off never needs a trip back to the server."""

    def __init__(self, guild_id: int) -> None:
        super().__init__(discord.ui.Button(label="Stop these reminders", style=discord.ButtonStyle.secondary,
                                           custom_id=f"modbot:ready:off:{guild_id}"))
        self.guild_id = guild_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]) -> "StopButton":
        return cls(int(match["guild"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.db.ready_forget_member(self.guild_id, interaction.user.id)
        await interaction.response.send_message(
            "🔕 I won't message you about that server any more. `/notifications` there turns reminders back on.", ephemeral=True)


class ReadyPings(commands.Cog):
    """`/notifications` and the loop that sends the private messages."""

    CLOSED_DMS = ("\n\n⚠️ **I couldn't send you a private message.** In this server's privacy settings, allow direct messages "
                  "from server members, or the reminders can't reach you.")

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.send_gap = SEND_GAP

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(RemindButton, StopButton)
        self.ready_loop.start()

    async def cog_unload(self) -> None:
        self.ready_loop.cancel()
        self.bot.remove_dynamic_items(RemindButton, StopButton)

    # ------------------------------------------------------------------ choosing

    @staticmethod
    def menu_embed(wanted: set[str], problem: str = "") -> discord.Embed:
        if wanted:
            chosen = "\n".join(f"{kind.emoji} {kind.label}" for kind in KINDS if kind.key in wanted)
            text = f"I'll send you a private message about:\n{chosen}"
        else:
            text = "You have no reminders switched on. Pick some in the menu below."
        embed = discord.Embed(title="🔔 Your reminders in this server", description=text + problem, color=COLOR_INFO)
        embed.set_footer(text="One message each time something becomes ready.")
        return embed

    @app_commands.command(name="notifications", description="Choose what the bot privately messages you about (daily, work…)")
    @app_commands.guild_only()
    async def notifications(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        wanted = await self.bot.db.ready_kinds(guild_id, user_id)
        await interaction.response.send_message(
            embed=self.menu_embed(wanted), view=ReadyMenu(self, guild_id, user_id, wanted), ephemeral=True)

    async def remind_me(self, interaction: discord.Interaction, kind: str) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        wanted = await self.bot.db.ready_kinds(guild_id, user_id)
        label = KINDS_BY_KEY[kind].label.lower()
        if kind in wanted:
            await interaction.response.send_message(f"🔔 You already get reminders for {label}.", ephemeral=True)
            return
        await self.bot.db.ready_set(guild_id, user_id, wanted | {kind}, int(time.time()))
        await interaction.response.defer(ephemeral=True, thinking=True)
        problem = ""
        if not wanted and not await self.say_hello(interaction.user, interaction.guild):
            problem = self.CLOSED_DMS
        await interaction.followup.send(
            f"🔔 I'll send you a private message when {label} is ready. Change this any time with `/notifications`.{problem}",
            ephemeral=True)

    async def button_for(self, guild_id: int, user_id: int, kind: str) -> discord.ui.View | None:
        """A "Remind me" button for a result message, unless the member already gets that reminder."""
        if kind not in KINDS_BY_KEY or kind in await self.bot.db.ready_kinds(guild_id, user_id):
            return None
        view = discord.ui.View(timeout=None)
        view.add_item(RemindButton(kind, user_id))
        return view

    # ------------------------------------------------------------------ sending

    @staticmethod
    def stop_view(guild_id: int) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(StopButton(guild_id))
        return view

    async def deliver(self, user: discord.abc.User, guild: discord.Guild, lines: list[str]) -> bool:
        """One private message about one server. False when their messages are closed."""
        eco = await self.bot.db.get_json(guild.id, ECO_KEY) or {}
        channel = guild.get_channel(eco.get("channel_id") or 0)
        where = f"\n\n→ {channel.mention}" if channel is not None else ""
        embed = discord.Embed(title=f"🔔 {guild.name}"[:256], description="\n".join(lines) + where, color=COLOR_SUCCESS)
        try:
            await user.send(embed=embed, view=self.stop_view(guild.id))
        except discord.HTTPException:
            return False
        return True

    async def say_hello(self, user: discord.abc.User, guild: discord.Guild) -> bool:
        """The first message, sent right away, so closed private messages are noticed now and not hours later."""
        return await self.deliver(user, guild, ["Reminders are on. I'll write here when something you picked is ready."])

    @tasks.loop(seconds=30)
    async def ready_loop(self) -> None:
        try:
            await self.send_due()
        except Exception:
            log.exception("Couldn't send the reminder messages")

    @ready_loop.before_loop
    async def _before_ready(self) -> None:
        await self.bot.wait_until_ready()

    async def send_due(self, now: int | None = None) -> int:
        """Tell everybody whose waiting times have run out. Returns how many messages were sent."""
        now = int(time.time()) if now is None else now
        due: dict[tuple[int, int], list[tuple[str, int]]] = {}
        for row in await self.bot.db.ready_due(now, now - STALE_AFTER):
            due.setdefault((row["guild_id"], row["user_id"]), []).append((row["kind"], row["until"]))
        sent = 0
        for (guild_id, user_id), items in due.items():
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue  # the server is unavailable for a moment; try again next time
            member = guild.get_member(user_id)
            for kind, until in items:  # marked first: a failure must never turn into a message every 30 seconds
                await self.bot.db.ready_mark(guild_id, user_id, kind, until)
            if member is None:
                continue
            lines = []
            for kind, _ in items:
                if kind not in KINDS_BY_KEY or (kind == "boss" and not await self._boss_alive(guild_id, now)):
                    continue
                lines.append(f"{KINDS_BY_KEY[kind].emoji} {KINDS_BY_KEY[kind].ready}")
            if not lines:
                continue
            if sent and self.send_gap:
                await asyncio.sleep(self.send_gap)
            if await self.deliver(member, guild, lines):
                sent += 1
        return sent

    async def _boss_alive(self, guild_id: int, now: int) -> bool:
        boss = await self.bot.db.boss_get(guild_id)
        return bool(boss) and boss["state"] == "active" and boss["ends_at"] > now


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(ReadyPings(bot))
