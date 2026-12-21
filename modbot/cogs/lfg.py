from __future__ import annotations

import logging
import random
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import group_engine as engine
from ..post_engine import clean_text
from ..database import LfgPost
from ..utils import COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, ModError, require_postable, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

JOIN_ID = "modbot:lfg:join"
LEAVE_ID = "modbot:lfg:leave"


async def _say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


class LfgView(discord.ui.View):
    """The Join and Leave buttons under a looking-for-group post (the same two buttons for every post)."""

    def __init__(self, cog: "Lfg") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Join", emoji="➕", style=discord.ButtonStyle.success, custom_id=JOIN_ID)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.cog.change(interaction, join=True)
        except ModError as error:
            await _say(interaction, str(error))

    @discord.ui.button(label="Leave", emoji="➖", style=discord.ButtonStyle.secondary, custom_id=LEAVE_ID)
    async def leave_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        try:
            await self.cog.change(interaction, join=False)
        except ModError as error:
            await _say(interaction, str(error))


def post_embed(post: LfgPost, *, ended: str | None = None) -> discord.Embed:
    colour = COLOR_NEUTRAL if ended else (COLOR_SUCCESS if post.status == "full" else COLOR_INFO)
    embed = discord.Embed(title=f"🎮 {truncate(post.game, 100)}", description=truncate(post.note, 300) or None, color=colour)
    embed.add_field(name="Host", value=f"<@{post.host_id}>", inline=True)
    embed.add_field(name="Players", value=f"{len(post.members)}/{post.size} · {engine.spots_text(len(post.members), post.size)}", inline=True)
    embed.add_field(name="Joined", value=", ".join(f"<@{user_id}>" for user_id in post.members) or "Nobody yet", inline=False)
    embed.set_footer(text=f"Group #{post.id}")
    embed.add_field(name="​", value=ended or f"Open until {ts(post.expires_at, 't')} ({ts(post.expires_at, 'R')})", inline=False)
    return embed


class Lfg(commands.Cog):
    """Looking for a group? Post what you want to play and how many players you need. Members press Join."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()

    async def cog_load(self) -> None:
        self.bot.add_view(LfgView(self))
        self.expire.start()

    async def cog_unload(self) -> None:
        self.expire.cancel()

    # ------------------------------------------------------------------ buttons

    async def change(self, interaction: discord.Interaction, *, join: bool) -> None:
        if interaction.message is None or interaction.guild is None:
            raise ModError("This only works inside a server.")
        post = await self.bot.db.lfg_by_message(interaction.message.id)
        if post is None or post.guild_id != interaction.guild.id:
            raise ModError("I don't know this group any more.")
        user_id = interaction.user.id
        if join:
            result, post = await self.bot.db.lfg_join(post.id, user_id)
            problems = {
                "already": "You're already in this group.",
                "full": "Sorry, this group is full.",
                "closed": "This group is closed.",
                "missing": "I don't know this group any more.",
            }
        else:
            if user_id == post.host_id:
                raise ModError("You started this group, so you can't leave it. Close it with `/lfg close` instead.")
            result, post = await self.bot.db.lfg_leave(post.id, user_id)
            problems = {"not_in": "You're not in this group.", "closed": "This group is closed.", "missing": "I don't know this group any more."}
        if result in problems:
            raise ModError(problems[result])
        await interaction.response.edit_message(embed=post_embed(post))
        if join and post.status == "full":
            mentions = " ".join(f"<@{member_id}>" for member_id in post.members)
            await interaction.followup.send(
                f"🎮 **The group for {truncate(post.game, 60)} is full!** {mentions}",
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=member_id) for member_id in post.members]),
            )
        else:
            await interaction.followup.send("✅ You joined the group." if join else "✅ You left the group.", ephemeral=True)

    # ------------------------------------------------------------------ closing

    @tasks.loop(seconds=60)
    async def expire(self) -> None:
        for post in await self.bot.db.lfg_due(int(time.time())):
            try:
                await self.finish(post, "⌛ This group has expired.")
            except Exception:
                log.exception("Couldn't close group %s", post.id)

    @expire.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    async def finish(self, post: LfgPost, text: str) -> bool:
        if not await self.bot.db.lfg_close(post.id):
            return False
        post = await self.bot.db.lfg_get(post.id) or post
        channel = self.bot.get_channel(post.channel_id)
        if channel is not None and post.message_id is not None:
            try:
                message = await channel.fetch_message(post.message_id)
                await message.edit(embed=post_embed(post, ended=text), view=None)
            except discord.HTTPException:
                log.info("Couldn't update the closed group %s", post.id)
        return True

    # ------------------------------------------------------------------ commands

    lfg = app_commands.Group(name="lfg", description="Find people to play with", guild_only=True)

    @lfg.command(name="post", description="Ask for players in this channel")
    @app_commands.describe(
        game="What you want to play",
        players="How many players in total, you included (2 to 25)",
        note="Anything else: voice channel, skill level, time ...",
        hours="How long the post stays open (default 2)",
    )
    async def lfg_post(
        self,
        interaction: discord.Interaction,
        game: app_commands.Range[str, 2, engine.MAX_GAME],
        players: app_commands.Range[int, engine.MIN_SIZE, engine.MAX_SIZE],
        note: app_commands.Range[str, 1, engine.MAX_NOTE] | None = None,
        hours: app_commands.Range[int, 1, engine.MAX_HOURS] = engine.DEFAULT_HOURS,
    ) -> None:
        require_postable(interaction.channel)
        guild_id = interaction.guild.id
        mine = [p for p in await self.bot.db.lfg_open(guild_id) if p.host_id == interaction.user.id]
        if len(mine) >= engine.MAX_OPEN_PER_MEMBER:
            raise ModError(f"You already have {engine.MAX_OPEN_PER_MEMBER} open groups. Close one with `/lfg close` first.")
        post = await self.bot.db.lfg_create(
            guild_id, interaction.channel.id, interaction.user.id, " ".join(game.split()), players, clean_text(note, engine.MAX_NOTE),
            int(time.time()) + hours * 3600,
        )
        await interaction.response.send_message(
            embed=post_embed(post), view=LfgView(self), allowed_mentions=discord.AllowedMentions.none()
        )
        message = await interaction.original_response()
        await self.bot.db.lfg_set_message(post.id, message.id)

    async def _pick(self, interaction: discord.Interaction, number: int | None) -> LfgPost:
        """The group a command is about: the number given, else the member's own newest open group."""
        if number is not None:
            post = await self.bot.db.lfg_get(number)
            if post is None or post.guild_id != interaction.guild.id:
                raise ModError("I couldn't find a group with that number in this server.")
            return post
        mine = [p for p in await self.bot.db.lfg_open(interaction.guild.id) if p.host_id == interaction.user.id]
        if not mine:
            raise ModError("You don't have an open group. Start one with `/lfg post`.")
        return mine[-1]

    @lfg.command(name="close", description="Close your group")
    @app_commands.describe(number="The group number (empty = your newest group)")
    async def lfg_close(self, interaction: discord.Interaction, number: int | None = None) -> None:
        post = await self._pick(interaction, number)
        if post.host_id != interaction.user.id and not interaction.permissions.manage_messages:
            raise ModError("Only the host, or a moderator, can close a group.")
        if post.status == "closed":
            raise ModError("That group is already closed.")
        await interaction.response.defer(ephemeral=True)
        await self.finish(post, "🔒 The host closed this group.")
        await interaction.followup.send(f"✅ Group #{post.id} is closed.", ephemeral=True)

    @lfg.command(name="teams", description="Split the people in your group into random teams")
    @app_commands.describe(teams="How many teams (2 to 10)", number="The group number (empty = your newest group)")
    async def lfg_teams(
        self, interaction: discord.Interaction, teams: app_commands.Range[int, 2, engine.MAX_TEAMS] = 2, number: int | None = None
    ) -> None:
        post = await self._pick(interaction, number)
        if post.host_id != interaction.user.id and not interaction.permissions.manage_messages:
            raise ModError("Only the host, or a moderator, can make teams.")
        if len(post.members) < 2:
            raise ModError("You need at least 2 people in the group to make teams.")
        dealt = engine.split_teams(post.members, teams, self.rng)
        embed = discord.Embed(title=f"🎲 Random teams for {truncate(post.game, 80)}", description="\n".join(engine.team_lines(dealt)), color=COLOR_INFO)
        await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Lfg(bot))
