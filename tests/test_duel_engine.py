import unittest

from modbot import duel_engine as engine


class BetTextTests(unittest.TestCase):
    def test_nothing_means_no_bet(self):
        for text in ("", " ", "0", "none", "No", "FREE", "nothing", None):
            self.assertTrue(engine.parse_bet(text), text)

    def test_numbers_and_words_are_read_as_amounts(self):
        for text in ("1", "500", "1k", "half", "all", "10%"):
            self.assertIsNone(engine.parse_bet(text), text)


class TicTacToeTests(unittest.TestCase):
    def test_every_line_wins_for_either_player(self):
        lines = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
        for player in (1, 2):
            for line in lines:
                board = [0] * 9
                for cell in line:
                    board[cell] = player
                self.assertEqual(engine.ttt_result(board), player, line)

    def test_empty_and_unfinished_boards_go_on(self):
        self.assertEqual(engine.ttt_result([0] * 9), 0)
        self.assertEqual(engine.ttt_result([1, 2, 0, 0, 1, 0, 0, 0, 0]), 0)

    def test_two_in_a_row_with_the_other_player_between_is_not_a_win(self):
        self.assertEqual(engine.ttt_result([1, 2, 1, 0, 0, 0, 0, 0, 0]), 0)

    def test_a_full_board_without_a_line_is_a_draw(self):
        board = [1, 2, 1, 1, 2, 2, 2, 1, 1]
        self.assertEqual(engine.ttt_result(board), engine.DRAW)

    def test_a_win_on_the_last_square_beats_the_draw(self):
        board = [1, 2, 1, 2, 1, 2, 2, 1, 1]  # 0-4-8 is player 1's
        self.assertEqual(engine.ttt_result(board), 1)

    def test_text_has_three_rows_of_three(self):
        rows = engine.ttt_text([1, 0, 2, 0, 0, 0, 0, 0, 0]).split("\n")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], "❌⬜⭕")


class Connect4Tests(unittest.TestCase):
    def drop(self, board, column, player):
        return engine.c4_drop(board, column, player)

    def test_discs_fall_to_the_bottom_and_stack(self):
        board = engine.c4_new()
        self.assertEqual(self.drop(board, 3, 1), 5)
        self.assertEqual(self.drop(board, 3, 2), 4)
        self.assertEqual(board[5][3], 1)
        self.assertEqual(board[4][3], 2)

    def test_a_full_column_refuses_and_changes_nothing(self):
        board = engine.c4_new()
        for _ in range(6):
            self.assertIsNotNone(self.drop(board, 0, 1))
        self.assertTrue(engine.c4_full_column(board, 0))
        before = [row[:] for row in board]
        self.assertIsNone(self.drop(board, 0, 2))
        self.assertEqual(board, before)

    def test_columns_outside_the_board_are_refused(self):
        board = engine.c4_new()
        self.assertIsNone(self.drop(board, -1, 1))
        self.assertIsNone(self.drop(board, 7, 1))

    def test_four_across_down_and_both_diagonals(self):
        cases = {
            "across": [(5, 0), (5, 1), (5, 2), (5, 3)],
            "across at the edge": [(0, 3), (0, 4), (0, 5), (0, 6)],
            "down": [(2, 6), (3, 6), (4, 6), (5, 6)],
            "diagonal down-right": [(0, 0), (1, 1), (2, 2), (3, 3)],
            "diagonal up-right": [(5, 0), (4, 1), (3, 2), (2, 3)],
            "diagonal at the far corner": [(2, 3), (3, 4), (4, 5), (5, 6)],
            "other corner": [(2, 3), (3, 2), (4, 1), (5, 0)],
        }
        for name, cells in cases.items():
            for player in (1, 2):
                board = engine.c4_new()
                for row, col in cells:
                    board[row][col] = player
                self.assertEqual(engine.c4_result(board), player, name)

    def test_three_in_a_row_is_not_enough(self):
        board = engine.c4_new()
        for col in range(3):
            board[5][col] = 1
        self.assertEqual(engine.c4_result(board), 0)

    def test_four_with_a_gap_is_not_a_win(self):
        board = engine.c4_new()
        for col in (0, 1, 3, 4):
            board[5][col] = 1
        self.assertEqual(engine.c4_result(board), 0)

    def test_a_full_board_without_four_is_a_draw(self):
        # A pattern with no four in any direction: columns alternate in blocks of two.
        pattern = [[1, 1, 2, 2, 1, 1, 2], [2, 2, 1, 1, 2, 2, 1], [1, 1, 2, 2, 1, 1, 2], [2, 2, 1, 1, 2, 2, 1], [1, 1, 2, 2, 1, 1, 2], [2, 2, 1, 1, 2, 2, 1]]
        self.assertEqual(engine.c4_result(pattern), engine.DRAW)

    def test_text_shows_the_numbers_then_six_rows(self):
        lines = engine.c4_text(engine.c4_new()).split("\n")
        self.assertEqual(len(lines), 7)
        self.assertEqual(lines[1], "⚫" * 7)


class RockPaperScissorsTests(unittest.TestCase):
    def test_the_whole_table(self):
        table = {
            ("rock", "scissors"): 1, ("scissors", "paper"): 1, ("paper", "rock"): 1,
            ("scissors", "rock"): 2, ("paper", "scissors"): 2, ("rock", "paper"): 2,
            ("rock", "rock"): engine.DRAW, ("paper", "paper"): engine.DRAW, ("scissors", "scissors"): engine.DRAW,
        }
        for (first, second), expected in table.items():
            self.assertEqual(engine.rps_result(first, second), expected, (first, second))


if __name__ == "__main__":
    unittest.main()
