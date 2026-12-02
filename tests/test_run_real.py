"""How the bot starts and stops, with the real discord.py: bad-token and switch-off messages, and the "please stop" signal
that a Raspberry Pi's service manager sends (it must close the bot properly instead of cutting it off)."""

import asyncio
import os
import signal
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot import bot as botmod  # noqa: E402
from modbot.config import EXIT_SETUP_PROBLEM, Config  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "secret-token-value-123"


def run_with(error):
    """bot.run() when starting the bot raises `error`; returns the exit code (None when run() simply returned)."""

    async def fake_run(config):
        raise error

    with mock.patch.object(botmod.Config, "from_env", return_value=Config(token=TOKEN)), \
            mock.patch.object(botmod, "_run", fake_run), mock.patch.object(botmod.logging, "basicConfig"):
        try:
            botmod.run()
        except SystemExit as stop:
            return stop.code
    return None


class StartProblemTests(unittest.TestCase):
    def test_a_token_discord_refuses_stops_with_the_setup_code_and_a_plain_message(self):
        with self.assertLogs(botmod.log, "CRITICAL") as logged:
            code = run_with(discord.LoginFailure("Improper token has been passed."))
        self.assertEqual(code, EXIT_SETUP_PROBLEM)
        text = "\n".join(logged.output)
        self.assertIn("DISCORD_TOKEN=", text)
        self.assertIn("Reset Token", text)
        self.assertNotIn(TOKEN, text)

    def test_switched_off_intents_stop_with_the_setup_code_and_say_which_ones(self):
        with self.assertLogs(botmod.log, "CRITICAL") as logged:
            code = run_with(discord.PrivilegedIntentsRequired(None))
        self.assertEqual(code, EXIT_SETUP_PROBLEM)
        text = "\n".join(logged.output)
        self.assertIn("Server Members Intent", text)
        self.assertIn("Message Content Intent", text)

    def test_other_errors_are_not_hidden_behind_the_setup_code(self):
        # a crash must still be a crash (and be restarted), not look like "fix your settings"
        with self.assertRaises(RuntimeError):
            run_with(RuntimeError("boom"))

    def test_ctrl_c_ends_quietly(self):
        self.assertIsNone(run_with(KeyboardInterrupt()))


class OpusCheckTests(unittest.TestCase):
    def test_the_real_library_has_what_the_check_relies_on(self):
        self.assertTrue(callable(discord.opus.is_loaded))
        self.assertTrue(callable(getattr(discord.opus, "_load_default", None)))

    def test_the_check_gives_a_yes_or_no_on_this_computer(self):
        from modbot import music_sources

        self.assertIsInstance(music_sources.has_opus(), bool)


@unittest.skipIf(sys.platform == "win32", "Windows has no SIGTERM to catch")
class StopSignalTests(unittest.TestCase):
    def test_the_stop_signal_closes_the_bot_once(self):
        closed = []

        async def scenario():
            async def close():
                closed.append("close")

            bot = SimpleNamespace(close=close, stop_task=None)
            self.assertTrue(botmod.close_when_told_to_stop(bot))
            os.kill(os.getpid(), signal.SIGTERM)
            for _ in range(100):
                if bot.stop_task is not None:
                    break
                await asyncio.sleep(0.01)
            await bot.stop_task
            return bot

        asyncio.run(scenario())
        self.assertEqual(closed, ["close"])

    def test_a_system_without_the_signal_just_carries_on(self):
        async def scenario():
            loop = mock.Mock()
            loop.add_signal_handler.side_effect = NotImplementedError
            with mock.patch.object(botmod.asyncio, "get_running_loop", return_value=loop):
                return botmod.close_when_told_to_stop(SimpleNamespace(close=None, stop_task=None))

        self.assertFalse(asyncio.run(scenario()))

    def test_a_real_process_shuts_down_cleanly_when_told_to_stop(self):
        script = textwrap.dedent(
            """
            import asyncio
            from modbot import bot as botmod
            from modbot.config import Config

            events = []

            class Quiet(botmod.ModBot):
                async def start(self, token, **kwargs):
                    print("READY", flush=True)
                    while not self.is_closed():
                        await asyncio.sleep(0.05)

                async def close(self):
                    events.append("close")
                    await super().close()

            botmod.ModBot = Quiet
            asyncio.run(botmod._run(Config(token="not-a-real-token")))
            print("CLOSED", len(events) >= 1, flush=True)
            """
        )
        process = subprocess.Popen(
            [sys.executable, "-c", script], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dict(os.environ)
        )
        try:
            first = process.stdout.readline()
            self.assertEqual(first.strip(), "READY", process.stderr.read() if process.poll() is not None else "")
            process.send_signal(signal.SIGTERM)
            out, err = process.communicate(timeout=30)
        finally:
            if process.poll() is None:
                process.kill()
        self.assertEqual(process.returncode, 0, err)
        self.assertIn("CLOSED True", out)


if __name__ == "__main__":
    unittest.main()
