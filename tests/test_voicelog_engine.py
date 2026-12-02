import unittest
from types import SimpleNamespace

from modbot import voicelog_engine as engine
from modbot.voicelog_engine import (
    CATEGORIES,
    CATEGORY_OF_KIND,
    FLAGS,
    Hints,
    VoiceEvent,
    VoiceView,
    category_for,
    describe,
    diff,
)

LOBBY, ROOM = 10, 20


def view(channel=None, **flags):
    return VoiceView(channel_id=channel, **flags)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class DiffTests(unittest.TestCase):
    def kinds(self, before, after):
        return [event.kind for event in diff(before, after)]

    def test_joining_leaving_and_moving(self):
        self.assertEqual(diff(view(), view(LOBBY)), [VoiceEvent("join", None, LOBBY)])
        self.assertEqual(diff(view(LOBBY), view()), [VoiceEvent("leave", LOBBY, None)])
        self.assertEqual(diff(view(LOBBY), view(ROOM)), [VoiceEvent("move", LOBBY, ROOM)])

    def test_nothing_changing_says_nothing(self):
        self.assertEqual(diff(view(LOBBY), view(LOBBY)), [])
        self.assertEqual(diff(view(), view()), [])

    def test_each_switch_has_its_own_event_both_ways(self):
        for name, turned_on, turned_off in FLAGS:
            self.assertEqual(self.kinds(view(LOBBY), view(LOBBY, **{name: True})), [turned_on], name)
            self.assertEqual(self.kinds(view(LOBBY, **{name: True}), view(LOBBY)), [turned_off], name)

    def test_the_event_names_the_channel_it_happened_in(self):
        [event] = diff(view(LOBBY), view(LOBBY, stream=True))
        self.assertEqual((event.before, event.after), (LOBBY, LOBBY))

    def test_switches_are_ignored_while_joining_leaving_or_moving(self):
        # They arrive already on or off; only the join/leave/move is news.
        self.assertEqual(self.kinds(view(), view(LOBBY, self_mute=True)), ["join"])
        self.assertEqual(self.kinds(view(LOBBY, self_mute=True), view()), ["leave"])
        self.assertEqual(self.kinds(view(LOBBY), view(ROOM, self_deaf=True)), ["move"])
        self.assertEqual(self.kinds(view(None, self_mute=True), view(None)), [])

    def test_deafening_yourself_and_muting_at_once_is_one_line(self):
        self.assertEqual(self.kinds(view(LOBBY), view(LOBBY, self_mute=True, self_deaf=True)), ["self_deaf"])
        self.assertEqual(self.kinds(view(LOBBY, self_mute=True, self_deaf=True), view(LOBBY)), ["self_undeaf"])

    def test_a_server_mute_and_a_self_mute_together_are_both_kept(self):
        self.assertEqual(self.kinds(view(LOBBY), view(LOBBY, mute=True, self_mute=True)), ["server_mute", "self_mute"])

    def test_deafening_without_muting_is_just_the_deafen(self):
        self.assertEqual(self.kinds(view(LOBBY, self_mute=True), view(LOBBY, self_mute=True, self_deaf=True)), ["self_deaf"])

    def test_several_changes_come_out_in_a_fixed_order(self):
        events = self.kinds(view(LOBBY), view(LOBBY, video=True, stream=True, mute=True))
        self.assertEqual(events, ["server_mute", "stream_on", "camera_on"])


class VoiceViewTests(unittest.TestCase):
    def test_reads_a_discord_voice_state(self):
        state = SimpleNamespace(
            channel=SimpleNamespace(id=LOBBY), mute=True, deaf=False, self_mute=False, self_deaf=True,
            self_stream=True, self_video=False,
        )
        self.assertEqual(
            VoiceView.of(state),
            VoiceView(LOBBY, mute=True, deaf=False, self_mute=False, self_deaf=True, stream=True, video=False),
        )

    def test_not_in_voice(self):
        self.assertEqual(VoiceView.of(SimpleNamespace(channel=None)), VoiceView())

    def test_how_someone_arrives(self):
        self.assertEqual(view(LOBBY).tags(), [])
        self.assertEqual(view(LOBBY, self_mute=True, deaf=True, video=True).tags(), ["muted", "deafened", "camera on"])
        self.assertEqual(view(LOBBY, stream=True).tags(), ["streaming"])


class CategoryTests(unittest.TestCase):
    def test_every_event_belongs_to_a_known_switch(self):
        for kind, category in CATEGORY_OF_KIND.items():
            self.assertIn(category, CATEGORIES, kind)
        for _, turned_on, turned_off in FLAGS:
            self.assertIn(turned_on, CATEGORY_OF_KIND)
            self.assertIn(turned_off, CATEGORY_OF_KIND)

    def test_a_move_or_disconnect_by_a_moderator_moves_to_the_moderator_switch(self):
        self.assertEqual(category_for(VoiceEvent("move", 1, 2), None), "movement")
        self.assertEqual(category_for(VoiceEvent("move", 1, 2), 99), "moderator")
        self.assertEqual(category_for(VoiceEvent("leave", 1, None), 99), "moderator")
        self.assertEqual(category_for(VoiceEvent("join", None, 1), 99), "movement")
        self.assertEqual(category_for(VoiceEvent("self_mute", 1, 1), None), "self")
        self.assertEqual(category_for(VoiceEvent("stream_on", 1, 1), None), "streams")
        self.assertEqual(category_for(VoiceEvent("server_mute", 1, 1), 99), "moderator")


class HintTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.hints = Hints(clock=self.clock)

    def test_a_server_mute_names_the_moderator_for_that_member_only(self):
        self.hints.add(1, "server_mute", 99, target=5)
        self.assertIsNone(self.hints.claim(1, "server_mute", target=6))
        hint = self.hints.claim(1, "server_mute", target=5)
        self.assertEqual(hint.by, 99)
        self.assertIsNone(self.hints.claim(1, "server_mute", target=5))  # used up

    def test_a_hint_for_one_kind_is_not_used_for_another(self):
        self.hints.add(1, "server_mute", 99, target=5)
        self.assertIsNone(self.hints.claim(1, "server_deaf", target=5))
        self.assertIsNone(self.hints.claim(1, "server_unmute", target=5))

    def test_a_move_matches_the_channel_people_were_moved_to(self):
        self.hints.add(1, "move", 99, channel_id=ROOM, count=1)
        self.assertIsNone(self.hints.claim(1, "move", channel_id=LOBBY))
        self.assertEqual(self.hints.claim(1, "move", channel_id=ROOM).by, 99)

    def test_one_entry_covers_as_many_people_as_it_says(self):
        self.hints.add(1, "leave", 99, count=2)
        self.assertEqual(self.hints.claim(1, "leave").by, 99)
        self.assertEqual(self.hints.claim(1, "leave").by, 99)
        self.assertIsNone(self.hints.claim(1, "leave"))

    def test_servers_do_not_share_hints(self):
        self.hints.add(1, "leave", 99)
        self.assertIsNone(self.hints.claim(2, "leave"))

    def test_old_hints_are_not_used(self):
        self.hints.add(1, "leave", 99)
        self.clock.now += engine.MATCH_WINDOW_SECONDS + 1
        self.assertIsNone(self.hints.claim(1, "leave"))

    def test_a_hint_just_inside_the_window_still_counts(self):
        self.hints.add(1, "leave", 99)
        self.clock.now += engine.MATCH_WINDOW_SECONDS - 0.5
        self.assertIsNotNone(self.hints.claim(1, "leave"))

    def test_the_oldest_matching_hint_goes_first(self):
        self.hints.add(1, "leave", 11)
        self.clock.now += 1
        self.hints.add(1, "leave", 22)
        self.assertEqual(self.hints.claim(1, "leave").by, 11)
        self.assertEqual(self.hints.claim(1, "leave").by, 22)

    def test_a_count_of_zero_or_less_still_covers_one_member(self):
        self.hints.add(1, "leave", 99, count=0)
        self.assertIsNotNone(self.hints.claim(1, "leave"))
        self.assertIsNone(self.hints.claim(1, "leave"))

    def test_the_list_never_grows_without_limit(self):
        for index in range(engine.MAX_HINTS + 50):
            self.hints.add(1, "leave", index)
        self.assertLessEqual(len(self.hints._by_guild[1]), engine.MAX_HINTS)


class DescribeTests(unittest.TestCase):
    def show(self, channel_id):
        return f"#{channel_id}"

    def words(self, event, **kwargs):
        return describe(event, "@Ann", show=self.show, **kwargs)

    def test_every_event_has_words(self):
        for kind in CATEGORY_OF_KIND:
            title, text = self.words(VoiceEvent(kind, LOBBY, ROOM))
            self.assertTrue(title and text, kind)
            self.assertIn("@Ann", text)

    def test_joining_names_the_channel_and_how_they_arrived(self):
        title, text = self.words(VoiceEvent("join", None, LOBBY), arrived_as=["muted", "deafened"])
        self.assertEqual(title, "🔊 Joined voice")
        self.assertEqual(text, "@Ann joined #10 (muted, deafened)")

    def test_a_move_names_both_channels(self):
        _, text = self.words(VoiceEvent("move", LOBBY, ROOM))
        self.assertEqual(text, "@Ann moved from #10 to #20")

    def test_a_moderator_move_and_disconnect_say_who(self):
        title, text = self.words(VoiceEvent("move", LOBBY, ROOM), by=99)
        self.assertEqual(title, "🚚 Moved by a moderator")
        self.assertIn("By: <@99>", text)
        title, text = self.words(VoiceEvent("leave", LOBBY, None), by=99)
        self.assertEqual(title, "🔌 Disconnected by a moderator")
        self.assertIn("was disconnected from #10", text)

    def test_a_server_mute_says_who(self):
        _, text = self.words(VoiceEvent("server_mute", LOBBY, LOBBY), by=99)
        self.assertIn("muted by a moderator", text)
        self.assertTrue(text.endswith("By: <@99>"))

    def test_an_ordinary_leave_has_no_moderator(self):
        title, text = self.words(VoiceEvent("leave", LOBBY, None))
        self.assertEqual((title, text), ("🔇 Left voice", "@Ann left #10"))

    def test_the_default_channel_wording(self):
        _, text = describe(VoiceEvent("join", None, 77), "@Ann")
        self.assertEqual(text, "@Ann joined <#77>")
        _, text = describe(VoiceEvent("join", None, None), "@Ann")
        self.assertEqual(text, "@Ann joined *a channel*")


if __name__ == "__main__":
    unittest.main()
