"""Rules for /afk, sticky notes and scheduled announcements."""

import unittest
from datetime import datetime

from modbot import afk_engine as afk
from modbot import post_engine as post


class AfkTests(unittest.TestCase):
    def test_a_reason_is_one_short_line(self):
        self.assertEqual(afk.clean_reason("  at   the\n dentist "), "at the dentist")
        self.assertEqual(len(afk.clean_reason("x" * 500)), afk.MAX_REASON)

    def test_an_empty_reason_gets_a_default(self):
        for blank in (None, "", "   \n "):
            self.assertEqual(afk.clean_reason(blank), afk.DEFAULT_REASON)

    def test_a_reason_cannot_ping_anyone(self):
        cleaned = afk.clean_reason("hey @everyone and @here and <@123> <@&456>")
        self.assertNotIn("@everyone", cleaned)
        self.assertNotIn("@here", cleaned)
        self.assertNotIn("<@", cleaned)

    def test_time_away_is_spoken_in_the_right_unit(self):
        self.assertEqual(afk.away_for(100, 130), "less than a minute")
        self.assertEqual(afk.away_for(0, 60), "1 minute")
        self.assertEqual(afk.away_for(0, 7200), "2 hours")
        self.assertEqual(afk.away_for(0, 3600), "1 hour")
        self.assertEqual(afk.away_for(0, 3 * 86400 + 5), "3 days")
        self.assertEqual(afk.away_for(500, 100), "less than a minute")  # a clock that went backwards

    def test_the_first_seconds_do_not_end_afk(self):
        self.assertFalse(afk.ends_afk(1000, 1000 + afk.GRACE_SECONDS - 1))
        self.assertTrue(afk.ends_afk(1000, 1000 + afk.GRACE_SECONDS))


class StickyTests(unittest.TestCase):
    def test_clean_text_keeps_lines_but_not_padding(self):
        self.assertEqual(post.clean_text("  a  \n\n\n\n b \\n c ", 100), "a\n\n b\n c")

    def test_clean_text_cuts_to_the_limit_and_handles_none(self):
        self.assertEqual(len(post.clean_text("y" * 5000, post.MAX_STICKY_TEXT)), post.MAX_STICKY_TEXT)
        self.assertEqual(post.clean_text(None, 10), "")

    def test_the_sticky_waits_for_a_quiet_moment_but_never_forever(self):
        self.assertEqual(post.sticky_delay(100.0, 100.0), post.QUIET_SECONDS)
        self.assertLess(post.sticky_delay(100.0, 100.0 + post.LONGEST_WAIT - 1), post.QUIET_SECONDS)
        self.assertEqual(post.sticky_delay(100.0, 100.0 + 500), 0.2)  # long overdue: move it now


def when(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M")


def entry(**kw):
    base = {"repeat": "daily", "hour": 18, "minute": 30, "weekday": 0, "monthday": 1, "last_key": ""}
    base.update(kw)
    return base


class ParseTimeTests(unittest.TestCase):
    def test_24_hour_and_12_hour_forms(self):
        cases = {"18:30": (18, 30), "9": (9, 0), "09:05": (9, 5), "9am": (9, 0), "9:30 pm": (21, 30), "12am": (0, 0), "12pm": (12, 0),
                 "12:15 AM": (0, 15), "11p": (23, 0), "0:00": (0, 0), "23:59": (23, 59)}
        for text, expected in cases.items():
            self.assertEqual(post.parse_time(text), expected, text)

    def test_nonsense_is_refused(self):
        for text in (None, "", "soon", "24:00", "7:60", "13pm", "0pm", "-1", "9:5", "9::30", "ten"):
            self.assertIsNone(post.parse_time(text), text)


class DueTests(unittest.TestCase):
    def test_daily_is_due_from_its_time_until_the_grace_runs_out(self):
        p = entry()
        self.assertIsNone(post.due_key(p, when("2026-11-08 18:29")))
        self.assertEqual(post.due_key(p, when("2026-11-08 18:30")), "2026-11-08")
        self.assertEqual(post.due_key(p, when("2026-11-08 20:30")), "2026-11-08")
        self.assertIsNone(post.due_key(p, when("2026-11-08 20:31")), "too late (the bot was off): wait for tomorrow")

    def test_it_only_goes_out_once_a_day(self):
        self.assertIsNone(post.due_key(entry(last_key="2026-11-08"), when("2026-11-08 19:00")))
        self.assertEqual(post.due_key(entry(last_key="2026-11-07"), when("2026-11-08 19:00")), "2026-11-08")

    def test_weekly_runs_on_its_weekday_only(self):
        p = entry(repeat="weekly", weekday=6)  # Sunday; 2026-11-08 is a Sunday
        self.assertIsNotNone(post.due_key(p, when("2026-11-08 18:30")))
        self.assertIsNone(post.due_key(p, when("2026-11-09 18:30")))

    def test_monthly_runs_on_its_day_and_the_31st_means_the_last_day(self):
        p = entry(repeat="monthly", monthday=15)
        self.assertIsNotNone(post.due_key(p, when("2026-11-15 18:30")))
        self.assertIsNone(post.due_key(p, when("2026-11-14 18:30")))
        last = entry(repeat="monthly", monthday=31)
        self.assertIsNotNone(post.due_key(last, when("2026-11-30 18:30")))
        self.assertIsNone(post.due_key(last, when("2026-11-29 18:30")))
        self.assertIsNotNone(post.due_key(last, when("2026-12-31 18:30")))
        self.assertIsNotNone(post.due_key(last, when("2028-02-29 18:30")))  # a leap year

    def test_an_unknown_repeat_never_runs(self):
        self.assertIsNone(post.due_key(entry(repeat="hourly"), when("2026-11-08 18:30")))
        self.assertIsNone(post.next_run(entry(repeat="hourly"), when("2026-11-08 18:30")))


class NextRunTests(unittest.TestCase):
    def test_daily_next_is_today_if_still_ahead_else_tomorrow(self):
        self.assertEqual(post.next_run(entry(), when("2026-11-08 10:00")), when("2026-11-08 18:30"))
        self.assertEqual(post.next_run(entry(), when("2026-11-08 19:00")), when("2026-11-09 18:30"))

    def test_weekly_next_finds_the_weekday(self):
        self.assertEqual(post.next_run(entry(repeat="weekly", weekday=2), when("2026-11-08 10:00")), when("2026-11-11 18:30"))  # Wednesday

    def test_monthly_next_rolls_into_the_next_month(self):
        self.assertEqual(post.next_run(entry(repeat="monthly", monthday=5), when("2026-11-08 10:00")), when("2026-12-05 18:30"))

    def test_descriptions_read_naturally(self):
        self.assertEqual(post.describe(entry()), "every day at 18:30")
        self.assertEqual(post.describe(entry(repeat="weekly", weekday=4, hour=9, minute=5)), "every Friday at 09:05")
        self.assertEqual(post.describe(entry(repeat="monthly", monthday=1)), "on the 1st of every month at 18:30")
        self.assertEqual(post.describe(entry(repeat="monthly", monthday=22)), "on the 22nd of every month at 18:30")
        self.assertEqual(post.describe(entry(repeat="monthly", monthday=13)), "on the 13th of every month at 18:30")
        self.assertEqual(post.describe(entry(repeat="monthly", monthday=3)), "on the 3rd of every month at 18:30")


if __name__ == "__main__":
    unittest.main()
