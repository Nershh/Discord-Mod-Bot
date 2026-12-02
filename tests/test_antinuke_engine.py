import unittest

from modbot import antinuke_engine as a


class BurstTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = a.BurstTracker()

    def test_counts_events_inside_the_window(self):
        self.assertEqual(self.tracker.add(1, 10, "ban", now=100, window=60), 1)
        self.assertEqual(self.tracker.add(1, 10, "ban", now=110, window=60), 2)
        self.assertEqual(self.tracker.add(1, 10, "ban", now=120, window=60), 3)

    def test_old_events_drop_out(self):
        self.tracker.add(1, 10, "ban", now=100, window=60)
        self.tracker.add(1, 10, "ban", now=130, window=60)
        self.assertEqual(self.tracker.add(1, 10, "ban", now=161, window=60), 2)  # the one at 100 is 61s old

    def test_an_event_exactly_at_the_edge_still_counts(self):
        self.tracker.add(1, 10, "ban", now=100, window=60)
        self.assertEqual(self.tracker.add(1, 10, "ban", now=160, window=60), 2)

    def test_people_servers_and_kinds_are_separate(self):
        self.tracker.add(1, 10, "ban", now=100, window=60)
        self.assertEqual(self.tracker.add(1, 11, "ban", now=100, window=60), 1)
        self.assertEqual(self.tracker.add(2, 10, "ban", now=100, window=60), 1)
        self.assertEqual(self.tracker.add(1, 10, "kick", now=100, window=60), 1)

    def test_counts_per_person(self):
        self.tracker.add(1, 10, "ban", now=100, window=60)
        self.tracker.add(1, 10, "ban", now=101, window=60)
        self.tracker.add(1, 10, "channel_delete", now=102, window=60)
        self.tracker.add(1, 11, "ban", now=102, window=60)
        self.assertEqual(self.tracker.counts(1, 10, now=103, window=60), {"ban": 2, "channel_delete": 1})
        self.assertEqual(self.tracker.counts(1, 10, now=500, window=60), {})

    def test_targets_are_listed_in_order_without_repeats(self):
        for now, target in ((100, 7), (101, 8), (102, 7), (103, None), (104, 9)):
            self.tracker.add(1, 10, "channel_delete", now=now, window=60, target_id=target)
        self.assertEqual(self.tracker.targets(1, 10, "channel_delete", now=105, window=60), [7, 8, 9])
        self.assertEqual(self.tracker.targets(1, 10, "channel_delete", now=300, window=60), [])
        self.assertEqual(self.tracker.targets(1, 99, "channel_delete", now=105, window=60), [])

    def test_clear_and_purge(self):
        self.tracker.add(1, 10, "ban", now=100, window=60)
        self.tracker.add(1, 10, "kick", now=100, window=60)
        self.tracker.add(1, 11, "ban", now=100, window=60)
        self.tracker.clear(1, 10)
        self.assertEqual(self.tracker.counts(1, 10, now=101, window=60), {})
        self.assertEqual(self.tracker.counts(1, 11, now=101, window=60), {"ban": 1})
        self.tracker.purge(now=1000, window=60)
        self.assertEqual(self.tracker._events, {})


class CooldownTests(unittest.TestCase):
    def test_active_until_the_time_is_up(self):
        cooldowns = a.Cooldowns()
        self.assertFalse(cooldowns.active(1, 10, now=100))
        cooldowns.mark(1, 10, until=160)
        self.assertTrue(cooldowns.active(1, 10, now=100))
        self.assertTrue(cooldowns.active(1, 10, now=159.9))
        self.assertFalse(cooldowns.active(1, 10, now=160))
        self.assertFalse(cooldowns.active(1, 10, now=100), "forgotten once expired")

    def test_other_people_are_not_affected(self):
        cooldowns = a.Cooldowns()
        cooldowns.mark(1, 10, until=160)
        self.assertFalse(cooldowns.active(1, 11, now=100))
        self.assertFalse(cooldowns.active(2, 10, now=100))


class LimitTests(unittest.TestCase):
    def test_reached_means_at_or_over(self):
        self.assertFalse(a.reached(3, 4))
        self.assertTrue(a.reached(4, 4))
        self.assertTrue(a.reached(5, 4))

    def test_every_default_limit_has_wording(self):
        for kind in a.DEFAULT_LIMITS:
            self.assertIn(kind, a.PHRASES)
        self.assertIn("everyone_escalation", a.PHRASES)


class ConfigTests(unittest.TestCase):
    def test_nothing_stored_gives_the_defaults(self):
        config = a.merge_config(None)
        self.assertEqual(config, a.default_config())
        self.assertFalse(config["enabled"])
        self.assertEqual(config["punishment"], "strip")

    def test_defaults_are_not_shared_between_calls(self):
        first = a.merge_config(None)
        first["limits"]["ban"] = 99
        first["trusted"].append(1)
        second = a.merge_config(None)
        self.assertEqual(second["limits"]["ban"], a.DEFAULT_LIMITS["ban"])
        self.assertEqual(second["trusted"], [])

    def test_stored_values_win_but_only_valid_ones(self):
        config = a.merge_config(
            {"enabled": True, "punishment": "ban", "window": 120, "limits": {"ban": 3}, "trusted": [5, 6]}
        )
        self.assertTrue(config["enabled"])
        self.assertEqual((config["punishment"], config["window"], config["trusted"]), ("ban", 120, [5, 6]))
        self.assertEqual(config["limits"]["ban"], 3)
        self.assertEqual(config["limits"]["kick"], a.DEFAULT_LIMITS["kick"])

    def test_garbage_falls_back_and_numbers_are_clamped(self):
        config = a.merge_config(
            {"punishment": "explode", "window": 5, "limits": {"ban": 0, "kick": 10_000, "nonsense": 3, "role_delete": True}, "trusted": ["x", True, 7]}
        )
        self.assertEqual(config["punishment"], "strip")
        self.assertEqual(config["window"], a.MIN_WINDOW)
        self.assertEqual(config["limits"]["ban"], a.MIN_LIMIT)
        self.assertEqual(config["limits"]["kick"], a.MAX_LIMIT)
        self.assertNotIn("nonsense", config["limits"])
        self.assertEqual(config["limits"]["role_delete"], a.DEFAULT_LIMITS["role_delete"])  # a bool is not a number
        self.assertEqual(config["trusted"], [7])
        self.assertEqual(a.merge_config({"window": 10_000})["window"], a.MAX_WINDOW)

    def test_the_default_is_off_until_somebody_turns_it_on(self):
        self.assertFalse(a.merge_config({})["enabled"])
        self.assertFalse(a.merge_config({"enabled": 0})["enabled"])


class WordingTests(unittest.TestCase):
    def test_describe_counts(self):
        self.assertEqual(a.describe_counts({"channel_delete": 4}, 60), "4 channels deleted within 1 min")
        self.assertEqual(
            a.describe_counts({"channel_delete": 1, "ban": 6, "role_delete": 0}, 45),
            "1 channel deleted, 6 members banned within 45s",
        )
        self.assertEqual(a.describe_counts({"nonsense": 2}, 120), " within 2 min")

    def test_dangerous_added(self):
        self.assertEqual(a.dangerous_added([], ["administrator", "manage_roles"]), ["administrator", "manage_roles"])
        self.assertEqual(a.dangerous_added(["administrator"], ["administrator", "manage_roles"]), ["manage_roles"])
        self.assertEqual(a.dangerous_added(["manage_roles"], []), [])
        self.assertEqual(a.dangerous_added([], ["send_messages"]), [], "harmless permissions are not listed")


class RebuildOrderTests(unittest.TestCase):
    def test_categories_come_first_then_old_order(self):
        snaps = [
            {"id": 1, "type": "text", "position": 2},
            {"id": 2, "type": "category", "position": 5},
            {"id": 3, "type": "voice", "position": 0},
            {"id": 4, "type": "category", "position": 1},
        ]
        self.assertEqual([s["id"] for s in a.channel_restore_order(snaps)], [4, 2, 3, 1])

    def test_roles_are_made_highest_first(self):
        snaps = [{"id": 1, "position": 2}, {"id": 2, "position": 9}, {"id": 3, "position": 5}]
        self.assertEqual([s["id"] for s in a.role_restore_order(snaps)], [2, 3, 1])

    def test_missing_positions_do_not_crash(self):
        self.assertEqual(len(a.channel_restore_order([{"id": 1}, {"id": 2, "type": "category"}])), 2)
        self.assertEqual(len(a.role_restore_order([{"id": 1}, {"id": 2}])), 2)


class RemapTests(unittest.TestCase):
    def test_replaces_ids_anywhere_inside_stored_settings(self):
        mapping = {111: 999, 222: 888}
        data = {"channel_id": 111, "roles": [222, 333], "nested": {"keep": {"111": {"view_channel": None}}}, "name": "x"}
        self.assertEqual(
            a.remap_ids(data, mapping),
            {"channel_id": 999, "roles": [888, 333], "nested": {"keep": {"999": {"view_channel": None}}}, "name": "x"},
        )

    def test_leaves_everything_else_alone(self):
        self.assertEqual(a.remap_ids({"a": True, "b": 1, "c": None, "d": "111"}, {1: 2, 111: 5}), {"a": True, "b": 2, "c": None, "d": "111"})

    def test_the_input_is_not_modified(self):
        data = {"x": [1, {"y": 1}]}
        a.remap_ids(data, {1: 9})
        self.assertEqual(data, {"x": [1, {"y": 1}]})

    def test_booleans_are_not_mistaken_for_numbers(self):
        self.assertIs(a.remap_ids(True, {1: 9}), True)


if __name__ == "__main__":
    unittest.main()
