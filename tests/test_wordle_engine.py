import unittest

from modbot import wordle_engine as engine
from modbot.wordle_words import ANSWERS


class WordListTests(unittest.TestCase):
    def test_the_list_is_big_and_clean(self):
        self.assertGreaterEqual(len(ANSWERS), 300)
        self.assertEqual(len(ANSWERS), len(set(ANSWERS)))
        for word in ANSWERS:
            self.assertRegex(word, r"^[a-z]{5}$")


class GuessTextTests(unittest.TestCase):
    def test_capitals_and_spaces_are_fine(self):
        self.assertEqual(engine.clean_guess(" CrAnE "), "crane")

    def test_anything_else_is_refused_with_a_friendly_message(self):
        for text in ("cran", "cranes", "cr4ne", "crané", "cr ne", "", None, "cran-", "12345", "😀😀😀😀😀"):
            with self.assertRaises(engine.GuessError) as caught:
                engine.clean_guess(text)
            self.assertIn("5 letters", str(caught.exception), text)


class ScoreTests(unittest.TestCase):
    G, Y, B = engine.GREEN, engine.YELLOW, engine.GRAY

    def test_all_green_and_nothing_in_common(self):
        self.assertEqual(engine.score("crane", "crane"), [self.G] * 5)
        self.assertEqual(engine.score("fluid", "crane"), [self.B] * 5)

    def test_yellow_is_a_letter_in_the_wrong_place(self):
        self.assertEqual(engine.score("nacre", "crane"), [self.Y, self.Y, self.Y, self.Y, self.G])

    def test_a_letter_is_not_marked_more_often_than_it_appears(self):
        self.assertEqual(engine.score("speed", "abide"), [self.B, self.B, self.Y, self.B, self.Y])
        self.assertEqual(engine.score("llama", "hello"), [self.Y, self.Y, self.B, self.B, self.B])

    def test_green_uses_up_a_letter_before_yellow_can(self):
        # "crane" has one E, in the last place: the green E uses it up, so the earlier Es in the guess get nothing
        self.assertEqual(engine.score("geese", "crane"), [self.B, self.B, self.B, self.B, self.G])
        # "there" has two Es (places 3 and 5): the green one in place 5 leaves one for the first E of the guess
        self.assertEqual(engine.score("eerie", "there"), [self.Y, self.B, self.Y, self.B, self.G])
        self.assertEqual(engine.score("geese", "there"), [self.B, self.B, self.G, self.B, self.G])

    def test_a_green_letter_is_never_turned_yellow_by_a_second_copy_of_it(self):
        # "level" has two Ls and two Es: the guess's L and E are right where they are, and nothing else is marked
        self.assertEqual(engine.score("lemon", "level"), [self.G, self.G, self.B, self.B, self.B])

    def test_the_squares_text(self):
        self.assertEqual(engine.squares([self.G, self.Y, self.B, self.B, self.G]), "🟩🟨⬜⬜🟩")


class BoardTextTests(unittest.TestCase):
    def test_letters_and_squares_are_on_one_line(self):
        lines = engine.board_lines(["crane", "fluid"], "crane")
        self.assertEqual(lines, ["`C R A N E`  🟩🟩🟩🟩🟩", "`F L U I D`  ⬜⬜⬜⬜⬜"])

    def test_letter_summary(self):
        green, yellow, gray = engine.letter_summary(["nacre", "fluid"], "crane")
        self.assertEqual(green, "E")
        self.assertEqual(yellow, "A C N R")
        self.assertEqual(gray, "D F I L U")

    def test_a_letter_seen_yellow_and_later_green_is_listed_as_green_only(self):
        green, yellow, gray = engine.letter_summary(["nacre", "cable"], "crane")
        self.assertEqual((green, yellow, gray), ("C E", "A N R", "B L"))

    def test_a_letter_that_is_green_somewhere_is_not_also_listed_as_gray_or_yellow(self):
        green, yellow, gray = engine.letter_summary(["speed"], "abide")
        self.assertIn("E", yellow)  # one E is in the word elsewhere
        self.assertNotIn("E", gray)
        green, yellow, gray = engine.letter_summary(["geese"], "crane")
        self.assertEqual(green, "E")
        self.assertNotIn("E", yellow + gray)


class DailyWordTests(unittest.TestCase):
    def test_the_same_server_and_day_always_give_the_same_word(self):
        self.assertEqual(engine.answer_for("abc", 123456), engine.answer_for("abc", 123456))

    def test_servers_with_different_salts_get_different_words(self):
        words = {salt: [engine.answer_for(salt, day) for day in range(50)] for salt in ("one", "two")}
        self.assertNotEqual(words["one"], words["two"])
        same = sum(1 for a, b in zip(words["one"], words["two"]) if a == b)
        self.assertLess(same, 10)

    def test_every_word_comes_up_once_before_any_repeats(self):
        size = len(ANSWERS)
        start = size * 1000  # the start of a cycle
        seen = [engine.answer_for("salt", start + offset) for offset in range(size)]
        self.assertEqual(sorted(seen), sorted(ANSWERS))

    def test_each_round_has_its_own_order(self):
        size = len(ANSWERS)
        first = [engine.answer_for("salt", size * 5 + offset) for offset in range(size)]
        second = [engine.answer_for("salt", size * 6 + offset) for offset in range(size)]
        self.assertNotEqual(first, second)
        self.assertEqual(sorted(first), sorted(second))

    def test_the_word_of_one_day_is_in_the_list(self):
        for day in range(100):
            self.assertIn(engine.answer_for("salt", 740000 + day), ANSWERS)

    def test_day_numbers_count_up_by_one_a_day(self):
        noon = 1_800_000_000
        self.assertEqual(engine.today(noon + 86400), engine.today(noon) + 1)
        self.assertEqual(engine.number(engine.today(noon) + 1), engine.number(engine.today(noon)) + 1)
        self.assertGreater(engine.number(engine.today(noon)), 0)


class PrizeTests(unittest.TestCase):
    def test_fewer_guesses_pay_more(self):
        prizes = [engine.prize_for(n, 1)[0] for n in range(1, 7)]
        self.assertEqual(prizes, sorted(prizes, reverse=True))
        self.assertEqual(len(set(prizes)), 6)

    def test_the_first_day_has_no_bonus_then_it_grows_and_stops(self):
        self.assertEqual(engine.prize_for(3, 1), (600, 0))
        self.assertEqual(engine.prize_for(3, 2), (600, engine.STREAK_BONUS))
        self.assertEqual(engine.prize_for(3, 4), (600, 3 * engine.STREAK_BONUS))
        capped = engine.prize_for(3, engine.STREAK_BONUS_CAP)[1]
        self.assertEqual(capped, (engine.STREAK_BONUS_CAP - 1) * engine.STREAK_BONUS)
        self.assertEqual(engine.prize_for(3, 500)[1], capped)

    def test_the_prize_table_matches_the_number_of_guesses(self):
        self.assertEqual(len(engine.PRIZES), engine.MAX_GUESSES + 1)
        self.assertEqual(engine.PRIZES[0], 0)

    def test_a_streak_only_counts_if_the_last_win_was_yesterday_or_today(self):
        self.assertEqual(engine.live_streak(5, 100, 100), 5)
        self.assertEqual(engine.live_streak(5, 99, 100), 5)
        self.assertEqual(engine.live_streak(5, 98, 100), 0)
        self.assertEqual(engine.live_streak(0, 100, 100), 0)


class ShareTextTests(unittest.TestCase):
    def test_the_pattern_is_shared_but_never_the_letters(self):
        text = engine.share_text("Sam", 740000, ["fluid", "crane"], "crane", True, 3)
        self.assertIn("**Sam**", text)
        self.assertIn("2/6", text)
        self.assertIn("🔥 3 in a row", text)
        self.assertIn("⬜⬜⬜⬜⬜\n🟩🟩🟩🟩🟩", text)
        for word in ("fluid", "crane"):
            self.assertNotIn(word, text.lower())

    def test_a_lost_game_says_x(self):
        text = engine.share_text("Sam", 740000, ["fluid"] * 6, "crane", False, 0)
        self.assertIn("X/6", text)
        self.assertNotIn("in a row", text)

    def test_a_first_win_has_no_streak_line(self):
        self.assertNotIn("in a row", engine.share_text("Sam", 740000, ["crane"], "crane", True, 1))


if __name__ == "__main__":
    unittest.main()
