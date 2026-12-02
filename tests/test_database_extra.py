"""Tests for the tables added in v4: inventory, tools, boosts, timed roles, the shop, quests, polls, the starboard,
birthdays, reminders, looking-for-group posts, trivia and database backups."""

import asyncio
import os
import sqlite3
import tempfile
import time
import unittest

from modbot.database import Database

G1, G2 = 1000, 2000
USER, OTHER = 11, 22


class DatabaseTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()


class InventoryTests(DatabaseTestCase):
    async def test_items_add_up_and_are_kept_per_member_and_server(self):
        self.assertEqual(await self.db.inv_add(G1, USER, "fish", 2), 2)
        self.assertEqual(await self.db.inv_add(G1, USER, "fish", 3), 5)
        await self.db.inv_add(G1, OTHER, "fish", 1)
        await self.db.inv_add(G2, USER, "fish", 7)
        self.assertEqual(await self.db.inv_count(G1, USER, "fish"), 5)
        self.assertEqual(await self.db.inv_count(G1, OTHER, "fish"), 1)
        self.assertEqual(await self.db.inv_count(G2, USER, "fish"), 7)
        self.assertEqual(await self.db.inv_count(G1, USER, "gold"), 0)

    async def test_adding_zero_or_less_changes_nothing(self):
        await self.db.inv_add(G1, USER, "fish", 2)
        self.assertEqual(await self.db.inv_add(G1, USER, "fish", 0), 2)
        self.assertEqual(await self.db.inv_add(G1, USER, "fish", -5), 2)

    async def test_taking_is_all_or_nothing(self):
        await self.db.inv_add(G1, USER, "fish", 3)
        self.assertFalse(await self.db.inv_take(G1, USER, "fish", 4))
        self.assertEqual(await self.db.inv_count(G1, USER, "fish"), 3)
        self.assertTrue(await self.db.inv_take(G1, USER, "fish", 3))
        self.assertEqual(await self.db.inv_count(G1, USER, "fish"), 0)
        self.assertEqual(await self.db.inv_list(G1, USER), {})
        self.assertFalse(await self.db.inv_take(G1, USER, "fish", 1))
        self.assertFalse(await self.db.inv_take(G1, USER, "fish", 0))
        self.assertFalse(await self.db.inv_take(G1, USER, "fish", -1))

    async def test_two_sales_at_once_never_sell_the_same_item_twice(self):
        await self.db.inv_add(G1, USER, "fish", 5)
        results = await asyncio.gather(*(self.db.inv_take(G1, USER, "fish", 5) for _ in range(6)))
        self.assertEqual(results.count(True), 1)

    async def test_take_all_returns_how_many_there_were(self):
        await self.db.inv_add(G1, USER, "fish", 4)
        self.assertEqual(await self.db.inv_take_all(G1, USER, "fish"), 4)
        self.assertEqual(await self.db.inv_take_all(G1, USER, "fish"), 0)
        self.assertEqual(await self.db.inv_list(G1, USER), {})

    async def test_the_list_is_sorted_and_hides_empty_items(self):
        await self.db.inv_add(G1, USER, "gold", 1)
        await self.db.inv_add(G1, USER, "fish", 2)
        self.assertEqual(list(await self.db.inv_list(G1, USER)), ["fish", "gold"])


class ToolAndBoostTests(DatabaseTestCase):
    async def test_tools_start_at_tier_zero_and_can_be_raised(self):
        self.assertEqual(await self.db.tool_tier(G1, USER, "rod"), 0)
        await self.db.tool_set(G1, USER, "rod", 2)
        await self.db.tool_set(G1, USER, "pickaxe", 1)
        self.assertEqual(await self.db.tool_tier(G1, USER, "rod"), 2)
        self.assertEqual(await self.db.tools_get(G1, USER), {"rod": 2, "pickaxe": 1})
        self.assertEqual(await self.db.tool_tier(G2, USER, "rod"), 0)

    async def test_a_boost_starts_now_and_buying_more_adds_to_the_end(self):
        self.assertEqual(await self.db.boost_until(G1, USER), 0)
        first = await self.db.boost_extend(G1, USER, 3600, 1000)
        self.assertEqual(first, 4600)
        self.assertEqual(await self.db.boost_extend(G1, USER, 3600, 2000), 8200)
        self.assertEqual(await self.db.boost_until(G1, USER), 8200)

    async def test_an_old_boost_starts_again_from_now(self):
        await self.db.boost_extend(G1, USER, 60, 1000)
        self.assertEqual(await self.db.boost_extend(G1, USER, 60, 9000), 9060)


class TimedRoleTests(DatabaseTestCase):
    async def test_a_role_is_found_until_it_is_removed(self):
        await self.db.timed_role_set(G1, USER, 5, 1000)
        self.assertEqual(await self.db.timed_role_get(G1, USER, 5), 1000)
        await self.db.timed_role_set(G1, USER, 5, 2000)
        self.assertEqual(await self.db.timed_role_get(G1, USER, 5), 2000)
        self.assertTrue(await self.db.timed_role_delete(G1, USER, 5))
        self.assertFalse(await self.db.timed_role_delete(G1, USER, 5))
        self.assertIsNone(await self.db.timed_role_get(G1, USER, 5))

    async def test_only_roles_whose_time_is_up_are_due_oldest_first(self):
        await self.db.timed_role_set(G1, USER, 5, 3000)
        await self.db.timed_role_set(G1, OTHER, 6, 1000)
        await self.db.timed_role_set(G2, USER, 7, 9000)
        self.assertEqual(await self.db.timed_roles_due(500), [])
        self.assertEqual(await self.db.timed_roles_due(3000), [(G1, OTHER, 6), (G1, USER, 5)])


class ShopItemTests(DatabaseTestCase):
    async def test_items_are_listed_cheapest_first_and_kept_per_server(self):
        dear = await self.db.shop_add(G1, "Gold", "shiny", 900, 77, 0)
        cheap = await self.db.shop_add(G1, "Blue", "", 100, 78, 24)
        await self.db.shop_add(G2, "Other", "", 5, 79, 0)
        self.assertEqual([item.name for item in await self.db.shop_list(G1)], ["Blue", "Gold"])
        self.assertEqual((cheap.hours, dear.hours, dear.role_id, dear.price), (24, 0, 77, 900))
        self.assertEqual(await self.db.shop_get(G1, dear.id), dear)
        self.assertIsNone(await self.db.shop_get(G2, dear.id))

    async def test_names_are_unique_per_server_ignoring_capitals(self):
        self.assertIsNotNone(await self.db.shop_add(G1, "Gold", "", 10, 1, 0))
        self.assertIsNone(await self.db.shop_add(G1, "gOLD", "", 20, 2, 0))
        self.assertIsNotNone(await self.db.shop_add(G2, "Gold", "", 10, 1, 0))
        found = await self.db.shop_find(G1, "GOLD")
        self.assertEqual(found.name, "Gold")

    async def test_removing_an_item(self):
        item = await self.db.shop_add(G1, "Gold", "", 10, 1, 0)
        self.assertFalse(await self.db.shop_remove(G2, item.id))
        self.assertTrue(await self.db.shop_remove(G1, item.id))
        self.assertFalse(await self.db.shop_remove(G1, item.id))

    async def test_a_price_of_zero_is_refused(self):
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.shop_add(G1, "Free", "", 0, 1, 0)


class QuestTests(DatabaseTestCase):
    async def test_progress_counts_up_and_finishes_exactly_once(self):
        self.assertEqual(await self.db.quest_add(G1, USER, 5, "work", 1, 3), (1, False))
        self.assertEqual(await self.db.quest_add(G1, USER, 5, "work", 1, 3), (2, False))
        self.assertEqual(await self.db.quest_add(G1, USER, 5, "work", 1, 3), (3, True))
        self.assertEqual(await self.db.quest_add(G1, USER, 5, "work", 1, 3), (3, False))
        self.assertEqual(await self.db.quest_rows(G1, USER, 5), {"work": (3, True)})

    async def test_a_big_step_never_goes_past_the_target(self):
        self.assertEqual(await self.db.quest_add(G1, USER, 5, "messages", 50, 20), (20, True))

    async def test_days_members_and_servers_are_separate(self):
        await self.db.quest_add(G1, USER, 5, "work", 1, 3)
        self.assertEqual(await self.db.quest_rows(G1, USER, 6), {})
        self.assertEqual(await self.db.quest_rows(G1, OTHER, 5), {})
        self.assertEqual(await self.db.quest_rows(G2, USER, 5), {})

    async def test_two_steps_at_once_finish_the_quest_only_once(self):
        results = await asyncio.gather(*(self.db.quest_add(G1, USER, 5, "work", 1, 4) for _ in range(8)))
        self.assertEqual([done for _, done in results].count(True), 1)

    async def test_the_streak_grows_on_consecutive_days_and_resets_after_a_gap(self):
        self.assertEqual(await self.db.quest_streak(G1, USER), (0, 0))
        self.assertEqual(await self.db.quest_streak_record(G1, USER, 10), (1, True))
        self.assertEqual(await self.db.quest_streak_record(G1, USER, 10), (1, False))  # the same day again: no second bonus
        self.assertEqual(await self.db.quest_streak_record(G1, USER, 11), (2, True))
        self.assertEqual(await self.db.quest_streak_record(G1, USER, 12), (3, True))
        self.assertEqual(await self.db.quest_streak(G1, USER), (3, 12))
        self.assertEqual(await self.db.quest_streak_record(G1, USER, 15), (1, True))

    async def test_old_days_can_be_cleaned_up(self):
        await self.db.quest_add(G1, USER, 1, "work", 1, 3)
        await self.db.quest_add(G1, USER, 9, "work", 1, 3)
        self.assertEqual(await self.db.quest_prune(5), 1)
        self.assertEqual(await self.db.quest_rows(G1, USER, 1), {})
        self.assertEqual(len(await self.db.quest_rows(G1, USER, 9)), 1)


class PollTests(DatabaseTestCase):
    async def test_polls_and_suggestions_are_numbered_separately_per_server(self):
        a = await self.db.poll_create(G1, 5, "poll", USER, "Pizza?", ["Yes", "No"], 0)
        b = await self.db.poll_create(G1, 5, "poll", USER, "Cake?", ["Yes", "No"], 0)
        s = await self.db.poll_create(G1, 6, "suggestion", USER, "More emoji", ["👍", "👎"], 0)
        other = await self.db.poll_create(G2, 5, "poll", USER, "Tea?", ["Yes", "No"], 0)
        self.assertEqual((a.number, b.number, s.number, other.number), (1, 2, 1, 1))
        self.assertEqual(a.options, ["Yes", "No"])
        self.assertFalse(a.closed)

    async def test_finding_a_poll_by_message_and_by_number(self):
        poll = await self.db.poll_create(G1, 5, "poll", USER, "Pizza?", ["Yes", "No"], 0)
        await self.db.poll_set_message(poll.id, 555)
        self.assertEqual((await self.db.poll_by_message(555)).id, poll.id)
        self.assertEqual((await self.db.poll_by_number(G1, "poll", 1)).id, poll.id)
        self.assertIsNone(await self.db.poll_by_number(G2, "poll", 1))
        self.assertIsNone(await self.db.poll_by_message(556))

    async def test_a_vote_is_added_changed_and_removed(self):
        poll = await self.db.poll_create(G1, 5, "poll", USER, "Pizza?", ["Yes", "No", "Maybe"], 0)
        self.assertEqual(await self.db.poll_cast(poll.id, USER, 0), "added")
        self.assertEqual(await self.db.poll_cast(poll.id, OTHER, 0), "added")
        self.assertEqual(await self.db.poll_counts(poll.id, 3), [2, 0, 0])
        self.assertEqual(await self.db.poll_cast(poll.id, USER, 2), "changed")
        self.assertEqual(await self.db.poll_counts(poll.id, 3), [1, 0, 1])
        self.assertEqual(await self.db.poll_cast(poll.id, USER, 2), "removed")
        self.assertEqual(await self.db.poll_counts(poll.id, 3), [1, 0, 0])

    async def test_a_poll_closes_only_once_and_due_polls_are_found(self):
        soon = await self.db.poll_create(G1, 5, "poll", USER, "a", ["x", "y"], 1000)
        never = await self.db.poll_create(G1, 5, "suggestion", USER, "b", ["x", "y"], 0)
        later = await self.db.poll_create(G1, 5, "poll", USER, "c", ["x", "y"], 9000)
        self.assertEqual([p.id for p in await self.db.polls_due(2000)], [soon.id])
        self.assertTrue(await self.db.poll_close(soon.id))
        self.assertFalse(await self.db.poll_close(soon.id))
        self.assertEqual(await self.db.polls_due(2000), [])
        self.assertEqual({p.id for p in await self.db.polls_open(G1)}, {later.id})
        self.assertEqual({p.id for p in await self.db.polls_open(G1, "suggestion")}, {never.id})

    async def test_status_and_note_for_a_suggestion(self):
        poll = await self.db.poll_create(G1, 5, "suggestion", USER, "More emoji", ["👍", "👎"], 0)
        await self.db.poll_set_status(poll.id, "approved", "Good idea")
        fetched = await self.db.poll_get(poll.id)
        self.assertEqual((fetched.status, fetched.note), ("approved", "Good idea"))

    async def test_deleting_a_poll_removes_its_votes(self):
        poll = await self.db.poll_create(G1, 5, "poll", USER, "a", ["x", "y"], 0)
        await self.db.poll_cast(poll.id, USER, 0)
        await self.db.poll_delete(poll.id)
        self.assertIsNone(await self.db.poll_get(poll.id))
        self.assertEqual(await self.db.poll_counts(poll.id, 2), [0, 0])


class StarboardTests(DatabaseTestCase):
    async def test_a_post_is_saved_updated_and_found_by_its_copy(self):
        await self.db.star_save(G1, 100, 5, USER, 900, 3)
        post = await self.db.star_get(G1, 100)
        self.assertEqual((post.channel_id, post.author_id, post.star_message_id, post.stars, post.rewarded), (5, USER, 900, 3, False))
        await self.db.star_save(G1, 100, 5, USER, 900, 7)
        self.assertEqual((await self.db.star_get(G1, 100)).stars, 7)
        self.assertEqual((await self.db.star_by_copy(G1, 900)).message_id, 100)
        self.assertIsNone(await self.db.star_get(G2, 100))

    async def test_the_reward_is_claimed_once_and_survives_an_update(self):
        await self.db.star_save(G1, 100, 5, USER, 900, 3)
        self.assertTrue(await self.db.star_claim_reward(G1, 100))
        self.assertFalse(await self.db.star_claim_reward(G1, 100))
        await self.db.star_save(G1, 100, 5, USER, 900, 8)
        self.assertTrue((await self.db.star_get(G1, 100)).rewarded)


class BirthdayTests(DatabaseTestCase):
    async def test_set_change_and_remove(self):
        await self.db.bday_set(G1, USER, 3, 14)
        self.assertEqual(await self.db.bday_get(G1, USER), (3, 14))
        await self.db.bday_set(G1, USER, 12, 25)
        self.assertEqual(await self.db.bday_get(G1, USER), (12, 25))
        self.assertIsNone(await self.db.bday_get(G2, USER))
        self.assertTrue(await self.db.bday_remove(G1, USER))
        self.assertFalse(await self.db.bday_remove(G1, USER))

    async def test_everyone_is_listed_by_date(self):
        await self.db.bday_set(G1, USER, 12, 1)
        await self.db.bday_set(G1, OTHER, 2, 9)
        await self.db.bday_set(G2, 33, 1, 1)
        self.assertEqual(await self.db.bday_all(G1), [(OTHER, 2, 9), (USER, 12, 1)])


class ReminderTests(DatabaseTestCase):
    async def test_a_reminder_is_due_only_when_its_time_has_come(self):
        soon = await self.db.remind_add(G1, USER, 5, "tea", 1000)
        await self.db.remind_add(G1, USER, 5, "later", 9000)
        self.assertEqual([r.text for r in await self.db.remind_due(999)], [])
        self.assertEqual([r.id for r in await self.db.remind_due(1000)], [soon.id])

    async def test_a_reminder_can_be_claimed_only_once(self):
        reminder = await self.db.remind_add(G1, USER, 5, "tea", 1000)
        results = await asyncio.gather(*(self.db.remind_claim(reminder.id) for _ in range(4)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(await self.db.remind_due(5000), [])

    async def test_listing_and_cancelling_only_touch_your_own(self):
        mine = await self.db.remind_add(G1, USER, 5, "a", 3000)
        await self.db.remind_add(G1, USER, 5, "b", 2000)
        theirs = await self.db.remind_add(G1, OTHER, 5, "c", 1000)
        self.assertEqual([r.text for r in await self.db.remind_list(G1, USER)], ["b", "a"])
        self.assertFalse(await self.db.remind_cancel(G1, USER, theirs.id))
        self.assertTrue(await self.db.remind_cancel(G1, USER, mine.id))
        self.assertEqual([r.text for r in await self.db.remind_list(G1, USER)], ["b"])


class LfgTests(DatabaseTestCase):
    async def make(self, size=3):
        return await self.db.lfg_create(G1, 5, USER, "Minecraft", size, "chill", int(time.time()) + 3600)

    async def test_the_host_is_in_the_group_from_the_start(self):
        post = await self.make()
        self.assertEqual((post.members, post.status, post.size), ([USER], "open", 3))

    async def test_joining_leaving_and_filling_up(self):
        post = await self.make(size=2)
        self.assertEqual((await self.db.lfg_join(post.id, USER))[0], "already")
        result, joined = await self.db.lfg_join(post.id, OTHER)
        self.assertEqual((result, joined.members, joined.status), ("joined", [USER, OTHER], "full"))
        self.assertEqual((await self.db.lfg_join(post.id, 33))[0], "full")
        result, left = await self.db.lfg_leave(post.id, OTHER)
        self.assertEqual((result, left.members, left.status), ("left", [USER], "open"))
        self.assertEqual((await self.db.lfg_leave(post.id, OTHER))[0], "not_in")

    async def test_a_closed_group_takes_nobody(self):
        post = await self.make()
        self.assertTrue(await self.db.lfg_close(post.id))
        self.assertFalse(await self.db.lfg_close(post.id))
        self.assertEqual((await self.db.lfg_join(post.id, OTHER))[0], "closed")
        self.assertEqual((await self.db.lfg_leave(post.id, USER))[0], "closed")
        self.assertEqual((await self.db.lfg_join(9999, OTHER))[0], "missing")

    async def test_nobody_gets_the_last_seat_twice(self):
        post = await self.make(size=2)
        results = await asyncio.gather(*(self.db.lfg_join(post.id, 100 + i) for i in range(6)))
        self.assertEqual([r for r, _ in results].count("joined"), 1)
        self.assertEqual(len((await self.db.lfg_get(post.id)).members), 2)

    async def test_finding_by_message_and_which_are_due(self):
        post = await self.make()
        await self.db.lfg_set_message(post.id, 777)
        self.assertEqual((await self.db.lfg_by_message(777)).id, post.id)
        self.assertEqual(await self.db.lfg_due(int(time.time())), [])
        self.assertEqual([p.id for p in await self.db.lfg_due(int(time.time()) + 4000)], [post.id])
        await self.db.lfg_close(post.id)
        self.assertEqual(await self.db.lfg_due(int(time.time()) + 4000), [])


class TriviaTests(DatabaseTestCase):
    async def post(self, message_id=500, day=100, guild=G1):
        await self.db.trivia_add(guild, 7, message_id, "capital-of-france", day, ["Paris", "Rome", "Oslo"])

    async def test_a_question_is_kept_with_its_choices_in_the_order_shown(self):
        await self.post()
        found = await self.db.trivia_get(500)
        self.assertEqual(found["choices"], ["Paris", "Rome", "Oslo"])
        self.assertEqual((found["guild_id"], found["channel_id"], found["day"]), (G1, 7, 100))
        self.assertEqual(found["question"], "capital-of-france")
        self.assertFalse(found["closed"])

    async def test_an_unknown_question_is_none(self):
        self.assertIsNone(await self.db.trivia_get(404))

    async def test_only_the_first_answer_counts(self):
        await self.post()
        self.assertTrue(await self.db.trivia_answer(500, USER, 0, True))
        self.assertFalse(await self.db.trivia_answer(500, USER, 1, False))  # changing your mind is not allowed
        self.assertTrue(await self.db.trivia_answer(500, OTHER, 2, False))
        self.assertEqual(await self.db.trivia_totals(500), (2, 1))

    async def test_totals_start_at_zero(self):
        await self.post()
        self.assertEqual(await self.db.trivia_totals(500), (0, 0))

    async def test_answers_to_different_questions_are_separate(self):
        await self.post(500)
        await self.post(501)
        await self.db.trivia_answer(500, USER, 0, True)
        self.assertEqual(await self.db.trivia_totals(501), (0, 0))
        self.assertTrue(await self.db.trivia_answer(501, USER, 1, False))

    async def test_a_question_closes_only_once(self):
        await self.post()
        self.assertTrue(await self.db.trivia_close(500))
        self.assertFalse(await self.db.trivia_close(500))
        self.assertTrue((await self.db.trivia_get(500))["closed"])
        self.assertFalse(await self.db.trivia_close(404))

    async def test_pruning_removes_only_old_closed_questions_and_their_answers(self):
        await self.post(1, day=10)  # old and closed: goes
        await self.post(2, day=10)  # old but still open: stays
        await self.post(3, day=99)  # recent and closed: stays
        for message_id in (1, 2, 3):
            await self.db.trivia_answer(message_id, USER, 0, True)
        await self.db.trivia_close(1)
        await self.db.trivia_close(3)
        self.assertEqual(await self.db.trivia_prune(50), 1)
        self.assertIsNone(await self.db.trivia_get(1))
        self.assertEqual(await self.db.trivia_totals(1), (0, 0))
        self.assertIsNotNone(await self.db.trivia_get(2))
        self.assertIsNotNone(await self.db.trivia_get(3))
        self.assertEqual(await self.db.trivia_totals(3), (1, 1))
        self.assertEqual(await self.db.trivia_prune(50), 0)


class BackupTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_backup_is_a_complete_copy_that_opens_on_its_own(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(os.path.join(folder, "bot.db"))
            await db.connect()
            try:
                await db.eco_adjust(G1, USER, wallet=1234)
                await db.set_json(G1, "thing", {"a": 1})
                target = os.path.join(folder, "copy.db")
                await db.backup_to(target)
                await db.eco_adjust(G1, USER, wallet=1)  # changes after the backup are not in it
            finally:
                await db.close()
            copy = Database(target)
            await copy.connect()
            try:
                self.assertEqual((await copy.eco_get(G1, USER)).wallet, 1234)
                self.assertEqual(await copy.get_json(G1, "thing"), {"a": 1})
            finally:
                await copy.close()
            check = sqlite3.connect(target)
            try:
                self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                check.close()


if __name__ == "__main__":
    unittest.main()
