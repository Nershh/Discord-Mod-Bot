"""The music bot's rules, with no Discord and no network code in them (so they are easy to test).

* what a request is: a song name, a link we can play, a Spotify link (read from its public page, no key needed),
  or a link from a service that can't be played
* the queue (add, play next, shuffle, loop, remove, jump)
* vote-to-skip, saved playlists and the "stay in the voice channel" rules (v12)
* plain-words text for the queue and for errors
"""

from __future__ import annotations

import html
import ipaddress
import json
import random
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Collection, Iterable
from urllib.parse import urlparse

MUSIC_KEY = "music"

MAX_QUEUE = 100  # songs waiting at once
MAX_IMPORT = 50  # songs taken from one playlist or album link
MAX_SECONDS = 4 * 3600  # anything longer than this isn't a song
MAX_QUERY = 300
DEFAULT_VOLUME = 50  # percent
MIN_VOLUME, MAX_VOLUME = 1, 100
VOLUME_STEP = 10
PER_PAGE = 10

# Subcommands of /music for everybody (they only work in the music channel); the admin ones work anywhere.
PLAYBACK_COMMANDS = (
    "play", "playnext", "pause", "resume", "skip", "stop", "queue", "nowplaying", "volume",
    "shuffle", "loop", "remove", "move", "clear", "jump", "playlist",
)
ADMIN_COMMANDS = ("setup", "off", "check", "test", "options")

LOOP_MODES = ("off", "track", "queue")
LOOP_LABELS = {"off": "Loop off", "track": "Repeating this song", "queue": "Repeating the whole queue"}


class MusicError(Exception):
    """Something to tell the member in plain words (it is shown as it is)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


# --------------------------------------------------------------------------- what was asked for

# Services whose songs can't be played (their audio is protected), with the name to show.
UNSUPPORTED_HOSTS = {
    "music.apple.com": "Apple Music",
    "itunes.apple.com": "Apple Music",
    "deezer.com": "Deezer",
    "link.deezer.com": "Deezer",
    "tidal.com": "Tidal",
    "listen.tidal.com": "Tidal",
    "music.amazon.com": "Amazon Music",
    "pandora.com": "Pandora",
}
# YouTube is on unless MUSIC_YOUTUBE=false is put in the .env file (the music cog passes that on when the bot starts).
# Playing YouTube through a bot is against YouTube's rules, so the owner can switch it off with that one line; when it is off,
# nothing from YouTube is searched, queued or played.
YOUTUBE = True
YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "youtubekids.com", "googlevideo.com")
NO_YOUTUBE = (
    "I don't play anything from YouTube on this server. "
    "Send the song's name, or a SoundCloud or Spotify link instead."
)


def set_youtube(enabled: bool) -> None:
    global YOUTUBE
    YOUTUBE = bool(enabled)


# --------------------------------------------------------------------------- how to re-run the installer here


def on_windows() -> bool:
    return sys.platform == "win32"


def rerun_launcher() -> str:
    """The file that installs or updates the music parts: start-bot.bat on Windows, install-pi.sh on Linux / Raspberry Pi."""
    return "start-bot.bat" if on_windows() else "./install-pi.sh"


def rerun_sentence() -> str:
    """One sentence that says how to install what is missing (it begins with a capital letter)."""
    if on_windows():
        return "Close the bot window and run start-bot.bat again"
    return "Run ./install-pi.sh again in the bot's folder (it restarts the bot when it is done)"


def link_kinds() -> str:
    """The sites to suggest when a link can't be played."""
    return "a YouTube, SoundCloud or Spotify link" if YOUTUBE else "a SoundCloud or Spotify link"
SPOTIFY_HOSTS = {"open.spotify.com", "play.spotify.com"}
SPOTIFY_SHORT_HOSTS = {"spotify.link", "spotify.app.link"}

_URL = re.compile(r"^https?://\S+$", re.IGNORECASE)
_SPOTIFY_PATH = re.compile(
    r"^/(?:intl-[a-z]{2}(?:-[a-z]{2,4})?/)?(?:embed/)?(track|album|playlist|artist|show|episode)/([A-Za-z0-9]{10,40})"
)
_SPOTIFY_URI = re.compile(r"^spotify:(track|album|playlist|artist|show|episode):([A-Za-z0-9]{10,40})$")


@dataclass(frozen=True, slots=True)
class Query:
    """What a member asked for.

    kind: "empty" · "search" (a name) · "url" (a link yt-dlp can try) · "spotify" (a song, album or playlist)
          "spotify_short" (a spotify.link, to be opened first) · "unsupported" (value says why)
    """

    kind: str
    value: str = ""
    spotify_type: str = ""  # "track", "album" or "playlist"
    spotify_id: str = ""


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_youtube_url(url: str) -> bool:
    host = _host(url)
    return any(host == known or host.endswith("." + known) for known in YOUTUBE_HOSTS)


def classify(text: str | None) -> Query:
    cleaned = (text or "").strip()
    if cleaned.startswith("<") and cleaned.endswith(">"):  # people paste links as <https://…> to hide the preview
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return Query("empty")

    uri = _SPOTIFY_URI.match(cleaned)
    if uri:
        return _spotify(uri.group(1), uri.group(2))

    if _URL.match(cleaned):
        host = _host(cleaned)
        if host in SPOTIFY_HOSTS:
            path = _SPOTIFY_PATH.match(urlparse(cleaned).path)
            if path is None:
                return Query("unsupported", "That Spotify link isn't a song, album or playlist.")
            return _spotify(path.group(1), path.group(2))
        if host in SPOTIFY_SHORT_HOSTS:
            return Query("spotify_short", cleaned)
        if not YOUTUBE and is_youtube_url(cleaned):
            return Query("unsupported", NO_YOUTUBE)
        for known, name in UNSUPPORTED_HOSTS.items():
            if host == known or host.endswith("." + known):
                return Query(
                    "unsupported",
                    f"I can't play {name} links (their music is protected). "
                    f"Send the song's name, or {link_kinds()} instead.",
                )
        if not _public_host(host):
            return Query("unsupported", "I can only play links from public websites.")
        return Query("url", cleaned)

    return Query("search", cleaned[:MAX_QUERY])


_PRIVATE_SUFFIXES = (".local", ".localdomain", ".internal", ".lan", ".home", ".corp", ".intranet", ".localhost")


def _public_host(host: str) -> bool:
    """False for addresses that point inside somebody's own network (the bot runs on a home computer, and a pasted link
    must not make it look at the router or other devices)."""
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    if re.fullmatch(r"[0-9a-fx.]+", host) or "." not in host:
        return False  # odd spellings of an IP address, or a bare name like "router"
    return not (host == "localhost" or host.endswith(_PRIVATE_SUFFIXES))


def _spotify(kind: str, item_id: str) -> Query:
    if kind not in ("track", "album", "playlist"):
        return Query("unsupported", "I can play Spotify songs, albums and playlists, but not artists or podcasts.")
    return Query("spotify", f"https://open.spotify.com/{kind}/{item_id}", spotify_type=kind, spotify_id=item_id)


# --------------------------------------------------------------------------- reading Spotify's public pages

_META_TAG = re.compile(r"<meta\s[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([a-zA-Z_:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_NEXT_DATA = re.compile(r"""<script[^>]*id=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""", re.DOTALL | re.IGNORECASE)
_TITLE_TAG = re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)


def _meta(page: str, name: str) -> str | None:
    for tag in _META_TAG.findall(page):
        attrs = {key.lower(): (a or b) for key, a, b in _ATTR.findall(tag)}
        if attrs.get("property", attrs.get("name", "")).lower() == name and "content" in attrs:
            return html.unescape(attrs["content"]).strip() or None
    return None


_GENERIC_WORDS = {"spotify", "web", "player", "log", "in", "login", "sign", "up", "music", "for", "everyone"}


def _generic_spotify_title(title: str) -> bool:
    """Is this the title of Spotify's empty shell page ("Spotify - Web Player") rather than of a song? Searching for it would
    play a random video."""
    words = re.findall(r"[a-z]+", _plain(title))
    return bool(words) and set(words) <= _GENERIC_WORDS and ("spotify" in words or "player" in words)


def parse_spotify_duration(page: str) -> int | None:
    """The length of a Spotify song in seconds, when its page says (it helps to pick the right video)."""
    value = _meta(page, "music:duration")
    try:
        seconds = int(float(value)) if value else 0
    except ValueError:
        return None
    return seconds if 10 <= seconds <= MAX_SECONDS else None


def parse_spotify_track(page: str) -> tuple[str, str] | None:
    """(title, artist) from a Spotify song page, or None when the page doesn't say."""
    title = _meta(page, "og:title")
    tag = _TITLE_TAG.search(page)
    heading = html.unescape(tag.group(1)).strip() if tag else ""
    if title and _generic_spotify_title(title):
        title = None
    if not title and heading:
        title = re.split(r"\s+-\s+(?:song|single|album)\b", heading, maxsplit=1)[0].strip() or None
    if not title or _generic_spotify_title(title):
        return None
    artist = _meta(page, "music:musician_description")
    if not artist:
        by = re.search(r"\bby\s+(.+?)\s*\|\s*Spotify", heading)
        if by:
            artist = by.group(1).strip()
    if not artist:
        description = _meta(page, "og:description") or ""
        first = description.split("·")[0].strip()
        if first and first.lower() != title.lower():
            artist = first
    return title, artist or ""


# --------------------------------------------------------------------------- picking the right video for a Spotify song

# Versions of a song that are almost never what somebody who pasted a Spotify link wants (unless the Spotify title says so too).
_OTHER_VERSIONS = frozenset({
    "cover", "karaoke", "remix", "sped", "slowed", "reverb", "nightcore", "instrumental", "8d", "tribute", "parody", "live",
    "reaction", "tutorial", "lesson", "mashup", "boosted", "acoustic",
})
_BRACKETS = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_FEAT = re.compile(r"\b(?:feat|ft|featuring|with)\b.*", re.IGNORECASE)
_VERSION_TAIL = re.compile(r"\s[-–—]\s*(?:\d{4}\s+)?(?:remaster|single|radio|mono|stereo|version|deluxe|bonus)\w*.*$", re.IGNORECASE)
MIN_TITLE_MATCH = 0.6  # at least this share of the song's words must be in the video's title for it to count as "the song"


def _plain(text: str) -> str:
    """Lower case without accents, so "Beyoncé" and "beyonce" are the same word."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(char for char in decomposed if not unicodedata.combining(char)).lower()


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", _plain(text)))


def _core_title(title: str) -> str:
    """The song's own name: without "(feat. …)", "(Remastered)" and the like."""
    return _FEAT.sub("", _VERSION_TAIL.sub("", _BRACKETS.sub(" ", title))).strip() or title


def _first_artist(artist: str) -> str:
    return re.split(r"\s*(?:,|&|\bfeat\b|\bft\b|\bx\b|\bwith\b)\s*", artist or "", maxsplit=1, flags=re.IGNORECASE)[0].strip()


def match_scores(entry: dict[str, Any], title: str, artist: str, seconds: int | None = None) -> tuple[float, float]:
    """(how much of the song's name the video's title has, a total score) for one search result."""
    video_title = _words(str(entry.get("title") or ""))
    channel_text = str(entry.get("channel") or entry.get("uploader") or "")
    channel = _words(channel_text)
    wanted = _words(_core_title(title))
    name_share = len(wanted & video_title) / len(wanted) if wanted else 1.0
    artist_words = _words(_first_artist(artist))
    artist_share = len(artist_words & (video_title | channel)) / len(artist_words) if artist_words else 0.5
    score = name_share + 0.6 * artist_share
    score -= 0.5 * min(2, len((video_title & _OTHER_VERSIONS) - _words(title)))
    if _plain(channel_text).rstrip().endswith("- topic"):  # YouTube's automatic channel for the studio version
        score += 0.25
    if "official" in video_title:
        score += 0.05
    length = entry.get("duration")
    if seconds and isinstance(length, (int, float)):
        gap = abs(length - seconds)
        score += 0.5 if gap <= 3 else 0.25 if gap <= 8 else 0.0 if gap <= 20 else -0.5 if gap <= 60 else -1.0
    return name_share, score


def pick_match(entries: list[dict[str, Any]], title: str, artist: str, seconds: int | None = None) -> dict[str, Any] | None:
    """The search result that really is this song (None when none of them looks like it: the caller then takes the first).

    Searching "artist - song" puts all sorts of videos first (covers, sped-up copies, live versions, a different song with
    the same words), so each result is scored on the song's name, the artist, unwanted versions and the length.
    """
    best, best_score = None, float("-inf")
    for entry in entries:
        name_share, score = match_scores(entry, title, artist, seconds)
        if name_share >= MIN_TITLE_MATCH and score > best_score:  # on a tie the earlier (YouTube's own ranking) stays
            best, best_score = entry, score
    return best


def parse_spotify_list(page: str, limit: int = MAX_IMPORT) -> tuple[str, list[tuple[str, str]]]:
    """(name, [(title, artist), …]) from a Spotify playlist or album page. The list is empty when nothing was found."""
    name = _meta(page, "og:title") or ""
    songs: list[tuple[str, str]] = []
    found = _NEXT_DATA.search(page)
    if found:
        try:
            data = json.loads(found.group(1))
        except ValueError:
            data = None
        if not name:
            for entry in _walk(data):
                if isinstance(entry.get("name"), str) and ("trackList" in entry or entry.get("type") in ("playlist", "album")):
                    name = html.unescape(entry["name"]).strip()
                    break
        seen: set[str] = set()
        for entry in _walk(data):
            title, artist = entry.get("title"), entry.get("subtitle")
            if not isinstance(title, str) or not isinstance(artist, str) or not title.strip():
                continue
            uri = entry.get("uri")
            if isinstance(uri, str) and not uri.startswith("spotify:track:"):
                continue
            key = uri if isinstance(uri, str) else f"{title}\u0000{artist}"
            if key in seen:
                continue
            seen.add(key)
            songs.append((html.unescape(title).strip(), html.unescape(artist).replace("\xa0", " ").strip()))
            if len(songs) >= limit:
                break
    return name or "Spotify playlist", songs


def _walk(node: Any) -> Iterable[dict]:
    """Every dict inside a parsed JSON document, in the order they appear."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


# --------------------------------------------------------------------------- songs and the queue


@dataclass(slots=True)
class Track:
    """One song. `url` is empty for a song that still has to be looked up (Spotify lists are looked up one by one)."""

    title: str
    url: str = ""
    artist: str = ""
    query: str = ""  # what to search for when `url` is empty
    duration: int | None = None
    thumbnail: str = ""
    requester_id: int = 0
    requester_name: str = ""
    headers: dict[str, str] = field(default_factory=dict)  # what the site wants sent along when the audio is fetched (set when it is looked up)

    @property
    def lazy(self) -> bool:
        return not self.url

    @property
    def search_text(self) -> str:
        return self.query or " - ".join(part for part in (self.artist, self.title) if part)

    def label(self) -> str:
        """'Artist – Title', or just the title."""
        return f"{self.artist} – {self.title}" if self.artist else self.title

    def link(self, limit: int = 80) -> str:
        """The name as a link to the song (plain text when there is no page for it yet)."""
        text = _clean(self.label(), limit)
        return f"[{text}]({self.url})" if self.url.startswith("http") else text


def _clean(text: str, limit: int) -> str:
    text = re.sub(r"[\[\]\r\n]+", " ", text).strip()
    text = text.replace("*", "∗").replace("_", "‗").replace("`", "'").replace("|", "∣")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class Queue:
    """What is playing, and what is waiting. Positions people see start at 1."""

    def __init__(self) -> None:
        self.current: Track | None = None
        self.pending: list[Track] = []
        self.loop = "off"

    def __len__(self) -> int:
        return len(self.pending)

    @property
    def room(self) -> int:
        return max(0, MAX_QUEUE - len(self.pending))

    def add(self, tracks: Iterable[Track], *, front: bool = False) -> int:
        """Add songs (as many as fit). Returns how many were added."""
        wanted = list(tracks)[: self.room]
        if front:
            self.pending[0:0] = wanted
        else:
            self.pending.extend(wanted)
        return len(wanted)

    def advance(self, *, skip: bool = False) -> Track | None:
        """Make the next song current and return it (None when everything has been played).

        Repeating one song replays it, except when somebody skips it. Repeating the queue puts finished songs
        at the back.
        """
        if self.current is not None:
            if self.loop == "track" and not skip:
                return self.current
            if self.loop == "queue" and len(self.pending) < MAX_QUEUE:
                self.pending.append(self.current)
        self.current = self.pending.pop(0) if self.pending else None
        return self.current

    def shuffle(self, rng: random.Random | None = None) -> None:
        (rng or random).shuffle(self.pending)

    def _index(self, position: int) -> int:
        if not 1 <= position <= len(self.pending):
            where = "The queue is empty." if not self.pending else f"Pick a number from 1 to {len(self.pending)}."
            raise MusicError(f"There's no song {position} in the queue. {where}")
        return position - 1

    def remove(self, position: int) -> Track:
        return self.pending.pop(self._index(position))

    def jump(self, position: int) -> Track:
        """Make a waiting song the next one to play."""
        track = self.pending.pop(self._index(position))
        self.pending.insert(0, track)
        return track

    def move(self, position: int, to: int) -> Track:
        track = self.pending.pop(self._index(position))
        target = min(max(to, 1), len(self.pending) + 1) - 1
        self.pending.insert(target, track)
        return track

    def clear(self) -> int:
        count = len(self.pending)
        self.pending.clear()
        return count

    def total_seconds(self) -> int:
        return sum(t.duration or 0 for t in self.pending)


# --------------------------------------------------------------------------- how it reads


def format_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "?:??"
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def progress_bar(position: float, duration: int | None, width: int = 16) -> str:
    if not duration or duration <= 0:
        return "▬" * width
    spot = min(width - 1, max(0, int(width * position / duration)))
    return "▬" * spot + "🔘" + "▬" * (width - spot - 1)


def page_count(queue: Queue, per_page: int = PER_PAGE) -> int:
    return max(1, -(-len(queue.pending) // per_page))


def format_queue(queue: Queue, page: int = 1, per_page: int = PER_PAGE) -> str:
    """The waiting songs for one page, numbered the way /music remove and /music jump expect."""
    if not queue.pending:
        return "*Nothing is waiting. Add a song with `/music play`.*"
    pages = page_count(queue, per_page)
    page = min(max(page, 1), pages)
    start = (page - 1) * per_page
    lines = [
        f"`{start + offset + 1}.` {track.link(60)} · {format_duration(track.duration)}"
        for offset, track in enumerate(queue.pending[start : start + per_page])
    ]
    return "\n".join(lines)


def clamp_volume(value: int | float) -> int:
    return max(MIN_VOLUME, min(MAX_VOLUME, int(value)))


def friendly_error(error: object) -> str:
    """A yt-dlp (or network) error turned into one sentence a member can act on."""
    text = str(error).lower()
    rules = (
        (("not a bot", "confirm you’re not", "confirm you're not"),
         "That site is asking me to prove I'm not a robot, so it blocked this one. Try another song or link, or try again later."),
        (("age-restricted", "confirm your age", "age restricted"), "That video is age-restricted, so I can't play it."),
        (("private video", "this video is private"), "That video is private."),
        (("in your country", "who has blocked it", "geo restrict", "geo-restrict"),
         "That video isn't available where I run."),
        (("copyright", "removed", "terminated", "has been deleted", "unavailable", "no longer available"),
         "That video isn't available any more."),
        (("unsupported url",), f"I don't know how to play that link. Try {link_kinds()}, a direct link to an audio file, or a song name."),
        (("requested format is not available", "no video formats", "only images are available"),
         f"I couldn't get any audio for that one. If this keeps happening for every song, run {rerun_launcher()} again "
         "(it updates the music parts) or ask the server admin to run `/music check`."),
        (("429", "too many requests"), "The site says I'm asking too often. Wait a minute and try again."),
        (("is live", "live event", "premieres in", "live stream"), "Live streams and premieres can't be queued."),
        (("timed out", "timeout", "temporary failure", "name or service not known", "connection"),
         "I couldn't reach the site just now. Try again in a moment."),
    )
    for needles, message in rules:
        if any(needle in text for needle in needles):
            return message
    return "I couldn't play that one. Try a different song or link."


def pick_audio(info: dict[str, Any]) -> tuple[str, dict[str, str]] | None:
    """(address, headers) of the audio in a yt-dlp result: the chosen format if there is one, else the best audio-only one."""
    direct = info.get("url")
    if isinstance(direct, str) and direct.startswith("http"):
        return direct, clean_headers(info.get("http_headers"))
    candidates = [
        f for f in info.get("formats") or []
        if isinstance(f, dict) and isinstance(f.get("url"), str) and f["url"].startswith("http")
    ]
    audio_only = [f for f in candidates if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
    pool = audio_only or [f for f in candidates if f.get("acodec") not in (None, "none")]
    if not pool:
        return None
    best = max(pool, key=lambda f: (f.get("abr") or 0, f.get("tbr") or 0))
    return best["url"], clean_headers(best.get("http_headers") or info.get("http_headers"))


def pick_audio_url(info: dict[str, Any]) -> str | None:
    """Just the address from pick_audio."""
    picked = pick_audio(info)
    return picked[0] if picked else None


# Headers that must never be handed to ffmpeg: it would put a login (cookies) into a process list and its own error log.
SECRET_HEADERS = frozenset({"cookie", "authorization", "proxy-authorization", "set-cookie"})
MAX_HEADER_BYTES = 4000


def clean_headers(headers: Any) -> dict[str, str]:
    """The request headers a site asked for, made safe to give to ffmpeg: text only, one line each, no logins."""
    if not isinstance(headers, dict):
        return {}
    clean: dict[str, str] = {}
    size = 0
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, (str, int, float)):
            continue
        name, value = name.strip(), str(value).strip()
        if not name or not value or name.lower() in SECRET_HEADERS:
            continue
        if re.search(r"[\r\n\x00:]", name) or re.search(r"[\r\n\x00]", value):
            continue
        size += len(name) + len(value) + 4
        if size > MAX_HEADER_BYTES:
            break
        clean[name] = value
    return clean


def ffmpeg_header_option(headers: dict[str, str]) -> str:
    """The value of ffmpeg's -headers option ('Name: value' lines each ending in CR LF), or '' when there is nothing to send."""
    return "".join(f"{name}: {value}\r\n" for name, value in clean_headers(headers).items())


def scrub_urls(text: str) -> str:
    """Web addresses taken out of a piece of text (a song's address carries keys that shouldn't be shown or logged)."""
    return re.sub(r"https?://\S+", "<address>", text or "")


def explain_ffmpeg(output: str) -> str:
    """What ffmpeg's own error text means, in a few plain words ('' when it says nothing we recognise)."""
    text = (output or "").lower()
    rules = (
        (r"\b403\b|forbidden", "the site refused to hand over the audio (it blocks this kind of request)"),
        (r"\b401\b|unauthorized", "the site wants a login for this one"),
        (r"\b404\b|\b410\b", "the audio address stopped working"),
        (r"\b429\b|too many requests", "the site says I'm asking too often"),
        (r"server returned 5\d\d|\b50[0-4]\b|bad gateway", "the site had a problem on its side"),
        (r"connection reset|connection refused|timed out|network is unreachable|name or service not known|could not resolve|"
         r"temporary failure|end of file|i/o error", "the connection to the site broke"),
        (r"protocol not found", "this ffmpeg can't open secure web addresses"),
        (r"invalid data found|moov atom not found|could not find codec|unsupported codec|does not contain any stream",
         "the audio wasn't in a form ffmpeg could read"),
        (r"unrecognized option|option not found|unknown option", "this ffmpeg is too old for what I asked of it"),
    )
    for pattern, message in rules:
        if re.search(pattern, text):
            return message
    return ""


def track_from_info(
    info: dict[str, Any], *, requester_id: int = 0, requester_name: str = "", fallback: Track | None = None
) -> Track:
    """A Track from a yt-dlp result for one video (filling in what a lazy song was missing)."""
    page = info.get("webpage_url") or info.get("original_url") or info.get("url") or ""
    if not str(page).startswith("http") and info.get("id") and "youtube" in str(info.get("ie_key") or info.get("extractor") or "").lower():
        page = f"https://www.youtube.com/watch?v={info['id']}"
    duration = info.get("duration")
    thumbnail = info.get("thumbnail") or ""
    if not thumbnail:
        thumbs = [t.get("url") for t in info.get("thumbnails") or [] if isinstance(t, dict) and t.get("url")]
        thumbnail = thumbs[-1] if thumbs else ""
    artist = ""
    if fallback is not None:
        artist = fallback.artist
    return Track(
        title=str(info.get("track") or info.get("title") or (fallback.title if fallback else "Unknown song")),
        url=str(page) if str(page).startswith("http") else "",
        artist=artist or str(info.get("artist") or ""),
        query=fallback.query if fallback else "",
        duration=int(duration) if isinstance(duration, (int, float)) else None,
        thumbnail=str(thumbnail),
        requester_id=requester_id or (fallback.requester_id if fallback else 0),
        requester_name=requester_name or (fallback.requester_name if fallback else ""),
    )


def _from_youtube(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    for key in ("extractor", "extractor_key", "ie_key"):
        if "youtube" in str(item.get(key) or "").lower():
            return True
    for key in ("webpage_url", "original_url", "url", "manifest_url"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")) and is_youtube_url(value):
            return True
    return False


def check_not_youtube(info: Any) -> None:
    """With YouTube switched off, whatever the lookup did, nothing that comes from YouTube is ever queued or played
    (the second lock after the yt-dlp setting that keeps its YouTube parts off)."""
    if YOUTUBE:
        return
    entries = info.get("entries") if isinstance(info, dict) else None
    if _from_youtube(info) or (isinstance(entries, (list, tuple)) and any(_from_youtube(entry) for entry in entries)):
        raise MusicError(NO_YOUTUBE)


def check_playable(info: dict[str, Any]) -> None:
    """Raise MusicError for results that shouldn't be played."""
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise MusicError("Live streams and premieres can't be queued.")
    duration = info.get("duration")
    if isinstance(duration, (int, float)) and duration > MAX_SECONDS:
        raise MusicError(f"That's longer than {MAX_SECONDS // 3600} hours, which is too long for the queue.")


# --------------------------------------------------------------------------- a small clock for "how far in are we"


@dataclass(slots=True)
class Stopwatch:
    """How far into the current song we are, counting only the time it was actually playing."""

    clock: Callable[[], float]
    _started: float | None = None
    _banked: float = 0.0
    _paused: bool = field(default=False)

    def start(self) -> None:
        self._started, self._banked, self._paused = self.clock(), 0.0, False

    def pause(self) -> None:
        if self._started is not None and not self._paused:
            self._banked += self.clock() - self._started
            self._paused = True

    def resume(self) -> None:
        if self._started is not None and self._paused:
            self._started, self._paused = self.clock(), False

    def stop(self) -> None:
        self._started, self._banked, self._paused = None, 0.0, False

    def seconds(self) -> float:
        if self._started is None:
            return 0.0
        return self._banked if self._paused else self._banked + (self.clock() - self._started)


# --------------------------------------------------------------------------- vote to skip


def votes_needed(listeners: int) -> int:
    """How many votes skip a song: more than half of the people listening, and always at least one."""
    return max(1, int(listeners) // 2 + 1)


@dataclass(slots=True)
class VoteResult:
    votes: int
    needed: int
    passed: bool
    already: bool  # this person had voted before


@dataclass(slots=True)
class SkipVote:
    """Who has voted to skip the song that is playing. The next song starts with a clean count."""

    voters: set[int] = field(default_factory=set)

    def reset(self) -> None:
        self.voters.clear()

    def add(self, user_id: int, listeners: Collection[int]) -> VoteResult:
        """Count a vote. Only people who are still in the voice channel count, so somebody who voted and left doesn't."""
        here = set(listeners)
        already = user_id in self.voters
        self.voters.add(user_id)
        self.voters &= here | {user_id}
        votes = len(self.voters & here)
        needed = votes_needed(len(here))
        return VoteResult(votes, needed, votes >= needed, already)


# --------------------------------------------------------------------------- staying in a voice channel


@dataclass(slots=True)
class RejoinLimit:
    """At most `tries` attempts to rejoin within `window` seconds, so a channel the bot can't enter (or somebody who keeps
    disconnecting it) never turns into a loop that hammers Discord."""

    tries: int = 5
    window: float = 600.0
    stamps: list[float] = field(default_factory=list)

    def allow(self, now: float) -> bool:
        self.stamps = [t for t in self.stamps if now - t < self.window]
        if len(self.stamps) >= self.tries:
            return False
        self.stamps.append(now)
        return True


# --------------------------------------------------------------------------- saved playlists

PLAYLISTS_KEY = "music_playlists"
MAX_PLAYLISTS = 25  # per server
MAX_PLAYLIST_SONGS = MAX_IMPORT  # one member can have this many waiting at once, so a playlist is never longer
MAX_PLAYLIST_NAME = 40
MAX_URL = 600


def clean_playlist_name(raw: object) -> str:
    """The name as it is kept: one line, single spaces. Raises MusicError when it is empty or too long."""
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in str(raw or "")).split())
    if not name:
        raise MusicError("Give the playlist a name.")
    if len(name) > MAX_PLAYLIST_NAME:
        raise MusicError(f"Keep the playlist's name to {MAX_PLAYLIST_NAME} characters or fewer.")
    return name


def playlist_key(name: object) -> str:
    """What two spellings of the same name have in common (capitals and extra spaces don't matter)."""
    return " ".join(str(name or "").split()).casefold()


def _short(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def entry_from_track(track: Track) -> dict[str, Any] | None:
    """What is kept of one song. The address is the song's page (never the temporary audio address), so it can be looked up again."""
    url = track.url if track.url.startswith(("http://", "https://")) and len(track.url) <= MAX_URL else ""
    entry: dict[str, Any] = {"title": _short(track.title, 150), "artist": _short(track.artist, 100)}
    if url:
        entry["url"] = url
    elif track.search_text:
        entry["query"] = _short(track.search_text, MAX_QUERY)
    else:
        return None
    if isinstance(track.duration, int) and 0 < track.duration <= MAX_SECONDS:
        entry["seconds"] = track.duration
    return entry


def track_from_entry(entry: Any, requester_id: int = 0, requester_name: str = "") -> Track | None:
    """A song from what was kept, or None when it isn't usable (anything odd in the saved data is ignored, never played)."""
    if not isinstance(entry, dict):
        return None
    title, artist = _short(entry.get("title"), 150), _short(entry.get("artist"), 100)
    url = str(entry.get("url") or "")
    if url and (len(url) > MAX_URL or not _URL.match(url) or not _public_host(_host(url))):
        return None
    query = _short(entry.get("query"), MAX_QUERY)
    if not url and not query:
        return None
    seconds = entry.get("seconds")
    duration = int(seconds) if isinstance(seconds, int) and not isinstance(seconds, bool) and 0 < seconds <= MAX_SECONDS else None
    return Track(title=title or query or "Unknown song", url=url, artist=artist, query=query, duration=duration,
                 requester_id=requester_id, requester_name=requester_name)


def playlist_record(name: str, owner_id: int, owner_name: str, tracks: Iterable[Track]) -> dict[str, Any]:
    songs: list[dict[str, Any]] = []
    for track in tracks:
        entry = entry_from_track(track)
        if entry is not None:
            songs.append(entry)
        if len(songs) >= MAX_PLAYLIST_SONGS:
            break
    return {"name": name, "by": owner_id, "by_name": _short(owner_name, 60), "songs": songs}


def read_playlists(raw: Any) -> dict[str, dict[str, Any]]:
    """The saved playlists (key -> record), leaving out anything that isn't shaped like one."""
    found: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return found
    for key, record in raw.items():
        if isinstance(record, dict) and isinstance(record.get("name"), str) and isinstance(record.get("songs"), list):
            found[str(key)] = record
    return found


def format_playlists(records: dict[str, dict[str, Any]]) -> str:
    if not records:
        return "No playlists are saved yet. Queue some songs, then use `/music playlist` with *Save the current queue*."
    lines = []
    for record in sorted(records.values(), key=lambda r: playlist_key(r["name"])):
        count = len(record["songs"])
        by = f" · by {_clean(str(record.get('by_name') or ''), 40)}" if record.get("by_name") else ""
        lines.append(f"• **{_clean(record['name'], MAX_PLAYLIST_NAME)}** — {count} song{'s' if count != 1 else ''}{by}")
    return "\n".join(lines)
