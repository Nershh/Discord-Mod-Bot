import random
import unittest

from modbot import shop_engine as engine
from modbot.shop_engine import ACTIVITIES, LOOT_BY_KEY, PRODUCTS, TOOLS, TOP_TIER


class ToolAndProductTests(unittest.TestCase):
    def test_every_tool_has_four_names_and_three_upgrades_in_the_shop(self):
        for tool in TOOLS:
            self.assertEqual(len(tool.names), TOP_TIER + 1, tool.key)
            self.assertEqual(tool.name(99), tool.names[-1])
            self.assertEqual(tool.name(-3), tool.names[0])
            upgrades = [p for p in PRODUCTS if p.tool == tool.key]
            self.assertEqual([p.tier for p in upgrades], [1, 2, 3])
            self.assertEqual([p.price for p in upgrades], list(engine.UPGRADE_PRICES))

    def test_every_activity_has_a_tool(self):
        self.assertEqual({a.key for a in ACTIVITIES}, set(engine.TOOL_FOR_ACTIVITY))

    def test_product_keys_and_names_are_unique(self):
        keys = [p.key for p in PRODUCTS]
        names = [p.name.casefold() for p in PRODUCTS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(names), len(set(names)))

    def test_find_product_by_key_or_name_ignoring_capitals_and_spaces(self):
        self.assertEqual(engine.find_product("rod2").name, "Pro Rod")
        self.assertEqual(engine.find_product("  pro   ROD ").key, "rod2")
        self.assertEqual(engine.find_product("Double XP (1 hour)").key, "xp1h")
        self.assertIsNone(engine.find_product("sword"))
        self.assertIsNone(engine.find_product(""))
        self.assertIsNone(engine.find_product(None))

    def test_tools_must_be_bought_one_step_at_a_time(self):
        rod2 = engine.PRODUCTS_BY_KEY["rod2"]
        self.assertIn("Sturdy Rod first", engine.tool_problem(rod2, 0))
        self.assertIsNone(engine.tool_problem(rod2, 1))
        self.assertIn("already have", engine.tool_problem(rod2, 2))
        self.assertIn("already have", engine.tool_problem(rod2, 3))
        self.assertIsNone(engine.tool_problem(engine.PRODUCTS_BY_KEY["xp1h"], 0))

    def test_next_upgrade(self):
        self.assertEqual(engine.next_upgrade("bow", 0).key, "bow1")
        self.assertEqual(engine.next_upgrade("bow", 2).key, "bow3")
        self.assertIsNone(engine.next_upgrade("bow", TOP_TIER))

    def test_boosts_are_priced_so_a_day_costs_less_than_24_single_hours(self):
        hour, day = engine.PRODUCTS_BY_KEY["xp1h"], engine.PRODUCTS_BY_KEY["xp24h"]
        self.assertLess(day.price, hour.price * 24)
        self.assertEqual((hour.hours, day.hours), (1, 24))


class LootTests(unittest.TestCase):
    def test_loot_keys_are_unique_and_prefixed_by_their_activity(self):
        seen = set()
        for activity in ACTIVITIES:
            for loot in activity.loot:
                self.assertTrue(loot.key.startswith(activity.key + ":"), loot.key)
                self.assertNotIn(loot.key, seen)
                seen.add(loot.key)
        self.assertEqual(seen, set(LOOT_BY_KEY))

    def test_values_rise_with_rarity(self):
        for activity in ACTIVITIES:
            values = [loot.value for loot in activity.loot]
            self.assertEqual(values, sorted(values), activity.key)

    def test_better_tools_make_rare_finds_more_likely_and_never_less(self):
        for activity in ACTIVITIES:
            rarest = activity.loot[-1]
            self.assertEqual(rarest.weights[0], 0)
            self.assertEqual(list(rarest.weights), sorted(rarest.weights), rarest.key)
            self.assertLessEqual(activity.nothing[3], activity.nothing[0])

    def test_each_upgrade_is_worth_more_per_try_than_the_one_before(self):
        for activity in ACTIVITIES:
            values = [engine.expected_value(activity, tier) for tier in range(TOP_TIER + 1)]
            self.assertEqual(values, sorted(values), activity.key)
            self.assertGreater(values[1], values[0] * 1.5, activity.key)

    def test_an_upgrade_pays_for_itself_in_a_sensible_time(self):
        # Tries are 10 minutes apart; the price should come back within about three days of playing every try.
        for activity in ACTIVITIES:
            for tier in range(1, TOP_TIER + 1):
                gain = engine.expected_value(activity, tier) - engine.expected_value(activity, tier - 1)
                tries = engine.UPGRADE_PRICES[tier - 1] / gain
                self.assertLess(tries, 3 * 24 * 6, (activity.key, tier, tries))
                self.assertGreater(tries, 10, (activity.key, tier, tries))  # but it should never be an instant win

    def test_rolling_follows_the_weights(self):
        rng = random.Random(1)
        activity = ACTIVITIES[0]
        counts = {}
        for _ in range(20000):
            found = engine.roll(activity, 0, rng)
            counts[found.key if found else None] = counts.get(found.key if found else None, 0) + 1
        self.assertNotIn("fish:whale", counts)  # weight 0 with the starter tool
        total = activity.nothing[0] + sum(loot.weights[0] for loot in activity.loot)
        self.assertAlmostEqual(counts[None] / 20000, activity.nothing[0] / total, delta=0.02)
        self.assertGreater(counts["fish:carp"], counts["fish:puffer"])

    def test_the_top_tool_can_find_the_rarest_thing(self):
        rng = random.Random(2)
        found = {engine.roll(ACTIVITIES[1], TOP_TIER, rng) for _ in range(20000)}
        self.assertIn(LOOT_BY_KEY["mine:mythril"], found)

    def test_the_tier_is_clamped(self):
        rng = random.Random(3)
        self.assertIn(engine.roll(ACTIVITIES[2], 99, rng), (None, *ACTIVITIES[2].loot))
        self.assertEqual(engine.expected_value(ACTIVITIES[2], 99), engine.expected_value(ACTIVITIES[2], TOP_TIER))
        self.assertEqual(engine.expected_value(ACTIVITIES[2], -1), engine.expected_value(ACTIVITIES[2], 0))

    def test_stories_name_the_find_or_say_nothing_was_found(self):
        rng = random.Random(4)
        for activity in ACTIVITIES:
            self.assertEqual(engine.story(activity, None, rng), activity.nothing_line)
            for loot in activity.loot:
                text = engine.story(activity, loot, rng)
                self.assertIn(loot.name, text)
                self.assertIn(f"{loot.value:,}", text)
            for line in activity.lines:
                self.assertIn("{found}", line)

    def test_loot_text(self):
        carp = LOOT_BY_KEY["fish:carp"]
        self.assertEqual(engine.loot_text(carp), "🐟 Carp")
        self.assertEqual(engine.loot_text(carp, 1200), "🐟 Carp ×1,200")


class SellingTests(unittest.TestCase):
    def test_only_known_items_with_something_in_stock_are_sellable(self):
        inventory = {"fish:carp": 3, "fish:boot": 0, "mystery": 5, "mine:gold": 1}
        self.assertEqual(engine.sellable(inventory), {"fish:carp": 3, "mine:gold": 1})

    def test_worth(self):
        self.assertEqual(engine.worth({"fish:carp": 2, "mine:gold": 1, "mystery": 9}), 2 * 25 + 250)
        self.assertEqual(engine.worth({}), 0)

    def test_find_loot_by_name_or_key(self):
        self.assertEqual(engine.find_loot("carp").key, "fish:carp")
        self.assertEqual(engine.find_loot("GIANT   octopus").key, "fish:octopus")
        self.assertEqual(engine.find_loot("mine:ruby").key, "mine:ruby")
        self.assertIsNone(engine.find_loot("unicorn"))
        self.assertIsNone(engine.find_loot(""))


class HoursTextTests(unittest.TestCase):
    def test_words(self):
        self.assertEqual(engine.hours_text(0), "for good")
        self.assertEqual(engine.hours_text(1), "for 1 hour")
        self.assertEqual(engine.hours_text(5), "for 5 hours")
        self.assertEqual(engine.hours_text(24), "for 1 day")
        self.assertEqual(engine.hours_text(48), "for 2 days")
        self.assertEqual(engine.hours_text(36), "for 36 hours")


if __name__ == "__main__":
    unittest.main()
