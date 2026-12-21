from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import bookmark_engine as engine
from ..ui import ask_confirmation, build_pages, send_paged
from ..utils import COLOR_INFO, ModError, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

COOLDOWN = 2.0  # seconds between two saves by the same person
MAX_REMEMBERED = 5000


class Bookmarks(commands.Cog):
    """Right-click a message → Apps → Save for later. The bot keeps it for you, sends you a copy in a private message, and /bookmark lists them."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.save_menu = app_commands.ContextMenu(name="Save for later", callback=self.save_message)
        self._last: dict[int, float] = {}

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.save_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.save_menu.name, type=self.save_menu.type)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        """The bot left a server: what people saved from it is forgotten with it."""
        await self.bot.db.bookmark_delete_guild(guild.id)

    # ------------------------------------------------------------------ right-click → Apps → Save for later

    def _slow_down(self, user_id: int) -> None:
        now = time.monotonic()
        if len(self._last) >= MAX_REMEMBERED:
            self._last = {user: at for user, at in self._last.items() if now - at < COOLDOWN}
        if now - self._last.get(user_id, -COOLDOWN) < COOLDOWN:
            raise ModError("Slow down a little, then try again.")
        self._last[user_id] = now

    @staticmethod
    def _text_of(message: discord.Message) -> str:
        """What is worth keeping of the message: its text, or the heading of its embed when it has no text."""
        text = message.content or ""
        if not text.strip():
            for embed in message.embeds:
                text = " — ".join(part for part in (embed.title, embed.description) if part)
                if text:
                    break
        return engine.clean_text(text)

    def _copy(self, row: dict, hidden: bool) -> discord.Embed:
        """The message as it is sent to the member's private messages."""
        url = engine.jump_url(row["guild_id"], row["channel_id"], row["message_id"])
        embed = discord.Embed(title="📌 Saved for later", description=row["content"] or None, color=COLOR_INFO, url=url)
        if hidden:
            embed.description = "*The text isn't kept because the message is in an age-restricted channel. Use the link to open it.*"
        elif row["files"]:
            embed.add_field(name="Files", value=truncate(row["files"], 500), inline=False)
        embed.add_field(name="From", value=f"**{row['author_name'] or 'someone'}**", inline=True)
        embed.add_field(name="Where", value=truncate(f"{row['guild_name']} · #{row['channel_name']}", 200), inline=True)
        embed.add_field(name="Open it", value=f"[Jump to the message]({url})", inline=False)
        embed.set_footer(text="See all of them with /bookmark list in any server where I am")
        return embed

    @app_commands.guild_only()
    async def save_message(self, interaction: discord.Interaction, message: discord.Message) -> None:
        if interaction.guild is None:
            raise ModError("Messages can only be saved from inside a server.")
        self._slow_down(interaction.user.id)
        await interaction.response.defer(ephemeral=True)
        channel = message.channel
        hidden = bool(getattr(channel, "is_nsfw", lambda: False)())
        author = getattr(message.author, "display_name", None) or str(message.author)
        outcome = await self.bot.db.bookmark_add(
            interaction.user.id, interaction.guild.id, message.channel.id, message.id,
            author_id=message.author.id, author_name=discord.utils.remove_markdown(author),
            guild_name=interaction.guild.name, channel_name=getattr(channel, "name", "") or "",
            content="" if hidden else self._text_of(message),
            files="" if hidden else engine.file_names(a.filename for a in message.attachments),
            saved_at=int(time.time()), limit=engine.MAX_PER_USER)
        if outcome == "full":
            raise ModError(f"You have saved {engine.MAX_PER_USER} messages already, which is the most I keep. Remove some with `/bookmark remove` first.")
        if outcome == "again":
            await interaction.followup.send("📌 You already saved that message. See `/bookmark list`.", ephemeral=True)
            return
        row = (await self.bot.db.bookmark_list(interaction.user.id, 1))[0]
        sent = True
        try:
            await interaction.user.send(embed=self._copy(row, hidden), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            sent = False
        await interaction.followup.send(
            "📌 Saved! I sent you a copy in a private message. See them all with `/bookmark list`." if sent
            else "📌 Saved! (I couldn't send you a private message, so allow messages from this server's members to get copies.) See them with `/bookmark list`.",
            ephemeral=True)

    # ------------------------------------------------------------------ /bookmark

    bookmark = app_commands.Group(name="bookmark", description="Messages you saved for later", guild_only=True)

    @bookmark.command(name="list", description="See the messages you saved (newest first)")
    async def bookmark_list(self, interaction: discord.Interaction) -> None:
        rows = await self.bot.db.bookmark_list(interaction.user.id)
        lines = [f"**{number}.** {engine.describe(row)}" for number, row in enumerate(rows, start=1)]
        pages = build_pages(f"📌 Your saved messages ({len(rows)}/{engine.MAX_PER_USER})", lines, per_page=6, color=COLOR_INFO,
                            empty="You haven't saved anything. Right-click a message → Apps → **Save for later**.")
        await send_paged(interaction, pages)

    @bookmark.command(name="remove", description="Forget one saved message")
    @app_commands.describe(number="Its number in /bookmark list")
    async def bookmark_remove(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, 1000]) -> None:
        rows = await self.bot.db.bookmark_list(interaction.user.id)
        if number > len(rows):
            raise ModError("You don't have a saved message with that number. Check `/bookmark list`.")
        await self.bot.db.bookmark_remove(interaction.user.id, rows[number - 1]["id"])
        await interaction.response.send_message(f"✅ Removed saved message {number}. (The numbers in the list move up by one.)", ephemeral=True)

    @bookmark.command(name="clear", description="Forget all the messages you saved")
    async def bookmark_clear(self, interaction: discord.Interaction) -> None:
        count = await self.bot.db.bookmark_count(interaction.user.id)
        if not count:
            raise ModError("You haven't saved anything.")
        if not await ask_confirmation(interaction, f"Forget all **{count}** saved messages? This can't be undone."):
            return
        removed = await self.bot.db.bookmark_clear(interaction.user.id)
        await interaction.followup.send(f"✅ Removed {removed} saved message{'s' if removed != 1 else ''}.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Bookmarks(bot))
