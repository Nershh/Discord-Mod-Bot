from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import bracket_engine as engine
from ..bracket_engine import BracketError
from ..helpers import chunk_lines
from ..utils import ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

BRACKET_COLOR = 0xE67E22


def _escape(name: str) -> str:
    return discord.utils.escape_markdown(discord.utils.escape_mentions(name))


def bracket_embed(bracket: engine.Bracket, title: str, author: discord.abc.User) -> discord.Embed:
    """The drawn bracket as one embed: every first-round match, then the rounds that follow."""
    first = bracket.rounds[0]
    summary = f"**{len(bracket.entrants)} entrants** · random draw"
    if bracket.byes:
        summary += f" · {bracket.byes} {'bye' if bracket.byes == 1 else 'byes'} (those players skip round 1)"
    embed = discord.Embed(title=f"🏆 {title}", description=summary, color=BRACKET_COLOR)
    pages = chunk_lines(engine.first_round_lines(bracket, _escape), limit=1000)
    for index, page in enumerate(pages):
        name = f"{first[0]} — {first[1]} {'match' if first[1] == 1 else 'matches'}" if index == 0 else "​"
        embed.add_field(name=name, value="\n".join(page), inline=False)
    later = [f"**{name}** — {count} {'match' if count == 1 else 'matches'}" for name, count in bracket.rounds[1:]]
    if later:
        embed.add_field(name="Then", value=" → ".join(later), inline=False)
    embed.set_footer(text=f"Drawn by {author.display_name}")
    return embed


class ShuffleView(discord.ui.View):
    """One button that redraws the same names. Only the person who made the bracket (or a moderator) can use it."""

    def __init__(self, names: list[str], title: str, author: discord.Member) -> None:
        super().__init__(timeout=900)
        self.names = names
        self.title = title
        self.author = author
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        allowed = member.id == self.author.id or (
            isinstance(member, discord.Member) and member.guild_permissions.manage_messages
        )
        if not allowed:
            await interaction.response.send_message("Only the person who made this bracket can shuffle it.", ephemeral=True)
        return allowed

    @discord.ui.button(label="Shuffle again", emoji="🔀", style=discord.ButtonStyle.secondary)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        bracket = engine.make_bracket(self.names, random.Random())
        await interaction.response.edit_message(embed=bracket_embed(bracket, self.title, self.author), view=self)

    async def on_timeout(self) -> None:
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Bracket shuffle failed", exc_info=error)


class Brackets(commands.Cog):
    """/bracket: type some names, get a randomly drawn knockout bracket."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    @app_commands.command(name="bracket", description="Randomly draw a knockout bracket from a list of names")
    @app_commands.guild_only()
    @app_commands.describe(
        names="Names separated by commas, like: Sam, Alex, Jo, Max (2 to 64 names)",
        title="What the tournament is called",
    )
    async def bracket(
        self,
        interaction: discord.Interaction,
        names: app_commands.Range[str, 1, 3000],
        title: app_commands.Range[str, 1, 80] = "Tournament",
    ) -> None:
        try:
            parsed = engine.parse_names(names)
        except BracketError as error:
            raise ModError(str(error)) from None
        drawn = engine.make_bracket(parsed, random.Random())
        view = ShuffleView(parsed, title, interaction.user)
        await interaction.response.send_message(
            embed=bracket_embed(drawn, title, interaction.user), view=view, allowed_mentions=discord.AllowedMentions.none()
        )
        view.message = await interaction.original_response()


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Brackets(bot))
