"""Everything the music bot fetches from the internet. Nothing in here talks to Discord.

* Songs and links: yt-dlp (YouTube, SoundCloud and many other sites). Names are searched on YouTube, or on SoundCloud when
  YouTube is switched off with MUSIC_YOUTUBE=false (then its parts of yt-dlp are off and anything that still comes from it
  is refused). yt-dlp is imported only when needed, so the bot still starts and everything else still works without it.
* Spotify: its public web pages are read for the song names, and each song is then found the same way as a typed name.
  That needs no account and no key, but it also means a change on Spotify's side can break it.

Every place that reaches out can be replaced (`ytdlp_factory`, `fetch_page`), which is how the tests run without a network.
"""

from __future__ import annotations

import asyncio
import ctypes.util
import functools
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

try:  # discord.py needs aiohttp, so it is always installed next to it; the guard only helps tests without it
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

from . import music_engine as engine
from .music_engine import MusicError, Query, Track

log = logging.getLogger(__name__)

EXTRACT_TIMEOUT = 60  # seconds for one yt-dlp lookup
PAGE_TIMEOUT = 15
MAX_PAGE_BYTES = 3_000_000
SEARCH_RESULTS = 3  # look at a few results so a live stream at the top doesn't win
SPOTIFY_SEARCH_RESULTS = 6  # a Spotify song is matched against more results, to find the real one among covers and remixes
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# What every yt-dlp lookup uses.
BASE_OPTIONS: dict[str, Any] = {
    "quiet": True,
    "no_warnings": True,
    "noprogress": True,
    "skip_download": True,
    "noplaylist": True,  # a link to a video inside a playlist means that video
    "ignoreconfig": True,  # a yt-dlp.conf on this computer must not change how the bot behaves
    "cachedir": False,
    "source_address": "0.0.0.0",  # IPv4 only: broken IPv6 is the most common reason lookups hang
    "socket_timeout": 20,
    "retries": 2,
    "extractor_retries": 2,
}
# Added to every lookup when YouTube is switched off: yt-dlp's own YouTube parts are never loaded.
NO_YOUTUBE_OPTIONS: dict[str, Any] = {"allowed_extractors": ["default", "-.*youtube.*"]}
LIST_OPTIONS = {"extract_flat": "in_playlist", "playlistend": engine.MAX_IMPORT}
SEARCH_OPTIONS = {"extract_flat": True}
STREAM_OPTIONS = {"format": "bestaudio/best"}
# The second try for a song that broke right away: a plain https (not streaming-protocol) audio file, AAC first, because
# that is the form ffmpeg reads most reliably.
RETRY_STREAM_OPTIONS = {"format": "bestaudio[protocol^=http][ext=m4a]/bestaudio[protocol^=http]/bestaudio/best"}


@dataclass(slots=True)
class Lookup:
    """What a request turned into."""

    tracks: list[Track]
    title: str = ""  # the playlist's name, when it was one
    is_list: bool = False
    cut: int = 0  # how many songs didn't fit


# --------------------------------------------------------------------------- what this computer has


def tool_paths() -> None:
    """Put this Python's Scripts folder on PATH: that is where the 'deno' add-on that yt-dlp needs for YouTube lives."""
    here = os.path.dirname(sys.executable)
    folders = os.environ.get("PATH", "").split(os.pathsep)
    if here and here not in folders:
        os.environ["PATH"] = here + os.pathsep + os.environ.get("PATH", "")


def find_ffmpeg() -> str | None:
    """ffmpeg turns the audio into what Discord needs: one installed on this computer, or the one that comes with the bot."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        path = imageio_ffmpeg.get_ffmpeg_exe()
        return path if path and os.path.exists(path) else None
    except Exception:
        return None


def deno_state() -> tuple[bool, str]:
    """(works, what to tell the person): deno is found AND it starts. A program that is there but crashes is not a working one.

    (A Raspberry Pi 5 uses 16 KB memory pages by default, and a program built for 4 KB pages can refuse to start there.)
    """
    path = shutil.which("deno")
    if not path:
        return False, "lets yt-dlp work with YouTube"
    try:
        done = subprocess.run([path, "--version"], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 0:
        return True, "lets yt-dlp work with YouTube"
    return False, "is installed but won't start here (on a Raspberry Pi 5 see the README, \"Running on a Raspberry Pi\")"


COOKIE_HEADERS = ("# netscape http cookie file", "# http cookie file")
COOKIE_MAX_BYTES = 2_000_000


def cookie_problem(path: str) -> str | None:
    """Why this cookies file can't be used (None: it can). Looks at the file only, and never shows what is in it."""
    if not path:
        return "no file is set"
    try:
        if not os.path.isfile(path):
            return "the file wasn't found"
        if os.path.getsize(path) > COOKIE_MAX_BYTES:
            return "the file is far too big to be a cookies file"
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return "the file can't be read (check its permissions)"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "the file is empty"
    if lines[0].lower().startswith(COOKIE_HEADERS):
        return None
    if any(len(line.split("\t")) >= 7 for line in lines if not line.startswith("#") or line.startswith("#HttpOnly_")):
        return None
    return "it isn't in the Netscape cookies.txt format (export it again with a cookies.txt extension)"


def has_opus() -> bool:
    """Whether Opus (the sound library Discord voice needs) can be loaded. Windows ships it with discord.py; Linux needs libopus0."""
    try:
        from discord import opus

        if opus.is_loaded():
            return True
        loader = getattr(opus, "_load_default", None)
        if loader is not None:
            return bool(loader())
        return ctypes.util.find_library("opus") is not None
    except Exception:
        return False


def has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@dataclass(slots=True)
class Part:
    name: str
    ok: bool
    detail: str = ""
    needed: bool = True  # False for things that make it better but aren't required


@functools.lru_cache(maxsize=1)
def _discord_handles_transitions() -> bool:
    """Does the installed discord.py switch the voice encryption keys on the way davey 0.2 wants (prepare_transition)?"""
    try:
        import inspect

        import discord.gateway
        import discord.voice_state

        source = inspect.getsource(discord.gateway) + inspect.getsource(discord.voice_state)
    except Exception:
        return True  # can't tell: better no warning than a false one
    return "prepare_transition" in source


def davey_problem(davey_module: Any = None, discord_handles: bool | None = None) -> str | None:
    """Why the installed davey can't work with the installed discord.py (None when it can, or when this can't be told).

    davey 0.2 changed how the voice-encryption keys are switched on: the program using it must call prepare_transition and
    execute_transition, which discord.py 2.7 doesn't do. With both installed the encryption never becomes active, every
    listener drops the bot's sound (the bot still shows as speaking) and nothing in the log says why.
    """
    if davey_module is None:
        try:
            import davey as davey_module  # type: ignore
        except ImportError:
            return None  # "not installed" has its own message
    session = getattr(davey_module, "DaveSession", None)
    if session is None or not hasattr(session, "prepare_transition"):
        return None  # davey 0.1.x: works with discord.py as it is
    handles = _discord_handles_transitions() if discord_handles is None else discord_handles
    if handles:
        return None
    pip = r".venv\Scripts\pip" if engine.on_windows() else ".venv/bin/pip"
    return (f"davey is too new for this discord.py, so my voice would be silent. In the bot's folder run  {pip} install \"davey<0.2\"  "
            "and restart the bot")


def encryption_hint(voice: Any) -> str | None:
    """A sentence about why nobody can hear the bot, when the voice connection has end-to-end encryption on but not working."""
    connection = getattr(voice, "_connection", None)
    if not getattr(connection, "dave_protocol_version", 0) or getattr(connection, "can_encrypt", True):
        return None
    return davey_problem() or "the voice encryption did not start, so listeners drop my sound. Try again, or restart the bot"


def check_parts(cookie_file: str = "") -> list[Part]:
    """What the music bot needs, and whether each piece is here (for /music check)."""
    tool_paths()
    ffmpeg = find_ffmpeg()
    version = ""
    if has_module("yt_dlp"):
        try:
            from importlib.metadata import version as _version

            version = _version("yt-dlp")
        except Exception:
            version = ""
    parts = [
        Part("Voice support (PyNaCl)", has_module("nacl"), "lets me talk in voice channels"),
        _davey_part(),
        Part("yt-dlp", has_module("yt_dlp"), f"finds the songs{f' (version {version})' if version else ''}"),
        Part("ffmpeg", ffmpeg is not None, ffmpeg or "turns the songs into sound"),
    ]
    if not engine.on_windows():
        parts.append(Part("Opus (libopus)", has_opus(), "the sound library voice needs; on a Raspberry Pi it comes from `sudo apt install libopus0`"))
    if engine.YOUTUBE:
        works, detail = deno_state()
        parts.append(Part("deno", works, detail))
        if cookie_file:  # only when the admin asked for it (MUSIC_COOKIES_FILE); never needed, so it is not a "missing part"
            problem = cookie_problem(cookie_file)
            parts.append(Part("YouTube cookies", problem is None,
                              "found, and used for YouTube lookups" if problem is None else f"not used: {problem}", needed=False))
    return parts


def _davey_part() -> Part:
    if not has_module("davey"):
        return Part("Voice encryption (davey)", False, "Discord now requires this for voice")
    problem = davey_problem()
    if problem:
        return Part("Voice encryption (davey)", False, problem)
    return Part("Voice encryption (davey)", True, "Discord now requires this for voice")


def ffmpeg_version(path: str | None) -> tuple[bool, str]:
    """(starts, first line of its version text): ffmpeg is there AND it runs (a copy built for another kind of computer won't)."""
    if not path:
        return False, "not found"
    try:
        done = subprocess.run([path, "-version"], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"won't start ({type(error).__name__})"
    if done.returncode != 0:
        return False, f"exited with code {done.returncode}"
    first = (done.stdout or b"").decode("utf-8", "replace").splitlines()[:1]
    return True, (first[0] if first else "runs")[:80]


def library_versions() -> str:
    """One line with the versions of the pieces voice depends on (it goes in the log and in /music check)."""
    from importlib.metadata import PackageNotFoundError, version

    bits = []
    for name in ("discord.py", "PyNaCl", "davey", "yt-dlp", "imageio-ffmpeg"):
        try:
            bits.append(f"{name} {version(name)}")
        except PackageNotFoundError:
            bits.append(f"{name} missing")
    bits.append(f"Python {sys.version.split()[0]}")
    return ", ".join(bits)


def voice_facts(voice: Any) -> str:
    """A few lines about a live voice connection, for /music test (what an admin would send to get help)."""
    connection = getattr(voice, "_connection", None)
    bits = [f"mode {getattr(voice, 'mode', None) or getattr(connection, 'mode', None) or 'unknown'}"]
    dave = getattr(connection, "dave_protocol_version", None)
    if dave is not None:
        can = getattr(connection, "can_encrypt", None)
        bits.append(f"end-to-end encryption {'active' if can else 'NOT active' if dave else 'not used here'}")
    try:
        latency = voice.average_latency
        if latency == latency and latency != float("inf"):
            bits.append(f"voice latency {latency * 1000:.0f} ms")
    except Exception:
        pass
    return "-# " + ", ".join(bits) + ". " + library_versions()


def missing_parts() -> list[Part]:
    return [part for part in check_parts() if part.needed and not part.ok]


# --------------------------------------------------------------------------- the lookups


def _default_ytdlp(options: dict[str, Any]) -> Any:
    try:
        import yt_dlp
    except ImportError as error:
        raise MusicError(
            f"The music add-on (yt-dlp) isn't installed. {engine.rerun_sentence()}; "
            "if it keeps happening, ask the server admin to run `/music check`."
        ) from error
    return yt_dlp.YoutubeDL(options)


class Sources:
    def __init__(
        self,
        *,
        ytdlp_factory: Callable[[dict[str, Any]], Any] | None = None,
        fetch_page: Callable[[str], Awaitable[tuple[str, str]]] | None = None,
        cookie_file: str = "",
    ) -> None:
        self._ytdlp = ytdlp_factory or _default_ytdlp
        self.cookie_file = (cookie_file or "").strip()
        self._cookie_warned = False
        self._fetch_page = fetch_page or self._download_page
        self._session: aiohttp.ClientSession | None = None
        self._busy = asyncio.Semaphore(3)  # a few lookups at once, so one big playlist can't starve the rest

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    # ---- requests

    async def lookup(self, query: Query, *, requester_id: int = 0, requester_name: str = "") -> Lookup:
        """Turn a request into songs. Raises MusicError with a sentence to show the member."""
        who = {"requester_id": requester_id, "requester_name": requester_name}
        if query.kind == "empty":
            raise MusicError("Tell me a song name or paste a link.")
        if query.kind == "unsupported":
            raise MusicError(query.value)
        if query.kind == "spotify_short":
            query = await self._open_short_link(query.value)
        if query.kind == "spotify":
            return await self._spotify(query, who)
        if query.kind == "search":
            return Lookup([await self._search(query.value, who)])
        return await self._link(query.value, who)

    async def _search(
        self, text: str, who: dict[str, Any], *, artist: str = "", title: str = "", seconds: int | None = None
    ) -> Track:
        site = "ytsearch" if engine.YOUTUBE else "scsearch"
        results = SPOTIFY_SEARCH_RESULTS if title else SEARCH_RESULTS  # a name from Spotify is matched, a typed name is trusted
        info = await self._extract(f"{site}{results}:{text}", {**SEARCH_OPTIONS})
        found: list[tuple[dict[str, Any], Track]] = []
        for entry in info.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("live_status") in ("is_live", "is_upcoming") or entry.get("is_live"):
                continue
            duration = entry.get("duration")
            if isinstance(duration, (int, float)) and duration > engine.MAX_SECONDS:
                continue
            track = engine.track_from_info(entry, **who)
            if track.url:
                found.append((entry, track))
        if not found:
            raise MusicError(f"I couldn't find anything for “{engine._clean(text, 60)}”. Try different words, or paste a link.")
        track = found[0][1]
        if title:
            best = engine.pick_match([entry for entry, _ in found], title, artist, seconds)
            if best is not None:
                track = next(candidate for entry, candidate in found if entry is best)
            track.title, track.artist = title, artist
        return track

    async def _link(self, url: str, who: dict[str, Any]) -> Lookup:
        info = await self._extract(url, {**LIST_OPTIONS})
        entries = info.get("entries")
        if entries is None:
            engine.check_playable(info)
            track = engine.track_from_info(info, **who)
            if not track.url:
                track.url = url
            return Lookup([track])
        tracks: list[Track] = []
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("live_status") in ("is_live", "is_upcoming"):
                continue
            track = engine.track_from_info(entry, **who)
            if track.url:
                tracks.append(track)
        if not tracks:
            raise MusicError("I couldn't find any playable songs in that link.")
        return Lookup(tracks[: engine.MAX_IMPORT], title=str(info.get("title") or ""), is_list=True)

    async def _open_short_link(self, url: str) -> Query:
        final, _ = await self._get_page(url)
        query = engine.classify(final)
        if query.kind != "spotify":
            raise MusicError("That link doesn't lead to a Spotify song, album or playlist.")
        return query

    async def _spotify(self, query: Query, who: dict[str, Any]) -> Lookup:
        if query.spotify_type == "track":
            _, page = await self._get_page(query.value)
            parsed = engine.parse_spotify_track(page)
            if parsed is None:
                raise MusicError(
                    "I couldn't read that Spotify song. Send its name instead (for example: artist - song)."
                )
            title, artist = parsed
            track = await self._search(" - ".join(p for p in (artist, title) if p), who, artist=artist, title=title,
                                       seconds=engine.parse_spotify_duration(page))
            return Lookup([track])
        embed = f"https://open.spotify.com/embed/{query.spotify_type}/{query.spotify_id}"
        _, page = await self._get_page(embed)
        name, songs = engine.parse_spotify_list(page)
        if not songs:
            raise MusicError(
                f"I couldn't read the songs in that Spotify {query.spotify_type}. "
                "Make sure it's public, or add the songs by name."
            )
        tracks = [Track(title=title, artist=artist, requester_id=who["requester_id"], requester_name=who["requester_name"])
                  for title, artist in songs]
        return Lookup(tracks, title=name, is_list=True)

    # ---- playing

    async def stream_url(self, track: Track, *, retry: bool = False) -> str:
        """The address of the audio for one song, looked up right before it plays (the address expires after a while).

        A song that was only a name (from a Spotify list) is searched for first; the Track is filled in. The headers the
        site wants sent with the request are kept in `track.headers`. `retry=True` asks for a fresh address in a safer
        format (used when the first try broke right away).
        """
        if track.lazy:
            who = {"requester_id": track.requester_id, "requester_name": track.requester_name}
            found = await self._search(track.search_text, who, artist=track.artist, title=track.title)
            track.url = found.url
            track.duration = track.duration or found.duration
            track.thumbnail = track.thumbnail or found.thumbnail
        info = await self._extract(track.url, {**(RETRY_STREAM_OPTIONS if retry else STREAM_OPTIONS)})
        engine.check_playable(info)
        picked = engine.pick_audio(info)
        if picked is None:
            raise MusicError(engine.friendly_error("Requested format is not available"))
        url, track.headers = picked
        duration = info.get("duration")
        if track.duration is None and isinstance(duration, (int, float)):
            track.duration = int(duration)
        if not track.thumbnail and isinstance(info.get("thumbnail"), str):
            track.thumbnail = info["thumbnail"]
        return url

    # ---- the two places that reach out

    def _cookie_copy(self) -> str | None:
        """A private temporary copy of the cookies file for one lookup (None: no cookies are used).

        yt-dlp may write to the cookies file it is given. Working on a copy means the admin's file is never changed or
        damaged by several lookups at once, and it works when the original is read-only. The copy is deleted afterwards.
        """
        if not self.cookie_file or not engine.YOUTUBE:
            return None
        problem = cookie_problem(self.cookie_file)
        if problem is not None:
            if not self._cookie_warned:  # say it once, not on every song
                self._cookie_warned = True
                log.warning("MUSIC_COOKIES_FILE is not being used: %s", problem)
            return None
        try:
            handle, copy = tempfile.mkstemp(prefix="modbot-cookies-", suffix=".txt")
            os.close(handle)
            os.chmod(copy, 0o600)
            shutil.copyfile(self.cookie_file, copy)
        except OSError:
            log.warning("Couldn't make a working copy of the cookies file", exc_info=True)
            return None
        return copy

    async def _extract(self, target: str, extra: dict[str, Any]) -> dict[str, Any]:
        options = {**BASE_OPTIONS, **extra}
        if not engine.YOUTUBE:
            options.update(NO_YOUTUBE_OPTIONS)
        cookies = self._cookie_copy()
        if cookies:
            options["cookiefile"] = cookies

        def run() -> Any:
            try:
                return self._ytdlp(options).extract_info(target, download=False)
            finally:
                if cookies:
                    try:
                        os.remove(cookies)
                    except OSError:
                        pass

        async with self._busy:
            try:
                info = await asyncio.wait_for(asyncio.to_thread(run), EXTRACT_TIMEOUT)
            except MusicError:
                raise
            except asyncio.TimeoutError as error:
                raise MusicError("That took too long to look up. Try again in a moment.") from error
            except Exception as error:
                log.warning("Lookup failed for %r: %s", target[:80], error)
                raise MusicError(engine.friendly_error(error)) from error
        if not isinstance(info, dict):
            raise MusicError("I couldn't find that. Try different words, or paste a link.")
        engine.check_not_youtube(info)
        return info

    async def _get_page(self, url: str) -> tuple[str, str]:
        try:
            return await asyncio.wait_for(self._fetch_page(url), PAGE_TIMEOUT + 5)
        except MusicError:
            raise
        except Exception as error:
            log.warning("Couldn't read %s: %s", url[:80], error)
            raise MusicError(
                "I couldn't read that Spotify link right now. Try again, or send the song's name instead."
            ) from error

    async def _download_page(self, url: str) -> tuple[str, str]:
        if aiohttp is None:  # pragma: no cover
            raise MusicError("The web library (aiohttp) isn't installed.")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
        async with self._session.get(url, timeout=aiohttp.ClientTimeout(total=PAGE_TIMEOUT)) as response:
            if response.status != 200:
                raise MusicError("Spotify wouldn't show me that page. Is the link public?")
            body = await response.content.read(MAX_PAGE_BYTES)
            return str(response.url), body.decode(response.charset or "utf-8", errors="replace")
