import datetime as dt
import random
import unittest

from modbot import boss_engine as engine


def stamp(year, month, day, hour=12, minute=0):
    return dt.datetime(year, month, day, hour, minute).timestamp()


class WeekTests(unittest.TestCase):
    def test_weeks_start_on_monday_at_midnight(self):
        sunday_night = stamp(2027, 1, 17, 23, 59)
        monday_morning = stamp(2027, 1, 18, 0, 0)
        self.assertEqual(engine.week_number(monday_morning), engine.week_number(sunday_night) + 1)
        self.assertEqual(engine.week_number(stamp(2027, 1, 18)), engine.week_number(stamp(2027, 1, 24, 23, 59)))

    def test_the_week_ends_next_monday_midnight(self):
        for now in (stamp(2027, 1, 18, 0, 0), stamp(2027, 1, 20), stamp(2027, 1, 24, 23, 59)):
            end = dt.datetime.fromtimestamp(engine.week_end(now))
            self.assertEqual((end.year, end.month, end.day, end.hour, end.minute, end.weekday()), (2027, 1, 25, 0, 0, 0))

    def test_a_week_starts_on_a_monday_at_midnight_and_ends_when_the_next_begins(self):
        for week in (0, 1, 40, 52):
            start = dt.datetime.fromtimestamp(engine.week_start(week))
            self.assertEqual((start.weekday(), start.hour, start.minute), (0, 0, 0))
            self.assertEqual(engine.week_number(engine.week_start(week)), week)
            self.assertEqual(engine.week_number(engine.week_start(week) - 1), week - 1)
            self.assertEqual(engine.week_end(engine.week_start(week) + 3600), engine.week_start(week + 1))

    def test_every_week_has_its_own_boss_and_they_cycle(self):
        bosses = [engine.boss_for(week) for week in range(len(engine.BOSSES))]
        self.assertEqual(len({boss.name for boss in bosses}), len(engine.BOSSES))
        self.assertEqual(engine.boss_for(0), engine.boss_for(len(engine.BOSSES)))

    def test_a_boss_that_appears_late_in_the_week_still_stays_a_while(self):
        saturday_night = stamp(2027, 1, 23, 22)
        self.assertGreaterEqual(engine.ends_at(saturday_night) - saturday_night, engine.MIN_DURATION)
        monday = stamp(2027, 1, 18, 0, 1)
        self.assertEqual(engine.ends_at(monday), engine.week_end(monday))


class HealthTests(unittest.TestCase):
    def test_health_follows_the_size_of_the_server_within_limits(self):
        self.assertEqual(engine.boss_hp(0), engine.MIN_HP)
        self.assertEqual(engine.boss_hp(10), engine.MIN_HP)
        self.assertEqual(engine.boss_hp(100), 100 * engine.HP_PER_MEMBER)
        self.assertEqual(engine.boss_hp(10**6), engine.MAX_HP)

    def test_damage_grows_with_level_and_stays_in_range(self):
        rng = random.Random(7)
        new = [engine.attack_damage(rng, 0) for _ in range(300)]
        self.assertTrue(80 <= min(new) and max(new) <= 120)
        rng = random.Random(7)
        high = [engine.attack_damage(rng, 50) for _ in range(300)]
        self.assertGreater(min(high), max(new))
        self.assertEqual(engine.attack_damage(random.Random(1), 500), engine.attack_damage(random.Random(1), engine.LEVEL_CAP_FOR_DAMAGE))
        self.assertEqual(engine.attack_damage(random.Random(1), -5), engine.attack_damage(random.Random(1), 0))

    def test_the_bar(self):
        self.assertEqual(engine.hp_bar(100, 100), "🟥" * 10)
        self.assertEqual(engine.hp_bar(0, 100), "⬛" * 10)
        self.assertEqual(engine.hp_bar(1, 100), "🟥" + "⬛" * 9)
        self.assertEqual(engine.hp_bar(50, 100), "🟥" * 5 + "⬛" * 5)
        self.assertEqual(engine.hp_bar(5, 0), "⬛" * 10)
        self.assertEqual(len(engine.hp_bar(37, 100)), 10)


class SplitTests(unittest.TestCase):
    def test_everything_in_the_pool_is_handed_out(self):
        for pool, damage in ((1000, {1: 50, 2: 30, 3: 20}), (1001, {1: 1, 2: 1, 3: 1}), (7, {1: 5, 2: 3}), (10**6, {1: 123, 2: 456, 3: 789})):
            paid = engine.split_pool(pool, damage)
            self.assertEqual(sum(paid.values()), pool, (pool, damage))

    def test_more_damage_means_more_coins(self):
        paid = engine.split_pool(1000, {1: 50, 2: 30, 3: 20})
        self.assertEqual(paid, {1: 500, 2: 300, 3: 200})

    def test_the_last_hit_bonus_comes_out_of_the_same_pool(self):
        paid = engine.split_pool(1000, {1: 50, 2: 30, 3: 20}, last_hit=3, bonus=100)
        self.assertEqual(sum(paid.values()), 1000)
        self.assertEqual(paid[3], 100 + 900 * 20 // 100)
        self.assertGreater(paid[3], paid[2] - 100)

    def test_the_last_hitter_gets_nothing_extra_if_they_did_no_damage(self):
        paid = engine.split_pool(1000, {1: 50, 2: 50}, last_hit=9, bonus=100)
        self.assertEqual(paid, {1: 500, 2: 500})

    def test_the_bonus_cannot_be_bigger_than_the_pool(self):
        paid = engine.split_pool(100, {1: 10}, last_hit=1, bonus=500)
        self.assertEqual(paid, {1: 100})

    def test_a_single_fighter_gets_it_all(self):
        self.assertEqual(engine.split_pool(777, {5: 3}), {5: 777})

    def test_nobody_fought_or_no_pool(self):
        self.assertEqual(engine.split_pool(1000, {}), {})
        self.assertEqual(engine.split_pool(1000, {1: 0}), {})
        self.assertEqual(engine.split_pool(0, {1: 5}), {})

    def test_people_who_would_get_zero_are_left_out(self):
        paid = engine.split_pool(10, {1: 1, 2: 1000})
        self.assertNotIn(1, paid)
        self.assertEqual(sum(paid.values()), 10)

    def test_the_rounding_leftover_goes_to_the_biggest_hitter(self):
        paid = engine.split_pool(10, {1: 1, 2: 1, 3: 1})
        self.assertEqual(sum(paid.values()), 10)
        self.assertEqual(paid[1], 4)  # a tie: the lowest id

    def test_pools(self):
        self.assertEqual(engine.pool_for(10_000), 5_000)
        self.assertEqual(engine.pool_for(10_000, engine.ESCAPE_PERCENT), 2_500)
        self.assertLess(engine.ESCAPE_PERCENT, engine.POOL_PERCENT)


if __name__ == "__main__":
    unittest.main()
