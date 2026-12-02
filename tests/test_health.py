"""Staying online: the "still alive" messages to systemd, the offline counter, the history file and the watchdog cog."""

import asyncio
import os
import socket
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

from modbot import health
from modbot.cogs import watchdog as watchdog_cog
from modbot.config import EXIT_SETUP_PROBLEM, EXIT_STUCK_OFFLINE, _offline_minutes


class Listener:
    """A pretend systemd: a real unix socket that collects what the bot sends it."""

    def __init__(self, abstract=False):
        self.directory = tempfile.TemporaryDirectory()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        if abstract:
            name = "\0modbot-test-" + os.path.basename(self.directory.name)
            self.sock.bind(name)
            self.address = "@" + name[1:]
        else:
            self.address = os.path.join(self.directory.name, "notify")
            self.sock.bind(self.address)
        self.sock.settimeout(1)

    def received(self):
        messages = []
        self.sock.setblocking(False)
        try:
            while True:
                messages.append(self.sock.recv(4096).decode())
        except (BlockingIOError, socket.timeout):
            pass
        return messages

    def close(self):
        self.sock.close()
        self.directory.cleanup()


class SettingsTests(unittest.TestCase):
    def test_the_exit_codes_are_different_and_the_stuck_one_is_a_restart_code(self):
        self.assertEqual(EXIT_STUCK_OFFLINE, 75)
        self.assertNotEqual(EXIT_STUCK_OFFLINE, EXIT_SETUP_PROBLEM)  # the service must restart after the first, never after the second

    def test_the_offline_limit_is_kept_in_range_and_zero_means_never(self):
        self.assertEqual([health.clamp_offline_minutes(v) for v in (None, 0, -5, 1, 5, 15, 240, 9999)], [15, 0, 0, 5, 5, 15, 240, 240])
        self.assertEqual([_offline_minutes(v) for v in (0, -1, 3, 15, 1000)], [0, 0, 5, 15, 240])


class SystemdTests(unittest.TestCase):
    def test_a_message_reaches_a_socket_in_a_file(self):
        listener = Listener()
        try:
            self.assertTrue(health.notify_systemd("WATCHDOG=1\nSTATUS=fine", {"NOTIFY_SOCKET": listener.address}))
            self.assertEqual(listener.received(), ["WATCHDOG=1\nSTATUS=fine"])
        finally:
            listener.close()

    @unittest.skipUnless(sys.platform.startswith("linux"), "abstract sockets are a Linux thing")
    def test_a_message_reaches_a_socket_with_an_at_sign_name(self):
        listener = Listener(abstract=True)
        try:
            self.assertTrue(listener.address.startswith("@"))
            self.assertTrue(health.notify_systemd("READY=1", {"NOTIFY_SOCKET": listener.address}))
            self.assertEqual(listener.received(), ["READY=1"])
        finally:
            listener.close()

    def test_without_systemd_nothing_happens_and_nothing_fails(self):
        self.assertFalse(health.notify_systemd("READY=1", {}))
        self.assertFalse(health.notify_systemd("READY=1", {"NOTIFY_SOCKET": ""}))
        self.assertFalse(health.notify_systemd("READY=1", {"NOTIFY_SOCKET": "relative/path"}))
        self.assertFalse(health.notify_systemd("READY=1", {"NOTIFY_SOCKET": "/nonexistent/folder/notify"}))

    def test_it_knows_when_it_runs_under_the_service(self):
        self.assertFalse(health.under_systemd({}))
        self.assertTrue(health.under_systemd({"NOTIFY_SOCKET": "/run/systemd/notify"}))
        self.assertTrue(health.under_systemd({"INVOCATION_ID": "abc"}))

    def test_the_watchdog_limit_is_read_in_seconds_and_needs_the_socket(self):
        self.assertEqual(health.watchdog_limit({"WATCHDOG_USEC": "90000000", "NOTIFY_SOCKET": "/x"}), 90.0)
        self.assertIsNone(health.watchdog_limit({"WATCHDOG_USEC": "90000000"}))  # no socket: nobody to tell
        self.assertIsNone(health.watchdog_limit({"WATCHDOG_USEC": "0", "NOTIFY_SOCKET": "/x"}))
        self.assertIsNone(health.watchdog_limit({"WATCHDOG_USEC": "soon", "NOTIFY_SOCKET": "/x"}))
        self.assertIsNone(health.watchdog_limit({"NOTIFY_SOCKET": "/x"}))

    def test_it_reports_in_well_before_the_limit_runs_out(self):
        self.assertEqual(health.tick_seconds(None), health.TICK_SECONDS)
        self.assertEqual(health.tick_seconds(90), 15.0)
        self.assertEqual(health.tick_seconds(30), 10.0)
        self.assertEqual(health.tick_seconds(3), 2.0)
        for limit in (6, 10, 30, 90, 600):
            self.assertGreaterEqual(limit / health.tick_seconds(limit), 3, limit)


class OfflineTrackerTests(unittest.TestCase):
    def test_connected_means_a_number_for_the_ping_and_a_ready_bot(self):
        self.assertTrue(health.looks_connected(True, False, 0.05))
        self.assertFalse(health.looks_connected(False, False, 0.05))
        self.assertFalse(health.looks_connected(True, True, 0.05))
        self.assertFalse(health.looks_connected(True, False, float("nan")))
        self.assertFalse(health.looks_connected(True, False, float("inf")))
        self.assertFalse(health.looks_connected(True, False, None))

    def test_it_counts_from_the_start_and_restarts_only_at_the_limit(self):
        tracker = health.OfflineTracker(900, now=1000)
        self.assertEqual(tracker.offline_for(1300), 300)
        self.assertFalse(tracker.should_restart(1899))
        self.assertTrue(tracker.should_restart(1900))

    def test_getting_the_connection_back_starts_the_count_again(self):
        tracker = health.OfflineTracker(900, now=0)
        tracker.update(False, 100)
        tracker.update(True, 500)
        self.assertEqual(tracker.offline_for(5000), 0)
        self.assertFalse(tracker.should_restart(5000))
        tracker.update(False, 5000)  # lost again: the count begins here, not at the start
        self.assertEqual(tracker.offline_for(5600), 600)
        self.assertFalse(tracker.should_restart(5600))
        self.assertTrue(tracker.should_restart(5900))

    def test_a_limit_of_zero_never_restarts(self):
        tracker = health.OfflineTracker(0, now=0)
        self.assertFalse(tracker.should_restart(10**9))

    def test_staying_offline_does_not_move_the_start_of_the_count(self):
        tracker = health.OfflineTracker(900, now=0)
        for moment in (10, 200, 400):
            tracker.update(False, moment)
        self.assertEqual(tracker.offline_for(400), 400)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "data" / "health.json"

    def test_the_file_sits_next_to_the_database(self):
        self.assertEqual(health.state_path("data/modbot.db"), (Path("data") / "health.json").resolve())
        self.assertIsNone(health.state_path(":memory:"))
        self.assertIsNone(health.state_path(""))

    def test_the_first_start_has_no_before(self):
        self.assertIsNone(health.begin_run(self.path, 100, "boot-a"))
        self.assertEqual(len(health.read_runs(self.path)), 1)
        self.assertEqual(health.describe_previous(None, 200), "")

    def test_a_proper_stop_is_told_apart_from_one_that_never_said_anything(self):
        health.begin_run(self.path, 100, "boot-a")
        health.end_run(self.path, 160, "stop")
        previous = health.begin_run(self.path, 200, "boot-a")
        self.assertTrue(previous.clean)
        self.assertEqual(previous.reason, "stop")
        self.assertIn("stopped properly", health.describe_previous(previous, 200))

        previous = health.begin_run(self.path, 300, "boot-a")  # the run started at 200 never ended
        self.assertFalse(previous.clean)
        self.assertEqual(previous.last_seen, 200)

    def test_a_restart_the_watchdog_did_on_purpose_says_so(self):
        health.begin_run(self.path, 100, "boot-a")
        health.end_run(self.path, 160, "stuck")
        previous = health.begin_run(self.path, 200, "boot-a")
        self.assertTrue(previous.clean)
        self.assertIn("cut off from Discord", health.describe_previous(previous, 200))

    def test_a_power_cut_and_a_crash_are_told_apart_by_the_computer_start_number(self):
        health.begin_run(self.path, 1000, "boot-a")
        health.touch_run(self.path, 1500)
        power_cut = health.begin_run(self.path, 9000, "boot-b")
        self.assertFalse(power_cut.clean)
        self.assertIs(power_cut.same_boot, False)
        self.assertEqual(power_cut.last_seen, 1500)
        text = health.describe_previous(power_cut, 9000)
        self.assertIn("whole computer", text)
        self.assertIn("last seen alive", text)
        self.assertIn("h ago", text)  # 7500 s ago is about two hours

        crash = health.begin_run(self.path, 9100, "boot-b")
        self.assertIs(crash.same_boot, True)
        self.assertIn("computer kept running", health.describe_previous(crash, 9100))

        unknown = health.begin_run(self.path, 9200, None)
        self.assertIsNone(unknown.same_boot)
        self.assertIn("power cut, a crash or being killed", health.describe_previous(unknown, 9200))

    def test_stopping_twice_keeps_the_first_reason(self):
        health.begin_run(self.path, 100, None)
        health.end_run(self.path, 150, "stuck")
        health.end_run(self.path, 151, "stop")  # the second close() of the same run
        run = health.read_runs(self.path)[-1]
        self.assertEqual((run["reason"], run["end"]), ("stuck", 150))

    def test_it_remembers_only_the_latest_starts(self):
        for number in range(health.KEEP_RUNS + 10):
            health.begin_run(self.path, number, None)
        runs = health.read_runs(self.path)
        self.assertEqual(len(runs), health.KEEP_RUNS)
        self.assertEqual(runs[-1]["start"], health.KEEP_RUNS + 9)

    def test_a_damaged_file_is_ignored_not_fatal(self):
        self.path.parent.mkdir(parents=True)
        for junk in ("", "{not json", "[]", '{"runs": "x"}', '{"runs": [1, "a", {"start": "x"}]}'):
            self.path.write_text(junk)
            self.assertEqual(health.read_runs(self.path), [])
            self.assertIsNone(health.begin_run(self.path, 5, None))
        self.assertEqual(len(health.read_runs(self.path)), 1)

    def test_without_a_file_everything_is_a_quiet_no_op(self):
        self.assertIsNone(health.begin_run(None, 1, "x"))
        health.touch_run(None, 2)
        health.end_run(None, 3, "stop")
        self.assertEqual(health.read_runs(None), [])

    def test_a_folder_that_cannot_be_written_does_not_stop_anything(self):
        blocked = Path(self.directory.name) / "afile"
        blocked.write_text("x")
        path = blocked / "inside" / "health.json"  # "afile" is a file, so nothing can be made below it
        self.assertIsNone(health.begin_run(path, 1, None))
        health.touch_run(path, 2)
        health.end_run(path, 3, "stop")

    def test_no_half_written_file_is_left_behind(self):
        health.begin_run(self.path, 1, None)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["health.json"])

    def test_the_boot_number_is_read_from_the_file_the_computer_has(self):
        with tempfile.NamedTemporaryFile("w", suffix=".id") as handle:
            handle.write("abc-123\n")
            handle.flush()
            self.assertEqual(health.current_boot_id(handle.name), "abc-123")
        self.assertIsNone(health.current_boot_id("/nonexistent/boot_id"))


class SummaryTests(unittest.TestCase):
    def runs(self, now):
        return [
            {"start": now - 5 * 86400, "end": None},               # too old to count
            {"start": now - 20000, "end": None},                    # ended without closing
            {"start": now - 15000, "end": now - 14000, "reason": "stuck"},
            {"start": now - 10000, "end": now - 9000, "reason": "stop"},
            {"start": now - 100, "end": None},                      # running now
        ]

    def test_only_the_last_day_counts_and_the_running_one_is_not_judged_yet(self):
        self.assertEqual(health.recent_counts(self.runs(10**6), 10**6), (4, 1, 1))
        self.assertEqual(health.recent_counts([], 5), (0, 0, 0))

    def test_the_status_text_tells_the_service_story(self):
        now = 10**6
        text = health.watchdog_summary(90, 15, True, 0, self.runs(now), now, "The run before was stopped properly.")
        self.assertIn("✅ systemd restarts the bot if it freezes for 90 s", text)
        self.assertIn("Restarts itself after 15 min without Discord", text)
        self.assertIn("**4** starts", text)
        self.assertIn("**1** ended without closing", text)
        self.assertIn("**1** self-restart", text)
        self.assertIn("The run before was stopped properly.", text)

    def test_it_says_so_when_nothing_is_watching(self):
        text = health.watchdog_summary(None, 15, False, 0, [], 5)
        self.assertIn("nothing restarts the bot", text)
        self.assertIn("only works when the service runs the bot", text)

    def test_an_old_service_file_is_pointed_out(self):
        self.assertIn("run ./install-pi.sh again", health.watchdog_summary(None, 15, True, 0, [], 5))

    def test_it_shows_how_long_it_has_been_offline_and_the_off_setting(self):
        self.assertIn("offline for 7 min", health.watchdog_summary(90, 15, True, 420, [], 5))
        self.assertNotIn("offline for", health.watchdog_summary(90, 15, True, 20, [], 5))
        self.assertIn("off", health.watchdog_summary(90, 0, True, 0, [], 5))


def fake_bot(directory, minutes=15, ready=True, latency=0.05):
    closed = []

    async def close():
        closed.append(True)

    return SimpleNamespace(
        config=SimpleNamespace(database_path=str(Path(directory) / "modbot.db"), offline_restart_minutes=minutes),
        is_ready=lambda: ready, is_closed=lambda: False, latency=latency, guilds=[1, 2],
        close=close, closed=closed, exit_code=0, stop_reason="stop", stop_task=None,
    )


class WatchdogCogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.listener = Listener()
        self.addCleanup(self.listener.close)
        patcher = unittest.mock.patch.dict(os.environ, {"NOTIFY_SOCKET": self.listener.address, "WATCHDOG_USEC": "90000000"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, **kwargs):
        return watchdog_cog.Watchdog(fake_bot(self.directory.name, **kwargs))

    async def test_a_healthy_bot_reports_in_every_round(self):
        cog = self.make()
        self.assertEqual(await cog.check(mono=100, wall=1000), "ok")
        self.assertEqual(await cog.check(mono=115, wall=1015), "ok")
        messages = self.listener.received()
        self.assertEqual(len(messages), 2)
        self.assertTrue(all(m.startswith("WATCHDOG=1\nSTATUS=Connected to Discord") for m in messages), messages)

    async def test_a_bot_without_discord_keeps_reporting_until_the_limit_then_restarts(self):
        with unittest.mock.patch("modbot.cogs.watchdog.os._exit"):
            cog = self.make(ready=False, latency=float("nan"))
            start = cog.tracker.since = 1000.0  # (a plain number: adding 900 to a long decimal can come out a hair short)
            self.assertEqual(await cog.check(mono=start + 60), "offline")
            self.assertEqual(await cog.check(mono=start + 899), "offline")
            self.assertIn("restarts at 900 s", self.listener.received()[-1])
            self.assertFalse(cog.restart_requested)
            self.assertEqual(await cog.check(mono=start + 900), "restarting")
            self.assertTrue(cog.restart_requested)
            cog._hard_stop.cancel()
            await asyncio.sleep(0)  # lets the close task run
            await cog.bot.stop_task
            self.assertEqual(cog.bot.closed, [True])
            self.assertEqual(cog.bot.exit_code, EXIT_STUCK_OFFLINE)
            self.assertEqual(cog.bot.stop_reason, "stuck")
            self.listener.received()
            # After asking to restart, no more "still alive" messages: if closing hangs, systemd ends the bot as well.
            self.assertEqual(await cog.check(mono=start + 930), "restarting")
            self.assertEqual(self.listener.received(), [])

    async def test_getting_discord_back_in_time_means_no_restart(self):
        cog = self.make(ready=False, latency=float("nan"))
        start = cog.tracker.since = 1000.0
        await cog.check(mono=start + 600)
        cog.bot.is_ready = lambda: True
        cog.bot.latency = 0.04
        self.assertEqual(await cog.check(mono=start + 700), "ok")
        self.assertEqual(await cog.check(mono=start + 5000), "ok")
        self.assertFalse(cog.restart_requested)

    async def test_by_hand_without_the_service_it_never_ends_itself(self):
        # Nobody would start it again, so staying and waiting for discord.py to reconnect is the better choice.
        with unittest.mock.patch.dict(os.environ, {}, clear=True):
            cog = self.make(ready=False, latency=float("nan"))
            self.assertFalse(cog.supervised)
            self.assertEqual(await cog.check(mono=cog.tracker.since + 10**6), "offline")
            self.assertFalse(cog.restart_requested)
            self.assertEqual(self.listener.received(), [])  # and there is nobody to report to

    async def test_zero_minutes_switches_the_self_restart_off(self):
        cog = self.make(minutes=0, ready=False, latency=float("nan"))
        self.assertEqual(await cog.check(mono=cog.tracker.since + 10**6), "offline")
        self.assertFalse(cog.restart_requested)

    async def test_starting_says_ready_and_writes_the_start_down(self):
        cog = self.make()
        try:
            await cog.cog_load()
            messages = self.listener.received()
            self.assertEqual(messages[0], "READY=1\nSTATUS=Starting up")
            self.assertEqual(len(health.read_runs(cog.path)), 1)
        finally:
            await cog.cog_unload()

    async def test_the_next_start_tells_what_happened_to_the_one_before(self):
        first = self.make()
        try:
            await first.cog_load()
        finally:
            await first.cog_unload()
        second = self.make()
        try:
            with self.assertLogs("modbot.cogs.watchdog", level="WARNING") as logs:
                await second.cog_load()
            self.assertIn("ended without closing", "\n".join(logs.output))
            self.assertIn("ended without closing", second.summary())
        finally:
            await second.cog_unload()

    async def test_last_seen_alive_is_written_now_and_then_not_every_round(self):
        cog = self.make()
        health.begin_run(cog.path, 1000, None)
        await cog.check(mono=1, wall=2000)
        self.assertEqual(health.read_runs(cog.path)[-1]["last"], 2000)
        await cog.check(mono=16, wall=2015)
        self.assertEqual(health.read_runs(cog.path)[-1]["last"], 2000)
        await cog.check(mono=400, wall=2000 + health.TOUCH_SECONDS)
        self.assertEqual(health.read_runs(cog.path)[-1]["last"], 2000 + health.TOUCH_SECONDS)

    async def test_the_summary_works_with_nothing_written_yet(self):
        self.assertIn("systemd restarts the bot", self.make().summary())

    async def test_a_failing_check_never_stops_the_loop(self):
        cog = self.make()
        with unittest.mock.patch.object(cog, "check", side_effect=RuntimeError("boom")):
            with self.assertLogs("modbot.cogs.watchdog", level="ERROR"):
                await cog.tick.coro(cog)


class StoppingTests(unittest.TestCase):
    def test_the_program_ends_with_the_code_the_bot_asked_for(self):
        from modbot import bot as bot_module

        async def pretend_run(config):
            return EXIT_STUCK_OFFLINE

        with unittest.mock.patch.object(bot_module, "_run", pretend_run), \
                unittest.mock.patch.object(bot_module.Config, "from_env", return_value=SimpleNamespace(log_level="INFO", token="")), \
                unittest.mock.patch.object(bot_module.asyncio, "run", _drive), \
                unittest.mock.patch.object(bot_module.logging, "basicConfig"), \
                unittest.mock.patch.object(bot_module.faulthandler, "enable"):
            with self.assertRaises(SystemExit) as raised:
                bot_module.run()
        self.assertEqual(raised.exception.code, EXIT_STUCK_OFFLINE)


def _drive(coro):
    """Runs a coroutine that finishes without waiting for anything (the pretend _run above) and returns its result."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError("it waited")


if __name__ == "__main__":
    unittest.main()
