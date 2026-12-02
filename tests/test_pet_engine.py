import unittest

from modbot import pet_engine as engine

HOUR = 3600


def pet(species="cat", xp=0, food=100, food_at=0, fun=100, fun_at=0):
    return {"species": species, "xp": xp, "food": food, "food_at": food_at, "fun": fun, "fun_at": fun_at}


class SpeciesTests(unittest.TestCase):
    def test_every_species_is_complete_and_findable(self):
        keys = [species.key for species in engine.SPECIES]
        self.assertEqual(len(keys), len(set(keys)))
        for species in engine.SPECIES:
            self.assertGreater(species.price, 0)
            self.assertTrue(0 < species.cap_bp <= 1000)  # never more than +10%
            self.assertIs(engine.find_species(species.key), species)
            self.assertIs(engine.find_species(species.name.upper()), species)
        self.assertIsNone(engine.find_species("unicorn"))
        self.assertIsNone(engine.find_species(None))

    def test_pricier_pets_can_add_more(self):
        by_price = sorted(engine.SPECIES, key=lambda s: (s.price, s.cap_bp))
        caps = [s.cap_bp for s in by_price]
        self.assertEqual(caps, sorted(caps))

    def test_the_best_pet_still_adds_at_most_ten_percent(self):
        self.assertEqual(max(s.cap_bp for s in engine.SPECIES), 1000)


class LevelTests(unittest.TestCase):
    def test_levels_follow_the_xp_table(self):
        self.assertEqual([engine.level_for(xp) for xp in (0, 49, 50, 199, 200, 449, 450)], [1, 1, 2, 2, 3, 3, 4])
        self.assertEqual(engine.level_for(engine.xp_for_level(10)), 10)
        self.assertEqual(engine.level_for(engine.xp_for_level(10) - 1), 9)

    def test_the_top_level_is_a_cap(self):
        self.assertEqual(engine.level_for(engine.xp_for_level(engine.MAX_LEVEL)), engine.MAX_LEVEL)
        self.assertEqual(engine.level_for(10**9), engine.MAX_LEVEL)

    def test_negative_xp_is_level_one(self):
        self.assertEqual(engine.level_for(-5), 1)

    def test_progress_towards_the_next_level(self):
        self.assertEqual(engine.progress(0), (0, 50))
        self.assertEqual(engine.progress(75), (25, 150))
        self.assertEqual(engine.progress(10**9), (0, 0))


class NeedsTests(unittest.TestCase):
    def test_a_bar_drains_evenly_to_zero_and_stops(self):
        self.assertEqual(engine.current(100, 0, 0, 48), 100)
        self.assertEqual(engine.current(100, 0, 24 * HOUR, 48), 50)
        self.assertEqual(engine.current(100, 0, 1, 48), 99)  # the bar starts to go down straight away
        self.assertEqual(engine.current(100, 0, 48 * HOUR, 48), 0)
        self.assertEqual(engine.current(100, 0, 10**9, 48), 0)
        self.assertEqual(engine.current(100, 1000, 0, 48), 100)  # a clock that went backwards doesn't overfill it

    def test_food_lasts_two_days_and_fun_one(self):
        p = pet()
        self.assertEqual(engine.food_now(p, 24 * HOUR), 50)
        self.assertEqual(engine.fun_now(p, 24 * HOUR), 0)

    def test_a_full_pet_is_not_hungry_until_a_few_hours_pass(self):
        p = pet()
        self.assertFalse(engine.can_feed(p, 0))
        self.assertFalse(engine.can_feed(p, 4 * HOUR))
        self.assertTrue(engine.can_feed(p, 6 * HOUR))
        self.assertFalse(engine.can_play(p, 2 * HOUR))
        self.assertTrue(engine.can_play(p, 3 * HOUR))

    def test_the_wait_shown_matches_when_it_becomes_possible(self):
        for value, at, hours, kind in ((100, 0, 48, "food"), (100, 0, 24, "fun"), (100, 5000, 48, "food")):
            p = pet(food=value, food_at=at, fun=value, fun_at=at)
            ready = engine.can_feed if kind == "food" else engine.can_play
            for now in (at, at + HOUR, at + 2 * HOUR):
                wait = engine.seconds_until_ready(value, at, now, hours)
                self.assertGreater(wait, 0)
                self.assertFalse(ready(p, now + wait - 1), (kind, now))
                self.assertTrue(ready(p, now + wait), (kind, now))

    def test_no_wait_when_it_is_already_possible(self):
        self.assertEqual(engine.seconds_until_ready(100, 0, 10 * HOUR, 48), 0)
        self.assertEqual(engine.seconds_until_ready(50, 0, 0, 48), 0)

    def test_moods(self):
        self.assertIn("Starving", engine.mood(0, 100))
        self.assertIn("Lonely", engine.mood(100, 0))
        self.assertIn("Hungry", engine.mood(10, 100))
        self.assertIn("Bored", engine.mood(100, 10))
        self.assertIn("Happy", engine.mood(60, 60))

    def test_the_bar_picture(self):
        self.assertEqual(engine.bar(100), "█" * 10)
        self.assertEqual(engine.bar(0), "░" * 10)
        self.assertEqual(engine.bar(50), "█" * 5 + "░" * 5)
        self.assertEqual(len(engine.bar(250)), 10)
        self.assertEqual(len(engine.bar(-5)), 10)


class BonusTests(unittest.TestCase):
    def test_a_new_pet_adds_a_little_and_a_maxed_pet_adds_its_cap(self):
        cat = next(s for s in engine.SPECIES if s.key == "cat")
        self.assertEqual(engine.bonus_bp("cat", engine.xp_for_level(engine.MAX_LEVEL), 100, 100), cat.cap_bp)
        new = engine.bonus_bp("cat", 0, 100, 100)
        self.assertTrue(0 < new < cat.cap_bp)

    def test_the_bonus_grows_with_every_level(self):
        values = [engine.bonus_bp("dragon", engine.xp_for_level(level), 100, 100) for level in range(1, 21)]
        self.assertEqual(values, sorted(values))
        self.assertEqual(len(set(values)), len(values))
        self.assertEqual(values[-1], 1000)

    def test_a_starving_or_lonely_pet_adds_nothing(self):
        self.assertEqual(engine.bonus_bp("dragon", 5000, 0, 100), 0)
        self.assertEqual(engine.bonus_bp("dragon", 5000, 100, 0), 0)
        self.assertGreater(engine.bonus_bp("dragon", 5000, 1, 1), 0)

    def test_an_unknown_species_adds_nothing(self):
        self.assertEqual(engine.bonus_bp("unicorn", 5000, 100, 100), 0)

    def test_coins_added_to_a_sale(self):
        top = pet("dragon", xp=engine.xp_for_level(20), food_at=0, fun_at=0)
        self.assertEqual(engine.bonus_for(top, 1000, 0), 100)
        self.assertEqual(engine.bonus_for(top, 1, 0), 0)  # rounds down, never up
        self.assertEqual(engine.bonus_for(top, 0, 0), 0)
        self.assertEqual(engine.bonus_for(top, -50, 0), 0)
        self.assertEqual(engine.bonus_for(None, 1000, 0), 0)

    def test_the_bonus_stops_when_the_pet_is_neglected(self):
        top = pet("dragon", xp=engine.xp_for_level(20))
        self.assertEqual(engine.bonus_for(top, 1000, 0), 100)
        self.assertEqual(engine.bonus_for(top, 1000, 25 * HOUR), 0)  # bored after a day
        cared = dict(top, fun_at=20 * HOUR)
        self.assertEqual(engine.bonus_for(cared, 1000, 25 * HOUR), 100)

    def test_percent_text(self):
        self.assertEqual(engine.percent_text(600), "6%")
        self.assertEqual(engine.percent_text(125), "1.2%")
        self.assertEqual(engine.percent_text(450), "4.5%")


class NameTests(unittest.TestCase):
    def test_names_are_cleaned(self):
        self.assertEqual(engine.clean_name("  Mr   Whiskers  ", "Cat"), "Mr Whiskers")
        self.assertEqual(engine.clean_name("a" * 50, "Cat"), "a" * engine.MAX_NAME)

    def test_pings_and_mentions_cannot_be_smuggled_in(self):
        for text in ("@everyone", "<@123>", "@here"):
            cleaned = engine.clean_name(text, "Cat")
            self.assertNotIn("@", cleaned)
            self.assertNotIn("<", cleaned)

    def test_nothing_left_uses_the_default(self):
        self.assertEqual(engine.clean_name("", "Cat"), "Cat")
        self.assertEqual(engine.clean_name(None, "Cat"), "Cat")
        self.assertEqual(engine.clean_name("@<>", "Cat"), "Cat")
        self.assertEqual(engine.clean_name("\n\t", "Cat"), "Cat")

    def test_line_breaks_become_spaces(self):
        self.assertEqual(engine.clean_name("big\nfluffy", "Cat"), "big fluffy")

    def test_emoji_are_fine(self):
        self.assertEqual(engine.clean_name("Sparky ⚡", "Cat"), "Sparky ⚡")


if __name__ == "__main__":
    unittest.main()
