"""Database tables added in v5. (More sections are added below as each feature is written.)"""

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


class AfkTests(DatabaseTestCase):
    async def test_set_replace_and_clear(self):
        await self.db.afk_set(G1, USER, "lunch", 100)
        await self.db.afk_set(G1, USER, "meeting", 200)
        self.assertEqual(await self.db.afk_all(), [(G1, USER, "meeting", 200)])
        self.assertTrue(await self.db.afk_clear(G1, USER))
        self.assertFalse(await self.db.afk_clear(G1, USER))
        self.assertEqual(await self.db.afk_all(), [])

    async def test_servers_are_separate(self):
        await self.db.afk_set(G1, USER, "a", 1)
        await self.db.afk_set(G2, USER, "b", 2)
        self.assertTrue(await self.db.afk_clear(G1, USER))
        self.assertEqual(await self.db.afk_all(), [(G2, USER, "b", 2)])


class StickyTests(DatabaseTestCase):
    async def test_set_keeps_the_message_until_the_text_changes_it_back_to_zero(self):
        await self.db.sticky_set(G1, 5, "rules")
        await self.db.sticky_set_message(G1, 5, 999)
        self.assertEqual(await self.db.sticky_get(G1, 5), ("rules", 999))
        await self.db.sticky_set(G1, 5, "new rules")  # a new text: the old message id is still the one to delete
        self.assertEqual(await self.db.sticky_get(G1, 5), ("new rules", 999))

    async def test_remove_says_what_the_last_message_was(self):
        self.assertIsNone(await self.db.sticky_remove(G1, 5))
        await self.db.sticky_set(G1, 5, "x")
        await self.db.sticky_set_message(G1, 5, 77)
        self.assertEqual(await self.db.sticky_remove(G1, 5), 77)
        self.assertIsNone(await self.db.sticky_get(G1, 5))

    async def test_listing_is_per_server(self):
        await self.db.sticky_set(G1, 5, "a")
        await self.db.sticky_set(G1, 6, "b")
        await self.db.sticky_set(G2, 7, "c")
        self.assertEqual(await self.db.sticky_list(G1), [(5, "a"), (6, "b")])
        self.assertEqual(len(await self.db.sticky_all()), 3)


class ScheduledPostTests(DatabaseTestCase):
    async def add(self, guild=G1, **kw):
        values = dict(channel_id=5, text="hello", hour=9, minute=0, repeat="daily", weekday=0, monthday=1, created_by=USER)
        values.update(kw)
        return await self.db.sched_add(guild, values["channel_id"], values["text"], values["hour"], values["minute"],
                                       values["repeat"], values["weekday"], values["monthday"], values["created_by"])

    async def test_add_list_count_and_remove(self):
        first, second = await self.add(), await self.add(text="two")
        self.assertNotEqual(first, second)
        self.assertEqual(await self.db.sched_count(G1), 2)
        self.assertEqual([p["text"] for p in await self.db.sched_list(G1)], ["hello", "two"])
        self.assertTrue(await self.db.sched_remove(G1, first))
        self.assertFalse(await self.db.sched_remove(G1, first))
        self.assertEqual(await self.db.sched_count(G1), 1)

    async def test_one_server_cannot_remove_anothers(self):
        post_id = await self.add(G1)
        self.assertFalse(await self.db.sched_remove(G2, post_id))
        self.assertEqual(await self.db.sched_count(G1), 1)

    async def test_a_run_is_claimed_only_once(self):
        post_id = await self.add()
        self.assertTrue(await self.db.sched_claim(post_id, "2026-11-08"))
        self.assertFalse(await self.db.sched_claim(post_id, "2026-11-08"))
        self.assertTrue(await self.db.sched_claim(post_id, "2026-11-09"))
        self.assertEqual((await self.db.sched_list(G1))[0]["last_key"], "2026-11-09")


class TimedRoleListTests(DatabaseTestCase):
    async def test_the_list_is_per_server_and_soonest_first(self):
        await self.db.timed_role_set(G1, USER, 7, 500)
        await self.db.timed_role_set(G1, OTHER, 8, 100)
        await self.db.timed_role_set(G2, USER, 9, 50)
        self.assertEqual(await self.db.timed_roles_in_guild(G1), [(OTHER, 8, 100), (USER, 7, 500)])


class DuelTests(DatabaseTestCase):
    async def setUp_pair(self, first=1000, second=1000, bet=100, kind="tictactoe"):
        await self.db.eco_adjust(G1, USER, wallet=first)
        await self.db.eco_adjust(G1, OTHER, wallet=second)
        return await self.db.duel_create(G1, 5, kind, USER, OTHER, bet)

    async def wallet(self, user, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def test_escrow_takes_the_bet_from_both(self):
        duel_id = await self.setUp_pair()
        self.assertEqual(await self.db.duel_escrow(duel_id), "ok")
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (900, 900))

    async def test_escrow_twice_takes_nothing_more(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_escrow(duel_id)
        self.assertEqual(await self.db.duel_escrow(duel_id), "gone")
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (900, 900))

    async def test_when_the_first_is_short_nobody_pays(self):
        duel_id = await self.setUp_pair(first=50)
        self.assertEqual(await self.db.duel_escrow(duel_id), "p1_short")
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (50, 1000))

    async def test_when_the_second_is_short_the_first_gets_nothing_taken(self):
        duel_id = await self.setUp_pair(second=99)
        self.assertEqual(await self.db.duel_escrow(duel_id), "p2_short")
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (1000, 99))
        # the failed attempt didn't use up the challenge: once they have the coins it can still go ahead
        await self.db.eco_adjust(G1, OTHER, wallet=1)
        self.assertEqual(await self.db.duel_escrow(duel_id), "ok")

    async def test_a_free_duel_moves_no_coins(self):
        duel_id = await self.setUp_pair(first=0, second=0, bet=0)
        self.assertEqual(await self.db.duel_escrow(duel_id), "ok")
        self.assertIsNotNone(await self.db.duel_finish(duel_id, USER))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (0, 0))

    async def test_the_winner_gets_both_bets_and_it_is_counted(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_escrow(duel_id)
        self.assertIsNotNone(await self.db.duel_finish(duel_id, OTHER))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (900, 1100))
        self.assertEqual(await self.db.duel_stats_get(G1, OTHER), {"wins": 1, "losses": 0, "draws": 0, "won_coins": 100})
        self.assertEqual(await self.db.duel_stats_get(G1, USER), {"wins": 0, "losses": 1, "draws": 0, "won_coins": 0})

    async def test_a_draw_gives_each_their_own_bet_back(self):
        duel_id = await self.setUp_pair(first=500, second=700, bet=250)
        await self.db.duel_escrow(duel_id)
        self.assertIsNotNone(await self.db.duel_finish(duel_id, None))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (500, 700))
        self.assertEqual((await self.db.duel_stats_get(G1, USER))["draws"], 1)
        self.assertEqual((await self.db.duel_stats_get(G1, OTHER))["draws"], 1)

    async def test_finishing_twice_pays_once(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_escrow(duel_id)
        self.assertIsNotNone(await self.db.duel_finish(duel_id, USER))
        self.assertIsNone(await self.db.duel_finish(duel_id, USER))
        self.assertIsNone(await self.db.duel_finish(duel_id, OTHER))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (1100, 900))
        self.assertEqual((await self.db.duel_stats_get(G1, USER))["wins"], 1)

    async def test_a_duel_that_never_took_the_bets_cannot_be_finished(self):
        duel_id = await self.setUp_pair()
        self.assertIsNone(await self.db.duel_finish(duel_id, USER))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (1000, 1000))

    async def test_a_stranger_cannot_be_named_the_winner_and_nothing_changes(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_escrow(duel_id)
        with self.assertRaises(ValueError):
            await self.db.duel_finish(duel_id, 999)
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (900, 900))
        self.assertIsNotNone(await self.db.duel_get(duel_id))  # still there to be settled properly
        self.assertIsNotNone(await self.db.duel_finish(duel_id, USER))

    async def test_cancel_only_works_before_the_bets_are_taken(self):
        first = await self.setUp_pair()
        self.assertTrue(await self.db.duel_cancel(first))
        self.assertFalse(await self.db.duel_cancel(first))
        second = await self.db.duel_create(G1, 5, "rps", USER, OTHER, 100)
        await self.db.duel_escrow(second)
        self.assertFalse(await self.db.duel_cancel(second))
        self.assertIsNotNone(await self.db.duel_get(second))
        self.assertEqual(await self.wallet(USER), 900)

    async def test_busy_covers_both_players_waiting_or_playing_and_one_server_only(self):
        self.assertFalse(await self.db.duel_busy(G1, USER))
        duel_id = await self.setUp_pair()
        self.assertTrue(await self.db.duel_busy(G1, USER))
        self.assertTrue(await self.db.duel_busy(G1, OTHER))
        self.assertFalse(await self.db.duel_busy(G2, USER))
        self.assertFalse(await self.db.duel_busy(G1, 777))
        await self.db.duel_cancel(duel_id)
        self.assertFalse(await self.db.duel_busy(G1, USER))

    async def test_refund_all_gives_back_only_the_bets_that_were_taken(self):
        taken = await self.setUp_pair()
        await self.db.duel_escrow(taken)
        await self.db.eco_adjust(G1, 33, wallet=500)
        await self.db.eco_adjust(G1, 44, wallet=500)
        waiting = await self.db.duel_create(G1, 6, "connect4", 33, 44, 200)
        refunded = await self.db.duel_refund_all()
        self.assertEqual(sorted(row["id"] for row in refunded), sorted([taken, waiting]))
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (1000, 1000))
        self.assertEqual((await self.wallet(33), await self.wallet(44)), (500, 500))
        self.assertEqual(await self.db.duel_refund_all(), [])  # nothing is given back twice
        self.assertFalse(await self.db.duel_busy(G1, USER))

    async def test_refund_all_in_every_server(self):
        await self.db.eco_adjust(G2, USER, wallet=300)
        await self.db.eco_adjust(G2, OTHER, wallet=300)
        duel_id = await self.db.duel_create(G2, 5, "rps", USER, OTHER, 300)
        await self.db.duel_escrow(duel_id)
        self.assertEqual(await self.wallet(USER, G2), 0)
        await self.db.duel_refund_all()
        self.assertEqual((await self.wallet(USER, G2), await self.wallet(OTHER, G2)), (300, 300))

    async def test_stats_are_per_server(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_escrow(duel_id)
        await self.db.duel_finish(duel_id, USER)
        self.assertEqual((await self.db.duel_stats_get(G2, USER))["wins"], 0)

    async def test_message_id_is_remembered(self):
        duel_id = await self.setUp_pair()
        await self.db.duel_set_message(duel_id, 4242)
        self.assertEqual((await self.db.duel_get(duel_id))["message_id"], 4242)

    async def test_a_negative_bet_is_refused_by_the_table(self):
        import sqlite3

        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.duel_create(G1, 5, "rps", USER, OTHER, -5)


class WordleDbTests(DatabaseTestCase):
    PRIZES = (0, 1000, 800, 600, 450, 350, 250)

    async def guess(self, word, *, solved=False, day=100, user=USER, guild=G1):
        return await self.db.wordle_submit(
            guild, user, day, word, solved=solved, max_guesses=6, prizes=self.PRIZES, bonus_per_day=25, bonus_cap=10
        )

    async def wallet(self, user=USER, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def test_the_salt_is_made_once_and_kept(self):
        first = await self.db.wordle_salt(G1, "aaa")
        self.assertEqual(first, "aaa")
        self.assertEqual(await self.db.wordle_salt(G1, "bbb"), "aaa")
        self.assertEqual(await self.db.wordle_salt(G2, "bbb"), "bbb")

    async def test_a_game_in_progress_is_remembered(self):
        self.assertIsNone(await self.db.wordle_state(G1, USER, 100))
        result = await self.guess("crane")
        self.assertEqual((result["done"], result["won"], result["repeat"], result["guesses"]), (False, False, False, ["crane"]))
        await self.guess("fluid")
        state = await self.db.wordle_state(G1, USER, 100)
        self.assertEqual((state["guesses"], state["done"], state["won"]), (["crane", "fluid"], False, False))
        self.assertEqual(await self.wallet(), 0)
        self.assertEqual((await self.db.wordle_stats_get(G1, USER))["played"], 0)  # not counted until it ends

    async def test_the_same_word_twice_changes_nothing(self):
        await self.guess("crane")
        again = await self.guess("crane")
        self.assertTrue(again["repeat"])
        self.assertEqual((await self.db.wordle_state(G1, USER, 100))["guesses"], ["crane"])

    async def test_solving_pays_by_guesses_and_updates_the_stats(self):
        await self.guess("fluid")
        await self.guess("light")
        result = await self.guess("crane", solved=True)
        self.assertEqual((result["done"], result["won"], result["prize"], result["bonus"], result["streak"]), (True, True, 600, 0, 1))
        self.assertEqual(await self.wallet(), 600)
        stats = await self.db.wordle_stats_get(G1, USER)
        self.assertEqual((stats["played"], stats["won"], stats["streak"], stats["best_streak"], stats["last_win_day"], stats["total_guesses"]), (1, 1, 1, 1, 100, 3))
        state = await self.db.wordle_state(G1, USER, 100)
        self.assertEqual((state["done"], state["won"], state["prize"]), (True, True, 600))

    async def test_a_finished_game_takes_no_more_guesses_and_pays_once(self):
        await self.guess("crane", solved=True)
        self.assertIsNone(await self.guess("fluid"))
        self.assertIsNone(await self.guess("crane", solved=True))
        self.assertEqual(await self.wallet(), 1000)
        self.assertEqual((await self.db.wordle_stats_get(G1, USER))["won"], 1)

    async def test_six_wrong_guesses_end_the_game_with_no_prize_and_no_streak(self):
        await self.guess("crane", solved=True, day=99)
        for word in ("fluid", "light", "mouse", "plant", "sugar"):
            self.assertFalse((await self.guess(word))["done"])
        result = await self.guess("table")
        self.assertEqual((result["done"], result["won"], result["prize"]), (True, False, 0))
        stats = await self.db.wordle_stats_get(G1, USER)
        self.assertEqual((stats["played"], stats["won"], stats["streak"], stats["best_streak"]), (2, 1, 0, 1))
        self.assertEqual(await self.wallet(), 1000)  # only yesterday's prize
        self.assertIsNone(await self.guess("tiger"))

    async def test_days_in_a_row_build_a_streak_with_a_bonus(self):
        results = [await self.guess("crane", solved=True, day=day) for day in (100, 101, 102)]
        self.assertEqual([r["streak"] for r in results], [1, 2, 3])
        self.assertEqual([r["bonus"] for r in results], [0, 25, 50])
        self.assertEqual(await self.wallet(), 3000 + 75)

    async def test_a_missed_day_or_a_loss_starts_the_streak_over(self):
        await self.guess("crane", solved=True, day=100)
        await self.guess("crane", solved=True, day=101)
        skipped = await self.guess("crane", solved=True, day=103)
        self.assertEqual((skipped["streak"], skipped["bonus"]), (1, 0))
        for word in ("fluid", "light", "mouse", "plant", "sugar", "table"):
            await self.guess(word, day=104)
        after_loss = await self.guess("crane", solved=True, day=105)
        self.assertEqual(after_loss["streak"], 1)
        self.assertEqual((await self.db.wordle_stats_get(G1, USER))["best_streak"], 2)

    async def test_the_streak_bonus_stops_growing(self):
        last = None
        for day in range(100, 100 + 14):
            last = await self.guess("crane", solved=True, day=day)
        self.assertEqual(last["streak"], 14)
        self.assertEqual(last["bonus"], 25 * 9)

    async def test_servers_and_members_are_separate(self):
        await self.guess("crane", solved=True)
        self.assertIsNone(await self.db.wordle_state(G2, USER, 100))
        self.assertIsNone(await self.db.wordle_state(G1, OTHER, 100))
        other = await self.guess("fluid", user=OTHER)
        self.assertFalse(other["done"])
        self.assertEqual(await self.wallet(OTHER), 0)

    async def test_the_leaderboard_puts_live_streaks_first_and_drops_lapsed_ones(self):
        for day in (100, 101, 102):
            await self.guess("crane", solved=True, day=day)  # USER: streak 3 on day 102
        for day in (101, 102):
            await self.guess("crane", solved=True, day=day, user=OTHER)  # OTHER: streak 2
        for day in range(90, 98):
            await self.guess("crane", solved=True, day=day, user=33)  # 33: best 8 but lapsed
        top = await self.db.wordle_top(G1, 103)
        self.assertEqual([row["user_id"] for row in top], [USER, OTHER, 33])
        self.assertEqual([row["live"] for row in top], [3, 2, 0])
        self.assertEqual(top[2]["best_streak"], 8)
        self.assertEqual(len(await self.db.wordle_top(G1, 103, 2)), 2)
        self.assertEqual(await self.db.wordle_top(G2, 103), [])

    async def test_the_leaderboard_leaves_out_people_who_never_finished_a_game(self):
        await self.guess("crane")
        self.assertEqual(await self.db.wordle_top(G1, 100), [])

    async def test_old_games_are_cleared_but_the_stats_stay(self):
        await self.guess("crane", solved=True, day=100)
        await self.guess("crane", solved=True, day=105)
        await self.db.wordle_prune(103)
        self.assertIsNone(await self.db.wordle_state(G1, USER, 100))
        self.assertIsNotNone(await self.db.wordle_state(G1, USER, 105))
        self.assertEqual((await self.db.wordle_stats_get(G1, USER))["won"], 2)

    async def test_a_member_with_no_account_yet_still_gets_paid(self):
        self.assertEqual(await self.wallet(444), 0)
        await self.guess("crane", solved=True, user=444)
        self.assertEqual(await self.wallet(444), 1000)

    async def test_a_failure_in_the_middle_changes_nothing(self):
        import unittest.mock as mock

        original = self.db._run
        calls = {"n": 0}

        async def flaky(sql, params=()):
            calls["n"] += 1
            if "INSERT INTO wordle_games" in sql:
                raise RuntimeError("disk full")
            return await original(sql, params)

        with mock.patch.object(self.db, "_run", flaky), self.assertRaises(RuntimeError):
            await self.guess("crane", solved=True)
        self.assertEqual(await self.wallet(), 0)  # the prize was rolled back with everything else
        self.assertEqual((await self.db.wordle_stats_get(G1, USER))["won"], 0)
        self.assertIsNone(await self.db.wordle_state(G1, USER, 100))
        self.assertEqual((await self.guess("crane", solved=True))["prize"], 1000)  # and the game can still be played


class PetDbTests(DatabaseTestCase):
    async def wallet(self, user=USER, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def adopt(self, user=USER, guild=G1, price=500, now=1000, name="Mittens", species="cat"):
        return await self.db.pet_adopt(guild, user, species, name, price, now)

    async def test_adopting_costs_the_price_and_starts_full(self):
        await self.db.eco_adjust(G1, USER, wallet=800)
        self.assertEqual(await self.adopt(), "ok")
        self.assertEqual(await self.wallet(), 300)
        pet = await self.db.pet_get(G1, USER)
        self.assertEqual((pet["species"], pet["name"], pet["xp"], pet["food"], pet["fun"], pet["food_at"], pet["fun_at"], pet["adopted_at"]), ("cat", "Mittens", 0, 100, 100, 1000, 1000, 1000))

    async def test_not_enough_coins_means_no_pet_and_no_charge(self):
        await self.db.eco_adjust(G1, USER, wallet=499)
        self.assertEqual(await self.adopt(), "short")
        self.assertEqual(await self.wallet(), 499)
        self.assertIsNone(await self.db.pet_get(G1, USER))

    async def test_a_member_with_no_account_cannot_adopt(self):
        self.assertEqual(await self.adopt(user=999), "short")

    async def test_only_one_pet_each_and_the_second_try_costs_nothing(self):
        await self.db.eco_adjust(G1, USER, wallet=2000)
        await self.adopt()
        self.assertEqual(await self.adopt(name="Other", species="dog"), "has_pet")
        self.assertEqual(await self.wallet(), 1500)
        self.assertEqual((await self.db.pet_get(G1, USER))["name"], "Mittens")

    async def test_servers_are_separate(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        await self.db.eco_adjust(G2, USER, wallet=500)
        self.assertEqual(await self.adopt(), "ok")
        self.assertEqual(await self.adopt(guild=G2), "ok")

    async def test_feeding_charges_fills_the_bar_and_gives_xp(self):
        await self.db.eco_adjust(G1, USER, wallet=1000)
        await self.adopt()
        self.assertEqual(await self.db.pet_feed(G1, USER, 1000, 9000, 50, 20), "ok")
        pet = await self.db.pet_get(G1, USER)
        self.assertEqual((pet["food"], pet["food_at"], pet["xp"]), (100, 9000, 20))
        self.assertEqual(await self.wallet(), 450)

    async def test_feeding_without_the_coins_changes_nothing(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        await self.adopt()
        self.assertEqual(await self.db.pet_feed(G1, USER, 1000, 9000, 50, 20), "short")
        pet = await self.db.pet_get(G1, USER)
        self.assertEqual((pet["food_at"], pet["xp"]), (1000, 0))

    async def test_two_feedings_at_once_charge_and_reward_once(self):
        await self.db.eco_adjust(G1, USER, wallet=1000)
        await self.adopt()
        self.assertEqual(await self.db.pet_feed(G1, USER, 1000, 9000, 50, 20), "ok")
        self.assertEqual(await self.db.pet_feed(G1, USER, 1000, 9001, 50, 20), "changed")
        self.assertEqual(await self.wallet(), 450)  # the second one was not charged
        self.assertEqual((await self.db.pet_get(G1, USER))["xp"], 20)

    async def test_feeding_a_pet_you_do_not_have(self):
        await self.db.eco_adjust(G1, USER, wallet=100)
        self.assertEqual(await self.db.pet_feed(G1, USER, 1000, 9000, 50, 20), "gone")
        self.assertEqual(await self.wallet(), 100)

    async def test_playing_is_free_and_only_works_once_per_stamp(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        await self.adopt()
        self.assertEqual(await self.db.pet_play(G1, USER, 1000, 5000, 15), "ok")
        self.assertEqual(await self.db.pet_play(G1, USER, 1000, 5001, 15), "changed")
        pet = await self.db.pet_get(G1, USER)
        self.assertEqual((pet["fun_at"], pet["xp"]), (5000, 15))
        self.assertEqual(await self.db.pet_play(G1, OTHER, 1000, 5000, 15), "gone")

    async def test_rename_and_release(self):
        await self.db.eco_adjust(G1, USER, wallet=500)
        await self.adopt()
        self.assertTrue(await self.db.pet_rename(G1, USER, "Tiger"))
        self.assertEqual((await self.db.pet_get(G1, USER))["name"], "Tiger")
        self.assertFalse(await self.db.pet_rename(G1, OTHER, "x"))
        self.assertTrue(await self.db.pet_release(G1, USER))
        self.assertFalse(await self.db.pet_release(G1, USER))
        self.assertIsNone(await self.db.pet_get(G1, USER))
        self.assertEqual(await self.wallet(), 0)  # no refund
        await self.db.eco_adjust(G1, USER, wallet=500)
        self.assertEqual(await self.adopt(), "ok")  # and a new one can be adopted

    async def test_the_top_list_is_by_xp_then_age(self):
        for user, xp in ((1, 50), (2, 400), (3, 400), (4, 0)):
            await self.db.eco_adjust(G1, user, wallet=500)
            await self.adopt(user=user, now=100 + user)
            if xp:
                await self.db.pet_feed(G1, user, 100 + user, 9000, 0, xp)
        await self.db.eco_adjust(G2, 9, wallet=500)
        await self.adopt(user=9, guild=G2)
        top = await self.db.pet_top(G1, 10)
        self.assertEqual([row["user_id"] for row in top], [2, 3, 1, 4])
        self.assertEqual(len(await self.db.pet_top(G1, 2)), 2)


class MarketDbTests(DatabaseTestCase):
    SELLER, BUYER, THIRD = 11, 22, 33

    async def stock(self, user=None, item="fish:carp", qty=10, guild=G1):
        await self.db.inv_add(guild, user or self.SELLER, item, qty)

    async def wallet(self, user, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def items(self, user, item="fish:carp", guild=G1):
        return await self.db.inv_count(guild, user, item)

    async def list_item(self, qty=4, price=400, now=1000, user=None, guild=G1, expires=9999, limit=10, item="fish:carp"):
        return await self.db.market_list(guild, user or self.SELLER, item, qty, price, now, expires, limit)

    # ------------------------------------------------------------------ fixed-price listings

    async def test_listing_moves_the_items_out_of_the_inventory_and_numbers_count_up(self):
        await self.stock()
        first = await self.list_item(qty=4)
        second = await self.list_item(qty=2, price=300)
        self.assertEqual((first["status"], first["num"], second["num"]), ("ok", 1, 2))
        self.assertEqual(await self.items(self.SELLER), 4)
        listing = await self.db.market_get(G1, 1)
        self.assertEqual((listing["seller"], listing["item"], listing["qty"], listing["price"]), (self.SELLER, "fish:carp", 4, 400))

    async def test_you_cannot_list_what_you_do_not_have_and_nothing_changes(self):
        await self.stock(qty=3)
        self.assertEqual((await self.list_item(qty=4))["status"], "no_items")
        self.assertEqual((await self.list_item(item="mine:ruby", qty=1))["status"], "no_items")
        self.assertEqual(await self.items(self.SELLER), 3)
        self.assertEqual(await self.db.market_browse(G1), [])

    async def test_listing_everything_removes_the_stack(self):
        await self.stock(qty=3)
        await self.list_item(qty=3)
        self.assertEqual(await self.db.inv_list(G1, self.SELLER), {})

    async def test_a_member_can_only_have_so_many_listings(self):
        await self.stock(qty=20)
        for _ in range(3):
            self.assertEqual((await self.list_item(qty=1, limit=3))["status"], "ok")
        self.assertEqual((await self.list_item(qty=1, limit=3))["status"], "too_many")
        self.assertEqual(await self.items(self.SELLER), 17)
        await self.stock(user=self.BUYER, qty=1)
        self.assertEqual((await self.list_item(qty=1, limit=3, user=self.BUYER))["status"], "ok")  # others have their own allowance

    async def test_numbers_are_never_reused_after_a_listing_is_gone(self):
        await self.stock()
        first = await self.list_item(qty=1)
        await self.db.market_cancel(G1, first["num"], self.SELLER)
        second = await self.list_item(qty=1)
        self.assertEqual((first["num"], second["num"]), (1, 2))

    async def test_each_server_counts_from_one(self):
        await self.stock()
        await self.stock(guild=G2)
        self.assertEqual((await self.list_item())["num"], 1)
        self.assertEqual((await self.list_item(guild=G2))["num"], 1)
        self.assertIsNone(await self.db.market_get(G2, 2))

    async def test_buying_pays_the_seller_minus_the_fee_and_gives_the_items(self):
        await self.stock()
        await self.list_item(qty=4, price=400)
        await self.db.eco_adjust(G1, self.BUYER, wallet=1000)
        result = await self.db.market_buy(G1, 1, self.BUYER, 500)
        self.assertEqual((result["status"], result["fee"], result["seller_gets"]), ("ok", 20, 380))
        self.assertEqual(await self.wallet(self.BUYER), 600)
        self.assertEqual(await self.wallet(self.SELLER), 380)
        self.assertEqual(await self.items(self.BUYER), 4)
        self.assertIsNone(await self.db.market_get(G1, 1))
        self.assertEqual((await self.db.market_buy(G1, 1, self.BUYER, 500))["status"], "gone")  # and only once
        self.assertEqual(await self.wallet(self.BUYER), 600)

    async def test_buying_without_enough_coins_changes_nothing(self):
        await self.stock()
        await self.list_item(qty=4, price=400)
        await self.db.eco_adjust(G1, self.BUYER, wallet=399)
        self.assertEqual((await self.db.market_buy(G1, 1, self.BUYER, 500))["status"], "short")
        self.assertEqual(await self.wallet(self.BUYER), 399)
        self.assertEqual(await self.items(self.BUYER), 0)
        self.assertIsNotNone(await self.db.market_get(G1, 1))
        self.assertEqual(await self.wallet(self.SELLER), 0)

    async def test_you_cannot_buy_your_own_listing(self):
        await self.stock()
        await self.list_item()
        await self.db.eco_adjust(G1, self.SELLER, wallet=1000)
        self.assertEqual((await self.db.market_buy(G1, 1, self.SELLER, 500))["status"], "own")
        self.assertEqual(await self.wallet(self.SELLER), 1000)

    async def test_a_listing_in_another_server_cannot_be_bought_here(self):
        await self.stock()
        await self.list_item()
        await self.db.eco_adjust(G2, self.BUYER, wallet=1000)
        self.assertEqual((await self.db.market_buy(G2, 1, self.BUYER, 500))["status"], "gone")

    async def test_money_and_items_are_conserved_apart_from_the_fee(self):
        await self.stock(qty=7)
        await self.list_item(qty=7, price=1234)
        await self.db.eco_adjust(G1, self.BUYER, wallet=5000)
        result = await self.db.market_buy(G1, 1, self.BUYER, 500)
        self.assertEqual(await self.wallet(self.BUYER) + await self.wallet(self.SELLER) + result["fee"], 5000)
        self.assertEqual(await self.items(self.SELLER) + await self.items(self.BUYER), 7)

    async def test_cancelling_returns_the_items_and_only_to_the_owner(self):
        await self.stock()
        await self.list_item(qty=4)
        self.assertEqual((await self.db.market_cancel(G1, 1, self.BUYER))["status"], "not_yours")
        self.assertIsNotNone(await self.db.market_get(G1, 1))
        self.assertEqual((await self.db.market_cancel(G1, 1, self.SELLER))["status"], "ok")
        self.assertEqual(await self.items(self.SELLER), 10)
        self.assertEqual((await self.db.market_cancel(G1, 1, self.SELLER))["status"], "gone")
        self.assertEqual(await self.items(self.SELLER), 10)  # (not returned twice)

    async def test_browse_is_cheapest_each_first_and_can_filter(self):
        await self.stock(qty=20)
        await self.stock(item="mine:ruby", qty=5)
        await self.list_item(qty=2, price=100)  # 50 each
        await self.list_item(qty=10, price=300)  # 30 each
        await self.list_item(qty=1, price=40)  # 40 each
        await self.list_item(qty=1, price=2600, item="mine:ruby")
        self.assertEqual([row["num"] for row in await self.db.market_browse(G1)], [2, 3, 1, 4])
        self.assertEqual([row["num"] for row in await self.db.market_browse(G1, "fish:carp")], [2, 3, 1])
        self.assertEqual([row["num"] for row in await self.db.market_browse(G1, "mine:ruby")], [4])
        self.assertEqual(len(await self.db.market_browse(G1, limit=2)), 2)
        self.assertEqual(await self.db.market_browse(G2), [])

    async def test_my_listings(self):
        await self.stock()
        await self.stock(user=self.BUYER)
        await self.list_item(qty=1)
        await self.list_item(qty=1, user=self.BUYER)
        self.assertEqual([row["num"] for row in await self.db.market_mine(G1, self.SELLER)], [1])

    async def test_unsold_listings_go_back_after_a_week(self):
        await self.stock()
        await self.list_item(qty=4, expires=5000)
        await self.list_item(qty=3, expires=8000)
        self.assertEqual(await self.db.market_expire(4999), [])
        returned = await self.db.market_expire(5000)
        self.assertEqual([row["num"] for row in returned], [1])
        self.assertEqual(await self.items(self.SELLER), 7)
        self.assertEqual(await self.db.market_expire(5000), [])
        self.assertEqual([row["num"] for row in await self.db.market_browse(G1)], [2])

    async def test_a_failure_halfway_through_buying_changes_nothing(self):
        import unittest.mock as mock

        await self.stock()
        await self.list_item(qty=4, price=400)
        await self.db.eco_adjust(G1, self.BUYER, wallet=1000)
        original = self.db._run

        async def flaky(sql, params=()):
            if sql.startswith("DELETE FROM market_listings"):
                raise RuntimeError("disk full")
            return await original(sql, params)

        with mock.patch.object(self.db, "_run", flaky), self.assertRaises(RuntimeError):
            await self.db.market_buy(G1, 1, self.BUYER, 500)
        self.assertEqual(await self.wallet(self.BUYER), 1000)
        self.assertEqual(await self.wallet(self.SELLER), 0)
        self.assertEqual(await self.items(self.BUYER), 0)
        self.assertIsNotNone(await self.db.market_get(G1, 1))

    # ------------------------------------------------------------------ auctions

    async def start_auction(self, qty=4, start=100, now=1000, ends=5000, user=None, guild=G1, limit=3):
        return await self.db.auction_create(guild, 77, user or self.SELLER, "fish:carp", qty, start, now, ends, limit)

    async def bid(self, who, amount, num=1, now=2000, guild=G1):
        return await self.db.auction_bid(guild, num, who, amount, now, 500, 120)

    async def test_starting_an_auction_holds_the_items(self):
        await self.stock()
        result = await self.start_auction()
        self.assertEqual((result["status"], result["num"]), ("ok", 1))
        self.assertEqual(await self.items(self.SELLER), 6)
        auction = await self.db.auction_get(G1, 1)
        self.assertEqual((auction["qty"], auction["start_price"], auction["top_bid"], auction["top_bidder"], auction["ends_at"], auction["channel_id"]), (4, 100, 0, 0, 5000, 77))

    async def test_starting_without_the_items_or_over_the_limit(self):
        await self.stock(qty=3)
        self.assertEqual((await self.start_auction(qty=4))["status"], "no_items")
        for _ in range(3):
            self.assertEqual((await self.start_auction(qty=1))["status"], "ok")
        self.assertEqual((await self.start_auction(qty=0 + 1, limit=3))["status"], "too_many")
        self.assertEqual(await self.items(self.SELLER), 0)

    async def test_a_bid_takes_the_coins_at_once(self):
        await self.stock()
        await self.start_auction()
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        result = await self.bid(self.BUYER, 150)
        self.assertEqual((result["status"], result["previous_bidder"], result["extended"]), ("ok", 0, False))
        self.assertEqual(await self.wallet(self.BUYER), 350)
        auction = await self.db.auction_get(G1, 1)
        self.assertEqual((auction["top_bid"], auction["top_bidder"]), (150, self.BUYER))

    async def test_the_first_bid_must_reach_the_starting_price(self):
        await self.stock()
        await self.start_auction(start=100)
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        result = await self.bid(self.BUYER, 99)
        self.assertEqual((result["status"], result["minimum"]), ("low", 100))
        self.assertEqual(await self.wallet(self.BUYER), 500)
        self.assertEqual((await self.bid(self.BUYER, 100))["status"], "ok")

    async def test_a_higher_bid_gives_the_beaten_bidder_their_coins_back(self):
        await self.stock()
        await self.start_auction()
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        await self.db.eco_adjust(G1, self.THIRD, wallet=500)
        await self.bid(self.BUYER, 150)
        low = await self.bid(self.THIRD, 156)
        self.assertEqual((low["status"], low["minimum"]), ("low", 157))  # 5% more than 150 (7.5, rounded down)
        self.assertEqual(await self.wallet(self.THIRD), 500)
        result = await self.bid(self.THIRD, 200)
        self.assertEqual((result["status"], result["previous_bidder"], result["previous_bid"]), ("ok", self.BUYER, 150))
        self.assertEqual((await self.wallet(self.BUYER), await self.wallet(self.THIRD)), (500, 300))

    async def test_the_smallest_bid_is_the_same_as_the_rule_in_the_engine(self):
        from modbot import market_engine

        await self.db.eco_adjust(G1, self.BUYER, wallet=10**9)
        await self.db.eco_adjust(G1, self.THIRD, wallet=10**9)
        for first in (1, 5, 19, 20, 150, 1000, 12345):
            await self.stock(qty=1)
            num = (await self.start_auction(qty=1, start=1, ends=10**9, limit=100))["num"]
            await self.bid(self.BUYER, first, num=num)
            refused = await self.bid(self.THIRD, first, num=num)
            self.assertEqual(refused["minimum"], market_engine.min_next_bid(1, first), first)
            self.assertEqual((await self.bid(self.THIRD, refused["minimum"], num=num))["status"], "ok")
            self.assertEqual((await self.bid(self.BUYER, refused["minimum"], num=num))["status"], "low")

    async def test_raising_your_own_bid_only_charges_the_difference(self):
        await self.stock()
        await self.start_auction()
        await self.db.eco_adjust(G1, self.BUYER, wallet=300)
        await self.bid(self.BUYER, 150)
        result = await self.bid(self.BUYER, 290)  # needs more than the 150 left in the wallet, but 150 comes back first
        self.assertEqual(result["status"], "ok")
        self.assertEqual(await self.wallet(self.BUYER), 10)
        too_much = await self.bid(self.BUYER, 400)
        self.assertEqual(too_much["status"], "short")
        self.assertEqual(await self.wallet(self.BUYER), 10)
        self.assertEqual((await self.db.auction_get(G1, 1))["top_bid"], 290)

    async def test_not_enough_coins_changes_nothing_and_keeps_the_old_top_bid(self):
        await self.stock()
        await self.start_auction()
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        await self.db.eco_adjust(G1, self.THIRD, wallet=100)
        await self.bid(self.BUYER, 150)
        self.assertEqual((await self.bid(self.THIRD, 300))["status"], "short")
        self.assertEqual(await self.wallet(self.THIRD), 100)
        self.assertEqual(await self.wallet(self.BUYER), 350)  # the top bidder was not refunded by the failed attempt
        self.assertEqual((await self.db.auction_get(G1, 1))["top_bidder"], self.BUYER)

    async def test_the_seller_cannot_bid_and_nobody_can_bid_after_the_end_or_on_nothing(self):
        await self.stock()
        await self.start_auction(ends=5000)
        await self.db.eco_adjust(G1, self.SELLER, wallet=500)
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        self.assertEqual((await self.bid(self.SELLER, 200))["status"], "own")
        self.assertEqual((await self.bid(self.BUYER, 200, now=5000))["status"], "ended")
        self.assertEqual((await self.bid(self.BUYER, 200, num=9))["status"], "gone")
        self.assertEqual((await self.bid(self.BUYER, 200, guild=G2))["status"], "gone")
        self.assertEqual((await self.wallet(self.SELLER), await self.wallet(self.BUYER)), (500, 500))

    async def test_a_late_bid_pushes_the_end_back(self):
        await self.stock()
        await self.start_auction(ends=5000)
        await self.db.eco_adjust(G1, self.BUYER, wallet=1000)
        early = await self.bid(self.BUYER, 100, now=2000)
        self.assertFalse(early["extended"])
        late = await self.bid(self.BUYER, 200, now=4950)
        self.assertTrue(late["extended"])
        self.assertEqual((await self.db.auction_get(G1, 1))["ends_at"], 4950 + 120)

    async def test_settling_gives_the_winner_the_items_and_the_seller_the_money(self):
        await self.stock()
        await self.start_auction()
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        await self.bid(self.BUYER, 200)
        done = await self.db.auction_settle(G1, 1, 500)
        self.assertEqual((done["top_bidder"], done["fee"], done["seller_gets"]), (self.BUYER, 10, 190))
        self.assertEqual(await self.items(self.BUYER), 4)
        self.assertEqual(await self.wallet(self.SELLER), 190)
        self.assertEqual(await self.wallet(self.BUYER), 300)
        self.assertIsNone(await self.db.auction_get(G1, 1))
        self.assertIsNone(await self.db.auction_settle(G1, 1, 500))  # once only
        self.assertEqual(await self.wallet(self.SELLER), 190)

    async def test_an_auction_nobody_bid_on_returns_the_items(self):
        await self.stock()
        await self.start_auction()
        done = await self.db.auction_settle(G1, 1, 500)
        self.assertEqual((done["top_bidder"], done["seller_gets"]), (0, 0))
        self.assertEqual(await self.items(self.SELLER), 10)
        self.assertEqual(await self.wallet(self.SELLER), 0)

    async def test_which_auctions_are_due(self):
        await self.stock(qty=20)
        await self.start_auction(qty=1, ends=3000)
        await self.start_auction(qty=1, ends=4000)
        await self.start_auction(qty=1, ends=9000, guild=G1, user=self.SELLER, limit=5)
        self.assertEqual(await self.db.auction_due(2999), [])
        self.assertEqual(await self.db.auction_due(4000), [(G1, 1), (G1, 2)])
        self.assertEqual([row["num"] for row in await self.db.auction_list(G1)], [1, 2, 3])
        self.assertEqual(await self.db.auction_list(G2), [])

    async def test_cancelling_an_auction(self):
        await self.stock()
        await self.start_auction()
        self.assertEqual((await self.db.auction_cancel(G1, 1, self.BUYER))["status"], "not_yours")
        await self.db.eco_adjust(G1, self.BUYER, wallet=500)
        await self.bid(self.BUYER, 150)
        self.assertEqual((await self.db.auction_cancel(G1, 1, self.SELLER))["status"], "has_bids")
        self.assertIsNotNone(await self.db.auction_get(G1, 1))
        await self.stock(qty=1)
        await self.start_auction(qty=1)
        self.assertEqual((await self.db.auction_cancel(G1, 2, self.SELLER))["status"], "ok")
        self.assertEqual((await self.db.auction_cancel(G1, 2, self.SELLER))["status"], "gone")
        self.assertEqual(await self.items(self.SELLER), 7)  # 10 + 1 - 4 held by auction 1

    async def test_everything_is_conserved_through_a_busy_auction(self):
        await self.stock(qty=5)
        await self.start_auction(qty=5, start=100)
        for who in (self.BUYER, self.THIRD):
            await self.db.eco_adjust(G1, who, wallet=1000)
        for who, amount in ((self.BUYER, 100), (self.THIRD, 120), (self.BUYER, 130), (self.THIRD, 500)):
            self.assertEqual((await self.bid(who, amount))["status"], "ok")
        done = await self.db.auction_settle(G1, 1, 500)
        total = sum([await self.wallet(who) for who in (self.SELLER, self.BUYER, self.THIRD)]) + done["fee"]
        self.assertEqual(total, 2000)
        self.assertEqual(await self.items(self.THIRD), 5)
        self.assertEqual(await self.items(self.SELLER) + await self.items(self.BUYER), 0)


class BossDbTests(DatabaseTestCase):
    async def spawn(self, hp=10_000, week=5, now=1000, ends=900_000, guild=G1):
        return await self.db.boss_spawn(guild, "Slime King", "🟢", hp, week, 55, now, ends)

    async def hit(self, user, damage, now=2000, guild=G1):
        return await self.db.boss_attack(guild, user, damage, now, 50, 10)

    async def wallet(self, user, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def test_a_new_boss_starts_with_full_health(self):
        self.assertIsNone(await self.db.boss_get(G1))
        self.assertTrue(await self.spawn())
        boss = await self.db.boss_get(G1)
        self.assertEqual((boss["name"], boss["max_hp"], boss["hp"], boss["state"], boss["week"], boss["channel_id"], boss["ends_at"]), ("Slime King", 10_000, 10_000, "active", 5, 55, 900_000))

    async def test_no_second_boss_while_one_is_being_fought(self):
        await self.spawn()
        self.assertFalse(await self.spawn(week=6))
        self.assertEqual((await self.db.boss_get(G1))["week"], 5)

    async def test_each_server_has_its_own_boss(self):
        await self.spawn()
        self.assertTrue(await self.spawn(guild=G2))
        await self.hit(USER, 500)
        self.assertEqual((await self.db.boss_get(G2))["hp"], 10_000)

    async def test_hits_take_health_and_are_counted(self):
        await self.spawn()
        first = await self.hit(USER, 300)
        self.assertEqual((first["status"], first["dealt"], first["boss"]["hp"], first["defeated"]), ("ok", 300, 9700, False))
        await self.hit(USER, 200)
        await self.hit(OTHER, 100)
        rows = await self.db.boss_damage_list(G1)
        self.assertEqual([(r["user_id"], r["damage"], r["hits"]) for r in rows], [(USER, 500, 2), (OTHER, 100, 1)])
        boss = await self.db.boss_get(G1)
        self.assertEqual((boss["hp"], boss["last_hit"]), (9400, OTHER))

    async def test_no_boss_or_a_finished_boss_cannot_be_hit(self):
        self.assertEqual((await self.hit(USER, 100))["status"], "none")
        await self.spawn(ends=3000)
        self.assertEqual((await self.hit(USER, 100, now=3000))["status"], "over")
        self.assertEqual((await self.db.boss_get(G1))["hp"], 10_000)

    async def test_the_winning_hit_pays_everybody_in_one_step(self):
        await self.spawn(hp=10_000)
        await self.hit(USER, 6000)
        await self.hit(OTHER, 3000)
        final = await self.hit(33, 5000)  # only 1000 left: damage is capped at what the boss had
        self.assertEqual((final["status"], final["dealt"], final["defeated"]), ("ok", 1000, True))
        pool = 5000
        bonus = 500  # 10% of the pool for the last hit
        shared = pool - bonus
        self.assertEqual(sum(final["paid"].values()), pool)
        self.assertEqual(final["paid"][33], bonus + shared * 1000 // 10_000)
        self.assertEqual(await self.wallet(USER), final["paid"][USER])
        self.assertEqual(await self.wallet(33), final["paid"][33])
        boss = await self.db.boss_get(G1)
        self.assertEqual((boss["hp"], boss["state"], boss["last_hit"], boss["finished_at"]), (0, "defeated", 33, 2000))

    async def test_a_beaten_boss_cannot_be_hit_or_paid_again(self):
        await self.spawn(hp=5000)
        await self.hit(USER, 5000)
        paid = await self.wallet(USER)
        again = await self.hit(OTHER, 100)
        self.assertEqual(again["status"], "none")
        self.assertEqual(await self.wallet(USER), paid)
        self.assertEqual(await self.wallet(OTHER), 0)

    async def test_a_boss_that_gets_away_pays_a_smaller_pool_once(self):
        await self.spawn(hp=10_000, ends=3000)
        await self.hit(USER, 300)
        await self.hit(OTHER, 100)
        self.assertIsNone(await self.db.boss_expire(G1, 2999, 25))
        done = await self.db.boss_expire(G1, 3000, 25)
        self.assertEqual(done["boss"]["state"], "escaped")
        self.assertEqual(sum(done["paid"].values()), 2500)
        self.assertEqual(done["paid"][USER], 1875)
        self.assertEqual(await self.wallet(OTHER), 625)
        self.assertIsNone(await self.db.boss_expire(G1, 9000, 25))  # not again
        self.assertEqual(await self.wallet(OTHER), 625)

    async def test_an_escape_nobody_fought_pays_nothing(self):
        await self.spawn(ends=3000)
        done = await self.db.boss_expire(G1, 3000, 25)
        self.assertEqual(done["paid"], {})

    async def test_a_beaten_boss_does_not_also_escape(self):
        await self.spawn(hp=5000, ends=3000)
        await self.hit(USER, 5000)
        self.assertIsNone(await self.db.boss_expire(G1, 4000, 25))

    async def test_after_a_boss_is_over_the_next_one_replaces_it_and_clears_the_damage_list(self):
        await self.spawn(hp=5000)
        await self.hit(USER, 5000)
        self.assertTrue(await self.spawn(week=6, hp=8000))
        boss = await self.db.boss_get(G1)
        self.assertEqual((boss["state"], boss["hp"], boss["week"], boss["last_hit"]), ("active", 8000, 6, 0))
        self.assertEqual(await self.db.boss_damage_list(G1), [])

    async def test_a_failure_while_paying_changes_nothing(self):
        import unittest.mock as mock

        await self.spawn(hp=5000)
        await self.hit(USER, 1000)
        original = self.db._pay

        async def broken(*args, **kwargs):
            raise RuntimeError("disk full")

        with mock.patch.object(self.db, "_pay", broken), self.assertRaises(RuntimeError):
            await self.hit(OTHER, 4000)
        boss = await self.db.boss_get(G1)
        self.assertEqual((boss["state"], boss["hp"]), ("active", 4000))
        self.assertEqual([r["user_id"] for r in await self.db.boss_damage_list(G1)], [USER])
        self.db._pay = original
        final = await self.hit(OTHER, 4000)
        self.assertTrue(final["defeated"])


class HeistDbTests(DatabaseTestCase):
    THIRD = 33
    FOURTH = 44

    async def fund(self, *users, amount=1000, guild=G1):
        for user in users:
            await self.db.eco_adjust(guild, user, wallet=amount)

    async def wallet(self, user, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def open(self, fee=100, guild=G1, organizer=USER):
        return await self.db.heist_open(guild, 55, organizer, fee, 1000)

    async def crew_of(self, count, fee=100):
        """A heist with `count` members, all of whom paid `fee`."""
        users = [USER, OTHER, self.THIRD, self.FOURTH, 55, 66, 77, 88, 99, 111, 122][:count]
        await self.fund(*users)
        heist = await self.open(fee)
        for user in users[1:]:
            self.assertEqual((await self.db.heist_join(heist["id"], user, 10))["status"], "ok")
        return heist["id"], users

    async def test_opening_takes_the_fee_and_puts_the_organizer_in_the_crew(self):
        await self.fund(USER)
        heist = await self.open(250)
        self.assertEqual(heist["status"], "ok")
        self.assertEqual(await self.wallet(USER), 750)
        self.assertEqual(await self.db.heist_crew(heist["id"]), [USER])
        row = await self.db.heist_get(heist["id"])
        self.assertEqual((row["guild_id"], row["channel_id"], row["organizer"], row["fee"], row["created_at"]), (G1, 55, USER, 250, 1000))
        self.assertEqual((await self.db.heist_active(G1))["id"], heist["id"])

    async def test_a_member_who_cannot_pay_cannot_open(self):
        await self.fund(USER, amount=50)
        self.assertEqual((await self.open(100))["status"], "short")
        self.assertEqual(await self.wallet(USER), 50)
        self.assertIsNone(await self.db.heist_active(G1))

    async def test_only_one_heist_per_server_but_each_server_has_its_own(self):
        await self.fund(USER, OTHER)
        await self.fund(USER, guild=G2)
        first = await self.open()
        self.assertEqual((await self.open(organizer=OTHER))["status"], "busy")
        self.assertEqual(await self.wallet(OTHER), 1000)
        self.assertEqual((await self.open(guild=G2))["status"], "ok")
        self.assertNotEqual((await self.db.heist_active(G2))["id"], first["id"])

    async def test_joining_pays_the_fee_and_adds_to_the_crew(self):
        await self.fund(USER, OTHER)
        heist = await self.open(100)
        result = await self.db.heist_join(heist["id"], OTHER, 10)
        self.assertEqual((result["status"], result["crew"]), ("ok", 2))
        self.assertEqual(await self.wallet(OTHER), 900)
        self.assertEqual(await self.db.heist_crew(heist["id"]), [USER, OTHER])

    async def test_nobody_joins_twice(self):
        await self.fund(USER, OTHER)
        heist = await self.open(100)
        await self.db.heist_join(heist["id"], OTHER, 10)
        self.assertEqual((await self.db.heist_join(heist["id"], OTHER, 10))["status"], "already")
        self.assertEqual((await self.db.heist_join(heist["id"], USER, 10))["status"], "already")
        self.assertEqual((await self.wallet(USER), await self.wallet(OTHER)), (900, 900))

    async def test_a_full_crew_turns_people_away_without_charging_them(self):
        heist_id, users = await self.crew_of(3)
        await self.fund(self.FOURTH)
        self.assertEqual((await self.db.heist_join(heist_id, self.FOURTH, 3))["status"], "full")
        self.assertEqual(await self.wallet(self.FOURTH), 1000)
        self.assertEqual(len(await self.db.heist_crew(heist_id)), 3)

    async def test_somebody_short_of_coins_is_not_added(self):
        await self.fund(USER)
        await self.fund(OTHER, amount=99)
        heist = await self.open(100)
        result = await self.db.heist_join(heist["id"], OTHER, 10)
        self.assertEqual((result["status"], result["fee"]), ("short", 100))
        self.assertEqual(await self.wallet(OTHER), 99)
        self.assertEqual(await self.db.heist_crew(heist["id"]), [USER])

    async def test_joining_a_heist_that_is_over_does_nothing(self):
        await self.fund(USER, OTHER)
        heist = await self.open(100)
        await self.db.heist_cancel(heist["id"])
        self.assertEqual((await self.db.heist_join(heist["id"], OTHER, 10))["status"], "gone")
        self.assertEqual(await self.wallet(OTHER), 1000)

    async def test_calling_it_off_gives_every_fee_back_and_frees_the_server(self):
        heist_id, users = await self.crew_of(4, fee=200)
        self.assertEqual([await self.wallet(u) for u in users], [800] * 4)
        self.assertEqual(await self.db.heist_cancel(heist_id), users)
        self.assertEqual([await self.wallet(u) for u in users], [1000] * 4)
        self.assertIsNone(await self.db.heist_active(G1))
        self.assertEqual(await self.db.heist_crew(heist_id), [])
        self.assertIsNone(await self.db.heist_cancel(heist_id))  # a second time gives nothing back again
        self.assertEqual([await self.wallet(u) for u in users], [1000] * 4)
        self.assertEqual((await self.open())["status"], "ok")

    async def test_a_job_that_works_pays_everyone_the_payout(self):
        heist_id, users = await self.crew_of(3, fee=100)
        result = await self.db.heist_resolve(heist_id, True, 220)
        self.assertEqual((result["success"], result["payout"], result["crew"], result["fee"]), (True, 220, users, 100))
        self.assertEqual([await self.wallet(u) for u in users], [1120] * 3)
        self.assertIsNone(await self.db.heist_active(G1))

    async def test_a_job_that_fails_pays_nobody(self):
        heist_id, users = await self.crew_of(3, fee=100)
        result = await self.db.heist_resolve(heist_id, False, 220)
        self.assertEqual((result["success"], result["payout"]), (False, 0))
        self.assertEqual([await self.wallet(u) for u in users], [900] * 3)
        self.assertIsNone(await self.db.heist_active(G1))

    async def test_a_heist_pays_out_once_whatever_happens_next(self):
        heist_id, users = await self.crew_of(3, fee=100)
        await self.db.heist_resolve(heist_id, True, 220)
        self.assertIsNone(await self.db.heist_resolve(heist_id, True, 220))
        self.assertIsNone(await self.db.heist_cancel(heist_id))  # and it cannot be called off afterwards for a second payment
        self.assertEqual([await self.wallet(u) for u in users], [1120] * 3)

    async def test_a_cancelled_heist_cannot_be_resolved(self):
        heist_id, users = await self.crew_of(3, fee=100)
        await self.db.heist_cancel(heist_id)
        self.assertIsNone(await self.db.heist_resolve(heist_id, True, 220))
        self.assertEqual([await self.wallet(u) for u in users], [1000] * 3)

    async def test_the_message_is_remembered(self):
        await self.fund(USER)
        heist = await self.open()
        await self.db.heist_set_message(heist["id"], 4242)
        self.assertEqual((await self.db.heist_get(heist["id"]))["message_id"], 4242)

    async def test_after_a_restart_every_heist_is_called_off_with_the_fees_back(self):
        first, users = await self.crew_of(3, fee=100)
        await self.db.heist_set_message(first, 777)
        await self.fund(USER, OTHER, guild=G2)
        second = await self.db.heist_open(G2, 66, USER, 300, 1000)
        await self.db.heist_join(second["id"], OTHER, 10)
        called_off = await self.db.heist_refund_all()
        self.assertEqual(sorted(row["id"] for row in called_off), sorted([first, second["id"]]))
        by_id = {row["id"]: row for row in called_off}
        self.assertEqual((by_id[first]["message_id"], by_id[first]["channel_id"], by_id[first]["crew"]), (777, 55, users))
        self.assertEqual([await self.wallet(u) for u in users], [1000] * 3)
        self.assertEqual((await self.wallet(USER, G2), await self.wallet(OTHER, G2)), (1000, 1000))
        self.assertEqual(await self.db.heist_refund_all(), [])

    async def test_a_failed_charge_halfway_does_not_leave_a_member_charged_but_not_in_the_crew(self):
        await self.fund(USER, OTHER)
        heist = await self.open(100)
        original = self.db._run

        async def broken(sql, params=()):
            if "INSERT INTO heist_crew" in sql:
                raise RuntimeError("disk full")
            return await original(sql, params)

        self.db._run = broken
        try:
            with self.assertRaises(RuntimeError):
                await self.db.heist_join(heist["id"], OTHER, 10)
        finally:
            self.db._run = original
        self.assertEqual(await self.wallet(OTHER), 1000)
        self.assertEqual(await self.db.heist_crew(heist["id"]), [USER])

    async def test_a_failed_open_does_not_keep_the_fee(self):
        await self.fund(USER)
        original = self.db._run

        async def broken(sql, params=()):
            if "INSERT INTO heist_crew" in sql:
                raise RuntimeError("disk full")
            return await original(sql, params)

        self.db._run = broken
        try:
            with self.assertRaises(RuntimeError):
                await self.open(100)
        finally:
            self.db._run = original
        self.assertEqual(await self.wallet(USER), 1000)
        self.assertIsNone(await self.db.heist_active(G1))


class WeeklyDbTests(DatabaseTestCase):
    PRIZES = (5000, 3000, 1500)
    MINS = {"messages": 20, "voice": 30}

    async def wallet(self, user, guild=G1):
        return (await self.db.eco_get(guild, user)).wallet

    async def counts(self, rows):
        await self.db.weekly_add([(G1, 7, user, messages, minutes) for user, messages, minutes in rows])

    async def settle(self, week=7, guild=G1, mins=None):
        return await self.db.weekly_settle(guild, week, self.PRIZES, mins or self.MINS)

    async def test_counts_add_up_across_saves(self):
        await self.counts([(USER, 5, 2)])
        await self.counts([(USER, 3, 4), (OTHER, 1, 0)])
        self.assertEqual(await self.db.weekly_get(G1, 7, USER), {"messages": 8, "voice": 6})
        self.assertEqual(await self.db.weekly_get(G1, 7, OTHER), {"messages": 1, "voice": 0})

    async def test_nothing_counted_is_zero(self):
        self.assertEqual(await self.db.weekly_get(G1, 7, USER), {"messages": 0, "voice": 0})
        await self.db.weekly_add([])

    async def test_weeks_and_servers_are_kept_apart(self):
        await self.counts([(USER, 5, 5)])
        await self.db.weekly_add([(G1, 8, USER, 100, 100), (G2, 7, USER, 200, 200)])
        self.assertEqual(await self.db.weekly_get(G1, 7, USER), {"messages": 5, "voice": 5})
        self.assertEqual(await self.db.weekly_get(G1, 8, USER), {"messages": 100, "voice": 100})
        self.assertEqual(await self.db.weekly_get(G2, 7, USER), {"messages": 200, "voice": 200})

    async def test_the_top_list_is_sorted_and_leaves_out_zeros(self):
        await self.counts([(1, 10, 0), (2, 50, 5), (3, 30, 90), (4, 0, 40)])
        messages = await self.db.weekly_top(G1, 7, "messages", 10)
        self.assertEqual([(r["user_id"], r["value"]) for r in messages], [(2, 50), (3, 30), (1, 10)])
        voice = await self.db.weekly_top(G1, 7, "voice", 10)
        self.assertEqual([(r["user_id"], r["value"]) for r in voice], [(3, 90), (4, 40), (2, 5)])
        self.assertEqual(len(await self.db.weekly_top(G1, 7, "messages", 2)), 2)

    async def test_ties_go_to_the_lower_user_id(self):
        await self.counts([(9, 10, 0), (4, 10, 0), (6, 10, 0)])
        self.assertEqual([r["user_id"] for r in await self.db.weekly_top(G1, 7, "messages", 10)], [4, 6, 9])

    async def test_settling_pays_the_top_three_of_each_list(self):
        await self.counts([(1, 100, 10), (2, 80, 10), (3, 60, 40), (4, 40, 50), (5, 25, 300)])
        result = await self.settle()
        self.assertEqual(result["messages"], [(1, 100, 5000), (2, 80, 3000), (3, 60, 1500)])
        self.assertEqual(result["voice"], [(5, 300, 5000), (4, 50, 3000), (3, 40, 1500)])
        wallets = {user: await self.wallet(user) for user in (1, 2, 3, 4, 5)}
        self.assertEqual(wallets, {1: 5000, 2: 3000, 3: 1500 + 1500, 4: 3000, 5: 5000})

    async def test_nobody_below_the_minimum_wins_anything(self):
        await self.counts([(1, 19, 29), (2, 20, 30)])
        result = await self.settle()
        self.assertEqual(result["messages"], [(2, 20, 5000)])
        self.assertEqual(result["voice"], [(2, 30, 5000)])
        self.assertEqual(await self.wallet(1), 0)

    async def test_a_week_with_no_activity_settles_quietly(self):
        result = await self.settle()
        self.assertEqual(result, {"messages": [], "voice": []})
        self.assertIsNone(await self.settle())

    async def test_a_week_is_only_ever_paid_once(self):
        await self.counts([(1, 100, 0)])
        await self.settle()
        self.assertIsNone(await self.settle())
        await self.counts([(2, 500, 0)])  # late counts for a week that is already over change nothing
        self.assertIsNone(await self.settle())
        self.assertEqual((await self.wallet(1), await self.wallet(2)), (5000, 0))

    async def test_each_server_is_settled_on_its_own(self):
        await self.counts([(1, 100, 0)])
        await self.db.weekly_add([(G2, 7, 1, 100, 0)])
        await self.settle()
        self.assertEqual(await self.wallet(1, G2), 0)
        self.assertIsNotNone(await self.settle(guild=G2))
        self.assertEqual(await self.wallet(1, G2), 5000)

    async def test_the_winner_of_a_list_gets_a_first_place_count(self):
        await self.counts([(1, 100, 100), (2, 50, 50)])
        await self.settle()
        self.assertEqual((await self.db.stat_all(G1, 1)).get("weekly_first"), 2)
        self.assertNotIn("weekly_first", await self.db.stat_all(G1, 2))

    async def test_the_last_result_is_remembered(self):
        self.assertIsNone(await self.db.weekly_last(G1))
        await self.counts([(1, 100, 0)])
        await self.settle()
        week, summary = await self.db.weekly_last(G1)
        self.assertEqual((week, summary["messages"], summary["voice"]), (7, [[1, 100, 5000]], []))

    async def test_the_last_result_skips_empty_weeks(self):
        await self.counts([(1, 100, 0)])
        await self.settle()
        await self.settle(week=8)  # nobody did anything
        self.assertEqual((await self.db.weekly_last(G1))[0], 7)

    async def test_a_failed_payment_leaves_the_week_unsettled(self):
        await self.counts([(1, 100, 0)])
        original = self.db._pay

        async def broken(*args):
            raise RuntimeError("disk full")

        self.db._pay = broken
        try:
            with self.assertRaises(RuntimeError):
                await self.settle()
        finally:
            self.db._pay = original
        self.assertEqual(await self.wallet(1), 0)
        self.assertIsNotNone(await self.settle())  # and it can be done properly next time
        self.assertEqual(await self.wallet(1), 5000)

    async def test_old_weeks_are_pruned(self):
        await self.db.weekly_add([(G1, week, USER, 1, 1) for week in (1, 5, 9)])
        await self.db.weekly_prune(6)
        self.assertEqual(await self.db.weekly_get(G1, 5, USER), {"messages": 0, "voice": 0})
        self.assertEqual(await self.db.weekly_get(G1, 9, USER), {"messages": 1, "voice": 1})


class CounterAndBadgeDbTests(DatabaseTestCase):
    async def test_counters_add_up_per_member_and_key(self):
        await self.db.stat_add(G1, USER, "fish")
        await self.db.stat_add(G1, USER, "fish", 4)
        await self.db.stat_add(G1, USER, "work", 2)
        await self.db.stat_add(G1, OTHER, "fish", 7)
        await self.db.stat_add(G2, USER, "fish", 9)
        self.assertEqual(await self.db.stat_all(G1, USER), {"fish": 5, "work": 2})
        self.assertEqual(await self.db.stat_all(G1, OTHER), {"fish": 7})
        self.assertEqual(await self.db.stat_all(G2, USER), {"fish": 9})
        self.assertEqual(await self.db.stat_all(G1, 999), {})

    async def test_a_badge_is_only_new_the_first_time(self):
        self.assertEqual(await self.db.badges_award(G1, USER, ["a", "b"], 100), ["a", "b"])
        self.assertEqual(await self.db.badges_award(G1, USER, ["b", "c"], 200), ["c"])
        self.assertEqual(await self.db.badges_get(G1, USER), {"a": 100, "b": 100, "c": 200})

    async def test_badges_belong_to_one_member_in_one_server(self):
        await self.db.badges_award(G1, USER, ["a"], 100)
        self.assertEqual(await self.db.badges_get(G1, OTHER), {})
        self.assertEqual(await self.db.badges_get(G2, USER), {})
        self.assertEqual(await self.db.badges_award(G2, USER, ["a"], 300), ["a"])

    async def test_awarding_nothing_is_fine(self):
        self.assertEqual(await self.db.badges_award(G1, USER, [], 100), [])

    async def test_a_bio_can_be_set_changed_and_cleared(self):
        self.assertEqual(await self.db.bio_get(G1, USER), "")
        await self.db.bio_set(G1, USER, "hello")
        await self.db.bio_set(G1, USER, "hello again")
        self.assertEqual(await self.db.bio_get(G1, USER), "hello again")
        self.assertEqual(await self.db.bio_get(G2, USER), "")
        await self.db.bio_set(G1, USER, "")
        self.assertEqual(await self.db.bio_get(G1, USER), "")


class UpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_older_database_keeps_its_data_and_gains_the_new_tables(self):
        import os
        import sqlite3
        import tempfile

        from modbot.database import SCHEMA

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "old.db")
            old = sqlite3.connect(path)  # a database as an older version left it: only the old tables
            old.executescript(SCHEMA)
            old.execute("INSERT INTO eco_accounts (guild_id, user_id, wallet, bank) VALUES (1, 2, 345, 6)")
            old.commit()
            old.close()
            db = Database(path)
            await db.connect()
            try:
                account = await db.eco_get(1, 2)
                self.assertEqual((account.wallet, account.bank), (345, 6))
                await db.afk_set(1, 2, "new table works", 1)
                self.assertEqual(await db.afk_all(), [(1, 2, "new table works", 1)])
            finally:
                await db.close()


if __name__ == "__main__":
    unittest.main()
