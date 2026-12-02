import unittest

from modbot import poll_engine as engine


class ParseOptionsTests(unittest.TestCase):
    def test_pipes(self):
        self.assertEqual(engine.parse_options("Pizza | Tacos | Sushi").values, ("Pizza", "Tacos", "Sushi"))

    def test_commas_when_there_are_no_pipes(self):
        self.assertEqual(engine.parse_options("Pizza, Tacos").values, ("Pizza", "Tacos"))

    def test_a_comma_inside_a_pipe_separated_choice_is_kept(self):
        self.assertEqual(engine.parse_options("Yes, please | No, thanks").values, ("Yes, please", "No, thanks"))

    def test_extra_spaces_empty_parts_and_repeats_are_dropped(self):
        self.assertEqual(engine.parse_options("  Pizza  |  | pizza | Big   Tacos ").values, ("Pizza", "Big Tacos"))

    def test_too_few_or_too_many(self):
        self.assertIn("at least 2", engine.parse_options("Only one").problem)
        self.assertIn("at least 2", engine.parse_options("").problem)
        self.assertIn("at most 10", engine.parse_options("|".join(str(n) for n in range(11))).problem)
        self.assertIsNone(engine.parse_options("|".join(str(n) for n in range(10))).problem)

    def test_too_long(self):
        self.assertIn("characters", engine.parse_options("a|" + "b" * 71).problem)
        self.assertIsNone(engine.parse_options("a|" + "b" * 70).problem)

    def test_none_is_handled(self):
        self.assertIsNotNone(engine.parse_options(None).problem)


class ResultTests(unittest.TestCase):
    def test_percent_and_bar(self):
        self.assertEqual(engine.percent(1, 3), 33)
        self.assertEqual(engine.percent(0, 0), 0)
        self.assertEqual(engine.bar(0, 0), "░" * engine.BAR_WIDTH)
        self.assertEqual(engine.bar(5, 5), "█" * engine.BAR_WIDTH)
        self.assertEqual(engine.bar(1, 2, 4), "██░░")

    def test_result_lines(self):
        lines = engine.result_lines(["A", "B"], [3, 1])
        self.assertIn("**A**", lines[0])
        self.assertIn("3 votes (75%)", lines[0])
        self.assertIn("1 vote (25%)", lines[1])

    def test_result_lines_tolerate_missing_counts(self):
        self.assertIn("0 votes", engine.result_lines(["A", "B"], [1])[1])

    def test_custom_markers(self):
        lines = engine.result_lines(["Support", "Oppose"], [0, 0], engine.SUGGESTION_EMOJIS)
        self.assertTrue(lines[0].startswith("👍"))
        self.assertTrue(lines[1].startswith("👎"))

    def test_winners_and_verdicts(self):
        self.assertEqual(engine.winners(["A", "B", "C"], [2, 5, 5]), ["B", "C"])
        self.assertEqual(engine.winners(["A", "B"], [0, 0]), [])
        self.assertEqual(engine.verdict(["A", "B"], [0, 0]), "Nobody voted.")
        self.assertEqual(engine.verdict(["A", "B"], [1, 0]), "**A** won with 1 vote.")
        self.assertEqual(engine.verdict(["A", "B"], [2, 0]), "**A** won with 2 votes.")
        self.assertIn("tie between **A**, **B** with 2 votes each", engine.verdict(["A", "B"], [2, 2]))

    def test_button_labels_fit_discord(self):
        self.assertEqual(engine.button_label(0, "Pizza"), "1. Pizza")
        self.assertLessEqual(len(engine.button_label(9, "x" * 200)), 80)


class StatusTests(unittest.TestCase):
    def test_every_status_has_an_emoji_and_the_open_ones_do_not_close(self):
        for status, (label, colour, _closes) in engine.STATUSES.items():
            self.assertTrue(label)
            self.assertIn(status, engine.STATUS_EMOJI)
            self.assertIsInstance(colour, int)
        self.assertFalse(engine.STATUSES[""][2])
        self.assertFalse(engine.STATUSES["considering"][2])
        self.assertTrue(engine.STATUSES["approved"][2])
        self.assertTrue(engine.STATUSES["denied"][2])

    def test_markers_for_ten_choices(self):
        self.assertEqual(len(engine.NUMBER_EMOJIS), engine.MAX_OPTIONS)


if __name__ == "__main__":
    unittest.main()
