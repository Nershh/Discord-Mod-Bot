"""Version 12 music: vote-to-skip, saved playlists and the 24/7 "wait in a voice channel" mode."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord

from modbot import music_engine as engine
from modbot.bot import ModBot
from modbot.config import Config
from modbot.music_engine import MusicError, Track
from modbot.utils import ModError


def track(title="Song", url="https://x.example/a", **kwargs):
    return Track(title, url, **kwargs)


# --------------------------------------------------------------------------- the rules, with nothing from Discord in them


class VoteRules(unittest.TestCase):
    def test_it_takes_more_than_half_of_the_listeners(self):
        self.assertEqual([engine.votes_needed(n) for n in (0, 1, 2, 3, 4, 5, 10)], [1, 1, 2, 2, 3, 3, 6])

    def test_votes_are_counted_once_each(self):
        vote = engine.SkipVote()
        first = vote.add(1, [1, 2, 3, 4])
        self.assertEqual((first.votes, first.needed, first.passed, first.already), (1, 3, False, False))
        again = vote.add(1, [1, 2, 3, 4])
        self.assertEqual((again.votes, again.already), (1, True))
        self.assertTrue(vote.add(2, [1, 2, 3, 4]).votes == 2)
        self.assertTrue(vote.add(3, [1, 2, 3, 4]).passed)

    def test_somebody_who_voted_and_left_no_longer_counts(self):
        vote = engine.SkipVote()
        vote.add(1, [1, 2, 3])
        result = vote.add(2, [2, 3])  # 1 has left the voice channel
        self.assertEqual((result.votes, result.needed, result.passed), (1, 2, False))

    def test_a_new_song_starts_a_new_count(self):
        vote = engine.SkipVote()
        vote.add(1, [1, 2, 3])
        vote.reset()
        self.assertEqual(vote.add(2, [1, 2, 3]).votes, 1)


class RejoinRules(unittest.TestCase):
    def test_five_tries_in_ten_minutes_then_wait(self):
        limit = engine.RejoinLimit()
        self.assertEqual([limit.allow(float(t)) for t in range(6)], [True] * 5 + [False])
        self.assertTrue(limit.allow(601.0))  # the first try is more than ten minutes old now
        self.assertFalse(limit.allow(602.0) and limit.allow(603.0) and limit.allow(604.0) and limit.allow(605.0) and limit.allow(606.0))


class PlaylistRules(unittest.TestCase):
    def test_names(self):
        self.assertEqual(engine.clean_playlist_name("  Chill   mix \n"), "Chill mix")
        self.assertEqual(engine.playlist_key("  CHILL   Mix "), engine.playlist_key("chill mix"))
        for bad in ("", "   ", None, "x" * (engine.MAX_PLAYLIST_NAME + 1)):
            with self.assertRaises(MusicError):
                engine.clean_playlist_name(bad)
        self.assertEqual(engine.clean_playlist_name("a\x00b‮c"), "a b c")  # no hidden control characters

    def test_a_song_is_kept_by_its_page_and_comes_back(self):
        original = track("Around the World", "https://soundcloud.com/daft/around", artist="Daft Punk", duration=429, thumbnail="https://img/x.png")
        entry = engine.entry_from_track(original)
        self.assertEqual(entry, {"title": "Around the World", "artist": "Daft Punk", "url": "https://soundcloud.com/daft/around", "seconds": 429})
        back = engine.track_from_entry(entry, 5, "Ana")
        self.assertEqual((back.title, back.artist, back.url, back.duration, back.requester_id, back.requester_name),
                         ("Around the World", "Daft Punk", "https://soundcloud.com/daft/around", 429, 5, "Ana"))

    def test_a_song_that_is_only_a_name_is_kept_as_a_name(self):
        lazy = Track("Song", artist="Band", query="Band - Song")
        entry = engine.entry_from_track(lazy)
        self.assertNotIn("url", entry)
        self.assertEqual(entry["query"], "Band - Song")
        back = engine.track_from_entry(entry)
        self.assertTrue(back.lazy)
        self.assertEqual(back.search_text, "Band - Song")
        self.assertIsNone(engine.entry_from_track(Track("")))

    def test_nothing_odd_in_the_saved_data_is_ever_played(self):
        for bad in (None, "x", 5, [], {}, {"title": "no address"}, {"url": "ftp://x.example/a"}, {"url": "javascript:alert(1)"},
                    {"url": "http://127.0.0.1/a"}, {"url": "http://router/a"}, {"url": "http://192.168.1.1/a"}, {"url": "https://x.example/" + "a" * 700}):
            self.assertIsNone(engine.track_from_entry(bad), bad)
        song = engine.track_from_entry({"title": "T", "url": "https://x.example/a", "seconds": True})
        self.assertIsNone(song.duration)  # a True is not a length
        self.assertIsNone(engine.track_from_entry({"title": "T", "url": "https://x.example/a", "seconds": 10 ** 9}).duration)

    def test_a_playlist_keeps_at_most_fifty_songs(self):
        songs = [track(f"S{i}", f"https://x.example/{i}") for i in range(80)]
        record = engine.playlist_record("Big", 1, "Ana", songs)
        self.assertEqual(len(record["songs"]), engine.MAX_PLAYLIST_SONGS)
        self.assertEqual(record["songs"][0]["title"], "S0")
        self.assertEqual((record["name"], record["by"], record["by_name"]), ("Big", 1, "Ana"))

    def test_reading_saved_data_leaves_out_what_is_broken(self):
        good = {"name": "Good", "by": 1, "songs": []}
        found = engine.read_playlists({"good": good, "a": 5, "b": {"name": "x"}, "c": {"name": 5, "songs": []}, "d": {"name": "y", "songs": "no"}})
        self.assertEqual(found, {"good": good})
        self.assertEqual(engine.read_playlists(None), {})
        self.assertEqual(engine.read_playlists([1, 2]), {})

    def test_the_list_is_plain_words(self):
        self.assertIn("No playlists", engine.format_playlists({}))
        text = engine.format_playlists({
            "b": {"name": "Beta", "songs": [1], "by_name": "Bo"}, "a": {"name": "Alpha *x*", "songs": [1, 2], "by_name": ""},
        })
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("• **Alpha"))
        self.assertIn("2 songs", lines[0])
        self.assertIn("1 song · by Bo", lines[1])
        self.assertNotIn("*x*", text)  # a name can't add its own formatting

    def test_the_new_subcommands_are_filed_where_the_channel_rules_look(self):
        self.assertIn("playlist", engine.PLAYBACK_COMMANDS)  # only works in the music channel
        self.assertIn("options", engine.ADMIN_COMMANDS)  # works anywhere, for staff


# --------------------------------------------------------------------------- the pretend Discord


class Voice:
    """A voice connection that remembers what was done to it."""

    def __init__(self, channel):
        self.channel, self.connected = channel, True
        self.stopped, self.disconnects, self.moves = 0, 0, []

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return True

    def is_paused(self):
        return False

    def stop(self):
        self.stopped += 1

    async def disconnect(self, force=False):
        self.connected = False
        self.disconnects += 1

    async def move_to(self, channel):
        self.moves.append(channel.id)
        self.channel = channel


class Text:
    def __init__(self, id=9):
        self.id, self.said = id, []

    async def send(self, text=None, **kwargs):
        self.said.append(text or "")
        return SimpleNamespace(id=1, edit=AsyncMock(), delete=AsyncMock())


class Guild:
    def __init__(self):
        self.id = 7
        self.voice_client = None
        self.me = SimpleNamespace(id=999)
        self.text = Text()
        self.channels = {9: self.text}

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)


def voice_channel(guild, channel_id, members=()):
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id, channel.mention, channel.guild = channel_id, f"<#{channel_id}>", guild
    channel.members, channel.user_limit, channel.name = list(members), 0, f"voice-{channel_id}"
    channel.permissions_for.return_value = SimpleNamespace(view_channel=True, connect=True, speak=True, administrator=False, move_members=False)
    guild.channels[channel_id] = channel
    return channel


def person(user_id, channel=None, bot=False):
    return SimpleNamespace(id=user_id, bot=bot, mention=f"<@{user_id}>", display_name=f"User{user_id}", voice=SimpleNamespace(channel=channel))


class Reply:
    def __init__(self):
        self.sent, self.deferred = [], False

    async def send_message(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})

    async def defer(self, **kwargs):
        self.deferred = True


class Interaction:
    def __init__(self, guild, user, channel_id=9):
        self.guild, self.user, self.channel_id, self.channel = guild, user, channel_id, None
        self.response, self.edited, self.followed = Reply(), [], []
        self.followup = SimpleNamespace(send=self._follow)

    async def _follow(self, content=None, **kwargs):
        self.followed.append({"content": content, **kwargs})

    async def edit_original_response(self, **kwargs):
        self.edited.append(kwargs)

    async def delete_original_response(self):
        pass


class MusicCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Music")
        self.cog.stay_check.cancel()  # the real loop waits for a Discord login that never comes in a test
        self.guild = Guild()
        self.lounge = voice_channel(self.guild, 41)
        self.room = voice_channel(self.guild, 42)
        self.staff: set[int] = set()
        for patcher in (
            patch("modbot.ranks.is_staff", new=AsyncMock(side_effect=lambda db, member: member.id in self.staff)),
            patch.dict(type(self.cog).go_home.__globals__, {"STAY_REJOIN_DELAY": 0}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        await self.bot.db.set_json(7, "music", {"channel_id": 9, "message_id": 1})

    async def asyncTearDown(self):
        for task in list(self.cog._tasks):
            task.cancel()
        await self.bot.close()

    def listening(self, channel, *people):
        """Put people in the voice channel and the bot (playing) there too."""
        channel.members[:] = list(people)
        for one in people:
            one.voice = SimpleNamespace(channel=channel)
        self.guild.voice_client = Voice(channel)

    def player(self, current=None):
        # the player class of the module the bot really loaded (the bot loads each cog module afresh)
        player = type(self.cog).skip_or_vote.__globals__["GuildPlayer"](self.cog, self.guild, 50)
        player.text_channel_id = 9
        player.queue.current = current or track("Now", requester_id=1)
        self.cog.players[7] = player
        return player


# --------------------------------------------------------------------------- vote to skip


class VoteToSkip(MusicCase):
    async def switch(self, on):
        config = await self.bot.db.get_json(7, "music")
        config["vote_skip"] = on
        await self.bot.db.set_json(7, "music", config)

    async def test_without_the_switch_anybody_skips_at_once(self):
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        player = self.player()
        outcome = await self.cog.skip_or_vote(player, b)
        self.assertTrue(outcome.skipped)
        self.assertIn("<@11> skipped **Now**", outcome.public)
        self.assertEqual(self.guild.voice_client.stopped, 1)

    async def test_with_the_switch_a_vote_is_counted_and_the_majority_skips(self):
        await self.switch(True)
        a, b, c, d = person(10), person(11), person(12), person(13)
        self.listening(self.lounge, a, b, c, d)
        player = self.player()  # asked for by user 1, who is not in the room
        first = await self.cog.skip_or_vote(player, a)
        self.assertFalse(first.skipped)
        self.assertIn("voted to skip **Now** (1 of 3 votes needed)", first.public)
        self.assertEqual(self.guild.voice_client.stopped, 0)
        again = await self.cog.skip_or_vote(player, a)
        self.assertEqual(again.public, "")  # nothing new for the channel
        self.assertIn("already voted", again.private)
        second = await self.cog.skip_or_vote(player, b)
        self.assertIn("2 of 3", second.public)
        third = await self.cog.skip_or_vote(player, c)
        self.assertTrue(third.skipped)
        self.assertIn("skipped by vote (3/3)", third.public)
        self.assertEqual(self.guild.voice_client.stopped, 1)
        self.assertEqual(player.votes.voters, set())  # the next song starts clean

    async def test_the_person_who_asked_for_the_song_skips_it_at_once(self):
        await self.switch(True)
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        player = self.player(current=track("Mine", requester_id=11))
        self.assertTrue((await self.cog.skip_or_vote(player, b)).skipped)

    async def test_staff_skip_at_once(self):
        await self.switch(True)
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        self.staff.add(12)
        player = self.player()
        self.assertTrue((await self.cog.skip_or_vote(player, c)).skipped)

    async def test_a_lone_listener_skips_at_once(self):
        await self.switch(True)
        a = person(10)
        self.listening(self.lounge, a, person(500, bot=True))  # the other bot doesn't count as a listener
        player = self.player()
        self.assertTrue((await self.cog.skip_or_vote(player, a)).skipped)

    async def test_with_nothing_playing_it_says_so(self):
        self.listening(self.lounge, person(10))
        player = self.player()
        player.queue.current = None
        with self.assertRaises(ModError):
            await self.cog.skip_or_vote(player, person(10))

    async def test_the_skip_command_answers_everybody_for_a_skip_and_only_you_for_a_vote(self):
        await self.switch(True)
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        self.player()
        voted = Interaction(self.guild, a)
        await self.cog.music_skip.callback(self.cog, voted)
        self.assertTrue(voted.response.sent[0]["content"].startswith("🗳️"))
        self.assertNotIn("ephemeral", voted.response.sent[0])
        again = Interaction(self.guild, a)
        await self.cog.music_skip.callback(self.cog, again)
        self.assertTrue(again.response.sent[0]["ephemeral"])
        self.assertIn("already voted", again.response.sent[0]["content"])

    async def test_the_skip_button_counts_the_same_way(self):
        await self.switch(True)
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        player = self.player()
        private = await self.cog._do_button(player, "skip", a)
        self.assertIn("Your vote is counted", private)
        self.assertTrue(any("voted to skip" in line for line in self.guild.text.said))
        await self.cog._do_button(player, "skip", b)
        self.assertEqual(self.guild.voice_client.stopped, 1)

    async def test_a_new_song_forgets_the_votes(self):
        await self.switch(True)
        a, b, c = person(10), person(11), person(12)
        self.listening(self.lounge, a, b, c)
        player = self.player()
        await self.cog.skip_or_vote(player, a)
        self.assertEqual(len(player.votes.voters), 1)
        player.votes.reset()
        result = await self.cog.skip_or_vote(player, b)
        self.assertEqual(result.public.count("1 of 2"), 1)


# --------------------------------------------------------------------------- saved playlists


class SavedPlaylists(MusicCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.ana, self.bo, self.cy = person(10), person(11), person(12)
        self.listening(self.lounge, self.ana, self.bo, self.cy)
        self.player_ = self.player(current=track("Now", "https://x.example/now", artist="Band", duration=100, requester_id=10))
        self.player_.queue.add([track("Two", "https://x.example/2"), Track("Three", artist="Group", query="Group - Three")])

    async def run_command(self, user, action, name=None):
        interaction = Interaction(self.guild, user)
        await self.cog.music_playlist.callback(self.cog, interaction, action, name)
        return interaction

    async def stored(self):
        return engine.read_playlists(await self.bot.db.get_json(7, engine.PLAYLISTS_KEY))

    async def test_saving_keeps_what_is_playing_and_what_is_waiting(self):
        done = await self.run_command(self.ana, "save", "  Chill   Mix ")
        self.assertIn("saved the playlist **Chill Mix** (3 songs)", done.response.sent[0]["content"])
        record = (await self.stored())["chill mix"]
        self.assertEqual([s["title"] for s in record["songs"]], ["Now", "Two", "Three"])
        self.assertEqual((record["by"], record["name"]), (10, "Chill Mix"))
        self.assertEqual(record["songs"][2]["query"], "Group - Three")  # a song that was only a name stays a name

    async def test_saving_again_updates_it_and_says_so(self):
        await self.run_command(self.ana, "save", "Mix")
        again = await self.run_command(self.ana, "save", "MIX")
        self.assertIn("updated the playlist", again.response.sent[0]["content"])
        self.assertEqual(len(await self.stored()), 1)

    async def test_somebody_else_cannot_overwrite_but_staff_can(self):
        await self.run_command(self.ana, "save", "Mix")
        with self.assertRaises(ModError) as caught:
            await self.run_command(self.bo, "save", "mix")
        self.assertIn("made by someone else", str(caught.exception))
        self.staff.add(11)
        await self.run_command(self.bo, "save", "mix")
        self.assertEqual((await self.stored())["mix"]["by"], 11)

    async def test_nothing_to_save_from_an_empty_queue(self):
        self.player_.queue.current = None
        self.player_.queue.pending.clear()
        with self.assertRaises(ModError) as caught:
            await self.run_command(self.ana, "save", "Empty")
        self.assertIn("nothing to save", str(caught.exception))
        self.assertEqual(await self.stored(), {})

    async def test_a_bad_name_is_explained(self):
        for name in (None, "   ", "x" * 60):
            with self.assertRaises(ModError, msg=repr(name)):
                await self.run_command(self.ana, "save", name)

    async def test_a_server_holds_twenty_five(self):
        for number in range(engine.MAX_PLAYLISTS):
            await self.run_command(self.ana, "save", f"List {number}")
        with self.assertRaises(ModError) as caught:
            await self.run_command(self.ana, "save", "One too many")
        self.assertIn(str(engine.MAX_PLAYLISTS), str(caught.exception))
        await self.run_command(self.ana, "save", "List 3")  # updating one that exists is still fine

    async def test_the_list_is_private(self):
        await self.run_command(self.ana, "save", "Mix")
        shown = await self.run_command(self.bo, "list")
        sent = shown.response.sent[0]
        self.assertTrue(sent["ephemeral"])
        self.assertIn("**Mix** — 3 songs", sent["embed"].description)

    async def test_deleting_is_for_the_owner_and_staff(self):
        await self.run_command(self.ana, "save", "Mix")
        with self.assertRaises(ModError):
            await self.run_command(self.bo, "delete", "mix")
        self.assertEqual(len(await self.stored()), 1)
        gone = await self.run_command(self.ana, "delete", "mix")
        self.assertIn("Deleted the playlist **Mix**", gone.response.sent[0]["content"])
        self.assertIsNone(await self.bot.db.get_json(7, engine.PLAYLISTS_KEY))  # the last one removes the saved data too
        with self.assertRaises(ModError):
            await self.run_command(self.ana, "delete", "mix")

    async def test_staff_can_delete_anyones(self):
        await self.run_command(self.ana, "save", "Mix")
        self.staff.add(12)
        await self.run_command(self.cy, "delete", "Mix")
        self.assertEqual(await self.stored(), {})

    def play_setup(self):
        self.player_.start_if_idle = AsyncMock()
        self.cog._check_request = AsyncMock(return_value=(9, self.lounge))
        self.cog._join = AsyncMock(return_value=self.player_)

    async def test_playing_adds_the_songs_for_the_person_who_asked(self):
        await self.run_command(self.ana, "save", "Mix")
        self.player_.queue.current = None
        self.player_.queue.pending.clear()
        self.play_setup()
        done = await self.run_command(self.bo, "play", "MIX")
        queued = self.player_.queue.pending
        self.assertEqual([t.title for t in queued], ["Now", "Two", "Three"])
        self.assertTrue(all(t.requester_id == 11 for t in queued))
        self.assertTrue(queued[2].lazy)
        embed = done.edited[0]["embed"]
        self.assertIn("Added 3 songs from “Mix”", embed.title)
        self.player_.start_if_idle.assert_awaited_once()

    async def test_playing_an_unknown_playlist_says_so(self):
        self.play_setup()
        with self.assertRaises(ModError) as caught:
            await self.run_command(self.bo, "play", "Nope")
        self.assertIn("no playlist called “Nope”", str(caught.exception))

    async def test_what_is_over_the_limits_is_left_out_and_said(self):
        await self.run_command(self.ana, "save", "Mix")
        self.play_setup()
        self.player_.queue.pending.clear()
        self.player_.queue.pending.extend(track(f"Q{i}", f"https://x.example/q{i}", requester_id=11) for i in range(engine.MAX_IMPORT - 1))
        done = await self.run_command(self.bo, "play", "Mix")  # bo already has 49 waiting: one more fits
        self.assertEqual(done.edited[0]["embed"].title.split()[1:3], ["Added", "1"])
        self.assertIn("2 didn't fit in the queue", done.edited[0]["embed"].description)

    async def test_songs_from_youtube_are_left_out_when_youtube_is_off(self):
        self.player_.queue.add([track("Tube", "https://www.youtube.com/watch?v=abc")])
        await self.run_command(self.ana, "save", "Mix")
        self.player_.queue.pending.clear()
        self.play_setup()
        with patch.object(engine, "YOUTUBE", False):
            done = await self.run_command(self.bo, "play", "Mix")
        self.assertNotIn("Tube", [t.title for t in self.player_.queue.pending])
        self.assertIn("1 couldn't be used", done.edited[0]["embed"].description)

    async def test_a_playlist_whose_songs_cannot_be_used_is_refused(self):
        await self.bot.db.set_json(7, engine.PLAYLISTS_KEY, {"bad": {"name": "Bad", "by": 1, "songs": [{"url": "http://192.168.0.1/x"}, 5]}})
        self.play_setup()
        with self.assertRaises(ModError) as caught:
            await self.run_command(self.bo, "play", "Bad")
        self.assertIn("None of the songs", str(caught.exception))

    async def test_names_are_suggested_as_you_type(self):
        await self.run_command(self.ana, "save", "Chill Mix")
        await self.run_command(self.ana, "save", "Party")
        interaction = Interaction(self.guild, self.bo)
        shown = await self.cog.playlist_names(interaction, "ch")
        self.assertEqual([(c.name, c.value) for c in shown], [("Chill Mix", "Chill Mix")])
        everything = await self.cog.playlist_names(interaction, "")
        self.assertEqual([c.value for c in everything], ["Chill Mix", "Party"])

    async def test_a_wrong_action_is_explained(self):
        with self.assertRaises(ModError):
            await self.run_command(self.ana, "explode", "Mix")


# --------------------------------------------------------------------------- 24/7 mode


class StayMode(MusicCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.joined = []

        async def connect(channel):
            self.joined.append(channel.id)
            self.guild.voice_client = Voice(channel)

        self.cog._connect = connect

    async def test_the_options_are_saved_and_the_bot_joins(self):
        notes = await self.cog.save_options(self.guild, vote_skip=True, stay_channel_id=41)
        self.assertEqual(notes, [])
        config = await self.bot.db.get_json(7, "music")
        self.assertEqual((config["vote_skip"], config["stay_channel_id"], config["channel_id"]), (True, 41, 9))  # the rest is kept
        self.assertEqual(self.joined, [41])
        self.assertTrue(self.cog.stays_here(self.guild))

    async def test_changing_only_one_option_leaves_the_other(self):
        await self.cog.save_options(self.guild, vote_skip=True, stay_channel_id=41)
        await self.cog.save_options(self.guild, vote_skip=False)
        config = await self.bot.db.get_json(7, "music")
        self.assertEqual((config["vote_skip"], config["stay_channel_id"]), (False, 41))

    async def test_switching_it_off_leaves_the_channel(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        voice = self.guild.voice_client
        await self.cog.save_options(self.guild, stay_channel_id=0)
        self.assertNotIn("stay_channel_id", await self.bot.db.get_json(7, "music"))
        self.assertEqual(voice.disconnects, 1)
        self.assertFalse(self.cog.stays_here(self.guild))

    async def test_it_does_not_leave_people_who_are_listening(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        player = self.player()
        await self.cog.save_options(self.guild, stay_channel_id=0)
        self.assertEqual(self.guild.voice_client.disconnects, 0)
        self.assertFalse(player.closed)
        if player._alone_task:
            player._alone_task.cancel()

    async def test_the_music_bot_must_be_set_up_first(self):
        await self.bot.db.delete_json(7, "music")
        with self.assertRaises(ModError):
            await self.cog.save_options(self.guild, stay_channel_id=41)

    async def test_only_a_voice_channel_will_do(self):
        for wrong in (9, 12345):
            with self.assertRaises(ModError):
                await self.cog.save_options(self.guild, stay_channel_id=wrong)
        self.assertNotIn("stay_channel_id", await self.bot.db.get_json(7, "music"))

    async def test_a_channel_the_bot_may_not_enter_is_refused_before_saving(self):
        self.lounge.permissions_for.return_value = SimpleNamespace(view_channel=True, connect=False, speak=True, administrator=False, move_members=False)
        with self.assertRaises(ModError) as caught:
            await self.cog.save_options(self.guild, vote_skip=True, stay_channel_id=41)
        self.assertIn("Connect", str(caught.exception))
        self.assertNotIn("vote_skip", await self.bot.db.get_json(7, "music"))  # nothing was changed

    async def test_a_failed_join_is_reported_not_raised(self):
        async def fail(channel):
            raise ModError("Discord wouldn't let me in.")

        self.cog._connect = fail
        notes = await self.cog.save_options(self.guild, stay_channel_id=41)
        self.assertEqual(notes, ["Discord wouldn't let me in."])
        self.assertEqual((await self.bot.db.get_json(7, "music"))["stay_channel_id"], 41)  # it stays set, and is tried again later

    async def test_the_settings_are_read_back_at_start_up(self):
        await self.bot.db.set_json(7, "music", {"channel_id": 9, "stay_channel_id": 42})
        with patch.object(ModBot, "guilds", new_callable=PropertyMock, return_value=[self.guild]):
            await self.cog.load_stays()
        self.assertEqual(self.cog._stay, {7: 42})
        await self.bot.db.set_json(7, "music", {"channel_id": 9})
        await self.cog.load_stay(7)
        self.assertEqual(self.cog._stay, {})

    async def test_waiting_in_the_channel_means_no_idle_leave_and_no_alone_leave(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        player = self.player()
        await player._finished()
        self.assertIsNone(player._idle_task)
        self.assertNotIn("leave in a few minutes", " ".join(self.guild.text.said))
        player.check_alone()  # nobody is in the room
        self.assertIsNone(player._alone_task)

    async def test_elsewhere_the_usual_leaving_still_happens(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        self.guild.voice_client.channel = self.room  # somebody asked for music from another room
        player = self.player()
        await player._finished()
        self.assertIsNotNone(player._idle_task)
        self.assertIn("leave in a few minutes", " ".join(self.guild.text.said))
        player.check_alone()
        self.assertIsNotNone(player._alone_task)
        player._idle_task.cancel()
        player._alone_task.cancel()

    async def test_without_the_mode_it_is_all_as_before(self):
        self.listening(self.lounge)
        player = self.player()
        await player._finished()
        self.assertIsNotNone(player._idle_task)
        player._idle_task.cancel()

    async def test_when_the_music_stops_the_bot_goes_back_to_its_channel(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        self.cog.go_home = AsyncMock(return_value="")
        player = self.player()
        await player.close()
        await asyncio.sleep(0)
        self.cog.go_home.assert_called_once_with(self.guild)

    async def test_without_the_mode_nothing_is_rejoined(self):
        self.cog.go_home = AsyncMock(return_value="")
        self.listening(self.lounge, person(10))
        player = self.player()
        await player.close()
        await asyncio.sleep(0)
        self.cog.go_home.assert_not_called()

    async def test_being_disconnected_or_moved_sends_the_bot_home(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        me = SimpleNamespace(id=999, guild=self.guild)
        self.cog.go_home_soon = MagicMock()
        await self.cog.on_voice_state_update(me, SimpleNamespace(channel=self.lounge), SimpleNamespace(channel=None))
        self.assertEqual(self.cog.go_home_soon.call_count, 1)
        await self.cog.on_voice_state_update(me, SimpleNamespace(channel=self.lounge), SimpleNamespace(channel=self.room))
        self.assertEqual(self.cog.go_home_soon.call_count, 2)
        await self.cog.on_voice_state_update(me, SimpleNamespace(channel=None), SimpleNamespace(channel=self.lounge))  # arriving home is fine
        await self.cog.on_voice_state_update(SimpleNamespace(id=5, guild=self.guild), SimpleNamespace(channel=self.lounge), SimpleNamespace(channel=None))
        self.assertEqual(self.cog.go_home_soon.call_count, 2)

    async def test_without_the_mode_a_disconnect_is_just_a_disconnect(self):
        me = SimpleNamespace(id=999, guild=self.guild)
        self.cog.go_home_soon = MagicMock()
        await self.cog.on_voice_state_update(me, SimpleNamespace(channel=self.lounge), SimpleNamespace(channel=None))
        self.cog.go_home_soon.assert_not_called()

    async def test_going_home_joins_moves_or_does_nothing(self):
        self.cog._stay[7] = 41
        self.assertEqual(await self.cog.go_home(self.guild, delay=0), "")
        self.assertEqual(self.joined, [41])
        await self.cog.go_home(self.guild, delay=0)  # already there
        self.assertEqual(self.joined, [41])
        self.guild.voice_client.channel = self.room
        await self.cog.go_home(self.guild, delay=0)  # somebody dragged me away
        self.assertEqual(self.guild.voice_client.moves, [41])

    async def test_it_waits_while_people_are_listening_somewhere_else(self):
        self.cog._stay[7] = 41
        self.listening(self.room, person(10))
        self.player()
        await self.cog.go_home(self.guild, delay=0)
        self.assertEqual((self.joined, self.guild.voice_client.moves), ([], []))

    async def test_it_never_hammers_discord(self):
        self.cog._stay[7] = 41
        tries = []

        async def never(channel):
            tries.append(channel.id)

        self.cog._connect = never  # "connects" but never ends up connected
        results = [await self.cog.go_home(self.guild, delay=0) for _ in range(7)]
        self.assertEqual(len(tries), 5)
        self.assertEqual(results[:5], [""] * 5)
        self.assertIn("too many times", results[5])

    async def test_it_does_nothing_while_the_bot_is_shutting_down(self):
        self.cog._stay[7] = 41
        self.cog._stopping = True
        await self.cog.go_home(self.guild, delay=0)
        self.cog.go_home_soon(self.guild)
        self.assertEqual(self.joined, [])
        self.assertEqual(self.cog._tasks, set())

    async def test_a_deleted_channel_is_not_a_crash(self):
        self.cog._stay[7] = 777  # no such channel any more
        self.assertEqual(await self.cog.go_home(self.guild, delay=0), "")
        self.assertEqual(self.joined, [])

    async def test_the_check_every_few_minutes_rejoins(self):
        self.cog._stay[7] = 41
        with patch.object(self.bot, "get_guild", return_value=self.guild):
            await self.cog.stay_check.coro(self.cog)
        self.assertEqual(self.joined, [41])

    async def test_turning_the_music_bot_off_ends_24_7_mode(self):
        await self.cog.save_options(self.guild, stay_channel_id=41)
        voice = self.guild.voice_client
        interaction = Interaction(self.guild, person(10))
        interaction.guild.id = 7
        await self.cog.music_off.callback(self.cog, interaction)
        self.assertEqual(self.cog._stay, {})
        self.assertEqual(voice.disconnects, 1)
        self.assertIsNone(await self.bot.db.get_json(7, "music"))

    async def test_the_options_command_shows_and_changes_things(self):
        staff = person(10, self.lounge)
        shown = Interaction(self.guild, staff)
        await self.cog.music_options.callback(self.cog, shown, None, None)
        self.assertIn("Vote to skip: **off**", shown.followed[0]["content"])
        self.assertIn("Stay in a voice channel: **off**", shown.followed[0]["content"])
        changed = Interaction(self.guild, staff)
        await self.cog.music_options.callback(self.cog, changed, True, True)
        text = changed.followed[0]["content"]
        self.assertIn("Vote to skip: **on**", text)
        self.assertIn("on, in <#41>", text)
        self.assertEqual(self.joined, [41])
        off = Interaction(self.guild, staff)
        await self.cog.music_options.callback(self.cog, off, None, False)
        self.assertIn("Stay in a voice channel: **off**", off.followed[0]["content"])
        self.assertIn("Vote to skip: **on**", off.followed[0]["content"])

    async def test_staying_needs_you_to_be_in_a_voice_channel(self):
        interaction = Interaction(self.guild, person(10))
        with self.assertRaises(ModError):
            await self.cog.music_options.callback(self.cog, interaction, None, True)


# --------------------------------------------------------------------------- the shared checks of a song request


class RequestChecks(MusicCase):
    async def test_you_have_to_be_in_a_voice_channel(self):
        interaction = Interaction(self.guild, person(10, None))
        with self.assertRaises(ModError) as caught:
            await self.cog._check_request(interaction)
        self.assertIn("Join a voice channel first", str(caught.exception))

    async def test_the_room_left_for_one_person(self):
        ana = person(10)
        self.assertEqual(self.cog._room_for(self.guild, ana), engine.MAX_IMPORT)
        player = self.player()
        player.queue.add([track(f"Q{i}", f"https://x.example/{i}", requester_id=10) for i in range(engine.MAX_IMPORT)])
        with self.assertRaises(ModError) as caught:
            self.cog._room_for(self.guild, ana)
        self.assertIn("already have", str(caught.exception))
        self.assertEqual(self.cog._room_for(self.guild, person(11)), engine.MAX_QUEUE - engine.MAX_IMPORT)
        player.queue.add([track(f"R{i}", f"https://x.example/r{i}", requester_id=11) for i in range(engine.MAX_QUEUE - engine.MAX_IMPORT)])
        with self.assertRaises(ModError) as caught:
            self.cog._room_for(self.guild, person(12))
        self.assertIn("queue is full", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
