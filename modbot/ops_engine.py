"""Pure helpers for keeping the bot healthy: what to show in /botstatus, and the rules for backups and the heartbeat ping.

Nothing in here talks to Discord. Everything that reads the computer (temperature, memory, disk) takes the place to
read it from as an argument, so the tests can feed it fake files, and anything that isn't there (on Windows, say, or on a
computer that isn't a Raspberry Pi) simply comes back as None instead of failing.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from urllib.parse import urlsplit

# --------------------------------------------------------------------------- numbers as text


def format_uptime(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} d {hours} h {minutes} min"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min" if minutes else f"{seconds} s"


def human_bytes(size: float) -> str:
    size = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"  # pragma: no cover


def bar(fraction: float, width: int = 10) -> str:
    done = max(0, min(width, round(width * fraction)))
    return "▰" * done + "▱" * (width - done)


def ago(seconds: float) -> str:
    """'5 min ago', '3 h ago' ..."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


# --------------------------------------------------------------------------- reading the computer

THERMAL_FILE = "/sys/class/thermal/thermal_zone0/temp"
MEMINFO_FILE = "/proc/meminfo"
SELF_STATUS_FILE = "/proc/self/status"
MODEL_FILE = "/proc/device-tree/model"

# A Raspberry Pi 5 slows itself down from about 80 °C, so these are warnings well before that.
TEMP_WARM = 60.0
TEMP_HOT = 75.0


def cpu_temperature(path: str = THERMAL_FILE) -> float | None:
    """The processor's temperature in °C, or None where the computer doesn't say."""
    try:
        with open(path, encoding="ascii") as handle:
            value = int(handle.read().strip())
    except (OSError, ValueError):
        return None
    degrees = value / 1000 if value > 200 else float(value)  # the file holds thousandths of a degree
    return degrees if -40 < degrees < 150 else None


def temperature_mark(degrees: float) -> str:
    return "🟢" if degrees < TEMP_WARM else "🟡" if degrees < TEMP_HOT else "🔴"


def _kilobytes(text: str, key: str) -> int | None:
    match = re.search(rf"^{re.escape(key)}:\s+(\d+)\s*kB", text, re.MULTILINE)
    return int(match.group(1)) * 1024 if match else None


def system_memory(path: str = MEMINFO_FILE) -> tuple[int, int] | None:
    """(in use, total) in bytes for the whole computer, or None. 'In use' leaves out what the system can give back."""
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    total, available = _kilobytes(text, "MemTotal"), _kilobytes(text, "MemAvailable")
    if not total or available is None:
        return None
    return max(0, total - available), total


def process_memory(path: str = SELF_STATUS_FILE) -> int | None:
    """How much memory the bot itself holds right now, in bytes."""
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            return _kilobytes(handle.read(), "VmRSS")
    except OSError:
        return None


def disk_space(path: str) -> tuple[int, int] | None:
    """(free, total) in bytes for the disk the path is on."""
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return usage.free, usage.total


def load_average() -> tuple[float, float, float] | None:
    try:
        return os.getloadavg()
    except (AttributeError, OSError):  # Windows has none
        return None


def computer_model(path: str = MODEL_FILE) -> str | None:
    """'Raspberry Pi 5 Model B Rev 1.0' and the like (None elsewhere)."""
    try:
        with open(path, "rb") as handle:
            text = handle.read().replace(b"\x00", b"").decode("ascii", errors="replace").strip()
    except OSError:
        return None
    return text[:80] or None


# The bits `vcgencmd get_throttled` reports. The first four are happening now; the others happened since power-on.
THROTTLE_NOW = {0: "the power supply is too weak (under-voltage)", 1: "the speed is capped", 2: "the processor is slowed down",
                3: "the processor is at its temperature limit"}
THROTTLE_BEFORE = {16: "the power supply was too weak at some point", 17: "the speed was capped at some point",
                   18: "the processor was slowed down at some point", 19: "the processor hit its temperature limit at some point"}


def parse_throttled(text: str) -> tuple[list[str], list[str]] | None:
    """(problems right now, problems since the last restart) from the output of `vcgencmd get_throttled`."""
    match = re.search(r"throttled\s*=\s*(0x[0-9a-fA-F]+)", text or "")
    if not match:
        return None
    value = int(match.group(1), 16)
    now = [words for bit, words in THROTTLE_NOW.items() if value >> bit & 1]
    before = [words for bit, words in THROTTLE_BEFORE.items() if value >> bit & 1]
    return now, before


def power_state() -> tuple[list[str], list[str]] | None:
    """Asks the Raspberry Pi about power and heat trouble. None when this isn't a Pi or the tool isn't installed."""
    tool = shutil.which("vcgencmd")
    if not tool:
        return None
    try:
        done = subprocess.run([tool, "get_throttled"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_throttled(done.stdout) if done.returncode == 0 else None


# --------------------------------------------------------------------------- backups

BACKUP_PREFIX = "modbot-"
BACKUP_SUFFIX = ".db"
_BACKUP_NAME = re.compile(r"^modbot-(\d{4})-(\d{2})-(\d{2})_(\d{2})(\d{2})(\d{2})?\.db$")
DEFAULT_KEEP = 7
MIN_KEEP, MAX_KEEP = 1, 60
DEFAULT_HOUR = 4
MIN_FREE_FACTOR = 2.0  # free disk space needed, as a multiple of the database's size


def backup_name(when: datetime) -> str:
    """'modbot-2026-11-08_040000.db': sorts by time when sorted by name."""
    return f"{BACKUP_PREFIX}{when:%Y-%m-%d_%H%M%S}{BACKUP_SUFFIX}"


def parse_backup_name(name: str) -> datetime | None:
    """When a backup file was made, from its name (None for any file that isn't one of ours)."""
    match = _BACKUP_NAME.match(name or "")
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part or 0) for part in match.groups())
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def own_backups(names: list[str]) -> list[str]:
    """Only the files that are really backups made by the bot, oldest first. Nothing else is ever touched."""
    return sorted(name for name in names if parse_backup_name(name) is not None)


def old_backups(names: list[str], keep: int) -> list[str]:
    """The backups to delete so that only the newest `keep` remain."""
    keep = clamp_keep(keep)
    mine = own_backups(names)
    return mine[: max(0, len(mine) - keep)]


def clamp_keep(value: int | None) -> int:
    if value is None:
        return DEFAULT_KEEP
    return max(MIN_KEEP, min(MAX_KEEP, int(value)))


def clamp_hour(value: int | None) -> int:
    if value is None:
        return DEFAULT_HOUR
    return max(0, min(23, int(value)))


def backup_due(now: datetime, hour: int, newest: datetime | None) -> bool:
    """Is it time for the nightly backup? Yes when the hour has come today and the newest backup is older than that
    (so a computer that was off at 04:00 catches up when it is switched on). With no backup at all, now."""
    if newest is None:
        return True
    todays = now.replace(hour=clamp_hour(hour), minute=0, second=0, microsecond=0)
    if now < todays:
        todays -= timedelta(days=1)
    return newest < todays


def enough_space(free: int, database_size: int) -> bool:
    return free >= max(database_size, 1) * MIN_FREE_FACTOR + 5 * 1024 * 1024


# --------------------------------------------------------------------------- the heartbeat ping

MIN_HEARTBEAT, MAX_HEARTBEAT, DEFAULT_HEARTBEAT = 60, 3600, 300


def clamp_heartbeat(value: int | None) -> int:
    if value is None:
        return DEFAULT_HEARTBEAT
    return max(MIN_HEARTBEAT, min(MAX_HEARTBEAT, int(value)))


def heartbeat_problem(url: str) -> str | None:
    """Why this address can't be used for the ping (None when it can)."""
    if not url:
        return "no address is set"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "the address isn't valid"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "the address must start with http:// or https://"
    return None


def heartbeat_label(url: str) -> str:
    """The address without its path and query: those usually hold the secret part of a ping link, so never log or show them."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "(invalid address)"
    return parts.hostname or "(invalid address)"
