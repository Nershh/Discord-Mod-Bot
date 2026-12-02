"""The optional YouTube cookies file (MUSIC_COOKIES_FILE): what counts as a usable file, and how a lookup uses it."""

import asyncio
import logging
import os
import stat
import tempfile
import unittest
from unittest import mock

from modbot import music_engine as engine
from modbot import music_sources as src
from modbot.music_engine import MusicError

SECRET = "SUPER-SECRET-COOKIE-VALUE"
GOOD = (
    "# Netscape HTTP Cookie File\n"
    f".youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\t{SECRET}\n"
)


def write(folder, name, text):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class CookieFileTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.folder = self._folder.name

    def tearDown(self):
        self._folder.cleanup()

    def test_a_normal_export_is_fine(self):
        self.assertIsNone(src.cookie_problem(write(self.folder, "c.txt", GOOD)))

    def test_the_older_header_and_http_only_lines_are_fine(self):
        self.assertIsNone(src.cookie_problem(write(self.folder, "a.txt", "# HTTP Cookie File\n\n")))
        body = f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tSID\t{SECRET}\n"
        self.assertIsNone(src.cookie_problem(write(self.folder, "b.txt", body)))

    def test_no_header_is_fine_when_the_lines_look_right(self):
        self.assertIsNone(src.cookie_problem(write(self.folder, "c.txt", GOOD.split("\n", 1)[1])))

    def test_the_problems_are_named_in_plain_words(self):
        cases = {
            "": "no file is set",
            os.path.join(self.folder, "missing.txt"): "wasn't found",
            self.folder: "wasn't found",  # a folder is not a file
            write(self.folder, "empty.txt", "\n  \n"): "empty",
            write(self.folder, "json.txt", '[{"name": "SID", "value": "x"}]'): "Netscape",
            write(self.folder, "words.txt", "hello there\n"): "Netscape",
        }
        for path, expected in cases.items():
            problem = src.cookie_problem(path)
            self.assertIsNotNone(problem, path)
            self.assertIn(expected, problem, path)

    def test_a_huge_file_is_refused(self):
        path = write(self.folder, "big.txt", GOOD)
        with mock.patch("os.path.getsize", return_value=src.COOKIE_MAX_BYTES + 1):
            self.assertIn("too big", src.cookie_problem(path))

    def test_a_problem_never_shows_the_contents(self):
        path = write(self.folder, "json.txt", f'{{"value": "{SECRET}"}}')
        self.assertNotIn(SECRET, src.cookie_problem(path))


class LookupTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.folder = self._folder.name
        self.cookies = write(self.folder, "cookies.txt", GOOD)
        self.seen = []  # what yt-dlp was handed: (target, options, the file's text while it was in use, its mode)
        engine.set_youtube(True)

    def tearDown(self):
        engine.set_youtube(True)
        self._folder.cleanup()

    def sources(self, *, cookie_file=None, fail=None):
        outer = self

        def factory(options):
            class One:
                def extract_info(self, target, download=False):
                    used = options.get("cookiefile")
                    text = mode = None
                    if used and os.path.exists(used):
                        with open(used, encoding="utf-8") as handle:
                            text = handle.read()
                        mode = stat.S_IMODE(os.stat(used).st_mode)
                    outer.seen.append((target, dict(options), text, mode))
                    if fail:
                        raise fail
                    site = "https://www.youtube.com/watch?v=abc" if engine.YOUTUBE else "https://soundcloud.com/band/abc"
                    return {"entries": [{"id": "abc", "title": "T", "url": site, "duration": 100}]}

            return One()

        return src.Sources(ytdlp_factory=factory, cookie_file=self.cookies if cookie_file is None else cookie_file)

    def lookup(self, sources, text="lofi"):
        return asyncio.run(sources.lookup(engine.classify(text)))

    def test_without_a_cookies_file_nothing_changes(self):
        sources = self.sources(cookie_file="")
        self.lookup(sources)
        self.assertNotIn("cookiefile", self.seen[0][1])

    def test_a_lookup_gets_a_private_copy_not_the_original(self):
        self.lookup(self.sources())
        _, options, text, mode = self.seen[0]
        self.assertNotEqual(options["cookiefile"], self.cookies)
        self.assertEqual(text, GOOD)
        self.assertEqual(mode, 0o600)

    def test_the_copy_is_deleted_afterwards_and_the_original_is_left_alone(self):
        self.lookup(self.sources())
        self.assertFalse(os.path.exists(self.seen[0][1]["cookiefile"]))
        with open(self.cookies, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), GOOD)

    def test_the_copy_is_deleted_even_when_the_lookup_fails(self):
        sources = self.sources(fail=RuntimeError("Sign in to confirm you’re not a bot"))
        with self.assertRaises(MusicError):
            self.lookup(sources)
        self.assertFalse(os.path.exists(self.seen[0][1]["cookiefile"]))

    def test_every_lookup_gets_its_own_copy(self):
        sources = self.sources()
        self.lookup(sources, "one")
        self.lookup(sources, "two")
        first, second = (item[1]["cookiefile"] for item in self.seen)
        self.assertNotEqual(first, second)

    def test_a_read_only_original_works(self):
        os.chmod(self.cookies, 0o444)
        self.lookup(self.sources())
        self.assertEqual(self.seen[0][2], GOOD)

    def test_with_youtube_switched_off_the_cookies_are_not_used(self):
        engine.set_youtube(False)
        self.lookup(self.sources(), "lofi")
        self.assertNotIn("cookiefile", self.seen[0][1])

    def test_a_bad_file_is_ignored_and_the_lookup_still_works(self):
        bad = write(self.folder, "bad.txt", "nonsense")
        with self.assertLogs("modbot.music_sources", level="WARNING") as logged:
            self.lookup(self.sources(cookie_file=bad))
        self.assertNotIn("cookiefile", self.seen[0][1])
        self.assertIn("not being used", logged.output[0])

    def test_the_warning_about_a_bad_file_comes_once_not_for_every_song(self):
        bad = write(self.folder, "bad.txt", "nonsense")
        sources = self.sources(cookie_file=bad)
        with self.assertLogs("modbot.music_sources", level="WARNING") as logged:
            for word in ("one", "two", "three"):
                self.lookup(sources, word)
        self.assertEqual(len([line for line in logged.output if "not being used" in line]), 1)

    def test_the_contents_never_reach_the_log(self):
        sources = self.sources(fail=RuntimeError("Sign in to confirm you’re not a bot"))
        with self.assertLogs("modbot.music_sources", level="DEBUG") as logged:
            logging.getLogger("modbot.music_sources").warning("marker")
            with self.assertRaises(MusicError):
                self.lookup(sources)
        self.assertNotIn(SECRET, "\n".join(logged.output))

    def test_a_missing_file_later_is_handled(self):
        sources = self.sources()
        os.remove(self.cookies)
        with self.assertLogs("modbot.music_sources", level="WARNING"):
            self.lookup(sources)
        self.assertNotIn("cookiefile", self.seen[0][1])


class CheckPartsTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        engine.set_youtube(True)

    def tearDown(self):
        engine.set_youtube(True)
        self._folder.cleanup()

    def line(self, parts):
        return next((part for part in parts if part.name == "YouTube cookies"), None)

    def test_nothing_is_listed_when_no_file_is_set(self):
        self.assertIsNone(self.line(src.check_parts("")))
        self.assertIsNone(self.line(src.check_parts()))

    def test_a_good_file_is_listed_as_found(self):
        part = self.line(src.check_parts(write(self._folder.name, "c.txt", GOOD)))
        self.assertTrue(part.ok)
        self.assertIn("found", part.detail)
        self.assertFalse(part.needed)

    def test_a_bad_file_is_listed_with_the_reason_but_is_not_a_missing_part(self):
        with mock.patch.object(src, "missing_parts", wraps=src.missing_parts):
            parts = src.check_parts(os.path.join(self._folder.name, "nope.txt"))
        part = self.line(parts)
        self.assertFalse(part.ok)
        self.assertIn("wasn't found", part.detail)
        self.assertFalse(part.needed)

    def test_the_path_and_contents_are_not_shown(self):
        path = write(self._folder.name, "c.txt", GOOD)
        shown = " ".join(f"{p.name} {p.detail}" for p in src.check_parts(path))
        self.assertNotIn(SECRET, shown)
        self.assertNotIn(self._folder.name, shown)

    def test_nothing_is_listed_when_youtube_is_off(self):
        engine.set_youtube(False)
        self.assertIsNone(self.line(src.check_parts(write(self._folder.name, "c.txt", GOOD))))


if __name__ == "__main__":
    unittest.main()
