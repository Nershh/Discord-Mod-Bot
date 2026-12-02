import asyncio
import time
import unittest

from modbot.database import Database

G1, G2 = 1000, 2000
USER, OTHER, MOD = 11, 22, 99


class DatabaseTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()


class CaseTests(DatabaseTestCase):
    async def test_case_numbers_count_up_per_guild(self):
        first = await self.db.create_case(G1, USER, MOD, "warn", "a")
        second = await self.db.create_case(G1, USER, MOD, "kick", "b")
        other_guild = await self.db.create_case(G2, USER, MOD, "warn", "c")
        self.assertEqual((first.case_number, second.case_number, other_guild.case_number), (1, 2, 1))

    async def test_simultaneous_actions_never_share_a_case_number(self):
        cases = await asyncio.gather(*(self.db.create_case(G1, USER, MOD, "warn", str(i)) for i in range(25)))
        self.assertEqual(sorted(c.case_number for c in cases), list(range(1, 26)))

    async def test_case_round_trip_and_defaults(self):
        created = await self.db.create_case(G1, USER, MOD, "timeout", "spam", expires_at=int(time.time()) + 600)
        fetched = await self.db.get_case(G1, created.case_number)
        self.assertEqual(fetched, created)
        self.assertEqual((fetched.user_id, fetched.moderator_id, fetched.action, fetched.reason), (USER, MOD, "timeout", "spam"))
        self.assertTrue(fetched.active)
        self.assertIsNone(await self.db.get_case(G1, 999))
        self.assertIsNone(await self.db.get_case(G2, created.case_number))  # other server's case

    async def test_user_cases_are_newest_first_and_can_be_filtered(self):
        await self.db.create_case(G1, USER, MOD, "warn", "1")
        await self.db.create_case(G1, USER, MOD, "kick", "2")
        await self.db.create_case(G1, OTHER, MOD, "warn", "3")
        await self.db.create_case(G1, USER, MOD, "ban", "4")
        everything = await self.db.get_user_cases(G1, USER)
        self.assertEqual([c.reason for c in everything], ["4", "2", "1"])
        only_warns = await self.db.get_user_cases(G1, USER, actions=["warn", "ban"])
        self.assertEqual([c.reason for c in only_warns], ["4", "1"])

    async def test_update_reason_and_active_flag(self):
        case = await self.db.create_case(G1, USER, MOD, "warn", "old")
        self.assertTrue(await self.db.update_case_reason(G1, case.case_number, "new"))
        self.assertFalse(await self.db.update_case_reason(G1, 404, "x"))
        self.assertFalse(await self.db.update_case_reason(G2, case.case_number, "x"))  # wrong server
        self.assertTrue(await self.db.set_case_active(G1, case.case_number, False))
        fetched = await self.db.get_case(G1, case.case_number)
        self.assertEqual((fetched.reason, fetched.active), ("new", False))

    async def test_statistics(self):
        await self.db.create_case(G1, USER, MOD, "warn", "")
        await self.db.create_case(G1, USER, MOD, "warn", "")
        await self.db.create_case(G1, USER, 77, "ban", "")
        await self.db.create_case(G2, USER, MOD, "kick", "")
        self.assertEqual(await self.db.get_guild_stats(G1), {"warn": 2, "ban": 1})
        self.assertEqual(await self.db.get_moderator_stats(G1, MOD), {"warn": 2})
        self.assertEqual(await self.db.get_moderator_stats(G1, 12345), {})


class WarningTests(DatabaseTestCase):
    async def test_only_active_warnings_count(self):
        keep = await self.db.create_case(G1, USER, MOD, "warn", "keep")
        gone = await self.db.create_case(G1, USER, MOD, "warn", "gone")
        await self.db.create_case(G1, USER, MOD, "kick", "not a warning")
        await self.db.set_case_active(G1, gone.case_number, False)
        active = await self.db.get_user_warnings(G1, USER)
        self.assertEqual([c.case_number for c in active], [keep.case_number])
        everything = await self.db.get_user_warnings(G1, USER, only_active=False)
        self.assertEqual(len(everything), 2)
        self.assertEqual(await self.db.count_active_warnings(G1, USER), 1)

    async def test_expiry_cutoff_ignores_old_warnings(self):
        await self.db.create_case(G1, USER, MOD, "warn", "recent")
        old = await self.db.create_case(G1, USER, MOD, "warn", "old")
        await self.db.conn.execute("UPDATE cases SET created_at = ? WHERE id = ?", (int(time.time()) - 40 * 86400, old.id))
        await self.db.conn.commit()
        cutoff = int(time.time()) - 30 * 86400
        self.assertEqual(await self.db.count_active_warnings(G1, USER, since=cutoff), 1)
        self.assertEqual(await self.db.count_active_warnings(G1, USER), 2)

    async def test_clear_warnings_only_touches_that_users_active_warnings(self):
        await self.db.create_case(G1, USER, MOD, "warn", "")
        await self.db.create_case(G1, USER, MOD, "warn", "")
        await self.db.create_case(G1, OTHER, MOD, "warn", "")
        await self.db.create_case(G1, USER, MOD, "ban", "")
        self.assertEqual(await self.db.clear_warnings(G1, USER), 2)
        self.assertEqual(await self.db.clear_warnings(G1, USER), 0)  # nothing left to clear
        self.assertEqual(await self.db.count_active_warnings(G1, OTHER), 1)
        self.assertEqual(len(await self.db.get_user_cases(G1, USER, actions=["ban"])), 1)


class TempbanTests(DatabaseTestCase):
    async def test_only_expired_active_tempbans_are_due(self):
        now = int(time.time())
        due = await self.db.create_case(G1, USER, MOD, "tempban", "", expires_at=now - 5)
        await self.db.create_case(G1, OTHER, MOD, "tempban", "", expires_at=now + 3600)  # not yet
        await self.db.create_case(G1, 33, MOD, "timeout", "", expires_at=now - 5)  # a timeout, not a ban
        ended = await self.db.create_case(G1, 44, MOD, "tempban", "", expires_at=now - 5)
        await self.db.set_case_active(G1, ended.case_number, False)  # already lifted
        self.assertEqual([c.case_number for c in await self.db.due_tempbans(now)], [due.case_number])

    async def test_cancelling_tempbans_stops_them_being_lifted_later(self):
        now = int(time.time())
        await self.db.create_case(G1, USER, MOD, "tempban", "", expires_at=now - 5)
        await self.db.create_case(G1, OTHER, MOD, "tempban", "", expires_at=now - 5)
        self.assertEqual(await self.db.cancel_tempbans(G1, USER), 1)
        remaining = await self.db.due_tempbans(now)
        self.assertEqual([c.user_id for c in remaining], [OTHER])


class NoteTests(DatabaseTestCase):
    async def test_notes_add_list_delete(self):
        first = await self.db.add_note(G1, USER, MOD, "likes to argue")
        second = await self.db.add_note(G1, USER, MOD, "apologised")
        await self.db.add_note(G1, OTHER, MOD, "unrelated")
        notes = await self.db.get_notes(G1, USER)
        self.assertEqual([n.content for n in notes], ["apologised", "likes to argue"])  # newest first
        self.assertFalse(await self.db.delete_note(G2, first.id))  # can't delete another server's note
        self.assertTrue(await self.db.delete_note(G1, first.id))
        self.assertFalse(await self.db.delete_note(G1, first.id))
        self.assertEqual([n.id for n in await self.db.get_notes(G1, USER)], [second.id])


class ThresholdTests(DatabaseTestCase):
    async def test_set_replace_list_remove(self):
        await self.db.set_threshold(G1, 3, "timeout", 3600)
        await self.db.set_threshold(G1, 5, "ban", None)
        await self.db.set_threshold(G1, 3, "kick", None)  # replaces the 3-warning entry
        listed = await self.db.list_thresholds(G1)
        self.assertEqual([(t.warn_count, t.action, t.duration) for t in listed], [(3, "kick", None), (5, "ban", None)])
        self.assertEqual((await self.db.get_threshold(G1, 5)).action, "ban")
        self.assertIsNone(await self.db.get_threshold(G1, 4))
        self.assertTrue(await self.db.remove_threshold(G1, 3))
        self.assertFalse(await self.db.remove_threshold(G1, 3))
        self.assertEqual(await self.db.list_thresholds(G2), [])


class SettingsTests(DatabaseTestCase):
    async def test_defaults(self):
        settings = await self.db.get_settings(G1)
        self.assertEqual(settings["dm_on_action"], 1)
        self.assertEqual(settings["warn_expiry_days"], 0)
        self.assertIsNone(settings["modlog_channel_id"])

    async def test_update_is_visible_immediately_and_isolated_per_guild(self):
        await self.db.get_settings(G1)  # populate the cache first
        await self.db.update_settings(G1, modlog_channel_id=555, dm_on_action=0)
        self.assertEqual((await self.db.get_settings(G1))["modlog_channel_id"], 555)
        self.assertEqual((await self.db.get_settings(G1))["dm_on_action"], 0)
        self.assertIsNone((await self.db.get_settings(G2))["modlog_channel_id"])

    async def test_a_setting_can_be_cleared_back_to_none(self):
        await self.db.update_settings(G1, welcome_channel_id=7)
        await self.db.update_settings(G1, welcome_channel_id=None)
        self.assertIsNone((await self.db.get_settings(G1))["welcome_channel_id"])

    async def test_unknown_setting_names_are_rejected(self):
        with self.assertRaises(ValueError):
            await self.db.update_settings(G1, not_a_column=1)
        with self.assertRaises(ValueError):
            await self.db.update_settings(G1, modlog_channel_id=5, drop_table=1)  # one bad name rejects the whole update
        self.assertIsNone((await self.db.get_settings(G1))["modlog_channel_id"])

    async def test_returned_settings_are_a_copy(self):
        settings = await self.db.get_settings(G1)
        settings["modlog_channel_id"] = 123
        self.assertIsNone((await self.db.get_settings(G1))["modlog_channel_id"])


class JsonConfigTests(DatabaseTestCase):
    async def test_round_trip_default_overwrite_delete(self):
        self.assertEqual(await self.db.get_json(G1, "automod", {"x": 1}), {"x": 1})
        self.assertIsNone(await self.db.get_json(G1, "automod"))
        await self.db.set_json(G1, "automod", {"enabled": True, "words": ["a", "b"]})
        await self.db.set_json(G1, "automod", {"enabled": False})
        self.assertEqual(await self.db.get_json(G1, "automod"), {"enabled": False})
        self.assertIsNone(await self.db.get_json(G2, "automod"))
        await self.db.delete_json(G1, "automod")
        self.assertIsNone(await self.db.get_json(G1, "automod"))

    async def test_stores_scalars_and_lists(self):
        await self.db.set_json(G1, "raid_until", 1760000000.5)
        self.assertEqual(await self.db.get_json(G1, "raid_until"), 1760000000.5)

    async def test_guilds_with_key(self):
        await self.db.set_json(G1, "raid_until", 1)
        await self.db.set_json(G2, "raid_until", 2)
        await self.db.set_json(G2, "other", 3)
        self.assertEqual(sorted(await self.db.guilds_with_key("raid_until")), [G1, G2])
        self.assertEqual(await self.db.guilds_with_key("other"), [G2])
        self.assertEqual(await self.db.guilds_with_key("missing"), [])


class MuteTests(DatabaseTestCase):
    async def test_due_mutes_returns_only_expired_active_mutes(self):
        now = int(time.time())
        expired = await self.db.create_case(G1, USER, MOD, "mute", "a", expires_at=now - 5)
        await self.db.create_case(G1, OTHER, MOD, "mute", "still running", expires_at=now + 600)
        await self.db.create_case(G1, OTHER, MOD, "timeout", "not a mute", expires_at=now - 5)
        await self.db.set_case_active(G1, (await self.db.create_case(G1, 33, MOD, "mute", "lifted", expires_at=now - 5)).case_number, False)
        self.assertEqual([c.case_number for c in await self.db.due_mutes(now)], [expired.case_number])

    async def test_cancel_mutes_only_touches_that_member_in_that_server(self):
        now = int(time.time())
        await self.db.create_case(G1, USER, MOD, "mute", "a", expires_at=now + 600)
        await self.db.create_case(G1, OTHER, MOD, "mute", "b", expires_at=now + 600)
        await self.db.create_case(G2, USER, MOD, "mute", "c", expires_at=now + 600)
        self.assertEqual(await self.db.cancel_mutes(G1, USER), 1)
        self.assertEqual(await self.db.cancel_mutes(G1, USER), 0)  # nothing left to cancel
        self.assertIsNone(await self.db.get_active_mute(G1, USER, now))
        self.assertIsNotNone(await self.db.get_active_mute(G1, OTHER, now))
        self.assertIsNotNone(await self.db.get_active_mute(G2, USER, now))

    async def test_active_mute_lookup_ignores_expired_mutes_and_picks_the_newest(self):
        now = int(time.time())
        await self.db.create_case(G1, USER, MOD, "mute", "old", expires_at=now - 60)
        self.assertIsNone(await self.db.get_active_mute(G1, USER, now))
        await self.db.create_case(G1, USER, MOD, "mute", "first", expires_at=now + 100)
        newest = await self.db.create_case(G1, USER, MOD, "mute", "second", expires_at=now + 900)
        self.assertEqual((await self.db.get_active_mute(G1, USER, now)).case_number, newest.case_number)


class GiveawayTests(DatabaseTestCase):
    async def make(self, ends_at=None, winners=1, guild=G1, prize="Nitro"):
        return await self.db.create_giveaway(guild, 555, MOD, prize, winners, ends_at or int(time.time()) + 60)

    async def test_create_and_fetch_round_trip(self):
        created = await self.make(winners=3)
        self.assertEqual((created.guild_id, created.channel_id, created.host_id), (G1, 555, MOD))
        self.assertEqual((created.prize, created.winner_count, created.ended), ("Nitro", 3, False))
        self.assertIsNone(created.message_id)
        self.assertEqual(created.winners, [])
        await self.db.set_giveaway_message(created.id, 9001)
        fetched = await self.db.get_giveaway(G1, created.id)
        self.assertEqual(fetched.message_id, 9001)
        self.assertEqual((await self.db.get_giveaway_by_message(9001)).id, created.id)
        self.assertIsNone(await self.db.get_giveaway(G2, created.id))  # another server can't see it
        self.assertIsNone(await self.db.get_giveaway_by_message(1234))

    async def test_pressing_the_button_twice_enters_then_leaves(self):
        giveaway = await self.make()
        self.assertTrue(await self.db.toggle_giveaway_entry(giveaway.id, USER))
        self.assertTrue(await self.db.toggle_giveaway_entry(giveaway.id, OTHER))
        self.assertEqual(await self.db.count_giveaway_entries(giveaway.id), 2)
        self.assertEqual(await self.db.get_giveaway_entries(giveaway.id), sorted([USER, OTHER]))
        self.assertFalse(await self.db.toggle_giveaway_entry(giveaway.id, USER))
        self.assertEqual(await self.db.get_giveaway_entries(giveaway.id), [OTHER])

    async def test_simultaneous_clicks_by_one_person_leave_at_most_one_entry(self):
        giveaway = await self.make()
        await asyncio.gather(*(self.db.toggle_giveaway_entry(giveaway.id, USER) for _ in range(9)))
        self.assertLessEqual(await self.db.count_giveaway_entries(giveaway.id), 1)

    async def test_due_and_active_lists(self):
        now = int(time.time())
        late = await self.make(ends_at=now + 500)
        soon = await self.make(ends_at=now + 100)
        overdue = await self.make(ends_at=now - 5)
        elsewhere = await self.make(ends_at=now - 5, guild=G2)
        self.assertEqual({g.id for g in await self.db.due_giveaways(now)}, {overdue.id, elsewhere.id})
        self.assertEqual([g.id for g in await self.db.list_active_giveaways(G1)], [overdue.id, soon.id, late.id])
        self.assertEqual([g.id for g in await self.db.list_active_giveaways(G2)], [elsewhere.id])

    async def test_a_giveaway_can_only_be_ended_once(self):
        now = int(time.time())
        giveaway = await self.make(ends_at=now - 5)
        results = await asyncio.gather(*(self.db.claim_giveaway_end(giveaway.id) for _ in range(5)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(await self.db.due_giveaways(now), [])
        self.assertEqual(await self.db.list_active_giveaways(G1), [])
        self.assertTrue((await self.db.get_giveaway(G1, giveaway.id)).ended)

    async def test_winners_are_stored_in_order(self):
        giveaway = await self.make(winners=2)
        await self.db.set_giveaway_winners(giveaway.id, [33, 11])
        self.assertEqual((await self.db.get_giveaway(G1, giveaway.id)).winners, [33, 11])

    async def test_deleting_removes_the_giveaway_and_its_entries(self):
        giveaway = await self.make()
        await self.db.toggle_giveaway_entry(giveaway.id, USER)
        await self.db.delete_giveaway(giveaway.id)
        self.assertIsNone(await self.db.get_giveaway(G1, giveaway.id))
        self.assertEqual(await self.db.get_giveaway_entries(giveaway.id), [])


class VoiceRoomTests(DatabaseTestCase):
    async def test_rooms_can_be_added_listed_and_removed(self):
        await self.db.add_voice_room(10, G1, USER)
        await self.db.add_voice_room(20, G2, OTHER)
        rooms = {room.channel_id: room for room in await self.db.list_voice_rooms()}
        self.assertEqual((rooms[10].guild_id, rooms[10].owner_id), (G1, USER))
        self.assertEqual(set(rooms), {10, 20})
        await self.db.delete_voice_room(10)
        self.assertEqual([room.channel_id for room in await self.db.list_voice_rooms()], [20])

    async def test_ownership_can_be_transferred(self):
        await self.db.add_voice_room(10, G1, USER)
        self.assertTrue(await self.db.set_voice_room_owner(10, OTHER))
        self.assertEqual((await self.db.list_voice_rooms())[0].owner_id, OTHER)
        self.assertFalse(await self.db.set_voice_room_owner(404, OTHER))  # not a room we know

    async def test_adding_the_same_room_twice_keeps_one_row(self):
        await self.db.add_voice_room(10, G1, USER)
        await self.db.add_voice_room(10, G1, OTHER)
        rooms = await self.db.list_voice_rooms()
        self.assertEqual([(r.channel_id, r.owner_id) for r in rooms], [(10, OTHER)])


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_using_the_database_before_connecting_gives_a_clear_error(self):
        with self.assertRaises(RuntimeError):
            await Database(":memory:").get_settings(G1)

    async def test_data_survives_reopening_a_file_database(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "nested" / "bot.db")  # parent folder is created for us
            first = Database(path)
            await first.connect()
            await first.create_case(G1, USER, MOD, "warn", "persisted")
            await first.close()

            second = Database(path)
            await second.connect()
            self.assertEqual((await second.get_case(G1, 1)).reason, "persisted")
            await second.close()


# --------------------------------------------------------------------------- XP and levels


class XpTests(DatabaseTestCase):
    async def test_xp_adds_up_and_reports_before_and_after(self):
        self.assertIsNone(await self.db.xp_get(G1, USER))
        self.assertEqual(await self.db.xp_add(G1, USER, 20), (0, 20))
        self.assertEqual(await self.db.xp_add(G1, USER, 15), (20, 35))
        record = await self.db.xp_get(G1, USER)
        self.assertEqual((record.xp, record.messages, record.rewarded_level), (35, 2, 0))
        self.assertIsNone(await self.db.xp_get(G2, USER))  # another server

    async def test_simultaneous_xp_is_never_lost(self):
        await asyncio.gather(*(self.db.xp_add(G1, USER, 10) for _ in range(30)))
        self.assertEqual((await self.db.xp_get(G1, USER)).xp, 300)

    async def test_leaderboard_order_ties_and_paging(self):
        for user, xp in ((1, 50), (2, 300), (3, 300), (4, 10), (5, 0)):
            if xp:
                await self.db.xp_add(G1, user, xp)
        await self.db.xp_add(G2, 9, 9999)
        top = await self.db.xp_top(G1, 10)
        self.assertEqual([m.user_id for m in top], [2, 3, 1, 4])  # ties are ordered by user id
        self.assertEqual([m.user_id for m in await self.db.xp_top(G1, 2, offset=1)], [3, 1])
        self.assertEqual(await self.db.xp_count(G1), 4)
        self.assertEqual(await self.db.xp_count(G2), 1)

    async def test_rank_counts_people_ahead_and_ties_share_a_place(self):
        for user, xp in ((1, 50), (2, 300), (3, 300), (4, 10)):
            await self.db.xp_add(G1, user, xp)
        self.assertEqual([await self.db.xp_rank(G1, u) for u in (2, 3, 1, 4)], [1, 1, 3, 4])
        self.assertIsNone(await self.db.xp_rank(G1, 777))
        self.assertIsNone(await self.db.xp_rank(G2, 2))

    async def test_staff_set_marks_levels_as_already_paid_and_never_lowers_that(self):
        await self.db.xp_set(G1, USER, 5000, 12)
        record = await self.db.xp_get(G1, USER)
        self.assertEqual((record.xp, record.rewarded_level), (5000, 12))
        await self.db.xp_set(G1, USER, 100, 3)  # lowering a level must not make levels payable again
        record = await self.db.xp_get(G1, USER)
        self.assertEqual((record.xp, record.rewarded_level), (100, 12))
        await self.db.xp_set(G1, OTHER, -50, 0)
        self.assertEqual((await self.db.xp_get(G1, OTHER)).xp, 0)

    async def test_reset_clears_xp_but_not_what_was_already_paid(self):
        await self.db.xp_add(G1, USER, 500)
        await self.db.claim_level_rewards(G1, USER, 4, lambda old, new: 100)
        self.assertTrue(await self.db.xp_reset(G1, USER))
        record = await self.db.xp_get(G1, USER)
        self.assertEqual((record.xp, record.messages, record.rewarded_level), (0, 0, 4))
        self.assertFalse(await self.db.xp_reset(G1, 4242))

    async def test_level_coins_are_paid_once_into_the_wallet(self):
        await self.db.xp_add(G1, USER, 10)
        paid = await self.db.claim_level_rewards(G1, USER, 3, lambda old, new: (new - old) * 100)
        self.assertEqual(paid, (0, 300))
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 300)
        self.assertIsNone(await self.db.claim_level_rewards(G1, USER, 3, lambda old, new: 999))
        self.assertIsNone(await self.db.claim_level_rewards(G1, USER, 2, lambda old, new: 999))
        self.assertEqual(await self.db.claim_level_rewards(G1, USER, 5, lambda old, new: (new - old) * 100), (3, 200))
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 500)
        self.assertEqual((await self.db.xp_get(G1, USER)).rewarded_level, 5)

    async def test_level_coins_are_never_paid_twice_when_claims_overlap(self):
        await self.db.xp_add(G1, USER, 10)
        results = await asyncio.gather(*(self.db.claim_level_rewards(G1, USER, 7, lambda old, new: 50) for _ in range(12)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 50)

    async def test_nothing_is_paid_without_an_xp_record(self):
        self.assertIsNone(await self.db.claim_level_rewards(G1, USER, 3, lambda old, new: 100))
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 0)

    async def test_a_failing_reward_calculation_changes_nothing(self):
        await self.db.xp_add(G1, USER, 10)

        def broken(old, new):
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            await self.db.claim_level_rewards(G1, USER, 3, broken)
        self.assertEqual((await self.db.xp_get(G1, USER)).rewarded_level, 0)
        self.assertEqual(await self.db.claim_level_rewards(G1, USER, 3, lambda old, new: 10), (0, 10))  # lock was released

    async def test_levels_set_by_staff_pay_nothing_but_the_next_level_does(self):
        await self.db.xp_set(G1, USER, 9000, 20)
        self.assertIsNone(await self.db.claim_level_rewards(G1, USER, 20, lambda old, new: 999))
        self.assertEqual(await self.db.claim_level_rewards(G1, USER, 21, lambda old, new: (new - old) * 7), (20, 7))


# --------------------------------------------------------------------------- economy


class EconomyTests(DatabaseTestCase):
    async def test_a_new_account_starts_empty_and_is_per_server(self):
        account = await self.db.eco_get(G1, USER)
        self.assertEqual((account.wallet, account.bank, account.streak, account.total), (0, 0, 0, 0))
        await self.db.eco_adjust(G1, USER, wallet=50)
        self.assertEqual((await self.db.eco_get(G2, USER)).wallet, 0)

    async def test_adjust_adds_and_removes_but_never_goes_below_zero(self):
        self.assertEqual((await self.db.eco_adjust(G1, USER, wallet=100)).wallet, 100)
        self.assertEqual((await self.db.eco_adjust(G1, USER, wallet=-30)).wallet, 70)
        self.assertIsNone(await self.db.eco_adjust(G1, USER, wallet=-71))
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 70)
        moved = await self.db.eco_adjust(G1, USER, wallet=-70, bank=70)
        self.assertEqual((moved.wallet, moved.bank), (0, 70))
        self.assertIsNone(await self.db.eco_adjust(G1, USER, wallet=500, bank=-71))  # half-valid changes do nothing at all
        self.assertEqual(((await self.db.eco_get(G1, USER)).wallet, (await self.db.eco_get(G1, USER)).bank), (0, 70))

    async def test_two_commands_at_once_cannot_spend_the_same_coins(self):
        await self.db.eco_adjust(G1, USER, wallet=1000)
        results = await asyncio.gather(*(self.db.eco_adjust(G1, USER, wallet=-100) for _ in range(25)))
        self.assertEqual(sum(r is not None for r in results), 10)
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 0)

    async def test_the_database_itself_refuses_negative_balances(self):
        await self.db.eco_get(G1, USER)
        with self.assertRaises(Exception):  # noqa: B017 - sqlite3.IntegrityError or its async twin
            await self.db._execute("UPDATE eco_accounts SET wallet = -5 WHERE user_id = ?", (USER,))

    async def test_transfer_moves_coins_between_wallets(self):
        await self.db.eco_adjust(G1, USER, wallet=300)
        self.assertTrue(await self.db.eco_transfer(G1, USER, OTHER, 120))
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 180)
        self.assertEqual((await self.db.eco_get(G1, OTHER)).wallet, 120)

    async def test_transfer_refuses_bad_requests_and_changes_nothing(self):
        await self.db.eco_adjust(G1, USER, wallet=100)
        self.assertFalse(await self.db.eco_transfer(G1, USER, OTHER, 101))
        self.assertFalse(await self.db.eco_transfer(G1, USER, USER, 10))
        self.assertFalse(await self.db.eco_transfer(G1, USER, OTHER, 0))
        self.assertFalse(await self.db.eco_transfer(G1, USER, OTHER, -5))
        self.assertFalse(await self.db.eco_transfer(G1, 4040, OTHER, 5))  # no account at all
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 100)
        self.assertEqual((await self.db.eco_get(G1, OTHER)).wallet, 0)

    async def test_simultaneous_transfers_never_create_or_lose_coins(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        results = await asyncio.gather(*(self.db.eco_transfer(G1, USER, OTHER, 100) for _ in range(12)))
        self.assertEqual(sum(results), 5)
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet + (await self.db.eco_get(G1, OTHER)).wallet, 500)

    async def test_transfer_up_to_moves_what_the_sender_has(self):
        await self.db.eco_adjust(G1, USER, wallet=80)
        self.assertEqual(await self.db.eco_transfer_up_to(G1, USER, OTHER, 50), 50)
        self.assertEqual(await self.db.eco_transfer_up_to(G1, USER, OTHER, 500), 30)
        self.assertEqual(await self.db.eco_transfer_up_to(G1, USER, OTHER, 500), 0)
        self.assertEqual(await self.db.eco_transfer_up_to(G1, USER, USER, 5), 0)
        self.assertEqual(await self.db.eco_transfer_up_to(G1, 6060, OTHER, 5), 0)
        self.assertEqual((await self.db.eco_get(G1, OTHER)).wallet, 80)

    async def test_take_up_to_only_takes_what_is_there(self):
        await self.db.eco_adjust(G1, USER, wallet=40, bank=1000)
        self.assertEqual(await self.db.eco_take_up_to(G1, USER, 100), 40)
        account = await self.db.eco_get(G1, USER)
        self.assertEqual((account.wallet, account.bank), (0, 1000))  # the bank is safe
        self.assertEqual(await self.db.eco_take_up_to(G1, 5151, 10), 0)

    async def test_staff_removal_takes_the_wallet_first_then_the_bank(self):
        await self.db.eco_adjust(G1, USER, wallet=100, bank=400)
        self.assertEqual(await self.db.eco_take_total(G1, USER, 50), 50)
        self.assertEqual(await self.db.eco_take_total(G1, USER, 200), 200)
        account = await self.db.eco_get(G1, USER)
        self.assertEqual((account.wallet, account.bank), (0, 250))
        self.assertEqual(await self.db.eco_take_total(G1, USER, 10_000), 250)
        self.assertEqual((await self.db.eco_get(G1, USER)).total, 0)
        self.assertEqual(await self.db.eco_take_total(G1, 7171, 5), 0)

    async def test_staff_can_set_exact_amounts(self):
        account = await self.db.eco_set(G1, USER, wallet=500)
        self.assertEqual((account.wallet, account.bank), (500, 0))
        account = await self.db.eco_set(G1, USER, bank=250)
        self.assertEqual((account.wallet, account.bank), (500, 250))
        account = await self.db.eco_set(G1, USER, wallet=-9, bank=-9)
        self.assertEqual((account.wallet, account.bank), (0, 0))

    async def test_reset_wipes_the_account_and_its_cooldowns(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        await self.db.claim_cooldown(G1, USER, "work", 1000, 600)
        await self.db.eco_reset(G1, USER)
        self.assertEqual((await self.db.eco_get(G1, USER)).wallet, 0)
        self.assertEqual(await self.db.cooldown_left(G1, USER, "work", 1001), 0)

    async def test_daily_is_recorded_with_its_streak(self):
        account = await self.db.eco_record_daily(G1, USER, 225, 2, 5000)
        self.assertEqual((account.wallet, account.streak, account.last_daily), (225, 2, 5000))
        account = await self.db.eco_record_daily(G1, USER, 250, 3, 9000)
        self.assertEqual((account.wallet, account.streak), (475, 3))

    async def test_richest_list_counts_wallet_and_bank_together(self):
        await self.db.eco_adjust(G1, 1, wallet=100)
        await self.db.eco_adjust(G1, 2, wallet=10, bank=500)
        await self.db.eco_adjust(G1, 3, bank=90)
        await self.db.eco_get(G1, 4)  # an empty account is not listed
        await self.db.eco_adjust(G2, 5, wallet=99_999)
        top = await self.db.eco_top(G1, 10)
        self.assertEqual([a.user_id for a in top], [2, 1, 3])
        self.assertEqual([a.user_id for a in await self.db.eco_top(G1, 1, offset=1)], [1])
        self.assertEqual(await self.db.eco_count(G1), 3)
        self.assertEqual([await self.db.eco_rank(G1, u) for u in (2, 1, 3)], [1, 2, 3])
        self.assertIsNone(await self.db.eco_rank(G1, 4))


class CooldownTests(DatabaseTestCase):
    async def test_a_cooldown_blocks_until_it_runs_out(self):
        self.assertEqual(await self.db.claim_cooldown(G1, USER, "work", 1000, 600), 0)
        self.assertEqual(await self.db.claim_cooldown(G1, USER, "work", 1100, 600), 500)
        self.assertEqual(await self.db.claim_cooldown(G1, USER, "work", 1599, 600), 1)
        self.assertEqual(await self.db.claim_cooldown(G1, USER, "work", 1600, 600), 0)  # over exactly at the end time
        self.assertEqual(await self.db.cooldown_left(G1, USER, "work", 1700), 500)

    async def test_cooldowns_are_per_member_action_and_server(self):
        await self.db.claim_cooldown(G1, USER, "work", 1000, 600)
        self.assertEqual(await self.db.claim_cooldown(G1, USER, "rob", 1000, 600), 0)
        self.assertEqual(await self.db.claim_cooldown(G1, OTHER, "work", 1000, 600), 0)
        self.assertEqual(await self.db.claim_cooldown(G2, USER, "work", 1000, 600), 0)

    async def test_only_one_of_many_simultaneous_commands_gets_through(self):
        results = await asyncio.gather(*(self.db.claim_cooldown(G1, USER, "daily", 1000, 3600) for _ in range(15)))
        self.assertEqual(results.count(0), 1)
        self.assertTrue(all(r > 0 for r in results if r))

    async def test_set_clear_and_prune(self):
        await self.db.set_cooldown(G1, USER, "robbed", 2000)
        self.assertEqual(await self.db.cooldown_left(G1, USER, "robbed", 1500), 500)
        await self.db.set_cooldown(G1, USER, "robbed", 3000)  # replaces
        self.assertEqual(await self.db.cooldown_left(G1, USER, "robbed", 1500), 1500)
        await self.db.clear_cooldown(G1, USER, "robbed")
        self.assertEqual(await self.db.cooldown_left(G1, USER, "robbed", 1500), 0)
        await self.db.set_cooldown(G1, USER, "a", 100)
        await self.db.set_cooldown(G1, USER, "b", 9999)
        self.assertEqual(await self.db.prune_cooldowns(500), 1)
        self.assertEqual(await self.db.cooldown_left(G1, USER, "b", 500), 9499)
