"""The parts of playing a song that went wrong for real: ffmpeg being refused, songs "stopping unexpectedly", silent voice.

The player is driven here with a pretend voice connection and a pretend song source; the ffmpeg tests run the real ffmpeg
against a small web server on this computer (they are skipped when ffmpeg isn't installed).
"""

import asyncio
import http.server
import io
import shutil
import tempfile
import threading
import unittest
import wave
from types import SimpleNamespace
from unittest import mock

import discord

from modbot import music_engine as m
from modbot import music_sources as src
from modbot.cogs import music as music_cog
from modbot.music_engine import Track


class Headers(unittest.TestCase):
    def test_only_safe_plain_headers_are_kept(self):
        got = m.clean_headers({"User-Agent": "UA/1", "Cookie": "secret", "Authorization": "x", "Bad\nName": "1", "X": "a\r\nb", "Accept": 5, "": "y"})
        self.assertEqual(got, {"User-Agent": "UA/1", "Accept": "5"})

    def test_junk_gives_nothing(self):
        for junk in (None, "text", ["a"], 5):
            self.assertEqual(m.clean_headers(junk), {})

    def test_the_header_option_is_lines_ending_in_crlf(self):
        self.assertEqual(m.ffmpeg_header_option({"A": "1", "B": "2"}), "A: 1\r\nB: 2\r\n")
        self.assertEqual(m.ffmpeg_header_option({}), "")
        self.assertEqual(m.ffmpeg_header_option({"Cookie": "c"}), "")

    def test_a_huge_header_set_is_cut_off(self):
        many = {f"H{i}": "v" * 200 for i in range(100)}
        self.assertLess(len(m.ffmpeg_header_option(many)), m.MAX_HEADER_BYTES + 500)

    def test_the_audio_pick_carries_the_sites_headers(self):
        self.assertEqual(m.pick_audio({"url": "https://a/b", "http_headers": {"User-Agent": "z", "Cookie": "no"}}), ("https://a/b", {"User-Agent": "z"}))
        info = {"formats": [
            {"url": "https://a/low", "acodec": "opus", "vcodec": "none", "abr": 50, "http_headers": {"X": "low"}},
            {"url": "https://a/high", "acodec": "opus", "vcodec": "none", "abr": 160, "http_headers": {"X": "high"}},
        ], "http_headers": {"X": "top"}}
        self.assertEqual(m.pick_audio(info), ("https://a/high", {"X": "high"}))
        self.assertEqual(m.pick_audio({"formats": [{"url": "https://a/p", "acodec": "opus", "vcodec": "none"}], "http_headers": {"X": "top"}}),
                         ("https://a/p", {"X": "top"}))
        self.assertIsNone(m.pick_audio({"formats": []}))
        self.assertEqual(m.pick_audio_url({"url": "https://a/b"}), "https://a/b")


class Explanations(unittest.TestCase):
    def test_what_ffmpeg_says_in_plain_words(self):
        cases = {
            "[https @ 0x5581403ab] HTTP error 403 Forbidden": "refused",
            "Server returned 404 Not Found": "stopped working",
            "Server returned 401 Unauthorized": "login",
            "HTTP error 429 Too Many Requests": "too often",
            "Server returned 503 Service Unavailable": "problem on its side",
            "[tcp @ 0x1] Connection reset by peer": "connection",
            "https: Protocol not found": "secure web addresses",
            "Invalid data found when processing input": "wasn't in a form",
            "Unrecognized option 'reconnect_on_x'": "too old",
        }
        for said, expected in cases.items():
            self.assertIn(expected, m.explain_ffmpeg(said), said)

    def test_unknown_or_empty_text_explains_nothing(self):
        self.assertEqual(m.explain_ffmpeg(""), "")
        self.assertEqual(m.explain_ffmpeg(None), "")
        self.assertEqual(m.explain_ffmpeg("size= 0kB time=00:00:00"), "")

    def test_hex_addresses_inside_ffmpeg_lines_are_not_mistaken_for_error_codes(self):
        self.assertEqual(m.explain_ffmpeg("[https @ 0x403410502] something"), "")

    def test_web_addresses_are_hidden(self):
        self.assertEqual(m.scrub_urls("Error opening https://rr1.googlevideo.com/videoplayback?key=SECRET&x=1 now"), "Error opening <address> now")
        self.assertEqual(m.scrub_urls(""), "")


class FakeYtdlp:
    def __init__(self):
        self.options = []

    def factory(self, options):
        outer = self

        class One:
            def extract_info(self, target, download=False):
                outer.options.append(options)
                return {"id": "x", "title": "T", "url": "https://audio.example/a", "duration": 100,
                        "http_headers": {"User-Agent": "UA/9", "Cookie": "secret"}}

        return One()


class StreamLookup(unittest.TestCase):
    def test_the_headers_are_remembered_and_a_retry_asks_for_a_plainer_format(self):
        fake = FakeYtdlp()
        sources = src.Sources(ytdlp_factory=fake.factory)
        track = Track("T", "https://www.youtube.com/watch?v=x")
        self.assertEqual(asyncio.run(sources.stream_url(track)), "https://audio.example/a")
        self.assertEqual(track.headers, {"User-Agent": "UA/9"})
        asyncio.run(sources.stream_url(track, retry=True))
        self.assertEqual(fake.options[0]["format"], "bestaudio/best")
        self.assertIn("protocol^=http", fake.options[1]["format"])


class Silent(unittest.TestCase):
    def test_the_check_line_shows_versions(self):
        text = src.library_versions()
        for name in ("discord.py", "PyNaCl", "davey", "yt-dlp", "Python"):
            self.assertIn(name, text)

    def test_ffmpeg_that_is_missing_or_broken_is_reported(self):
        self.assertEqual(src.ffmpeg_version(None), (False, "not found"))
        with mock.patch.object(src.subprocess, "run", side_effect=OSError("Exec format error")):
            ok, text = src.ffmpeg_version("/x/ffmpeg")
        self.assertFalse(ok)
        self.assertIn("won't start", text)
        with mock.patch.object(src.subprocess, "run", return_value=SimpleNamespace(returncode=3, stdout=b"")):
            self.assertEqual(src.ffmpeg_version("/x/ffmpeg"), (False, "exited with code 3"))
        with mock.patch.object(src.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=b"ffmpeg version 7.1\nmore")):
            self.assertEqual(src.ffmpeg_version("/x/ffmpeg"), (True, "ffmpeg version 7.1"))

    def test_voice_facts_say_whether_the_encryption_is_working(self):
        conn = SimpleNamespace(mode="aead_xchacha20_poly1305_rtpsize", dave_protocol_version=1, can_encrypt=False)
        voice = SimpleNamespace(_connection=conn, average_latency=0.045)
        text = src.voice_facts(voice)
        self.assertIn("NOT active", text)
        self.assertIn("45 ms", text)
        conn.can_encrypt = True
        self.assertIn("end-to-end encryption active", src.voice_facts(voice))
        conn.dave_protocol_version, conn.can_encrypt = 0, False
        self.assertIn("not used here", src.voice_facts(voice))
        self.assertIn("unknown", src.voice_facts(SimpleNamespace()))


# --------------------------------------------------------------------------- the player


class FakeWatch:
    def __init__(self):
        self.value = 0.0

    def seconds(self):
        return self.value

    def start(self):
        pass

    def stop(self):
        pass

    def pause(self):
        pass

    def resume(self):
        pass


class FakeVoice:
    def __init__(self):
        self.channel = SimpleNamespace(id=5, members=[], mention="#vc")
        self.played = []
        self.after = None

    def is_connected(self):
        return True

    def is_paused(self):
        return False

    def is_playing(self):
        return True

    def play(self, source, after=None):
        self.played.append(source)
        self.after = after

    def stop(self):
        pass

    async def disconnect(self, force=False):
        pass


class FakeText:
    def __init__(self):
        self.said = []

    async def send(self, text=None, **kwargs):
        self.said.append(text or "")
        return SimpleNamespace(id=1, edit=self._noop, delete=self._noop)

    async def _noop(self, *a, **k):
        pass


class FakeSources:
    def __init__(self):
        self.calls = []

    async def stream_url(self, track, *, retry=False):
        self.calls.append((track.title, retry))
        track.headers = {"User-Agent": "UA"}
        return f"https://audio.example/{track.title}"


def source_with(text=""):
    handle = tempfile.TemporaryFile()
    handle.write(text.encode())
    return SimpleNamespace(ffmpeg_log=handle)


class PlayerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.text = FakeText()
        self.voice = FakeVoice()
        self.guild = SimpleNamespace(id=1, voice_client=self.voice, get_channel=lambda cid: self.text)
        self.sources = FakeSources()
        self.logs = {}  # the text each pretend song's ffmpeg "wrote"
        self.made = []

        def make_source(url, volume, headers=None):
            source = source_with(self.logs.get(url, ""))
            self.made.append((url, headers))
            return source

        cog = SimpleNamespace(
            sources=self.sources, make_source=make_source, bot=SimpleNamespace(loop=asyncio.get_running_loop()), players={},
            stays_here=lambda guild: False, go_home_soon=lambda guild: None,  # 24/7 mode is off in these tests
        )
        self.player = music_cog.GuildPlayer(cog, self.guild, 50)
        self.player.text_channel_id = 9
        self.player.watch = FakeWatch()
        self.player.queue.add([Track("A", "https://x/a", duration=200), Track("B", "https://x/b", duration=200)])

    async def broke(self, text="", *, error=None, played=0.0):
        """The current song 'ends': like the voice thread calling back."""
        self.player.watch.value = played
        generation = self.player._generation
        if text:  # what ffmpeg wrote to its log for this song
            handle = self.player._logs[generation]
            handle.write(text.encode())
        await self.player._ended(generation, error)

    async def test_a_song_that_breaks_right_away_is_tried_once_more_with_a_fresh_look_up(self):
        await self.player.start_if_idle()
        self.assertEqual(self.sources.calls, [("A", False)])
        await self.broke()
        self.assertEqual(self.sources.calls, [("A", False), ("A", True)])
        self.assertEqual(len(self.voice.played), 2)
        self.assertFalse([s for s in self.text.said if "stopped" in s], "no complaint yet: the second try may work")

    async def test_the_headers_reach_the_source(self):
        await self.player.start_if_idle()
        self.assertEqual(self.made, [("https://audio.example/A", {"User-Agent": "UA"})])

    async def test_when_the_second_try_breaks_too_the_reason_is_given_and_the_next_song_plays(self):
        await self.player.start_if_idle()
        await self.broke()
        await self.broke("[https @ 0x1] HTTP error 403 Forbidden")
        said = " ".join(self.text.said)
        self.assertIn("stopped unexpectedly (the site refused", said)
        self.assertEqual(self.sources.calls[-1], ("B", False))
        self.assertEqual(self.player._failures, 1)

    async def test_a_song_that_works_after_the_retry_counts_as_fine(self):
        await self.player.start_if_idle()
        await self.broke()
        await self.broke(played=200.0)  # the retry played to the end
        self.assertEqual(self.player._failures, 0)
        self.assertIsNone(self.player._retried)
        self.assertEqual(self.sources.calls[-1], ("B", False))

    async def test_a_song_that_dies_late_is_not_replayed_from_the_start(self):
        await self.player.start_if_idle()
        await self.broke(error=RuntimeError("FFmpeg exited with code 1"), played=90.0)
        self.assertEqual(self.sources.calls, [("A", False), ("B", False)])
        self.assertIn("stopped unexpectedly", " ".join(self.text.said))

    async def test_the_retry_happens_once_per_song_not_forever(self):
        await self.player.start_if_idle()
        for _ in range(3):
            await self.broke()
        titles = [call for call in self.sources.calls]
        self.assertEqual(titles.count(("A", True)), 1)

    async def test_a_skipped_song_is_never_retried(self):
        await self.player.start_if_idle()
        self.player._force_next = True
        await self.broke()
        self.assertEqual(self.sources.calls, [("A", False), ("B", False)])

    async def test_four_broken_songs_in_a_row_stop_the_music_with_a_pointer_to_the_test(self):
        self.player.queue.add([Track(name, f"https://x/{name}", duration=200) for name in "CDEF"])
        await self.player.start_if_idle()
        for _ in range(12):
            if self.player.closed:
                break
            await self.broke()
        self.assertTrue(self.player.closed)
        self.assertIn("/music test", " ".join(self.text.said))

    async def test_what_ffmpeg_wrote_is_read_once_and_web_addresses_are_removed(self):
        await self.player.start_if_idle()
        generation = self.player._generation
        self.player._logs[generation].write(b"Opening 'https://rr.googlevideo.com/videoplayback?key=SECRET' for reading\nHTTP error 403 Forbidden\n")
        said = self.player._read_log(generation)
        self.assertNotIn("SECRET", said)
        self.assertIn("403", said)
        self.assertEqual(self.player._read_log(generation), "")  # gone after the first read

    async def test_old_log_files_are_closed_so_they_do_not_pile_up(self):
        await self.player.start_if_idle()
        first = self.player._logs[self.player._generation]
        for _ in range(3):
            await self.broke(played=200.0)
        self.assertTrue(first.closed)
        self.assertLessEqual(len(self.player._logs), 2)

    async def test_stopping_closes_the_log_files(self):
        await self.player.start_if_idle()
        handle = self.player._logs[self.player._generation]
        self.guild.voice_client = None
        await self.player.close(announce=False)
        self.assertTrue(handle.closed)
        self.assertEqual(self.player._logs, {})


# --------------------------------------------------------------------------- the real ffmpeg


def beep_wav(seconds=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(48000)
        handle.writeframes(b"\x10\x10" * 2 * 48000 * seconds)
    return out.getvalue()


class Site(http.server.BaseHTTPRequestHandler):
    wanted_agent = "Test-Agent/1.0"
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Site.seen.append(dict(self.headers))
        if self.path == "/blocked" or self.headers.get("User-Agent") != Site.wanted_agent:
            self.send_response(403)
            self.end_headers()
            return
        body = beep_wav()
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg isn't installed here")
class RealFfmpeg(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Site.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.cog = music_cog.Music.__new__(music_cog.Music)
        self.cog._ffmpeg = shutil.which("ffmpeg")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def drain(self, source):
        total = 0
        while True:
            data = source.read()
            if not data:
                return total
            total += len(data)

    async def test_the_sites_headers_make_the_difference_between_refused_and_sound(self):
        without = self.cog._ffmpeg_source(self.base + "/song.wav", 1.0, None)
        self.assertEqual(self.drain(without), 0)
        without.cleanup()
        with_headers = self.cog._ffmpeg_source(self.base + "/song.wav", 1.0, {"User-Agent": "Test-Agent/1.0", "Cookie": "never-sent"})
        self.assertGreater(self.drain(with_headers), 100_000)
        with_headers.cleanup()
        self.assertNotIn("never-sent", " ".join(str(h) for h in Site.seen))
        self.assertTrue(any(h.get("User-Agent") == "Test-Agent/1.0" for h in Site.seen))

    async def test_a_refused_stream_leaves_the_reason_in_the_log(self):
        source = self.cog._ffmpeg_source(self.base + "/blocked", 1.0, {"User-Agent": "Test-Agent/1.0"})
        self.assertEqual(self.drain(source), 0)
        source.cleanup()
        source.ffmpeg_log.seek(0)
        said = source.ffmpeg_log.read().decode()
        self.assertIn("403", said)
        self.assertIn("refused", m.explain_ffmpeg(said))
        source.ffmpeg_log.close()

    async def test_the_beep_source_the_test_command_uses_makes_sound_without_any_website(self):
        audio = discord.FFmpegPCMAudio("sine=frequency=660:duration=1", executable=shutil.which("ffmpeg"), before_options="-f lavfi", options="-vn")
        total = self.drain(audio)
        audio.cleanup()
        self.assertGreater(total, 150_000)  # about a second of 48 kHz stereo 16-bit sound


# --------------------------------------------------------------------------- /music test


class BeepTests(unittest.IsolatedAsyncioTestCase):
    def cog(self, voice):
        cog = music_cog.Music.__new__(music_cog.Music)
        cog.players, cog._locks, cog._ffmpeg = {}, {}, "/x/ffmpeg"
        guild = SimpleNamespace(id=1, voice_client=voice)
        return cog, guild

    async def test_missing_opus_is_named_as_the_problem(self):
        voice = FakeVoice()
        cog, guild = self.cog(voice)

        def play(source, after=None):
            raise discord.opus.OpusNotLoaded()

        voice.play = play
        with mock.patch.object(music_cog.discord, "FFmpegPCMAudio", return_value=object()), \
                mock.patch.object(music_cog.discord, "PCMVolumeTransformer", return_value=object()):
            text = await cog._beep(guild, voice.channel, "/x/ffmpeg")
        self.assertIn("Opus isn't loaded", text)
        self.assertIn("libopus0", text)

    async def test_a_beep_that_plays_asks_whether_it_was_heard(self):
        voice = FakeVoice()
        cog, guild = self.cog(voice)

        def play(source, after=None):
            loop = asyncio.get_running_loop()
            loop.call_later(0.0, after, None)
            self_took.append(1)

        self_took = []
        voice.play = play
        with mock.patch.object(music_cog.discord, "FFmpegPCMAudio", return_value=object()), \
                mock.patch.object(music_cog.discord, "PCMVolumeTransformer", return_value=object()), \
                mock.patch.object(music_cog, "TEST_BEEP_SECONDS", 0):
            text = await cog._beep(guild, voice.channel, "/x/ffmpeg")
        self.assertIn("Did you hear it?", text)
        self.assertIn("Region override", text)

    async def test_a_beep_that_dies_at_once_shows_what_ffmpeg_said(self):
        voice = FakeVoice()
        cog, guild = self.cog(voice)

        def play(source, after=None):
            asyncio.get_running_loop().call_soon(after, None)

        voice.play = play
        with mock.patch.object(music_cog.discord, "FFmpegPCMAudio", return_value=object()), \
                mock.patch.object(music_cog.discord, "PCMVolumeTransformer", return_value=object()):
            text = await cog._beep(guild, voice.channel, "/x/ffmpeg")
        self.assertIn("ffmpeg stopped right away", text)

    async def test_the_bot_leaves_again_when_it_only_came_for_the_test(self):
        voice = FakeVoice()
        cog, guild = self.cog(None)
        guild.voice_client = None
        left = []

        async def connect(channel):
            guild.voice_client = voice

        async def disconnect(force=False):
            left.append(force)

        voice.disconnect = disconnect
        voice.play = lambda source, after=None: asyncio.get_running_loop().call_soon(after, RuntimeError("boom"))
        cog._connect = connect
        with mock.patch.object(music_cog.discord, "FFmpegPCMAudio", return_value=object()), \
                mock.patch.object(music_cog.discord, "PCMVolumeTransformer", return_value=object()):
            text = await cog._beep(guild, voice.channel, "/x/ffmpeg")
        self.assertIn("The beep broke", text)
        self.assertEqual(left, [True])


if __name__ == "__main__":
    unittest.main()
