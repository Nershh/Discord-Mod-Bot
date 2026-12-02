import unittest

from modbot import quest_engine as engine
from modbot.quest_engine import QUESTS, QUESTS_BY_KEY, QUESTS_PER_DAY


class QuestListTests(unittest.TestCase):
    def test_keys_are_unique_and_lookup_works(self):
        self.assertEqual(len(QUESTS_BY_KEY), len(QUESTS))

    def test_every_quest_is_reachable_and_pays(self):
        for quest in QUESTS:
            self.assertGreater(quest.target, 0, quest.key)
            self.assertGreater(quest.coins, 0, quest.key)
            self.assertGreater(quest.xp, 0, quest.key)
            self.assertTrue(quest.text and quest.emoji, quest.key)

    def test_there_are_enough_kinds_for_a_day(self):
        self.assertGreaterEqual(len(engine.KINDS), QUESTS_PER_DAY)

    def test_prizes_are_in_proportion_to_the_work(self):
        # The harder version of the same kind of quest must pay more.
        by_kind = {}
        for quest in QUESTS:
            by_kind.setdefault(quest.kind, []).append(quest)
        for kind, quests in by_kind.items():
            quests.sort(key=lambda q: q.target)
            self.assertEqual([q.coins for q in quests], sorted(q.coins for q in quests), kind)


class DayTests(unittest.TestCase):
    def test_day_number_changes_at_midnight_utc(self):
        self.assertEqual(engine.day_number(0), 0)
        self.assertEqual(engine.day_number(86399), 0)
        self.assertEqual(engine.day_number(86400), 1)
        self.assertEqual(engine.next_reset(1), 2 * 86400)

    def test_three_different_kinds_each_day_and_the_same_for_everyone(self):
        for guild in (1, 2, 12345678901234):
            for day in range(60):
                today = engine.quests_for(guild, day)
                self.assertEqual(len(today), QUESTS_PER_DAY)
                self.assertEqual(len({q.kind for q in today}), QUESTS_PER_DAY)
                self.assertEqual(today, engine.quests_for(guild, day))

    def test_servers_and_days_differ_over_time(self):
        a = {tuple(q.key for q in engine.quests_for(1, d)) for d in range(40)}
        b = [tuple(q.key for q in engine.quests_for(2, d)) for d in range(40)]
        self.assertGreater(len(a), 20)
        self.assertNotEqual([tuple(q.key for q in engine.quests_for(1, d)) for d in range(40)], b)

    def test_every_quest_comes_up_eventually(self):
        seen = {q.key for d in range(400) for q in engine.quests_for(7, d)}
        self.assertEqual(seen, set(QUESTS_BY_KEY))


class StreakTests(unittest.TestCase):
    def test_bonus_grows_then_stops(self):
        self.assertEqual(engine.streak_bonus(1), engine.STREAK_BONUS_BASE)
        self.assertEqual(engine.streak_bonus(2), engine.STREAK_BONUS_BASE + engine.STREAK_BONUS_STEP)
        top = engine.streak_bonus(engine.STREAK_BONUS_CAP_DAYS)
        self.assertEqual(engine.streak_bonus(500), top)
        self.assertEqual(engine.streak_bonus(0), engine.STREAK_BONUS_BASE)
        self.assertEqual(engine.streak_bonus(-4), engine.STREAK_BONUS_BASE)

    def test_streak_after_finishing_today(self):
        self.assertEqual(engine.streak_after(0, 0, 10), 1)  # never done it
        self.assertEqual(engine.streak_after(3, 9, 10), 4)  # yesterday counts
        self.assertEqual(engine.streak_after(3, 10, 10), 3)  # already counted today
        self.assertEqual(engine.streak_after(3, 7, 10), 1)  # a day was skipped

    def test_streak_shown_today(self):
        self.assertEqual(engine.streak_now(5, 10, 10), 5)
        self.assertEqual(engine.streak_now(5, 9, 10), 5)  # still alive: today can extend it
        self.assertEqual(engine.streak_now(5, 8, 10), 0)


class BarTests(unittest.TestCase):
    def test_bar_fills_in_proportion(self):
        self.assertEqual(engine.bar(0, 10), "▱" * 10)
        self.assertEqual(engine.bar(5, 10), "▰" * 5 + "▱" * 5)
        self.assertEqual(engine.bar(10, 10), "▰" * 10)
        self.assertEqual(engine.bar(99, 10), "▰" * 10)
        self.assertEqual(engine.bar(-3, 10), "▱" * 10)
        self.assertEqual(len(engine.bar(7, 20, width=6)), 6)

    def test_a_target_of_zero_is_full(self):
        self.assertEqual(engine.bar(0, 0), "▰" * 10)


class MessageCountingTests(unittest.TestCase):
    def test_a_normal_message_counts_the_first_time(self):
        self.assertTrue(engine.counts_message("hello everyone, how is it going", None, 1000.0))

    def test_rapid_fire_does_not(self):
        self.assertFalse(engine.counts_message("hello everyone, how is it going", 1000.0, 1000.0 + engine.MESSAGE_GAP_SECONDS - 1))
        self.assertTrue(engine.counts_message("hello everyone, how is it going", 1000.0, 1000.0 + engine.MESSAGE_GAP_SECONDS))

    def test_tiny_messages_do_not(self):
        self.assertFalse(engine.counts_message("k", None, 1000.0))
        self.assertFalse(engine.counts_message("", None, 1000.0))


if __name__ == "__main__":
    unittest.main()
