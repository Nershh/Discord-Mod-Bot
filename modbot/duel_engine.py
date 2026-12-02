"""Pure rules for /casino duel: tic-tac-toe, connect 4 and rock-paper-scissors between two members (no Discord objects)."""

from __future__ import annotations

MAX_BET = 1_000_000
CHALLENGE_SECONDS = 120  # how long the other member has to answer
MOVE_SECONDS = 90  # how long a player may think before they forfeit
KINDS = ("tictactoe", "connect4", "rps")
NAMES = {"tictactoe": "Tic-Tac-Toe", "connect4": "Connect 4", "rps": "Rock-Paper-Scissors"}
EMOJI = {"tictactoe": "❌", "connect4": "🔴", "rps": "✊"}

DRAW = 3  # the result when nobody wins (0 means the game goes on)


def parse_bet(text: str | None) -> bool | None:
    """True when the text means 'no bet' (None when it should be read as an amount of coins)."""
    return True if (text or "").strip().casefold() in {"", "0", "none", "no", "free", "nothing"} else None


# --------------------------------------------------------------------------- tic-tac-toe (a list of 9: 0 empty, 1 or 2)

_LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
TTT_MARKS = {0: "⬜", 1: "❌", 2: "⭕"}


def ttt_result(board: list[int]) -> int:
    """0 = go on, 1 or 2 = that player won, 3 = a draw."""
    for a, b, c in _LINES:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return DRAW if all(board) else 0


def ttt_text(board: list[int]) -> str:
    return "\n".join("".join(TTT_MARKS[board[row * 3 + col]] for col in range(3)) for row in range(3))


# --------------------------------------------------------------------------- connect 4 (a list of 6 rows of 7; row 0 is the top)

C4_COLUMNS, C4_ROWS = 7, 6
C4_MARKS = {0: "⚫", 1: "🔴", 2: "🟡"}
C4_NUMBERS = "1️⃣2️⃣3️⃣4️⃣5️⃣6️⃣7️⃣"


def c4_new() -> list[list[int]]:
    return [[0] * C4_COLUMNS for _ in range(C4_ROWS)]


def c4_drop(board: list[list[int]], column: int, player: int) -> int | None:
    """Drop a disc in a column. Returns the row it landed in, or None when the column is full (nothing changes)."""
    if not 0 <= column < C4_COLUMNS:
        return None
    for row in range(C4_ROWS - 1, -1, -1):
        if board[row][column] == 0:
            board[row][column] = player
            return row
    return None


def c4_full_column(board: list[list[int]], column: int) -> bool:
    return board[0][column] != 0


def c4_result(board: list[list[int]]) -> int:
    for row in range(C4_ROWS):
        for col in range(C4_COLUMNS):
            player = board[row][col]
            if not player:
                continue
            for d_row, d_col in ((0, 1), (1, 0), (1, 1), (1, -1)):
                end_row, end_col = row + 3 * d_row, col + 3 * d_col
                if not (0 <= end_row < C4_ROWS and 0 <= end_col < C4_COLUMNS):
                    continue
                if all(board[row + k * d_row][col + k * d_col] == player for k in range(4)):
                    return player
    return DRAW if all(board[0]) else 0


def c4_text(board: list[list[int]]) -> str:
    rows = ["".join(C4_MARKS[cell] for cell in row) for row in board]
    return C4_NUMBERS + "\n" + "\n".join(rows)


# --------------------------------------------------------------------------- rock-paper-scissors

RPS_CHOICES = ("rock", "paper", "scissors")
RPS_EMOJI = {"rock": "🪨", "paper": "📄", "scissors": "✂️"}
_BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}


def rps_result(first: str, second: str) -> int:
    """1 = the first player wins, 2 = the second, 3 = a draw."""
    if first == second:
        return DRAW
    return 1 if _BEATS[first] == second else 2
