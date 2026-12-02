"""davey 0.2 and discord.py 2.7 don't fit together (the bot's sound is dropped by every listener): detection and the pin."""

import asyncio
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from modbot import music_sources as sources
from modbot.cogs import music as music_cog
from modbot.utils import ModError

ROOT = Path(__file__).resolve().parent.parent


class OldDavey:  # davey 0.1.x: no prepare_transition
    class DaveSession:
        pass


class NewDavey:  # davey 0.2.x
    class DaveSession:
        def prepare_transition(self, transition_id, protocol_version):
            pass

        def execute_transition(self, transition_id):
            pass


class DetectionTests(unittest.TestCase):
    def test_the_old_davey_is_fine_with_discord_py_as_it_is(self):
        self.assertIsNone(sources.davey_problem(OldDavey, discord_handles=False))

    def test_the_new_davey_with_a_discord_py_that_does_not_know_it_is_a_problem(self):
        problem = sources.davey_problem(NewDavey, discord_handles=False)
        self.assertIn("too new", problem)
        self.assertIn('install "davey<0.2"', problem)

    def test_the_new_davey_is_fine_once_discord_py_handles_it(self):
        self.assertIsNone(sources.davey_problem(NewDavey, discord_handles=True))

    def test_the_fix_names_the_right_pip_for_the_computer(self):
        with mock.patch.object(sources.engine, "on_windows", return_value=True):
            self.assertIn(r".venv\Scripts\pip", sources.davey_problem(NewDavey, discord_handles=False))
        with mock.patch.object(sources.engine, "on_windows", return_value=False):
            self.assertIn(".venv/bin/pip", sources.davey_problem(NewDavey, discord_handles=False))

    def test_no_davey_at_all_is_not_this_problem(self):
        with mock.patch.dict("sys.modules", {"davey": None}):  # makes `import davey` fail
            self.assertIsNone(sources.davey_problem())

    def test_a_davey_without_a_session_class_is_left_alone(self):
        self.assertIsNone(sources.davey_problem(SimpleNamespace(), discord_handles=False))

    def test_the_installed_discord_py_is_read_to_see_whether_it_knows_the_new_calls(self):
        sources._discord_handles_transitions.cache_clear()
        with mock.patch("inspect.getsource", return_value="nothing about it here"):
            self.assertFalse(sources._discord_handles_transitions())
        sources._discord_handles_transitions.cache_clear()
        with mock.patch("inspect.getsource", return_value="... dave_session.prepare_transition(...) ..."):
            self.assertTrue(sources._discord_handles_transitions())
        sources._discord_handles_transitions.cache_clear()
        with mock.patch("inspect.getsource", side_effect=OSError("no source")):
            self.assertTrue(sources._discord_handles_transitions())  # can't tell: no false alarm
        sources._discord_handles_transitions.cache_clear()


class CheckTests(unittest.TestCase):
    def davey_line(self):
        return next(part for part in sources.check_parts() if part.name.startswith("Voice encryption"))

    def test_a_davey_that_does_not_fit_is_a_missing_part_with_the_fix_in_the_line(self):
        with mock.patch.object(sources, "has_module", return_value=True), \
                mock.patch.object(sources, "davey_problem", return_value="davey is too new ... install"):
            part = self.davey_line()
        self.assertFalse(part.ok)
        self.assertTrue(part.needed)
        self.assertIn("too new", part.detail)

    def test_a_davey_that_fits_is_fine(self):
        with mock.patch.object(sources, "has_module", return_value=True), mock.patch.object(sources, "davey_problem", return_value=None):
            self.assertTrue(self.davey_line().ok)

    def test_a_missing_davey_is_still_missing(self):
        real = sources.has_module
        with mock.patch.object(sources, "has_module", side_effect=lambda name: False if name == "davey" else real(name)):
            self.assertFalse(self.davey_line().ok)


def voice_with(protocol, can):
    return SimpleNamespace(_connection=SimpleNamespace(dave_protocol_version=protocol, can_encrypt=can))


class HintTests(unittest.TestCase):
    def test_no_hint_when_encryption_works_or_is_not_used(self):
        self.assertIsNone(sources.encryption_hint(voice_with(1, True)))
        self.assertIsNone(sources.encryption_hint(voice_with(0, False)))
        self.assertIsNone(sources.encryption_hint(SimpleNamespace()))  # a pretend voice connection without the details

    def test_a_hint_names_the_davey_problem_when_that_is_the_reason(self):
        with mock.patch.object(sources, "davey_problem", return_value="davey is too new ... fix"):
            self.assertEqual(sources.encryption_hint(voice_with(1, False)), "davey is too new ... fix")

    def test_a_hint_still_says_something_when_the_reason_is_not_known(self):
        with mock.patch.object(sources, "davey_problem", return_value=None):
            self.assertIn("did not start", sources.encryption_hint(voice_with(1, False)))

    def test_the_facts_line_still_says_not_active(self):
        self.assertIn("end-to-end encryption NOT active", sources.voice_facts(voice_with(1, False)))


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_beep_nobody_can_hear_is_reported_as_that_not_as_a_success(self):
        voice = SimpleNamespace(
            _connection=SimpleNamespace(dave_protocol_version=1, can_encrypt=False), channel=SimpleNamespace(id=5, members=[], mention="#vc"),
            is_connected=lambda: True, stop=lambda: None,
        )
        voice.play = lambda source, after=None: asyncio.get_running_loop().call_later(0.0, after, None)
        cog = music_cog.Music.__new__(music_cog.Music)
        cog.players, cog._locks, cog._ffmpeg = {}, {}, "/x/ffmpeg"
        guild = SimpleNamespace(id=1, voice_client=voice)
        with mock.patch.object(music_cog.discord, "FFmpegPCMAudio", return_value=object()), \
                mock.patch.object(music_cog.discord, "PCMVolumeTransformer", return_value=object()), \
                mock.patch.object(music_cog, "TEST_BEEP_SECONDS", 0), \
                mock.patch.object(sources, "davey_problem", return_value="davey is too new ... fix"):
            text = await cog._beep(guild, voice.channel, "/x/ffmpeg")
        self.assertIn("nobody can hear it", text)
        self.assertIn("davey is too new", text)
        self.assertNotIn("Did you hear it?", text)

    async def test_play_refuses_with_a_plain_message_when_nobody_would_hear_it(self):
        cog = music_cog.Music.__new__(music_cog.Music)

        async def home(interaction):
            return 1

        cog._home_check = home
        cog._voice_channel_of = lambda member: SimpleNamespace(id=5)
        cog._check_voice_channel = lambda channel: None
        interaction = SimpleNamespace(guild=SimpleNamespace(id=1), user=SimpleNamespace(id=2), channel_id=1)
        with mock.patch.object(sources, "davey_problem", return_value="davey is too new ... fix"):
            with self.assertRaises(ModError) as raised:
                await cog._request(interaction, "some song", front=False)
        self.assertIn("can't make any sound", str(raised.exception))
        self.assertIn("/music check", str(raised.exception))


class PinTests(unittest.TestCase):
    def lines(self):
        return [line.strip() for line in (ROOT / "requirements-music.txt").read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]

    def test_davey_is_kept_below_version_0_2(self):
        pins = [line for line in self.lines() if line.startswith("davey")]
        self.assertEqual(len(pins), 1)
        self.assertRegex(pins[0], r"^davey>=0\.1\.0,<0\.2$")

    def test_the_pin_comes_before_discord_py_so_pip_never_fetches_0_2_first(self):
        lines = self.lines()
        names = [re.split(r"[<>=\[]", line)[0] for line in lines]
        self.assertLess(names.index("davey"), names.index("discord.py"))

    def test_discord_py_is_not_pinned_so_a_fixed_release_can_come(self):
        self.assertIn("discord.py[voice]>=2.7", self.lines())


if __name__ == "__main__":
    unittest.main()
