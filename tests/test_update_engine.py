"""Updating from a zip file: checking and unpacking it, swapping the files, undoing, the steps, and the start-up guard script."""

import asyncio
import errno
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from modbot import update_engine as engine
from update_helpers import OLD, make_project, make_zip, new_files, snapshot, write_zip

REPO = Path(__file__).resolve().parent.parent


class TempCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "bot"
        self.project.mkdir()
        self.updates = self.project / "data" / "updates"

    def stage(self, **kwargs):
        zip_path = write_zip(self.root / "update.zip", **kwargs)
        return engine.stage_zip(zip_path, self.updates, "DiscordBot-v10.zip")


class VersionTests(unittest.TestCase):
    def test_reading_the_version(self):
        self.assertEqual(engine.read_version('"""doc"""\n\n__version__ = "10"\n'), "10")
        self.assertEqual(engine.read_version("__version__ = '9.1'"), "9.1")
        self.assertEqual(engine.read_version("nothing here"), "")

    def test_which_is_newer(self):
        for new, current, expected in (("10", "9", True), ("9", "9", False), ("9", "10", False), ("", "9", False), ("9.1", "9", True),
                                       ("9", "9.1", False), ("x", "9", False), ("10.0", "9.9", True), ("2", "10", False)):
            self.assertEqual(engine.is_newer(new, current), expected, (new, current))

    def test_showing_it(self):
        self.assertEqual(engine.show_version("9"), "v9")
        self.assertEqual(engine.show_version(""), "unknown")
        self.assertEqual(engine.show_version("beta"), "beta")


class StageTests(TempCase):
    def test_a_good_zip_is_unpacked_on_the_side(self):
        before = snapshot(self.project)
        bundle = self.stage()
        self.assertEqual((bundle.version, bundle.folder, bundle.uploaded_name), ("10", "discord-mod-bot-v10", "DiscordBot-v10.zip"))
        self.assertEqual(bundle.items, ["README.md", "main.py", "modbot", "requirements.txt", "start-bot.sh"])
        self.assertEqual(bundle.ignored, [".env", "data"])  # the zip's own token and database are never used
        self.assertEqual(bundle.files, 6)
        new = self.updates / "staging" / "new"
        self.assertEqual((new / "main.py").read_text(), "print('new')\n")
        self.assertFalse((new / ".env").exists())
        self.assertFalse((new / "data").exists())
        self.assertFalse((new / "modbot" / "__pycache__").exists())
        self.assertEqual({k: v for k, v in snapshot(self.project).items() if "updates" not in k}, before)  # the bot's own folder is untouched

    def test_what_was_checked_is_remembered_for_the_next_page(self):
        bundle = self.stage()
        self.assertEqual(engine.load_staged(self.updates), bundle)
        engine.discard_staged(self.updates)
        self.assertIsNone(engine.load_staged(self.updates))

    def test_scripts_get_linux_line_endings_and_the_right_permissions(self):
        self.stage()
        new = self.updates / "staging" / "new"
        self.assertNotIn(b"\r", (new / "start-bot.sh").read_bytes())
        self.assertEqual(os.stat(new / "start-bot.sh").st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(new / "README.md").st_mode & 0o777, 0o644)

    def test_a_zip_made_on_windows_still_gets_runnable_scripts(self):
        data = make_zip(files={"main.py": "x", "modbot/__init__.py": '__version__ = "10"', "modbot/bot.py": "", "requirements.txt": "", "start-bot.sh": "echo"})
        # the same files with no permission bits at all, as Windows writes them
        buffer = Path(self.root / "win.zip")
        with zipfile.ZipFile(self.root / "src.zip", "w") as source:
            source.writestr("v10/main.py", "x"), source.writestr("v10/modbot/__init__.py", '__version__ = "10"'), source.writestr("v10/modbot/bot.py", "")
            source.writestr("v10/requirements.txt", ""), source.writestr("v10/start-bot.sh", "echo\r\n")
        buffer.write_bytes((self.root / "src.zip").read_bytes())
        engine.stage_zip(buffer, self.updates)
        self.assertEqual(os.stat(self.updates / "staging" / "new" / "start-bot.sh").st_mode & 0o777, 0o755)
        self.assertEqual((self.updates / "staging" / "new" / "start-bot.sh").read_bytes(), b"echo\n")
        self.assertTrue(data)

    def test_files_at_the_top_of_the_zip_work_too(self):
        bundle = self.stage(root="")
        self.assertEqual((bundle.folder, bundle.version), ("", "10"))

    def test_macos_junk_is_skipped(self):
        bundle = self.stage(extra=[("__MACOSX/discord-mod-bot-v10/._main.py", "junk"), ("discord-mod-bot-v10/.DS_Store", "junk")])
        self.assertEqual(bundle.files, 6)

    def refused(self, message_part, **kwargs):
        with self.assertRaises(engine.UpdateError) as caught:
            self.stage(**kwargs)
        self.assertIn(message_part, str(caught.exception))
        self.assertFalse((self.updates / "staging").exists(), "a refused zip must leave nothing behind")
        return caught.exception

    def test_something_that_is_not_a_zip(self):
        (self.root / "fake.zip").write_text("just words")
        with self.assertRaises(engine.UpdateError) as caught:
            engine.stage_zip(self.root / "fake.zip", self.updates)
        self.assertIn("isn't a zip", str(caught.exception))

    def test_a_cut_off_zip(self):
        (self.root / "cut.zip").write_bytes(make_zip()[:200])
        with self.assertRaises(engine.UpdateError):
            engine.stage_zip(self.root / "cut.zip", self.updates)

    def test_an_empty_zip(self):
        self.refused("empty", files={}, root="")

    def test_a_zip_that_is_not_the_bot(self):
        self.refused("no modbot folder", files={"hello.txt": "hi"})

    def test_a_zip_that_misses_parts(self):
        files = new_files()
        del files["main.py"]
        self.refused("main.py", files=files)
        files = new_files()
        del files["modbot/bot.py"]
        del files["start-bot.sh"]
        self.refused("modbot/bot.py, start-bot.sh", files=files)
        files = new_files()
        del files["main.py"]
        del files["requirements.txt"]
        self.refused("main.py, requirements.txt", files=files)

    def test_two_copies_of_the_bot_in_one_zip(self):
        extra = [(f"other/{name}", text) for name, text in new_files().items() if name in ("main.py", "modbot/__init__.py")]
        self.refused("more than one copy", extra=extra)

    def test_a_tests_folder_with_its_own_modbot_does_not_confuse_it(self):
        bundle = self.stage(extra=[("discord-mod-bot-v10/tests/modbot/__init__.py", "")])
        self.assertEqual(bundle.version, "10")

    def test_paths_that_climb_out_of_the_folder(self):
        for bad in ("../evil.py", "discord-mod-bot-v10/../../evil.py", "/etc/evil.py", "C:/evil.py", "discord-mod-bot-v10\\..\\evil.py", "a/../../b.py"):
            self.refused("unsafe path", extra=[(bad, "x")])
        self.assertEqual([p for p in self.root.rglob("evil.py")], [])

    def test_symbolic_links_and_other_odd_files(self):
        link = zipfile.ZipInfo("discord-mod-bot-v10/link")
        link.external_attr = (0o120777) << 16
        self.refused("isn't an ordinary file", extra=[(link, "/etc/passwd")])

    def test_a_zip_with_a_password(self):
        data = bytearray(make_zip())
        for marker, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # the "encrypted" bit, in the file headers and in the table of contents
            at = data.find(marker)
            while at != -1:
                data[at + offset] |= 0x01
                at = data.find(marker, at + 1)
        (self.root / "locked.zip").write_bytes(bytes(data))
        with self.assertRaises(engine.UpdateError) as caught:
            engine.stage_zip(self.root / "locked.zip", self.updates)
        self.assertIn("password", str(caught.exception))

    def test_too_many_files(self):
        with unittest.mock.patch.object(engine, "MAX_FILES", 3):
            self.refused("far more than a bot update")

    def test_a_zip_that_unpacks_to_something_huge(self):
        with unittest.mock.patch.object(engine, "MAX_UNPACKED", 100):
            self.refused("far bigger")
        with unittest.mock.patch.object(engine, "MAX_FILE", 10):
            self.refused("far bigger")

    def test_a_zip_that_was_changed_after_it_was_made_is_refused(self):
        data = make_zip(compression=zipfile.ZIP_STORED)
        self.assertIn(b"print('new')", data)
        (self.root / "tampered.zip").write_bytes(data.replace(b"print('new')", b"print('NEW')"))  # the checksum no longer fits
        with self.assertRaises(engine.UpdateError) as caught:
            engine.stage_zip(self.root / "tampered.zip", self.updates)
        self.assertIn("damaged", str(caught.exception))
        self.assertFalse((self.updates / "staging").exists())

    def test_a_second_upload_replaces_the_first(self):
        self.stage(version="10")
        self.stage(version="11")
        self.assertEqual(engine.load_staged(self.updates).version, "11")

    def test_a_refused_upload_throws_away_the_one_before(self):
        self.stage()
        with self.assertRaises(engine.UpdateError):
            engine.stage_zip(self.root / "missing.zip", self.updates)
        self.assertIsNone(engine.load_staged(self.updates))


class SwapTests(TempCase):
    def setUp(self):
        super().setUp()
        make_project(self.project)
        self.before = snapshot(self.project)
        self.stage()
        self.new = self.updates / "staging" / "new"

    def swap(self):
        return engine.swap_in(self.project, self.new, self.updates, from_version="9", to_version="10")

    def test_the_new_files_are_in_and_the_things_that_must_not_change_are_not_touched(self):
        names = self.swap()
        self.assertEqual(names, ["README.md", "main.py", "modbot", "requirements.txt", "start-bot.sh"])
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")
        self.assertEqual((self.project / "modbot" / "__init__.py").read_text(), '__version__ = "10"\n')
        self.assertEqual((self.project / ".env").read_text(), "DISCORD_TOKEN=my-own-token\n")
        self.assertEqual((self.project / "data" / "modbot.db").read_text(), "my database")
        self.assertEqual((self.project / ".venv" / "keep.txt").read_text(), "libraries")
        self.assertEqual((self.project / "extra.txt").read_text(), OLD["extra.txt"])  # not in the zip: left alone

    def test_the_old_files_are_kept_so_the_update_can_be_undone(self):
        self.swap()
        previous = self.updates / "previous"
        self.assertEqual((previous / "main.py").read_text(), OLD["main.py"])
        self.assertEqual((previous / "modbot" / "bot.py").read_text(), OLD["modbot/bot.py"])
        self.assertFalse((previous / ".env").exists())
        info = engine.previous_info(self.updates)
        self.assertEqual((info["version"], info["replaced_by"]), ("9", "10"))
        self.assertEqual((self.updates / "pending").read_text(), "0")  # switches the start-up guard on

    def test_going_back_and_forth(self):
        self.swap()
        engine.undo(self.project, self.updates, current_version="10")
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])
        self.assertEqual((self.project / "modbot" / "__init__.py").read_text(), OLD["modbot/__init__.py"])
        self.assertEqual(engine.previous_info(self.updates)["version"], "10")  # and the newer one is kept
        engine.undo(self.project, self.updates, current_version="9")
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")
        self.assertEqual((self.project / ".env").read_text(), "DISCORD_TOKEN=my-own-token\n")

    def test_undo_without_an_update_says_so(self):
        with self.assertRaises(engine.UpdateError):
            engine.undo(self.project, self.updates, current_version="9")

    def test_a_failure_half_way_puts_everything_back(self):
        real = os.rename
        calls = []

        def flaky(src, dst, *args, **kwargs):
            calls.append(str(dst))
            if len(calls) == 6:
                raise OSError(errno.EACCES, "Permission denied")
            return real(src, dst, *args, **kwargs)

        with unittest.mock.patch.object(os, "rename", side_effect=flaky), self.assertRaises(OSError):
            self.swap()
        self.assertEqual({k: v for k, v in snapshot(self.project).items() if "updates" not in k}, {k: v for k, v in self.before.items()})
        self.assertTrue((self.new / "modbot").is_dir(), "the unpacked update is still there to try again")
        self.assertTrue((self.new / "main.py").exists())
        self.assertFalse((self.updates / "pending").exists())

    def test_a_failed_undo_keeps_the_earlier_version_available(self):
        self.swap()
        real = os.rename
        count = []

        def flaky(src, dst, *args, **kwargs):
            count.append(1)
            if len(count) == 4:
                raise OSError(errno.EACCES, "Permission denied")
            return real(src, dst, *args, **kwargs)

        with unittest.mock.patch.object(os, "rename", side_effect=flaky), self.assertRaises(OSError):
            engine.undo(self.project, self.updates, current_version="10")
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")
        self.assertEqual((self.updates / "previous" / "main.py").read_text(), OLD["main.py"])
        engine.undo(self.project, self.updates, current_version="10")  # and it still works afterwards
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])

    def test_the_good_mark(self):
        self.swap()
        self.assertTrue(engine.mark_good(self.updates))
        self.assertFalse(engine.mark_good(self.updates))
        self.assertFalse((self.updates / "pending").exists())

    def test_the_note_after_an_automatic_undo_is_read_once(self):
        (self.updates / "rolled-back.txt").write_text("It went back.\n")
        self.assertEqual(engine.peek_rollback_note(self.updates), "It went back.")
        self.assertEqual(engine.take_rollback_note(self.updates), "It went back.")
        self.assertEqual(engine.take_rollback_note(self.updates), "")


class StepTests(TempCase):
    def setUp(self):
        super().setUp()
        make_project(self.project)
        self.stage()
        self.calls = []

        async def backup():
            self.calls.append("backup")
            return "Saved."

        async def installer(project, new_root):
            self.calls.append("installer")
            return "No new libraries are needed."

        async def checker(new_root):
            self.calls.append("checker")
            return "loaded fine"

        self.backup, self.installer, self.checker = backup, installer, checker

    def run_update(self, **overrides):
        job = engine.new_update_job("9", "10")
        arguments = dict(project=self.project, updates=self.updates, backup=self.backup, installer=self.installer, checker=self.checker)
        arguments.update(overrides)
        return job, asyncio.run(engine.run_update(job, **arguments))

    def test_all_steps_in_order(self):
        job, _ = self.run_update()
        self.assertEqual(self.calls, ["backup", "installer", "checker"])
        self.assertEqual([step.state for step in job.steps], ["ok", "ok", "ok", "ok", "wait"])  # the restart is the caller's step
        self.assertTrue(job.swapped and job.finished and not job.error and not job.running)
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")
        self.assertIsNone(engine.load_staged(self.updates), "the unpacked copy is cleaned up")

    def test_a_failed_backup_stops_everything_before_anything_changes(self):
        async def backup():
            raise engine.UpdateError("The disk is full.")

        before = snapshot(self.project)
        job, _ = self.run_update(backup=backup)
        self.assertIn("The disk is full", job.error)
        self.assertEqual(job.steps[0].state, "fail")
        self.assertEqual([step.state for step in job.steps[1:]], ["wait"] * 4)
        self.assertFalse(job.swapped)
        self.assertTrue(job.finished and not job.running)
        self.assertEqual({k: v for k, v in snapshot(self.project).items() if "updates" not in k}, {k: v for k, v in before.items() if "updates" not in k})

    def test_libraries_that_cannot_be_installed(self):
        async def installer(project, new_root):
            raise engine.UpdateError("The libraries the new version needs could not be installed.")

        job, _ = self.run_update(installer=installer)
        self.assertEqual([step.state for step in job.steps], ["ok", "fail", "wait", "wait", "wait"])
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])
        self.assertIsNotNone(engine.load_staged(self.updates), "the zip stays, so it can be tried again when the internet is back")

    def test_a_new_version_that_does_not_load_is_never_swapped_in(self):
        async def checker(new_root):
            raise engine.UpdateError("The new version did not load when I tried it, so nothing was changed.")

        job, _ = self.run_update(checker=checker)
        self.assertEqual([step.state for step in job.steps], ["ok", "ok", "fail", "wait", "wait"])
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])
        self.assertFalse((self.updates / "pending").exists())

    def test_a_swap_that_fails_says_everything_was_put_back(self):
        with unittest.mock.patch.object(engine, "swap_in", side_effect=OSError(errno.EACCES, "Permission denied")):
            job, _ = self.run_update()
        self.assertIn("put back", job.error)
        self.assertEqual(job.steps[3].state, "fail")
        self.assertFalse(job.swapped)

    def test_the_zip_vanished(self):
        engine.discard_staged(self.updates)
        job, _ = self.run_update()
        self.assertIn("Upload it again", job.error)

    def test_something_unexpected_is_reported_and_raised(self):
        async def checker(new_root):
            raise RuntimeError("boom")

        job = engine.new_update_job("9", "10")
        with self.assertRaises(RuntimeError):
            asyncio.run(engine.run_update(job, project=self.project, updates=self.updates, backup=self.backup, installer=self.installer, checker=checker))
        self.assertIn("RuntimeError", job.error)
        self.assertTrue(job.finished)

    def test_undo_steps(self):
        self.run_update()
        job = engine.new_undo_job("10", "9")
        asyncio.run(engine.run_undo(job, project=self.project, updates=self.updates, backup=self.backup))
        self.assertEqual([step.state for step in job.steps], ["ok", "ok", "wait"])
        self.assertTrue(job.swapped)
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])

    def test_undo_with_nothing_to_go_back_to(self):
        job = engine.new_undo_job("10", "9")
        asyncio.run(engine.run_undo(job, project=self.project, updates=self.updates, backup=self.backup))
        self.assertIn("no earlier version", job.error)
        self.assertFalse(job.swapped)


class RunnerTests(TempCase):
    def test_a_program_that_takes_too_long_is_stopped(self):
        code, text = asyncio.run(engine.run_process([sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.root, env=None, timeout=0.5))
        self.assertEqual(code, -1)
        self.assertIn("stopped", text)

    def test_output_and_exit_code(self):
        code, text = asyncio.run(engine.run_process([sys.executable, "-c", "print('hi'); import sys; sys.exit(3)"], cwd=self.root, env=None, timeout=20))
        self.assertEqual((code, text.strip()), (3, "hi"))

    def test_the_end_of_a_long_message(self):
        self.assertEqual(engine.tail("\n".join(str(n) for n in range(100)), 3), "97\n98\n99")

    def test_libraries_are_only_installed_when_the_list_changed(self):
        (self.project / ".venv").mkdir()
        new = self.root / "new"
        new.mkdir()
        (new / "requirements.txt").write_text("discord.py\naiohttp\n")
        (self.project / ".venv" / "requirements.installed").write_text("discord.py\naiohttp\n")
        with unittest.mock.patch.object(engine, "run_process", side_effect=AssertionError("must not run")):
            self.assertIn("No new libraries", asyncio.run(engine.install_libraries(self.project, new)))
        (self.project / ".venv" / "requirements.installed").write_text("discord.py\n")
        fake = unittest.mock.AsyncMock(return_value=(0, "Successfully installed"))
        with unittest.mock.patch.object(engine, "run_process", fake):
            self.assertIn("Installed", asyncio.run(engine.install_libraries(self.project, new)))
        command = fake.call_args.args[0]
        self.assertEqual(command[1:4], ["-m", "pip", "install"])
        self.assertIn(str(new / "requirements.txt"), command)
        # start-bot.sh compares against this note, so it does not install the same libraries a second time
        self.assertEqual((self.project / ".venv" / "requirements.installed").read_text(), "discord.py\naiohttp\n")

    def test_the_trial_run_leaves_compiled_files_behind_so_the_first_start_is_quicker(self):
        self.assertNotIn("PYTHONDONTWRITEBYTECODE", engine._clean_environment())

    def test_libraries_that_fail_to_install(self):
        new = self.root / "new"
        new.mkdir()
        (new / "requirements.txt").write_text("nothing-like-it\n")
        fake = unittest.mock.AsyncMock(return_value=(1, "ERROR: No matching distribution found for nothing-like-it"))
        with unittest.mock.patch.object(engine, "run_process", fake), self.assertRaises(engine.UpdateError) as caught:
            asyncio.run(engine.install_libraries(self.project, new))
        self.assertIn("No matching distribution", str(caught.exception))
        self.assertIn("nothing was changed", str(caught.exception))


class RealPreflightTests(TempCase):
    """Starts a copy of the real bot in a separate program, the way an update does."""

    def copy_bot(self):
        new = self.root / "new"
        shutil.copytree(REPO / "modbot", new / "modbot", ignore=shutil.ignore_patterns("__pycache__"))
        return new

    def test_a_working_bot_passes(self):
        new = self.copy_bot()
        text = asyncio.run(engine.preflight(new))
        self.assertIn("PREFLIGHT-OK", text)

    def test_the_real_env_file_and_database_are_never_used(self):
        new = self.copy_bot()
        (self.root / ".env").write_text("DISCORD_TOKEN=x\nWEB_ENABLED=true\nWEB_PASSWORD=aaaaaaaaaaaa\nDATABASE_PATH=" + str(self.root / "real.db") + "\n")
        asyncio.run(engine.preflight(new))
        self.assertFalse((self.root / "real.db").exists())
        self.assertFalse(list(new.rglob("*.db")))

    def test_a_broken_bot_is_caught(self):
        new = self.copy_bot()
        with open(new / "modbot" / "cogs" / "ops.py", "a") as broken:
            broken.write("\nthis is not python (\n")
        with self.assertRaises(engine.UpdateError) as caught:
            asyncio.run(engine.preflight(new))
        self.assertIn("did not load", str(caught.exception))
        self.assertIn("nothing was changed", str(caught.exception))

    def test_a_missing_library_is_caught(self):
        new = self.copy_bot()
        with open(new / "modbot" / "cogs" / "ops.py", "a") as broken:
            broken.write("\nimport a_library_nobody_has_installed\n")
        with self.assertRaises(engine.UpdateError) as caught:
            asyncio.run(engine.preflight(new))
        self.assertIn("a_library_nobody_has_installed", str(caught.exception))


class GuardScriptTests(TempCase):
    """update-guard.sh: puts the old version back when a new one fails to start three times."""

    def setUp(self):
        super().setUp()
        shutil.copy(REPO / "update-guard.sh", self.project / "update-guard.sh")
        make_project(self.project)
        self.pending = self.updates / "pending"
        self.previous = self.updates / "previous"

    def prepare_update(self, tries="0"):
        self.previous.mkdir(parents=True)
        (self.previous / "main.py").write_text("print('the old one')\n")
        (self.previous / ".env").write_text("DISCORD_TOKEN=from-an-old-copy\n")  # must never be put back over the real one
        (self.project / "main.py").write_text("print('the broken new one')\n")
        self.pending.write_text(tries)

    def guard(self):
        return subprocess.run(["bash", str(self.project / "update-guard.sh")], cwd=self.root, capture_output=True, text=True, timeout=30)

    def test_nothing_to_do_without_an_update(self):
        before = snapshot(self.project)
        result = self.guard()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.project), before)

    def test_it_counts_the_starts(self):
        self.prepare_update()
        for expected in ("1", "2", "3"):
            self.assertEqual(self.guard().returncode, 0)
            self.assertEqual(self.pending.read_text().strip(), expected)
        self.assertEqual((self.project / "main.py").read_text(), "print('the broken new one')\n")

    def test_the_fourth_start_puts_the_old_version_back(self):
        self.prepare_update()
        for _ in range(3):
            self.guard()
        result = self.guard()
        self.assertEqual(result.returncode, 10)
        self.assertEqual((self.project / "main.py").read_text(), "print('the old one')\n")
        self.assertEqual((self.project / ".env").read_text(), "DISCORD_TOKEN=my-own-token\n")
        self.assertEqual((self.project / "data" / "modbot.db").read_text(), "my database")
        self.assertEqual((self.project / ".venv" / "keep.txt").read_text(), "libraries")
        self.assertFalse(self.pending.exists())
        self.assertIn("put back", (self.updates / "rolled-back.txt").read_text())
        self.assertEqual(self.guard().returncode, 0, "and it does not go on after that")

    def test_a_note_from_long_ago_is_ignored(self):
        self.prepare_update("5")
        old = time.time() - 3 * 3600
        os.utime(self.pending, (old, old))
        self.assertEqual(self.guard().returncode, 0)
        self.assertFalse(self.pending.exists())
        self.assertEqual((self.project / "main.py").read_text(), "print('the broken new one')\n")

    def test_a_garbled_note_counts_as_zero(self):
        self.prepare_update("banana")
        self.assertEqual(self.guard().returncode, 0)
        self.assertEqual(self.pending.read_text().strip(), "1")

    def test_without_the_earlier_files_it_never_undoes_anything(self):
        self.prepare_update("9")
        shutil.rmtree(self.previous)
        self.assertEqual(self.guard().returncode, 0)
        self.assertEqual((self.project / "main.py").read_text(), "print('the broken new one')\n")

    def test_the_start_script_runs_the_guard_but_not_for_a_setup_only_run(self):
        text = (REPO / "start-bot.sh").read_text()
        self.assertIn('[ "$SETUP_ONLY" = 0 ] && [ -f update-guard.sh ]', text)
        self.assertIn("bash update-guard.sh", text)
        self.assertIn('exec bash "$(readlink -f "$0")" "$@"', text)
        self.assertLess(text.index("update-guard.sh"), text.index("Find Python 3.10"), "the guard must run before anything else is set up")
        for script in ("start-bot.sh", "update-guard.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", str(REPO / script)], capture_output=True).returncode, 0, script)
            self.assertNotIn(b"\r", (REPO / script).read_bytes(), script)


if __name__ == "__main__":
    unittest.main()
