import asyncio
import unittest
from unittest import mock

from modbot import music_engine as m
from modbot import music_sources as src
from modbot.music_engine import MusicError, Track

TRACK_PAGE = """<title>Song One - song and lyrics by Band One | Spotify</title>
<meta property="og:title" content="Song One"/><meta name="music:musician_description" content="Band One"/>"""
LIST_PAGE = """<meta property="og:title" content="Mix"/><script id="__NEXT_DATA__" type="application/json">{"l":[
{"uri":"spotify:track:a1","title":"One","subtitle":"Ann"},{"uri":"spotify:track:b2","title":"Two","subtitle":"Bo"}]}</script>"""


def entry(vid, title="T", duration=100, **extra):
    return {"id": vid, "title": title, "url": f"https://soundcloud.com/band/{vid}", "duration": duration,
            "ie_key": "Soundcloud", **extra}


class FakeYtdlp:
    """Stands in for yt_dlp.YoutubeDL: answers by what it is asked for, and remembers every request."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def factory(self, options):
        outer = self

        class One:
            def extract_info(self, target, download=False):
                outer.calls.append((target, options))
                answer = outer.answers(target) if callable(outer.answers) else outer.answers[target]
                if isinstance(answer, Exception):
                    raise answer
                return answer

        return One()


def make(answers=None, pages=None):
    ytdlp = FakeYtdlp(answers or {})
    visited = []

    async def fetch(url):
        visited.append(url)
        answer = (pages or {})[url]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, tuple) else (url, answer)

    return src.Sources(ytdlp_factory=ytdlp.factory, fetch_page=fetch), ytdlp, visited


def run(coro):
    return asyncio.run(coro)


class SearchTests(unittest.TestCase):
    def test_a_name_finds_the_first_result(self):
        sources, ytdlp, _ = make({"ytsearch3:lofi beats": {"entries": [entry("aaa", "Lofi Beats", 180), entry("bbb")]}})
        result = run(sources.lookup(m.classify("lofi beats"), requester_id=5, requester_name="Ann"))
        (track,) = result.tracks
        self.assertEqual((track.title, track.url, track.duration), ("Lofi Beats", "https://soundcloud.com/band/aaa", 180))
        self.assertEqual((track.requester_id, track.requester_name), (5, "Ann"))
        self.assertFalse(result.is_list)
        self.assertEqual(ytdlp.calls[0][1]["extract_flat"], True)

    def test_live_streams_and_marathons_are_skipped(self):
        answers = {"ytsearch3:x": {"entries": [entry("l", live_status="is_live"), entry("m", duration=m.MAX_SECONDS + 5),
                                               entry("u", live_status="is_upcoming"), None, entry("ok", "Fine")]}}
        sources, *_ = make(answers)
        self.assertEqual(run(sources.lookup(m.classify("x"))).tracks[0].title, "Fine")

    def test_nothing_found_says_so(self):
        sources, *_ = make({"ytsearch3:zzz": {"entries": []}})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify("zzz")))
        self.assertIn("couldn't find anything", caught.exception.message)

    def test_an_empty_or_unsupported_request_is_explained(self):
        sources, ytdlp, _ = make()
        for text, needle in (("", "song name"), ("https://tidal.com/browse/track/1", "Tidal"), ("http://192.168.0.1/x", "public")):
            with self.assertRaises(MusicError) as caught:
                run(sources.lookup(m.classify(text)))
            self.assertIn(needle, caught.exception.message)
        self.assertEqual(ytdlp.calls, [])  # nothing was looked up

    def test_the_options_keep_the_bot_safe_and_quiet(self):
        sources, ytdlp, _ = make({"ytsearch3:x": {"entries": [entry("a")]}})
        run(sources.lookup(m.classify("x")))
        options = ytdlp.calls[0][1]
        self.assertTrue(options["noplaylist"] and options["skip_download"] and options["quiet"])
        self.assertTrue(options["ignoreconfig"])


class LinkTests(unittest.TestCase):
    def test_a_video_link_is_one_song(self):
        url = "https://soundcloud.com/band/abc"
        info = {"title": "Vid", "webpage_url": url, "duration": 200}
        sources, ytdlp, _ = make({url: info})
        result = run(sources.lookup(m.classify(url)))
        self.assertEqual([t.url for t in result.tracks], [url])
        self.assertEqual(ytdlp.calls[0][1]["extract_flat"], "in_playlist")

    def test_a_link_without_its_own_page_address_keeps_the_link(self):
        url = "https://example.com/song.mp3"
        sources, *_ = make({url: {"title": "File", "duration": 10}})
        self.assertEqual(run(sources.lookup(m.classify(url))).tracks[0].url, url)

    def test_a_live_link_is_refused(self):
        url = "https://soundcloud.com/band/live"
        sources, *_ = make({url: {"title": "Live", "is_live": True}})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(url)))
        self.assertIn("Live streams", caught.exception.message)

    def test_a_playlist_link_gives_a_list_with_its_name(self):
        url = "https://soundcloud.com/band/sets/PL1"
        sources, *_ = make({url: {"title": "My List", "entries": [entry("a"), None, entry("b"), {"title": "no link"}]}})
        result = run(sources.lookup(m.classify(url)))
        self.assertEqual((result.title, result.is_list, len(result.tracks)), ("My List", True, 2))

    def test_a_big_playlist_is_cut(self):
        url = "https://soundcloud.com/band/sets/PL1"
        sources, *_ = make({url: {"title": "Big", "entries": [entry(f"v{i}") for i in range(80)]}})
        self.assertEqual(len(run(sources.lookup(m.classify(url))).tracks), m.MAX_IMPORT)

    def test_an_empty_playlist_is_explained(self):
        url = "https://soundcloud.com/band/sets/PL1"
        sources, *_ = make({url: {"title": "Empty", "entries": []}})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(url)))
        self.assertIn("any playable songs", caught.exception.message)

    def test_a_lookup_error_becomes_a_sentence(self):
        url = "https://soundcloud.com/band/gone"
        sources, *_ = make({url: RuntimeError("ERROR: Video unavailable. This video has been removed")})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(url)))
        self.assertEqual(caught.exception.message, m.friendly_error("unavailable"))
        self.assertNotIn("ERROR", caught.exception.message)

    def test_a_result_that_is_not_a_dict_is_handled(self):
        sources, *_ = make({"ytsearch3:x": None})
        with self.assertRaises(MusicError):
            run(sources.lookup(m.classify("x")))

    def test_a_missing_yt_dlp_says_what_to_do(self):
        def missing(options):
            raise MusicError("The music add-on (yt-dlp) isn't installed. run start-bot.bat")

        sources = src.Sources(ytdlp_factory=missing)
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify("x")))
        self.assertIn("start-bot.bat", caught.exception.message)

    def test_the_default_factory_reports_a_missing_yt_dlp(self):
        if src.has_module("yt_dlp"):
            self.skipTest("yt-dlp is installed here")
        for on_windows, file_name in ((True, "start-bot.bat"), (False, "./install-pi.sh")):
            with mock.patch.object(m, "on_windows", return_value=on_windows):
                with self.assertRaises(MusicError) as caught:
                    src._default_ytdlp({})
            self.assertIn(file_name, caught.exception.message)
            self.assertNotIn("start-bot.bat" if not on_windows else "install-pi.sh", caught.exception.message)

    def test_a_slow_lookup_gives_up(self):
        import time

        class Slow:
            def extract_info(self, *a, **k):
                time.sleep(0.3)
                return {"entries": []}

        old = src.EXTRACT_TIMEOUT
        src.EXTRACT_TIMEOUT = 0.05
        try:
            sources = src.Sources(ytdlp_factory=lambda options: Slow())
            with self.assertRaises(MusicError) as caught:
                run(sources.lookup(m.classify("x")))
        finally:
            src.EXTRACT_TIMEOUT = old
        self.assertIn("too long", caught.exception.message)


class SpotifyTests(unittest.TestCase):
    TRACK = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"

    def test_a_song_is_read_then_found_by_name(self):
        sources, ytdlp, visited = make(
            {"ytsearch6:Band One - Song One": {"entries": [entry("yt1", "Song One (Official Video)", 200)]}},
            {self.TRACK: TRACK_PAGE},
        )
        (track,) = run(sources.lookup(m.classify(self.TRACK + "?si=x"), requester_id=3, requester_name="Cy")).tracks
        self.assertEqual((track.title, track.artist), ("Song One", "Band One"))  # Spotify's names, not the video's
        self.assertEqual(track.url, "https://soundcloud.com/band/yt1")
        self.assertEqual((track.requester_id, track.duration), (3, 200))
        self.assertEqual(visited, [self.TRACK])

    def test_an_unreadable_song_page_suggests_the_name(self):
        sources, *_ = make({}, {self.TRACK: "<html>nothing here</html>"})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(self.TRACK)))
        self.assertIn("name instead", caught.exception.message)

    def test_a_page_that_cannot_be_fetched_is_explained(self):
        sources, *_ = make({}, {self.TRACK: OSError("offline")})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(self.TRACK)))
        self.assertIn("Spotify", caught.exception.message)
        self.assertNotIn("offline", caught.exception.message)

    def test_a_playlist_becomes_songs_that_are_found_later(self):
        link = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
        embed = "https://open.spotify.com/embed/playlist/37i9dQZF1DXcBWIGoYBM5M"
        sources, ytdlp, visited = make({}, {embed: LIST_PAGE})
        result = run(sources.lookup(m.classify(link), requester_id=9, requester_name="Di"))
        self.assertEqual((result.title, result.is_list), ("Mix", True))
        self.assertEqual([(t.title, t.artist, t.lazy, t.requester_id) for t in result.tracks],
                         [("One", "Ann", True, 9), ("Two", "Bo", True, 9)])
        self.assertEqual(ytdlp.calls, [])  # nothing searched yet: that happens one song at a time as they play
        self.assertEqual(visited, [embed])

    def test_an_unreadable_playlist_is_explained(self):
        embed = "https://open.spotify.com/embed/album/37i9dQZF1DXcBWIGoYBM5M"
        sources, *_ = make({}, {embed: "<html></html>"})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify("https://open.spotify.com/album/37i9dQZF1DXcBWIGoYBM5M")))
        self.assertIn("album", caught.exception.message)

    def test_a_short_link_is_opened_and_must_lead_to_spotify(self):
        short = "https://spotify.link/AbC123"
        sources, *_ = make(
            {"ytsearch6:Band One - Song One": {"entries": [entry("yt1")]}},
            {short: (self.TRACK + "?si=z", ""), self.TRACK: TRACK_PAGE},
        )
        self.assertEqual(run(sources.lookup(m.classify(short))).tracks[0].title, "Song One")
        elsewhere, *_ = make({}, {short: ("https://evil.example/x", "")})
        with self.assertRaises(MusicError):
            run(elsewhere.lookup(m.classify(short)))


class StreamTests(unittest.TestCase):
    def test_the_audio_address_is_looked_up_for_a_song(self):
        url = "https://soundcloud.com/band/abc"
        sources, ytdlp, _ = make({url: {"url": "https://audio.example/a", "duration": 123, "thumbnail": "https://t.example/1"}})
        track = Track("Song", url)
        self.assertEqual(run(sources.stream_url(track)), "https://audio.example/a")
        self.assertEqual((track.duration, track.thumbnail), (123, "https://t.example/1"))
        self.assertEqual(ytdlp.calls[0][1]["format"], "bestaudio/best")

    def test_a_known_length_is_kept(self):
        url = "https://soundcloud.com/band/abc"
        sources, *_ = make({url: {"url": "https://audio.example/a", "duration": 999}})
        track = Track("Song", url, duration=100)
        run(sources.stream_url(track))
        self.assertEqual(track.duration, 100)

    def test_a_song_that_was_only_a_name_is_found_first(self):
        sources, ytdlp, _ = make({
            "ytsearch6:Ann - One": {"entries": [entry("yt9", "One (lyrics)", 150)]},
            "https://soundcloud.com/band/yt9": {"url": "https://audio.example/z"},
        })
        track = Track("One", artist="Ann", requester_id=4, requester_name="Ed")
        self.assertEqual(run(sources.stream_url(track)), "https://audio.example/z")
        self.assertEqual((track.url, track.duration, track.title, track.artist), ("https://soundcloud.com/band/yt9", 150, "One", "Ann"))
        self.assertFalse(track.lazy)

    def test_a_song_that_cannot_be_found_fails_clearly(self):
        sources, *_ = make({"ytsearch6:Ann - One": {"entries": []}})
        with self.assertRaises(MusicError):
            run(sources.stream_url(Track("One", artist="Ann")))

    def test_no_audio_in_the_result_is_explained(self):
        url = "https://soundcloud.com/band/abc"
        sources, *_ = make({url: {"formats": []}})
        with self.assertRaises(MusicError) as caught:
            run(sources.stream_url(Track("Song", url)))
        self.assertIn("any audio", caught.exception.message)

    def test_a_live_stream_does_not_play(self):
        url = "https://soundcloud.com/band/abc"
        sources, *_ = make({url: {"url": "https://audio.example/a", "is_live": True}})
        with self.assertRaises(MusicError):
            run(sources.stream_url(Track("Song", url)))


class YoutubeOnTests(unittest.TestCase):
    """The normal state: YouTube works (names are searched there, links are played, nothing is held back)."""

    def test_a_name_is_searched_on_youtube(self):
        self.assertTrue(m.YOUTUBE)
        sources, ytdlp, _ = make({"ytsearch3:daft punk": {"entries": [entry("a")]}})
        run(sources.lookup(m.classify("daft punk")))
        self.assertEqual([target for target, _ in ytdlp.calls], ["ytsearch3:daft punk"])

    def test_a_youtube_link_is_looked_up_and_nothing_is_switched_off(self):
        url = "https://www.youtube.com/watch?v=abc"
        sources, ytdlp, _ = make({url: {"title": "Vid", "webpage_url": url, "extractor": "youtube", "duration": 100}})
        result = run(sources.lookup(m.classify(url)))
        self.assertEqual([t.url for t in result.tracks], [url])
        self.assertNotIn("allowed_extractors", ytdlp.calls[0][1])

    def test_a_youtube_result_is_not_refused(self):
        sources, *_ = make({"ytsearch3:x": {"entries": [{"title": "Y", "ie_key": "Youtube", "id": "q", "url": "q", "duration": 10}]}})
        self.assertEqual(run(sources.lookup(m.classify("x"))).tracks[0].url, "https://www.youtube.com/watch?v=q")

    def test_a_spotify_song_is_found_on_youtube(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        sources, ytdlp, _ = make({"ytsearch6:Band One - Song One": {"entries": [entry("s1")]}}, {link: TRACK_PAGE})
        run(sources.lookup(m.classify(link)))
        self.assertEqual([target for target, _ in ytdlp.calls], ["ytsearch6:Band One - Song One"])

    def test_the_real_song_is_picked_from_the_results(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        sources, ytdlp, _ = make({"ytsearch6:Band One - Song One": {"entries": [
            entry("cov", "Song One (cover) by Somebody", 200, channel="Somebody"),
            entry("nxt", "Band One - Another Thing", 200, channel="Band One"),
            entry("ok1", "Band One - Song One (Official Video)", 200, channel="Band One"),
        ]}}, {link: TRACK_PAGE})
        (track,) = run(sources.lookup(m.classify(link))).tracks
        self.assertEqual(track.url, "https://soundcloud.com/band/ok1")
        self.assertEqual((track.title, track.artist), ("Song One", "Band One"))

    def test_the_length_on_the_spotify_page_is_used(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        page = TRACK_PAGE.replace("</head>", '<meta name="music:duration" content="214"/></head>') if "</head>" in TRACK_PAGE else TRACK_PAGE + '<meta name="music:duration" content="214"/>'
        sources, *_ = make({"ytsearch6:Band One - Song One": {"entries": [
            entry("long", "Band One - Song One (Extended Mix)", 480, channel="Band One"),
            entry("exact", "Band One - Song One", 214, channel="Band One"),
        ]}}, {link: page})
        (track,) = run(sources.lookup(m.classify(link))).tracks
        self.assertEqual(track.url, "https://soundcloud.com/band/exact")

    def test_when_no_result_looks_right_the_first_is_still_played(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        sources, *_ = make({"ytsearch6:Band One - Song One": {"entries": [entry("one", "Completely different", 200), entry("two", "Also not it", 200)]}},
                           {link: TRACK_PAGE})
        (track,) = run(sources.lookup(m.classify(link))).tracks
        self.assertEqual(track.url, "https://soundcloud.com/band/one")
        self.assertEqual(track.title, "Song One")

    def test_a_typed_name_is_not_second_guessed(self):
        sources, ytdlp, _ = make({"ytsearch3:song one": {"entries": [entry("one", "Completely different", 200)]}})
        (track,) = run(sources.lookup(m.classify("song one"))).tracks
        self.assertEqual(track.url, "https://soundcloud.com/band/one")
        self.assertEqual([target for target, _ in ytdlp.calls], ["ytsearch3:song one"])

    def test_the_shell_page_is_not_searched_for(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        sources, ytdlp, _ = make({}, {link: '<html><head><meta property="og:title" content="Spotify"/><title>Spotify - Web Player</title></head></html>'})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(link)))
        self.assertIn("name instead", caught.exception.message)
        self.assertEqual(ytdlp.calls, [])  # no search for a made-up title: that is what played a random video


class NoYoutubeTests(unittest.TestCase):
    """With YouTube switched off (MUSIC_YOUTUBE=false): not used to search, not for links, not for Spotify songs, and
    nothing from it is ever queued."""

    def setUp(self):
        patcher = mock.patch.object(m, "YOUTUBE", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_yt_dlp_setting_keeps_every_youtube_extractor_off(self):
        import re

        setting = src.NO_YOUTUBE_OPTIONS["allowed_extractors"]
        self.assertEqual(setting[0], "default")
        exclusions = [item[1:] for item in setting if item.startswith("-")]
        self.assertTrue(exclusions)
        youtube_names = ["youtube", "youtube:tab", "youtube:playlist", "youtube:search", "youtube:music:search_url",
                         "youtube:clip", "youtube:shorts:tab", "web.archive:youtube", "youtube:user"]
        other_names = ["soundcloud", "soundcloud:search", "soundcloud:set", "generic", "bandcamp", "mixcloud"]
        for name in youtube_names:
            self.assertTrue(any(re.fullmatch(pattern, name) for pattern in exclusions), name)
        for name in other_names:
            self.assertFalse(any(re.fullmatch(pattern, name) for pattern in exclusions), name)

    def test_every_lookup_carries_that_setting(self):
        answers = {
            "scsearch3:x": {"entries": [entry("a")]},
            "https://example.com/song.mp3": {"title": "File"},
            "https://soundcloud.com/band/a": {"url": "https://audio.example/a"},
        }
        sources, ytdlp, _ = make(answers)
        run(sources.lookup(m.classify("x")))
        run(sources.lookup(m.classify("https://example.com/song.mp3")))
        run(sources.stream_url(Track("S", "https://soundcloud.com/band/a")))
        self.assertEqual(len(ytdlp.calls), 3)
        for _, options in ytdlp.calls:
            self.assertIn("-.*youtube.*", options["allowed_extractors"])

    def test_a_name_is_searched_on_soundcloud_only(self):
        sources, ytdlp, _ = make({"scsearch3:daft punk": {"entries": [entry("a")]}})
        run(sources.lookup(m.classify("daft punk")))
        self.assertEqual([target for target, _ in ytdlp.calls], ["scsearch3:daft punk"])

    def test_a_youtube_link_is_refused_without_asking_yt_dlp_anything(self):
        for link in ("https://www.youtube.com/watch?v=abc", "https://youtu.be/abc", "https://music.youtube.com/playlist?list=PL1"):
            sources, ytdlp, visited = make({})
            with self.assertRaises(MusicError) as caught:
                run(sources.lookup(m.classify(link)))
            self.assertEqual(caught.exception.message, m.NO_YOUTUBE)
            self.assertEqual((ytdlp.calls, visited), ([], []), link)

    def test_a_spotify_song_is_found_on_soundcloud_and_never_on_youtube(self):
        link = "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
        sources, ytdlp, _ = make({"scsearch6:Band One - Song One": {"entries": [entry("s1")]}}, {link: TRACK_PAGE})
        result = run(sources.lookup(m.classify(link)))
        self.assertTrue(result.tracks[0].url.startswith("https://soundcloud.com/"))
        self.assertEqual([target for target, _ in ytdlp.calls], ["scsearch6:Band One - Song One"])

    def test_a_page_that_turns_out_to_be_a_youtube_video_is_refused(self):
        url = "https://example.com/some-page"
        for answer in ({"extractor": "youtube", "title": "V", "webpage_url": "https://www.youtube.com/watch?v=a"},
                       {"title": "V", "url": "https://rr1---sn-x.googlevideo.com/videoplayback"},
                       {"title": "V", "ie_key": "Youtube", "url": "abc"}):
            sources, *_ = make({url: answer})
            with self.assertRaises(MusicError) as caught:
                run(sources.lookup(m.classify(url)))
            self.assertEqual(caught.exception.message, m.NO_YOUTUBE, answer)

    def test_a_list_with_one_youtube_song_in_it_is_refused_whole(self):
        url = "https://example.com/mix"
        sources, *_ = make({url: {"title": "Mix", "entries": [entry("a"), {"title": "Y", "ie_key": "Youtube", "url": "https://youtu.be/q"}]}})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify(url)))
        self.assertEqual(caught.exception.message, m.NO_YOUTUBE)

    def test_a_search_that_comes_back_with_youtube_results_gives_nothing(self):
        sources, *_ = make({"scsearch3:x": {"entries": [{"title": "Y", "ie_key": "Youtube", "url": "https://youtu.be/q", "duration": 10}]}})
        with self.assertRaises(MusicError) as caught:
            run(sources.lookup(m.classify("x")))
        self.assertEqual(caught.exception.message, m.NO_YOUTUBE)

    def test_a_song_cannot_be_played_from_a_youtube_address(self):
        sources, *_ = make({"https://example.com/redirect": {"extractor": "youtube", "url": "https://rr1.googlevideo.com/x"}})
        with self.assertRaises(MusicError) as caught:
            run(sources.stream_url(Track("S", "https://example.com/redirect")))
        self.assertEqual(caught.exception.message, m.NO_YOUTUBE)

    def test_a_waiting_spotify_song_is_looked_up_on_soundcloud_when_it_is_its_turn(self):
        sources, ytdlp, _ = make({
            "scsearch6:Ann - One": {"entries": [entry("w1", "One", 150)]},
            "https://soundcloud.com/band/w1": {"url": "https://audio.example/w"},
        })
        track = Track("One", artist="Ann", query="Ann - One")
        self.assertEqual(run(sources.stream_url(track)), "https://audio.example/w")
        self.assertEqual([target for target, _ in ytdlp.calls], ["scsearch6:Ann - One", "https://soundcloud.com/band/w1"])


class PartsTests(unittest.TestCase):
    def test_the_check_names_every_part_in_plain_words(self):
        with mock.patch.object(m, "on_windows", return_value=True):
            names = [p.name for p in src.check_parts()]
        self.assertEqual(names, ["Voice support (PyNaCl)", "Voice encryption (davey)", "yt-dlp", "ffmpeg", "deno"])

    def test_on_linux_the_sound_library_is_checked_too(self):
        # Windows ships Opus with discord.py; on a Raspberry Pi it is a separate package (libopus0)
        with mock.patch.object(m, "on_windows", return_value=False), mock.patch.object(src, "has_opus", return_value=False):
            parts = src.check_parts()
        self.assertEqual([p.name for p in parts], [
            "Voice support (PyNaCl)", "Voice encryption (davey)", "yt-dlp", "ffmpeg", "Opus (libopus)", "deno"])
        opus = next(p for p in parts if p.name == "Opus (libopus)")
        self.assertFalse(opus.ok)
        self.assertIn("libopus0", opus.detail)

    def test_a_missing_opus_counts_as_a_missing_part_on_linux_only(self):
        with mock.patch.object(src, "has_opus", return_value=False), mock.patch.object(src, "find_ffmpeg", return_value="/x/ffmpeg"), \
                mock.patch.object(src, "has_module", return_value=True), mock.patch.object(src, "deno_state", return_value=(True, "")):
            with mock.patch.object(m, "on_windows", return_value=False):
                self.assertEqual([p.name for p in src.missing_parts()], ["Opus (libopus)"])
            with mock.patch.object(m, "on_windows", return_value=True):
                self.assertEqual(src.missing_parts(), [])

    def fake_opus(self, **attributes):
        """Stands in for discord.opus (what discord.py uses to find the sound library) while a test runs."""
        import sys
        import types

        opus = types.SimpleNamespace(**attributes)
        discord = types.SimpleNamespace(opus=opus)
        return mock.patch.dict(sys.modules, {"discord": discord, "discord.opus": opus})

    def test_opus_counts_when_it_is_already_loaded_or_can_be_loaded(self):
        with self.fake_opus(is_loaded=lambda: True, _load_default=lambda: self.fail("no need to load it again")):
            self.assertTrue(src.has_opus())
        with self.fake_opus(is_loaded=lambda: False, _load_default=lambda: True):
            self.assertTrue(src.has_opus())

    def test_opus_is_missing_when_it_cannot_be_loaded(self):
        with self.fake_opus(is_loaded=lambda: False, _load_default=lambda: False):
            self.assertFalse(src.has_opus())

    def test_opus_falls_back_to_looking_for_the_library_by_name(self):
        with self.fake_opus(is_loaded=lambda: False), mock.patch.object(src.ctypes.util, "find_library", return_value="libopus.so.0"):
            self.assertTrue(src.has_opus())
        with self.fake_opus(is_loaded=lambda: False), mock.patch.object(src.ctypes.util, "find_library", return_value=None):
            self.assertFalse(src.has_opus())

    def test_opus_check_never_crashes(self):
        def explode():
            raise OSError("cannot open shared object file")

        with self.fake_opus(is_loaded=explode):
            self.assertFalse(src.has_opus())
        import sys

        with mock.patch.dict(sys.modules, {"discord": None}):  # as if discord.py were not installed
            self.assertFalse(src.has_opus())

    def test_deno_has_to_start_not_just_exist(self):
        done = lambda code: mock.Mock(returncode=code)  # noqa: E731
        with mock.patch.object(src.shutil, "which", return_value=None):
            self.assertEqual(src.deno_state(), (False, "lets yt-dlp work with YouTube"))
        with mock.patch.object(src.shutil, "which", return_value="/x/deno"):
            with mock.patch.object(src.subprocess, "run", return_value=done(0)) as run:
                self.assertEqual(src.deno_state(), (True, "lets yt-dlp work with YouTube"))
            self.assertEqual(run.call_args.args[0], ["/x/deno", "--version"])
            for broken in (done(1), done(134)):  # 134: killed by an abort, which is what a crash on start looks like
                with mock.patch.object(src.subprocess, "run", return_value=broken):
                    works, detail = src.deno_state()
                self.assertFalse(works)
                self.assertIn("won't start", detail)
                self.assertIn("Raspberry Pi", detail)
            for error in (OSError("Exec format error"), src.subprocess.TimeoutExpired("deno", 10)):
                with mock.patch.object(src.subprocess, "run", side_effect=error):
                    self.assertFalse(src.deno_state()[0])

    def test_the_check_shows_deno_as_missing_when_it_will_not_start(self):
        with mock.patch.object(src, "deno_state", return_value=(False, "is installed but won't start here")):
            part = next(p for p in src.check_parts() if p.name == "deno")
        self.assertFalse(part.ok)
        self.assertIn("won't start", part.detail)

    def test_deno_is_only_checked_while_youtube_is_on(self):
        with mock.patch.object(m, "YOUTUBE", False), mock.patch.object(m, "on_windows", return_value=True):
            self.assertEqual([p.name for p in src.check_parts()], ["Voice support (PyNaCl)", "Voice encryption (davey)", "yt-dlp", "ffmpeg"])

    def test_tool_paths_puts_this_pythons_folder_first_once(self):
        import os
        import sys

        folder = os.path.dirname(sys.executable)
        old = os.environ["PATH"]
        try:
            os.environ["PATH"] = "/somewhere/else"
            src.tool_paths()
            src.tool_paths()
            self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], folder)
            self.assertEqual(os.environ["PATH"].split(os.pathsep).count(folder), 1)
        finally:
            os.environ["PATH"] = old


if __name__ == "__main__":
    unittest.main()
