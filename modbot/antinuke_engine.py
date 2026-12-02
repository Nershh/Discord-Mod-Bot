"""Pure logic for anti-nuke (no Discord objects, so it can be unit tested).

Anti-nuke watches how fast one person does destructive things (deleting channels or roles, mass bans…).
Doing a few in a short time is normal; doing a lot is what a hijacked account or a rogue admin does.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Collection, Iterable, Mapping

CONFIG_KEY = "antinuke"
INCIDENT_KEY = "antinuke_incident"

# kind -> (singular, plural) wording for alerts
PHRASES: dict[str, tuple[str, str]] = {
    "channel_delete": ("channel deleted", "channels deleted"),
    "channel_create": ("channel created", "channels created"),
    "role_delete": ("role deleted", "roles deleted"),
    "role_create": ("role created", "roles created"),
    "ban": ("member banned", "members banned"),
    "kick": ("member kicked", "members kicked"),
    "webhook_create": ("webhook created", "webhooks created"),
    "bot_add": ("bot added", "bots added"),
    "everyone_escalation": (
        "dangerous permission given to @everyone",
        "dangerous permissions given to @everyone",
    ),
}

# How many of each action, inside the window, counts as an attack. Kept modest on purpose: raise a limit
# with /antinuke limit if your own moderators legitimately do a lot of one thing.
DEFAULT_LIMITS: dict[str, int] = {
    "channel_delete": 4,
    "role_delete": 4,
    "channel_create": 8,
    "role_create": 8,
    "ban": 6,
    "kick": 6,
    "webhook_create": 5,
    "bot_add": 2,
}
PUNISHMENTS = ("alert", "strip", "kick", "ban")
DEFAULT_WINDOW = 60
MIN_WINDOW, MAX_WINDOW = 10, 600
MIN_LIMIT, MAX_LIMIT = 1, 100

# Handing these to @everyone is never a good idea.
DANGEROUS_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "kick_members",
    "ban_members",
    "manage_webhooks",
    "mention_everyone",
)

# Settings of this bot that point at channels/roles (rewritten when deleted ones are rebuilt).
REMAP_KEYS = ("setup", "tickets", "verification", "reports", "voice", "membercount", "mute", "gate")
REMAP_SETTING_FIELDS = ("modlog_channel_id", "log_channel_id", "welcome_channel_id", "autorole_id")

INCIDENT_KINDS = ("channel_delete", "role_delete")  # the only things that can be rebuilt afterwards

# What the person or bot MADE during the attack is undone afterwards: the channels, roles and webhooks they created
# (and the integrations a bot left behind). `cleanup` says whom that applies to.
CREATED_KINDS = ("channel_create", "role_create", "webhook_create")
CLEAN_MODES = {
    "all": "delete what they created (people and bots)",
    "bots": "delete what a rogue bot created (not what a person created)",
    "off": "never delete anything",
}
DEFAULT_CLEAN_MODE = "all"
BOT_LOOKBACK_SECONDS = 24 * 3600  # a rogue bot's leftovers are found in the audit log this far back
MAX_CLEAN_PER_KIND = 50  # a safety stop: never delete more than this many channels / roles / webhooks in one clean-up


# --------------------------------------------------------------------------- settings


def default_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "punishment": "strip",
        "window": DEFAULT_WINDOW,
        "limits": dict(DEFAULT_LIMITS),
        "trusted": [],
        "cleanup": DEFAULT_CLEAN_MODE,
    }


def merge_config(stored: Mapping[str, Any] | None) -> dict[str, Any]:
    """The stored settings on top of the defaults. Anything missing or invalid falls back to the default."""
    stored = stored or {}
    config = default_config()
    config["enabled"] = bool(stored.get("enabled", False))
    if stored.get("punishment") in PUNISHMENTS:
        config["punishment"] = stored["punishment"]
    window = stored.get("window")
    if isinstance(window, int) and not isinstance(window, bool):
        config["window"] = min(max(window, MIN_WINDOW), MAX_WINDOW)
    limits = stored.get("limits")
    if isinstance(limits, Mapping):
        for kind, value in limits.items():
            if kind in DEFAULT_LIMITS and isinstance(value, int) and not isinstance(value, bool):
                config["limits"][kind] = min(max(value, MIN_LIMIT), MAX_LIMIT)
    if isinstance(stored.get("cleanup"), str) and stored["cleanup"] in CLEAN_MODES:
        config["cleanup"] = stored["cleanup"]
    trusted = stored.get("trusted")
    if isinstance(trusted, list):
        config["trusted"] = [user_id for user_id in trusted if isinstance(user_id, int) and not isinstance(user_id, bool)]
    return config


# --------------------------------------------------------------------------- counting


class BurstTracker:
    """Counts events per (server, person, kind) inside a sliding window of time."""

    def __init__(self) -> None:
        self._events: dict[tuple[int, int, str], deque[tuple[float, int | None]]] = {}

    @staticmethod
    def _trim(queue: deque[tuple[float, int | None]], now: float, window: float) -> None:
        while queue and now - queue[0][0] > window:
            queue.popleft()

    def add(
        self, guild_id: int, user_id: int, kind: str, now: float, window: float, target_id: int | None = None
    ) -> int:
        """Record one event and return how many of this kind the person did inside the window (this one included)."""
        queue = self._events.setdefault((guild_id, user_id, kind), deque())
        queue.append((now, target_id))
        self._trim(queue, now, window)
        return len(queue)

    def counts(self, guild_id: int, user_id: int, now: float, window: float) -> dict[str, int]:
        """How many of each kind the person did inside the window."""
        result: dict[str, int] = {}
        for (guild, user, kind), queue in self._events.items():
            if guild == guild_id and user == user_id:
                self._trim(queue, now, window)
                if queue:
                    result[kind] = len(queue)
        return result

    def targets(self, guild_id: int, user_id: int, kind: str, now: float, window: float) -> list[int]:
        """IDs of what the person acted on (the channels deleted…), oldest first, without repeats."""
        queue = self._events.get((guild_id, user_id, kind))
        if not queue:
            return []
        self._trim(queue, now, window)
        seen: list[int] = []
        for _, target in queue:
            if target is not None and target not in seen:
                seen.append(target)
        return seen

    def clear(self, guild_id: int, user_id: int) -> None:
        for key in [key for key in self._events if key[0] == guild_id and key[1] == user_id]:
            del self._events[key]

    def purge(self, now: float, window: float) -> None:
        """Forget people who have been quiet for a whole window (keeps memory small)."""
        for key in list(self._events):
            queue = self._events[key]
            self._trim(queue, now, window)
            if not queue:
                del self._events[key]


class Cooldowns:
    """Remembers who was just dealt with, so the same burst doesn't trigger twice."""

    def __init__(self) -> None:
        self._until: dict[tuple[int, int], float] = {}

    def mark(self, guild_id: int, user_id: int, until: float) -> None:
        self._until[(guild_id, user_id)] = until

    def active(self, guild_id: int, user_id: int, now: float) -> bool:
        until = self._until.get((guild_id, user_id))
        if until is None:
            return False
        if until <= now:
            del self._until[(guild_id, user_id)]
            return False
        return True


def reached(count: int, limit: int) -> bool:
    return count >= limit


# --------------------------------------------------------------------------- wording


def describe_counts(counts: Mapping[str, int], window: int) -> str:
    """'4 channels deleted, 1 role deleted within 1 min'."""
    parts = []
    for kind, number in counts.items():
        if number and kind in PHRASES:
            singular, plural = PHRASES[kind]
            parts.append(f"{number} {singular if number == 1 else plural}")
    span = f"{window // 60} min" if window % 60 == 0 else f"{window}s"
    return ", ".join(parts) + f" within {span}"


def dangerous_added(before: Collection[str], after: Collection[str]) -> list[str]:
    """Dangerous permissions that are in `after` but were not in `before`."""
    return [name for name in DANGEROUS_PERMISSIONS if name in after and name not in before]


# --------------------------------------------------------------------------- rebuilding what was deleted


def channel_restore_order(snapshots: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Categories first (channels need them), then the rest in their old order."""
    return sorted(
        snapshots,
        key=lambda snap: (0 if snap.get("type") == "category" else 1, snap.get("position") or 0, snap.get("id") or 0),
    )


def role_restore_order(snapshots: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Highest role first: Discord puts every new role at the bottom, so this ends with the old order."""
    return sorted(snapshots, key=lambda snap: (-(snap.get("position") or 0), snap.get("id") or 0))


def remap_ids(value: Any, mapping: Mapping[int, int]) -> Any:
    """Replace old channel/role IDs with new ones anywhere inside stored settings (also IDs used as dict keys)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [remap_ids(item, mapping) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if isinstance(key, str) and key.isdigit() and int(key) in mapping:
                key = str(mapping[int(key)])
            result[key] = remap_ids(item, mapping)
        return result
    return value


# --------------------------------------------------------------------------- cleaning up what an attacker made


def should_clean(mode: str, is_bot: bool) -> bool:
    """Does the clean-up setting cover this person (or bot)? An unknown setting counts as the default."""
    if mode not in CLEAN_MODES:
        mode = DEFAULT_CLEAN_MODE
    return mode == "all" or (mode == "bots" and is_bot)


def lookback_seconds(is_bot: bool, window: int) -> int:
    """How far back to look for what they made. A person is only held to the burst itself (the time window the limits
    are counted over); a rogue bot is not a colleague, so everything it made in the last day goes."""
    return BOT_LOOKBACK_SECONDS if is_bot else window


def unique_ids(*groups: Iterable[int | None]) -> list[int]:
    """All the IDs, first appearance first, without repeats and without gaps."""
    seen: list[int] = []
    for group in groups:
        for item in group:
            if item is not None and item not in seen:
                seen.append(item)
    return seen


def describe_cleanup(counts: Mapping[str, int]) -> str:
    """'2 channels, 1 role and 3 webhooks' (nothing for zeros)."""
    names = {"channels": ("channel", "channels"), "roles": ("role", "roles"), "webhooks": ("webhook", "webhooks"), "integrations": ("integration", "integrations")}
    parts = [f"{number} {names[kind][0] if number == 1 else names[kind][1]}" for kind, number in counts.items() if number and kind in names]
    if len(parts) > 1:
        return ", ".join(parts[:-1]) + " and " + parts[-1]
    return parts[0] if parts else ""
