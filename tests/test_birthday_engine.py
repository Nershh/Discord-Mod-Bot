import unittest
from datetime import date, datetime, timezone

from modbot import birthday_engine as engine


class DateTests(unittest.TestCase):
    def test_valid_dates(self):
        self.assertTrue(engine.valid_date(1, 31))
        self.assertTrue(engine.valid_date(2, 29))
        self.assertTrue(engine.valid_date(12, 31))
        self.assertFalse(engine.valid_date(2, 30))
        self.assertFalse(engine.valid_date(4, 31))
        self.assertFalse(engine.valid_date(0, 5))
        self.assertFalse(engine.valid_date(13, 5))
        self.assertFalse(engine.valid_date(5, 0))
        self.assertFalse(engine.valid_date(5, -1))

    def test_today(self):
        self.assertTrue(engine.celebrates_today(3, 5, date(2026, 3, 5)))
        self.assertFalse(engine.celebrates_today(3, 5, date(2026, 3, 6)))
        self.assertFalse(engine.celebrates_today(3, 5, date(2026, 4, 5)))

    def test_leap_day_people_celebrate_on_the_28th_in_other_years(self):
        self.assertTrue(engine.celebrates_today(2, 29, date(2026, 2, 28)))
        self.assertFalse(engine.celebrates_today(2, 29, date(2026, 3, 1)))
        self.assertTrue(engine.celebrates_today(2, 29, date(2028, 2, 29)))
        self.assertFalse(engine.celebrates_today(2, 29, date(2028, 2, 28)))  # a leap year: the real day exists
        self.assertFalse(engine.celebrates_today(2, 28, date(2026, 3, 1)))

    def test_the_28th_is_still_the_28th(self):
        self.assertTrue(engine.celebrates_today(2, 28, date(2026, 2, 28)))


class LocalDateTests(unittest.TestCase):
    def test_offsets(self):
        noon_utc = 1_700_000_000 - (1_700_000_000 % 86400) + 12 * 3600  # some day at 12:00 UTC
        base = engine.local_date(noon_utc, 0)
        self.assertEqual(engine.local_date(noon_utc, 11), base)
        self.assertEqual((engine.local_date(noon_utc, 12) - base).days, 1)
        self.assertEqual((base - engine.local_date(noon_utc, -13)).days, 1)
        self.assertEqual(engine.local_date(noon_utc, -12), base)

    def test_chicago_in_november_is_behind_utc(self):
        # 2026-11-08 03:00 UTC is still the 7th at 21:00 in Chicago (UTC-6)
        moment = datetime(2026, 11, 8, 3, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(engine.local_date(moment, 0), date(2026, 11, 8))
        self.assertEqual(engine.local_date(moment, -6), date(2026, 11, 7))


class NextBirthdayTests(unittest.TestCase):
    def test_later_this_year_and_next_year(self):
        today = date(2026, 6, 1)
        self.assertEqual(engine.next_birthday(8, 15, today), date(2026, 8, 15))
        self.assertEqual(engine.next_birthday(3, 2, today), date(2027, 3, 2))

    def test_today_counts(self):
        self.assertEqual(engine.days_until(6, 1, date(2026, 6, 1)), 0)
        self.assertEqual(engine.days_until(6, 2, date(2026, 6, 1)), 1)

    def test_the_day_after_it_wraps_to_next_year(self):
        self.assertEqual(engine.days_until(5, 31, date(2026, 6, 1)), 364)

    def test_leap_day(self):
        self.assertEqual(engine.next_birthday(2, 29, date(2026, 1, 10)), date(2026, 2, 28))
        self.assertEqual(engine.next_birthday(2, 29, date(2027, 3, 1)), date(2028, 2, 29))
        self.assertEqual(engine.next_birthday(2, 29, date(2028, 2, 29)), date(2028, 2, 29))


class UpcomingTests(unittest.TestCase):
    def test_sorted_and_limited(self):
        entries = [(1, 6, 20), (2, 6, 2), (3, 12, 25), (4, 6, 1), (5, 2, 30)]
        found = engine.upcoming(entries, date(2026, 6, 1), within_days=30)
        self.assertEqual([(days, user) for days, user, _, _ in found], [(0, 4), (1, 2), (19, 1)])

    def test_nobody_is_fine(self):
        self.assertEqual(engine.upcoming([], date(2026, 6, 1)), [])


class TextTests(unittest.TestCase):
    def test_describe(self):
        self.assertEqual(engine.describe(3, 5), "March 5")
        self.assertEqual(engine.describe(12, 25), "December 25")

    def test_offsets(self):
        self.assertEqual(engine.clamp_offset(-30), -12)
        self.assertEqual(engine.clamp_offset(30), 14)
        self.assertEqual(engine.clamp_offset(3), 3)
        self.assertEqual(engine.offset_text(0), "UTC")
        self.assertEqual(engine.offset_text(-6), "UTC-6")
        self.assertEqual(engine.offset_text(5), "UTC+5")


if __name__ == "__main__":
    unittest.main()
