import unittest

from modbot import gate_engine as g


class NeedsGrantTests(unittest.TestCase):
    def grant(self, **overrides):
        values = dict(has_role=False, is_bot=False, joined_at=100.0, started_at=200.0)
        values.update(overrides)
        return g.needs_grant(**values)

    def test_members_who_were_already_here_get_the_role(self):
        self.assertTrue(self.grant(joined_at=100.0, started_at=200.0))
        self.assertTrue(self.grant(joined_at=200.0, started_at=200.0))  # joined in the very same second

    def test_people_who_joined_after_the_gate_started_must_verify(self):
        self.assertFalse(self.grant(joined_at=201.0, started_at=200.0))

    def test_bots_are_always_let_through_even_if_they_joined_later(self):
        self.assertTrue(self.grant(is_bot=True, joined_at=999.0, started_at=200.0))

    def test_nobody_is_handed_the_role_twice(self):
        self.assertFalse(self.grant(has_role=True))
        self.assertFalse(self.grant(has_role=True, is_bot=True))

    def test_an_unknown_join_date_errs_on_the_side_of_letting_them_in(self):
        self.assertTrue(self.grant(joined_at=None))


class BatchTests(unittest.TestCase):
    def test_takes_the_first_few_in_order(self):
        self.assertEqual(g.pick_batch([1, 2, 3, 4, 5], set(), 3), [1, 2, 3])

    def test_skips_the_ones_that_already_failed_and_keeps_going(self):
        self.assertEqual(g.pick_batch([1, 2, 3, 4, 5], {2, 3}, 3), [1, 4, 5])

    def test_returns_less_when_there_are_not_enough(self):
        self.assertEqual(g.pick_batch([1, 2], set(), 40), [1, 2])
        self.assertEqual(g.pick_batch([], set(), 40), [])
        self.assertEqual(g.pick_batch([1, 2], {1, 2}, 40), [])

    def test_default_size_is_the_documented_one(self):
        self.assertEqual(len(g.pick_batch(list(range(1000)), set())), g.BATCH_SIZE)


class GiveUpTests(unittest.TestCase):
    def test_gives_up_only_when_there_are_several_failures_and_no_success(self):
        self.assertFalse(g.should_give_up(0, g.GIVE_UP_AFTER - 1))
        self.assertTrue(g.should_give_up(0, g.GIVE_UP_AFTER))
        self.assertFalse(g.should_give_up(1, 500))  # one success proves it works; the rest are individual problems


class RememberTests(unittest.TestCase):
    def test_first_snapshot_wins(self):
        first = g.remember_original(None, {"view_channel": None})
        self.assertEqual(first, {"view_channel": None})
        again = g.remember_original(first, {"view_channel": True})  # the gate's own change must not be recorded
        self.assertEqual(again, {"view_channel": None})

    def test_returns_a_copy(self):
        saved = {"a": True}
        copy = g.remember_original(saved, {})
        copy["a"] = False
        self.assertTrue(saved["a"])


class RestoreTests(unittest.TestCase):
    def test_puts_back_what_the_gate_changed(self):
        saved, applied = {"view_channel": None, "read_message_history": False}, {"view_channel": True, "read_message_history": True}
        current = {"view_channel": True, "read_message_history": True}
        self.assertEqual(g.restore_values(saved, applied, current), saved)

    def test_leaves_alone_what_somebody_changed_afterwards(self):
        saved = {"send_messages": None, "view_channel": None}
        applied = {"send_messages": False, "view_channel": True}
        current = {"send_messages": True, "view_channel": True}  # an admin allowed sending since
        self.assertEqual(g.restore_values(saved, applied, current), {"view_channel": None})

    def test_nothing_to_do_when_everything_was_changed_by_hand(self):
        self.assertEqual(g.restore_values({"a": True}, {"a": False}, {"a": None}), {})

    def test_applied_for_only_covers_the_saved_permissions(self):
        self.assertEqual(g.applied_for({"view_channel": None}, g.VERIFY_CHANNEL), {"view_channel": True})
        self.assertEqual(g.applied_for({}, g.VERIFY_CHANNEL), {})


class StateTests(unittest.TestCase):
    def test_gate_active(self):
        self.assertTrue(g.gate_active({"state": "granting"}))
        self.assertTrue(g.gate_active({"state": "on"}))
        self.assertFalse(g.gate_active({"state": "off"}))
        self.assertFalse(g.gate_active(None))
        self.assertFalse(g.gate_active({}))

    def test_the_verify_channel_is_read_only_but_a_kept_channel_is_not(self):
        self.assertIs(g.VERIFY_CHANNEL["send_messages"], False)
        self.assertNotIn("send_messages", g.KEEP_VISIBLE)
        self.assertIs(g.KEEP_VISIBLE["view_channel"], True)


class EtaTests(unittest.TestCase):
    def test_wording(self):
        self.assertEqual(g.eta_text(0), "under a minute")
        self.assertEqual(g.eta_text(59), "under a minute")
        self.assertEqual(g.eta_text(60), "about 1 minute")
        self.assertEqual(g.eta_text(600), "about 10 minutes")
        self.assertEqual(g.eta_text(7200), "about 2 hours")
        self.assertEqual(g.eta_text(10, seconds_each=30), "about 5 minutes")


if __name__ == "__main__":
    unittest.main()
