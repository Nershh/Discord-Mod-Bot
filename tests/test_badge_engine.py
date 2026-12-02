import unittest

from modbot import badge_engine as engine
from modbot import shop_engine


class BadgeListTests(unittest.TestCase):
    def test_keys_names_and_emoji_are_all_different(self):
        for field in ("key", "name", "emoji"):
            values = [getattr(badge, field) for badge in engine.BADGES]
            self.assertEqual(len(values), len(set(values)), field)

    def test_every_badge_has_a_group_and_a_way_to_earn_it(self):
        for badge in engine.BADGES:
            self.assertTrue(badge.how and badge.group and badge.needed >= 1, badge.key)
        self.assertEqual(set(engine.GROUPS), {badge.group for badge in engine.BADGES})

    def test_tiers_of_the_same_stat_get_harder_in_the_order_they_are_listed(self):
        last: dict[str, int] = {}
        for badge in engine.BADGES:
            self.assertGreater(badge.needed, last.get(badge.stat, 0), badge.key)
            last[badge.stat] = badge.needed

    def test_every_counted_stat_is_a_counter_or_something_the_profile_looks_up(self):
        looked_up = {"messages", "level", "worth", "daily_streak", "quest_streak", "duel_wins", "wordle_won", "wordle_best_streak", "pet_level"}
        for badge in engine.BADGES:
            self.assertTrue(badge.stat in engine.COUNTER_KEYS or badge.stat in looked_up, badge.key)

    def test_the_activity_badges_match_the_real_gathering_activities(self):
        for activity in shop_engine.ACTIVITIES:
            self.assertIn(activity.key, engine.COUNTER_KEYS)

    def test_the_level_badges_fit_the_level_cap(self):
        from modbot.xp_engine import MAX_LEVEL

        self.assertTrue(all(b.needed <= MAX_LEVEL for b in engine.BADGES if b.stat == "level"))
        self.assertEqual(max(b.needed for b in engine.BADGES if b.stat == "level"), MAX_LEVEL)

    def test_the_pet_badges_fit_the_pet_level_cap(self):
        from modbot.pet_engine import MAX_LEVEL

        self.assertTrue(all(b.needed <= MAX_LEVEL for b in engine.BADGES if b.stat == "pet_level"))


class EarnedTests(unittest.TestCase):
    def test_nothing_is_earned_with_no_activity(self):
        self.assertEqual(engine.earned({}), [])
        self.assertEqual(engine.earned({"messages": 99, "level": 4}), [])

    def test_the_exact_goal_earns_the_badge(self):
        self.assertEqual(engine.earned({"messages": 100}), ["chat_100"])
        self.assertEqual(engine.earned({"messages": 1000}), ["chat_100", "chat_1000"])

    def test_several_stats_earn_several_badges_in_list_order(self):
        keys = engine.earned({"level": 30, "worth": 20_000, "duel_wins": 1})
        self.assertEqual(keys, ["level_5", "level_25", "worth_10k", "duel_1"])

    def test_unknown_stats_are_ignored(self):
        self.assertEqual(engine.earned({"nonsense": 10**9}), [])


class ProgressTests(unittest.TestCase):
    def test_progress_stops_at_the_goal(self):
        badge = engine.BY_KEY["chat_100"]
        self.assertEqual(engine.progress(badge, {"messages": 37}), (37, 100))
        self.assertEqual(engine.progress(badge, {"messages": 5000}), (100, 100))
        self.assertEqual(engine.progress(badge, {}), (0, 100))


class BioTests(unittest.TestCase):
    def test_spaces_and_line_breaks_are_tidied(self):
        self.assertEqual(engine.clean_bio("  hello \n\n  world\t!  "), "hello world !")

    def test_empty_is_allowed_and_means_no_bio(self):
        self.assertEqual(engine.clean_bio(""), "")
        self.assertEqual(engine.clean_bio(None), "")
        self.assertEqual(engine.clean_bio("   ​  "), "")

    def test_the_length_limit(self):
        self.assertEqual(len(engine.clean_bio("a" * engine.MAX_BIO)), engine.MAX_BIO)
        with self.assertRaises(ValueError) as caught:
            engine.clean_bio("a" * (engine.MAX_BIO + 1))
        self.assertIn(str(engine.MAX_BIO + 1), str(caught.exception))

    def test_links_and_invites_are_refused(self):
        for text in ("see https://example.com", "http://x.y", "www.example.com", "join discord.gg/abc", "discord.com/invite/abc", "discordapp.com/invite/z", "come to .gg/thing", "HTTPS://LOUD.COM"):
            with self.assertRaises(ValueError, msg=text):
                engine.clean_bio(text)

    def test_normal_text_with_dots_is_fine(self):
        self.assertEqual(engine.clean_bio("I like pizza. A lot... really."), "I like pizza. A lot... really.")

    def test_a_bio_cannot_ping(self):
        text = engine.clean_bio("hi @everyone and @here")
        self.assertNotIn("@", text)
        self.assertIn("everyone", text)

    def test_only_known_activities_are_counted(self):
        self.assertTrue(engine.counts_for("fish"))
        self.assertTrue(engine.counts_for("heist_win"))
        self.assertFalse(engine.counts_for("message"))
        self.assertFalse(engine.counts_for("voice"))
        self.assertFalse(engine.counts_for("daily"))


if __name__ == "__main__":
    unittest.main()
