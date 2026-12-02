"""The in-memory log the dashboard shows."""

import logging
import unittest
from types import SimpleNamespace

from modbot import logbuffer


class LogBufferTests(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger("modbot.test_logbuffer")
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        self.buffer = logbuffer.LogBuffer(capacity=5)
        self.logger.addHandler(self.buffer)
        self.addCleanup(self.logger.removeHandler, self.buffer)

    def test_lines_are_kept_in_order(self):
        self.logger.info("one")
        self.logger.warning("two %s", "here")
        texts = [e.text for e in self.buffer.entries()]
        self.assertEqual(texts, ["one", "two here"])
        self.assertEqual(self.buffer.entries()[1].level, logging.WARNING)
        self.assertEqual(self.buffer.entries()[0].name, "modbot.test_logbuffer")

    def test_only_the_newest_are_kept(self):
        for n in range(9):
            self.logger.info("line %d", n)
        self.assertEqual([e.text for e in self.buffer.entries()], [f"line {n}" for n in range(4, 9)])
        self.assertEqual(len(self.buffer), 5)

    def test_level_and_word_filters(self):
        self.logger.info("all fine")
        self.logger.warning("Disk is getting full")
        self.logger.error("boom")
        self.assertEqual([e.text for e in self.buffer.entries(min_level=logging.WARNING)], ["Disk is getting full", "boom"])
        self.assertEqual([e.text for e in self.buffer.entries(contains="DISK")], ["Disk is getting full"])
        self.assertEqual([e.text for e in self.buffer.entries(contains="test_logbuffer", limit=1)], ["boom"])
        self.assertEqual(self.buffer.entries(contains="nothing like this"), [])

    def test_a_traceback_is_included(self):
        try:
            raise ValueError("bad thing")
        except ValueError:
            self.logger.exception("it failed")
        (entry,) = self.buffer.entries()
        self.assertIn("it failed", entry.text)
        self.assertIn("ValueError: bad thing", entry.text)

    def test_secrets_never_get_in(self):
        self.buffer.hide("tok-en-123456", "x", "")
        self.logger.info("logging in with tok-en-123456 now")
        self.logger.info("x marks the spot")  # too short to be treated as a secret
        texts = [e.text for e in self.buffer.entries()]
        self.assertEqual(texts, ["logging in with •••• now", "x marks the spot"])

    def test_every_secret_setting_is_hidden(self):
        config = SimpleNamespace(token="token-aaaaaaaa", web_password="pass-bbbbbbbb", heartbeat_url="https://hc.example/ping/cccccccc",
                                 youtube_api_key="", other="not secret")
        self.buffer.hide_secrets_of(config)
        self.buffer.hide_secrets_of(SimpleNamespace())  # a config without any of them is fine
        self.logger.info("a token-aaaaaaaa b pass-bbbbbbbb c https://hc.example/ping/cccccccc d not secret")
        self.assertEqual(self.buffer.entries()[0].text, "a •••• b •••• c •••• d not secret")

    def test_a_huge_line_is_cut(self):
        self.logger.info("x" * 5000)
        self.assertLessEqual(len(self.buffer.entries()[0].text), logbuffer.MAX_LINE + 3)

    def test_a_broken_record_never_raises(self):
        record = logging.LogRecord("modbot.x", logging.INFO, "f", 1, "%d", ("not a number",), None)
        self.buffer.emit(record)  # (the message can't be formatted: it is skipped quietly)
        self.assertEqual(self.buffer.entries(), [])

    def test_install_is_done_once(self):
        first = logbuffer.install()
        self.assertIs(logbuffer.install(), first)
        self.assertIs(logbuffer.current(), first)
        self.assertEqual(sum(isinstance(h, logbuffer.LogBuffer) for h in logging.getLogger().handlers), 1)

    def test_level_names(self):
        self.assertEqual(logbuffer.level_name(logging.WARNING), "WARNING")
        self.assertEqual(logbuffer.level_name(7), "7")


if __name__ == "__main__":
    unittest.main()
