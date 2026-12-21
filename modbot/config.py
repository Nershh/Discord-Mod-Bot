from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

from dotenv import load_dotenv

from .web_engine import DEFAULT_PORT, clamp_port


# "Configuration error" in the standard list of exit codes. The Raspberry Pi service is told not to restart the bot
# after this one: starting again can't fix a missing or wrong token, it would only keep asking Discord to log in.
EXIT_SETUP_PROBLEM = 78
# "Temporary failure" in the standard list of exit codes. The bot ends itself with it after being cut off from Discord for too
# long (see health.py); the Raspberry Pi service starts it again, which is what gets a stuck connection going.
EXIT_STUCK_OFFLINE = 75


def whole_number(name: str, default: int) -> int:
    """A whole-number setting from the environment: blank means `default`; anything else must be a number."""
    text = os.getenv(name, "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        raise setup_problem(f"{name} must be a whole number (or left blank).") from None


def _offline_minutes(value: int) -> int:
    """0 (or less) switches the self-restart off; anything else is kept between 5 minutes and 4 hours."""
    return 0 if value <= 0 else max(5, min(240, value))


def setup_problem(message: str) -> SystemExit:
    """Shows the message and returns the exception that stops the bot with the "setup problem" exit code."""
    print(message, file=sys.stderr)
    return SystemExit(EXIT_SETUP_PROBLEM)


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)  # a secret: never show it in logs
    database_path: str = "data/modbot.db"
    dev_guild_id: int | None = None
    sync_commands: bool = True
    log_level: str = "INFO"
    # Set MUSIC_YOUTUBE=false to keep YouTube out of the music bot (it is on otherwise).
    music_youtube: bool = True
    # Optional: a cookies.txt exported from a browser, used for YouTube lookups when YouTube says it wants proof of a human.
    music_cookies_file: str = ""
    # Backups of the database (see ops_engine): every night at BACKUP_HOUR (the computer's own clock), the newest
    # BACKUP_KEEP are kept. BACKUP_COPY_TO is a second folder (a USB stick, say) that gets a copy of each one;
    # Each one (zipped) is also sent to the bot's owner in ONE private message that is edited every night; the switch for that
    # is on the dashboard's Backups page (it is on from version 12 on), so there is nothing to set here.
    backup_keep: int = 7
    backup_hour: int = 4
    backup_copy_to: str = ""
    # Optional "is the bot up?" ping: this address is fetched every HEARTBEAT_SECONDS while the bot is connected.
    # It usually contains a secret, so it is never logged or shown in full.
    heartbeat_url: str = field(default="", repr=False)
    heartbeat_seconds: int = 300
    # How many minutes the bot may stay cut off from Discord before it restarts itself (only when the Raspberry Pi service
    # runs it, because that is what starts it again). 0 = never.
    offline_restart_minutes: int = 15
    # The dashboard: a small website, on the bot's own computer, to see how the bot is doing and to change settings (see web.py).
    # It starts only when WEB_ENABLED is true and WEB_PASSWORD is a good password. WEB_HOST 0.0.0.0 = reachable from the home
    # network; 127.0.0.1 = only from the computer itself (an SSH tunnel then reaches it).
    web_enabled: bool = False
    web_host: str = "0.0.0.0"
    web_port: int = DEFAULT_PORT
    web_password: str = field(default="", repr=False)
    # true = the dashboard's Update page accepts a new bot zip and installs it. Anybody who knows the dashboard password can then make
    # the bot run any program, so set this to false if the dashboard should only show and change settings.
    web_updates: bool = True
    # Optional: the GitHub repository (owner/name) whose newest release the dashboard's Update page looks for. Blank = it doesn't look.
    update_check_repo: str = ""
    # true = the bot sends its owner a private message when somebody signs in to the dashboard from a new address or gets locked out
    # for guessing wrong passwords.
    web_login_alerts: bool = True
    # true = once a week the bot sends its owner a short list of the slash commands that failed (nothing is sent in a week without failures).
    error_report: bool = True
    # Optional keys for the live alerts (/config notify). Without them it still works, with fewer details.
    youtube_api_key: str = field(default="", repr=False)
    twitch_client_id: str = field(default="", repr=False)
    twitch_client_secret: str = field(default="", repr=False)
    kick_client_id: str = field(default="", repr=False)
    kick_client_secret: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()

        token = os.getenv("DISCORD_TOKEN", "").strip()
        if not token:
            raise setup_problem(
                "DISCORD_TOKEN is not set. Copy .env.example to .env and paste your bot token into it."
            )

        dev_guild = os.getenv("DEV_GUILD_ID", "").strip()
        if dev_guild and not dev_guild.isdigit():
            raise setup_problem("DEV_GUILD_ID must be a numeric server ID (or left blank).")

        return cls(
            token=token,
            database_path=os.getenv("DATABASE_PATH", "").strip() or "data/modbot.db",
            dev_guild_id=int(dev_guild) if dev_guild else None,
            sync_commands=os.getenv("SYNC_COMMANDS", "true").strip().lower() not in {"0", "false", "no"},
            log_level=(os.getenv("LOG_LEVEL", "INFO").strip() or "INFO").upper(),
            music_youtube=os.getenv("MUSIC_YOUTUBE", "true").strip().lower() not in {"0", "false", "no", "off"},
            music_cookies_file=os.getenv("MUSIC_COOKIES_FILE", "").strip(),
            backup_keep=max(1, min(60, whole_number("BACKUP_KEEP", 7))),
            backup_hour=max(0, min(23, whole_number("BACKUP_HOUR", 4))),
            backup_copy_to=os.getenv("BACKUP_COPY_TO", "").strip(),
            heartbeat_url=os.getenv("HEARTBEAT_URL", "").strip(),
            heartbeat_seconds=max(60, min(3600, whole_number("HEARTBEAT_SECONDS", 300))),
            offline_restart_minutes=_offline_minutes(whole_number("OFFLINE_RESTART_MINUTES", 15)),
            web_enabled=os.getenv("WEB_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"},
            web_host=os.getenv("WEB_HOST", "").strip() or "0.0.0.0",
            web_port=clamp_port(whole_number("WEB_PORT", DEFAULT_PORT)),
            web_password=os.getenv("WEB_PASSWORD", "").strip(),
            web_updates=os.getenv("WEB_UPDATES", "true").strip().lower() not in {"0", "false", "no", "off"},
            update_check_repo=os.getenv("UPDATE_CHECK_REPO", "").strip(),
            web_login_alerts=os.getenv("WEB_LOGIN_ALERTS", "true").strip().lower() not in {"0", "false", "no", "off"},
            error_report=os.getenv("ERROR_REPORT", "true").strip().lower() not in {"0", "false", "no", "off"},
            youtube_api_key=os.getenv("YOUTUBE_API_KEY", "").strip(),
            twitch_client_id=os.getenv("TWITCH_CLIENT_ID", "").strip(),
            twitch_client_secret=os.getenv("TWITCH_CLIENT_SECRET", "").strip(),
            kick_client_id=os.getenv("KICK_CLIENT_ID", "").strip(),
            kick_client_secret=os.getenv("KICK_CLIENT_SECRET", "").strip(),
        )
