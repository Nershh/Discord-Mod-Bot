import random
import unittest

from modbot import group_engine as engine


class TeamTests(unittest.TestCase):
    def test_everyone_is_on_exactly_one_team(self):
        people = list(range(11))
        teams = engine.split_teams(people, 3, random.Random(1))
        self.assertEqual(sorted(p for team in teams for p in team), people)

    def test_sizes_differ_by_at_most_one(self):
        for count_people in range(1, 30):
            for count_teams in range(1, 8):
                teams = engine.split_teams(list(range(count_people)), count_teams, random.Random(count_people))
                sizes = [len(t) for t in teams]
                self.assertLessEqual(max(sizes) - min(sizes), 1, (count_people, count_teams))

    def test_never_more_teams_than_people_and_never_fewer_than_one(self):
        self.assertEqual(len(engine.split_teams([1, 2], 5, random.Random(1))), 2)
        self.assertEqual(len(engine.split_teams([1, 2, 3], 0, random.Random(1))), 1)
        self.assertEqual(len(engine.split_teams([1, 2, 3], -4, random.Random(1))), 1)
        self.assertEqual(engine.split_teams([], 3, random.Random(1)), [[]])

    def test_it_is_random_but_repeatable(self):
        first = engine.split_teams(list(range(10)), 2, random.Random(7))
        self.assertEqual(first, engine.split_teams(list(range(10)), 2, random.Random(7)))
        others = {tuple(map(tuple, engine.split_teams(list(range(10)), 2, random.Random(seed)))) for seed in range(20)}
        self.assertGreater(len(others), 5)

    def test_the_input_is_not_changed(self):
        people = [3, 1, 2]
        engine.split_teams(people, 2, random.Random(1))
        self.assertEqual(people, [3, 1, 2])

    def test_lines(self):
        lines = engine.team_lines([[1, 2], [3]])
        self.assertEqual(lines, ["**Team 1** (2): <@1>, <@2>", "**Team 2** (1): <@3>"])

    def test_spots(self):
        self.assertEqual(engine.spots_text(1, 4), "3 spots left")
        self.assertEqual(engine.spots_text(3, 4), "1 spot left")
        self.assertEqual(engine.spots_text(4, 4), "Full!")
        self.assertEqual(engine.spots_text(5, 4), "Full!")


if __name__ == "__main__":
    unittest.main()
