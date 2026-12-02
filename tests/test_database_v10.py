"""The tables added in version 10."""

import time
import unittest

import pytest

pytest.importorskip("aiosqlite")

from modbot.database import Database  # noqa: E402
from modbot import database_v10  # noqa: E402


class V10Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()


class NetBanTests(V10Case):
    async def test_add_get_remove(self):
        self.assertTrue(await self.db.netban_add(5, "scammer", 1, 2))
        found = await self.db.netban_get(5)
        self.assertEqual((found.user_id, found.reason, found.source_guild_id, found.added_by), (5, "scammer", 1, 2))
        self.assertEqual(await self.db.netban_count(), 1)
        self.assertTrue(await self.db.netban_remove(5))
        self.assertFalse(await self.db.netban_remove(5))
        self.assertIsNone(await self.db.netban_get(5))

    async def test_the_first_entry_is_kept(self):
        await self.db.netban_add(5, "first", 1)
        self.assertFalse(await self.db.netban_add(5, "second", 2))
        self.assertEqual((await self.db.netban_get(5)).reason, "first")

    async def test_listing_is_newest_first_and_paged(self):
        for n in range(30):
            await self.db.netban_add(100 + n, f"r{n}", 1)
        everyone = await self.db.netban_list(limit=200)
        self.assertEqual(len(everyone), 30)
        self.assertEqual(len(await self.db.netban_list(limit=10, offset=25)), 5)
        self.assertEqual(len(await self.db.netban_list(limit=-5)), 1)  # a silly limit is brought into range

    async def test_a_long_reason_is_cut(self):
        await self.db.netban_add(5, "x" * 2000, 1)
        self.assertEqual(len((await self.db.netban_get(5)).reason), 500)


class ModmailTests(V10Case):
    async def test_the_life_of_a_conversation(self):
        await self.db.modmail_open(900, guild_id=1, user_id=5)
        self.assertEqual(await self.db.modmail_for_user(5), [(900, 1)])
        self.assertEqual(await self.db.modmail_in_guild(1, 5), 900)
        self.assertIsNone(await self.db.modmail_in_guild(2, 5))
        self.assertEqual(await self.db.modmail_thread(900), (1, 5, "open"))
        self.assertEqual(await self.db.modmail_counts(1), (1, 0))
        self.assertTrue(await self.db.modmail_close(900))
        self.assertFalse(await self.db.modmail_close(900))  # closing twice does nothing
        self.assertEqual(await self.db.modmail_for_user(5), [])
        self.assertEqual(await self.db.modmail_thread(900), (1, 5, "closed"))
        self.assertEqual(await self.db.modmail_counts(1), (0, 1))
        self.assertIsNone(await self.db.modmail_thread(12345))

    async def test_a_person_can_talk_to_several_servers_newest_first(self):
        await self.db.modmail_open(900, 1, 5)
        await self.db._execute("UPDATE modmail SET created_at = created_at - 100 WHERE thread_id = 900")
        await self.db.modmail_open(901, 2, 5)
        self.assertEqual([thread for thread, _ in await self.db.modmail_for_user(5)], [901, 900])


class AppealTests(V10Case):
    async def test_the_life_of_an_appeal(self):
        appeal_id = await self.db.appeal_create(1, 5, 7, "please unban me")
        appeal = await self.db.appeal_get(appeal_id)
        self.assertEqual((appeal.guild_id, appeal.user_id, appeal.case_number, appeal.status), (1, 5, 7, "open"))
        self.assertEqual((await self.db.appeal_open_for(1, 5)).id, appeal_id)
        await self.db.appeal_set_message(appeal_id, 30, 31)
        self.assertEqual([a.id for a in await self.db.appeals_open()], [appeal_id])
        self.assertTrue(await self.db.appeal_decide(appeal_id, "denied", 9, "no"))
        self.assertFalse(await self.db.appeal_decide(appeal_id, "approved", 10))  # already decided: the second click loses
        decided = await self.db.appeal_get(appeal_id)
        self.assertEqual((decided.status, decided.decided_by, decided.note), ("denied", 9, "no"))
        self.assertIsNone(await self.db.appeal_open_for(1, 5))
        self.assertEqual((await self.db.appeal_last_denied(1, 5)).id, appeal_id)
        self.assertEqual(await self.db.appeal_counts(1), {"denied": 1})

    async def test_only_approved_or_denied_are_allowed(self):
        appeal_id = await self.db.appeal_create(1, 5, 0, "x")
        with self.assertRaises(ValueError):
            await self.db.appeal_decide(appeal_id, "maybe", 1)

    async def test_an_unknown_appeal_is_none(self):
        self.assertIsNone(await self.db.appeal_get(99))
        self.assertIsNone(await self.db.appeal_last_denied(1, 5))


class ErrorLogTests(V10Case):
    async def test_errors_are_kept_summed_up_and_capped(self):
        for _ in range(3):
            await self.db.error_add(1, "daily", "ValueError", "boom")
        await self.db.error_add(1, "work", "KeyError")
        summary = await self.db.errors_summary(0)
        self.assertEqual((summary[0]["command"], summary[0]["n"]), ("daily", 3))
        self.assertEqual(await self.db.errors_count(0), 4)
        self.assertEqual(await self.db.errors_count(int(time.time()) + 100), 0)
        self.assertEqual(len(await self.db.errors_recent(2)), 2)

    async def test_the_log_never_grows_past_its_limit(self):
        old = database_v10.MAX_ERRORS_KEPT
        database_v10.MAX_ERRORS_KEPT = 5
        try:
            for n in range(12):
                await self.db.error_add(1, f"c{n}", "E")
        finally:
            database_v10.MAX_ERRORS_KEPT = old
        rows = await self.db.errors_recent(100)
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["command"], "c11")


class HistoryTests(V10Case):
    async def test_history_is_newest_first_filtered_and_paged(self):
        for n in range(5):
            await self.db.history_add("setting", f"change {n}", "detail", "10.0.0.1")
        await self.db.history_add("login", "signed in")
        self.assertEqual((await self.db.history_list())[0]["summary"], "signed in")
        self.assertEqual(await self.db.history_count(), 6)
        self.assertEqual(await self.db.history_count("setting"), 5)
        self.assertEqual(len(await self.db.history_list(limit=2, offset=1, kind="setting")), 2)

    async def test_the_history_never_grows_past_its_limit(self):
        old = database_v10.MAX_HISTORY_KEPT
        database_v10.MAX_HISTORY_KEPT = 4
        try:
            for n in range(9):
                await self.db.history_add("x", str(n))
        finally:
            database_v10.MAX_HISTORY_KEPT = old
        self.assertEqual(await self.db.history_count(), 4)


class SampleTests(V10Case):
    async def test_samples_are_stored_listed_and_pruned(self):
        await self.db.sample_add(100, 50.5, 800, 4000, 10, 100, 0.5)
        await self.db.sample_add(200, None, None, None, None, None, None, 1)
        self.assertEqual([s["at"] for s in await self.db.samples_since(150)], [200])
        self.assertEqual((await self.db.samples_since(0))[1]["throttled"], 1)
        self.assertEqual(await self.db.samples_prune(150), 1)
        self.assertEqual(len(await self.db.samples_since(0)), 1)
        await self.db.sample_add(200, 60, 1, 2, 3, 4, 5)  # the same minute again replaces it
        self.assertEqual((await self.db.samples_since(0))[0]["temp_c"], 60)


class CaseSearchTests(V10Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.create_case(1, 5, 9, "warn", "spamming links")
        await self.db.create_case(1, 5, 9, "ban", "100% rude_words")
        await self.db.create_case(1, 6, 8, "warn", "off topic")
        await self.db.create_case(2, 5, 9, "warn", "other server")

    async def test_filters(self):
        cases, total = await self.db.search_cases(1)
        self.assertEqual((total, [c.case_number for c in cases]), (3, [3, 2, 1]))
        self.assertEqual((await self.db.search_cases(1, user_id=5))[1], 2)
        self.assertEqual((await self.db.search_cases(1, moderator_id=8))[1], 1)
        self.assertEqual((await self.db.search_cases(1, action="warn"))[1], 2)
        self.assertEqual((await self.db.search_cases(1, user_id=5, action="warn"))[1], 1)
        self.assertEqual((await self.db.search_cases(1, text="spam"))[1], 1)

    async def test_the_text_filter_takes_percent_and_underscore_literally(self):
        self.assertEqual((await self.db.search_cases(1, text="100%"))[1], 1)
        self.assertEqual((await self.db.search_cases(1, text="rude_"))[1], 1)
        self.assertEqual((await self.db.search_cases(1, text="%"))[1], 1)  # only the reason that really has a percent sign
        self.assertEqual((await self.db.search_cases(1, text="_"))[1], 1)

    async def test_paging_and_other_servers(self):
        cases, total = await self.db.search_cases(1, limit=2, offset=2)
        self.assertEqual((total, [c.case_number for c in cases]), (3, [1]))
        self.assertEqual((await self.db.search_cases(2))[1], 1)
        self.assertEqual((await self.db.search_cases(3))[1], 0)

    async def test_the_kinds_of_action(self):
        self.assertEqual(await self.db.case_actions(1), ["ban", "warn"])


if __name__ == "__main__":
    unittest.main()
