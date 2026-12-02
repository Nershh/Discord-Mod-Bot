"""The scam and phishing guard's detection logic. Like the rest of AutoMod it holds no Discord objects, so it can be tested on its own.

It looks for three things:

* look-alike websites: addresses that copy Discord, Steam, Roblox or Epic Games (discorcl.com, discord-nitro.gift, steam-community.ru,
  discord.com.verify-me.xyz, an address written with letters from another alphabet);
* the wording of well-known scams (free Nitro, "your account will be banned", "I made a game, test it") together with a link;
* a hacked account: the same link or message appearing in several channels within a minute.

None of it needs a list of bad websites that goes out of date; what it checks is the *shape* of the address. Real sites that merely
mention a brand (a bot list, a Steam trading forum) are listed in SAFE_DOMAINS, and a server can add its own in the "Allowed websites" list.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlparse

# --------------------------------------------------------------------------- the brands that scammers copy


@dataclass(frozen=True)
class Brand:
    name: str
    official: tuple[str, ...]  # the real websites; their subdomains are real as well
    words: tuple[str, ...]  # names that are distinctive enough to count on their own (a copy of them on another site is suspicious)
    loose: tuple[str, ...] = ()  # short names that only count together with a word like "gift" or "free"


BRANDS = (
    Brand("Discord",
          ("discord.com", "discordapp.com", "discordapp.net", "discord.gg", "discord.gift", "discord.media", "discord.new",
           "discordstatus.com", "discord.dev", "discord.design"),
          ("discord", "discordapp")),
    Brand("Steam",
          ("steampowered.com", "steamcommunity.com", "steamstatic.com", "steamcontent.com", "steam-chat.com", "steamusercontent.com",
           "steamgames.com", "valvesoftware.com", "steam.tv", "steamserver.net"),
          ("steamcommunity", "steampowered"), ("steam",)),
    Brand("Roblox", ("roblox.com", "rbxcdn.com", "robloxlabs.com", "roblox.qq.com"), ("roblox",)),
    Brand("Epic Games", ("epicgames.com", "unrealengine.com", "fortnite.com"), ("epicgames",)),
)

# Real websites that have a brand's name in theirs. They are never reported.
SAFE_DOMAINS = (
    "discord.me", "discords.com", "discordbotlist.com", "discordservers.com", "discordlookup.com", "discord.bots.gg", "discord.js.org",
    "discordjs.guide", "discordpy.readthedocs.io", "discordstatus.com",
    "steamgifts.com", "steamtrades.com", "steamdb.info", "steamcharts.com", "steamrep.com", "steamid.io", "steamladder.com",
    "steamcardexchange.net",
)
ORDINARY_WORDS = frozenset({"discard", "discards"})  # real English words that are one letter away from "discord"

SCAM_WORDS = (
    "nitro", "gift", "gifts", "free", "promo", "airdrop", "giveaway", "claim", "reward", "verify", "verification", "login", "signin",
    "support", "security", "wallet", "trade", "offer", "skins", "bonus", "drop", "redeem", "partner", "moderator", "mod", "hype",
)

# Endings that count when an address is written without http:// in front (so that "discord.js" and "main.py" are not taken for websites).
BARE_ENDINGS = frozenset(
    "com net org io gg xyz tv info link ru cn tk ml ga cf gq top site online club shop live app dev gift click lol pw cc co me us uk de fr to ly icu "
    "vip fun store website space tech buzz cyou rest monster work bond sbs cfd one page ink ws in br tr ua pl nl it es ca au nz za jp kr id biz "
    "cloud digital world life pro today win download stream support".split())

_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac"}
_DIGITS = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b"})
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s", "ԁ": "d", "ɡ": "g",
    "ο": "o", "ν": "v", "ι": "i", "ӏ": "l", "ꞓ": "c", "ᴅ": "d", "ı": "i", "ⅼ": "l", "ɑ": "a", "ʀ": "r",
})


def split_host(host: str) -> tuple[str, str]:
    """('discord-nitro', 'com') for discord-nitro.com, ('shop', 'co.uk') for www.shop.co.uk."""
    labels = [label for label in host.lower().strip(".").split(".") if label]
    if len(labels) < 2:
        return (labels[0] if labels else ""), ""
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return labels[-3], ".".join(labels[-2:])
    return labels[-2], labels[-1]


def registrable(host: str) -> str:
    name, suffix = split_host(host)
    return f"{name}.{suffix}" if suffix else name


def under(host: str, domain: str) -> bool:
    domain = domain.lower().removeprefix("www.")
    return host == domain or host.endswith("." + domain)


def edit_distance(a: str, b: str) -> int:
    """How many single-letter changes turn a into b (a swap of two neighbours counts as one)."""
    a, b = a[:60], b[:60]
    if abs(len(a) - len(b)) > 3:
        return abs(len(a) - len(b))
    rows = [list(range(len(b) + 1))]
    for i in range(1, len(a) + 1):
        row = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            row[j] = min(rows[i - 1][j] + 1, row[j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                row[j] = min(row[j], rows[i - 2][j - 2] + 1)
        rows.append(row)
    return rows[-1][-1]


def _has_scam_word(text: str) -> bool:
    parts = [part for part in re.split(r"[^a-z]+", text) if part]
    return any(word in part for part in parts for word in SCAM_WORDS if len(word) > 3) or any(part in SCAM_WORDS for part in parts)


@dataclass(frozen=True)
class Finding:
    brand: str
    why: str
    host: str

    def reason(self) -> str:
        return f"Scam or phishing link: {self.host} copies {self.brand} ({self.why})"


def looks_like_address(text: str) -> bool:
    """True when something written without http:// ends like a real website address."""
    return text.rsplit(".", 1)[-1].lower() in BARE_ENDINGS


def check_host(host: str, allowed: Iterable[str] = ()) -> Finding | None:
    """Is this website address a copy of a well-known brand's? None for ordinary sites, the real ones and the ones the server allowed."""
    raw = host.lower().strip(".").removeprefix("www.")
    if not raw:
        return None
    if any(under(raw, domain) for domain in SAFE_DOMAINS) or any(under(raw, domain.lower()) for domain in allowed):
        return None
    foreign = any(ord(ch) > 127 for ch in raw) or "xn--" in raw
    folded = raw.translate(_CONFUSABLES) if foreign else raw
    if foreign and not folded.isascii():
        return None  # an ordinary address in another alphabet, not a copy of an English brand

    for brand in BRANDS:
        real = any(under(raw, domain) for domain in brand.official)
        if real and not foreign:
            return None
        # 1. The real address used as a decoy at the front: discord.com.verify-me.xyz, steamcommunity.com-id.ru
        for domain in brand.official:
            if (folded.startswith(domain + ".") or ("." + domain + ".") in folded or folded.startswith(domain + "-")) and not under(folded, domain):
                return Finding(brand.name, "the real address is only used as a decoy", host)
        # 2. The real address written with letters from another alphabet: dіscord.com
        if foreign and any(under(folded, domain) for domain in brand.official):
            return Finding(brand.name, "it is written with look-alike letters from another alphabet", host)

    name, suffix = split_host(folded)
    if not name:
        return None
    squashed = name.replace("-", "").replace("_", "")
    if squashed in ORDINARY_WORDS:
        return None
    mapped = squashed.translate(_DIGITS).replace("cl", "d").replace("rn", "m").replace("vv", "w")  # cl looks like d, rn like m, vv like w
    for brand in BRANDS:
        if any(under(folded, domain) for domain in brand.official):
            continue
        for word in brand.words:
            for candidate in dict.fromkeys((squashed, mapped)):
                if candidate == word:
                    why = "the same name on another website" if candidate == squashed else "letters that look alike used instead (like 0 for o)"
                    return Finding(brand.name, why, host)
                if word in candidate:
                    if _has_scam_word(candidate.replace(word, " ")) or _has_scam_word(" ".join(name.split("-")).replace(word, " ")):
                        return Finding(brand.name, "the name plus a word like gift or free", host)
                limit = 1 if len(word) < 9 else 2
                if len(word) >= 6 and edit_distance(candidate, word) <= limit:
                    return Finding(brand.name, "the name is spelled slightly wrong on purpose", host)
                # a slightly wrong spelling somewhere inside a longer name, with a word like gift or free
                if len(word) >= 6 and _has_scam_word(candidate):
                    for size in (len(word) - 1, len(word), len(word) + 1):
                        for start in range(0, len(candidate) - size + 1):
                            if edit_distance(candidate[start:start + size], word) <= 1:
                                return Finding(brand.name, "the name is spelled slightly wrong, with a word like gift or free", host)
        for word in brand.loose:
            for candidate in dict.fromkeys((squashed, mapped)):
                if word in candidate and candidate != word:
                    rest = candidate.replace(word, " ")
                    if _has_scam_word(rest) or _has_scam_word(" ".join(name.split("-")).replace(word, " ")):
                        return Finding(brand.name, "the name plus a word like gift or free", host)
    return None


# --------------------------------------------------------------------------- the wording of well-known scams

_FLAGS = re.IGNORECASE
PHRASES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((label, re.compile(pattern, _FLAGS)) for label, pattern in (
    ("free Nitro", r"\bfree\s+(?:discord\s+)?nitro\b"),
    ("Nitro giveaway", r"\bnitro\s+(?:giveaway|gift|airdrop|drop|promo|for\s+free)\b"),
    ("claim a gift", r"\b(?:claim|redeem)\s+(?:your|ur|the|a)?\s*(?:free\s+)?(?:nitro|gift|reward|prize|skins?|bonus|airdrop)\b"),
    ("gifted you Nitro", r"\b(?:gifted|gifting)\s+you\b.{0,30}\bnitro\b|\bsomeone\s+(?:has\s+)?gifted\s+you\b"),
    ("Steam gift", r"\b(?:free\s+steam\s+(?:gift|wallet|card|games?|keys?)|steam\s+(?:gift\s*card|wallet\s*code|gift))\b"),
    ("airdrop", r"\b(?:crypto\s+|nft\s+|token\s+)?airdrop\b"),
    ("a threat to the account", r"\byour\s+account\s+(?:will\s+be|has\s+been|is\s+going\s+to\s+be|was)\s+(?:suspended|banned|disabled|terminated|locked|deleted|reported)\b"),
    ("verify your account", r"\bverify\s+your\s+(?:account|identity|discord)\b"),
    ("skin giveaway", r"\b(?:i'?m|im|i\s+am)\s+leaving\s+(?:cs|csgo|cs2|counter)|\bgiv(?:ing|e)\s+away\s+(?:my\s+)?(?:cs2?|csgo|skins|inventory)\b"),
    ("\"test my game\"", r"\b(?:i\s+(?:just\s+|have\s+|recently\s+)?(?:made|created|developed|finished)\s+(?:a|my)\s+(?:new\s+)?game|(?:please\s+)?(?:test|try|play)\s+my\s+(?:new\s+)?game)\b"),
    ("easy money", r"\b(?:earn|make)\s+\$?\s?\d[\d,.]{2,}\s*(?:\$|usd|dollars|k)?\s*(?:a|per|every|/)\s*(?:day|week|hour)\b"),
    ("investing offer", r"\b(?:dm|message|text)\s+me\b.{0,40}\b(?:invest|crypto|bitcoin|trading|profit)"),
    ("connect a wallet", r"\b(?:connect|link|verify)\s+(?:your\s+)?wallet\b"),
    ("@everyone gift", r"@(?:everyone|here)\b.{0,80}\b(?:nitro|gift|giveaway|airdrop|free)\b"),
    ("a fake moderator or partner offer", r"\b(?:become|be)\s+(?:a\s+)?(?:discord\s+)?(?:moderator|partner)\b.{0,40}\b(?:apply|form|click)\b"),
))


def find_phrase(text: str) -> str | None:
    """The first scam wording found in the text (its short name), or None."""
    plain = " ".join(text.casefold().split())
    for label, pattern in PHRASES:
        if pattern.search(plain):
            return label
    return None


# --------------------------------------------------------------------------- a hacked account: the same thing in many channels

Key = tuple[int, int]  # (guild_id, user_id)


def fingerprint(content: str, hosts_and_paths: list[str]) -> str | None:
    """What counts as "the same message": the same link, or the same text of some length. None for short chatter."""
    if hosts_and_paths:
        return "link:" + hosts_and_paths[0]
    text = " ".join(content.casefold().split())
    return "text:" + text if len(text) >= 20 else None


def link_keys(content: str) -> list[str]:
    """host + path of every link in the text, in order (without the address after ? or #, which scammers change between copies)."""
    keys: list[str] = []
    for match in re.findall(r"https?://[^\s<>]+", content, flags=re.IGNORECASE):
        parsed = urlparse(match.rstrip(".,;:!?)]}'\""))
        if parsed.hostname:
            keys.append(parsed.hostname.lower().removeprefix("www.") + parsed.path.rstrip("/"))
    return keys


class CrossPostTracker:
    """Remembers where each person posted what in the last minute or so."""

    def __init__(self) -> None:
        self._events: dict[Key, deque[tuple[float, int, int, str]]] = {}

    def hit(self, key: Key, now: float, channel_id: int, message_id: int, print_: str, interval: float) -> tuple[int, list[tuple[int, int]]]:
        """Records a message. Returns how many different channels got the same thing in the window, and which messages those were."""
        events = self._events.setdefault(key, deque(maxlen=60))
        events.append((now, channel_id, message_id, print_))
        while events and now - events[0][0] > interval:
            events.popleft()
        same = [(channel, message) for _, channel, message, other in events if other == print_]
        channels = {channel for channel, _ in same}
        return len(channels), same

    def reset(self, key: Key) -> None:
        self._events.pop(key, None)

    def prune(self, now: float, max_age: float) -> None:
        for key in [k for k, events in self._events.items() if not events or now - events[-1][0] > max_age]:
            del self._events[key]
