"""Translation rules with no Discord and no network code in them (so they are easy to test).

* the languages members can pick, and how a Discord language setting maps to one
* pulling the text out of what the two translation services answer
* splitting long text, and finding a message from a link
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

# code -> (English name, name in that language). The codes are the ones both services understand.
LANGUAGES: dict[str, tuple[str, str]] = {
    "en": ("English", "English"),
    "es": ("Spanish", "Español"),
    "fr": ("French", "Français"),
    "de": ("German", "Deutsch"),
    "it": ("Italian", "Italiano"),
    "pt": ("Portuguese", "Português"),
    "nl": ("Dutch", "Nederlands"),
    "sv": ("Swedish", "Svenska"),
    "no": ("Norwegian", "Norsk"),
    "da": ("Danish", "Dansk"),
    "fi": ("Finnish", "Suomi"),
    "is": ("Icelandic", "Íslenska"),
    "pl": ("Polish", "Polski"),
    "cs": ("Czech", "Čeština"),
    "sk": ("Slovak", "Slovenčina"),
    "hu": ("Hungarian", "Magyar"),
    "ro": ("Romanian", "Română"),
    "bg": ("Bulgarian", "Български"),
    "hr": ("Croatian", "Hrvatski"),
    "sr": ("Serbian", "Српски"),
    "sl": ("Slovenian", "Slovenščina"),
    "el": ("Greek", "Ελληνικά"),
    "tr": ("Turkish", "Türkçe"),
    "ru": ("Russian", "Русский"),
    "uk": ("Ukrainian", "Українська"),
    "be": ("Belarusian", "Беларуская"),
    "lt": ("Lithuanian", "Lietuvių"),
    "lv": ("Latvian", "Latviešu"),
    "et": ("Estonian", "Eesti"),
    "ca": ("Catalan", "Català"),
    "eu": ("Basque", "Euskara"),
    "gl": ("Galician", "Galego"),
    "ga": ("Irish", "Gaeilge"),
    "cy": ("Welsh", "Cymraeg"),
    "mt": ("Maltese", "Malti"),
    "sq": ("Albanian", "Shqip"),
    "af": ("Afrikaans", "Afrikaans"),
    "la": ("Latin", "Latina"),
    "eo": ("Esperanto", "Esperanto"),
    "ar": ("Arabic", "العربية"),
    "he": ("Hebrew", "עברית"),
    "fa": ("Persian", "فارسی"),
    "ur": ("Urdu", "اردو"),
    "hi": ("Hindi", "हिन्दी"),
    "bn": ("Bengali", "বাংলা"),
    "ta": ("Tamil", "தமிழ்"),
    "te": ("Telugu", "తెలుగు"),
    "mr": ("Marathi", "मराठी"),
    "gu": ("Gujarati", "ગુજરાતી"),
    "pa": ("Punjabi", "ਪੰਜਾਬੀ"),
    "ne": ("Nepali", "नेपाली"),
    "th": ("Thai", "ไทย"),
    "vi": ("Vietnamese", "Tiếng Việt"),
    "id": ("Indonesian", "Bahasa Indonesia"),
    "ms": ("Malay", "Bahasa Melayu"),
    "tl": ("Filipino", "Filipino"),
    "zh-CN": ("Chinese (Simplified)", "简体中文"),
    "zh-TW": ("Chinese (Traditional)", "繁體中文"),
    "ja": ("Japanese", "日本語"),
    "ko": ("Korean", "한국어"),
    "mn": ("Mongolian", "Монгол"),
    "kk": ("Kazakh", "Қазақ"),
    "az": ("Azerbaijani", "Azərbaycan"),
    "hy": ("Armenian", "Հայերեն"),
    "ka": ("Georgian", "ქართული"),
    "sw": ("Swahili", "Kiswahili"),
    "am": ("Amharic", "አማርኛ"),
    "so": ("Somali", "Soomaali"),
    "yo": ("Yoruba", "Yorùbá"),
    "zu": ("Zulu", "isiZulu"),
    "xh": ("Xhosa", "isiXhosa"),
}

# Other ways people write a language.
ALIASES = {
    "chinese": "zh-CN", "mandarin": "zh-CN", "simplified chinese": "zh-CN", "traditional chinese": "zh-TW",
    "cantonese": "zh-TW", "tagalog": "tl", "pilipino": "tl", "farsi": "fa", "brazilian": "pt", "brazilian portuguese": "pt",
    "pt-br": "pt", "pt-pt": "pt", "iw": "he", "nb": "no", "nn": "no", "norwegian bokmal": "no", "zh": "zh-CN",
    "zh-hans": "zh-CN", "zh-hant": "zh-TW", "fil": "tl", "jp": "ja", "kr": "ko", "cz": "cs", "gr": "el", "ua": "uk",
    "english (us)": "en", "english (uk)": "en", "american": "en", "castilian": "es", "flemish": "nl",
}

# Discord's language setting for a member -> a language here.
LOCALES = {
    "id": "id", "da": "da", "de": "de", "en-GB": "en", "en-US": "en", "es-ES": "es", "es-419": "es", "fr": "fr",
    "hr": "hr", "it": "it", "lt": "lt", "hu": "hu", "nl": "nl", "no": "no", "pl": "pl", "pt-BR": "pt", "ro": "ro",
    "fi": "fi", "sv-SE": "sv", "vi": "vi", "tr": "tr", "cs": "cs", "el": "el", "bg": "bg", "ru": "ru", "uk": "uk",
    "hi": "hi", "th": "th", "zh-CN": "zh-CN", "ja": "ja", "zh-TW": "zh-TW", "ko": "ko",
}
DEFAULT_LANGUAGE = "en"

CHUNK = 700  # characters per request (the free services refuse long ones, and the text travels in the web address)
MAX_CHUNKS = 6  # about 4000 characters in all: the longest message Discord allows
FALLBACK_BYTES = 450  # the backup service takes at most 500 bytes per request


class TranslateError(Exception):
    """A translation service answered with something unusable."""


def _fold(text: str) -> str:
    """Lower-case and without accents, so 'Español', 'espanol' and 'ESPAÑOL' all match."""
    text = unicodedata.normalize("NFKD", text.strip().casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


_BY_NAME: dict[str, str] = {}
for _code, (_english, _native) in LANGUAGES.items():
    _BY_NAME[_fold(_code)] = _code
    _BY_NAME[_fold(_english)] = _code
    _BY_NAME[_fold(_native)] = _code
for _alias, _code in ALIASES.items():
    if _code in LANGUAGES:
        _BY_NAME[_fold(_alias)] = _code


def resolve_language(text: str | None) -> str | None:
    """The code for what a member typed ('French', 'français', 'fr', 'pt-BR'), or None when it isn't one we know."""
    if not text or not text.strip():
        return None
    return _BY_NAME.get(_fold(text))


def language_name(code: str) -> str:
    english, native = LANGUAGES.get(code, (code, code))
    return english if english == native else f"{english} ({native})"


def from_locale(locale: object) -> str:
    """The language for a member's Discord setting (English when it isn't one we know)."""
    value = str(getattr(locale, "value", locale) or "")
    return LOCALES.get(value) or LOCALES.get(value.split("-")[0]) or DEFAULT_LANGUAGE


def suggest(typed: str | None, limit: int = 25) -> list[tuple[str, str]]:
    """[(label shown, code)] for the languages that start with, or contain, what is typed (all of them when nothing is)."""
    needle = _fold(typed or "")
    starts: list[tuple[str, str]] = []
    contains: list[tuple[str, str]] = []
    for code, (english, native) in LANGUAGES.items():
        label = language_name(code)[:100]
        haystack = (_fold(english), _fold(native), _fold(code))
        if not needle or any(h.startswith(needle) for h in haystack):
            starts.append((label, code))
        elif any(needle in h for h in haystack):
            contains.append((label, code))
    return (starts + contains)[:limit]


# --------------------------------------------------------------------------- text


def _fits(text: str, limit: int, max_bytes: int | None) -> bool:
    return len(text) <= limit and (max_bytes is None or len(text.encode("utf-8")) <= max_bytes)


def split_text(text: str, limit: int = CHUNK, max_bytes: int | None = None) -> list[str]:
    """Pieces of at most `limit` characters (and `max_bytes` bytes when given), cut at a line, a sentence or a space
    where possible. Nothing is lost: the pieces put back together are the text (with the outer spaces trimmed),
    and a piece that is only spaces is dropped."""
    text = text.strip()
    pieces: list[str] = []
    while not _fits(text, limit, max_bytes):
        size = min(limit, len(text))
        while size > 1 and not _fits(text[:size], limit, max_bytes):
            size -= 1
        window = text[:size]
        cut = window.rfind("\n")
        if cut < size // 3:
            cut = max((m.end() for m in re.finditer(r"[.!?。！？]\s", window)), default=-1)
        if cut < size // 3:
            cut = window.rfind(" ")
        if cut < max(size // 3, 1):
            cut = size
        pieces.append(text[:cut])
        text = text[cut:]
    pieces.append(text)
    return [piece for piece in pieces if piece.strip()]


def is_translatable(text: str | None) -> bool:
    """Is there anything to translate? (Links, mentions and emoji alone are not.)"""
    if not text:
        return False
    stripped = re.sub(r"https?://\S+|<[@#:a][^>]*>|<t:\d+(?::[a-zA-Z])?>", " ", text)
    return any(ch.isalpha() for ch in stripped)


# --------------------------------------------------------------------------- what the services answer


@dataclass(frozen=True, slots=True)
class Translation:
    text: str
    detected: str | None = None  # the language it was written in, as a code, when the service said


def parse_gtx(payload: Any) -> Translation:
    """Google's web endpoint answers [[[translated, original, …], …], null, detected_language, …]."""
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise TranslateError("unexpected answer")
    try:
        text = "".join(str(part[0]) for part in payload[0] if isinstance(part, list) and part and part[0])
    except (TypeError, IndexError) as error:
        raise TranslateError("unexpected answer") from error
    detected = payload[2] if len(payload) > 2 and isinstance(payload[2], str) else None
    if not text.strip():
        raise TranslateError("empty answer")
    return Translation(text, _code_from(detected))


def parse_mymemory(payload: Any) -> Translation:
    """MyMemory answers {"responseData": {"translatedText": …}, "responseStatus": 200, "matches": […]}."""
    try:
        status = int(payload.get("responseStatus", 200))
        data = payload["responseData"]
        text = html.unescape(str(data["translatedText"] or ""))
    except (AttributeError, TypeError, KeyError, ValueError) as error:
        raise TranslateError("unexpected answer") from error
    if status != 200:
        raise TranslateError(f"service said {status}")
    if not text.strip() or text.upper().startswith(("MYMEMORY WARNING", "PLEASE SELECT TWO DISTINCT LANGUAGES", "INVALID")):
        raise TranslateError("no translation")
    detected = None
    matches = payload.get("matches") or []
    if matches and isinstance(matches[0], dict) and isinstance(matches[0].get("source"), str):
        detected = _code_from(matches[0]["source"])
    detected = _code_from(data.get("detectedLanguage")) or detected if isinstance(data, dict) else detected
    return Translation(text, detected)


def _code_from(value: object) -> str | None:
    """'it-IT' -> 'it', 'zh-CN' stays; None when it isn't a language we list."""
    if not isinstance(value, str) or not value or value.lower() == "und":
        return None
    direct = resolve_language(value)
    if direct:
        return direct
    return resolve_language(value.split("-")[0].split("_")[0])


# --------------------------------------------------------------------------- finding a message

_MESSAGE_LINK = re.compile(
    r"^<?https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(\d{1,22}|@me)/(\d{1,22})/(\d{1,22})/?>?$"
)
_ID = re.compile(r"^\d{15,22}$")


@dataclass(frozen=True, slots=True)
class MessageRef:
    guild_id: int | None  # None when only an ID was given; 0 for a link to a private conversation
    channel_id: int | None
    message_id: int


def parse_message_ref(text: str | None) -> MessageRef | None:
    """A message link (or just a message ID) as numbers; None when it is neither."""
    cleaned = (text or "").strip()
    link = _MESSAGE_LINK.match(cleaned)
    if link:
        guild = 0 if link.group(1) == "@me" else int(link.group(1))
        return MessageRef(guild, int(link.group(2)), int(link.group(3)))
    if _ID.match(cleaned):
        return MessageRef(None, None, int(cleaned))
    return None
