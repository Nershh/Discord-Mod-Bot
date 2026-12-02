"""The Raspberry Pi files: plain text checks that run anywhere (the scripts themselves were run against a pretend Pi)."""

import os
import re
import shutil
import subprocess
import sys
import unittest
import unittest.mock
from pathlib import Path

from modbot import health, music_engine
from modbot.config import EXIT_SETUP_PROBLEM

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ("start-bot.sh", "install-pi.sh")


def text(name):
    return (ROOT / name).read_bytes().decode("utf-8")


class ScriptTests(unittest.TestCase):
    def test_the_files_exist(self):
        for name in (*SCRIPTS, "discord-bot.service", "RASPBERRY-PI.md"):
            self.assertTrue((ROOT / name).is_file(), name)

    def test_linux_files_use_unix_line_endings(self):
        # a carriage return after the first line makes Linux say "bad interpreter"
        for name in (*SCRIPTS, "discord-bot.service"):
            self.assertNotIn("\r", text(name), name)

    def test_the_scripts_start_with_a_bash_line(self):
        for name in SCRIPTS:
            self.assertEqual(text(name).splitlines()[0], "#!/usr/bin/env bash", name)

    @unittest.skipIf(sys.platform == "win32" or shutil.which("bash") is None, "needs bash")
    def test_the_scripts_have_no_syntax_errors(self):
        for name in SCRIPTS:
            done = subprocess.run(["bash", "-n", str(ROOT / name)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, f"{name}: {done.stderr}")

    def test_the_installer_installs_what_the_music_part_needs(self):
        installer = text("install-pi.sh")
        for package in ("python3-venv", "ffmpeg", "libopus0"):
            self.assertIn(package, installer)

    def test_the_installer_uses_the_start_script_for_the_python_setup(self):
        installer = text("install-pi.sh")
        self.assertIn("bash ./start-bot.sh", installer)
        self.assertIn("SETUP_ARGS=(--setup-only)", installer)

    def test_the_files_the_installer_needs_are_in_the_folder(self):
        installer = text("install-pi.sh")
        for name in re.findall(r"\b([\w.-]+\.(?:service|sh|example|txt))\b", installer):
            if name in {"requirements.txt", "requirements-music.txt", ".env.example", "discord-bot.service", "start-bot.sh", "install-pi.sh"}:
                self.assertTrue((ROOT / name).is_file(), name)

    def test_the_start_script_reads_the_same_requirement_files_as_the_windows_one(self):
        bat, sh = text("start-bot.bat"), text("start-bot.sh")
        for name in ("requirements.txt", "requirements-music.txt", "music-install.log", "requirements-extras.txt", "extras-install.log"):
            self.assertIn(name, bat)
            self.assertIn(name, sh)

    def test_the_picture_library_is_optional_in_both_start_scripts(self):
        """If Pillow can't be installed (a very new Python, say) the bot must still start: /profile falls back to text."""
        self.assertRegex(text("requirements-extras.txt"), r"(?m)^Pillow>=10\.1\s*$")
        self.assertNotIn("Pillow", text("requirements.txt"))
        sh, bat = text("start-bot.sh"), text("start-bot.bat").replace("\r\n", "\n")  # (the Windows file has CRLF in the zip)
        sh_part = sh[sh.index("# ---- 4b."):sh.index("# ---- 5.")]
        bat_part = bat[bat.index("\n:extras\n"):bat.index("\n:music\n")]
        self.assertNotRegex(sh_part, r"\bfail\b|\bexit\b")
        self.assertNotRegex(bat_part, r"goto :fail|exit /b")
        self.assertIn("touch .venv/extras.failed", sh_part)  # a failure is remembered, so it isn't retried on every start
        self.assertRegex(bat_part, r"> \.venv\\extras\.failed")
        self.assertIn("--retry-music", sh)
        self.assertRegex(sh_part, r"RETRY_MUSIC[\s\S]*extras\.failed")

    def test_a_missing_settings_file_exits_with_the_setup_code(self):
        sh = text("start-bot.sh")
        self.assertRegex(sh, rf"\.env is missing[\s\S]*?exit {EXIT_SETUP_PROBLEM}\b")

    @unittest.skipIf(sys.platform == "win32" or shutil.which("bash") is None, "needs bash")
    def test_the_help_text_lists_every_option_the_installer_understands(self):
        installer = text("install-pi.sh")
        options = set(re.findall(r"^\s+(--[a-z-]+)\)", installer, re.M)) - {"--help"}
        options |= set(re.findall(r"^\s+(--[a-z-]+)\s+\S", installer.split("set -u")[0], re.M))
        self.assertIn("--no-system-tweaks", options)
        done = subprocess.run(["bash", str(ROOT / "install-pi.sh"), "--help"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        for option in options:
            self.assertIn(option, done.stdout, f"{option} is missing from --help")
        self.assertIn("It is safe to run again", done.stdout)  # the help must not be cut off a line too early

    def test_the_music_messages_point_at_the_installer_that_exists(self):
        with unittest.mock.patch.object(music_engine, "on_windows", return_value=False):
            self.assertEqual(music_engine.rerun_launcher(), "./install-pi.sh")
        self.assertTrue((ROOT / "install-pi.sh").is_file())


class ServiceFileTests(unittest.TestCase):
    def setUp(self):
        self.unit = text("discord-bot.service")

    def lines(self):
        return [line for line in self.unit.splitlines() if line and not line.startswith("#")]

    def test_it_has_the_two_places_the_installer_fills_in(self):
        self.assertIn("User=__USER__", self.lines())
        self.assertIn("WorkingDirectory=__FOLDER__", self.lines())
        self.assertIn("ExecStart=/bin/bash __FOLDER__/start-bot.sh", self.lines())
        self.assertEqual(set(re.findall(r"__[A-Z]+__", self.unit)), {"__USER__", "__FOLDER__"})

    def test_it_restarts_the_bot_but_not_after_a_setup_problem(self):
        self.assertIn("Restart=always", self.lines())
        self.assertIn(f"RestartPreventExitStatus={EXIT_SETUP_PROBLEM}", self.lines())

    def test_it_waits_for_the_network_and_starts_at_boot(self):
        self.assertIn("After=network-online.target", self.lines())
        self.assertIn("Wants=network-online.target", self.lines())
        self.assertIn("WantedBy=multi-user.target", self.lines())

    def test_it_gives_the_bot_time_to_close_properly(self):
        seconds = [int(m.group(1)) for line in self.lines() if (m := re.fullmatch(r"TimeoutStopSec=(\d+)", line))]
        self.assertTrue(seconds and 20 <= seconds[0] <= 120, seconds)

    def test_systemd_watches_for_a_frozen_bot_and_the_bot_says_when_it_has_started(self):
        lines = self.lines()
        self.assertIn("Type=notify", lines)  # the bot sends READY=1 and then WATCHDOG=1 (see modbot/health.py)
        self.assertIn("NotifyAccess=main", lines)
        limit = [int(m.group(1)) for line in lines if (m := re.fullmatch(r"WatchdogSec=(\d+)", line))]
        self.assertTrue(limit and 30 <= limit[0] <= 300, limit)
        self.assertGreaterEqual(limit[0] / health.tick_seconds(limit[0]), 3, "the bot must report in at least 3 times per limit")
        start = [int(m.group(1)) for line in lines if (m := re.fullmatch(r"TimeoutStartSec=(\d+)", line))]
        self.assertTrue(start and start[0] >= 300, start)  # the first start after an update may install things

    def test_it_never_gives_up_restarting_and_cannot_take_the_whole_pi_down(self):
        lines = self.lines()
        self.assertIn("StartLimitIntervalSec=0", lines[: lines.index("[Service]")])  # it belongs in [Unit]
        self.assertTrue(any(re.fullmatch(r"MemoryMax=\d+[MG]", line) for line in lines))
        self.assertIn("LimitCORE=0", lines)

    def test_it_has_the_three_sections_systemd_needs(self):
        for section in ("[Unit]", "[Service]", "[Install]"):
            self.assertIn(section, self.lines())


@unittest.skipIf(sys.platform == "win32" or shutil.which("bash") is None, "needs bash")
class SystemTweakTests(unittest.TestCase):
    """The installer's Pi settings (log kept, hardware watchdog, Wi-Fi power saving), run against pretend folders."""

    def setUp(self):
        import tempfile

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        installer = text("install-pi.sh")
        self.block = installer[installer.index("# >>> system tweaks"):installer.index("# <<< system tweaks")]

    def run_block(self, call, watchdog=True, network_manager=True):
        device = self.root / "watchdog"
        if watchdog:
            device.write_text("")
        if network_manager:
            (self.root / "etc" / "NetworkManager").mkdir(parents=True, exist_ok=True)
        script = f"""
set -u
say() {{ printf '%s\\n' "$*"; }}
SERVICE=discord-bot
sudo() {{ "$@"; }}
systemctl() {{ echo "systemctl $*" >> "{self.root}/calls"; }}
systemd-tmpfiles() {{ echo "tmpfiles $*" >> "{self.root}/calls"; }}
{self.block}
{call}
"""
        env = dict(os.environ, INSTALL_PI_ETC_DIR=str(self.root / "etc"), INSTALL_PI_JOURNAL_DIR=str(self.root / "journal"),
                   INSTALL_PI_WATCHDOG_DEVICE=str(device))
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def file(self, name):
        path = self.root / "etc" / name
        return path.read_text() if path.is_file() else None

    def test_all_three_settings_are_written(self):
        out = self.run_block("apply_system_tweaks")
        self.assertIn("Storage=persistent", self.file("systemd/journald.conf.d/99-discord-bot.conf"))
        self.assertTrue((self.root / "journal").is_dir())
        watchdog = self.file("systemd/system.conf.d/99-discord-bot-watchdog.conf")
        self.assertIn("RuntimeWatchdogSec=15", watchdog)  # the Pi's chip allows at most 15 seconds
        self.assertIn("RebootWatchdogSec=2min", watchdog)
        self.assertIn("wifi.powersave = 2", self.file("NetworkManager/conf.d/99-discord-bot-wifi.conf"))  # 2 = off
        calls = (self.root / "calls").read_text()
        for needed in ("restart systemd-journald", "daemon-reexec", "tmpfiles --create"):
            self.assertIn(needed, calls)
        self.assertIn("Hardware watchdog on", out)

    def test_running_it_again_changes_nothing(self):
        self.run_block("apply_system_tweaks")
        first = {p.name: p.read_text() for p in (self.root / "etc").rglob("*.conf")}
        self.run_block("apply_system_tweaks")
        self.assertEqual({p.name: p.read_text() for p in (self.root / "etc").rglob("*.conf")}, first)

    def test_a_computer_without_a_watchdog_chip_or_network_manager_just_skips_those_parts(self):
        out = self.run_block("apply_system_tweaks", watchdog=False, network_manager=False)
        self.assertIsNone(self.file("systemd/system.conf.d/99-discord-bot-watchdog.conf"))
        self.assertIsNone(self.file("NetworkManager/conf.d/99-discord-bot-wifi.conf"))
        self.assertIsNotNone(self.file("systemd/journald.conf.d/99-discord-bot.conf"))
        self.assertIn("No hardware watchdog found", out)
        self.assertNotIn("daemon-reexec", (self.root / "calls").read_text())

    def test_taking_the_service_away_takes_the_settings_away(self):
        self.run_block("apply_system_tweaks")
        self.run_block("remove_system_tweaks")
        self.assertEqual(list((self.root / "etc").rglob("*.conf")), [])

    def test_a_failure_to_write_is_said_and_does_not_stop_the_installer(self):
        out = self.run_block("sudo() { return 1; }; apply_system_tweaks")
        self.assertIn("I could not change the log settings", out)
        self.assertIn("I could not switch the hardware watchdog on", out)

    def test_the_installer_only_does_this_with_the_service_and_not_when_asked_not_to(self):
        installer = text("install-pi.sh")
        self.assertIn("--no-system-tweaks) USE_TWEAKS=0", installer)
        self.assertRegex(installer, r'if \[ "\$USE_TWEAKS" = 1 \]; then\n\s+step "[^"]+"\n\s+apply_system_tweaks')
        service_part = installer[installer.index('if [ "$USE_SERVICE" = 1 ]; then\n    step "Making the bot start'):]
        self.assertLess(service_part.index("apply_system_tweaks"), service_part.index('step "Finished"'))
        self.assertIn("remove_system_tweaks", installer[installer.index('if [ "$REMOVE" = 1 ]'):installer.index('step "Checking this computer"')])

    def test_the_installer_does_not_wait_for_the_bot_to_report_ready_forever(self):
        # With Type=notify a plain "systemctl restart" waits until the bot has logged in, which can take minutes without internet.
        self.assertIn("restart --no-block", text("install-pi.sh"))


class GuideTests(unittest.TestCase):
    def test_the_guide_names_this_versions_folder_everywhere_and_an_example_for_the_update(self):
        """The folder inside the zip carries the version (discord-mod-bot-v1.0), so every step that goes into it must say so."""
        version = re.search(r"""__version__\s*=\s*["']([^"']+)["']""", text("modbot/__init__.py")).group(1)
        lines = text("RASPBERRY-PI.md").splitlines()
        update = ("--from", "rm -r", "unzip DiscordBot-v1.1", "cd ~/discord-mod-bot-v1.1", "discord-mod-bot-v1.1")
        ours = {m for line in lines if not any(word in line for word in update) for m in re.findall(r"discord-mod-bot-v(\d+(?:\.\d+)*)", line)}
        self.assertEqual(ours, {version}, f"the guide must name this version's folder only: {sorted(ours)}")
        old = {m for line in lines if "--from" in line or "rm -r" in line for m in re.findall(r"discord-mod-bot-v(\d+(?:\.\d+)*)", line)}
        self.assertEqual(old, {version}, "the update steps must point at the old folder, which is this version's in the example")

    def test_the_zip_name_carries_the_same_version_as_the_folder(self):
        """The file people download is DiscordBot-v1.0.zip and unpacks to discord-mod-bot-v1.0: one number, everywhere."""
        guide = text("RASPBERRY-PI.md")
        zips = set(re.findall(r"DiscordBot-v(\d+(?:\.\d+)*)", guide)) - {"1.1"}
        folders = {m for line in guide.splitlines() if "--from" not in line and "rm -r" not in line and "v1.1" not in line
                   for m in re.findall(r"discord-mod-bot-v(\d+(?:\.\d+)*)", line)}
        self.assertEqual(len(zips), 1, f"the guide mixes zip versions: {sorted(zips)}")
        self.assertEqual(zips, folders)
        self.assertNotRegex(guide, r"DiscordBot(?:\s\(\d+\))?\.zip", "a zip name without the version")

    def test_the_readme_points_at_the_guide_and_the_guide_covers_the_main_steps(self):
        readme, guide = text("README.md"), text("RASPBERRY-PI.md")
        self.assertIn("RASPBERRY-PI.md", readme)
        for needle in ("Raspberry Pi OS Lite (64-bit)", "./install-pi.sh", "--from", "journalctl -u discord-bot", "systemctl restart discord-bot",
                       "kernel=kernel8.img", "libopus0", "--remove-service"):
            self.assertIn(needle, guide)

    def test_every_option_the_installer_offers_is_in_the_guide_or_readme(self):
        options = set(re.findall(r"^\s+(--[a-z-]+)", text("install-pi.sh"), re.M)) - {"--help"}
        documented = text("RASPBERRY-PI.md") + text("README.md")
        for option in options:
            if option in {"--no-apt", "--no-service"}:
                continue  # for other kinds of Linux computers, described in the script's own header
            self.assertIn(option, documented, option)


if __name__ == "__main__":
    unittest.main()
