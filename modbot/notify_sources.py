"""Everything the live alerts fetch from the internet. Nothing in here talks to Discord.

* YouTube: the channel's public upload feed (no key). "Is it live?" is read from the channel's /live page, or, when
  a YOUTUBE_API_KEY is set, asked of YouTube's API (more reliable).
* Twitch: the official API when TWITCH_CLIENT_ID / TWITCH_CLIENT_SECRET are set; otherwise a free third-party
  checker (decapi.me) that only says live or not.
* Kick: the official API when KICK_CLIENT_ID / KICK_CLIENT_SECRET are set; otherwise Kick's own website address,
  which Kick sometimes blocks.

Every request goes through one function (`fetch`) that tests replace, so nothing here needs a network to be tested.
All addresses are built here from checked names; nothing an admin types is ever used as an address.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import quote

try:  # discord.py needs aiohttp, so it is always installed next to it; the guard only helps tests without it
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

from . import notify_engine as engine
from .notify_engine import NotifyError, Status, Stream, Target

log = logging.getLogger(__name__)

REQUEST_TIMEOUT = 15
MAX_BYTES = 1_000_000
MAX_PAGE_BYTES = 3_500_000  # a YouTube page is big
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
AT_ONCE = 5  # requests running together

YOUTUBE_FEED = "https://www.youtube.com/feeds/videos.xml"
YOUTUBE_SITE = "https://www.youtube.com"
YOUTUBE_API = "https://www.googleapis.com/youtube/v3"
TWITCH_TOKEN = "https://id.twitch.tv/oauth2/token"
TWITCH_API = "https://api.twitch.tv/helix"
TWITCH_BACKUP = "https://decapi.me/twitch"
KICK_TOKEN = "https://id.kick.com/oauth/token"
KICK_API = "https://api.kick.com/public/v1/channels"
KICK_SITE_API = "https://kick.com/api/v2/channels"

VIDEOS_PER_CREATOR = 3  # recent uploads checked with the YouTube API for "is this one live?"


@dataclass(frozen=True, slots=True)
class Keys:
    youtube_api_key: str = ""
    twitch_client_id: str = ""
    twitch_client_secret: str = ""
    kick_client_id: str = ""
    kick_client_secret: str = ""

    @classmethod
    def from_config(cls, config: Any) -> "Keys":
        def get(name: str) -> str:
            value = getattr(config, name, "")
            return value.strip() if isinstance(value, str) else ""

        return cls(**{name: get(name) for name in cls.__slots__})

    @property
    def youtube_api(self) -> bool:
        return bool(self.youtube_api_key)

    @property
    def twitch(self) -> bool:
        return bool(self.twitch_client_id and self.twitch_client_secret)

    @property
    def kick(self) -> bool:
        return bool(self.kick_client_id and self.kick_client_secret)


@dataclass(slots=True)
class Response:
    status: int
    text: str = ""


Fetch = Callable[..., Awaitable[Response]]  # fetch(method, url, params=None, headers=None, data=None, limit=MAX_BYTES)


@dataclass(slots=True)
class Resolved:
    platform: str
    key: str
    name: str
    status: Status


def _json(response: Response) -> Any:
    try:
        return json.loads(response.text)
    except ValueError as error:
        raise NotifyError("A service answered with something I couldn't read.") from error


class Sources:
    def __init__(self, keys: Keys | None = None, *, fetch: Fetch | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.keys = keys or Keys()
        self._fetch = fetch or self._download
        self._clock = clock
        self._session: aiohttp.ClientSession | None = None
        self._busy = asyncio.Semaphore(AT_ONCE)
        self._tokens: dict[str, tuple[str, float]] = {}  # service -> (token, valid until)
        self._backup_info: dict[str, tuple[float, str, str]] = {}  # Twitch login -> (when looked up, title, game)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def capabilities(self) -> list[tuple[str, bool, str]]:
        """[(what, works well?, one line)] for /config notify check."""
        k = self.keys
        return [
            ("YouTube uploads", True, "works without a key"),
            ("YouTube live", True, "using the YouTube API" if k.youtube_api else "read from the channel page (less reliable; a YOUTUBE_API_KEY makes it solid)"),
            ("Twitch", k.twitch, "using the Twitch API" if k.twitch else "backup checker only (add TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET for titles, games and thumbnails)"),
            ("Kick", k.kick, "using the Kick API" if k.kick else "Kick's website address, which Kick sometimes blocks (add KICK_CLIENT_ID and KICK_CLIENT_SECRET)"),
        ]

    # ------------------------------------------------------------------ the one place that reaches out

    async def _download(
        self, method: str, url: str, params: Any = None, headers: dict[str, str] | None = None, data: Any = None,
        limit: int = MAX_BYTES,
    ) -> Response:
        if aiohttp is None:  # pragma: no cover
            raise NotifyError("The web library (aiohttp) isn't installed.")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": BROWSER, "Accept-Language": "en-US,en;q=0.9"})
        async with self._busy:
            async with self._session.request(
                method, url, params=params, headers=headers, data=data, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            ) as response:
                body = await response.content.read(limit)
                return Response(response.status, body.decode(response.charset or "utf-8", errors="replace"))

    async def _get(self, url: str, **kwargs: Any) -> Response:
        return await self._fetch("GET", url, **kwargs)

    # ------------------------------------------------------------------ adding someone

    async def resolve(self, target: Target) -> Resolved:
        """Check that the channel exists and look at it once. Raises NotifyError with a sentence for the admin."""
        if target.platform == "youtube":
            key = target.value if target.kind == "id" else await self._youtube_channel_id(target)
            status = await self._youtube_feed(key)
            status.live, status.live_known = await self._youtube_live_one(key, status)
            return Resolved("youtube", key, status.name or key, status)
        if target.platform == "twitch":
            status = (await self._twitch([target.value], strict=True))[target.value]
            return Resolved("twitch", target.value, status.name or target.value, status)
        status = (await self._kick([target.value], strict=True))[target.value]
        return Resolved("kick", target.value, status.name or target.value, status)

    # ------------------------------------------------------------------ every look

    async def poll(self, wanted: Iterable[tuple[str, str]]) -> dict[tuple[str, str], Status]:
        """Look at every creator once. A creator that couldn't be checked is simply missing from the answer."""
        wanted = set(wanted)
        results: dict[tuple[str, str], Status] = {}

        async def youtube() -> None:
            await self._poll_youtube(sorted(k for p, k in wanted if p == "youtube"), results)

        async def twitch() -> None:
            keys = sorted(k for p, k in wanted if p == "twitch")
            if keys:
                try:
                    for key, status in (await self._twitch(keys)).items():
                        results[("twitch", key)] = status
                except Exception as error:
                    log.warning("Twitch check failed: %s", error)

        async def kick() -> None:
            keys = sorted(k for p, k in wanted if p == "kick")
            if keys:
                try:
                    for key, status in (await self._kick(keys)).items():
                        results[("kick", key)] = status
                except Exception as error:
                    log.warning("Kick check failed: %s", error)

        await asyncio.gather(youtube(), twitch(), kick())
        return results

    # ------------------------------------------------------------------ YouTube

    async def _youtube_channel_id(self, target: Target) -> str:
        if self.keys.youtube_api and target.kind in ("handle", "user"):
            param = "forHandle" if target.kind == "handle" else "forUsername"
            value = ("@" + target.value) if target.kind == "handle" else target.value
            response = await self._get(
                f"{YOUTUBE_API}/channels", params=[("part", "id"), (param, value), ("key", self.keys.youtube_api_key)]
            )
            if response.status == 200:
                found = engine.parse_youtube_handle(_json(response))
                if found:
                    return found
        path = {"handle": "@", "custom": "c/", "user": "user/"}[target.kind] + quote(target.value, safe="")
        response = await self._get(
            f"{YOUTUBE_SITE}/{path}", headers={"Cookie": "CONSENT=YES+1; SOCS=CAI"}, limit=MAX_PAGE_BYTES
        )
        if response.status == 404:
            raise NotifyError(f"I couldn't find a YouTube channel called “{target.value}”.")
        if response.status != 200:
            raise NotifyError("YouTube didn't answer. Try again in a moment, or use the channel's ID (it starts with UC).")
        found = engine.parse_youtube_channel_id(response.text)
        if not found:
            raise NotifyError(
                f"I couldn't find a YouTube channel called “{target.value}”. "
                "Try the channel's page link, or its ID (it starts with UC)."
            )
        return found

    async def _youtube_feed(self, key: str) -> Status:
        response = await self._get(f"{YOUTUBE_FEED}", params=[("channel_id", key)])
        if response.status in (400, 404):
            raise NotifyError("I couldn't find that YouTube channel.")
        if response.status != 200:
            raise NotifyError(f"YouTube answered {response.status}.")
        return engine.parse_youtube_feed(response.text)

    async def _youtube_live_one(self, key: str, status: Status) -> tuple[Stream | None, bool]:
        """(the stream that is on now or None, whether the check worked)."""
        try:
            if self.keys.youtube_api:
                found = await self._youtube_api_live({key: status})
                return found.get(key), True
            return await self._youtube_page_live(key, status.name), True
        except Exception as error:
            log.info("YouTube live check for %s failed: %s", key, error)
            return None, False

    async def _poll_youtube(self, keys: list[str], results: dict[tuple[str, str], Status]) -> None:
        if not keys:
            return

        async def feed(key: str) -> None:
            try:
                results[("youtube", key)] = await self._youtube_feed(key)
            except Exception as error:
                log.info("YouTube feed for %s failed: %s", key, error)

        await asyncio.gather(*(feed(key) for key in keys))
        looked = {key: results[("youtube", key)] for key in keys if ("youtube", key) in results}
        if self.keys.youtube_api:
            try:
                streams = await self._youtube_api_live(looked)
            except Exception as error:
                log.info("YouTube live check failed: %s", error)
                for status in looked.values():
                    status.live_known = False
                return
            for key, status in looked.items():
                status.live = streams.get(key)
            return

        async def page(key: str, status: Status) -> None:
            try:
                status.live = await self._youtube_page_live(key, status.name)
            except Exception as error:
                log.info("YouTube live check for %s failed: %s", key, error)
                status.live_known = False

        await asyncio.gather(*(page(key, status) for key, status in looked.items()))

    async def _youtube_page_live(self, key: str, name: str) -> Stream | None:
        response = await self._get(
            f"{YOUTUBE_SITE}/channel/{quote(key, safe='')}/live", headers={"Cookie": "CONSENT=YES+1; SOCS=CAI"}, limit=MAX_PAGE_BYTES
        )
        if response.status != 200:
            raise NotifyError(f"YouTube answered {response.status}.")
        return engine.parse_youtube_live_page(response.text, name)

    async def _youtube_api_live(self, looked: dict[str, Status]) -> dict[str, Stream]:
        ids = [video.id for status in looked.values() for video in status.videos[:VIDEOS_PER_CREATOR]]
        found: dict[str, Stream] = {}
        for start in range(0, len(ids), 50):
            response = await self._get(
                f"{YOUTUBE_API}/videos",
                params=[("part", "snippet"), ("id", ",".join(ids[start : start + 50])), ("key", self.keys.youtube_api_key)],
            )
            if response.status != 200:
                raise NotifyError(f"The YouTube API answered {response.status} (is YOUTUBE_API_KEY right?).")
            for channel, stream in engine.parse_youtube_videos(_json(response)).items():
                found.setdefault(channel, stream)
        return {key: found[key] for key in looked if key in found}

    # ------------------------------------------------------------------ Twitch

    async def _token(self, service: str, url: str, client_id: str, secret: str, refused: str) -> str:
        saved = self._tokens.get(service)
        if saved and self._clock() < saved[1]:
            return saved[0]
        response = await self._fetch(
            "POST", url, data={"client_id": client_id, "client_secret": secret, "grant_type": "client_credentials"}
        )
        if response.status != 200:
            raise NotifyError(refused)
        payload = _json(response)
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise NotifyError(refused)
        lasts = payload.get("expires_in")
        self._tokens[service] = (token, self._clock() + max(60.0, (float(lasts) if isinstance(lasts, (int, float)) else 3600.0) - 300))
        return token

    async def _authorised(self, service: str, call: Callable[[str], Awaitable[Response]]) -> Response:
        """Run a call with the service's token; if it says the token is no good, get a fresh one and try once more."""
        for attempt in (1, 2):
            token = await self._service_token(service)
            response = await call(token)
            if response.status == 401 and attempt == 1:
                self._tokens.pop(service, None)
                continue
            return response
        return response  # pragma: no cover

    async def _service_token(self, service: str) -> str:
        k = self.keys
        if service == "twitch":
            return await self._token(
                "twitch", TWITCH_TOKEN, k.twitch_client_id, k.twitch_client_secret,
                "Twitch refused the keys in the .env file. Check TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET.",
            )
        return await self._token(
            "kick", KICK_TOKEN, k.kick_client_id, k.kick_client_secret,
            "Kick refused the keys in the .env file. Check KICK_CLIENT_ID and KICK_CLIENT_SECRET.",
        )

    async def _twitch_get(self, path: str, params: list[tuple[str, str]]) -> Response:
        def call(token: str) -> Awaitable[Response]:
            headers = {"Client-Id": self.keys.twitch_client_id, "Authorization": f"Bearer {token}"}
            return self._get(f"{TWITCH_API}/{path}", params=params, headers=headers)

        response = await self._authorised("twitch", call)
        if response.status != 200:
            raise NotifyError(f"Twitch answered {response.status}.")
        return response

    async def _twitch(self, logins: list[str], *, strict: bool = False) -> dict[str, Status]:
        """{login: Status}. With strict=True a channel that doesn't exist raises NotifyError (used when adding)."""
        if not self.keys.twitch:
            return await self._twitch_backup(logins, strict=strict)
        out: dict[str, Status] = {}
        for start in range(0, len(logins), 100):
            batch = logins[start : start + 100]
            live = await self._twitch_get("streams", [("user_login", login) for login in batch] + [("first", "100")])
            streams = engine.parse_twitch_streams(_json(live))
            users: dict[str, str] = {}
            if strict:
                users = engine.parse_twitch_users(_json(await self._twitch_get("users", [("login", login) for login in batch])))
            for login in batch:
                if strict and login not in users:
                    raise NotifyError(f"I couldn't find a Twitch channel called “{login}”.")
                stream = streams.get(login)
                out[login] = Status(name=users.get(login) or (stream.name if stream else ""), live=stream)
        return out

    async def _twitch_backup(self, logins: list[str], *, strict: bool) -> dict[str, Status]:
        out: dict[str, Status] = {}

        async def one(login: str) -> None:
            response = await self._get(f"{TWITCH_BACKUP}/uptime/{quote(login, safe='')}")
            verdict = engine.classify_uptime(response.text) if response.status == 200 else "unknown"
            if verdict == "missing" and strict:
                raise NotifyError(f"I couldn't find a Twitch channel called “{login}”.")
            if verdict in ("missing", "unknown"):
                if strict:
                    raise NotifyError("The free Twitch checker isn't answering right now. Try again in a moment.")
                return
            stream = None
            if verdict == "live":
                title, game = await self._backup_details(login)
                stream = Stream(
                    id="live", title=title, url=f"https://www.twitch.tv/{login}", name=login, game=game,
                    thumbnail=f"https://static-cdn.jtvnw.net/previews-ttv/live_user_{login}-1280x720.jpg",
                )
            out[login] = Status(name=login, live=stream)

        results = await asyncio.gather(*(one(login) for login in logins), return_exceptions=True)
        for error in results:
            if isinstance(error, NotifyError) and strict:
                raise error
            if isinstance(error, Exception):
                log.info("Twitch backup check failed: %s", error)
        return out

    async def _backup_details(self, login: str) -> tuple[str, str]:
        saved = self._backup_info.get(login)
        if saved and self._clock() - saved[0] < engine.STREAM_SAVED_SECONDS:
            return saved[1], saved[2]
        title = game = ""
        try:
            for kind in ("title", "game"):
                response = await self._get(f"{TWITCH_BACKUP}/{kind}/{quote(login, safe='')}")
                text = response.text.strip() if response.status == 200 else ""
                if text and "could not be found" not in text.lower():
                    if kind == "title":
                        title = text[:200]
                    else:
                        game = text[:100]
        except Exception as error:
            log.info("Twitch title lookup failed: %s", error)
        self._backup_info[login] = (self._clock(), title, game)
        return title, game

    # ------------------------------------------------------------------ Kick

    async def _kick_get(self, params: list[tuple[str, str]]) -> Response:
        def call(token: str) -> Awaitable[Response]:
            return self._get(KICK_API, params=params, headers={"Authorization": f"Bearer {token}"})

        response = await self._authorised("kick", call)
        if response.status != 200:
            raise NotifyError(f"Kick answered {response.status}.")
        return response

    async def _kick(self, slugs: list[str], *, strict: bool = False) -> dict[str, Status]:
        if not self.keys.kick:
            return await self._kick_site(slugs, strict=strict)
        out: dict[str, Status] = {}
        for start in range(0, len(slugs), 50):
            batch = slugs[start : start + 50]
            found = engine.parse_kick_channels(_json(await self._kick_get([("slug", slug) for slug in batch])))
            for slug in batch:
                if slug in found:
                    out[slug] = found[slug]
                elif strict:
                    raise NotifyError(f"I couldn't find a Kick channel called “{slug}”.")
                else:
                    out[slug] = Status(name="")  # gone from Kick: count it as offline
        return out

    async def _kick_site(self, slugs: list[str], *, strict: bool) -> dict[str, Status]:
        out: dict[str, Status] = {}

        async def one(slug: str) -> None:
            response = await self._get(f"{KICK_SITE_API}/{quote(slug, safe='')}", headers={"Accept": "application/json"})
            if response.status == 404:
                if strict:
                    raise NotifyError(f"I couldn't find a Kick channel called “{slug}”.")
                return
            if response.status != 200:
                raise NotifyError(
                    "Kick wouldn't answer (it blocks some computers). Ask the server admin to add KICK_CLIENT_ID and "
                    "KICK_CLIENT_SECRET to the .env file; `/config notify check` says how."
                )
            out[slug] = engine.parse_kick_page_api(_json(response), slug)

        results = await asyncio.gather(*(one(slug) for slug in slugs), return_exceptions=True)
        for error in results:
            if isinstance(error, NotifyError) and strict:
                raise error
            if isinstance(error, Exception):
                log.info("Kick check failed: %s", error)
        return out
