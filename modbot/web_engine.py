"""The plain parts of the dashboard (the local website): passwords, log-in sessions, the lock-out after wrong passwords, safe HTML
and checking what a form sends. Nothing in here talks to Discord or to the network, so all of it is easy to test.

The rules this file keeps (the website controls the whole bot, so it is strict):

* the password comes from `.env` and is compared in constant time; without a good one the website does not start at all;
* a session is a long random number in a cookie (`HttpOnly`, `SameSite=Strict`) and expires; every form carries a second secret
  number (the "CSRF token") so another web page can't make the browser press a button here;
* five wrong passwords from one address lock that address out for ten minutes;
* every piece of text that came from Discord (server names, channel names, words) is escaped before it goes into a page.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import re
import secrets
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

# --------------------------------------------------------------------------- the settings

DEFAULT_PORT = 8080
MIN_PORT, MAX_PORT = 1024, 65535
MIN_PASSWORD = 8
WEAK_PASSWORDS = frozenset({
    "password", "password1", "12345678", "123456789", "1234567890", "qwertyui", "qwerty123", "changeme", "change-me",
    "letmein1", "iloveyou", "admin123", "yourpassword", "your-password", "choose-a-password", "choose a password",
})

SESSION_SECONDS = 12 * 3600  # a session ends this long after the password was typed
IDLE_SECONDS = 2 * 3600  # ...or when it has not been used for this long
MAX_SESSIONS = 20
LOGIN_TRIES = 5  # wrong passwords from one address ...
LOGIN_WINDOW = 600  # ...within this many seconds ...
LOGIN_LOCK = 600  # ...lock that address out for this long
COOKIE_NAME = "dashboard_session"


def clamp_port(value: int | None) -> int:
    if value is None:
        return DEFAULT_PORT
    return max(MIN_PORT, min(MAX_PORT, int(value)))


def password_problem(password: str) -> str | None:
    """Why this password may not protect the website (None when it is fine)."""
    if not password:
        return "WEB_PASSWORD is empty"
    if len(password) < MIN_PASSWORD:
        return f"WEB_PASSWORD is too short (use at least {MIN_PASSWORD} characters)"
    if password.strip().lower() in WEAK_PASSWORDS:
        return "WEB_PASSWORD is a well-known password: choose your own"
    if len(set(password)) < 3:
        return "WEB_PASSWORD is too simple: use more different characters"
    return None


def check_password(given: str, real: str) -> bool:
    """True when the typed password is the real one. Both are hashed first, so the time it takes says nothing about them."""
    if not real:
        return False
    a = hashlib.sha256(given.encode("utf-8", errors="replace")).digest()
    b = hashlib.sha256(real.encode("utf-8", errors="replace")).digest()
    return hmac.compare_digest(a, b)


# --------------------------------------------------------------------------- which names may reach the website

_LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")  # .ts.net: the names Tailscale gives to your own devices


def host_allowed(host_header: str | None) -> bool:
    """Only the ways people reach a computer at home are accepted in the "Host:" line of a request: an address like
    192.168.1.20, localhost, a short name (botpi) or botpi.local. A request that names some other website is refused: that is
    how a page on the internet could talk to a service in your house ("DNS rebinding")."""
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):  # an IPv6 address: [::1]:8080
        end = host.find("]")
        candidate = host[1:end] if end > 0 else ""
        try:
            ipaddress.ip_address(candidate)
            return True
        except ValueError:
            return False
    host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    host = host.rstrip(".")
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host == "localhost" or "." not in host:
        return bool(re.fullmatch(r"[a-z0-9_-]+", host))
    return host.endswith(_LOCAL_SUFFIXES) and bool(re.fullmatch(r"[a-z0-9._-]+", host))


# --------------------------------------------------------------------------- sessions


@dataclass
class Session:
    id: str
    csrf: str
    created: float
    last_seen: float
    flashes: list[tuple[str, str]] = field(default_factory=list)  # (kind, text): shown once on the next page

    def flash(self, kind: str, text: str) -> None:
        self.flashes.append((kind, text))
        del self.flashes[:-5]

    def take_flashes(self) -> list[tuple[str, str]]:
        taken, self.flashes = self.flashes, []
        return taken


class SessionStore:
    """The log-ins that are open right now (kept in memory: restarting the bot logs everybody out, which is what you want)."""

    def __init__(self, lifetime: float = SESSION_SECONDS, idle: float = IDLE_SECONDS, limit: int = MAX_SESSIONS) -> None:
        self.lifetime, self.idle, self.limit = lifetime, idle, limit
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    def create(self, now: float) -> Session:
        self.prune(now)
        session = Session(id=secrets.token_urlsafe(32), csrf=secrets.token_urlsafe(24), created=now, last_seen=now)
        self._sessions[session.id] = session
        while len(self._sessions) > self.limit:
            self._sessions.popitem(last=False)  # the oldest one makes room
        return session

    def get(self, session_id: str | None, now: float) -> Session | None:
        if not session_id:
            return None
        session = self._sessions.get(session_id)
        if session is None:
            return None
        if now - session.created > self.lifetime or now - session.last_seen > self.idle:
            self._sessions.pop(session_id, None)
            return None
        session.last_seen = now
        self._sessions.move_to_end(session_id)
        return session

    def drop(self, session_id: str | None) -> None:
        if session_id:
            self._sessions.pop(session_id, None)

    def prune(self, now: float) -> None:
        for key in [k for k, s in self._sessions.items() if now - s.created > self.lifetime or now - s.last_seen > self.idle]:
            self._sessions.pop(key, None)

    def __len__(self) -> int:
        return len(self._sessions)


def csrf_ok(session: Session | None, sent: str | None) -> bool:
    return bool(session and sent) and hmac.compare_digest(session.csrf.encode(), str(sent).encode("utf-8", errors="replace"))


class LoginLimiter:
    """Locks an address out after too many wrong passwords."""

    def __init__(self, tries: int = LOGIN_TRIES, window: float = LOGIN_WINDOW, lock: float = LOGIN_LOCK) -> None:
        self.tries, self.window, self.lock = tries, window, lock
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def blocked_for(self, address: str, now: float) -> float:
        """Seconds this address still has to wait (0 when it may try)."""
        until = self._locked_until.get(address, 0.0)
        if until <= now:
            self._locked_until.pop(address, None)
            return 0.0
        return until - now

    def failed(self, address: str, now: float) -> None:
        tries = self._failures[address]
        tries.append(now)
        while tries and now - tries[0] > self.window:
            tries.popleft()
        if len(tries) >= self.tries:
            self._locked_until[address] = now + self.lock
            tries.clear()
        if len(self._failures) > 500:  # a long-running website must not grow without limit
            for key in [k for k, v in self._failures.items() if not v or now - v[-1] > self.window]:
                self._failures.pop(key, None)

    def succeeded(self, address: str) -> None:
        self._failures.pop(address, None)
        self._locked_until.pop(address, None)


# --------------------------------------------------------------------------- safe HTML


class Markup(str):
    """Text that already is HTML and must not be escaped again. Everything else is escaped."""

    __slots__ = ()


def esc(value: Any) -> str:
    if isinstance(value, Markup):
        return str(value)
    return html.escape("" if value is None else str(value), quote=True)


def join(items: Iterable[Any], sep: str = "") -> Markup:
    return Markup(sep.join(esc(item) for item in items))


_VOID = {"input", "br", "hr", "meta", "link", "img"}
_ATTR_NAME = re.compile(r"[a-zA-Z_:][-a-zA-Z0-9_:.]*")


def _attr_name(name: str) -> str:
    name = {"cls": "class", "for_": "for", "type_": "type"}.get(name, name).replace("_", "-")
    if not _ATTR_NAME.fullmatch(name):
        raise ValueError(f"bad attribute name {name!r}")
    return name


def tag(element: str, /, *content: Any, **attrs: Any) -> Markup:
    """`tag("a", "text", href="/x", cls="big")` -> <a href="/x" class="big">text</a>. Text is escaped; a Markup passes through.
    A list or tuple among the content is flattened. An attribute that is None or False is left out; True is written bare."""
    parts = [element]
    for key, value in attrs.items():
        if value is None or value is False:
            continue
        key = _attr_name(key)
        parts.append(key if value is True else f'{key}="{esc(value)}"')
    opening = "<" + " ".join(parts) + ">"
    if element in _VOID:
        return Markup(opening)
    inner = "".join(esc(item) if not isinstance(item, (list, tuple)) else str(join(item)) for item in content)
    return Markup(f"{opening}{inner}</{element}>")


_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")


def md_inline(text: str) -> Markup:
    """The bot's status texts are written for Discord (`**bold**`, `code`, new lines). This turns them into safe HTML."""
    safe = html.escape(text or "", quote=True)
    safe = _CODE.sub(lambda m: f"<code>{m.group(1)}</code>", safe)
    safe = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", safe)
    return Markup(safe.replace("\n", "<br>"))


def initials(name: str) -> str:
    words = re.findall(r"[^\W_]+", name or "", flags=re.UNICODE)
    return ("".join(word[0] for word in words[:2]) or "?").upper()


# --------------------------------------------------------------------------- reading a form


class FormError(ValueError):
    """A value in a form was not acceptable. The message is shown to the person (it says which field and why)."""


def form_bool(form: Mapping[str, str], name: str) -> bool:
    """A tick box: it is only sent when it is ticked."""
    return str(form.get(name, "")).strip().lower() in {"on", "1", "true", "yes"}


def form_int(form: Mapping[str, str], name: str, low: int, high: int, label: str) -> int:
    text = str(form.get(name, "")).strip()
    try:
        value = int(text)
    except ValueError:
        raise FormError(f"{label}: type a whole number.") from None
    if not low <= value <= high:
        raise FormError(f"{label}: use a number from {low} to {high}.")
    return value


def form_float(form: Mapping[str, str], name: str, low: float, high: float, label: str) -> float:
    text = str(form.get(name, "")).strip().replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        raise FormError(f"{label}: type a number.") from None
    if value != value or not low <= value <= high:
        raise FormError(f"{label}: use a number from {low:g} to {high:g}.")
    return value


def form_choice(form: Mapping[str, str], name: str, allowed: Sequence[str], label: str) -> str:
    value = str(form.get(name, "")).strip()
    if value not in allowed:
        raise FormError(f"{label}: pick one of the choices.")
    return value


def form_id(form: Mapping[str, str], name: str, allowed: Iterable[int], label: str) -> int | None:
    """A channel or a role picked from a list. Empty (or 0) means "none"; anything that is not in `allowed` is refused."""
    text = str(form.get(name, "")).strip()
    if text in ("", "0"):
        return None
    if not text.isdigit() or int(text) not in set(allowed):
        raise FormError(f"{label}: that choice isn't available on this server any more. Reload the page and pick again.")
    return int(text)


def form_text(form: Mapping[str, str], name: str, max_len: int, label: str) -> str:
    text = str(form.get(name, "")).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > max_len:
        raise FormError(f"{label}: at most {max_len} characters (this is {len(text)}).")
    return text


def form_lines(form: Mapping[str, str], name: str, max_items: int, max_len: int, label: str) -> list[str]:
    """One item per line, with empty lines and repeats dropped."""
    seen: set[str] = set()
    items: list[str] = []
    for raw in str(form.get(name, "")).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        item = raw.strip()
        if not item or item.casefold() in seen:
            continue
        if len(item) > max_len:
            raise FormError(f"{label}: “{item[:20]}…” is longer than {max_len} characters.")
        seen.add(item.casefold())
        items.append(item)
    if len(items) > max_items:
        raise FormError(f"{label}: at most {max_items} items (there are {len(items)}).")
    return items


def form_multi_ids(form: Mapping[str, str], name: str, allowed: Iterable[int], label: str, max_items: int = 100) -> list[int]:
    """Several channels or roles: the ids are sent as one comma-separated field (or one field per tick box, joined by the page)."""
    ok = set(allowed)
    ids: list[int] = []
    for part in re.split(r"[,\s]+", str(form.get(name, "")).strip()):
        if not part:
            continue
        if not part.isdigit() or int(part) not in ok:
            raise FormError(f"{label}: one of the choices isn't available on this server any more. Reload the page and pick again.")
        if int(part) not in ids:
            ids.append(int(part))
    if len(ids) > max_items:
        raise FormError(f"{label}: too many choices.")
    return ids
