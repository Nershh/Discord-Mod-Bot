from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import TYPE_CHECKING, Iterable

import discord
from discord import app_commands
from discord.ext import commands

from .. import casino_engine as engine
from .. import casino_switches as switches
from ..economy_engine import AmountError, coins, parse_amount
from ..events import quest_progress
from .channelrules import command_path
from ..utils import COLOR_DANGER, COLOR_SUCCESS, COLOR_WARN, ModError, guarded_sub

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F
SWITCH_CACHE_SECONDS = 300  # how long a server's list of switched-off games is kept before it is read again
THROTTLE_SECONDS = 2.5  # minimum time between two casino commands from the same member
HAND_TIMEOUT = 120  # a blackjack hand stands automatically when you stop clicking
CUPS_TIMEOUT = 120  # if you never pick a cup, the bet is returned
PLAY_AGAIN_TIMEOUT = 180  # how long "Play again" stays under a finished game
MINES_TIMEOUT = 180  # a mines game is cashed out automatically when you stop clicking


def _bet_choices() -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=f"{bet.label} (pays {bet.multiplier}x)", value=bet.key) for bet in engine.ROULETTE_BETS]


def _blackjack_embed(game: engine.Blackjack, member: discord.abc.User, *, reveal: bool, footer: str | None = None) -> discord.Embed:
    dealer_total = engine.hand_value(game.dealer)
    player_total = engine.hand_value(game.player)
    embed = discord.Embed(title="🃏 Blackjack", color=GOLD)
    embed.add_field(
        name=f"Dealer ({dealer_total})" if reveal else "Dealer",
        value=engine.hand_text(game.dealer, hide_second=not reveal),
        inline=False,
    )
    embed.add_field(name=f"{member.display_name} ({player_total})", value=engine.hand_text(game.player), inline=False)
    embed.add_field(name="Bet", value=coins(game.total_bet), inline=True)
    if footer:
        embed.set_footer(text=footer)
    return embed


OUTCOME_TEXT = {
    "blackjack": ("🎉 Blackjack! Pays 3 to 2.", COLOR_SUCCESS),
    "win": ("✅ You win!", COLOR_SUCCESS),
    "dealer_bust": ("✅ The dealer went over 21. You win!", COLOR_SUCCESS),
    "push": ("🤝 Push — you get your bet back.", COLOR_WARN),
    "lose": ("❌ The dealer wins.", COLOR_DANGER),
    "bust": ("💥 Bust! You went over 21.", COLOR_DANGER),
}


class PlayAgainView(discord.ui.View):
    """"Play again" under a finished game: the same game with the same bet and choices, for the same player."""

    def __init__(self, cog: "Casino", user: discord.abc.User, game: str, bet: int, **options) -> None:
        super().__init__(timeout=PLAY_AGAIN_TIMEOUT)
        self.cog, self.user_id, self.game, self.bet, self.options = cog, user.id, game, bet, options
        self.origin: discord.Interaction | None = None  # the press or command that put the button there
        self.message: discord.Message | None = None  # or the message itself, when it was edited without a press
        self.used = False
        self.again.label = f"Play again ({bet:,})"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("That button is for the player. Start your own with `/casino`.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Play again", emoji="🔁", style=discord.ButtonStyle.secondary)
    async def again(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.play_again(interaction, self)

    async def on_timeout(self) -> None:
        try:
            if self.message is not None:
                await self.message.edit(view=None)
            elif self.origin is not None:
                await self.origin.edit_original_response(view=None)
        except discord.HTTPException:
            pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Play again failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that game.", ephemeral=True)


class BlackjackView(discord.ui.View):
    """Hit / Stand / Double buttons for one hand. Only the player who started it can press them."""

    label = "blackjack hand"

    def __init__(self, cog: "Casino", user: discord.Member, game: engine.Blackjack) -> None:
        super().__init__(timeout=HAND_TIMEOUT)
        self.cog = cog
        self.user = user
        self.game = game
        self.message: discord.Message | None = None
        self.settled = False
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.double.disabled = not self.game.can_double

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your hand — start your own with `/casino blackjack`.", ephemeral=True)
            return False
        return True

    async def settle(self, interaction: discord.Interaction | None, *, again: bool = True) -> None:
        """Pay out and show the final table. Safe to call more than once. `again` offers a "Play again" button."""
        if self.settled:
            return
        self.settled = True
        self.stop()
        self.cog.release(self.user, self)
        game = self.game
        account = None
        try:
            if game.payout:
                account = await self.cog.bot.db.eco_adjust(self.user.guild.id, self.user.id, wallet=game.payout)
            else:
                account = await self.cog.bot.db.eco_get(self.user.guild.id, self.user.id)
        except Exception:
            log.exception("Couldn't pay out a blackjack hand for %s", self.user.id)
        text, color = OUTCOME_TEXT[game.outcome]
        net = game.payout - game.total_bet
        result = f"{text}\n{'Won' if net > 0 else 'Lost' if net < 0 else 'Even:'} {coins(abs(net))}" if net else text
        embed = _blackjack_embed(game, self.user, reveal=True, footer=f"Wallet: {account.wallet:,}" if account else None)
        embed.color = color
        embed.description = result
        replay = PlayAgainView(self.cog, self.user, "blackjack", game.bet) if again else None
        if interaction is not None:
            if replay is not None:
                replay.origin = interaction
            await interaction.response.edit_message(embed=embed, view=replay)
        elif self.message is not None:
            if replay is not None:
                replay.message = self.message
            try:
                await self.message.edit(embed=embed, view=replay)
            except discord.HTTPException:
                pass

    async def _continue_or_settle(self, interaction: discord.Interaction) -> None:
        if self.game.finished:
            await self.settle(interaction)
            return
        self._sync_buttons()
        await interaction.response.edit_message(embed=_blackjack_embed(self.game, self.user, reveal=False), view=self)

    @discord.ui.button(label="Hit", emoji="🃏", style=discord.ButtonStyle.primary)
    async def hit(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.game.hit()
        await self._continue_or_settle(interaction)

    @discord.ui.button(label="Stand", emoji="✋", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.game.stand()
        await self.settle(interaction)

    @discord.ui.button(label="Double", emoji="💰", style=discord.ButtonStyle.success)
    async def double(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not self.game.can_double:
            await interaction.response.send_message("You can only double on your first two cards.", ephemeral=True)
            return
        paid = await self.cog.bot.db.eco_adjust(self.user.guild.id, self.user.id, wallet=-self.game.bet)
        if paid is None:
            await interaction.response.send_message(
                f"You need another {coins(self.game.bet)} in your wallet to double.", ephemeral=True
            )
            return
        self.game.double()
        await self.settle(interaction)

    async def abandon(self) -> None:
        """The player walked away (or the bot is shutting down): stand, pay what the hand is worth and close the table."""
        if not self.settled and not self.game.finished:
            self.game.stand()
        await self.settle(None, again=False)

    async def on_timeout(self) -> None:
        await self.abandon()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Blackjack button failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that hand.", ephemeral=True)


# --------------------------------------------------------------------------- cups

CUP_NAMES = ("Cup 1", "Cup 2", "Cup 3")


def _cups_embed(game: engine.Cups, member: discord.abc.User, *, description: str | None = None, color: int = GOLD) -> discord.Embed:
    if game.finished:
        row = " ".join("⚽" if cup == game.ball else "💨" for cup in range(engine.CUPS))
    else:
        row = " ".join("🥤" for _ in range(engine.CUPS))
    text = f"## {row}\n" + (
        description
        or f"The ball is hidden under one of the cups. Find it and your bet comes back **{engine.CUPS_MULTIPLIER}x**!"
    )
    embed = discord.Embed(title="🥤 Cups", description=text, color=color)
    embed.add_field(name="Bet", value=coins(game.bet), inline=True)
    embed.add_field(name="Pays", value=f"{engine.CUPS_MULTIPLIER}x · 1 in {engine.CUPS}", inline=True)
    return embed


class CupsView(discord.ui.View):
    """Three cup buttons. Only the player who started the game can press them; one pick ends the game."""

    label = "cups game"

    def __init__(self, cog: "Casino", user: discord.Member, game: engine.Cups) -> None:
        super().__init__(timeout=CUPS_TIMEOUT)
        self.cog = cog
        self.user = user
        self.game = game
        self.message: discord.Message | None = None
        self.settled = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your game — start your own with `/casino cups`.", ephemeral=True)
            return False
        return True

    async def settle(self, interaction: discord.Interaction | None, *, note: str | None = None, again: bool = True) -> None:
        """Pay out (or give the bet back if no cup was picked) and show the result. Safe to call more than once."""
        if self.settled:
            return
        self.settled = True
        self.stop()
        self.cog.release(self.user, self)
        game = self.game
        returned = not game.finished
        payout = game.bet if returned else game.payout
        account = None
        try:
            if payout:
                account = await self.cog.bot.db.eco_adjust(self.user.guild.id, self.user.id, wallet=payout)
            else:
                account = await self.cog.bot.db.eco_get(self.user.guild.id, self.user.id)
        except Exception:
            log.exception("Couldn't pay out a cups game for %s", self.user.id)
        if returned:
            result, color = note or "⏰ You didn't pick a cup, so your bet was returned.", COLOR_WARN
        else:
            chosen = f"You picked **cup {game.picked + 1}**. The ball was under **cup {game.ball + 1}**.\n"
            result = chosen + Casino._result_line(game.bet, engine.CUPS_MULTIPLIER if game.won else 0)
            color = COLOR_SUCCESS if game.won else COLOR_DANGER
        if account is None:
            result += "\n⚠️ I couldn't update your wallet just now — please tell a moderator."
        embed = _cups_embed(game, self.user, description=result, color=color)
        if account is not None:
            embed.set_footer(text=f"Wallet: {account.wallet:,}")
        replay = PlayAgainView(self.cog, self.user, "cups", game.bet) if again else None
        if interaction is not None:
            if replay is not None:
                replay.origin = interaction
            await interaction.response.edit_message(embed=embed, view=replay)
        elif self.message is not None:
            if replay is not None:
                replay.message = self.message
            try:
                await self.message.edit(embed=embed, view=replay)
            except discord.HTTPException:
                pass

    async def _pick(self, interaction: discord.Interaction, cup: int) -> None:
        if self.settled:
            await interaction.response.send_message("That game is over.", ephemeral=True)
            return
        self.game.pick(cup)
        await self.settle(interaction)

    @discord.ui.button(label=CUP_NAMES[0], emoji="🥤", style=discord.ButtonStyle.primary)
    async def cup_one(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, 0)

    @discord.ui.button(label=CUP_NAMES[1], emoji="🥤", style=discord.ButtonStyle.primary)
    async def cup_two(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, 1)

    @discord.ui.button(label=CUP_NAMES[2], emoji="🥤", style=discord.ButtonStyle.primary)
    async def cup_three(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, 2)

    async def abandon(self) -> None:
        """The player walked away (or the bot is shutting down): the bet goes back to the wallet."""
        await self.settle(None, again=False)

    async def on_timeout(self) -> None:
        await self.abandon()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Cups button failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that game.", ephemeral=True)


# --------------------------------------------------------------------------- mines

MINES_GEM = "💎"
MINES_HIDDEN = "⬜"
CASH_OUT_TEXT = "💰 Press **Cash out** to stop and keep what you've won so far."


def _x(hundredths: int) -> str:
    return f"{hundredths / 100:.2f}x"


def _mines_examples() -> str:
    """A few payouts for the odds screen: what the 1st, 3rd and 5th safe tile pay with different numbers of mines."""
    lines = []
    for mines in (1, 3, 5, 10, 24):
        steps = [k for k in (1, 3, 5) if k <= engine.MINES_TILES - mines]
        values = " · ".join(f"{k} safe: {_x(engine.mines_multiplier_hundredths(mines, k))}" for k in steps)
        lines.append(f"**{mines} mine{'s' if mines != 1 else ''}** — {values}")
    return "\n".join(lines)


def _mines_embed(game: engine.Mines, member: discord.abc.User, *, description: str | None = None, color: int = GOLD) -> discord.Embed:
    plural = "mine" if game.mines == 1 else "mines"
    embed = discord.Embed(title=f"💣 Mines — {game.mines} {plural} on the board", color=color)
    if description is None:
        description = (
            f"Open tiles to find {MINES_GEM}. Every one you find raises your payout, but open a 💣 and the bet is gone.\n"
            "Press **Cash out** (under the board) any time to keep your winnings."
        )
    embed.description = description
    embed.add_field(name="Bet", value=coins(game.bet), inline=True)
    embed.add_field(name="Found", value=f"{MINES_GEM} {game.safe_found} / {game.safe_total}", inline=True)
    if game.finished:
        return embed
    if game.safe_found:
        embed.add_field(
            name="Cash out now",
            value=f"{coins(engine.mines_payout(game.bet, game.mines, game.safe_found))} ({_x(game.multiplier_hundredths)})",
            inline=True,
        )
    else:
        embed.add_field(name="Cash out now", value=f"{coins(game.bet)} (bet back)", inline=True)
    upcoming = game.next_multiplier_hundredths
    if upcoming is not None:
        embed.add_field(
            name="Next tile",
            value=f"{_x(upcoming)} · {game.chance_next_is_safe * 100:.0f}% chance it's safe",
            inline=False,
        )
    return embed


class TileButton(discord.ui.Button):
    """One square of the 5x5 board."""

    def __init__(self, session: "MinesSession", index: int) -> None:
        super().__init__(style=discord.ButtonStyle.secondary, emoji=MINES_HIDDEN, row=index // engine.MINES_SIDE)
        self.session = session
        self.index = index

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.session.open_tile(interaction, self.index)


class MinesBoardView(discord.ui.View):
    """The 5x5 grid of tiles. Discord allows 25 buttons on a message and the grid uses all of them."""

    def __init__(self, session: "MinesSession") -> None:
        super().__init__(timeout=MINES_TIMEOUT)
        self.session = session
        self.tiles = [TileButton(session, index) for index in range(engine.MINES_TILES)]
        for tile in self.tiles:
            self.add_item(tile)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.session.check_player(interaction)

    def show(self, *, over: bool) -> None:
        """Draw the tiles. While playing, opened tiles are green gems; at the end every mine and gem is shown."""
        game = self.session.game
        for index, tile in enumerate(self.tiles):
            opened = index in game.revealed
            if over and index in game.mine_tiles:
                tile.style, tile.emoji, tile.disabled = discord.ButtonStyle.danger, "💥" if index == game.hit else "💣", True
            elif opened:
                tile.style, tile.emoji, tile.disabled = discord.ButtonStyle.success, MINES_GEM, True
            elif over:
                tile.style, tile.emoji, tile.disabled = discord.ButtonStyle.secondary, MINES_GEM, True
            else:
                tile.style, tile.emoji, tile.disabled = discord.ButtonStyle.secondary, MINES_HIDDEN, False

    async def on_timeout(self) -> None:
        await self.session.abandon("timeout")

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Mines tile failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that game.", ephemeral=True)


class MinesCashOutView(discord.ui.View):
    """The Cash out button. It lives in its own message because the 5x5 grid uses every button Discord allows."""

    def __init__(self, session: "MinesSession") -> None:
        super().__init__(timeout=None)
        self.session = session

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.session.check_player(interaction)

    @discord.ui.button(label="Cash out", emoji="💰", style=discord.ButtonStyle.success)
    async def cash_out(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.session.cash_out(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Mines cash out failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that game.", ephemeral=True)


MINES_ENDINGS_TEXT = {  # what the Cash out message says once the game is over
    "boom": "💥 Game over.",
    "cashed": "💰 Cashed out.",
    "cleared": "🏆 Paid out.",
    "returned": "↩️ Bet returned.",
}
MINES_ENDINGS = {
    "boom": COLOR_DANGER,
    "cashed": COLOR_SUCCESS,
    "cleared": COLOR_SUCCESS,
    "returned": COLOR_WARN,
}


class MinesSession:
    """One game of mines: the board message, the Cash out message and the rules, tied together.

    Every move takes the lock, so a tile press and a cash-out press that arrive together are handled one after the
    other, and a game is paid out exactly once.
    """

    label = "mines game"

    def __init__(self, cog: "Casino", user: discord.Member, game: engine.Mines, channel) -> None:
        self.cog, self.user, self.game, self.channel = cog, user, game, channel
        self.lock = asyncio.Lock()
        self.settled = False
        self.board_view = MinesBoardView(self)
        self.cash_view = MinesCashOutView(self)
        self.board_message = None  # the message with the 5x5 grid
        self.cash_message = None  # the message with the Cash out button

    # ---- who may press

    async def check_player(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your game — start your own with `/casino mines`.", ephemeral=True)
            return False
        return True

    # ---- editing the two messages

    async def _edit(self, message, **kwargs) -> None:
        """Change a message the bot posted earlier. Falls back to the channel when the 15 minutes an interaction
        allows for editing have run out."""
        if message is None:
            return
        try:
            await message.edit(**kwargs)
            return
        except discord.HTTPException:
            pass
        try:
            await self.channel.get_partial_message(message.id).edit(**kwargs)
        except (discord.HTTPException, AttributeError):
            log.warning("Couldn't update a mines message for %s", self.user.id)

    # ---- moves

    async def open_tile(self, interaction: discord.Interaction, index: int) -> None:
        async with self.lock:
            if self.settled:
                await interaction.response.send_message("That game is over.", ephemeral=True)
                return
            result = self.game.reveal(index)
            if result == "already":
                await interaction.response.defer()
                return
            if self.game.finished:  # a mine, or the board is cleared (or the 300x limit was reached)
                await self._finish(interaction, "board")
                return
            self.board_view.show(over=False)
            await interaction.response.edit_message(embed=_mines_embed(self.game, self.user), view=self.board_view)

    async def cash_out(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            if self.settled:
                await interaction.response.send_message("That game is over.", ephemeral=True)
                return
            self.game.cash_out()
            await self._finish(interaction, "cash")

    async def abandon(self, reason: str = "timeout") -> None:
        """The player stopped playing, or the bot is shutting down: cash out (or return the bet) and close the board."""
        async with self.lock:
            if self.settled:
                return
            self.game.cash_out()
            if reason == "shutdown":
                note = "🔌 The bot is restarting, so your game was ended."
            elif reason == "button":
                note = "⚠️ I couldn't post the Cash out button, so the game was cancelled."
            else:
                note = "⏰ You stopped playing, so I ended the game."
            await self._finish(None, None, note=note)

    # ---- the end

    async def _finish(self, interaction: discord.Interaction | None, source: str | None, *, note: str | None = None) -> None:
        """Pay out and show the final board. `source` is where the press came from: "board", "cash" or None (no press)."""
        self.settled = True
        self.board_view.stop()
        self.cash_view.stop()
        self.cog.release(self.user, self)
        game = self.game
        payout = game.payout
        account = None
        try:
            if payout:
                account = await self.cog.bot.db.eco_adjust(self.user.guild.id, self.user.id, wallet=payout)
            else:
                account = await self.cog.bot.db.eco_get(self.user.guild.id, self.user.id)
        except Exception:
            log.exception("Couldn't pay out a mines game for %s", self.user.id)
        net = payout - game.bet
        if game.state == "boom":
            headline = f"💥 **Boom!** You opened a mine and lost {coins(game.bet)}."
        elif game.state == "returned":
            headline = "↩️ You didn't open any tile, so your bet was returned."
        else:
            if game.state == "cleared":
                title = (
                    "🏆 **You found every gem!**"
                    if game.safe_found == game.safe_total
                    else f"🏆 **You hit the {engine.MINES_MAX_MULTIPLIER_HUNDREDTHS // 100}x limit!**"
                )
            else:
                title = f"💰 **Cashed out at {_x(game.multiplier_hundredths)}.**"
            headline = f"{title} " + (f"You won {coins(net)}!" if net > 0 else "You get your bet back.")
        if note:
            headline = f"{note}\n{headline}"
        if account is None:
            headline += "\n⚠️ I couldn't update your wallet just now — please tell a moderator."
        embed = _mines_embed(game, self.user, description=headline, color=MINES_ENDINGS[game.state])
        if account is not None:
            embed.set_footer(text=f"Wallet: {account.wallet:,}")
        self.board_view.show(over=True)
        board = dict(embed=embed, view=self.board_view)
        replay = None
        if source is not None:  # not when it timed out or the bot is restarting
            replay = PlayAgainView(self.cog, self.user, "mines", game.bet, mines=game.mines)
            if source == "cash":
                replay.origin = interaction
            else:
                replay.message = self.cash_message
        cash = dict(content=f"{MINES_ENDINGS_TEXT[game.state]}", view=replay)
        if source == "board":
            await interaction.response.edit_message(**board)
            await self._edit(self.cash_message, **cash)
        elif source == "cash":
            await interaction.response.edit_message(**cash)
            await self._edit(self.board_message, **board)
        else:
            await self._edit(self.board_message, **board)
            await self._edit(self.cash_message, **cash)


def games_embed(off: frozenset[str]) -> discord.Embed:
    lines = []
    for game in switches.GAMES:
        state = "🚫 **off**" if game.key in off else "✅ on"
        lines.append(f"{game.emoji} **{game.label}** — {state} · _{game.blurb}_")
    embed = discord.Embed(title="🎲 Casino games on this server", description="\n".join(lines), color=COLOR_WARN if off else COLOR_SUCCESS)
    embed.set_footer(text="Press a button to switch that game on or off. It takes effect at once; games already being played finish normally.")
    return embed


class GamesPanel(discord.ui.View):
    """One button per game (green = on, red = off) plus switch-all buttons. Only the staff member who opened it can use it."""

    def __init__(self, cog: "Casino", guild_id: int, author_id: int, off: frozenset[str], *, timeout: float = 300) -> None:
        super().__init__(timeout=timeout)
        self.cog = cog
        self.guild_id = guild_id
        self.author_id = author_id
        self.off = off
        self.interaction: discord.Interaction | None = None
        for index, game in enumerate(switches.GAMES):
            button = discord.ui.Button(label=game.label, emoji=game.emoji, row=index // 3)
            button.callback = self._toggle_callback(game.key)
            self.add_item(button)
        every_on = discord.ui.Button(label="Switch all on", style=discord.ButtonStyle.secondary, row=3)
        every_on.callback = self._all_callback(True)
        every_off = discord.ui.Button(label="Switch all off", style=discord.ButtonStyle.secondary, row=3)
        every_off.callback = self._all_callback(False)
        self.add_item(every_on)
        self.add_item(every_off)
        self._paint()

    def _paint(self) -> None:
        for button, game in zip(self.children, switches.GAMES):
            is_off = game.key in self.off
            button.style = discord.ButtonStyle.danger if is_off else discord.ButtonStyle.success
            button.label = f"{game.label}: {'off' if is_off else 'on'}"

    def embed(self) -> discord.Embed:
        return games_embed(self.off)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        permissions = getattr(interaction.user, "guild_permissions", None)
        if interaction.user.id != self.author_id or permissions is None or not permissions.manage_guild:
            await interaction.response.send_message("This panel belongs to the staff member who opened it.", ephemeral=True)
            return False
        return True

    def _toggle_callback(self, key: str):
        async def callback(interaction: discord.Interaction) -> None:
            self.off = await self.cog.toggle_game(self.guild_id, key)
            await self._refresh(interaction)

        return callback

    def _all_callback(self, on: bool):
        async def callback(interaction: discord.Interaction) -> None:
            self.off = await self.cog.set_all_games(self.guild_id, on=on)
            await self._refresh(interaction)

        return callback

    async def _refresh(self, interaction: discord.Interaction) -> None:
        self._paint()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def on_timeout(self) -> None:
        for child in self.children:
            child.disabled = True
        if self.interaction is not None:
            try:
                await self.interaction.edit_original_response(view=self)
            except discord.HTTPException:
                pass


class Casino(commands.Cog):
    """Coin games: coinflip, slots, roulette, blackjack, cups and mines (odds: /casino odds). Duels, robberies and heists
    are folded into /casino too (see command_folds.py); /casino games switches any of them off for a server."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()
        self.active: dict[tuple[int, int], object] = {}  # members in the middle of a blackjack, cups or mines game
        self._last_play: dict[tuple[int, int], float] = {}
        self._off: dict[int, tuple[float, frozenset[str]]] = {}  # server id -> (when to look again, games that are off)
        self._off_lock = asyncio.Lock()

    casino = app_commands.Group(
        name="casino", description="Casino games, duels, robberies and heists: play for coins", guild_only=True
    )

    async def cog_unload(self) -> None:
        """Close the games that are still open (a closing bot would lose those bets otherwise)."""
        for game in list(self.active.values()):
            try:
                if isinstance(game, MinesSession):
                    await game.abandon("shutdown")
                else:
                    await game.abandon()
            except Exception:
                log.exception("Couldn't close an open casino game")
        self.active.clear()

    # ------------------------------------------------------------------ games that are switched off

    async def switched_off(self, guild_id: int) -> frozenset[str]:
        """The games staff have switched off in this server (read again every few minutes, and at once after a change)."""
        cached = self._off.get(guild_id)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        off = switches.switched_off(await self.bot.db.get_json(guild_id, switches.KV_KEY))
        self._off[guild_id] = (time.monotonic() + SWITCH_CACHE_SECONDS, off)
        return off

    async def toggle_game(self, guild_id: int, key: str) -> frozenset[str]:
        """Switch one game the other way round and remember it. Reads the saved list first, so two staff members
        pressing buttons at the same time can't undo each other."""
        async with self._off_lock:
            self._off.pop(guild_id, None)
            return await self._save_off(guild_id, switches.toggled(await self.switched_off(guild_id), key))

    async def set_games_off(self, guild_id: int, off: Iterable[str]) -> frozenset[str]:
        """Make exactly these games the switched-off ones (the dashboard saves the whole list at once)."""
        async with self._off_lock:
            return await self._save_off(guild_id, frozenset(key for key in off if key in switches.BY_KEY))

    async def set_all_games(self, guild_id: int, *, on: bool) -> frozenset[str]:
        async with self._off_lock:
            return await self._save_off(guild_id, frozenset() if on else frozenset(switches.KEYS))

    async def _save_off(self, guild_id: int, off: frozenset[str]) -> frozenset[str]:
        if off:
            await self.bot.db.set_json(guild_id, switches.KV_KEY, switches.to_record(off))
        else:
            await self.bot.db.delete_json(guild_id, switches.KV_KEY)
        self._off[guild_id] = (time.monotonic() + SWITCH_CACHE_SECONDS, off)
        return off

    async def allow(self, interaction: discord.Interaction) -> bool:
        """The command tree asks this before every slash command: False (after telling the member) when the game is off."""
        try:
            data = getattr(interaction, "data", None) or {}
            if interaction.guild is None or data.get("type", 1) != 1:
                return True
            game = switches.game_for_path(command_path(data))
            if game is None or game.key not in await self.switched_off(interaction.guild.id):
                return True
        except Exception:
            log.exception("Couldn't check whether a casino game is switched off")
            return True  # a bug here must never stop every game
        await interaction.response.send_message(switches.refusal(game), ephemeral=True)
        return False

    # ------------------------------------------------------------------ open games

    def release(self, user: discord.abc.User, game: object) -> None:
        """The member's game is over: they may start another one."""
        key = (user.guild.id, user.id)
        if self.active.get(key) is game:
            del self.active[key]

    def _check_free(self, interaction: discord.Interaction) -> tuple[int, int]:
        key = (interaction.guild.id, interaction.user.id)
        if key in self.active:
            raise ModError(f"You already have a {self.active[key].label} going. Finish it first!")
        return key

    # ------------------------------------------------------------------ shared steps

    def _throttle(self, interaction: discord.Interaction) -> None:
        key = (interaction.guild.id, interaction.user.id)
        now = time.monotonic()
        if now - self._last_play.get(key, 0.0) < THROTTLE_SECONDS:
            raise ModError("Slow down a little — one game at a time!")
        self._last_play[key] = now
        if len(self._last_play) > 5000:
            self._last_play = {k: t for k, t in self._last_play.items() if now - t < THROTTLE_SECONDS}

    async def _take_bet(self, interaction: discord.Interaction, text: str) -> int:
        """Work out the bet from what was typed and take it from the wallet right away."""
        self._throttle(interaction)
        account = await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)
        try:
            bet = parse_amount(text, account.wallet, minimum=engine.MIN_BET, maximum=engine.MAX_BET)
        except AmountError as error:
            raise ModError(f"{error} (Bets are {coins(engine.MIN_BET)} to {coins(engine.MAX_BET)}.)") from None
        if await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=-bet) is None:
            raise ModError("You don't have that many coins in your wallet any more.")
        quest_progress(self.bot, interaction.guild.id, interaction.user.id, "casino", channel_id=interaction.channel_id)
        return bet

    async def _pay_out(self, interaction: discord.Interaction, bet: int, multiplier: int):
        if multiplier:
            return await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=bet * multiplier)
        return await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)

    async def _finished(self, interaction: discord.Interaction, embed: discord.Embed, game: str, bet: int, **options) -> None:
        """Send the result of a one-press game with its "Play again" button."""
        view = PlayAgainView(self, interaction.user, game, bet, **options)
        view.origin = interaction
        await interaction.response.send_message(embed=embed, view=view)

    async def play_again(self, interaction: discord.Interaction, view: PlayAgainView) -> None:
        """The same game once more. Everything a typed command checks is checked again here."""
        if view.used:
            await interaction.response.defer()
            return
        view.used = True
        try:
            if view.game in await self.switched_off(interaction.guild.id):
                raise ModError(switches.refusal(switches.BY_KEY[view.game]))
            command = getattr(self, view.game)
            await command.callback(self, interaction, str(view.bet), **view.options)
        except ModError as error:
            view.used = False  # nothing was played, so the button still works
            if interaction.response.is_done():
                await interaction.followup.send(str(error), ephemeral=True)
            else:
                await interaction.response.send_message(str(error), ephemeral=True)
            return
        view.stop()
        try:
            await interaction.message.edit(view=None)  # one button, one more game
        except (discord.HTTPException, AttributeError):
            pass

    @staticmethod
    def _result_line(bet: int, multiplier: int) -> str:
        net = bet * multiplier - bet
        if net > 0:
            return f"✅ You won {coins(net)}!"
        if net == 0:
            return "🤝 You get your bet back."
        return f"❌ You lost {coins(bet)}."

    # ------------------------------------------------------------------ games

    @casino.command(name="coinflip", description="Call heads or tails: win and your bet doubles")
    @app_commands.describe(bet="How many coins: 100, 1.5k, half or all", side="Heads or tails")
    @app_commands.choices(side=[app_commands.Choice(name="Heads", value="heads"), app_commands.Choice(name="Tails", value="tails")])
    async def coinflip(self, interaction: discord.Interaction, bet: str, side: app_commands.Choice[str]) -> None:
        amount = await self._take_bet(interaction, bet)
        won = engine.coinflip(self.rng)
        landed = side.value if won else ("tails" if side.value == "heads" else "heads")
        multiplier = engine.COINFLIP_MULTIPLIER if won else 0
        account = await self._pay_out(interaction, amount, multiplier)
        embed = discord.Embed(
            title=f"🪙 It's {landed}!",
            description=f"You called **{side.value}**.\n{self._result_line(amount, multiplier)}",
            color=COLOR_SUCCESS if won else COLOR_DANGER,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        await self._finished(interaction, embed, "coinflip", amount, side=side)

    @casino.command(name="slots", description="Spin the slot machine: match symbols to win")
    @app_commands.describe(bet="How many coins: 100, 1.5k, half or all")
    async def slots(self, interaction: discord.Interaction, bet: str) -> None:
        amount = await self._take_bet(interaction, bet)
        reels = engine.spin_slots(self.rng)
        multiplier = engine.slots_multiplier(reels)
        account = await self._pay_out(interaction, amount, multiplier)
        if multiplier > engine.SLOT_PAIR:
            headline = "🎉 JACKPOT!" if multiplier >= 100 else "🎉 Three of a kind!"
        elif multiplier == engine.SLOT_PAIR:
            headline = "Two of a kind"
        else:
            headline = "No match"
        embed = discord.Embed(
            title="🎰 Slots",
            description=f"## {' | '.join(reels)}\n**{headline}**"
            + (f" — pays {multiplier}x" if multiplier > engine.SLOT_PAIR else "")
            + f"\n{self._result_line(amount, multiplier)}",
            color=COLOR_SUCCESS if multiplier > 1 else COLOR_WARN if multiplier == 1 else COLOR_DANGER,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        await self._finished(interaction, embed, "slots", amount)

    @casino.command(name="roulette", description="Bet on a colour, a range or a number")
    @app_commands.describe(
        bet="How many coins: 100, 1.5k, half or all",
        bet_on="What to bet on",
        number="Only for 'A single number': 0 to 36",
    )
    @app_commands.choices(bet_on=_bet_choices())
    async def roulette(
        self,
        interaction: discord.Interaction,
        bet: str,
        bet_on: app_commands.Choice[str],
        number: app_commands.Range[int, 0, 36] | None = None,
    ) -> None:
        chosen = engine.ROULETTE_BY_KEY[bet_on.value]
        if chosen.numbers is None and number is None:
            raise ModError("For a single-number bet, fill in the `number` option (0 to 36).")
        amount = await self._take_bet(interaction, bet)
        spun = engine.spin_roulette(self.rng)
        multiplier = engine.roulette_multiplier(chosen, spun, number)
        account = await self._pay_out(interaction, amount, multiplier)
        color = engine.roulette_color(spun)
        emoji = {"red": "🔴", "black": "⚫", "green": "🟢"}[color]
        what = f"{chosen.label} ({number})" if chosen.numbers is None else chosen.label
        embed = discord.Embed(
            title="🎡 Roulette",
            description=f"The ball landed on {emoji} **{spun}**.\nYou bet on **{what}**.\n{self._result_line(amount, multiplier)}",
            color=COLOR_SUCCESS if multiplier else COLOR_DANGER,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        await self._finished(interaction, embed, "roulette", amount, bet_on=bet_on, number=number)

    @casino.command(name="blackjack", description="Beat the dealer to 21. Hit, stand or double down")
    @app_commands.describe(bet="How many coins: 100, 1.5k, half or all")
    async def blackjack(self, interaction: discord.Interaction, bet: str) -> None:
        key = self._check_free(interaction)
        amount = await self._take_bet(interaction, bet)
        game = engine.Blackjack(amount, self.rng)
        view = BlackjackView(self, interaction.user, game)
        if game.finished:  # someone has a natural blackjack
            await interaction.response.send_message(embed=_blackjack_embed(game, interaction.user, reveal=True))
            view.message = await interaction.original_response()
            await view.settle(None)
            return
        self.active[key] = view
        try:
            await interaction.response.send_message(embed=_blackjack_embed(game, interaction.user, reveal=False), view=view)
        except Exception:
            # The table never appeared, so give the bet back instead of leaving the member stuck.
            self.active.pop(key, None)
            view.stop()
            await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=amount)
            raise
        view.message = await interaction.original_response()

    @casino.command(name="cups", description="Find the ball under one of three cups: a 1 in 3 chance that pays 3x")
    @app_commands.describe(bet="How many coins: 100, 1.5k, half or all")
    async def cups(self, interaction: discord.Interaction, bet: str) -> None:
        key = self._check_free(interaction)
        amount = await self._take_bet(interaction, bet)
        game = engine.Cups(amount, self.rng)
        view = CupsView(self, interaction.user, game)
        self.active[key] = view
        try:
            await interaction.response.send_message(embed=_cups_embed(game, interaction.user), view=view)
        except Exception:
            # The cups never appeared, so give the bet back instead of leaving the member stuck.
            self.active.pop(key, None)
            view.stop()
            await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=amount)
            raise
        view.message = await interaction.original_response()

    @casino.command(name="mines", description="Open tiles on a 5x5 board without hitting a mine. Cash out any time")
    @app_commands.describe(
        bet="How many coins: 100, 1.5k, half or all",
        mines="How many mines are hidden on the 5x5 board, 1 to 24. More mines pay more",
    )
    async def mines(
        self, interaction: discord.Interaction, bet: str, mines: app_commands.Range[int, engine.MINES_MIN, engine.MINES_MAX]
    ) -> None:
        if not engine.MINES_MIN <= mines <= engine.MINES_MAX:  # Discord already enforces this; checked before any coins are taken
            raise ModError(f"Pick {engine.MINES_MIN} to {engine.MINES_MAX} mines.")
        key = self._check_free(interaction)
        amount = await self._take_bet(interaction, bet)
        game = engine.Mines(amount, mines, self.rng)
        session = MinesSession(self, interaction.user, game, interaction.channel)
        self.active[key] = session
        try:
            await interaction.response.send_message(embed=_mines_embed(game, interaction.user), view=session.board_view)
        except Exception:
            # The board never appeared, so give the bet back instead of leaving the member stuck.
            self.active.pop(key, None)
            session.board_view.stop()
            session.cash_view.stop()
            await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=amount)
            raise
        session.board_message = await interaction.original_response()
        try:
            session.cash_message = await interaction.followup.send(CASH_OUT_TEXT, view=session.cash_view, wait=True)
        except Exception:
            # Without the Cash out button the game can't be played properly, so end it and return the bet.
            log.exception("Couldn't post the Cash out button of a mines game")
            await session.abandon("button")
            return
        if session.settled:  # the game ended before the button was posted (a mine on the very first tile, say)
            await session._edit(session.cash_message, content=MINES_ENDINGS_TEXT[game.state], view=None)

    @casino.command(name="odds", description="See the odds and payouts of every casino game")
    async def odds(self, interaction: discord.Interaction) -> None:
        triple = ", ".join(f"{symbol}{symbol}{symbol} {mult}x" for symbol, mult in engine.SLOT_TRIPLE.items())
        embed = discord.Embed(title="🎲 Casino odds", color=GOLD)
        embed.add_field(
            name="🪙 Coinflip",
            value=f"{round(engine.COINFLIP_CHANCE * 100)}% to win · pays {engine.COINFLIP_MULTIPLIER}x",
            inline=False,
        )
        embed.add_field(
            name="🎰 Slots",
            value=f"{triple}\nAny two matching symbols: your bet back\nOverall about {engine.slots_return_to_player() * 100:.0f}% comes back to players",
            inline=False,
        )
        embed.add_field(
            name="🎡 Roulette (one zero)",
            value="Red, black, odd, even, low, high: 2x\nDozens: 3x\nGreen 0 or a single number: 36x",
            inline=False,
        )
        embed.add_field(
            name="🃏 Blackjack",
            value="Win: 2x · Blackjack: 2.5x · Push: bet back. Dealer stands on 17. You can hit, stand or double down.",
            inline=False,
        )
        embed.add_field(
            name="🥤 Cups",
            value=(
                f"{engine.CUPS} cups, one ball: a 1 in {engine.CUPS} chance, and a right guess pays {engine.CUPS_MULTIPLIER}x. "
                "That is a fair game: nothing is kept by the house."
            ),
            inline=False,
        )
        embed.add_field(
            name="💣 Mines",
            value=(
                f"A {engine.MINES_SIDE}x{engine.MINES_SIDE} board; you pick {engine.MINES_MIN} to {engine.MINES_MAX} mines. "
                "Every safe tile you open raises the payout, and you can cash out any time. "
                f"Payouts are the fair odds minus about {100 - engine.MINES_KEEP_PERCENT}%, and stop growing at "
                f"{engine.MINES_MAX_MULTIPLIER_HUNDREDTHS // 100}x.\n{_mines_examples()}"
            ),
            inline=False,
        )
        embed.set_footer(text=f"Bets: {engine.MIN_BET:,} to {engine.MAX_BET:,} coins. Most games give the house a small edge — play for fun!")
        off = await self.switched_off(interaction.guild.id)
        if off:
            embed.add_field(
                name="🚫 Switched off on this server",
                value=", ".join(f"{g.emoji} {g.label}" for g in switches.GAMES if g.key in off),
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @casino.command(name="games", description="Staff: switch casino games on or off for this server")
    @guarded_sub("manage_guild", bot_perms=())
    async def games(self, interaction: discord.Interaction) -> None:
        off = await self.switched_off(interaction.guild.id)
        view = GamesPanel(self, interaction.guild.id, interaction.user.id, off)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
        view.interaction = interaction


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Casino(bot))
