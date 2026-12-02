"""The few small web helpers that web.py and web_more.py both need (kept apart so the two files don't import each other)."""

from __future__ import annotations

from aiohttp import web


def html(text: str, status: int = 200) -> web.Response:
    return web.Response(text=text, status=status, content_type="text/html", charset="utf-8")


def redirect(location: str) -> web.Response:
    return web.Response(status=303, headers={"Location": location})


class Redirect(Exception):
    """Raised to send the browser somewhere else. A plain exception, because what aiohttp's own redirect exceptions are changes between versions."""

    def __init__(self, location: str) -> None:
        super().__init__(location)
        self.response = redirect(location)


def as_int(value: str) -> int | None:
    return int(value) if value.isdigit() and len(value) < 25 else None
