"""Looking on GitHub for a newer version of the bot, for the dashboard's Update page.

This only *looks*. The bot never downloads or installs anything by itself: it shows what the newest release is called and links to it, and you
download the zip in your browser and drop it on the Update page like any other update (that page checks it before anything changes).

It asks one address, GitHub's "latest release" of the repository named in UPDATE_CHECK_REPO, at most once every few hours and never with a password
or token. Everything that comes back is treated as untrusted text: the repository name is checked, only links that start with
https://github.com/ are kept, and the answer is cut to a small size.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable

try:  # discord.py needs aiohttp, so it is always installed next to it; the guard only helps tests without it
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

from . import update_engine

log = logging.getLogger(__name__)

API = "https://api.github.com/repos/{repo}/releases/latest"
HOST_PREFIX = "https://github.com/"
REFRESH_AFTER = 6 * 3600  # look again when the last look is older than this
MIN_GAP = 60  # never twice within a minute, whatever buttons are pressed
MAX_BYTES = 256 * 1024
TIMEOUT = 10
NOTES_LIMIT = 500
USER_AGENT = "DiscordBot-update-check"

_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_NAME = r"[A-Za-z0-9._-]{1,100}"
_REPO = re.compile(rf"^{_OWNER}/{_NAME}$")
_URL = re.compile(rf"^(?:https?://)?(?:www\.)?github\.com/({_OWNER})/({_NAME}?)(?:\.git)?/?(?:[?#].*)?$")


class CheckError(Exception):
    """Something went wrong while looking: the message says what, in words for the person who runs the bot."""


def clean_repo(text: str | None) -> str:
    """'owner/name' from what was typed ('owner/name', or the repository's web address), or '' when it isn't one."""
    text = (text or "").strip()
    match = _URL.match(text)
    if match:
        text = f"{match.group(1)}/{match.group(2)}"
    elif text.endswith(".git"):
        text = text[:-4]
    if not _REPO.match(text) or text.split("/")[1] in {".", ".."}:
        return ""
    return text


@dataclass(frozen=True)
class Release:
    tag: str  # as GitHub has it, e.g. "v1.1"
    version: str  # the number inside it, e.g. "1.1" ("" when there isn't one)
    name: str
    url: str  # the release's page on GitHub
    published: int  # when, as a timestamp (0 when unknown)
    notes: str  # the start of the description
    zip_url: str  # a link to a .zip file attached to the release ("" when there is none)
    zip_name: str


def _github_link(value: object) -> str:
    return value if isinstance(value, str) and value.startswith(HOST_PREFIX) and len(value) < 500 and " " not in value else ""


def parse_release(data: object) -> Release | None:
    """The newest release out of GitHub's answer, or None when the answer isn't a normal published release."""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return None
    tag = tag.strip()[:100]
    number = re.search(r"\d+(?:\.\d+)*", tag)
    published = 0
    stamp = data.get("published_at")
    if isinstance(stamp, str):
        try:
            published = int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
        except ValueError:
            published = 0
    notes = data.get("body")
    notes = " ".join(notes.split())[:NOTES_LIMIT] if isinstance(notes, str) else ""
    zip_url = zip_name = ""
    assets = data.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, dict):
            continue
        link, name = _github_link(asset.get("browser_download_url")), asset.get("name")
        if link and isinstance(name, str) and name.lower().endswith(".zip"):
            zip_url, zip_name = link, name[:120]
            break
    name = data.get("name")
    return Release(tag=tag, version=number.group(0) if number else "", name=(name.strip()[:120] if isinstance(name, str) else ""),
                   url=_github_link(data.get("html_url")), published=published, notes=notes, zip_url=zip_url, zip_name=zip_name)


def is_newer(release: Release, running: str) -> bool:
    return bool(release.version) and update_engine.is_newer(release.version, running)


Fetcher = Callable[[str], Awaitable[tuple[int, bytes]]]


async def fetch(url: str) -> tuple[int, bytes]:
    """GET one address and return (status, body). No redirects are followed and the body is cut at MAX_BYTES."""
    if aiohttp is None:  # pragma: no cover
        raise CheckError("The web library (aiohttp) isn't installed.")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT), headers=headers) as session:
            async with session.get(url, allow_redirects=False) as response:
                body = bytearray()
                async for chunk in response.content.iter_chunked(16 * 1024):  # (one read() can return just the first piece of the answer)
                    body += chunk
                    if len(body) >= MAX_BYTES:
                        break
                return response.status, bytes(body[:MAX_BYTES])
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        raise CheckError("I couldn't reach GitHub just now. Is the Raspberry Pi online?") from None


async def latest_release(repo: str, fetcher: Fetcher = fetch) -> Release:
    status, body = await fetcher(API.format(repo=repo))
    if status in (301, 302, 307, 308):
        raise CheckError("That repository has moved or been renamed. Put its new name in UPDATE_CHECK_REPO.")
    if status == 404:
        raise CheckError("GitHub has no repository of that name with a published release. Check UPDATE_CHECK_REPO, and make sure you published "
                         "a release (a tag alone isn't one).")
    if status in (403, 429):
        raise CheckError("GitHub is limiting requests from this address for a while. Try again in an hour.")
    if status != 200:
        raise CheckError(f"GitHub answered with an unexpected status ({status}).")
    try:
        release = parse_release(json.loads(body.decode("utf-8", errors="replace")))
    except ValueError:
        release = None
    if release is None:
        raise CheckError("GitHub's answer wasn't a release I could read.")
    return release


@dataclass(frozen=True)
class Result:
    repo: str
    checked_at: float
    release: Release | None = None
    error: str = ""


class UpdateChecker:
    """Remembers the last look so the dashboard can show it without asking GitHub again on every page view."""

    def __init__(self, repo: str, *, clock: Callable[[], float] = time.time, fetcher: Fetcher = fetch) -> None:
        self.repo = clean_repo(repo)
        self.configured = bool((repo or "").strip())  # something was typed, even if it isn't a repository name
        self.clock = clock
        self.fetcher = fetcher
        self.result: Result | None = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.repo)

    def stale(self) -> bool:
        return self.enabled and (self.result is None or self.clock() - self.result.checked_at >= REFRESH_AFTER)

    async def refresh(self, *, force: bool = False) -> Result | None:
        """Look now (unless a look was made in the last minute, or it isn't due and `force` is off). Never raises."""
        if not self.enabled:
            return None
        async with self._lock:
            now = self.clock()
            if self.result is not None and (now - self.result.checked_at < MIN_GAP or (not force and not self.stale())):
                return self.result
            try:
                self.result = Result(self.repo, now, release=await latest_release(self.repo, self.fetcher))
            except CheckError as error:
                self.result = Result(self.repo, now, error=str(error))
            except Exception:  # whatever else goes wrong must never break the dashboard
                log.exception("The check for a newer version failed")
                self.result = Result(self.repo, now, error="Something went wrong while looking. The Log page may have details.")
            return self.result
