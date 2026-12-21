from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..database import Giveaway
from ..helpers import chunk_lines, pick_winners
from ..utils import (
    COLOR_INFO,
    COLOR_NEUTRAL,
    ModError,
    guarded_sub,
    require_duration,
    require_postable,
    truncate,
    ts,
)

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

ENTER_BUTTON_ID = "modbot:giveaway:enter"
MIN_SECONDS = 10
MAX_SECONDS = 90 * 24 * 60 * 60
MAX_ACTIVE = 25


async def _say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


def _mentions(user_ids: list[int]) -> str:
    return ", ".join(f"<@{user_id}>" for user_id in user_ids)


def running_embed(giveaway: Giveaway) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎉 {truncate(giveaway.prize, 240)}",
        description=(
            "Press the button below to enter. Press it again to leave.\n\n"
            f"**Ends:** {ts(giveaway.ends_at, 'R')} ({ts(giveaway.ends_at)})\n"
            f"**Winners:** {giveaway.winner_count}\n"
            f"**Hosted by:** <@{giveaway.host_id}>"
        ),
        color=COLOR_INFO,
    )
    embed.set_footer(text=f"Giveaway #{giveaway.id}")
    return embed


def ended_embed(giveaway: Giveaway, winners: list[int], *, entries: int) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎉 {truncate(giveaway.prize, 240)}",
        description=(
            f"**Winner{'s' if len(winners) != 1 else ''}:** {_mentions(winners)}"
            if winners
            else "**Winners:** nobody — there were no valid entries."
        )
        + f"\n**Hosted by:** <@{giveaway.host_id}>",
        color=COLOR_NEUTRAL,
    )
    embed.set_footer(text=f"Giveaway #{giveaway.id} · ended · {entries} entr{'y' if entries == 1 else 'ies'}")
    return embed


class GiveawayView(discord.ui.View):
    """The persistent 'enter' button under every giveaway."""

    def __init__(self, cog: "Giveaways") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Enter", emoji="🎉", style=discord.ButtonStyle.success, custom_id=ENTER_BUTTON_ID)
    async def enter_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.cog.enter(interaction)
        except ModError as error:
            await _say(interaction, str(error))


class Giveaways(commands.Cog):
    """Timed giveaways: members press a button to enter, the bot draws winners when time is up."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(GiveawayView(self))
        self.check_due.start()

    async def cog_unload(self) -> None:
        self.check_due.cancel()

    # ------------------------------------------------------------------ the end-of-giveaway timer

    @tasks.loop(seconds=10)
    async def check_due(self) -> None:
        for giveaway in await self.bot.db.due_giveaways(int(time.time())):
            try:
                await self.finish(giveaway)
            except Exception:
                log.exception("Failed to end giveaway %s", giveaway.id)

    @check_due.before_loop
    async def _before_check(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ entering

    async def enter(self, interaction: discord.Interaction) -> None:
        if interaction.message is None or not isinstance(interaction.user, discord.Member):
            raise ModError("Giveaways only work inside a server.")
        giveaway = await self.bot.db.get_giveaway_by_message(interaction.message.id)
        if giveaway is None or giveaway.ended or giveaway.ends_at <= time.time():
            raise ModError("This giveaway has ended.")
        if await self.bot.db.toggle_giveaway_entry(giveaway.id, interaction.user.id):
            total = await self.bot.db.count_giveaway_entries(giveaway.id)
            await _say(interaction, f"🎉 You're in! Good luck. ({total} entr{'y' if total == 1 else 'ies'} so far)")
        else:
            await _say(interaction, "You've left the giveaway. Press the button again to re-enter.")

    # ------------------------------------------------------------------ drawing winners

    @staticmethod
    def _eligible(guild: discord.Guild, user_ids: list[int]) -> list[int]:
        """Only people who are still in the server (and aren't bots) can win."""
        members = (guild.get_member(user_id) for user_id in user_ids)
        return [member.id for member in members if member is not None and not member.bot]

    async def _message_for(self, giveaway: Giveaway) -> discord.Message | None:
        channel = self.bot.get_channel(giveaway.channel_id)
        if channel is None or giveaway.message_id is None or not hasattr(channel, "fetch_message"):
            return None
        try:
            return await channel.fetch_message(giveaway.message_id)
        except discord.HTTPException:
            return None

    async def _announce(self, giveaway: Giveaway, message: discord.Message | None, winners: list[int]) -> None:
        channel = self.bot.get_channel(giveaway.channel_id)
        if channel is None or not hasattr(channel, "send"):
            return
        if winners:
            text = f"🎉 Congratulations {_mentions(winners)}! You won **{truncate(giveaway.prize, 200)}**!"
        else:
            text = f"😕 Nobody entered the giveaway for **{truncate(giveaway.prize, 200)}**, so there's no winner."
        try:
            await channel.send(
                text,
                # fail_if_not_exists=False: if the giveaway message was deleted meanwhile, still announce the winners.
                reference=message.to_reference(fail_if_not_exists=False) if message else None,
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=u) for u in winners]),
            )
        except discord.HTTPException:
            log.warning("Couldn't announce the winners of giveaway %s", giveaway.id)

    async def finish(self, giveaway: Giveaway) -> list[int] | None:
        """End a giveaway and draw winners. Returns None if something else already ended it."""
        if not await self.bot.db.claim_giveaway_end(giveaway.id):
            return None
        entries = await self.bot.db.get_giveaway_entries(giveaway.id)
        guild = self.bot.get_guild(giveaway.guild_id)
        eligible = self._eligible(guild, entries) if guild else []
        winners = pick_winners(eligible, giveaway.winner_count)
        await self.bot.db.set_giveaway_winners(giveaway.id, winners)
        giveaway.ended, giveaway.winners = True, winners

        message = await self._message_for(giveaway)
        if message is not None:
            try:
                await message.edit(embed=ended_embed(giveaway, winners, entries=len(entries)), view=None)
            except discord.HTTPException:
                log.warning("Couldn't update the message of giveaway %s", giveaway.id)
        await self._announce(giveaway, message, winners)
        return winners

    # ------------------------------------------------------------------ the steps the commands and the dashboard share

    async def start(self, channel: discord.TextChannel, host_id: int, prize: str, winners: int, seconds: int) -> Giveaway:
        """Post a new giveaway in `channel`."""
        giveaway = await self.bot.db.create_giveaway(
            channel.guild.id, channel.id, host_id, prize, winners, int(time.time()) + seconds
        )
        try:
            message = await channel.send(embed=running_embed(giveaway), view=GiveawayView(self))
        except discord.HTTPException:
            await self.bot.db.delete_giveaway(giveaway.id)
            raise ModError(f"I couldn't post in {channel.mention}. Check my permissions there.") from None
        await self.bot.db.set_giveaway_message(giveaway.id, message.id)
        giveaway.message_id = message.id
        return giveaway

    async def cancel(self, giveaway: Giveaway) -> bool:
        """Stop a running giveaway without winners. False when it had already ended."""
        if not await self.bot.db.claim_giveaway_end(giveaway.id):
            return False
        message = await self._message_for(giveaway)
        await self.bot.db.delete_giveaway(giveaway.id)
        if message is not None:
            embed = discord.Embed(
                title=f"🎉 {truncate(giveaway.prize, 240)}", description="This giveaway was cancelled.", color=COLOR_NEUTRAL
            )
            try:
                await message.edit(embed=embed, view=None)
            except discord.HTTPException:
                pass
        return True

    async def reroll(self, guild: discord.Guild, giveaway: Giveaway, count: int) -> list[int]:
        """Draw more winners for a giveaway that has ended."""
        entries = self._eligible(guild, await self.bot.db.get_giveaway_entries(giveaway.id))
        fresh = pick_winners(entries, count, exclude=giveaway.winners)
        if not fresh:
            raise ModError("There's nobody else left to pick: everyone eligible has already won.")
        giveaway.winners = giveaway.winners + fresh
        await self.bot.db.set_giveaway_winners(giveaway.id, giveaway.winners)
        await self._announce(giveaway, await self._message_for(giveaway), fresh)
        return fresh

    # ------------------------------------------------------------------ /giveaway

    giveaway = app_commands.Group(
        name="giveaway",
        description="Run giveaways",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    async def _require(self, interaction: discord.Interaction, giveaway_id: int) -> Giveaway:
        found = await self.bot.db.get_giveaway(interaction.guild.id, giveaway_id)
        if found is None:
            raise ModError(f"There's no giveaway #{giveaway_id} on this server. `/giveaway list` shows the running ones.")
        return found

    @giveaway.command(name="start", description="Start a giveaway")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        prize="What is being given away",
        duration="How long it runs, e.g. 30m, 2h, 1d, 1w (a bare number means minutes)",
        winners="How many winners to draw",
        channel="Where to post it (default: this channel)",
    )
    async def giveaway_start(
        self,
        interaction: discord.Interaction,
        prize: app_commands.Range[str, 1, 200],
        duration: str,
        winners: app_commands.Range[int, 1, 20] = 1,
        channel: discord.TextChannel | None = None,
    ) -> None:
        seconds = require_duration(duration, maximum=MAX_SECONDS)
        if seconds < MIN_SECONDS:
            raise ModError(f"A giveaway has to run for at least {MIN_SECONDS} seconds.")
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            raise ModError("Pick a normal text channel to post the giveaway in.")
        require_postable(target)
        if len(await self.bot.db.list_active_giveaways(interaction.guild.id)) >= MAX_ACTIVE:
            raise ModError(f"There are already {MAX_ACTIVE} giveaways running. End one with `/giveaway end` first.")

        await interaction.response.defer(ephemeral=True)
        giveaway = await self.start(target, interaction.user.id, prize, winners, seconds)
        await interaction.followup.send(
            f"✅ Giveaway **#{giveaway.id}** started in {target.mention}. It ends {ts(giveaway.ends_at, 'R')}.",
            ephemeral=True,
        )

    @giveaway.command(name="end", description="End a giveaway now and draw the winners")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(giveaway_id="The giveaway's number (shown in its footer and in /giveaway list)")
    async def giveaway_end(self, interaction: discord.Interaction, giveaway_id: int) -> None:
        giveaway = await self._require(interaction, giveaway_id)
        if giveaway.ended:
            raise ModError("That giveaway already ended. Use `/giveaway reroll` to draw someone else.")
        await interaction.response.defer(ephemeral=True)
        winners = await self.finish(giveaway)
        if winners is None:
            raise ModError("That giveaway just ended on its own.")
        await interaction.followup.send(
            f"✅ Ended giveaway #{giveaway.id}. "
            + (f"Winner{'s' if len(winners) != 1 else ''}: {_mentions(winners)}" if winners else "Nobody had entered."),
            ephemeral=True,
        )

    @giveaway.command(name="reroll", description="Draw new winner(s) for a giveaway that has ended")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(giveaway_id="The giveaway's number", count="How many new winners to draw")
    async def giveaway_reroll(
        self, interaction: discord.Interaction, giveaway_id: int, count: app_commands.Range[int, 1, 20] = 1
    ) -> None:
        giveaway = await self._require(interaction, giveaway_id)
        if not giveaway.ended:
            raise ModError("That giveaway is still running. Use `/giveaway end` to finish it first.")
        await interaction.response.defer(ephemeral=True)
        fresh = await self.reroll(interaction.guild, giveaway, count)
        await interaction.followup.send(f"✅ Rerolled: {_mentions(fresh)}", ephemeral=True)

    @giveaway.command(name="cancel", description="Cancel a running giveaway without picking winners")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(giveaway_id="The giveaway's number")
    async def giveaway_cancel(self, interaction: discord.Interaction, giveaway_id: int) -> None:
        giveaway = await self._require(interaction, giveaway_id)
        await interaction.response.defer(ephemeral=True)
        if not await self.cancel(giveaway):
            raise ModError("That giveaway has already ended.")
        await interaction.followup.send(f"✅ Cancelled giveaway #{giveaway.id}.", ephemeral=True)

    @giveaway.command(name="list", description="Show the giveaways that are running")
    @guarded_sub("manage_guild", bot_perms=())
    async def giveaway_list(self, interaction: discord.Interaction) -> None:
        running = await self.bot.db.list_active_giveaways(interaction.guild.id)
        if not running:
            await interaction.response.send_message("No giveaways are running. Start one with `/giveaway start`.", ephemeral=True)
            return
        lines = []
        for item in running:
            entries = await self.bot.db.count_giveaway_entries(item.id)
            link = (
                f"https://discord.com/channels/{item.guild_id}/{item.channel_id}/{item.message_id}"
                if item.message_id
                else None
            )
            where = f"[jump]({link})" if link else f"<#{item.channel_id}>"
            lines.append(
                f"`#{item.id}` **{truncate(item.prize, 60)}** · ends {ts(item.ends_at, 'R')} · "
                f"{item.winner_count} winner(s) · {entries} entries · {where}"
            )
        shown = chunk_lines(lines)[0]  # keeps the embed under Discord's size limit
        embed = discord.Embed(title="🎉 Running giveaways", description="\n".join(shown), color=COLOR_INFO)
        if len(shown) < len(lines):
            embed.set_footer(text=f"Showing {len(shown)} of {len(lines)}")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Giveaways(bot))
