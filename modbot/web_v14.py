"""The dashboard's version-14 piece: looking on GitHub for a newer version. `V14Routes` is mixed into `Dashboard` (web.py), which provides the gate
every request goes through, the page frame and the flash messages. The look itself is update_check.py."""

from __future__ import annotations

import asyncio
import logging

from aiohttp import web

from . import update_check as check
from . import web_pages_v14 as pages
from .web_http import Redirect

log = logging.getLogger(__name__)

WAIT_FOR_FIRST_LOOK = 3.0  # seconds the Update page waits for GitHub the first time before it shows what it has


class V14Routes:
    release_check: check.UpdateChecker
    _look_task: "asyncio.Task | None"
    version: str

    def add_v14_routes(self, router: web.UrlDispatcher) -> None:
        router.add_post("/update/check", self.update_check_now)

    def start_look(self, *, force: bool = False) -> "asyncio.Task | None":
        """Begin looking on GitHub in the background (when it is due), without making any page wait."""
        if not self.release_check.enabled or not (force or self.release_check.stale()):
            return None
        task = getattr(self, "_look_task", None)
        if task is None or task.done():
            self._look_task = task = asyncio.ensure_future(self.release_check.refresh(force=force))
        return task

    async def stop_look(self) -> None:
        task = getattr(self, "_look_task", None)
        if task is not None and not task.done():
            task.cancel()

    def release_view(self) -> pages.ReleaseView:
        checker = self.release_check
        return pages.ReleaseView(enabled=checker.enabled, typed=checker.configured, repo=checker.repo, running=self.version, result=checker.result)

    async def look_for_update_page(self) -> pages.ReleaseView:
        """The first time, give GitHub a few seconds to answer so the page opens with the answer in it."""
        task = self.start_look()
        if task is not None and self.release_check.result is None:
            try:
                await asyncio.wait_for(asyncio.shield(task), WAIT_FOR_FIRST_LOOK)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
            except Exception:  # refresh() never raises, but a page must open whatever happens
                log.debug("The look for a newer version ended badly", exc_info=True)
        return self.release_view()

    async def update_check_now(self, request: web.Request) -> web.Response:
        if not self.release_check.enabled:
            self._flash(request, "error", "Write the repository in UPDATE_CHECK_REPO in the .env file first (for example yourname/yourrepo).")
            raise Redirect("/update")
        before = self.release_check.result
        result = await self.release_check.refresh(force=True)
        if result is not None and result is before:
            self._flash(request, "ok", "I looked a moment ago. Try again in a minute.")
        raise Redirect("/update")
