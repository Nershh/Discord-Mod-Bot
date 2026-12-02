from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..economy_engine import coins
from ..utils import COLOR_WARN, ModError, guarded_sub, truncate
from ..zone import STARBOARD, configure_channel

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

STAR_KEY = "starboard"
STAR = "⭐"
DEFAULT_THRESHOLD = 3
DEFAULT_REWARD = 100
MAX_REWARD = 100_000
COUNT_LIMIT = 100  # the stars on one message are counted one by one up to this many


def star_embed(message: discord.Message) -> discord.Embed:
    """A copy of the starred message: who wrote it, what they said, one picture, and a link back."""
    embed = discord.Embed(description=truncate(message.content or "", 3500) or None, color=COLOR_WARN)
    embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
    for attachment in getattr(message, "attachments", ()) or ():
        if str(getattr(attachment, "content_type", "") or "").startswith("image/"):
            embed.set_image(url=attachment.url)
            break
    embed.add_field(name="Original", value=f"[Jump to the message]({message.jump_url})", inline=False)
    return embed


def star_line(stars: int, channel_id: int) -> str:
    return f"{STAR} **{stars}** · <#{channel_id}>"


class Starboard(commands.Cog):
    """Messages that get enough ⭐ reactions are copied to the starboard, and their author earns coins."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._locks: dict[tuple[int, int], asyncio.Lock] = {}

    # ------------------------------------------------------------------ setup

    async def config(self, guild_id: int) -> dict:
        return await self.bot.db.get_json(guild_id, STAR_KEY) or {}

    async def configure(
        self, guild: discord.Guild, channel: discord.TextChannel | None = None, *, threshold: int | None = None, reward: int | None = None
    ):
        """Create (or reuse) the starboard channel. Returns (channel, created, problems)."""
        channel, created, problems, config = await configure_channel(
            self.bot, guild, STARBOARD, STAR_KEY, channel=channel, defaults={"threshold": DEFAULT_THRESHOLD, "reward": DEFAULT_REWARD}
        )
        changed = False
        for name, value in (("threshold", threshold), ("reward", reward)):
            if value is not None and config.get(name) != value:
                config[name], changed = value, True
        if changed:
            await self.bot.db.set_json(guild.id, STAR_KEY, config)
        return channel, created, problems

    # ------------------------------------------------------------------ reactions

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self._maybe_refresh(payload)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._maybe_refresh(payload)

    async def _maybe_refresh(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is None or str(payload.emoji) != STAR:
            return
        try:
            await self.refresh(payload.guild_id, payload.channel_id, payload.message_id)
        except Exception:
            log.exception("Couldn't update the starboard for message %s", payload.message_id)

    @staticmethod
    def _channel_of(guild: discord.Guild, channel_id: int):
        finder = getattr(guild, "get_channel_or_thread", None) or guild.get_channel
        return finder(channel_id)

    @staticmethod
    def is_public(channel) -> bool:
        """Only messages everybody can read are copied: nothing from a staff, ticket or adult channel."""
        try:
            if channel.is_nsfw():
                return False
            seen = channel.permissions_for(channel.guild.default_role)
            return bool(seen.view_channel and seen.read_message_history)
        except (AttributeError, TypeError):
            return False

    async def count_stars(self, message: discord.Message) -> int:
        """The ⭐ reactions on a message, not counting the author's own and not counting bots."""
        for reaction in message.reactions:
            if str(reaction.emoji) != STAR:
                continue
            if reaction.count > COUNT_LIMIT:
                return reaction.count
            users = [user async for user in reaction.users(limit=COUNT_LIMIT)]
            return len([user for user in users if not user.bot and user.id != message.author.id])
        return 0

    async def refresh(self, guild_id: int, channel_id: int, message_id: int) -> None:
        guild = self.bot.get_guild(guild_id)
        config = await self.config(guild_id)
        if guild is None or not config.get("channel_id"):
            return
        board = guild.get_channel(config["channel_id"])
        if board is None or channel_id == board.id:
            return
        channel = self._channel_of(guild, channel_id)
        if channel is None or not self.is_public(channel):
            return
        lock = self._locks.setdefault((guild_id, message_id), asyncio.Lock())
        try:
            async with lock:
                await self._refresh_locked(guild, board, channel, message_id, config)
        finally:
            if not lock.locked():
                self._locks.pop((guild_id, message_id), None)

    async def _refresh_locked(self, guild, board, channel, message_id: int, config: dict) -> None:
        try:
            message = await channel.fetch_message(message_id)
        except discord.HTTPException:
            return
        if message.author.bot:
            return
        stars = await self.count_stars(message)
        post = await self.bot.db.star_get(guild.id, message.id)
        if post is None and stars < config.get("threshold", DEFAULT_THRESHOLD):
            return
        content, embed = star_line(stars, channel.id), star_embed(message)
        copy = None
        if post is not None and post.star_message_id:
            try:
                copy = await board.fetch_message(post.star_message_id)
            except discord.HTTPException:
                copy = None  # somebody deleted the copy: post a fresh one
        try:
            if copy is not None:
                await copy.edit(content=content, embed=embed)
            else:
                copy = await board.send(content, embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.info("Couldn't post to the starboard in guild %s", guild.id)
            return
        await self.bot.db.star_save(guild.id, message.id, channel.id, message.author.id, copy.id, stars)
        reward = config.get("reward", DEFAULT_REWARD)
        if reward > 0 and stars >= config.get("threshold", DEFAULT_THRESHOLD) and await self.bot.db.star_claim_reward(guild.id, message.id):
            await self.bot.db.eco_adjust(guild.id, message.author.id, wallet=reward)

    # ------------------------------------------------------------------ commands

    starboard = app_commands.Group(
        name="starboard",
        description="Copy the best messages to a starboard",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @starboard.command(name="setup", description="Create the starboard channel and choose how many ⭐ it takes")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        channel="An existing channel to use (empty = make a new one)",
        stars="How many ⭐ a message needs (default 3)",
        reward="Coins the author gets, once, when it makes it (0 = none, default 100)",
    )
    async def starboard_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        stars: app_commands.Range[int, 1, 50] | None = None,
        reward: app_commands.Range[int, 0, MAX_REWARD] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild, channel, threshold=stars, reward=reward)
        config = await self.config(interaction.guild.id)
        lines = [
            f"✅ The starboard is {channel.mention}" + (" (new channel)." if created else "."),
            f"A message needs **{config['threshold']}** {STAR} (not counting its author's own).",
            f"The author gets {coins(config['reward'])} once." if config["reward"] else "No coin reward.",
        ]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @starboard.command(name="off", description="Turn the starboard off (old copies stay)")
    @guarded_sub("manage_guild", bot_perms=())
    async def starboard_off(self, interaction: discord.Interaction) -> None:
        await self.bot.db.set_json(interaction.guild.id, STAR_KEY, {})
        await interaction.response.send_message("✅ The starboard is off.", ephemeral=True)

    @starboard.command(name="status", description="Show the starboard settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def starboard_status(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        channel = interaction.guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            raise ModError("The starboard isn't set up. Use `/config starboard setup`.")
        await interaction.response.send_message(
            f"{STAR} Starboard: {channel.mention} · needs **{config.get('threshold', DEFAULT_THRESHOLD)}** stars · "
            f"reward {coins(config.get('reward', DEFAULT_REWARD))}",
            ephemeral=True,
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Starboard(bot))
