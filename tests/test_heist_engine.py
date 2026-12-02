import random
import unittest

from modbot import heist_engine as engine


class OddsTests(unittest.TestCase):
    def test_every_crew_size_has_odds(self):
        self.assertEqual(set(engine.ODDS), set(range(engine.MIN_CREW, engine.MAX_CREW + 1)))

    def test_a_bigger_crew_is_safer_but_pays_less(self):
        sizes = sorted(engine.ODDS)
        for small, big in zip(sizes, sizes[1:]):
            self.assertLess(engine.ODDS[small][0], engine.ODDS[big][0], f"{big} people should be safer than {small}")
            self.assertGreater(engine.ODDS[small][1], engine.ODDS[big][1], f"{big} people should pay less than {small}")

    def test_the_house_always_wins_a_little_over_time(self):
        for crew in engine.ODDS:
            self.assertLess(engine.expected_return(crew), 1.0, crew)
            self.assertGreater(engine.expected_return(crew), 0.8, crew)  # but it is not a robbery of its own

    def test_a_win_always_pays_more_than_the_fee(self):
        for crew in engine.ODDS:
            self.assertGreater(engine.payout(1000, crew), 1000)

    def test_sizes_outside_the_range_use_the_nearest_row(self):
        self.assertEqual(engine.odds(1), engine.odds(engine.MIN_CREW))
        self.assertEqual(engine.odds(99), engine.odds(engine.MAX_CREW))

    def test_the_payout_is_a_whole_number_of_coins(self):
        self.assertEqual(engine.payout(500, 3), 1100)
        self.assertEqual(engine.payout(999, 10), 1498)
        self.assertEqual(engine.payout(7, 5), 13)  # 13.65 coins: always rounded down, never up
        self.assertIsInstance(engine.payout(7, 5), int)

    def test_the_biggest_fee_cannot_overflow_anything(self):
        self.assertEqual(engine.payout(engine.MAX_FEE, 3), 2_200_000)


class RollTests(unittest.TestCase):
    def test_the_dice_follow_the_chance(self):
        rng = random.Random(7)
        for crew, (chance, _) in engine.ODDS.items():
            wins = sum(engine.succeeds(rng, crew) for _ in range(20_000))
            self.assertAlmostEqual(wins / 20_000 * 100, chance, delta=1.5, msg=crew)

    def test_the_edges_of_the_roll(self):
        class Fixed:
            def __init__(self, value):
                self.value = value

            def randrange(self, stop):
                assert stop == 100
                return self.value

        chance = engine.ODDS[3][0]
        self.assertTrue(engine.succeeds(Fixed(chance - 1), 3))
        self.assertFalse(engine.succeeds(Fixed(chance), 3))
        self.assertTrue(engine.succeeds(Fixed(0), 3))
        self.assertFalse(engine.succeeds(Fixed(99), 10))


class TextTests(unittest.TestCase):
    def test_the_odds_text_has_one_line_per_crew_size(self):
        lines = engine.odds_lines()
        self.assertEqual(len(lines), len(engine.ODDS))
        self.assertIn("3 people", lines[0])
        self.assertIn("40%", lines[0])
        self.assertIn("220%", lines[0])
        self.assertIn("10 people", lines[-1])

    def test_there_are_several_story_lines(self):
        self.assertGreaterEqual(len(engine.WIN_LINES), 2)
        self.assertGreaterEqual(len(engine.LOSE_LINES), 2)

    def test_the_rules_are_sensible(self):
        self.assertLess(engine.MIN_CREW, engine.MAX_CREW)
        self.assertGreaterEqual(engine.MIN_FEE, 1)
        self.assertLessEqual(engine.JOIN_SECONDS, 120)


if __name__ == "__main__":
    unittest.main()
