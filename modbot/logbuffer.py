"""The last few hundred log lines, kept in memory, so the dashboard can show what the bot has been doing without anybody opening
the Raspberry Pi's log. Nothing is written to disk."""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass

CAPACITY = 600
SECRET_SETTINGS = ("token", "web_password", "heartbeat_url", "youtube_api_key", "twitch_client_id", "twitch_client_secret",
                   "kick_client_id", "kick_client_secret")
MAX_LINE = 1500  # a very long message (or traceback) is cut here


@dataclass(frozen=True)
class Entry:
    time: float
    level: int
    name: str
    text: str


class LogBuffer(logging.Handler):
    def __init__(self, capacity: int = CAPACITY) -> None:
        super().__init__(level=logging.DEBUG)
        self._entries: deque[Entry] = deque(maxlen=capacity)
        self._secrets: list[str] = []
        self._guard = threading.Lock()

    def hide(self, *secrets: str) -> None:
        """Texts that must never appear in the buffer (the token, passwords, keys). Anything shorter than 6 characters is ignored."""
        with self._guard:
            for secret in secrets:
                if secret and len(secret) >= 6 and secret not in self._secrets:
                    self._secrets.append(secret)

    def hide_secrets_of(self, config: object) -> None:
        """Hides every secret setting of the bot (token, password, keys). Settings that are missing are skipped."""
        self.hide(*(str(getattr(config, name, "") or "") for name in SECRET_SETTINGS))

    def _clean(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, "••••")
        return text if len(text) <= MAX_LINE else text[:MAX_LINE] + " …"

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + logging.Formatter().formatException(record.exc_info)
            entry = Entry(record.created, record.levelno, record.name, self._clean(text))
        except Exception:  # a log line must never be the thing that breaks the bot
            return
        with self._guard:
            self._entries.append(entry)

    def entries(self, min_level: int = 0, contains: str = "", limit: int = 200) -> list[Entry]:
        """The newest entries (newest last) at `min_level` or above that contain the text (case does not matter)."""
        needle = contains.casefold().strip()
        with self._guard:
            picked = [e for e in self._entries if e.level >= min_level and (not needle or needle in e.text.casefold() or needle in e.name.casefold())]
        return picked[-max(1, limit):]

    def __len__(self) -> int:
        return len(self._entries)


_installed: LogBuffer | None = None


def install(capacity: int = CAPACITY) -> LogBuffer:
    """Starts collecting the log lines (once: calling it again returns the same buffer)."""
    global _installed
    if _installed is None:
        _installed = LogBuffer(capacity)
        logging.getLogger().addHandler(_installed)
    return _installed


def current() -> LogBuffer | None:
    return _installed


def level_name(level: int) -> str:
    return {logging.CRITICAL: "CRITICAL", logging.ERROR: "ERROR", logging.WARNING: "WARNING", logging.INFO: "INFO", logging.DEBUG: "DEBUG"}.get(level, str(level))
