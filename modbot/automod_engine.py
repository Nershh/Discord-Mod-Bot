"""AutoMod's detection logic. Deliberately free of any Discord objects so it can be unit tested:
the cog turns a message into a `MessageInfo`, asks the engine for a verdict, then applies it."""

from __future__ import annotations

import copy
import re
import unicodedata
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from . import scam_engine

VALID_ACTIONS = ("delete", "warn", "timeout")

RULE_LABELS = {
    "invites": "Discord invites",
    "scam": "Scams and phishing",
    "links": "Links",
    "badwords": "Blocked words",
    "mentions": "Mass mentions",
    "spam": "Message spam",
    "duplicates": "Repeated messages",
    "caps": "Excessive caps",
    "emojis": "Emoji spam",
    "zalgo": "Zalgo / glitch text",
}

# For each rule that has a numeric "limit": (label, min, max). The limit is the maximum allowed.
LIMIT_BOUNDS = {
    "mentions": ("mentions per message", 1, 50),
    "spam": ("messages per interval", 2, 30),
    "duplicates": ("identical messages per interval", 1, 20),
    "caps": ("percent capitals", 10, 100),
    "emojis": ("emojis per message", 1, 50),
    "zalgo": ("stacked combining marks", 1, 20),
    "scam": ("channels the same message may go to", 1, 10),
}
INTERVAL_BOUNDS = {"spam": (2, 60), "duplicates": (5, 600), "scam": (10, 600)}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "timeout_minutes": 10,
    "ignored_channels": [],
    "ignored_roles": [],
    "allowed_domains": [],
    "banned_words": [],
    "rules": {
        "invites": {"enabled": True, "action": "delete"},
        "scam": {"enabled": True, "action": "timeout", "limit": 2, "interval": 60},
        "links": {"enabled": False, "action": "delete"},
        "badwords": {"enabled": True, "action": "delete"},
        "mentions": {"enabled": True, "action": "timeout", "limit": 5},
        "spam": {"enabled": True, "action": "timeout", "limit": 5, "interval": 5},
        "duplicates": {"enabled": True, "action": "delete", "limit": 3, "interval": 30},
        "caps": {"enabled": False, "action": "delete", "limit": 70, "min_length": 12},
        "emojis": {"enabled": False, "action": "delete", "limit": 10},
        "zalgo": {"enabled": True, "action": "delete", "limit": 4},
    },
}


def merge_config(stored: dict[str, Any] | None) -> dict[str, Any]:
    """Overlay a saved config on the defaults so newly added options always have a value."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    if not stored:
        return config
    for key, value in stored.items():
        if key == "rules" and isinstance(value, dict):
            for rule, options in value.items():
                if rule in config["rules"] and isinstance(options, dict):
                    config["rules"][rule].update(options)
        elif key in config and key != "rules":
            config[key] = value
    return config


# --------------------------------------------------------------------------- text helpers

INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord(?:app)?\.com/invite|discord\.gg|discord\.me|dsc\.gg|invite\.gg)/[\w-]+",
    re.IGNORECASE,
)
_BARE_TLDS = "com|net|org|io|gg|xyz|tv|info|link|ru|cn|tk|ml|ga|cf|gq|top|site|online|club|shop|live|app|dev"
URL_RE = re.compile(
    rf"(?:https?://|www\.)[^\s<>]+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{_BARE_TLDS})\b(?:/[^\s<>]*)?",
    re.IGNORECASE,
)
CUSTOM_EMOJI_RE = re.compile(r"<a?:\w+:\d+>")
UNICODE_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\U0001F900-\U0001F9FF]")

_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})


def normalize(text: str) -> str:
    """Fold fancy unicode, drop invisible characters and combining marks, lowercase."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cf", "Mn", "Me"})
    return text.casefold()


def find_invites(text: str) -> list[str]:
    return INVITE_RE.findall(text)


def extract_domains(text: str) -> list[str]:
    domains: list[str] = []
    for match in URL_RE.findall(text):
        url = match.rstrip(".,;:!?)]}'\"")
        if not url.lower().startswith(("http://", "https://")):
            url = "http://" + url
        host = urlparse(url).hostname
        if host:
            domains.append(host.lower().removeprefix("www."))
    return domains


def domain_allowed(host: str, allowed: list[str]) -> bool:
    for domain in allowed:
        domain = domain.lower().removeprefix("www.")
        if host == domain or host.endswith("." + domain):
            return True
    return False


@lru_cache(maxsize=256)
def _compile_words(words: tuple[str, ...]) -> tuple[tuple[str, re.Pattern[str]], ...]:
    """Entries match whole words by default. A leading/trailing `*` relaxes that side of the match,
    so `*word*` matches anywhere inside text and `word*` matches any word starting with it."""
    compiled = []
    for entry in words:
        entry = entry.strip()
        core = normalize(entry.strip("*"))
        if not core:
            continue
        left = "" if entry.startswith("*") else r"(?<!\w)"
        right = "" if entry.endswith("*") else r"(?!\w)"
        compiled.append((entry, re.compile(f"{left}{re.escape(core)}{right}")))
    return tuple(compiled)


def find_banned_word(text: str, words: list[str]) -> str | None:
    if not words:
        return None
    plain = normalize(text)
    variants = (plain, plain.translate(_LEET))  # second pass catches things like "b4dw0rd"
    for entry, pattern in _compile_words(tuple(words)):
        if any(pattern.search(variant) for variant in variants):
            return entry
    return None


def caps_percent(text: str, min_length: int) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < min_length:
        return 0.0
    return 100.0 * sum(1 for ch in letters if ch.isupper()) / len(letters)


def count_emojis(text: str) -> int:
    return len(CUSTOM_EMOJI_RE.findall(text)) + len(UNICODE_EMOJI_RE.findall(text))


def max_combining_run(text: str) -> int:
    """Longest run of stacked combining marks — the signature of zalgo text. Variation selectors
    (used by normal emoji) are ignored."""
    longest = run = 0
    for ch in text:
        if unicodedata.category(ch) in {"Mn", "Me"} and not 0xFE00 <= ord(ch) <= 0xFE0F:
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return longest


# --------------------------------------------------------------------------- trackers

Key = tuple[int, int]  # (guild_id, user_id)


class SlidingWindow:
    """Counts events per key inside a moving time window."""

    def __init__(self) -> None:
        self._events: dict[Key, deque[float]] = {}

    def hit(self, key: Key, now: float, interval: float) -> int:
        events = self._events.setdefault(key, deque())
        events.append(now)
        while events and now - events[0] > interval:
            events.popleft()
        return len(events)

    def reset(self, key: Key) -> None:
        self._events.pop(key, None)

    def prune(self, now: float, max_age: float) -> None:
        for key in [k for k, events in self._events.items() if not events or now - events[-1] > max_age]:
            del self._events[key]


class DuplicateTracker:
    """Counts how many times the latest message's exact text was sent inside a moving window."""

    def __init__(self) -> None:
        self._events: dict[Key, deque[tuple[float, str]]] = {}

    def hit(self, key: Key, content: str, now: float, interval: float) -> int:
        events = self._events.setdefault(key, deque())
        events.append((now, " ".join(content.split()).casefold()))
        while events and now - events[0][0] > interval:
            events.popleft()
        latest = events[-1][1]
        return sum(1 for _, text in events if text == latest)

    def reset(self, key: Key) -> None:
        self._events.pop(key, None)

    def prune(self, now: float, max_age: float) -> None:
        for key in [k for k, events in self._events.items() if not events or now - events[-1][0] > max_age]:
            del self._events[key]


# --------------------------------------------------------------------------- engine


@dataclass(slots=True)
class MessageInfo:
    guild_id: int
    user_id: int
    content: str
    mention_count: int
    timestamp: float
    channel_id: int = 0
    message_id: int = 0


@dataclass(slots=True)
class Violation:
    rule: str
    reason: str  # for the mod-log / audit trail
    notice: str  # shown to the user in channel
    also_delete: tuple[tuple[int, int], ...] = ()  # (channel id, message id) of other copies to remove as well (a hacked account's spread)


class AutoModEngine:
    def __init__(self) -> None:
        self.spam = SlidingWindow()
        self.dupes = DuplicateTracker()
        self.crossposts = scam_engine.CrossPostTracker()

    def reset(self, guild_id: int, user_id: int) -> None:
        self.spam.reset((guild_id, user_id))
        self.dupes.reset((guild_id, user_id))
        self.crossposts.reset((guild_id, user_id))

    def prune(self, now: float, max_age: float = 600) -> None:
        self.spam.prune(now, max_age)
        self.dupes.prune(now, max_age)
        self.crossposts.prune(now, max_age)

    def _scam(self, msg: MessageInfo, config: dict[str, Any], options: dict[str, Any], *, track: bool) -> Violation | None:
        """The scam and phishing checks (see scam_engine.py). Only ever looks at the text; staff are already out of the way."""
        content = msg.content
        allowed = config["allowed_domains"]
        domains = [d for d in extract_domains(content)]
        for domain in domains:
            found = scam_engine.check_host(domain, allowed)
            if found:
                return Violation("scam", found.reason(), "that looks like a scam or phishing link, so it was removed. "
                                 "If your account was hacked, change your password.")
        # A broader look for addresses without http:// in front, such as "discord-nitro.gift"
        for match in re.findall(r"\b[\w-]+(?:\.[\w-]+)*\.[a-z]{2,24}\b", content, flags=re.IGNORECASE):
            host = match.lower()
            if host not in domains and scam_engine.looks_like_address(host):
                found = scam_engine.check_host(host, allowed)
                if found:
                    return Violation("scam", found.reason(), "that looks like a scam or phishing link, so it was removed. "
                                     "If your account was hacked, change your password.")
        outside = [d for d in domains if not domain_allowed(d, allowed) and not any(scam_engine.under(d, o) for b in scam_engine.BRANDS for o in b.official)]
        if outside:
            phrase = scam_engine.find_phrase(content)
            if phrase:
                return Violation("scam", f"Scam wording ({phrase}) with a link ({outside[0]})", "that looks like a scam message, so it was removed.")
        if track and msg.message_id:
            every = scam_engine.link_keys(content)
            keys = [k for k in every if not domain_allowed(k.split("/")[0], allowed)
                    and not any(scam_engine.under(k.split("/")[0], o) for b in scam_engine.BRANDS for o in b.official)]
            print_ = None if (every and not keys) else scam_engine.fingerprint(content, keys)  # a link to a real or allowed site is not a spread
            if print_:
                channels, same = self.crossposts.hit((msg.guild_id, msg.user_id), msg.timestamp, msg.channel_id, msg.message_id, print_,
                                                     options.get("interval", 60))
                if channels > options.get("limit", 2):
                    others = tuple(item for item in same if item[1] != msg.message_id)[:10]
                    return Violation("scam", f"The same message in {channels} channels within {options.get('interval', 60)}s (a hacked account?)",
                                     "posting the same thing in many channels looks like a hacked account, so the copies were removed. "
                                     "If this is your account, change your password.", also_delete=others)
        return None

    def evaluate(self, msg: MessageInfo, config: dict[str, Any], *, track: bool = True) -> Violation | None:
        """Return the first rule the message breaks, or None. `track=False` skips the rate-based
        rules (used for edits, which shouldn't count as new messages)."""
        rules = config["rules"]
        content = msg.content
        key = (msg.guild_id, msg.user_id)

        spam_count = dupe_count = 0
        if track:
            spam_count = self.spam.hit(key, msg.timestamp, rules["spam"]["interval"])
            if content.strip():
                dupe_count = self.dupes.hit(key, content, msg.timestamp, rules["duplicates"]["interval"])

        if rules["invites"]["enabled"] and find_invites(content):
            return Violation("invites", "Posted a Discord invite", "invite links aren't allowed here.")

        scam = rules.get("scam")
        if scam and scam.get("enabled"):
            found = self._scam(msg, config, scam, track=track)
            if found is not None:
                return found

        if rules["links"]["enabled"]:
            blocked = [d for d in extract_domains(content) if not domain_allowed(d, config["allowed_domains"])]
            if blocked:
                return Violation("links", f"Posted a link ({blocked[0]})", "links aren't allowed here.")

        if rules["badwords"]["enabled"]:
            hit = find_banned_word(content, config["banned_words"])
            if hit:
                return Violation("badwords", f"Used a blocked word ({hit})", "please watch your language.")

        mentions = rules["mentions"]
        if mentions["enabled"] and msg.mention_count > mentions["limit"]:
            return Violation(
                "mentions", f"Mass mentions ({msg.mention_count} in one message)", "please don't mass-mention."
            )

        spam = rules["spam"]
        if spam["enabled"] and spam_count > spam["limit"]:
            return Violation(
                "spam",
                f"Spam ({spam_count} messages in {spam['interval']}s)",
                "slow down — you're sending messages too fast.",
            )

        dupes = rules["duplicates"]
        if dupes["enabled"] and dupe_count > dupes["limit"]:
            return Violation(
                "duplicates",
                f"Repeated the same message {dupe_count} times",
                "please don't repeat the same message.",
            )

        caps = rules["caps"]
        if caps["enabled"] and caps_percent(content, caps["min_length"]) > caps["limit"]:
            return Violation("caps", "Excessive capital letters", "please ease up on the caps.")

        emojis = rules["emojis"]
        if emojis["enabled"]:
            total = count_emojis(content)
            if total > emojis["limit"]:
                return Violation("emojis", f"Emoji spam ({total} emojis)", "that's a lot of emojis — tone it down.")

        zalgo = rules["zalgo"]
        if zalgo["enabled"] and max_combining_run(content) > zalgo["limit"]:
            return Violation("zalgo", "Zalgo / glitch text", "please don't use glitch text.")

        return None
