import unittest

from modbot import weekly_engine as engine


class PrizeTests(unittest.TestCase):
    def test_three_places_get_prizes_in_order(self):
        self.assertEqual([engine.prize_for(place) for place in (1, 2, 3)], [5000, 3000, 1500])
        self.assertGreater(engine.prize_for(1), engine.prize_for(2))
        self.assertGreater(engine.prize_for(2), engine.prize_for(3))

    def test_other_places_get_nothing(self):
        for place in (0, -1, 4, 10):
            self.assertEqual(engine.prize_for(place), 0)

    def test_medals(self):
        self.assertEqual([engine.medal(place) for place in (1, 2, 3)], ["🥇", "🥈", "🥉"])
        self.assertEqual(engine.medal(4), "**4.**")


class MinimumTests(unittest.TestCase):
    def test_every_category_has_a_minimum_and_a_label(self):
        for category in engine.CATEGORIES:
            self.assertGreaterEqual(engine.MINIMUMS[category], 1)
            self.assertIn(category, engine.LABELS)

    def test_qualifying_is_at_least_the_minimum(self):
        for category in engine.CATEGORIES:
            minimum = engine.MINIMUMS[category]
            self.assertFalse(engine.qualifies(category, minimum - 1))
            self.assertTrue(engine.qualifies(category, minimum))
            self.assertTrue(engine.qualifies(category, minimum + 1))


class TextTests(unittest.TestCase):
    def test_minutes_read_naturally(self):
        self.assertEqual(engine.format_minutes(0), "0m")
        self.assertEqual(engine.format_minutes(45), "45m")
        self.assertEqual(engine.format_minutes(60), "1h 00m")
        self.assertEqual(engine.format_minutes(125), "2h 05m")
        self.assertEqual(engine.format_minutes(-5), "0m")

    def test_values_by_category(self):
        self.assertEqual(engine.format_value("messages", 1), "1 message")
        self.assertEqual(engine.format_value("messages", 1234), "1,234 messages")
        self.assertEqual(engine.format_value("voice", 90), "1h 30m")


class CatchUpTests(unittest.TestCase):
    def test_only_finished_weeks_are_settled(self):
        self.assertEqual(engine.weeks_to_settle(10, 11), [10])
        self.assertEqual(engine.weeks_to_settle(11, 11), [])
        self.assertEqual(engine.weeks_to_settle(12, 11), [])

    def test_a_long_absence_settles_only_the_latest_few_weeks(self):
        weeks = engine.weeks_to_settle(1, 100)
        self.assertEqual(len(weeks), engine.MAX_CATCH_UP)
        self.assertEqual(weeks[-1], 99)
        self.assertEqual(weeks, sorted(weeks))

    def test_weeks_before_the_contest_started_are_not_settled(self):
        self.assertEqual(engine.weeks_to_settle(98, 100), [98, 99])


if __name__ == "__main__":
    unittest.main()
