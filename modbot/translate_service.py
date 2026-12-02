"""The part of translating that reaches the internet. Nothing in here talks to Discord.

Two free services, no account and no key: Google's web translator first, and MyMemory when that one doesn't answer.
Google's address is the one its own web page uses, not an official product, so it can change without warning; that is
why there is a second service behind it. Both can be replaced in tests (`fetch_json`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

try:  # discord.py needs aiohttp, so it is always installed next to it; the guard only helps tests without it
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

from .translate_engine import (
    FALLBACK_BYTES,
    MAX_CHUNKS,
    TranslateError,
    parse_gtx,
    parse_mymemory,
    split_text,
)

log = logging.getLogger(__name__)

GTX_URL = "https://translate.googleapis.com/translate_a/single"
MYMEMORY_URL = "https://api.mymemory.translated.net/get"
REQUEST_TIMEOUT = 10  # seconds for one request
TOTAL_TIMEOUT = 45  # seconds for a whole translation
MAX_ANSWER_BYTES = 500_000
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

GOOGLE = "Google Translate"
MYMEMORY = "MyMemory"

Fetcher = Callable[[str, dict[str, str]], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class Result:
    text: str
    detected: str | None  # the language it was written in, as a code, when a service said
    service: str
    cut: bool = False  # the message was longer than what is translated at once


class Translator:
    def __init__(self, *, fetch_json: Fetcher | None = None) -> None:
        self._fetch = fetch_json or self._download
        self._session: aiohttp.ClientSession | None = None
        self._busy = asyncio.Semaphore(4)  # a few at once, so a busy server can't hammer the free services

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def translate(self, text: str, target: str) -> Result:
        """Translate into `target` (a code from the language table). Raises TranslateError when no service could."""
        async with self._busy:
            try:
                return await asyncio.wait_for(self._both(text, target), TOTAL_TIMEOUT)
            except asyncio.TimeoutError as error:
                raise TranslateError("timed out") from error

    async def _both(self, text: str, target: str) -> Result:
        pieces = split_text(text)
        try:
            return await self._run(GOOGLE, pieces, target)
        except TranslateError as first:
            log.info("Google Translate didn't answer (%s); trying MyMemory", first)
        # the backup takes much shorter pieces, so less of a long message fits
        return await self._run(MYMEMORY, split_text(text, max_bytes=FALLBACK_BYTES), target)

    async def _run(self, service: str, pieces: list[str], target: str) -> Result:
        cut = len(pieces) > MAX_CHUNKS
        done: list[str] = []
        detected: str | None = None
        for raw in pieces[:MAX_CHUNKS]:
            piece = raw.strip()
            lead, trail = raw[: len(raw) - len(raw.lstrip())], raw[len(raw.rstrip()):]
            try:
                if service == GOOGLE:
                    got = parse_gtx(
                        await self._fetch(GTX_URL, {"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": piece})
                    )
                else:
                    got = parse_mymemory(await self._fetch(MYMEMORY_URL, {"q": piece, "langpair": f"autodetect|{target}"}))
            except TranslateError:
                raise
            except Exception as error:  # a network problem, a bad answer: all the same to the member
                raise TranslateError(str(error) or type(error).__name__) from error
            done.append(f"{lead}{got.text.strip()}{trail}")
            detected = detected or got.detected
        if not done:
            raise TranslateError("nothing to translate")
        return Result("".join(done).strip(), detected, service, cut)

    async def _download(self, url: str, params: dict[str, str]) -> Any:
        if aiohttp is None:  # pragma: no cover
            raise TranslateError("the web library (aiohttp) isn't installed")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": USER_AGENT})
        async with self._session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as response:
            if response.status != 200:
                raise TranslateError(f"HTTP {response.status}")
            body = await response.content.read(MAX_ANSWER_BYTES)
        try:
            return json.loads(body.decode(response.charset or "utf-8", errors="replace"))
        except ValueError as error:
            raise TranslateError("the answer wasn't readable") from error
