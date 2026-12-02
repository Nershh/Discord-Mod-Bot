import contextlib
import io
import os
import unittest
from unittest import mock

from modbot.config import EXIT_SETUP_PROBLEM, Config


def load(**env):
    """Config.from_env() with only these settings (and without reading the real .env file)."""
    base = {"DISCORD_TOKEN": "x" * 60}
    with mock.patch("modbot.config.load_dotenv"), mock.patch.dict(os.environ, {**base, **env}, clear=True):
        return Config.from_env()


class MusicYoutubeSettingTests(unittest.TestCase):
    def test_youtube_is_on_when_the_line_is_missing(self):
        self.assertTrue(load().music_youtube)

    def test_a_blank_line_leaves_it_on(self):
        self.assertTrue(load(MUSIC_YOUTUBE="").music_youtube)
        self.assertTrue(load(MUSIC_YOUTUBE="   ").music_youtube)

    def test_yes_and_true_leave_it_on(self):
        for value in ("true", "True", "yes", "1", "on", "anything else"):
            self.assertTrue(load(MUSIC_YOUTUBE=value).music_youtube, value)

    def test_false_no_zero_and_off_switch_it_off_in_any_spelling(self):
        for value in ("false", "FALSE", " False ", "no", "No", "0", "off", "OFF"):
            self.assertFalse(load(MUSIC_YOUTUBE=value).music_youtube, value)

    def test_the_default_of_the_settings_object_is_on(self):
        self.assertTrue(Config(token="t").music_youtube)

    def test_the_other_settings_are_untouched(self):
        config = load(MUSIC_YOUTUBE="false", DEV_GUILD_ID="", SYNC_COMMANDS="true")
        self.assertEqual((config.dev_guild_id, config.sync_commands, config.database_path), (None, True, "data/modbot.db"))

    def test_the_token_is_still_hidden_in_the_printout(self):
        self.assertNotIn("x" * 60, repr(load()))


class OpsSettingsTests(unittest.TestCase):
    def test_the_defaults_when_nothing_is_set(self):
        config = load()
        self.assertEqual((config.backup_keep, config.backup_hour, config.backup_copy_to), (7, 4, ""))
        self.assertEqual((config.heartbeat_url, config.heartbeat_seconds, config.music_cookies_file), ("", 300, ""))

    def test_blank_lines_mean_the_default(self):
        config = load(BACKUP_KEEP="", BACKUP_HOUR=" ", HEARTBEAT_SECONDS="", BACKUP_COPY_TO="  ", HEARTBEAT_URL="", MUSIC_COOKIES_FILE="")
        self.assertEqual((config.backup_keep, config.backup_hour, config.heartbeat_seconds), (7, 4, 300))

    def test_values_are_read(self):
        config = load(BACKUP_KEEP="14", BACKUP_HOUR="23", BACKUP_COPY_TO=" /media/usb/backups ",
                      HEARTBEAT_URL=" https://hc-ping.com/abc ", HEARTBEAT_SECONDS="120", MUSIC_COOKIES_FILE="cookies.txt")
        self.assertEqual((config.backup_keep, config.backup_hour, config.backup_copy_to), (14, 23, "/media/usb/backups"))
        self.assertEqual((config.heartbeat_url, config.heartbeat_seconds, config.music_cookies_file),
                         ("https://hc-ping.com/abc", 120, "cookies.txt"))

    def test_numbers_outside_the_sensible_range_are_brought_inside_it(self):
        config = load(BACKUP_KEEP="0", BACKUP_HOUR="99", HEARTBEAT_SECONDS="5")
        self.assertEqual((config.backup_keep, config.backup_hour, config.heartbeat_seconds), (1, 23, 60))
        config = load(BACKUP_KEEP="5000", BACKUP_HOUR="-4", HEARTBEAT_SECONDS="999999")
        self.assertEqual((config.backup_keep, config.backup_hour, config.heartbeat_seconds), (60, 0, 3600))

    def test_the_old_dm_line_in_an_env_file_is_ignored(self):
        self.assertFalse(hasattr(load(BACKUP_DM_OWNER="false"), "backup_dm_owner"))  # the switch is on the dashboard's Backups page now

    def test_a_number_that_is_not_a_number_stops_the_bot_with_a_clear_message(self):
        for name in ("BACKUP_KEEP", "BACKUP_HOUR", "HEARTBEAT_SECONDS"):
            shown = io.StringIO()
            with mock.patch("modbot.config.load_dotenv"), mock.patch.dict(
                os.environ, {"DISCORD_TOKEN": "x" * 60, name: "seven"}, clear=True
            ), contextlib.redirect_stderr(shown):
                with self.assertRaises(SystemExit) as caught:
                    Config.from_env()
            self.assertEqual(caught.exception.code, EXIT_SETUP_PROBLEM)
            self.assertIn(f"{name} must be a whole number", shown.getvalue())

    def test_the_ping_address_is_hidden_in_the_printout(self):
        self.assertNotIn("secret-part", repr(load(HEARTBEAT_URL="https://hc-ping.com/secret-part")))


class SetupProblemTests(unittest.TestCase):
    """A missing or wrong setting stops the bot with exit code 78. The Raspberry Pi service does not restart the bot for that
    code: starting again can't fix a missing token, it would only keep asking Discord to log in."""

    def stop(self, **env):
        shown = io.StringIO()
        with mock.patch("modbot.config.load_dotenv"), mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(shown):
            with self.assertRaises(SystemExit) as caught:
                Config.from_env()
        return caught.exception.code, shown.getvalue()

    def test_the_code_is_the_standard_configuration_error(self):
        self.assertEqual(EXIT_SETUP_PROBLEM, 78)

    def test_a_missing_token_stops_with_that_code_and_says_why(self):
        for env in ({}, {"DISCORD_TOKEN": ""}, {"DISCORD_TOKEN": "   "}):
            code, text = self.stop(**env)
            self.assertEqual(code, EXIT_SETUP_PROBLEM)
            self.assertIn("DISCORD_TOKEN is not set", text)
            self.assertIn(".env", text)

    def test_a_server_id_that_is_not_a_number_stops_with_that_code(self):
        code, text = self.stop(DISCORD_TOKEN="x" * 60, DEV_GUILD_ID="my server")
        self.assertEqual(code, EXIT_SETUP_PROBLEM)
        self.assertIn("DEV_GUILD_ID must be a numeric server ID", text)

    def test_the_token_is_never_printed_with_the_message(self):
        _, text = self.stop(DISCORD_TOKEN="secret-token-value", DEV_GUILD_ID="oops")
        self.assertNotIn("secret-token-value", text)


if __name__ == "__main__":
    unittest.main()
