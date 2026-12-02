import random
import unittest
from unittest import mock

from modbot import music_engine as m
from modbot.music_engine import MusicError, Query, Queue, Track

TRACK_PAGE = """<!DOCTYPE html><html><head>
<title>Never Gonna Give You Up - song and lyrics by Rick Astley | Spotify</title>
<meta property="og:title" content="Never Gonna Give You Up"/>
<meta property="og:description" content="Rick Astley · Whenever You Need Somebody · Song · 1987"/>
<meta name="music:musician_description" content="Rick Astley"/>
</head><body></body></html>"""

LIST_PAGE = """<html><head><meta property="og:title" content="Road Trip &amp; Chill"/></head><body>
<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"state":{"data":{"entity":{
"name":"Road Trip","type":"playlist","trackList":[
{"uri":"spotify:track:aaa","title":"Song A","subtitle":"Artist A","duration":1000},
{"uri":"spotify:track:bbb","title":"Song &amp; B","subtitle":"Artist\\u00a0B, Artist C"},
{"uri":"spotify:track:aaa","title":"Song A","subtitle":"Artist A"},
{"uri":"spotify:episode:zzz","title":"A podcast","subtitle":"Somebody"},
{"title":"","subtitle":"Nobody"}]}}}}}}</script></body></html>"""


class ClassifyTests(unittest.TestCase):
    def test_a_name_is_a_search(self):
        self.assertEqual(m.classify("  never gonna give you up "), Query("search", "never gonna give you up"))

    def test_nothing_is_empty(self):
        for text in ("", "   ", None, "<>"):
            self.assertEqual(m.classify(text).kind, "empty", text)

    def test_a_very_long_name_is_cut(self):
        self.assertEqual(len(m.classify("a" * 1000).value), m.MAX_QUERY)

    def test_text_that_mentions_a_link_is_still_a_search(self):
        self.assertEqual(m.classify("play https://youtu.be/x for me").kind, "search")

    def test_a_soundcloud_or_file_link_is_a_url(self):
        for link in ("https://soundcloud.com/a/b", "https://on.soundcloud.com/abc", "http://example.com/song.mp3"):
            self.assertEqual(m.classify(link), Query("url", link), link)

    YOUTUBE_LINKS = (
        "https://www.youtube.com/watch?v=abc", "https://youtu.be/abc", "https://music.youtube.com/watch?v=abc",
        "https://m.youtube.com/watch?v=abc", "https://youtube.com/playlist?list=PL1", "HTTPS://WWW.YOUTUBE.COM/watch?v=abc",
        "https://www.youtube-nocookie.com/embed/abc", "https://www.youtubekids.com/watch?v=abc",
        "<https://youtu.be/abc>", "https://youtube.com:443/watch?v=abc", "https://rr1---sn-a.googlevideo.com/videoplayback",
    )

    def test_youtube_is_on_by_default_so_its_links_are_urls(self):
        self.assertTrue(m.YOUTUBE)
        for link in self.YOUTUBE_LINKS:
            self.assertEqual(m.classify(link).kind, "url", link)
        self.assertEqual(m.classify("<https://youtu.be/abc>"), Query("url", "https://youtu.be/abc"))

    def test_with_youtube_switched_off_its_links_are_refused_in_every_spelling(self):
        with mock.patch.object(m, "YOUTUBE", False):
            for link in self.YOUTUBE_LINKS:
                query = m.classify(link)
                self.assertEqual((query.kind, query.value), ("unsupported", m.NO_YOUTUBE), link)

    def test_the_refusal_says_what_to_do_instead(self):
        self.assertIn("SoundCloud", m.NO_YOUTUBE)
        self.assertIn("YouTube", m.NO_YOUTUBE)

    def test_other_sites_that_only_look_like_youtube_are_left_alone(self):
        with mock.patch.object(m, "YOUTUBE", False):
            for link in ("https://notyoutube.com/a.mp3", "https://youtube.com.example.org/a.mp3", "https://example.com/youtube.com/a.mp3"):
                self.assertEqual(m.classify(link).kind, "url", link)

    def test_the_switch_can_be_turned_both_ways(self):
        try:
            m.set_youtube(False)
            self.assertFalse(m.YOUTUBE)
            m.set_youtube(True)
            self.assertTrue(m.YOUTUBE)
            m.set_youtube(0)
            self.assertIs(m.YOUTUBE, False)
        finally:
            m.set_youtube(True)

    def test_link_hints_follow_the_switch(self):
        self.assertEqual(m.link_kinds(), "a YouTube, SoundCloud or Spotify link")
        with mock.patch.object(m, "YOUTUBE", False):
            self.assertEqual(m.link_kinds(), "a SoundCloud or Spotify link")
            self.assertNotIn("YouTube", m.classify("https://music.apple.com/x").value)
            self.assertNotIn("YouTube", m.friendly_error("Unsupported URL: https://x.example"))
        self.assertIn("YouTube", m.classify("https://music.apple.com/x").value)

    def test_angle_brackets_around_a_link_are_removed(self):
        self.assertEqual(m.classify("<https://soundcloud.com/a/b>"), Query("url", "https://soundcloud.com/a/b"))

    def test_spotify_songs_albums_and_playlists(self):
        for kind in ("track", "album", "playlist"):
            link = f"https://open.spotify.com/{kind}/4cOdK2wGLETKBW3PvgPWqT?si=abc123"
            self.assertEqual(
                m.classify(link),
                Query("spotify", f"https://open.spotify.com/{kind}/4cOdK2wGLETKBW3PvgPWqT", kind, "4cOdK2wGLETKBW3PvgPWqT"),
            )

    def test_spotify_links_with_a_language_part_or_embed_work(self):
        for link in ("https://open.spotify.com/intl-de/track/4cOdK2wGLETKBW3PvgPWqT",
                     "https://open.spotify.com/intl-pt-br/track/4cOdK2wGLETKBW3PvgPWqT",
                     "https://open.spotify.com/embed/track/4cOdK2wGLETKBW3PvgPWqT"):
            query = m.classify(link)
            self.assertEqual((query.kind, query.spotify_type, query.spotify_id), ("spotify", "track", "4cOdK2wGLETKBW3PvgPWqT"), link)

    def test_a_spotify_uri_works(self):
        query = m.classify("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")
        self.assertEqual((query.kind, query.spotify_type), ("spotify", "playlist"))

    def test_spotify_artists_and_podcasts_are_not_playable(self):
        for link in ("https://open.spotify.com/artist/4cOdK2wGLETKBW3PvgPWqT", "spotify:show:4cOdK2wGLETKBW3PvgPWqT",
                     "https://open.spotify.com/episode/4cOdK2wGLETKBW3PvgPWqT"):
            self.assertEqual(m.classify(link).kind, "unsupported", link)

    def test_a_spotify_page_that_is_not_music_is_not_playable(self):
        self.assertEqual(m.classify("https://open.spotify.com/user/someone").kind, "unsupported")

    def test_spotify_short_links_are_opened_first(self):
        self.assertEqual(m.classify("https://spotify.link/AbC123").kind, "spotify_short")

    def test_other_music_services_are_explained(self):
        for link, name in (("https://music.apple.com/us/album/x/1", "Apple Music"), ("https://www.deezer.com/track/1", "Deezer"),
                           ("https://tidal.com/browse/track/1", "Tidal"), ("https://music.amazon.com/albums/x", "Amazon Music"),
                           ("https://link.deezer.com/s/x", "Deezer")):
            query = m.classify(link)
            self.assertEqual(query.kind, "unsupported", link)
            self.assertIn(name, query.value)

    def test_links_into_somebodys_own_network_are_refused(self):
        for link in ("http://localhost/x", "http://127.0.0.1:8080/x", "http://192.168.1.1/admin", "http://10.0.0.5/x",
                     "http://172.16.0.9/x", "http://169.254.169.254/latest/meta-data", "http://[::1]/x", "http://[fd00::1]/x",
                     "http://router/x", "http://2130706433/x", "http://0x7f.0.0.1/x", "http://printer.local/x",
                     "http://nas.home/x", "http://app.internal/x", "http://thing.localhost/x", "http://0.0.0.0/x"):
            query = m.classify(link)
            self.assertEqual((query.kind, "public websites" in query.value), ("unsupported", True), link)

    def test_public_addresses_are_fine(self):
        for link in ("http://8.8.8.8/x.mp3", "https://example.co.uk/a", "https://[2606:4700:4700::1111]/x", "https://sub.example.com:8443/a?b=c"):
            self.assertEqual(m.classify(link).kind, "url", link)

    def test_a_lookalike_host_is_not_mistaken_for_a_service(self):
        self.assertEqual(m.classify("https://notdeezer.com/x").kind, "url")
        self.assertEqual(m.classify("https://open.spotify.com.evil.example/track/4cOdK2wGLETKBW3PvgPWqT").kind, "url")


class SpotifyPageTests(unittest.TestCase):
    def test_a_song_page_gives_title_and_artist(self):
        self.assertEqual(m.parse_spotify_track(TRACK_PAGE), ("Never Gonna Give You Up", "Rick Astley"))

    def test_the_artist_comes_from_the_page_title_when_the_tag_is_missing(self):
        page = TRACK_PAGE.replace('<meta name="music:musician_description" content="Rick Astley"/>', "")
        self.assertEqual(m.parse_spotify_track(page), ("Never Gonna Give You Up", "Rick Astley"))

    def test_the_artist_comes_from_the_description_as_a_last_resort(self):
        page = TRACK_PAGE.replace('<meta name="music:musician_description" content="Rick Astley"/>', "")
        page = page.replace("song and lyrics by Rick Astley | Spotify", "Spotify")
        self.assertEqual(m.parse_spotify_track(page), ("Never Gonna Give You Up", "Rick Astley"))

    def test_the_title_comes_from_the_page_title_when_the_tag_is_missing(self):
        page = TRACK_PAGE.replace('<meta property="og:title" content="Never Gonna Give You Up"/>', "")
        self.assertEqual(m.parse_spotify_track(page)[0], "Never Gonna Give You Up")

    def test_escaped_characters_and_single_quotes_are_read(self):
        page = "<meta content='Tom &amp; Jerry&#39;s Song' property='og:title'><meta property=\"music:musician_description\" content=\"A &amp; B\">"
        self.assertEqual(m.parse_spotify_track(page), ("Tom & Jerry's Song", "A & B"))

    def test_a_page_without_a_song_gives_nothing(self):
        self.assertIsNone(m.parse_spotify_track("<html><body>nothing</body></html>"))
        self.assertIsNone(m.parse_spotify_track(""))

    def test_a_playlist_gives_its_songs_once_each_and_only_songs(self):
        name, songs = m.parse_spotify_list(LIST_PAGE)
        self.assertEqual(name, "Road Trip & Chill")
        self.assertEqual(songs, [("Song A", "Artist A"), ("Song & B", "Artist B, Artist C")])

    def test_the_name_falls_back_to_the_data(self):
        name, _ = m.parse_spotify_list(LIST_PAGE.replace('<meta property="og:title" content="Road Trip &amp; Chill"/>', ""))
        self.assertEqual(name, "Road Trip")

    def test_the_limit_is_respected(self):
        tracks = ",".join('{"uri":"spotify:track:%03d","title":"T%d","subtitle":"A"}' % (i, i) for i in range(80))
        page = '<script id="__NEXT_DATA__" type="application/json">{"list":[%s]}</script>' % tracks
        self.assertEqual(len(m.parse_spotify_list(page)[1]), m.MAX_IMPORT)
        self.assertEqual(len(m.parse_spotify_list(page, limit=3)[1]), 3)

    def test_a_broken_or_missing_data_block_gives_an_empty_list(self):
        self.assertEqual(m.parse_spotify_list("<html></html>"), ("Spotify playlist", []))
        broken = '<script id="__NEXT_DATA__" type="application/json">{not json</script>'
        self.assertEqual(m.parse_spotify_list(broken)[1], [])


class SpotifyGenericPageTests(unittest.TestCase):
    """Spotify sometimes hands out its empty "shell" page; searching for its title would play a random video."""

    SHELL = '<html><head><title>Spotify - Web Player: Music for everyone</title><meta property="og:title" content="Spotify"/></head></html>'

    def test_the_shell_page_is_not_a_song(self):
        self.assertIsNone(m.parse_spotify_track(self.SHELL))
        self.assertIsNone(m.parse_spotify_track('<meta property="og:title" content="Spotify – Web Player"/>'))
        self.assertIsNone(m.parse_spotify_track('<title>Spotify</title>'))

    def test_a_song_that_is_called_spotify_is_still_a_song(self):
        page = '<meta property="og:title" content="Spotify Is Dead"/><meta name="music:musician_description" content="Band"/>'
        self.assertEqual(m.parse_spotify_track(page), ("Spotify Is Dead", "Band"))

    def test_the_shell_title_falls_back_to_the_page_heading(self):
        page = ('<meta property="og:title" content="Spotify"/>'
                '<title>Song One - song and lyrics by Band One | Spotify</title>')
        self.assertEqual(m.parse_spotify_track(page)[0], "Song One")

    def test_the_length_of_a_song(self):
        page = '<meta name="music:duration" content="213"/>'
        self.assertEqual(m.parse_spotify_duration(page), 213)
        self.assertIsNone(m.parse_spotify_duration(""))
        self.assertIsNone(m.parse_spotify_duration('<meta name="music:duration" content="soon"/>'))
        self.assertIsNone(m.parse_spotify_duration('<meta name="music:duration" content="2"/>'))
        self.assertIsNone(m.parse_spotify_duration(f'<meta name="music:duration" content="{m.MAX_SECONDS + 1}"/>'))


def video(title, channel="Some Channel", duration=200, **extra):
    return {"title": title, "channel": channel, "duration": duration, "url": "https://youtu.be/" + title[:3], **extra}


class PickMatchTests(unittest.TestCase):
    def pick(self, entries, title="Song One", artist="Band One", seconds=None):
        best = m.pick_match(entries, title, artist, seconds)
        return None if best is None else entries.index(best)

    def test_the_real_song_beats_a_cover_that_came_first(self):
        entries = [video("Song One (cover) - some guy"), video("Band One - Song One (Official Video)", "Band One")]
        self.assertEqual(self.pick(entries), 1)

    def test_sped_up_and_karaoke_copies_lose(self):
        entries = [video("Song One (sped up) Band One"), video("Song One karaoke - Band One"), video("Band One - Song One", "BandOneVEVO")]
        self.assertEqual(self.pick(entries), 2)

    def test_a_version_that_spotify_also_names_is_not_penalised(self):
        entries = [video("Band One - Song One (Live at Wembley)", "Band One"), video("Band One - Song One (Live)", "Band One", duration=300)]
        self.assertEqual(self.pick(entries, title="Song One (Live)"), 0)  # equal: YouTube's own order stays

    def test_a_different_song_by_the_same_artist_is_not_a_match(self):
        entries = [video("Band One - Totally Other Thing", "Band One"), video("Band One - Another One", "Band One")]
        self.assertIsNone(self.pick(entries))

    def test_the_automatic_topic_channel_is_preferred(self):
        entries = [video("Song One - Band One lyrics", "Lyric Guy"), video("Song One", "Band One - Topic")]
        self.assertEqual(self.pick(entries), 1)

    def test_the_length_helps_to_choose(self):
        entries = [video("Band One - Song One (extended)", "Band One", duration=480), video("Band One - Song One", "Band One", duration=214)]
        self.assertEqual(self.pick(entries, seconds=213), 1)

    def test_without_a_length_the_first_good_one_stays(self):
        entries = [video("Band One - Song One", "Band One", duration=480), video("Band One - Song One", "Band One", duration=214)]
        self.assertEqual(self.pick(entries), 0)

    def test_accents_and_brackets_do_not_matter(self):
        entries = [video("Beyonce - Halo", "Beyoncé")]
        self.assertEqual(self.pick(entries, title="Halo (Remastered 2020) [feat. Somebody]", artist="Beyoncé"), 0)
        self.assertEqual(self.pick([video("Halo - Beyonce")], title="Halo - 2011 Remaster", artist="Beyoncé"), 0)

    def test_only_the_first_artist_is_needed(self):
        entries = [video("Artist A - Song One", "Artist A")]
        self.assertEqual(self.pick(entries, artist="Artist A, Artist B"), 0)

    def test_nothing_to_choose_from(self):
        self.assertIsNone(self.pick([]))
        self.assertIsNone(m.pick_match([{"url": "x"}], "Song One", "Band One"))


class TrackTests(unittest.TestCase):
    def test_label_and_link(self):
        track = Track("Song", "https://soundcloud.com/x", artist="Band")
        self.assertEqual(track.label(), "Band – Song")
        self.assertEqual(track.link(), "[Band – Song](https://soundcloud.com/x)")
        self.assertEqual(Track("Song").link(), "Song")

    def test_link_text_cannot_break_the_formatting(self):
        text = Track("a [b] *c* _d_ `e` | f", "https://x.example/y").link()
        self.assertEqual(text.count("["), 1)
        self.assertEqual(text.count("]"), 1)
        for bad in ("*c*", "_d_", "`"):
            self.assertNotIn(bad, text)

    def test_a_long_title_is_cut(self):
        self.assertLessEqual(len(Track("x" * 500, "https://x.example").link(40)), 40 + len("[](https://x.example)"))

    def test_a_song_without_a_page_is_lazy_and_knows_what_to_search_for(self):
        track = Track("Song", artist="Band")
        self.assertTrue(track.lazy)
        self.assertEqual(track.search_text, "Band - Song")
        self.assertEqual(Track("Song", query="special words").search_text, "special words")
        self.assertEqual(Track("Song").search_text, "Song")
        self.assertFalse(Track("Song", "https://x.example").lazy)


def songs(*names: str) -> list[Track]:
    return [Track(n, f"https://x.example/{n}", duration=60) for n in names]


class QueueTests(unittest.TestCase):
    def test_songs_play_in_order_then_it_ends(self):
        q = Queue()
        q.add(songs("a", "b"))
        self.assertEqual([q.advance().title, q.advance().title, q.advance()], ["a", "b", None])
        self.assertIsNone(q.current)

    def test_play_next_goes_to_the_front_in_order(self):
        q = Queue()
        q.add(songs("a", "b"))
        q.add(songs("x", "y"), front=True)
        self.assertEqual([t.title for t in q.pending], ["x", "y", "a", "b"])

    def test_the_queue_has_a_limit_and_says_how_many_fit(self):
        q = Queue()
        self.assertEqual(q.add(songs(*[str(i) for i in range(m.MAX_QUEUE + 20)])), m.MAX_QUEUE)
        self.assertEqual((len(q), q.room), (m.MAX_QUEUE, 0))
        self.assertEqual(q.add(songs("late")), 0)
        self.assertEqual(q.add(songs("late"), front=True), 0)

    def test_repeating_one_song_replays_it_until_it_is_skipped(self):
        q = Queue()
        q.add(songs("a", "b"))
        q.advance()
        q.loop = "track"
        self.assertEqual(q.advance().title, "a")
        self.assertEqual(q.advance().title, "a")
        self.assertEqual(q.advance(skip=True).title, "b")
        self.assertEqual(q.pending, [])  # a skipped, repeating song is not kept

    def test_repeating_the_queue_puts_finished_songs_at_the_back(self):
        q = Queue()
        q.add(songs("a", "b"))
        q.loop = "queue"
        order = [q.advance().title for _ in range(5)]
        self.assertEqual(order, ["a", "b", "a", "b", "a"])

    def test_repeating_the_queue_with_one_song_keeps_playing_it(self):
        q = Queue()
        q.add(songs("a"))
        q.loop = "queue"
        self.assertEqual([q.advance().title for _ in range(3)], ["a", "a", "a"])

    def test_a_full_repeating_queue_does_not_grow_past_the_limit(self):
        q = Queue()
        q.add(songs(*[str(i) for i in range(m.MAX_QUEUE)]))
        q.loop = "queue"
        q.advance()
        for _ in range(5):
            q.advance()
            self.assertLessEqual(len(q), m.MAX_QUEUE)

    def test_shuffle_keeps_the_same_songs(self):
        q = Queue()
        q.add(songs(*"abcdefghij"))
        q.shuffle(random.Random(1))
        self.assertEqual(sorted(t.title for t in q.pending), list("abcdefghij"))
        self.assertNotEqual([t.title for t in q.pending], list("abcdefghij"))

    def test_remove_uses_the_numbers_people_see(self):
        q = Queue()
        q.add(songs("a", "b", "c"))
        self.assertEqual(q.remove(2).title, "b")
        self.assertEqual([t.title for t in q.pending], ["a", "c"])

    def test_remove_and_jump_explain_a_wrong_number(self):
        q = Queue()
        with self.assertRaises(MusicError) as caught:
            q.remove(1)
        self.assertIn("empty", caught.exception.message)
        q.add(songs("a", "b"))
        for number in (0, 3, -1):
            for action in (q.remove, q.jump):
                with self.assertRaises(MusicError) as caught:
                    action(number)
                self.assertIn("1 to 2", caught.exception.message)
        self.assertEqual(len(q), 2)

    def test_jump_makes_a_song_next(self):
        q = Queue()
        q.add(songs("a", "b", "c"))
        self.assertEqual(q.jump(3).title, "c")
        self.assertEqual([t.title for t in q.pending], ["c", "a", "b"])

    def test_move(self):
        q = Queue()
        q.add(songs("a", "b", "c", "d"))
        q.move(4, 1)
        self.assertEqual([t.title for t in q.pending], ["d", "a", "b", "c"])
        q.move(1, 99)
        self.assertEqual([t.title for t in q.pending], ["a", "b", "c", "d"])
        q.move(2, 0)
        self.assertEqual([t.title for t in q.pending], ["b", "a", "c", "d"])

    def test_clear_returns_how_many_and_keeps_what_is_playing(self):
        q = Queue()
        q.add(songs("a", "b", "c"))
        q.advance()
        self.assertEqual(q.clear(), 2)
        self.assertEqual((q.current.title, len(q)), ("a", 0))

    def test_total_time_ignores_unknown_lengths(self):
        q = Queue()
        q.add([Track("a", "u", duration=60), Track("b", "u", duration=None), Track("c", "u", duration=30)])
        self.assertEqual(q.total_seconds(), 90)


class TextTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual([m.format_duration(x) for x in (None, 0, 5, 65, 3599, 3600, 3725, -4)],
                         ["?:??", "0:00", "0:05", "1:05", "59:59", "1:00:00", "1:02:05", "0:00"])

    def test_progress_bar_moves_and_never_overflows(self):
        self.assertEqual(m.progress_bar(0, 100, 10), "🔘" + "▬" * 9)
        self.assertEqual(m.progress_bar(50, 100, 10), "▬" * 5 + "🔘" + "▬" * 4)
        self.assertEqual(m.progress_bar(999, 100, 10), "▬" * 9 + "🔘")
        self.assertEqual(m.progress_bar(5, None, 10), "▬" * 10)
        self.assertEqual(m.progress_bar(5, 0, 10), "▬" * 10)
        self.assertEqual(m.progress_bar(-5, 100, 10), "🔘" + "▬" * 9)

    def test_queue_pages(self):
        q = Queue()
        self.assertEqual(m.page_count(q), 1)
        self.assertIn("Nothing is waiting", m.format_queue(q))
        q.add(songs(*[f"s{i}" for i in range(25)]))
        self.assertEqual(m.page_count(q), 3)
        first, last = m.format_queue(q, 1).splitlines(), m.format_queue(q, 3).splitlines()
        self.assertEqual((len(first), len(last)), (10, 5))
        self.assertTrue(first[0].startswith("`1.`"))
        self.assertTrue(last[0].startswith("`21.`"))
        self.assertEqual(m.format_queue(q, 99), m.format_queue(q, 3))
        self.assertEqual(m.format_queue(q, -4), m.format_queue(q, 1))

    def test_volume_is_kept_in_range(self):
        self.assertEqual([m.clamp_volume(x) for x in (-5, 0, 1, 50, 100, 101, 5000)], [1, 1, 1, 50, 100, 100, 100])

    def test_errors_become_plain_sentences(self):
        cases = {
            "ERROR: [youtube] x: Sign in to confirm you’re not a bot": "robot",
            "Sign in to confirm your age. This video may be inappropriate": "age-restricted",
            "Private video. Sign in if you've been granted access": "private",
            "The uploader has not made this video available in your country": "isn't available where",
            "Video unavailable. This video has been removed": "isn't available any more",
            "Unsupported URL: https://x.example": "don't know how",
            "Requested format is not available": m.rerun_launcher(),
            "HTTP Error 429: Too Many Requests": "too often",
            "This live event will begin in 2 hours": "Live streams",
            "<urlopen error [Errno -3] Temporary failure in name resolution>": "reach the site",
            "something nobody has seen before": "different song",
        }
        for raw, expected in cases.items():
            self.assertIn(expected, m.friendly_error(raw), raw)

    def test_the_missing_audio_sentence_names_the_file_that_fits_the_system(self):
        for on_windows, mentioned, other in ((True, "start-bot.bat", "install-pi.sh"), (False, "./install-pi.sh", "start-bot.bat")):
            with mock.patch.object(m, "on_windows", return_value=on_windows):
                text = m.friendly_error("Requested format is not available")
            self.assertIn(f"run {mentioned} again", text)
            self.assertNotIn(other, text)

    def test_the_rerun_helpers_follow_the_system(self):
        with mock.patch.object(m, "on_windows", return_value=True):
            self.assertEqual(m.rerun_launcher(), "start-bot.bat")
            self.assertEqual(m.rerun_sentence(), "Close the bot window and run start-bot.bat again")
        with mock.patch.object(m, "on_windows", return_value=False):
            self.assertEqual(m.rerun_launcher(), "./install-pi.sh")
            self.assertTrue(m.rerun_sentence().startswith("Run ./install-pi.sh again"))
            self.assertNotIn("window", m.rerun_sentence())  # there is no bot window on a Pi

    def test_on_windows_reads_the_real_system(self):
        with mock.patch.object(m.sys, "platform", "win32"):
            self.assertTrue(m.on_windows())
        with mock.patch.object(m.sys, "platform", "linux"):
            self.assertFalse(m.on_windows())

    def test_errors_never_show_the_raw_text(self):
        self.assertNotIn("Traceback", m.friendly_error("Traceback (most recent call last): boom"))

    def test_error_sentences_never_point_people_at_youtube_when_it_is_off(self):
        with mock.patch.object(m, "YOUTUBE", False):
            self._no_youtube_in_errors()

    def _no_youtube_in_errors(self):
        for raw in ("Sign in to confirm you’re not a bot", "Unsupported URL: https://x.example", "nothing special", "429",
                    "Requested format is not available", "age-restricted"):
            self.assertNotIn("YouTube", m.friendly_error(raw), raw)


class YtdlpResultTests(unittest.TestCase):
    def test_the_chosen_format_is_used(self):
        self.assertEqual(m.pick_audio_url({"url": "https://a.example/audio"}), "https://a.example/audio")

    def test_otherwise_the_best_audio_only_format_is_used(self):
        info = {"formats": [
            {"url": "https://v.example/video", "acodec": "aac", "vcodec": "avc1", "abr": 200},
            {"url": "https://a.example/low", "acodec": "opus", "vcodec": "none", "abr": 50},
            {"url": "https://a.example/high", "acodec": "opus", "vcodec": "none", "abr": 130},
            {"url": "https://x.example/silent", "acodec": "none", "vcodec": "avc1"},
            {"url": "not a link", "acodec": "opus", "vcodec": "none", "abr": 999},
        ]}
        self.assertEqual(m.pick_audio_url(info), "https://a.example/high")

    def test_a_format_with_video_is_better_than_nothing(self):
        info = {"formats": [{"url": "https://v.example/video", "acodec": "aac", "vcodec": "avc1"}]}
        self.assertEqual(m.pick_audio_url(info), "https://v.example/video")

    def test_nothing_playable_gives_none(self):
        self.assertIsNone(m.pick_audio_url({}))
        self.assertIsNone(m.pick_audio_url({"formats": [{"url": "https://x.example", "acodec": "none"}]}))

    def test_a_video_becomes_a_track(self):
        info = {"title": "Song", "webpage_url": "https://soundcloud.com/band/song", "duration": 215.0,
                "thumbnails": [{"url": "https://t.example/1"}, {"url": "https://t.example/2"}], "artist": "Band"}
        track = m.track_from_info(info, requester_id=5, requester_name="Ann")
        self.assertEqual((track.title, track.url, track.duration, track.thumbnail, track.artist),
                         ("Song", "https://soundcloud.com/band/song", 215, "https://t.example/2", "Band"))
        self.assertEqual((track.requester_id, track.requester_name), (5, "Ann"))

    def test_a_flat_youtube_entry_gets_a_watch_link(self):
        track = m.track_from_info({"id": "abc123", "title": "T", "ie_key": "Youtube", "url": "abc123"})
        self.assertEqual(track.url, "https://www.youtube.com/watch?v=abc123")

    def test_an_entry_from_another_site_without_an_address_gets_none(self):
        self.assertEqual(m.track_from_info({"id": "1", "title": "T", "ie_key": "Soundcloud", "url": "1"}).url, "")
        self.assertEqual(m.track_from_info({"id": "1", "title": "T", "url": "https://soundcloud.com/a/b"}).url, "https://soundcloud.com/a/b")

    def test_with_youtube_on_the_safety_net_lets_everything_through(self):
        for info in ({"extractor": "youtube"}, {"ie_key": "Youtube", "id": "abc"}, {"webpage_url": "https://youtu.be/abc"}):
            m.check_not_youtube(info)

    def test_nothing_from_youtube_gets_through_when_it_is_switched_off(self):
        bad = [
            {"extractor": "youtube", "title": "x"},
            {"extractor_key": "YoutubeTab", "title": "x"},
            {"ie_key": "Youtube", "id": "abc"},
            {"webpage_url": "https://www.youtube.com/watch?v=abc"},
            {"original_url": "https://youtu.be/abc"},
            {"url": "https://rr3---sn-x.googlevideo.com/videoplayback?id=1"},
            {"manifest_url": "https://www.youtube.com/api/manifest/dash"},
            {"title": "List", "entries": [{"url": "https://soundcloud.com/a/b"}, {"ie_key": "Youtube", "url": "abc"}]},
            {"title": "List", "entries": ({"webpage_url": "https://music.youtube.com/watch?v=1"},)},
        ]
        with mock.patch.object(m, "YOUTUBE", False):
            for info in bad:
                with self.assertRaises(MusicError, msg=str(info)) as caught:
                    m.check_not_youtube(info)
                self.assertEqual(caught.exception.message, m.NO_YOUTUBE)

    def test_everything_else_is_let_through(self):
        good = [
            {"extractor": "soundcloud", "webpage_url": "https://soundcloud.com/a/b", "url": "https://cf-media.sndcdn.com/x.mp3"},
            {"ie_key": "Soundcloud", "url": "https://soundcloud.com/a/b"},
            {"title": "File", "url": "https://example.com/song.mp3"},
            {"title": "List", "entries": [{"url": "https://soundcloud.com/a/b"}, None, "text", {"title": "no link"}]},
            {"title": "A video called youtube.com tips", "url": "https://example.com/a.mp3"},
            {}, None, "text",
        ]
        with mock.patch.object(m, "YOUTUBE", False):
            for info in good:
                m.check_not_youtube(info)

    def test_a_lazy_song_keeps_its_details_when_found(self):
        lazy = Track("Song", artist="Band", query="Band - Song", requester_id=7, requester_name="Bo")
        found = m.track_from_info({"title": "Song (Official Audio)", "webpage_url": "https://soundcloud.com/x", "duration": 100}, fallback=lazy)
        self.assertEqual((found.artist, found.requester_id, found.requester_name, found.url), ("Band", 7, "Bo", "https://soundcloud.com/x"))

    def test_live_streams_and_marathons_are_refused(self):
        for info in ({"is_live": True}, {"live_status": "is_upcoming"}):
            with self.assertRaises(MusicError):
                m.check_playable(info)
        with self.assertRaises(MusicError):
            m.check_playable({"duration": m.MAX_SECONDS + 1})
        m.check_playable({"duration": m.MAX_SECONDS})
        m.check_playable({})


class StopwatchTests(unittest.TestCase):
    def test_only_playing_time_counts(self):
        now = [100.0]
        watch = m.Stopwatch(lambda: now[0])
        self.assertEqual(watch.seconds(), 0)
        watch.start()
        now[0] += 10
        self.assertEqual(watch.seconds(), 10)
        watch.pause()
        now[0] += 500
        self.assertEqual(watch.seconds(), 10)
        watch.pause()  # pausing twice changes nothing
        watch.resume()
        now[0] += 5
        self.assertEqual(watch.seconds(), 15)
        watch.resume()  # resuming twice changes nothing
        now[0] += 5
        self.assertEqual(watch.seconds(), 20)
        watch.start()
        self.assertEqual(watch.seconds(), 0)
        watch.stop()
        now[0] += 3
        self.assertEqual(watch.seconds(), 0)


if __name__ == "__main__":
    unittest.main()
