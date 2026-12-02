"""The version-10 dashboard: case browser, history, Health, Backups and restore, Music, login alerts, the phone icon, the new settings groups."""

import asyncio
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from urllib.parse import parse_qsl
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from modbot import restore
from modbot import web_alerts, web_cases, web_charts, web_pages_more
from modbot import web_settings as settings
from modbot.cogs.sampler import Sampler
from modbot.utils import ModError
from modbot.web_more import describe_changes
from test_web import GUILD_ID, PASSWORD, WebCase

# --------------------------------------------------------------------------- the charts


class ChartTests(unittest.TestCase):
    def test_ticks_are_round_numbers_that_cover_the_range(self):
        self.assertEqual(web_charts.nice_ticks(0, 100), [0, 25, 50, 75, 100])
        ticks = web_charts.nice_ticks(20, 90)
        self.assertLessEqual(ticks[0], 20)
        self.assertGreaterEqual(ticks[-1], 90)
        self.assertEqual(web_charts.nice_ticks(5, 5)[0], 5)

    def test_too_many_points_are_averaged(self):
        points = [(float(i), float(i)) for i in range(1000)]
        small = web_charts.downsample(points, 100)
        self.assertLessEqual(len(small), 100)
        self.assertAlmostEqual(sum(v for _, v in small) / len(small), 499.5, delta=2)
        self.assertEqual(web_charts.downsample(points[:5], 100), points[:5])

    def test_a_chart_has_a_line_an_end_value_and_tooltips(self):
        now = 1_700_000_000.0
        points = [(now - 60 * (30 - i), 40.0 + i) for i in range(30)]
        svg = str(web_charts.line_chart(points, since=now - 3600, until=now, label="Temperature", unit=" °C", low=20, high=90, marks=((75, "hot"),)))
        self.assertIn("<svg", svg)
        self.assertIn('class="line"', svg)
        self.assertIn("69 °C", svg)  # the end value
        self.assertIn("<title>", svg)  # a tooltip on the points
        self.assertIn("hot", svg)
        self.assertNotIn("<script", svg)

    def test_a_hole_in_the_measurements_breaks_the_line(self):
        now = 1_700_000_000.0
        points = [(now - 7200 + 60 * i, 50.0) for i in range(10)] + [(now - 600 + 60 * i, 55.0) for i in range(10)]
        svg = str(web_charts.line_chart(points, since=now - 7200, until=now, label="x"))
        self.assertEqual(svg.count('class="line"'), 2)

    def test_no_points_says_so(self):
        self.assertIn("No measurements", str(web_charts.line_chart([], since=0, until=10, label="x")))

    def test_a_label_is_escaped(self):
        svg = str(web_charts.line_chart([(1.0, 1.0), (2.0, 2.0)], since=0, until=3, label='"><script>x</script>'))
        self.assertNotIn("<script>", svg)

    def test_the_table_view_groups_by_hour(self):
        html = str(web_charts.hourly_table([(3600.0 * 5 + 10, 10.0), (3600.0 * 5 + 20, 20.0)], unit="%"))
        self.assertIn("15%", html)
        self.assertIn("20%", html)


# --------------------------------------------------------------------------- the case filters and the spreadsheet


class CaseFilterTests(unittest.TestCase):
    def test_ids_and_mentions_are_understood(self):
        flt, problems = web_cases.parse_filter({"user": "<@123456789012345678>", "mod": "987654321098765432"}, ["ban"])
        self.assertEqual((flt.user_id, flt.moderator_id, problems), (123456789012345678, 987654321098765432, []))

    def test_nonsense_is_reported_and_ignored(self):
        flt, problems = web_cases.parse_filter({"user": "bob", "mod": "x", "action": "nuke", "page": "-3"}, ["ban"])
        self.assertEqual((flt.user_id, flt.moderator_id, flt.action, flt.page), (None, None, "", 1))
        self.assertEqual(len(problems), 2)

    def test_a_known_action_and_a_page_are_kept_and_text_is_cut(self):
        flt, _ = web_cases.parse_filter({"action": "ban", "page": "3", "q": "x" * 500}, ["ban"])
        self.assertEqual((flt.action, flt.page, len(flt.text)), ("ban", 3, 100))
        self.assertEqual(flt.offset, 2 * web_cases.PAGE_SIZE)

    def test_a_huge_page_number_is_limited(self):
        flt, _ = web_cases.parse_filter({"page": "9" * 40}, [])
        self.assertEqual(flt.page, 1)
        flt, _ = web_cases.parse_filter({"page": "99999999"[:6]}, [])
        self.assertLessEqual(flt.page, web_cases.MAX_PAGE)

    def test_the_query_round_trips(self):
        flt, _ = web_cases.parse_filter({"user": "123456789012345678", "action": "ban", "q": "a b&c", "page": "2"}, ["ban"])
        again, _ = web_cases.parse_filter(dict(parse_qsl(flt.query())), ["ban"])
        self.assertEqual((again.user_id, again.action, again.page, again.text), (flt.user_id, flt.action, flt.page, "a b&c"))
        self.assertEqual(web_cases.CaseFilter().query(), "")

    def test_page_count(self):
        self.assertEqual([web_cases.pages_for(n) for n in (0, 1, 25, 26, 51)], [1, 1, 1, 2, 3])


class CsvTests(unittest.TestCase):
    def test_a_cell_that_would_run_as_a_formula_is_made_plain_text(self):
        for bad in ("=HYPERLINK(\"http://x\")", "+1+1", "-2+3", "@SUM(A1)", "\tcmd", "\rcmd"):
            self.assertTrue(web_cases.csv_safe(bad).startswith("'"), bad)
        self.assertEqual(web_cases.csv_safe("spam"), "spam")
        self.assertEqual(web_cases.csv_safe(None), "")

    def test_the_file_has_a_header_a_byte_order_mark_and_safe_cells(self):
        case = SimpleNamespace(case_number=7, action="warn", user_id=111, moderator_id=222, reason="=cmd|' /C calc'!A0", created_at=1_700_000_000,
                               active=True, expires_at=None)
        text = web_cases.cases_csv([(case, "Ana", "+Mod")])
        self.assertTrue(text.startswith("﻿Case,Action,Member id"))
        self.assertIn("'=cmd", text)
        self.assertIn("'+Mod", text)
        self.assertIn("7,warn,111,Ana,222", text)


# --------------------------------------------------------------------------- restoring a backup


def make_database(path: Path, *, ours: bool = True, rows: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE cases (id INTEGER)" if ours else "CREATE TABLE other (id INTEGER)")
    if ours:
        connection.execute("CREATE TABLE guild_settings (id INTEGER)")
        connection.executemany("INSERT INTO cases VALUES (?)", [(i,) for i in range(rows)])
    connection.commit()
    connection.close()


def count_cases(path: Path) -> int:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    finally:
        connection.close()


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.data = Path(self.directory.name) / "data"
        self.db = str(self.data / "modbot.db")
        make_database(Path(self.db), rows=5)
        self.backup = self.data / "backups" / "modbot-2026-01-01_040000.db"
        make_database(self.backup, rows=2)

    def test_stage_then_apply_swaps_the_database_and_keeps_the_old_one(self):
        restore.stage(self.db, self.backup)
        self.assertTrue(restore.is_pending(self.db))
        message = restore.apply_pending(self.db, now=1_700_000_000)
        self.assertIn("put back", message)
        self.assertEqual(count_cases(Path(self.db)), 2)
        kept = list(self.data.glob("before-restore-*.db"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(count_cases(kept[0]), 5)
        self.assertFalse(restore.is_pending(self.db))

    def test_the_old_write_ahead_files_are_removed(self):
        for suffix in ("-wal", "-shm"):
            Path(self.db + suffix).write_bytes(b"junk")
        restore.stage(self.db, self.backup)
        restore.apply_pending(self.db)
        self.assertFalse(Path(self.db + "-wal").exists() or Path(self.db + "-shm").exists())

    def test_nothing_waiting_does_nothing(self):
        self.assertIsNone(restore.apply_pending(self.db))
        self.assertEqual(count_cases(Path(self.db)), 5)

    def test_a_damaged_or_foreign_file_is_refused_when_staging_and_when_applying(self):
        junk = self.data / "backups" / "modbot-2026-01-02_040000.db"
        junk.write_bytes(b"not a database at all" * 50)
        with self.assertRaises(restore.RestoreError):
            restore.stage(self.db, junk)
        foreign = self.data / "backups" / "modbot-2026-01-03_040000.db"
        make_database(foreign, ours=False)
        with self.assertRaises(restore.RestoreError):
            restore.stage(self.db, foreign)
        Path(self.db).with_name(restore.STAGED).write_bytes(b"corrupt" * 100)  # staged, then damaged before the restart
        message = restore.apply_pending(self.db)
        self.assertIn("not changed", message)
        self.assertEqual(count_cases(Path(self.db)), 5)
        self.assertFalse(restore.is_pending(self.db))

    def test_cancel(self):
        restore.stage(self.db, self.backup)
        self.assertTrue(restore.cancel(self.db))
        self.assertFalse(restore.cancel(self.db))
        self.assertEqual(count_cases(Path(self.db)), 5)

    def test_only_the_three_newest_safety_copies_are_kept(self):
        for i in range(5):
            restore.stage(self.db, self.backup)
            restore.apply_pending(self.db, now=1_700_000_000 + i * 100)
        self.assertEqual(len(list(self.data.glob("before-restore-*.db"))), restore.KEEP_SAFETY_COPIES)

    def test_a_memory_database_has_nothing_to_restore_into(self):
        self.assertIsNone(restore.staged_path(":memory:"))
        with self.assertRaises(restore.RestoreError):
            restore.stage(":memory:", self.backup)
        self.assertIsNone(restore.apply_pending(":memory:"))


# --------------------------------------------------------------------------- the pieces that need no web server


class ChangeDescriptionTests(unittest.TestCase):
    def test_changes_say_what_they_were_before_and_after(self):
        group = settings.BY_KEY["general"]
        before = {"modlog_channel": 22, "log_channel": 0, "welcome_channel": 0, "welcome_message": "", "autorole": 0, "dm_on_action": True, "warn_expiry_days": 30}
        after = {**before, "modlog_channel": 21, "dm_on_action": False, "welcome_message": "Hello there"}
        lines = describe_changes(group, before, after, {21: "#general", 22: "#mod-log"})
        self.assertIn("Mod-log channel: #mod-log → #general", lines)
        self.assertIn("Message people when they are punished: on → off", lines)
        self.assertIn("Welcome message: empty → Hello there", lines)
        self.assertEqual(len(lines), 3)

    def test_nothing_known_means_nothing_said(self):
        self.assertEqual(describe_changes(settings.BY_KEY["general"], None, {}, {}), [])


class AlertRulesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = {}
        self.db = SimpleNamespace(get_json=AsyncMock(side_effect=lambda g, k, d=None: self.store.get((g, k), d)),
                                  set_json=AsyncMock(side_effect=lambda g, k, v: self.store.__setitem__((g, k), v)))
        self.now = 1000.0
        self.owner = MagicMock()
        self.owner.send = AsyncMock()
        patcher = patch.object(web_alerts, "find_owner", AsyncMock(return_value=self.owner))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.alerts = web_alerts.LoginAlerts(SimpleNamespace(db=self.db), clock=lambda: self.now)

    async def settle(self):
        await asyncio.gather(*list(self.alerts._tasks))

    async def test_a_new_address_sends_one_message_and_is_then_known(self):
        self.assertTrue(await self.alerts.signed_in("10.0.0.5"))
        await self.settle()
        self.owner.send.assert_awaited_once()
        self.assertIn("10.0.0.5", self.owner.send.await_args.kwargs["embed"].description)
        self.assertFalse(await self.alerts.signed_in("10.0.0.5"))
        await self.settle()
        self.owner.send.assert_awaited_once()

    async def test_switched_off_still_remembers_but_says_nothing(self):
        self.alerts.enabled = False
        self.assertTrue(await self.alerts.signed_in("10.0.0.5"))
        self.assertFalse(self.alerts.locked_out("10.0.0.6"))
        await self.settle()
        self.owner.send.assert_not_awaited()
        self.assertIn("10.0.0.5", self.store[(0, web_alerts.KNOWN_KEY)])

    async def test_the_same_lockout_is_told_only_once_in_half_an_hour(self):
        self.assertTrue(self.alerts.locked_out("10.0.0.9"))
        self.assertFalse(self.alerts.locked_out("10.0.0.9"))
        self.now += web_alerts.SAME_ALERT_SECONDS + 1
        self.assertTrue(self.alerts.locked_out("10.0.0.9"))

    async def test_there_is_an_hourly_ceiling(self):
        sent = sum(1 for i in range(20) if self.alerts.locked_out(f"10.0.1.{i}"))
        self.assertEqual(sent, web_alerts.MAX_PER_HOUR)
        self.now += 3601
        self.assertTrue(self.alerts.locked_out("10.0.2.1"))

    async def test_only_the_last_addresses_are_remembered(self):
        for i in range(web_alerts.KEEP_ADDRESSES + 5):
            await self.alerts.signed_in(f"10.1.0.{i}")
        self.assertEqual(len(self.store[(0, web_alerts.KNOWN_KEY)]), web_alerts.KEEP_ADDRESSES)

    async def test_closed_private_messages_do_not_break_anything(self):
        import discord
        self.owner.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="x"), "closed")
        await self.alerts.signed_in("10.0.0.7")
        await self.settle()


def fake_engine():
    """Stands in for the computer-reading code the sampler uses. (The cog files are loaded again by every test bot, so the module the tests
    imported earlier is not the one named in sys.modules: the pretend is put where this class really looks.)"""
    return _Replace(Sampler.sample.__globals__)


class _Replace:
    def __init__(self, namespace):
        self.namespace, self.mock = namespace, MagicMock()

    def __enter__(self):
        self.old = self.namespace["engine"]
        self.namespace["engine"] = self.mock
        return self.mock

    def __exit__(self, *exc):
        self.namespace["engine"] = self.old


class SamplerTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_measurement_is_written_and_old_ones_pruned(self):
        db = SimpleNamespace(sample_add=AsyncMock(), samples_prune=AsyncMock())
        cog = Sampler(SimpleNamespace(db=db, config=SimpleNamespace(database_path=":memory:", web_enabled=True)))
        with fake_engine() as engine:
            engine.cpu_temperature.return_value = 51.5
            engine.system_memory.return_value = (2 * 1024 ** 3, 8 * 1024 ** 3)
            engine.load_average.return_value = (0.5, 0.4, 0.3)
            engine.disk_space.return_value = (30 * 1024 ** 3, 100 * 1024 ** 3)
            engine.power_state.return_value = (["the power supply is too weak"], [])
            self.assertTrue(await cog.sample(now=5000))
        args = db.sample_add.await_args.args
        self.assertEqual(args[0], 5000)
        self.assertEqual(args[1], 51.5)
        self.assertAlmostEqual(args[2], 2048)
        self.assertAlmostEqual(args[4], 70)  # GB in use
        self.assertEqual(args[-1], 1)  # the power problem is noted
        db.samples_prune.assert_awaited_once()

    async def test_a_computer_that_can_not_be_measured_writes_nothing(self):
        db = SimpleNamespace(sample_add=AsyncMock(), samples_prune=AsyncMock())
        cog = Sampler(SimpleNamespace(db=db, config=SimpleNamespace(database_path=":memory:", web_enabled=True)))
        with fake_engine() as engine:
            engine.cpu_temperature.return_value = None
            engine.system_memory.return_value = None
            engine.load_average.return_value = None
            self.assertFalse(await cog.sample())
        db.sample_add.assert_not_awaited()


# --------------------------------------------------------------------------- the website itself

NEW_PAGES = ("/music", "/health", "/backups", "/history", f"/servers/{GUILD_ID}/cases", f"/servers/{GUILD_ID}/cases.csv", "/backups/download?name=x",
             "/backups/restore?name=x")


class AccessTests(WebCase):
    async def test_the_new_pages_need_the_login(self):
        for path in NEW_PAGES:
            reply, _ = await self.get(path)
            self.assertEqual((reply.status, reply.headers.get("Location")), (303, "/login"), path)

    async def test_the_new_buttons_need_the_login(self):
        for path in ("/backups/restore", "/backups/cancel", f"/music/{GUILD_ID}/skip"):
            reply = await self.client.post(path, data={"csrf": "anything"}, allow_redirects=False)
            self.assertEqual((reply.status, reply.headers.get("Location")), (303, "/login"), path)

    async def test_the_new_buttons_need_the_secret_number(self):
        await self.login()
        for path in ("/backups/restore", "/backups/cancel", f"/music/{GUILD_ID}/skip"):
            reply, _ = await self.post(path, token=False)
            self.assertEqual(reply.status, 403, path)

    async def test_every_new_page_opens_when_signed_in(self):
        await self.login()
        for path in ("/music", "/health", "/backups", "/history", f"/servers/{GUILD_ID}/cases"):
            reply, text = await self.get(path)
            self.assertEqual(reply.status, 200, path)
            self.assertNotIn("Traceback", text)
        for path, name in (("/music", "Music"), ("/health", "Health"), ("/backups", "Backups"), ("/history", "History")):
            _, text = await self.get(path)
            self.assertRegex(text, rf'<a href="{path}"[^>]*aria-current="page"')


class PhoneIconTests(WebCase):
    async def test_the_manifest_and_icons_work_without_logging_in(self):
        reply, text = await self.get("/manifest.webmanifest")
        self.assertEqual(reply.status, 200)
        self.assertIn("application/manifest+json", reply.headers["Content-Type"])
        self.assertIn('"display": "standalone"', text)
        for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
            reply = await self.client.get(f"/static/{name}", allow_redirects=False)
            self.assertEqual((reply.status, reply.headers["Content-Type"]), (200, "image/png"), name)
            self.assertTrue((await reply.read()).startswith(b"\x89PNG"))

    async def test_the_pages_point_at_them_and_the_policy_allows_them(self):
        reply, text = await self.get("/login")
        self.assertIn('rel="manifest"', text)
        self.assertIn('rel="apple-touch-icon"', text)
        self.assertIn("manifest-src 'self'", reply.headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", reply.headers["Content-Security-Policy"])

    async def test_the_other_static_names_are_not_open(self):
        reply = await self.client.get("/static/secret.png", allow_redirects=False)
        self.assertEqual(reply.status, 303)


class CaseBrowserTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        db = self.bot.db
        await db.create_case(GUILD_ID, 111111111111111111, 222222222222222222, "warn", "spamming links")
        await db.create_case(GUILD_ID, 111111111111111111, 222222222222222222, "timeout", "=HYPERLINK(\"http://evil\")")
        await db.create_case(GUILD_ID, 333333333333333333, 222222222222222222, "ban", "raid <script>alert(1)</script>")
        await db.create_case(GUILD_ID + 1, 111111111111111111, 222222222222222222, "ban", "another server")
        await self.login()

    async def test_all_cases_of_this_server_only(self):
        _, text = await self.get(f"/servers/{GUILD_ID}/cases")
        self.assertIn("3 found", text)
        self.assertNotIn("another server", text)

    async def test_filters(self):
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?user=111111111111111111")
        self.assertIn("2 found", text)
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?action=ban")
        self.assertIn("1 found", text)
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?q=spamming")
        self.assertIn("1 found", text)
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?q=100%25")  # a percent sign is a character, not a wildcard
        self.assertIn("0 found", text)

    async def test_a_members_page_shows_their_totals(self):
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?user=111111111111111111")
        self.assertIn("Cases of user 111111111111111111", text)
        self.assertRegex(text, r"warn<span class=\"pill none\">1</span>")

    async def test_reasons_are_escaped(self):
        _, text = await self.get(f"/servers/{GUILD_ID}/cases")
        self.assertNotIn("<script>alert(1)", text)
        self.assertIn("&lt;script&gt;", text)

    async def test_a_bad_id_is_explained(self):
        reply, text = await self.get(f"/servers/{GUILD_ID}/cases?user=bob")
        self.assertEqual(reply.status, 200)
        self.assertIn("needs the number", text)
        self.assertIn("3 found", text)

    async def test_paging(self):
        for i in range(30):
            await self.bot.db.create_case(GUILD_ID, 444444444444444444, 222222222222222222, "note", f"n{i}")
        _, text = await self.get(f"/servers/{GUILD_ID}/cases")
        self.assertIn("Page 1 of 2", text)
        self.assertIn("Older →", text)
        _, text = await self.get(f"/servers/{GUILD_ID}/cases?page=2")
        self.assertIn("Page 2 of 2", text)
        reply, _ = await self.get(f"/servers/{GUILD_ID}/cases?page=99999")
        self.assertEqual(reply.status, 200)

    async def test_the_spreadsheet(self):
        reply, text = await self.get(f"/servers/{GUILD_ID}/cases.csv?user=111111111111111111")
        self.assertEqual(reply.status, 200)
        self.assertIn("text/csv", reply.headers["Content-Type"])
        self.assertIn(f'cases-{GUILD_ID}.csv', reply.headers["Content-Disposition"])
        self.assertEqual(reply.headers["Cache-Control"], "no-store")
        self.assertIn("'=HYPERLINK", text)
        self.assertNotIn(",=HYPERLINK", text)
        self.assertEqual(text.count("\n"), 3)  # a header and two cases
        _, history = await self.get("/history?kind=download")
        self.assertIn("Downloaded 2 case(s)", history)

    async def test_an_unknown_server_is_not_found(self):
        reply, _ = await self.get("/servers/5/cases")
        self.assertEqual(reply.status, 404)
        reply, _ = await self.get("/servers/5/cases.csv")
        self.assertEqual(reply.status, 404)


class HistoryTests(WebCase):
    async def test_signing_in_and_out_is_written_down(self):
        await self.login()
        await self.post("/logout")
        await self.login()
        _, text = await self.get("/history")
        self.assertIn("Signed in from", text)
        self.assertIn("Signed out", text)

    async def test_a_settings_change_shows_before_and_after(self):
        await self.login()
        form = {"modlog_channel": "21", "log_channel": "", "welcome_channel": "", "welcome_message": "", "autorole": "", "warn_expiry_days": "30"}
        reply, _ = await self.post(f"/servers/{GUILD_ID}/settings/general", form)
        self.assertEqual(reply.status, 303)
        _, text = await self.get("/history?kind=settings")
        self.assertIn("Test Server: Logs, welcome and warnings saved", text)
        self.assertIn("Mod-log channel: none → #general", text)
        self.assertIn("Message people when they are punished: on → off", text)

    async def test_a_lockout_is_written_down_and_alerted(self):
        owner = MagicMock()
        owner.send = AsyncMock()
        with patch.object(web_alerts, "find_owner", AsyncMock(return_value=owner)):
            for _ in range(5):
                await self.client.post("/login", data={"password": "wrong-wrong"}, allow_redirects=False)
            await asyncio.gather(*list(self.dash.alerts._tasks))
        await self.login_fails_now()
        owner.send.assert_awaited_once()
        self.assertIn("wrong passwords", owner.send.await_args.kwargs["embed"].title)

    async def login_fails_now(self):
        self.now += 1  # (the lock-out is still on: a good password does not get in)
        reply = await self.client.post("/login", data={"password": PASSWORD}, allow_redirects=False)
        self.assertEqual(reply.status, 429)
        self.dash.limiter._locked_until.clear()
        await self.login()
        _, text = await self.get("/history?kind=lockout")
        self.assertIn("Too many wrong passwords from", text)

    async def test_the_first_sign_in_from_an_address_alerts_the_owner(self):
        owner = MagicMock()
        owner.send = AsyncMock()
        with patch.object(web_alerts, "find_owner", AsyncMock(return_value=owner)):
            await self.login()
            await asyncio.gather(*list(self.dash.alerts._tasks))
            await self.post("/logout")
            await self.login()
            await asyncio.gather(*list(self.dash.alerts._tasks))
        owner.send.assert_awaited_once()
        self.assertIn("new address", owner.send.await_args.kwargs["embed"].title)

    async def test_filters_and_bad_values(self):
        await self.login()
        for query in ("?kind=nonsense", "?page=abc", "?page=-1", "?page=" + "9" * 30, "?kind=login&page=2"):
            reply, _ = await self.get("/history" + query)
            self.assertEqual(reply.status, 200, query)

    async def test_a_full_disk_does_not_stop_the_action(self):
        await self.login()
        with patch.object(self.bot.db, "history_add", AsyncMock(side_effect=RuntimeError("disk full"))):
            reply, _ = await self.post("/backup/now")
        self.assertEqual(reply.status, 303)


class HealthTests(WebCase):
    async def test_empty(self):
        await self.login()
        _, text = await self.get("/health")
        self.assertIn("No measurements yet", text)
        self.assertIn("None lately", text)

    async def test_with_measurements_and_errors(self):
        await self.login()
        now = int(time.time())
        for i in range(60):
            await self.bot.db.sample_add(now - 60 * (60 - i), 45.0 + i / 10, 1000 + i, 8000, 20.0, 100.0, 0.3 + i / 100, 1 if i == 5 else 0)
        await self.bot.db.error_add(GUILD_ID, "ban", "KeyError", "Traceback <b>x</b>")
        reply, text = await self.get("/health")
        self.assertEqual(reply.status, 200)
        self.assertEqual(text.count('class="chart"'), 4)
        self.assertIn("Processor temperature", text)
        self.assertIn("power or heat problem", text)
        self.assertIn("/ban", text)
        self.assertNotIn("<b>x</b>", text)
        for query in ("?range=7d", "?range=junk"):
            reply, _ = await self.get("/health" + query)
            self.assertEqual(reply.status, 200)


class BackupsCase(WebCase):
    file_database = True

    def dashboard_options(self):
        return {}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ops = self.bot.get_cog("Ops")
        self.folder = self.ops.backup_dir()
        await self.login()

    async def supervise(self, on=True):
        watchdog = self.bot.get_cog("Watchdog")
        patcher = patch.object(watchdog, "supervised", on)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_list_and_the_download(self):
        result = await self.ops.make_backup()
        _, text = await self.get("/backups")
        self.assertIn(result.path.name, text)
        reply = await self.client.get(f"/backups/download?name={result.path.name}", allow_redirects=False)
        self.assertEqual(reply.status, 200)
        self.assertIn("attachment", reply.headers["Content-Disposition"])
        self.assertTrue((await reply.read()).startswith(b"SQLite format 3"))
        _, history = await self.get("/history?kind=download")
        self.assertIn(f"Downloaded the backup {result.path.name}", history)

    async def test_the_backup_message_switch_is_on_by_itself_and_can_be_turned_off_and_on(self):
        _, text = await self.get("/backups")
        self.assertIn("Backup message to you: on", text)
        reply, _ = await self.post("/backups/dm", {"on": "0"})
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/backups"))
        self.assertFalse((await self.ops.dm_state())["on"])
        _, text = await self.get("/backups")
        self.assertIn("Backup message to you: off", text)
        self.assertIn("no longer sent", text)
        await self.post("/backups/dm", {"on": "1"})
        self.assertTrue((await self.ops.dm_state())["on"])
        _, history = await self.get("/history?kind=backup")
        self.assertIn("Backup message to the owner: off", history)
        self.assertIn("Backup message to the owner: on", history)

    async def test_the_backup_page_says_when_the_message_was_last_updated(self):
        await self.bot.db.set_json(0, "backup_dm", {"on": True, "sent_at": time.time() - 7300, "name": "modbot-2026-11-27_040000.db", "message_id": 5, "channel_id": 6})
        _, text = await self.get("/backups")
        self.assertIn("Last updated 2 h ago", text)

    async def test_the_switch_needs_the_sign_in_and_the_token(self):
        reply, _ = await self.post("/backups/dm", {"on": "0"}, token=False)
        self.assertEqual(reply.status, 403)
        self.assertTrue((await self.ops.dm_state())["on"])

    async def test_only_real_backup_names_can_be_downloaded(self):
        await self.ops.make_backup()
        (self.folder / "secret.txt").write_text("secret")
        for name in ("secret.txt", "../modbot.db", "..%2Fmodbot.db", "modbot-2026-01-01_000000.db", "", "modbot-2026-01-01_000000.db/../../.env",
                     "/etc/passwd", "modbot-2026-01-01_000000.db.partial"):
            reply, _ = await self.get(f"/backups/download?name={name}")
            self.assertEqual((reply.status, reply.headers.get("Location")), (303, "/backups"), name)

    async def test_without_the_service_the_page_says_why_restoring_is_not_possible(self):
        result = await self.ops.make_backup()
        _, text = await self.get("/backups")
        self.assertIn("Raspberry Pi service", text)
        self.assertNotIn("Restore…", text)
        reply, _ = await self.get(f"/backups/restore?name={result.path.name}")
        self.assertEqual(reply.headers["Location"], "/backups")
        reply, _ = await self.post("/backups/restore", {"name": result.path.name, "confirm": "RESTORE"})
        self.assertEqual(reply.headers["Location"], "/backups")
        self.assertFalse(restore.is_pending(str(self.bot.config.database_path)))

    async def test_the_confirmation_word_is_needed(self):
        await self.supervise()
        result = await self.ops.make_backup()
        _, text = await self.get(f"/backups/restore?name={result.path.name}")
        self.assertIn("Type RESTORE", text)
        with patch.object(self.dash, "_schedule_restart") as restart:
            for word in ("", "restore", "yes", "RESTORE please"):
                reply, _ = await self.post("/backups/restore", {"name": result.path.name, "confirm": word})
                self.assertIn("/backups/restore?name=", reply.headers["Location"], word)
            restart.assert_not_called()
        self.assertFalse(restore.is_pending(self.bot.config.database_path))

    async def test_restoring_stages_the_backup_makes_a_safety_backup_and_restarts(self):
        await self.supervise()
        chosen = await self.ops.make_backup(now=__import__("datetime").datetime(2026, 1, 1, 4, 0, 0))
        before = len(self.ops._listing(self.folder))
        with patch.object(self.dash, "_schedule_restart") as restart:
            reply, _ = await self.post("/backups/restore", {"name": chosen.path.name, "confirm": "RESTORE"})
        self.assertEqual(reply.headers["Location"], "/restarting")
        restart.assert_called_once()
        self.assertTrue(restore.is_pending(self.bot.config.database_path))
        self.assertEqual(len(self.ops._listing(self.folder)), before + 1)  # the safety backup of the data as it is now
        _, text = await self.get("/backups")
        self.assertIn("will be put back when the bot starts next", text)
        _, history = await self.get("/history?kind=restore")
        self.assertIn(chosen.path.name, history)

    async def test_a_failed_safety_backup_cancels_everything(self):
        await self.supervise()
        chosen = await self.ops.make_backup()
        with patch.object(self.dash, "_schedule_restart") as restart, patch.object(self.dash, "_backup_for_update", AsyncMock(side_effect=RuntimeError("full"))):
            reply, _ = await self.post("/backups/restore", {"name": chosen.path.name, "confirm": "RESTORE"})
        self.assertEqual(reply.headers["Location"], "/backups")
        restart.assert_not_called()
        self.assertFalse(restore.is_pending(self.bot.config.database_path))

    async def test_a_name_that_is_not_a_backup_is_refused(self):
        await self.supervise()
        with patch.object(self.dash, "_schedule_restart") as restart:
            reply, _ = await self.post("/backups/restore", {"name": "../modbot.db", "confirm": "RESTORE"})
        self.assertEqual(reply.headers["Location"], "/backups")
        restart.assert_not_called()

    async def test_cancel(self):
        await self.supervise()
        chosen = await self.ops.make_backup()
        restore.stage(self.bot.config.database_path, chosen.path)
        reply, _ = await self.post("/backups/cancel")
        self.assertEqual(reply.status, 303)
        self.assertFalse(restore.is_pending(self.bot.config.database_path))


class MusicTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.cog = self.bot.get_cog("Music")

    def player(self, **overrides):
        track = SimpleNamespace(label=lambda: "Artist – <b>Song</b>", requester_name="Ana", duration=200)
        waiting = [SimpleNamespace(label=lambda i=i: f"Next {i}") for i in range(12)]
        voice = SimpleNamespace(channel=SimpleNamespace(name="Music room"))
        player = SimpleNamespace(
            guild=self.guild, closed=False, volume=50, paused=False, voice=voice, queue=SimpleNamespace(current=track, pending=waiting, loop="off"),
            watch=SimpleNamespace(seconds=lambda: 65), pause=MagicMock(), resume=MagicMock(), skip=MagicMock(return_value=track),
            close=AsyncMock(), refresh=AsyncMock())
        for key, value in overrides.items():
            setattr(player, key, value)
        self.cog.players[GUILD_ID] = player
        self._set_volume = AsyncMock()
        patcher = patch.object(self.cog, "_set_volume", self._set_volume)
        patcher.start()
        self.addCleanup(patcher.stop)
        return player

    async def test_nothing_playing(self):
        _, text = await self.get("/music")
        self.assertIn("Nothing is playing", text)

    async def test_now_playing_and_the_queue(self):
        self.player()
        _, text = await self.get("/music")
        self.assertIn("Artist – &lt;b&gt;Song&lt;/b&gt;", text)
        self.assertIn("Music room", text)
        self.assertIn("1:05", text)
        self.assertIn("Next 0", text)
        self.assertNotIn("Next 8", text)
        self.assertIn("and 4 more", text)

    async def test_the_buttons(self):
        player = self.player()
        for action in ("pause", "resume", "skip", "stop"):
            reply, _ = await self.post(f"/music/{GUILD_ID}/{action}")
            self.assertEqual((reply.status, reply.headers["Location"]), (303, "/music"), action)
        player.pause.assert_called_once()
        player.resume.assert_called_once()
        player.skip.assert_called_once()
        player.close.assert_awaited_once()
        await self.post(f"/music/{GUILD_ID}/louder")
        await self.post(f"/music/{GUILD_ID}/quieter")
        self.assertEqual([call.args[1] for call in self._set_volume.await_args_list], [60, 40])
        _, history = await self.get("/history?kind=music")
        self.assertIn("Paused in Test Server", history)

    async def test_a_refusal_from_the_player_is_shown(self):
        self.player(pause=MagicMock(side_effect=ModError("It's already paused.")))
        reply, _ = await self.post(f"/music/{GUILD_ID}/pause")
        _, text = await self.get("/music")
        self.assertIn("It&#x27;s already paused.", text)

    async def test_unknown_actions_and_servers(self):
        self.player()
        reply, _ = await self.post(f"/music/{GUILD_ID}/explode")
        self.assertEqual(reply.status, 404)
        reply, _ = await self.post("/music/999/pause")
        self.assertEqual(reply.headers["Location"], "/music")
        reply, _ = await self.post("/music/abc/pause")
        self.assertEqual(reply.headers["Location"], "/music")


class NewSettingsTests(WebCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()

    async def save(self, group, data):
        return await self.post(f"/servers/{GUILD_ID}/settings/{group}", data)

    async def test_the_new_groups_are_on_the_server_page(self):
        text = await self.settings_page()
        for key in ("netban", "modmail", "appeals", "welcomepicture", "starboard"):
            self.assertIn(f'id="{key}"', text)

    async def test_netban(self):
        reply, _ = await self.save("netban", {"mode": "alert", "share": "on", "channel": "22"})
        self.assertEqual(reply.status, 303)
        config = await self.bot.get_cog("NetBan").config(GUILD_ID)
        self.assertEqual((config["mode"], config["share"], config["channel_id"]), ("alert", True, 22))
        reply, text = await self.save("netban", {"mode": "explode"})
        self.assertEqual(reply.status, 400)
        reply, _ = await self.save("netban", {"mode": "off", "channel": "999"})
        self.assertEqual(reply.status, 400)

    async def test_appeals_need_a_channel_to_be_switched_on(self):
        reply, text = await self.save("appeals", {"enabled": "on", "channel": "", "cooldown_days": "7"})
        self.assertEqual(reply.status, 400)
        self.assertIn("choose the channel", text)
        reply, _ = await self.save("appeals", {"enabled": "on", "channel": "22", "cooldown_days": "3"})
        self.assertEqual(reply.status, 303)
        config = await self.bot.get_cog("Appeals").config(GUILD_ID)
        self.assertEqual((config["enabled"], config["channel_id"], config["cooldown_days"]), (True, 22, 3))
        reply, _ = await self.save("appeals", {"enabled": "on", "channel": "22", "cooldown_days": "999"})
        self.assertEqual(reply.status, 400)

    async def test_the_appeals_server_link_is_checked_saved_and_removed(self):
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=555), expires_at=None))
        form = {"enabled": "on", "channel": "22", "cooldown_days": "3", "invite": "<discord.gg/abc123>"}
        reply, _ = await self.save("appeals", form)
        self.assertEqual(reply.status, 303)
        config = await self.bot.get_cog("Appeals").config(GUILD_ID)
        self.assertEqual((config["invite"], config["home_id"]), ("https://discord.gg/abc123", 555))
        _, page = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("not in that server yet", page)  # the bot is not in server 555: said in the confirmation
        self.assertIn(">https://discord.gg/abc123<", page)  # shown in its box on the server page
        self.bot.fetch_invite.reset_mock()
        reply, _ = await self.save("appeals", {**form, "invite": "https://discord.gg/abc123"})  # the same link again: Discord is not asked again
        self.assertEqual(reply.status, 303)
        self.bot.fetch_invite.assert_not_awaited()
        reply, _ = await self.save("appeals", {**form, "invite": ""})
        self.assertEqual((await self.bot.get_cog("Appeals").config(GUILD_ID))["invite"], "")

    async def test_a_wrong_appeals_link_is_refused_and_nothing_is_saved(self):
        await self.bot.get_cog("Appeals").save_config(GUILD_ID, {"enabled": True, "channel_id": 22, "cooldown_days": 3, "invite": "discord.gg/keep99"})
        self.bot.fetch_invite = AsyncMock(return_value=SimpleNamespace(guild=SimpleNamespace(id=GUILD_ID), expires_at=None))
        form = {"enabled": "on", "channel": "22", "cooldown_days": "9", "invite": "https://evil.example/x"}
        reply, text = await self.save("appeals", form)
        self.assertEqual(reply.status, 400)
        self.assertIn("look like a Discord invite", text)
        self.bot.fetch_invite.assert_not_awaited()
        reply, text = await self.save("appeals", {**form, "invite": "discord.gg/other77"})  # a link to this very server
        self.assertEqual(reply.status, 400)
        self.assertIn("different", text)
        config = await self.bot.get_cog("Appeals").config(GUILD_ID)
        self.assertEqual((config["invite"], config["cooldown_days"]), ("https://discord.gg/keep99", 3))

    async def test_modmail_needs_thread_permissions_and_keeps_its_blocked_list(self):
        await self.bot.db.set_json(GUILD_ID, "modmail", {"enabled": False, "channel_id": 0, "role_id": 0, "blocked": [77]})
        with patch("test_web.Perms.create_public_threads", False, create=True), patch("test_web.Perms.send_messages_in_threads", False, create=True):
            reply, text = await self.save("modmail", {"enabled": "on", "channel": "22", "role": "11"})
        self.assertEqual(reply.status, 400)  # a channel that doesn't allow threads
        self.assertIn("Create Public Threads", text)
        with patch("test_web.Perms.create_public_threads", True, create=True), patch("test_web.Perms.send_messages_in_threads", True, create=True):
            reply, _ = await self.save("modmail", {"enabled": "on", "channel": "22", "role": "11"})
        self.assertEqual(reply.status, 303)
        config = await self.bot.get_cog("Modmail").config(GUILD_ID)
        self.assertEqual((config["enabled"], config["channel_id"], config["role_id"], config["blocked"]), (True, 22, 11, [77]))

    async def test_the_welcome_picture(self):
        reply, _ = await self.save("welcomepicture", {"enabled": "on", "color": "5865F2"})
        self.assertEqual(reply.status, 303)
        card = await self.bot.get_cog("Welcome").card_settings(GUILD_ID)
        self.assertEqual(card, {"enabled": True, "accent": "#5865F2"})
        reply, text = await self.save("welcomepicture", {"enabled": "on", "color": "purple"})
        self.assertEqual(reply.status, 400)
        reply, _ = await self.save("welcomepicture", {"color": ""})
        self.assertEqual((await self.bot.get_cog("Welcome").card_settings(GUILD_ID))["enabled"], False)

    async def test_starboard_only_after_it_is_set_up(self):
        reply, text = await self.get(f"/servers/{GUILD_ID}")
        self.assertIn("/starboard setup", text)
        reply, _ = await self.save("starboard", {"threshold": "5", "reward": "10"})
        self.assertEqual(reply.status, 400)
        await self.bot.db.set_json(GUILD_ID, "starboard", {"channel_id": 23, "threshold": 3, "reward": 100, "posts": {"keep": 1}})
        reply, _ = await self.save("starboard", {"threshold": "5", "reward": "10"})
        self.assertEqual(reply.status, 303)
        config = await self.bot.db.get_json(GUILD_ID, "starboard")
        self.assertEqual((config["threshold"], config["reward"], config["channel_id"], config["posts"]), (5, 10, 23, {"keep": 1}))
        reply, _ = await self.save("starboard", {"threshold": "0", "reward": "10"})
        self.assertEqual(reply.status, 400)

    async def test_the_what_is_on_list_knows_the_new_features(self):
        await self.bot.db.set_json(GUILD_ID, "netban", {"mode": "off", "share": False, "channel_id": 0})
        await self.bot.db.set_json(GUILD_ID, "modmail", {"enabled": True})
        overview = dict(await settings.feature_overview(self.bot, GUILD_ID))
        self.assertEqual((overview["Shared ban list"], overview["Modmail"], overview["Ban appeals"]), ("off", "on", "not set up"))
        await self.bot.db.set_json(GUILD_ID, "netban", {"mode": "ban"})
        self.assertEqual(dict(await settings.feature_overview(self.bot, GUILD_ID))["Shared ban list"], "on")

    async def test_the_scam_rule_is_in_the_automod_table(self):
        text = await self.settings_page()
        self.assertIn("Scams and phishing", text)
        self.assertIn("scam_limit", text)


class TailscaleNameTests(unittest.TestCase):
    def test_tailscale_names_are_accepted_and_lookalikes_are_not(self):
        from modbot import web_engine as w
        self.assertTrue(w.host_allowed("botpi.tail1234.ts.net:8080"))
        self.assertTrue(w.host_allowed("100.101.102.103:8080"))
        self.assertFalse(w.host_allowed("botpi.tail1234.ts.net.evil.com"))
        self.assertFalse(w.host_allowed("ts.net.evil.com"))


class PageEscapingTests(unittest.TestCase):
    def test_names_in_the_new_pages_are_escaped(self):
        view = web_pages_more.BackupsView([web_pages_more.BackupLine("modbot-2026-01-01_040000.db", None, "1 KB")], True, "")
        self.assertNotIn("<script>", web_pages_more.backups_page(view, "tok"))
        guilds = [web_pages_more.MusicGuild(1, "<script>x</script>", "<b>t</b>", "<i>r</i>", False, 50, "off", "0:01", "3:00", ["<u>q</u>"], 1)]
        html = web_pages_more.music_page(guilds, "tok")
        self.assertNotIn("<script>x", html)
        self.assertNotIn("<b>t</b>", html)
        self.assertNotIn("<u>q</u>", html)


if __name__ == "__main__":
    unittest.main()
