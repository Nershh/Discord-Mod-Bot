import os
import tempfile
import unittest
from datetime import datetime

from modbot import ops_engine as e


def write(folder, name, content, mode="w"):
    path = os.path.join(folder, name)
    with open(path, mode) as handle:
        handle.write(content)
    return path


class TextTests(unittest.TestCase):
    def test_uptime(self):
        self.assertEqual(e.format_uptime(0), "0 s")
        self.assertEqual(e.format_uptime(45), "45 s")
        self.assertEqual(e.format_uptime(125), "2 min")
        self.assertEqual(e.format_uptime(3 * 3600 + 7 * 60), "3 h 7 min")
        self.assertEqual(e.format_uptime(2 * 86400 + 5 * 3600 + 30 * 60), "2 d 5 h 30 min")
        self.assertEqual(e.format_uptime(-5), "0 s")

    def test_sizes(self):
        self.assertEqual(e.human_bytes(0), "0 B")
        self.assertEqual(e.human_bytes(1023), "1023 B")
        self.assertEqual(e.human_bytes(1024), "1.0 KB")
        self.assertEqual(e.human_bytes(5 * 1024 ** 2), "5.0 MB")
        self.assertEqual(e.human_bytes(3.5 * 1024 ** 3), "3.5 GB")
        self.assertEqual(e.human_bytes(2 * 1024 ** 5), "2048.0 TB")

    def test_ago(self):
        self.assertEqual(e.ago(5), "just now")
        self.assertEqual(e.ago(600), "10 min ago")
        self.assertEqual(e.ago(7200), "2 h ago")
        self.assertEqual(e.ago(3 * 86400), "3 d ago")

    def test_bar(self):
        self.assertEqual(e.bar(0), "▱" * 10)
        self.assertEqual(e.bar(1), "▰" * 10)
        self.assertEqual(e.bar(0.5), "▰" * 5 + "▱" * 5)
        self.assertEqual(e.bar(7), "▰" * 10)  # never overflows
        self.assertEqual(e.bar(-1), "▱" * 10)


class ComputerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_temperature_in_thousandths_of_a_degree(self):
        self.assertEqual(e.cpu_temperature(write(self.dir, "t", "54321\n")), 54.321)
        self.assertEqual(e.cpu_temperature(write(self.dir, "t2", "48")), 48.0)

    def test_temperature_that_cannot_be_read(self):
        self.assertIsNone(e.cpu_temperature(os.path.join(self.dir, "missing")))
        self.assertIsNone(e.cpu_temperature(write(self.dir, "t", "hot")))
        self.assertIsNone(e.cpu_temperature(write(self.dir, "t3", "900000")))  # nonsense

    def test_temperature_colours(self):
        self.assertEqual([e.temperature_mark(x) for x in (30, 59.9, 60, 74.9, 75, 90)], ["🟢", "🟢", "🟡", "🟡", "🔴", "🔴"])

    def test_system_memory_leaves_out_what_can_be_given_back(self):
        text = "MemTotal:        8000000 kB\nMemFree:          500000 kB\nMemAvailable:    6000000 kB\n"
        self.assertEqual(e.system_memory(write(self.dir, "m", text)), (2_000_000 * 1024, 8_000_000 * 1024))

    def test_system_memory_that_cannot_be_read(self):
        self.assertIsNone(e.system_memory(os.path.join(self.dir, "missing")))
        self.assertIsNone(e.system_memory(write(self.dir, "m", "nothing useful")))
        self.assertIsNone(e.system_memory(write(self.dir, "m2", "MemTotal: 100 kB\n")))  # no MemAvailable

    def test_the_bots_own_memory(self):
        text = "Name:\tpython\nVmPeak:\t  900000 kB\nVmRSS:\t  123456 kB\n"
        self.assertEqual(e.process_memory(write(self.dir, "s", text)), 123456 * 1024)
        self.assertIsNone(e.process_memory(os.path.join(self.dir, "missing")))

    def test_the_computers_name(self):
        self.assertEqual(e.computer_model(write(self.dir, "model", b"Raspberry Pi 5 Model B Rev 1.0\x00", "wb")),
                         "Raspberry Pi 5 Model B Rev 1.0")
        self.assertIsNone(e.computer_model(os.path.join(self.dir, "missing")))

    def test_disk_space_of_a_real_folder_and_a_missing_one(self):
        free, total = e.disk_space(self.dir)
        self.assertTrue(0 < free <= total)
        self.assertIsNone(e.disk_space(os.path.join(self.dir, "nope", "nothing")))

    def test_power_trouble_is_read_from_the_pi_tool_output(self):
        self.assertEqual(e.parse_throttled("throttled=0x0\n"), ([], []))
        now, before = e.parse_throttled("throttled=0x50005")
        self.assertEqual(len(now), 2)
        self.assertIn("under-voltage", now[0])
        self.assertEqual(len(before), 2)
        now, before = e.parse_throttled("throttled=0x10000")
        self.assertEqual(now, [])
        self.assertIn("too weak", before[0])
        self.assertIsNone(e.parse_throttled("command not found"))
        self.assertIsNone(e.parse_throttled(""))


class BackupRuleTests(unittest.TestCase):
    def test_names_sort_by_time_and_read_back(self):
        when = datetime(2026, 11, 8, 4, 5, 6)
        name = e.backup_name(when)
        self.assertEqual(name, "modbot-2026-11-08_040506.db")
        self.assertEqual(e.parse_backup_name(name), when)
        names = [e.backup_name(datetime(2026, 11, 8, 4, 0, 0)), e.backup_name(datetime(2026, 12, 1, 0, 0, 0)),
                 e.backup_name(datetime(2026, 2, 3, 23, 59, 59))]
        self.assertEqual(sorted(names), [names[2], names[0], names[1]])

    def test_only_our_own_names_are_recognised(self):
        for name in ("modbot.db", "modbot-latest.db", "modbot-2026-11-08_0400.db.partial", "notes.db", ".env", "",
                     "modbot-2026-13-45_000000.db", "xmodbot-2026-11-08_040000.db", "modbot-2026-11-08_040000.db.bak"):
            self.assertIsNone(e.parse_backup_name(name), name)
        self.assertIsNotNone(e.parse_backup_name("modbot-2026-11-08_0400.db"))  # the short form is understood too

    def test_old_ones_are_found_and_nothing_else(self):
        names = [e.backup_name(datetime(2026, 11, day, 4, 0, 0)) for day in range(1, 8)]
        extra = ["keepme.txt", ".env", "modbot.db"]
        self.assertEqual(e.old_backups(extra + names, 3), names[:4])
        self.assertEqual(e.old_backups(names, 7), [])
        self.assertEqual(e.old_backups(names, 100), [])
        self.assertEqual(e.old_backups(extra, 3), [])

    def test_there_is_always_at_least_one_kept(self):
        names = [e.backup_name(datetime(2026, 11, day, 4, 0, 0)) for day in range(1, 4)]
        self.assertEqual(e.old_backups(names, 0), names[:2])
        self.assertEqual(e.old_backups(names, -5), names[:2])

    def test_limits(self):
        self.assertEqual([e.clamp_keep(x) for x in (None, 0, 1, 7, 60, 999)], [7, 1, 1, 7, 60, 60])
        self.assertEqual([e.clamp_hour(x) for x in (None, -3, 0, 4, 23, 30)], [4, 0, 0, 4, 23, 23])

    def test_when_a_backup_is_due(self):
        night = datetime(2026, 11, 8, 4, 0, 1)
        cases = [
            # (now, newest backup, due?)
            (datetime(2026, 11, 8, 3, 59), None, True),                          # never had one
            (datetime(2026, 11, 8, 3, 59), datetime(2026, 11, 7, 4, 0, 1), False),  # yesterday's is current until 04:00
            (datetime(2026, 11, 8, 4, 0, 0), datetime(2026, 11, 7, 4, 0, 1), True),
            (datetime(2026, 11, 8, 18, 0), night, False),
            (datetime(2026, 11, 9, 4, 0, 2), night, True),
            (datetime(2026, 11, 8, 18, 0), datetime(2026, 11, 6, 4, 0, 1), True),    # the computer was off
            (datetime(2026, 11, 8, 3, 0), datetime(2026, 11, 6, 4, 0, 1), True),     # missed yesterday's night
        ]
        for now, newest, expected in cases:
            self.assertEqual(e.backup_due(now, 4, newest), expected, (now, newest))

    def test_midnight_hour(self):
        self.assertFalse(e.backup_due(datetime(2026, 11, 8, 23, 0), 0, datetime(2026, 11, 8, 0, 0, 5)))
        self.assertTrue(e.backup_due(datetime(2026, 11, 9, 0, 0, 1), 0, datetime(2026, 11, 8, 0, 0, 5)))

    def test_free_space_needed(self):
        mb = 1024 * 1024
        self.assertTrue(e.enough_space(100 * mb, 10 * mb))
        self.assertFalse(e.enough_space(20 * mb, 10 * mb))  # needs twice the size plus a margin
        self.assertFalse(e.enough_space(0, 0))
        self.assertTrue(e.enough_space(6 * mb, 0))


class HeartbeatRuleTests(unittest.TestCase):
    def test_which_addresses_are_acceptable(self):
        for good in ("https://hc-ping.com/abc", "http://192.168.1.5:3001/api/push/xyz?status=up"):
            self.assertIsNone(e.heartbeat_problem(good), good)
        for bad in ("", "ftp://x.com/a", "hc-ping.com/abc", "https://", "file:///etc/passwd", "javascript:alert(1)"):
            self.assertTrue(e.heartbeat_problem(bad), bad)

    def test_the_label_hides_the_secret_part(self):
        label = e.heartbeat_label("https://hc-ping.com/11111111-2222-3333?token=secret")
        self.assertEqual(label, "hc-ping.com")
        self.assertNotIn("secret", label)
        self.assertEqual(e.heartbeat_label("http://user:pass@host.example:8080/x"), "host.example")
        self.assertEqual(e.heartbeat_label("nonsense"), "(invalid address)")

    def test_limits(self):
        self.assertEqual([e.clamp_heartbeat(x) for x in (None, 1, 60, 300, 3600, 99999)], [300, 60, 60, 300, 3600, 3600])


if __name__ == "__main__":
    unittest.main()
