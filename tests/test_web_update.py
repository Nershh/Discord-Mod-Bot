"""The dashboard's Update page, run for real: upload a zip, read what it holds, install it, watch it, go back."""

import asyncio
import logging
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from aiohttp import FormData
from aiohttp.test_utils import TestClient

from modbot import update_engine as engine
from modbot import web
from test_web import WebCase
from update_helpers import OLD, make_project, make_zip, snapshot


class UpdateCase(WebCase):
    async def asyncSetUp(self):
        self.project_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.project_dir.cleanup)
        self.project = make_project(Path(self.project_dir.name))
        self.updates = self.project / "data" / "updates"
        await super().asyncSetUp()
        await self.login()
        self.watchdog = self.bot.get_cog("Watchdog")
        self.watchdog.supervised = True
        self.restart = unittest.mock.AsyncMock()
        self.watchdog.restart = self.restart
        self.calls = []

        async def installer(project, new_root):
            self.calls.append("installer")
            return "No new libraries are needed."

        async def checker(new_root):
            self.calls.append("checker")
            return "loaded 52 parts"

        self.dash.installer, self.dash.checker = installer, checker
        patcher = unittest.mock.patch.object(web, "RESTART_DELAY", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def dashboard_options(self):
        return {"project": self.project, "version": "9"}

    # ---- helpers

    def form(self, data, token, name="DiscordBot-v10.zip", first="csrf"):
        form = FormData()
        if first == "csrf" and token is not None:
            form.add_field("csrf", token)
        form.add_field("bundle", data, filename=name, content_type="application/zip")
        return form

    async def upload(self, data=None, token=True, name="DiscordBot-v10.zip", client=None):
        data = make_zip() if data is None else data
        csrf = await self.csrf(client) if token is True else token
        reply = await (client or self.client).post("/update/upload", data=self.form(data, csrf, name), allow_redirects=False)
        return reply, await reply.text()

    async def update_text(self):
        reply, text = await self.get("/update")
        self.assertEqual(reply.status, 200, text[:300])
        return text

    async def install(self, **form):
        reply, _ = await self.post("/update/apply", form)
        self.assertEqual(reply.status, 303)
        if reply.headers["Location"] == "/update/progress" and self.dash._job_task:
            await asyncio.wait_for(self.dash._job_task, 20)
        return reply

    async def wait_for_restart(self):
        for _ in range(200):
            if self.restart.called:
                return
            await asyncio.sleep(0.02)
        self.fail("the restart never came")

    def project_files(self):
        return {k: v for k, v in snapshot(self.project).items() if not k.startswith("data/updates")}


class PageTests(UpdateCase):
    async def test_the_page_offers_an_upload(self):
        text = await self.update_text()
        self.assertIn("The bot is running <strong>v9</strong>", text)
        self.assertRegex(text, r'<form[^>]*enctype="multipart/form-data"[^>]*action="/update/upload"|<form[^>]*action="/update/upload"[^>]*enctype="multipart/form-data"')
        self.assertIn('type="file"', text)
        self.assertIn("Drop the new DiscordBot-v….zip file here", text)
        self.assertIn('src="/static/update.js"', text)
        self.assertIn("What happens when you update", text)
        self.assertNotIn("Go back", text)  # nothing to go back to yet
        self.assertIn('href="/update"', text)  # in the menu

    async def test_the_script_is_served_and_allowed_by_the_page_policy(self):
        reply, text = await self.get("/static/update.js")
        self.assertEqual(reply.status, 200)
        self.assertIn("upload-form", text)
        self.assertIn("script-src 'self'", reply.headers["Content-Security-Policy"])

    async def test_not_offered_when_the_bot_was_started_by_hand(self):
        self.watchdog.supervised = False
        text = await self.update_text()
        self.assertIn("Updating isn&#x27;t available right now", text)
        self.assertIn("Raspberry Pi service", text)
        self.assertNotIn('type="file"', text)

    async def test_switched_off_with_a_setting(self):
        self.dash.updates_on = False
        text = await self.update_text()
        self.assertIn("switched off (WEB_UPDATES=false", text)
        self.assertNotIn('type="file"', text)
        reply, _ = await self.upload()
        self.assertEqual(reply.status, 303)
        self.assertIsNone(engine.load_staged(self.updates))
        self.assertIn("switched off", await self.update_text())

    async def test_the_version_shows_on_the_overview(self):
        _, text = await self.get("/")
        self.assertIn("The One and Only Bot v9", text)

    async def test_everything_needs_the_login(self):
        other = TestClient(self.server)
        await other.start_server()
        self.addAsyncCleanup(other.close)
        for path in ("/update", "/update/progress"):
            reply, _ = await self.get(path, other)
            self.assertEqual((reply.status, reply.headers["Location"]), (303, "/login"), path)
        reply = await other.post("/update/upload", data=self.form(make_zip(), "x"), allow_redirects=False)
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/login"))
        for path in ("/update/apply", "/update/undo", "/update/discard"):
            reply = await other.post(path, data={"csrf": "x"}, allow_redirects=False)
            self.assertEqual((reply.status, reply.headers["Location"]), (303, "/login"), path)
        self.assertIsNone(engine.load_staged(self.updates))


class UploadTests(UpdateCase):
    async def test_a_good_zip_is_checked_and_shown_and_nothing_changes(self):
        before = self.project_files()
        reply, _ = await self.upload()
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/update"))
        text = await self.update_text()
        self.assertIn("The zip was checked: it holds v10", text)
        self.assertIn("Ready to install: DiscordBot v10", text)
        self.assertIn("6 files", text)
        self.assertIn("Will replace: README.md, main.py, modbot, requirements.txt, start-bot.sh", text)
        self.assertIn("Left alone: your .env file", text)
        self.assertIn("Left out of the zip on purpose: .env, data", text)
        self.assertIn("DiscordBot-v10.zip", text)
        self.assertIn("Install v10 and restart", text)
        self.assertNotIn("Install it anyway", text)  # it IS newer
        self.assertEqual(self.project_files(), before)
        self.assertFalse((self.updates / "upload.zip.part").exists())

    async def test_the_checked_zip_stays_while_the_page_is_closed_and_opened(self):
        await self.upload()
        await self.update_text()
        self.assertIn("Ready to install", await self.update_text())

    async def test_what_is_not_a_zip_is_explained(self):
        reply, _ = await self.upload(b"just some words", name="notes.txt")
        self.assertEqual(reply.status, 303)
        text = await self.update_text()
        self.assertIn("That isn&#x27;t a zip file", text)
        self.assertNotIn("Ready to install", text)

    async def test_a_zip_that_tries_to_write_outside_is_refused(self):
        reply, _ = await self.upload(make_zip(extra=[("../../evil.py", "x")]))
        self.assertIn("unsafe path", await self.update_text())
        self.assertEqual(list(Path(self.project_dir.name).parent.glob("evil.py")), [])

    async def test_a_zip_that_is_not_the_bot_is_refused(self):
        await self.upload(make_zip(files={"hello.txt": "hi"}))
        self.assertIn("doesn&#x27;t look like the bot", await self.update_text())

    async def test_no_secret_number_no_upload(self):
        for token in ("wrong", ""):
            reply, _ = await self.upload(token=token)
            self.assertEqual(reply.status, 403, token)
        reply, _ = await self.upload(token=None)  # no csrf field at all: the file would be first
        self.assertEqual(reply.status, 403)
        self.assertIsNone(engine.load_staged(self.updates))

    async def test_the_secret_number_must_come_before_the_file(self):
        token = await self.csrf()
        form = FormData()
        form.add_field("bundle", make_zip(), filename="x.zip", content_type="application/zip")
        form.add_field("csrf", token)
        reply = await self.client.post("/update/upload", data=form, allow_redirects=False)
        self.assertEqual(reply.status, 403)
        self.assertIsNone(engine.load_staged(self.updates))

    async def test_an_upload_from_another_website_is_refused(self):
        token = await self.csrf()
        reply = await self.client.post("/update/upload", data=self.form(make_zip(), token), headers={"Origin": "http://evil.example"}, allow_redirects=False)
        self.assertEqual(reply.status, 403)
        self.assertIsNone(engine.load_staged(self.updates))

    async def test_something_that_is_not_an_upload_form_is_refused(self):
        token = await self.csrf()
        reply = await self.client.post("/update/upload", data={"csrf": token}, allow_redirects=False)
        self.assertEqual(reply.status, 400)

    async def test_a_form_without_a_file(self):
        token = await self.csrf()
        form = FormData(default_to_multipart=True)
        form.add_field("csrf", token)
        reply = await self.client.post("/update/upload", data=form, allow_redirects=False)
        self.assertEqual(reply.status, 303)
        self.assertIn("No file was chosen", await self.update_text())
        form = FormData()  # what a browser sends when nothing was chosen: a file part with an empty name
        form.add_field("csrf", token)
        form.add_field("bundle", b"", filename="", content_type="application/octet-stream")
        reply = await self.client.post("/update/upload", data=form, allow_redirects=False)
        self.assertEqual(reply.status, 303)
        self.assertIn("No file was chosen", await self.update_text())

    async def test_a_file_that_is_too_big_is_stopped_as_it_arrives(self):
        with unittest.mock.patch.object(engine, "MAX_ZIP_BYTES", 2000):
            reply, _ = await self.upload(b"x" * 100_000)
            self.assertEqual(reply.status, 303)
            self.assertIn("too big", await self.update_text())
        self.assertFalse((self.updates / "upload.zip.part").exists())
        self.assertIsNone(engine.load_staged(self.updates))

    async def test_a_second_upload_replaces_the_first(self):
        await self.upload(make_zip(version="10"))
        await self.upload(make_zip(version="11"), name="DiscordBot-v11.zip")
        self.assertIn("Ready to install: DiscordBot v11", await self.update_text())

    async def test_the_file_name_cannot_inject_html(self):
        await self.upload(name='<img src=x onerror=alert(1)>.zip')
        self.assertNotIn("<img src=x", await self.update_text())
        path = Path(self.project_dir.name) / "named.zip"  # and a name that arrives as it is written
        path.write_bytes(make_zip())
        engine.stage_zip(path, self.updates, '<img src=x onerror=alert(1)>.zip')
        text = await self.update_text()
        self.assertNotIn("<img src=x", text)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;.zip", text)

    async def test_a_zip_that_breaks_the_checker_says_so_without_the_details(self):
        with unittest.mock.patch.object(engine, "stage_zip", side_effect=RuntimeError("secret detail")), self.assertLogs("modbot.web", "ERROR"):
            await self.upload()
        text = await self.update_text()
        self.assertIn("Something went wrong while checking", text)
        self.assertNotIn("secret detail", text)

    async def test_same_or_older_versions_need_a_tick(self):
        await self.upload(make_zip(version="9"))
        text = await self.update_text()
        self.assertIn("the same version as", text)
        self.assertIn("Install it anyway", text)
        before = self.project_files()
        reply, _ = await self.post("/update/apply", {})
        self.assertEqual(reply.headers["Location"], "/update")
        self.assertIn("not a newer version", await self.update_text())
        self.assertEqual(self.project_files(), before)
        await self.upload(make_zip(version="8"))
        self.assertIn("older than", await self.update_text())

    async def test_throwing_it_away(self):
        await self.upload()
        reply, _ = await self.post("/update/discard")
        self.assertEqual(reply.status, 303)
        text = await self.update_text()
        self.assertIn("thrown away", text)
        self.assertNotIn("Ready to install", text)
        self.assertIsNone(engine.load_staged(self.updates))


class InstallTests(UpdateCase):
    async def test_the_whole_update(self):
        await self.upload()
        with self.assertLogs("modbot.web", "WARNING"):
            reply = await self.install()
            self.assertEqual(reply.headers["Location"], "/update/progress")
            await self.wait_for_restart()
        self.assertEqual(self.calls, ["installer", "checker"])
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")
        self.assertEqual((self.project / "modbot" / "__init__.py").read_text(), '__version__ = "10"\n')
        self.assertEqual((self.project / ".env").read_text(), "DISCORD_TOKEN=my-own-token\n")  # not the zip's
        self.assertEqual((self.project / "data" / "modbot.db").read_text(), "my database")
        self.assertEqual((self.project / "extra.txt").read_text(), OLD["extra.txt"])
        self.assertEqual((self.updates / "pending").read_text(), "0")
        self.assertEqual(engine.previous_info(self.updates)["version"], "9")
        args, kwargs = self.restart.call_args
        self.assertEqual((kwargs["code"], kwargs["reason"], kwargs["level"]), (0, "stop", logging.WARNING))
        self.assertIn("updated from the dashboard", args[0])

    async def test_the_progress_page_then_sends_you_to_the_waiting_page(self):
        await self.upload()
        with self.assertLogs("modbot.web", "WARNING"):
            await self.install()
        reply, _ = await self.get("/update/progress")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/restarting"))

    async def test_the_progress_page_while_it_runs(self):
        release = asyncio.Event()

        async def slow(project, new_root):
            await release.wait()
            return "done"

        self.dash.installer = slow
        await self.upload()
        with self.assertLogs("modbot.web", "WARNING"):
            await self.post("/update/apply", {})
            await asyncio.sleep(0.05)
            reply, text = await self.get("/update/progress")
            self.assertEqual(reply.status, 200)
            self.assertIn("Updating the bot", text)
            self.assertIn("Back up your data", text)
            self.assertIn('http-equiv="refresh"', text)
            self.assertIn("keep it open", text)
            self.assertEqual((await self.get("/update"))[0].headers["Location"], "/update/progress")  # while it runs, this is the page to look at
            self.assertEqual((await self.post("/update/apply", {}))[0].headers["Location"], "/update")  # nobody can start a second one
            self.assertIn("already running", (await self.get("/update/progress"))[1])
            self.assertEqual((await self.post("/update/undo", {}))[0].headers["Location"], "/update")
            release.set()
            await asyncio.wait_for(self.dash._job_task, 20)
            await self.wait_for_restart()
        self.assertEqual(self.restart.await_count, 1)

    async def test_a_new_version_that_does_not_load_changes_nothing(self):
        async def checker(new_root):
            raise engine.UpdateError("The new version did not load when I tried it, so nothing was changed. It said: ImportError: no such thing")

        self.dash.checker = checker
        await self.upload()
        before = self.project_files()
        with self.assertLogs("modbot.web", "ERROR"):
            await self.install()
        self.assertEqual(self.project_files(), before)
        _, text = await self.get("/update/progress")
        self.assertIn("did not load", text)
        self.assertIn("ImportError: no such thing", text)
        self.assertNotIn('http-equiv="refresh"', text)  # it stopped
        self.assertIn("Back to Update", text)
        await asyncio.sleep(0.1)
        self.restart.assert_not_called()
        self.assertFalse((self.updates / "pending").exists())
        self.assertIn("Ready to install", await self.update_text())  # the zip is still there

    async def test_the_data_is_backed_up_first(self):
        ops = self.bot.get_cog("Ops")
        made = unittest.mock.AsyncMock(return_value=unittest.mock.Mock(path=Path("modbot-2026-11-26.db")))
        with unittest.mock.patch.object(ops, "make_backup", made):
            await self.upload()
            with self.assertLogs("modbot.web", "WARNING"):
                await self.install()
        made.assert_awaited_once()
        self.assertEqual((self.project / "main.py").read_text(), "print('new')\n")

    async def test_a_backup_that_fails_stops_the_update(self):
        from modbot.cogs.ops import BackupError

        ops = self.bot.get_cog("Ops")
        before = None
        await self.upload()
        before = self.project_files()
        with unittest.mock.patch.object(ops, "make_backup", side_effect=BackupError("The disk is full.")), \
                unittest.mock.patch.object(ops, "backup_dir", return_value=Path(self.project_dir.name)), self.assertLogs("modbot.web", "ERROR"):
            await self.install()
        self.assertEqual(self.project_files(), before)
        _, text = await self.get("/update/progress")
        self.assertIn("The backup of your data didn&#x27;t work", text)
        self.assertIn("The disk is full", text)
        self.assertEqual(self.calls, [])  # nothing after the backup ran

    async def test_refused_when_the_bot_was_started_by_hand(self):
        await self.upload()
        self.watchdog.supervised = False
        before = self.project_files()
        reply, _ = await self.post("/update/apply", {})
        self.assertEqual(reply.headers["Location"], "/update")
        self.assertIn("Raspberry Pi service", await self.update_text())
        self.assertEqual(self.project_files(), before)
        self.assertIsNone(self.dash.job)

    async def test_a_forged_button_does_nothing(self):
        await self.upload()
        before = self.project_files()
        for path in ("/update/apply", "/update/undo", "/update/discard"):
            reply = await self.client.post(path, data={"csrf": "forged"}, allow_redirects=False)
            self.assertEqual(reply.status, 403, path)
        self.assertEqual(self.project_files(), before)
        self.assertIsNotNone(engine.load_staged(self.updates))
        self.assertIsNone(self.dash.job)

    async def test_the_old_version_can_be_put_back(self):
        await self.upload()
        with self.assertLogs("modbot.web", "WARNING"):
            await self.install()
            await self.wait_for_restart()
        self.restart.reset_mock()
        self.dash.job = None
        self.dash._restart_handle = None
        text = await self.update_text()
        self.assertIn("Before the last update it was v9", text)
        self.assertIn("Go back to v9 and restart", text)
        with self.assertLogs("modbot.web", "WARNING"):
            reply, _ = await self.post("/update/undo", {})
            self.assertEqual(reply.headers["Location"], "/update/progress")
            await asyncio.wait_for(self.dash._job_task, 20)
            await self.wait_for_restart()
        self.assertEqual((self.project / "main.py").read_text(), OLD["main.py"])
        self.assertEqual((self.project / ".env").read_text(), "DISCORD_TOKEN=my-own-token\n")
        self.assertIn("put back", self.restart.call_args.args[0])

    async def test_nothing_to_go_back_to(self):
        reply, _ = await self.post("/update/undo", {})
        self.assertEqual(reply.headers["Location"], "/update")
        self.assertIn("no earlier version", await self.update_text())

    async def test_the_note_after_an_automatic_undo_is_shown_once(self):
        self.updates.mkdir(parents=True)
        (self.updates / "rolled-back.txt").write_text("The update did not start properly 3 times in a row, so the version from before it was put back.")
        text = await self.update_text()
        self.assertIn("did not start properly 3 times", text)
        self.assertNotIn("did not start properly 3 times", await self.update_text())

    async def test_the_swap_that_fails_leaves_the_bot_as_it_was(self):
        await self.upload()
        before = self.project_files()
        with unittest.mock.patch.object(engine, "swap_in", side_effect=PermissionError(13, "Permission denied")), self.assertLogs("modbot.web", "ERROR"):
            await self.install()
        self.assertEqual(self.project_files(), before)
        _, text = await self.get("/update/progress")
        self.assertIn("put back as it was", text)
        await asyncio.sleep(0.1)
        self.restart.assert_not_called()


class StartCogTests(unittest.IsolatedAsyncioTestCase):
    """After an update the bot tells the start-up guard that it works, a minute after it is ready."""

    async def test_the_update_is_confirmed_once_the_bot_has_run_well(self):
        from types import SimpleNamespace

        from modbot.cogs import dashboard

        with tempfile.TemporaryDirectory() as folder:
            updates = engine.updates_dir(Path(folder))
            updates.mkdir(parents=True)
            (updates / "pending").write_text("1")

            async def ready():
                return None

            bot = SimpleNamespace(config=SimpleNamespace(web_enabled=False), wait_until_ready=ready)
            cog = dashboard.DashboardCog(bot)
            with unittest.mock.patch.object(dashboard, "PROJECT", Path(folder)), unittest.mock.patch.object(dashboard, "KEEP_UPDATE_AFTER", 0.05), \
                    self.assertLogs("modbot.cogs.dashboard", "INFO") as logs:
                await cog.cog_load()
                self.assertTrue((updates / "pending").exists(), "not yet: it has to run well first")
                await asyncio.wait_for(cog._confirm, 5)
            self.assertFalse((updates / "pending").exists())
            self.assertTrue(any("update is kept" in line for line in logs.output))
            await cog.cog_unload()

    async def test_a_bot_that_stops_early_does_not_confirm(self):
        from types import SimpleNamespace

        from modbot.cogs import dashboard

        with tempfile.TemporaryDirectory() as folder:
            updates = engine.updates_dir(Path(folder))
            updates.mkdir(parents=True)
            (updates / "pending").write_text("1")

            async def never():
                await asyncio.Event().wait()

            cog = dashboard.DashboardCog(SimpleNamespace(config=SimpleNamespace(web_enabled=False), wait_until_ready=never))
            with unittest.mock.patch.object(dashboard, "PROJECT", Path(folder)), self.assertLogs("modbot.cogs.dashboard", "WARNING"):
                await cog.cog_load()
            await cog.cog_unload()  # the bot closes before the minute is over
            self.assertTrue((updates / "pending").exists())


if __name__ == "__main__":
    unittest.main()
