from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import duel_engine as engine
from ..economy_engine import AmountError, coins, parse_amount
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F


def _who(member: discord.abc.User) -> str:
    return discord.utils.escape_markdown(member.display_name)


class Match:
    """One game that is being played. The bets are already held in the database (see Database.duel_escrow)."""

    def __init__(self, cog: "Duels", duel_id: int, kind: str, players: list[discord.Member], bet: int) -> None:
        self.cog, self.duel_id, self.kind, self.players, self.bet = cog, duel_id, kind, players, bet
        self.turn = 0  # whose move it is (0 or 1) in the two board games
        self.finished = False
        self.message: discord.Message | None = None
        self.board = [0] * 9 if kind == "tictactoe" else engine.c4_new() if kind == "connect4" else None
        self.choices: dict[int, str] = {}
        self.view = GameView(self)

    @property
    def ids(self) -> list[int]:
        return [player.id for player in self.players]

    # ------------------------------------------------------------------ what is shown

    def embed(self, note: str | None = None, color: int = GOLD) -> discord.Embed:
        first, second = (_who(player) for player in self.players)
        embed = discord.Embed(title=f"{engine.EMOJI[self.kind]} {engine.NAMES[self.kind]}: {first} vs {second}", color=color)
        lines = []
        if self.kind == "tictactoe":
            lines.append(f"❌ {first} · ⭕ {second}")
        elif self.kind == "connect4":
            lines.append(f"🔴 {first} · 🟡 {second}\n{engine.c4_text(self.board)}")
        else:
            for index, player in enumerate(self.players):
                lines.append(f"{'✅' if index in self.choices else '⌛'} {_who(player)} {'has chosen' if index in self.choices else 'is choosing'}")
        if note:
            lines.append(note)
        elif not self.finished and self.kind != "rps":
            lines.append(f"👉 **{_who(self.players[self.turn])}**, it's your move!")
        elif not self.finished:
            lines.append("Pick below. Nobody sees what you picked until both of you have.")
        embed.description = "\n".join(lines)
        embed.add_field(name="Bet", value=f"{coins(self.bet)} each · the winner takes {coins(self.bet * 2)}" if self.bet else "Just for fun (no bet)")
        return embed

    # ------------------------------------------------------------------ the end

    async def end(self, interaction: discord.Interaction | None, winner: int | None, why: str) -> None:
        """Pay out and show the result. Safe to call more than once. `winner` is 0, 1 or None for a draw."""
        if self.finished:
            return
        self.finished = True
        self.view.stop()
        self.cog.release(self)
        winner_id = self.players[winner].id if winner is not None else None
        paid = None
        try:
            paid = await self.cog.bot.db.duel_finish(self.duel_id, winner_id)
        except Exception:
            log.exception("Couldn't finish duel %s", self.duel_id)
        if winner is None:
            result = "🤝 **A draw!**" + (f"\n{why}" if why else "") + ("\nBoth bets go back to the wallets." if self.bet else "")
            color = COLOR_WARN
        else:
            name = _who(self.players[winner])
            result = f"🏆 **{name} wins!**" + (f"\n{why}" if why else "") + (f"\n{coins(self.bet * 2)} goes to {name}." if self.bet else "")
            color = COLOR_SUCCESS
        if paid is None:
            result += "\n⚠️ I couldn't settle the bets just now. Please tell a moderator."
            color = COLOR_DANGER
        embed = self.embed(result, color)
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(embed=embed, view=None)
        elif self.message is not None:
            try:
                await self.message.edit(embed=embed, view=None)
            except discord.HTTPException:
                pass

    async def timeout(self) -> None:
        """Nobody pressed anything for a while: whoever should have moved gives up."""
        if self.finished:
            return
        if self.kind == "rps":
            missing = [index for index in (0, 1) if index not in self.choices]
            if len(missing) == 2:
                await self.end(None, None, "Nobody picked in time.")
            else:
                loser = missing[0]
                await self.end(None, 1 - loser, f"{_who(self.players[loser])} took too long.")
        else:
            await self.end(None, 1 - self.turn, f"{_who(self.players[self.turn])} took too long.")

    # ------------------------------------------------------------------ moves

    async def _refuse(self, interaction: discord.Interaction, text: str) -> None:
        await interaction.response.send_message(text, ephemeral=True)

    async def _after_move(self, interaction: discord.Interaction, result: int) -> None:
        if result == 0:
            self.turn = 1 - self.turn
            self.view.refresh()
            await interaction.response.edit_message(embed=self.embed(), view=self.view)
        elif result == engine.DRAW:
            await self.end(interaction, None, "The board is full.")
        else:
            await self.end(interaction, result - 1, "")

    async def play_cell(self, interaction: discord.Interaction, cell: int) -> None:
        if self.finished:
            return await self._refuse(interaction, "That game is over.")
        if interaction.user.id != self.players[self.turn].id:
            return await self._refuse(interaction, "It's not your turn.")
        if self.board[cell]:
            return await self._refuse(interaction, "That square is taken.")
        self.board[cell] = self.turn + 1
        await self._after_move(interaction, engine.ttt_result(self.board))

    async def play_column(self, interaction: discord.Interaction, column: int) -> None:
        if self.finished:
            return await self._refuse(interaction, "That game is over.")
        if interaction.user.id != self.players[self.turn].id:
            return await self._refuse(interaction, "It's not your turn.")
        if engine.c4_drop(self.board, column, self.turn + 1) is None:
            return await self._refuse(interaction, "That column is full.")
        await self._after_move(interaction, engine.c4_result(self.board))

    async def play_choice(self, interaction: discord.Interaction, choice: str) -> None:
        if self.finished:
            return await self._refuse(interaction, "That game is over.")
        index = self.ids.index(interaction.user.id)
        if index in self.choices:
            return await self._refuse(interaction, f"You already picked {engine.RPS_EMOJI[self.choices[index]]}. Wait for the other player.")
        self.choices[index] = choice
        if len(self.choices) < 2:
            await interaction.response.edit_message(embed=self.embed(), view=self.view)
            await interaction.followup.send(f"You picked {engine.RPS_EMOJI[choice]} **{choice}**. Waiting for the other player…", ephemeral=True)
            return
        first, second = self.choices[0], self.choices[1]
        shown = f"{_who(self.players[0])}: {engine.RPS_EMOJI[first]} {first}\n{_who(self.players[1])}: {engine.RPS_EMOJI[second]} {second}\n"
        outcome = engine.rps_result(first, second)
        await self.end(interaction, None if outcome == engine.DRAW else outcome - 1, shown.rstrip() + ("\nSame pick!" if outcome == engine.DRAW else ""))


class GameView(discord.ui.View):
    """The buttons of a game: nine squares, seven columns, or rock / paper / scissors."""

    def __init__(self, match: Match) -> None:
        super().__init__(timeout=engine.MOVE_SECONDS)
        self.match = match
        if match.kind == "tictactoe":
            for cell in range(9):
                self.add_item(CellButton(match, cell))
        elif match.kind == "connect4":
            for column in range(engine.C4_COLUMNS):
                self.add_item(ColumnButton(match, column))
        else:
            for choice in engine.RPS_CHOICES:
                self.add_item(ChoiceButton(match, choice))

    def refresh(self) -> None:
        match = self.match
        for item in self.children:
            if isinstance(item, CellButton):
                mark = match.board[item.cell]
                item.disabled = bool(mark)
                if mark:
                    item.emoji = engine.TTT_MARKS[mark]
                    item.style = discord.ButtonStyle.danger if mark == 1 else discord.ButtonStyle.primary
            elif isinstance(item, ColumnButton):
                item.disabled = engine.c4_full_column(match.board, item.column)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in self.match.ids:
            await interaction.response.send_message("You're not part of this duel. Start your own with `/casino duel`.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        await self.match.timeout()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.exception("Duel button failed", exc_info=error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong with that game.", ephemeral=True)


class CellButton(discord.ui.Button):
    def __init__(self, match: Match, cell: int) -> None:
        super().__init__(style=discord.ButtonStyle.secondary, emoji=engine.TTT_MARKS[0], row=cell // 3)
        self.match, self.cell = match, cell

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.match.play_cell(interaction, self.cell)


class ColumnButton(discord.ui.Button):
    def __init__(self, match: Match, column: int) -> None:
        super().__init__(style=discord.ButtonStyle.primary, label=str(column + 1), row=column // 4)
        self.match, self.column = match, column

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.match.play_column(interaction, self.column)


class ChoiceButton(discord.ui.Button):
    def __init__(self, match: Match, choice: str) -> None:
        super().__init__(style=discord.ButtonStyle.primary, label=choice.capitalize(), emoji=engine.RPS_EMOJI[choice])
        self.match, self.choice = match, choice

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.match.play_choice(interaction, self.choice)


# --------------------------------------------------------------------------- the challenge


class ChallengeView(discord.ui.View):
    """Accept / Decline for the member who was challenged, Cancel for the one who asked."""

    def __init__(self, cog: "Duels", duel_id: int, kind: str, challenger: discord.Member, opponent: discord.Member, bet: int) -> None:
        super().__init__(timeout=engine.CHALLENGE_SECONDS)
        self.cog, self.duel_id, self.kind, self.challenger, self.opponent, self.bet = cog, duel_id, kind, challenger, opponent, bet
        self.message: discord.Message | None = None
        self.closed = False
        self.accepting = False  # true while the bets are being taken, so a timeout can't call the challenge off half way

    def _embed(self, text: str, color: int) -> discord.Embed:
        embed = discord.Embed(title=f"{engine.EMOJI[self.kind]} {engine.NAMES[self.kind]}", description=text, color=color)
        return embed

    async def _close(self, interaction: discord.Interaction | None, text: str, color: int) -> None:
        if self.closed:
            return
        self.closed = True
        self.stop()
        await self.cog.bot.db.duel_cancel(self.duel_id)
        embed = self._embed(text, color)
        if interaction is not None and not interaction.response.is_done():
            await interaction.response.edit_message(content=None, embed=embed, view=None)
        elif self.message is not None:
            try:
                await self.message.edit(content=None, embed=embed, view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Accept", emoji="✅", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.opponent.id:
            await interaction.response.send_message("This challenge isn't for you.", ephemeral=True)
            return
        if self.closed:
            await interaction.response.send_message("That challenge is over.", ephemeral=True)
            return
        self.accepting = True
        try:
            result = await self.cog.bot.db.duel_escrow(self.duel_id)
        finally:
            self.accepting = False
        if result == "gone":
            await self._close(interaction, "That challenge is over.", COLOR_NEUTRAL)
            return
        if result != "ok":
            short = self.challenger if result == "p1_short" else self.opponent
            await self._close(interaction, f"❌ **{_who(short)}** doesn't have {coins(self.bet)} in their wallet any more, so the duel is off.", COLOR_DANGER)
            return
        self.closed = True
        self.stop()
        match = Match(self.cog, self.duel_id, self.kind, [self.challenger, self.opponent], self.bet)
        match.message = self.message
        self.cog.matches[self.duel_id] = match
        match.view.refresh()
        await interaction.response.edit_message(content=None, embed=match.embed(), view=match.view)

    @discord.ui.button(label="Decline", emoji="✖️", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.opponent.id:
            await interaction.response.send_message("Only the challenged member can decline. (Use Cancel to take your challenge back.)", ephemeral=True)
            return
        await self._close(interaction, f"**{_who(self.opponent)}** said no thanks.", COLOR_NEUTRAL)

    @discord.ui.button(label="Cancel", emoji="↩️", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.challenger.id:
            await interaction.response.send_message("Only the member who sent this challenge can cancel it.", ephemeral=True)
            return
        await self._close(interaction, f"**{_who(self.challenger)}** took the challenge back.", COLOR_NEUTRAL)

    async def on_timeout(self) -> None:
        if self.accepting:
            return
        await self._close(None, f"⌛ **{_who(self.opponent)}** didn't answer, so the challenge is off.", COLOR_NEUTRAL)


# --------------------------------------------------------------------------- the cog


class Duels(commands.Cog):
    """Challenge a member to tic-tac-toe, connect 4 or rock-paper-scissors, with a bet if you both want one."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.matches: dict[int, Match] = {}

    duel = app_commands.Group(name="duel", description="Challenge a member: tic-tac-toe, connect 4, rock-paper-scissors", guild_only=True)

    async def cog_load(self) -> None:
        """A restart ends every game that was on. Their bets are given back before anything else happens."""
        try:
            rows = await self.bot.db.duel_refund_all()
        except Exception:
            log.exception("Couldn't give back the bets of the duels that were on")
            return
        if rows:
            log.info("Gave back the bets of %d duel(s) that a restart ended", len(rows))
            asyncio.ensure_future(self._tidy_when_ready(rows))

    async def _tidy_when_ready(self, rows: list[dict]) -> None:
        try:
            await self.bot.wait_until_ready()
            await self.tidy_stale(rows)
        except Exception:
            log.exception("Couldn't tidy up the old duel messages")

    async def tidy_stale(self, rows: list[dict]) -> None:
        """Turn the buttons of the duels a restart ended into a note, so nobody clicks a dead game."""
        for row in rows:
            channel = self.bot.get_channel(row["channel_id"])
            if channel is None or not row["message_id"]:
                continue
            note = "🔄 The bot restarted, so this duel was called off." + (" Both bets were given back." if row["stake_taken"] and row["bet"] else "")
            try:
                await channel.get_partial_message(row["message_id"]).edit(content=None, embed=discord.Embed(description=note, color=COLOR_NEUTRAL), view=None)
            except discord.HTTPException:
                pass

    async def cog_unload(self) -> None:
        """Closing: every game that is on is called off and the bets go back (nothing is lost)."""
        matches = list(self.matches.values())
        for match in matches:
            match.finished = True
            match.view.stop()
        self.matches.clear()
        try:
            await self.bot.db.duel_refund_all()
        except Exception:
            log.exception("Couldn't give back the bets while closing")
        for match in matches:
            if match.message is not None:
                try:
                    await match.message.edit(embed=discord.Embed(description="🔄 The bot is restarting, so this duel was called off. Bets were given back.", color=COLOR_NEUTRAL), view=None)
                except discord.HTTPException:
                    pass

    def release(self, match: Match) -> None:
        self.matches.pop(match.duel_id, None)

    # ------------------------------------------------------------------ starting a challenge

    async def _read_bet(self, interaction: discord.Interaction, opponent: discord.Member, text: str) -> int:
        if engine.parse_bet(text):
            return 0
        mine = await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)
        try:
            bet = parse_amount(text, mine.wallet, minimum=1, maximum=engine.MAX_BET)
        except AmountError as error:
            raise ModError(f"{error} (A bet is {coins(1)} to {coins(engine.MAX_BET)}, or leave it out to play for fun.)") from None
        theirs = await self.bot.db.eco_get(interaction.guild.id, opponent.id)
        if theirs.wallet < bet:
            raise ModError(f"{discord.utils.escape_markdown(opponent.display_name)} only has {coins(theirs.wallet)} in their wallet, so bet less or play for fun.")
        return bet

    async def _challenge(self, interaction: discord.Interaction, kind: str, opponent: discord.Member, bet_text: str) -> None:
        guild, challenger = interaction.guild, interaction.user
        if opponent.bot:
            raise ModError("Bots don't play duels. Pick a person!")
        if opponent.id == challenger.id:
            raise ModError("You can't duel yourself. Pick someone else!")
        bet = await self._read_bet(interaction, opponent, bet_text)
        for member in (challenger, opponent):
            if await self.bot.db.duel_busy(guild.id, member.id):
                who = "You are" if member.id == challenger.id else f"{discord.utils.escape_markdown(member.display_name)} is"
                raise ModError(f"{who} already in a duel. Finish that one first!")
        duel_id = await self.bot.db.duel_create(guild.id, interaction.channel_id, kind, challenger.id, opponent.id, bet)
        view = ChallengeView(self, duel_id, kind, challenger, opponent, bet)
        stake = f"for {coins(bet)} each" if bet else "just for fun"
        embed = view._embed(
            f"**{_who(challenger)}** challenges **{_who(opponent)}** to {engine.NAMES[kind]} {stake}!\n"
            f"{opponent.mention}, press **Accept** within {engine.CHALLENGE_SECONDS // 60} minutes.",
            COLOR_INFO,
        )
        await interaction.response.send_message(
            content=opponent.mention, embed=embed, view=view, allowed_mentions=discord.AllowedMentions(users=[opponent])
        )
        message = await interaction.original_response()
        view.message = message
        await self.bot.db.duel_set_message(duel_id, message.id)

    @duel.command(name="tictactoe", description="Challenge a member to Tic-Tac-Toe")
    @app_commands.describe(opponent="Who to challenge", bet="Coins each (e.g. 500, 1k, half); leave out to play for fun")
    async def duel_tictactoe(self, interaction: discord.Interaction, opponent: discord.Member, bet: str = "0") -> None:
        await self._challenge(interaction, "tictactoe", opponent, bet)

    @duel.command(name="connect4", description="Challenge a member to Connect 4")
    @app_commands.describe(opponent="Who to challenge", bet="Coins each (e.g. 500, 1k, half); leave out to play for fun")
    async def duel_connect4(self, interaction: discord.Interaction, opponent: discord.Member, bet: str = "0") -> None:
        await self._challenge(interaction, "connect4", opponent, bet)

    @duel.command(name="rps", description="Challenge a member to Rock-Paper-Scissors")
    @app_commands.describe(opponent="Who to challenge", bet="Coins each (e.g. 500, 1k, half); leave out to play for fun")
    async def duel_rps(self, interaction: discord.Interaction, opponent: discord.Member, bet: str = "0") -> None:
        await self._challenge(interaction, "rps", opponent, bet)

    @duel.command(name="stats", description="See someone's duel record")
    @app_commands.describe(member="Whose record (you, if left out)")
    async def duel_stats(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        stats = await self.bot.db.duel_stats_get(interaction.guild.id, member.id)
        played = stats["wins"] + stats["losses"] + stats["draws"]
        embed = discord.Embed(
            title=f"⚔️ {discord.utils.escape_markdown(member.display_name)}'s duels",
            description=f"**{stats['wins']}** won · **{stats['losses']}** lost · **{stats['draws']}** drawn ({played} played)\n"
            f"Won in bets: {coins(stats['won_coins'])}",
            color=GOLD,
        )
        await interaction.response.send_message(embed=embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Duels(bot))
