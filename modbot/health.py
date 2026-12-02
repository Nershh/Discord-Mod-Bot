"""Staying online: the plain parts of the watchdog, with nothing in here talking to Discord.

Three things can keep a bot offline until somebody switches the Raspberry Pi off and on:

* the bot hangs (the program is alive but frozen): the service file asks systemd to watch for it, and this file sends
  systemd the "still alive" message (`notify_systemd`) only while the bot's own loop is really running;
* the bot loses its connection to Discord and never gets it back: `OfflineTracker` counts how long that lasts, and the
  watchdog cog then ends the bot on purpose so that the service starts it fresh;
* the program ends or the Pi loses power and nobody knows why: a small file next to the database remembers each start and
  each proper stop, so the next start can say what happened (`begin_run`, `describe_previous`) and /botstatus can show it.

Everything that reads the computer or a file takes its source as an argument, so the tests can feed it fakes.
"""

from __future__ import annotations

import json
import math
import os
import socket
from dataclasses import dataclass
from pathlib import Path

from .ops_engine import ago, format_uptime

# --------------------------------------------------------------------------- the settings

DEFAULT_OFFLINE_MINUTES = 15
MIN_OFFLINE_MINUTES, MAX_OFFLINE_MINUTES = 5, 240
TICK_SECONDS = 15.0  # how often the bot checks itself when no systemd limit says otherwise
KEEP_RUNS = 30  # how many starts the little history file remembers
TOUCH_SECONDS = 300  # "last seen alive" is written this often (not more: it is an SD card)


def clamp_offline_minutes(value: int | None) -> int:
    """0 means "never restart on my own"; anything else stays between 5 minutes and 4 hours."""
    if value is None:
        return DEFAULT_OFFLINE_MINUTES
    value = int(value)
    return 0 if value <= 0 else max(MIN_OFFLINE_MINUTES, min(MAX_OFFLINE_MINUTES, value))


# --------------------------------------------------------------------------- talking to systemd


def notify_systemd(message: str, environ: dict | None = None) -> bool:
    """Sends a message ("READY=1", "WATCHDOG=1", "STATUS=...") to systemd. False when there is no systemd to tell.

    systemd hands the service the address of a private socket in NOTIFY_SOCKET; this is the whole of its notify protocol.
    """
    env = os.environ if environ is None else environ
    address = env.get("NOTIFY_SOCKET", "")
    if not address or not hasattr(socket, "AF_UNIX"):
        return False
    if address[0] == "@":  # a name in the "abstract" space (no file) starts with @, which means a zero byte
        address = "\0" + address[1:]
    elif address[0] != "/":
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.sendto(message.encode("utf-8", errors="replace"), address)
    except OSError:
        return False
    return True


def under_systemd(environ: dict | None = None) -> bool:
    """Is the bot run by the Raspberry Pi service? Only then will somebody start it again after it ends itself."""
    env = os.environ if environ is None else environ
    return bool(env.get("NOTIFY_SOCKET") or env.get("INVOCATION_ID"))


def watchdog_limit(environ: dict | None = None) -> float | None:
    """How many seconds systemd lets pass without a "still alive" message (None when it isn't watching)."""
    env = os.environ if environ is None else environ
    try:
        microseconds = int(env.get("WATCHDOG_USEC", ""))
    except ValueError:
        return None
    return microseconds / 1_000_000 if microseconds > 0 and env.get("NOTIFY_SOCKET") else None


def tick_seconds(limit: float | None) -> float:
    """How often to check and send "still alive": three times in every limit, but never faster than 2 s or slower than 15 s."""
    if not limit:
        return TICK_SECONDS
    return max(2.0, min(TICK_SECONDS, limit / 3))


# --------------------------------------------------------------------------- being cut off from Discord


def looks_connected(ready: bool, closed: bool, latency: object) -> bool:
    """Is the bot really talking to Discord? `latency` is discord.py's: not a number (or infinite) while there is no live link."""
    return bool(ready) and not closed and isinstance(latency, (int, float)) and math.isfinite(latency)


class OfflineTracker:
    """Counts how long the bot has been without a connection to Discord. The clock starts at the start of the program."""

    def __init__(self, limit_seconds: float, now: float) -> None:
        self.limit = max(0.0, float(limit_seconds))
        self.since: float | None = now

    def update(self, connected: bool, now: float) -> None:
        if connected:
            self.since = None
        elif self.since is None:
            self.since = now

    def offline_for(self, now: float) -> float:
        return 0.0 if self.since is None else max(0.0, now - self.since)

    def should_restart(self, now: float) -> bool:
        return self.limit > 0 and self.offline_for(now) >= self.limit


# --------------------------------------------------------------------------- the history file

STATE_NAME = "health.json"
BOOT_ID_FILE = "/proc/sys/kernel/random/boot_id"


def state_path(database_path: str | None) -> Path | None:
    """The history file lives next to the database (None for a database that isn't a file)."""
    if not database_path or database_path == ":memory:":
        return None
    return Path(database_path).resolve().parent / STATE_NAME


def current_boot_id(path: str = BOOT_ID_FILE) -> str | None:
    """A number that is new every time the computer starts (None where the computer doesn't say)."""
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def read_runs(path: Path | None) -> list[dict]:
    if path is None:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    runs = data.get("runs") if isinstance(data, dict) else None
    return [run for run in runs if isinstance(run, dict) and isinstance(run.get("start"), (int, float))] if isinstance(runs, list) else []


def _write_runs(path: Path, runs: list[dict]) -> bool:
    """Writes the whole file in one go, so a power cut can't leave half of it."""
    temporary = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps({"runs": runs[-KEEP_RUNS:]}), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class Previous:
    """What the run before this one looked like when this one started."""

    clean: bool  # it was stopped properly (a restart, an update, a shutdown, or on purpose by the watchdog)
    reason: str  # "stop", "stuck" or "" (it never said)
    last_seen: float | None  # when it was last known to be alive
    same_boot: bool | None  # True: the computer had not restarted in between; None: not known


def begin_run(path: Path | None, now: float, boot_id: str | None) -> Previous | None:
    """Writes down that a run starts, and returns what the previous run's end looked like (None at the very first start)."""
    if path is None:
        return None
    runs = read_runs(path)
    previous = None
    if runs:
        last = runs[-1]
        seen = last.get("last", last.get("start"))
        old_boot = last.get("boot")
        previous = Previous(
            clean=bool(last.get("end")),
            reason=str(last.get("reason") or ""),
            last_seen=float(seen) if isinstance(seen, (int, float)) else None,
            same_boot=(old_boot == boot_id) if old_boot and boot_id else None,
        )
    runs.append({"start": now, "last": now, "boot": boot_id, "end": None, "reason": ""})
    _write_runs(path, runs)
    return previous


def touch_run(path: Path | None, now: float) -> None:
    """Records "I am alive at this moment" on the current run."""
    runs = read_runs(path)
    if path is not None and runs:
        runs[-1]["last"] = now
        _write_runs(path, runs)


def end_run(path: Path | None, now: float, reason: str) -> None:
    """Records that the current run ended properly. Safe to call twice: the first reason stays."""
    runs = read_runs(path)
    if path is not None and runs and not runs[-1].get("end"):
        runs[-1]["last"] = now
        runs[-1]["end"] = now
        runs[-1]["reason"] = reason
        _write_runs(path, runs)


def describe_previous(previous: Previous | None, now: float) -> str:
    """The end of the run before this one, in plain words ('' at the very first start)."""
    if previous is None:
        return ""
    if previous.clean:
        if previous.reason == "stuck":
            return "The run before restarted itself because it had been cut off from Discord for too long."
        return "The run before was stopped properly (a restart, an update or a shutdown)."
    seen = f" It was last seen alive {ago(now - previous.last_seen)}." if previous.last_seen is not None else ""
    if previous.same_boot is False:
        return "The run before ended without closing: the whole computer had stopped (a power cut or a freeze) and was started again." + seen
    if previous.same_boot is True:
        return "The run before ended without closing, though the computer kept running (a crash, running out of memory, or the watchdog ended a frozen bot)." + seen
    return "The run before ended without closing (a power cut, a crash or being killed)." + seen


def recent_counts(runs: list[dict], now: float, window: float = 86400) -> tuple[int, int, int]:
    """(starts, unexpected stops, self-restarts) among the runs that started in the last `window` seconds.

    The newest run is the one running now, so what it ended with doesn't count yet; the one before it is judged by its end.
    """
    starts = unexpected = selfheals = 0
    for index, run in enumerate(runs):
        if now - run["start"] > window:
            continue
        starts += 1
        if index == len(runs) - 1:
            continue
        if run.get("reason") == "stuck":
            selfheals += 1
        elif not run.get("end"):
            unexpected += 1
    return starts, unexpected, selfheals


def watchdog_summary(limit: float | None, restart_minutes: int, supervised: bool, offline_for: float, runs: list[dict], now: float,
                     previous_text: str = "") -> str:
    """The "Staying online" field of /botstatus."""
    lines = []
    if limit:
        lines.append(f"✅ systemd restarts the bot if it freezes for {limit:.0f} s")
    elif supervised:
        lines.append("⚠️ Run by the service, but it isn't watching for a frozen bot (the service file is an old one: run ./install-pi.sh again)")
    else:
        lines.append("Not run by the Raspberry Pi service, so nothing restarts the bot if it stops or freezes")
    if restart_minutes and supervised:
        lines.append(f"Restarts itself after {restart_minutes} min without Discord" + (f" · **offline for {format_uptime(offline_for)} now**" if offline_for >= 60 else ""))
    elif restart_minutes:
        lines.append("The self-restart only works when the service runs the bot")
    else:
        lines.append("Self-restart after losing Discord: off")
    starts, unexpected, selfheals = recent_counts(runs, now)
    if starts:
        text = f"Last 24 h: **{starts}** start{'s' if starts != 1 else ''}"
        if unexpected:
            text += f" · ⚠️ **{unexpected}** ended without closing"
        if selfheals:
            text += f" · **{selfheals}** self-restart{'s' if selfheals != 1 else ''}"
        lines.append(text)
    if previous_text:
        lines.append(previous_text)
    return "\n".join(lines)
