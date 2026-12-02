"""The speed-ups: commands are only sent to Discord when they changed, the database waits less for the memory card, and a new bot folder
reuses the libraries of the old one instead of installing everything again."""

import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot import command_sync  # noqa: E402
from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class FakeCommand:
    def __init__(self, name):
        self.name = name

    def to_dict(self, tree):
        return {"name": self.name, "description": "x", "options": []}


class FakeTree:
    def __init__(self, *names):
        self.commands = [FakeCommand(name) for name in names]

    def get_commands(self):
        return self.commands


class FingerprintTests(unittest.TestCase):
    def test_the_same_commands_give_the_same_code(self):
        one = command_sync.fingerprint(FakeTree("a", "b"), scope="global", application_id=1)
        two = command_sync.fingerprint(FakeTree("a", "b"), scope="global", application_id=1)
        self.assertEqual(one, two)
        self.assertEqual(len(one), 32)

    def test_a_different_list_scope_or_bot_gives_another_code(self):
        base = command_sync.fingerprint(FakeTree("a", "b"), scope="global", application_id=1)
        self.assertNotEqual(base, command_sync.fingerprint(FakeTree("a", "b", "c"), scope="global", application_id=1))
        self.assertNotEqual(base, command_sync.fingerprint(FakeTree("a", "b"), scope="guild:5", application_id=1))
        self.assertNotEqual(base, command_sync.fingerprint(FakeTree("a", "b"), scope="global", application_id=2))

    def test_a_command_that_cannot_be_described_means_always_send(self):
        class Broken(FakeCommand):
            def to_dict(self, tree):
                raise RuntimeError("no")

        tree = FakeTree()
        tree.commands = [Broken("a")]
        self.assertIsNone(command_sync.fingerprint(tree, scope="global", application_id=1))

    def test_older_versions_of_the_library_take_no_argument(self):
        class Old(FakeCommand):
            def to_dict(self):
                return {"name": self.name}

        tree = FakeTree()
        tree.commands = [Old("a")]
        self.assertIsNotNone(command_sync.fingerprint(tree, scope="global", application_id=1))


class StampTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = self.folder / command_sync.STAMP_NAME

    def test_a_memory_database_remembers_nothing(self):
        self.assertIsNone(command_sync.stamp_path(":memory:"))
        self.assertFalse(command_sync.is_unchanged(None, "x", "global"))
        command_sync.remember_sync(None, "x", "global")  # does not raise
        self.assertTrue(command_sync.cleanup_needed(None))

    def test_the_stamp_lives_next_to_the_database(self):
        self.assertEqual(command_sync.stamp_path(str(self.folder / "x.db")), self.path.resolve())

    def test_nothing_remembered_means_send(self):
        self.assertFalse(command_sync.is_unchanged(self.path, "abc", "global"))

    def test_after_a_send_the_same_code_is_unchanged_and_another_is_not(self):
        command_sync.remember_sync(self.path, "abc", "global")
        self.assertTrue(command_sync.is_unchanged(self.path, "abc", "global"))
        self.assertFalse(command_sync.is_unchanged(self.path, "abd", "global"))
        self.assertFalse(command_sync.is_unchanged(self.path, "abc", "guild:1"))
        self.assertFalse(command_sync.is_unchanged(self.path, None, "global"))

    def test_a_damaged_file_means_send(self):
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(command_sync.read_stamp(self.path), {})
        self.assertFalse(command_sync.is_unchanged(self.path, "abc", "global"))
        self.path.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(command_sync.read_stamp(self.path), {})

    def test_the_tidying_up_of_old_server_commands_is_remembered_while_the_scope_stays(self):
        self.assertTrue(command_sync.cleanup_needed(self.path))
        command_sync.remember_sync(self.path, "abc", "global")
        self.assertTrue(command_sync.cleanup_needed(self.path))
        command_sync.remember_cleanup(self.path)
        self.assertFalse(command_sync.cleanup_needed(self.path))
        command_sync.remember_sync(self.path, "new-code", "global")  # a new version of the bot with other commands
        self.assertFalse(command_sync.cleanup_needed(self.path))
        command_sync.remember_sync(self.path, "other", "guild:7")  # the dev server line was filled in: tidy up again later
        self.assertTrue(command_sync.cleanup_needed(self.path))

    def test_a_code_that_cannot_be_worked_out_removes_the_stamp(self):
        command_sync.remember_sync(self.path, "abc", "global")
        command_sync.remember_sync(self.path, None, "global")
        self.assertFalse(self.path.exists())

    def test_an_unwritable_place_is_no_problem(self):
        command_sync.write_stamp(self.folder / "missing" / "deeper" / "x" / "\0bad", hash="a")  # does not raise


class BotSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)

    def make_bot(self, **config):
        config.setdefault("dev_guild_id", None)
        bot = ModBot(Config(token="not-a-real-token", database_path=str(self.folder / "bot.db"), **config))
        bot._connection.application_id = 99
        bot.tree.sync = unittest.mock.AsyncMock(return_value=[])
        return bot

    async def test_commands_are_sent_the_first_time_and_not_again_while_unchanged(self):
        first = self.make_bot()
        await first.setup_hook()
        self.assertEqual(first.tree.sync.await_count, 1)
        await first.close()

        second = self.make_bot()
        await second.setup_hook()
        self.assertEqual(second.tree.sync.await_count, 0)  # the same commands: Discord is not asked
        await second.close()

    async def test_a_changed_list_is_sent_again(self):
        first = self.make_bot()
        await first.setup_hook()
        await first.close()
        command_sync.write_stamp(command_sync.stamp_path(first.config.database_path), hash="from-an-older-version")

        second = self.make_bot()
        await second.setup_hook()
        self.assertEqual(second.tree.sync.await_count, 1)
        await second.close()

    async def test_a_failed_send_is_not_remembered(self):
        bot = self.make_bot()
        bot.tree.sync = unittest.mock.AsyncMock(side_effect=discord.HTTPException(unittest.mock.Mock(status=500, reason="x"), "boom"))
        with self.assertRaises(discord.HTTPException):
            await bot.setup_hook()
        await bot.close()
        self.assertEqual(command_sync.read_stamp(command_sync.stamp_path(bot.config.database_path)), {})

    async def test_with_syncing_off_nothing_is_sent_or_remembered(self):
        bot = self.make_bot(sync_commands=False)
        await bot.setup_hook()
        await bot.close()
        self.assertEqual(bot.tree.sync.await_count, 0)
        self.assertFalse(command_sync.stamp_path(bot.config.database_path).exists())

    async def test_the_old_server_commands_are_only_looked_for_once(self):
        calls = []

        async def fake(guilds):
            calls.append(1)
            return 0

        for _ in range(2):
            bot = self.make_bot()
            await bot.setup_hook()
            bot.clear_old_server_commands = fake
            bot._connection.user = unittest.mock.Mock(id=1)
            await bot.on_ready()
            await bot.close()
        self.assertEqual(len(calls), 1)  # the second start found the note that it was done


class DatabaseSpeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_database_file_uses_the_faster_settings(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        db = Database(str(folder / "x.db"))
        await db.connect()
        try:
            async def value(name):
                async with db.conn.execute(f"PRAGMA {name}") as cursor:
                    return (await cursor.fetchone())[0]

            self.assertEqual(str(await value("journal_mode")).lower(), "wal")
            self.assertEqual(await value("synchronous"), 1)  # NORMAL
            self.assertEqual(await value("temp_store"), 2)  # MEMORY
            self.assertEqual(await value("cache_size"), -16384)
        finally:
            await db.close()

    async def test_the_memory_database_still_opens(self):
        db = Database(":memory:")
        await db.connect()
        await db.close()


def _first_python() -> str | None:
    """The Python that start-bot.sh picks (the same list, in the same order)."""
    for name in ("python3.13", "python3.12", "python3.14", "python3.11", "python3.10", "python3", "python"):
        found = shutil.which(name)
        if not found:
            continue
        done = subprocess.run([found, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"], capture_output=True)
        if done.returncode == 0:
            return found
    return None


@unittest.skipUnless(shutil.which("bash") and os.name == "posix" and _first_python(), "needs bash and Python on Linux")
class ReuseLibrariesTests(unittest.TestCase):
    """Runs the real start-bot.sh against pretend bot folders."""

    @classmethod
    def setUpClass(cls):
        cls.base = Path(tempfile.mkdtemp())
        cls.old = cls.base / "old"
        cls.old.mkdir()
        python = _first_python()
        made = subprocess.run([python, "-m", "venv", str(cls.old / ".venv")], capture_output=True)
        cls.venv_ok = made.returncode == 0 and (cls.old / ".venv" / "bin" / "pip").exists()
        if cls.venv_ok:
            version = subprocess.run([python, "--version"], capture_output=True, text=True).stdout.strip() or "Python"
            (cls.old / ".venv" / "made-with.txt").write_text(version + "\n")
            (cls.old / ".venv" / "requirements.installed").write_text("")
            (cls.old / ".venv" / "ytdlp-updated").write_text("")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def setUp(self):
        if not self.venv_ok:
            self.skipTest("this computer cannot make a Python environment")
        self.new = self.base / f"new-{self.id().split('.')[-1]}"
        shutil.rmtree(self.new, ignore_errors=True)
        self.new.mkdir()
        shutil.copy(ROOT / "start-bot.sh", self.new / "start-bot.sh")
        (self.new / ".env").write_text("DISCORD_TOKEN=x\n")
        (self.new / "requirements.txt").write_text("")  # nothing to install: the marker copied from the old folder matches

    def run_start(self, *options):
        return subprocess.run(["bash", str(self.new / "start-bot.sh"), "--setup-only", *options], capture_output=True, text=True, timeout=120)

    def test_the_old_libraries_are_taken_over_and_made_to_point_at_the_new_folder(self):
        done = self.run_start(f"--reuse-venv={self.old / '.venv'}")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Taking the libraries from the old folder", done.stdout)
        self.assertNotIn("Installing the libraries", done.stdout)
        first_line = (self.new / ".venv" / "bin" / "pip").read_text().splitlines()[0]
        self.assertIn(str(self.new / ".venv"), first_line)
        self.assertNotIn(str(self.old), first_line)
        self.assertIn(str(self.new / ".venv"), (self.new / ".venv" / "bin" / "activate").read_text())
        works = subprocess.run([str(self.new / ".venv" / "bin" / "python"), "-c", "import pip"], capture_output=True)
        self.assertEqual(works.returncode, 0, works.stderr)

    def test_the_old_folder_is_left_exactly_as_it_was(self):
        old_pip = (self.old / ".venv" / "bin" / "pip").read_text()
        old_marker = (self.old / ".venv" / "requirements.installed").read_text()
        self.run_start(f"--reuse-venv={self.old / '.venv'}")
        (self.new / ".venv" / "requirements.installed").write_text("changed in the new folder\n")
        self.assertEqual((self.old / ".venv" / "bin" / "pip").read_text(), old_pip)
        self.assertIn(str(self.old / ".venv"), old_pip.splitlines()[0])
        self.assertEqual((self.old / ".venv" / "requirements.installed").read_text(), old_marker)

    def test_the_big_part_is_linked_not_copied_so_it_takes_no_extra_space(self):
        self.run_start(f"--reuse-venv={self.old / '.venv'}")
        site = next((self.new / ".venv" / "lib").glob("python*/site-packages"))
        init = site / "pip" / "__init__.py"
        old_init = next((self.old / ".venv" / "lib").glob("python*/site-packages")) / "pip" / "__init__.py"
        self.assertTrue(init.samefile(old_init) or init.read_bytes() == old_init.read_bytes())  # linked, or copied where linking is not possible

    def test_a_folder_that_is_not_a_venv_falls_back_to_the_normal_setup(self):
        done = self.run_start(f"--reuse-venv={self.base / 'nothing-here'}")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("could not be reused", done.stdout)
        self.assertTrue((self.new / ".venv" / "bin" / "python").exists())  # made from scratch instead

    def test_a_venv_made_with_another_python_is_not_reused(self):
        other = self.base / "other"
        shutil.copytree(self.old, other, symlinks=True)
        (other / ".venv" / "made-with.txt").write_text("Python 2.7.18\n")
        done = self.run_start(f"--reuse-venv={other / '.venv'}")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("could not be reused", done.stdout)
        shutil.rmtree(other, ignore_errors=True)

    def test_an_environment_that_is_already_there_is_left_alone(self):
        self.run_start(f"--reuse-venv={self.old / '.venv'}")
        (self.new / ".venv" / "marker-of-mine").write_text("x")
        done = self.run_start(f"--reuse-venv={self.old / '.venv'}")
        self.assertNotIn("Taking the libraries", done.stdout)
        self.assertTrue((self.new / ".venv" / "marker-of-mine").exists())


class StartDelayTests(unittest.TestCase):
    """A bot that keeps stopping right after it starts is slowed down: the service itself now restarts it after only 3 seconds."""

    def setUp(self):
        if not (shutil.which("bash") and os.name == "posix"):
            self.skipTest("needs bash on Linux")
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        shutil.copy(ROOT / "start-bot.sh", self.folder / "start-bot.sh")
        (self.folder / ".env").write_text("DISCORD_TOKEN=x\n")
        (self.folder / "main.py").write_text("print('bot ran')\n")
        (self.folder / "requirements.txt").write_text("")
        python = _first_python()
        made = subprocess.run([python, "-m", "venv", str(self.folder / ".venv")], capture_output=True)
        if made.returncode != 0:
            self.skipTest("this computer cannot make a Python environment")
        (self.folder / ".venv" / "made-with.txt").write_text(subprocess.run([python, "--version"], capture_output=True, text=True).stdout)
        (self.folder / ".venv" / "requirements.installed").write_text("")

    def start(self, **env):
        # `sleep` is replaced by a program that only says how long it was asked to wait, so the test does not wait
        fake = self.folder / "fakebin"
        fake.mkdir(exist_ok=True)
        (fake / "sleep").write_text('#!/bin/sh\necho "SLEPT $1"\n')
        (fake / "sleep").chmod(0o755)
        return subprocess.run(["bash", str(self.folder / "start-bot.sh")], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", **env})

    def test_quick_restarts_are_not_slowed_but_the_third_start_in_two_minutes_is(self):
        outputs = [self.start().stdout for _ in range(3)]
        self.assertNotIn("SLEPT", outputs[0])
        self.assertNotIn("SLEPT", outputs[1])
        self.assertIn("SLEPT 20", outputs[2])
        self.assertIn("3 times in the last 2 minutes", outputs[2])
        self.assertIn("bot ran", outputs[2])

    def test_old_starts_do_not_count(self):
        data = self.folder / "data"
        data.mkdir()
        (data / ".recent-starts").write_text("\n".join(["1000000000"] * 5) + "\n")
        self.assertNotIn("SLEPT", self.start().stdout)

    def test_garbage_in_the_note_is_ignored(self):
        data = self.folder / "data"
        data.mkdir()
        (data / ".recent-starts").write_text("hello\n\n-5\n12abc\n")
        done = self.start()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("SLEPT", done.stdout)


class ServiceFileTests(unittest.TestCase):
    def test_the_service_restarts_quickly_and_the_start_script_guards_against_a_loop(self):
        unit = (ROOT / "discord-bot.service").read_text()
        self.assertIn("RestartSec=3", unit.splitlines())
        self.assertIn("StartLimitIntervalSec=0", unit)  # (still never gives up)
        self.assertIn(".recent-starts", (ROOT / "start-bot.sh").read_text())

    def test_the_installer_keeps_the_old_bot_running_until_the_new_folder_is_ready(self):
        installer = (ROOT / "install-pi.sh").read_text()
        setup = installer.index("SETUP_ARGS=(--setup-only)")
        stop = installer.index('systemctl stop "$SERVICE"')
        self.assertLess(setup, stop, "the slow setup must happen before the old bot is stopped")
        self.assertIn("--reuse-venv=", installer)
        self.assertIn("dpkg -s", installer)  # no apt update when everything is already installed


if __name__ == "__main__":
    unittest.main()
