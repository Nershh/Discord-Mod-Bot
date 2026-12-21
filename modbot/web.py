"""The dashboard: a small website inside the bot, for the bot's owner (see web_engine.py for the rules it keeps).

It runs in the same program as the bot, so it can read everything the bot knows and change settings through the same code the
slash commands use. It is only started when `WEB_ENABLED=true` and `WEB_PASSWORD` is a good password.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable
from urllib.parse import urlsplit

from aiohttp import web

from . import __version__ as BOT_VERSION
from . import health, logbuffer
from . import update_check
from . import update_engine as engine
from . import web_engine as w
from . import web_pages as pages
from . import web_pages_v14 as pages14
from .web_http import Redirect, as_int as _int, html, redirect  # noqa: F401  (the tests import these from here)
from .web_alerts import LoginAlerts
from .web_icons import ICONS
from .web_manage import ManageRoutes
from .web_more import MoreRoutes, describe_changes
from .web_settings import BY_KEY, GROUPS, Context, feature_overview
from .web_style import CSS, RESTART_JS, UPDATE_JS
from .web_v13 import V13Routes
from .web_v14 import V14Routes
from .web_v16 import V16Routes

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]
# The phone's "add to home screen" fetches the manifest and the icons without the log-in cookie, so those few are public (they hold nothing private).
PUBLIC_PATHS = frozenset({"/login", "/restarting", "/static/dashboard.css", "/static/restarting.js", "/static/update.js", "/manifest.webmanifest",
                          *(f"/static/{name}" for name in ICONS)})
# POSTs whose body is a big file: the handler reads it piece by piece (and checks the secret number first) instead of the guard.
STREAMING_POSTS = frozenset({"/update/upload"})
PROJECT = Path(__file__).resolve().parent.parent  # the bot's own folder (the one with main.py in it)
RESTART_DELAY = 1.0  # the "restarting" page must be on its way before the bot closes
FAIL_DELAY = 0.6  # a wrong password is answered a little slowly


class Dashboard(MoreRoutes, ManageRoutes, V13Routes, V14Routes, V16Routes):
    def __init__(self, bot: "ModBot", *, password: str, host: str = "0.0.0.0", port: int = w.DEFAULT_PORT,
                 clock: Callable[[], float] = time.time, fail_delay: float = FAIL_DELAY, project: Path | None = None,
                 updates: bool = True, version: str = BOT_VERSION, login_alerts: bool = True, update_repo: str = "") -> None:
        self.bot = bot
        self.password = password
        self.host, self.port = host, port
        self.clock = clock
        self.fail_delay = fail_delay
        self.sessions = w.SessionStore()
        self.limiter = w.LoginLimiter()
        self.alerts = LoginAlerts(bot, enabled=login_alerts, clock=clock)
        self.app = web.Application(middlewares=[self.guard], client_max_size=128 * 1024)
        self._runner: web.AppRunner | None = None
        self._restart_handle: asyncio.TimerHandle | None = None
        self._restart_task: asyncio.Task | None = None
        self.project = project or PROJECT
        self.updates_on = updates
        self.version = version
        self.job: engine.Job | None = None
        self.release_check = update_check.UpdateChecker(update_repo)  # looks on GitHub for a newer version (only when UPDATE_CHECK_REPO is set)
        self._look_task: asyncio.Task | None = None
        self._job_task: asyncio.Task | None = None
        self.installer = engine.install_libraries  # the update's steps can be swapped for others in tests
        self.checker = engine.preflight
        r = self.app.router
        r.add_get("/static/dashboard.css", self.stylesheet)
        r.add_get("/static/restarting.js", self.restart_script)
        r.add_get("/static/update.js", self.update_script)
        r.add_get("/login", self.login_form)
        r.add_post("/login", self.login_submit)
        r.add_post("/logout", self.logout)
        r.add_get("/", self.overview)
        r.add_get("/servers", self.servers)
        r.add_get("/servers/{guild_id}", self.server)
        r.add_post("/servers/{guild_id}/settings/{group}", self.save_settings)
        r.add_get("/logs", self.logs)
        r.add_get("/restart", self.restart_form)
        r.add_post("/restart", self.restart_submit)
        r.add_get("/restarting", self.restarting)
        r.add_post("/backup/now", self.backup_now)
        r.add_get("/backup/download", self.backup_download)
        r.add_get("/update", self.update_page)
        r.add_post("/update/upload", self.update_upload)
        r.add_post("/update/apply", self.update_apply)
        r.add_post("/update/undo", self.update_undo)
        r.add_post("/update/discard", self.update_discard)
        r.add_get("/update/progress", self.update_progress)
        self.add_more_routes(r)
        self.add_manage_routes(r)
        self.add_v13_routes(r)
        self.add_v14_routes(r)
        self.add_v16_routes(r)

    # ------------------------------------------------------------------ start and stop

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app, access_log=None, handle_signals=False)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()

    async def stop(self) -> None:
        await self.stop_look()
        if self._restart_handle is not None:
            self._restart_handle.cancel()
        await self.alerts.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ------------------------------------------------------------------ the gate every request goes through

    @web.middleware
    async def guard(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        now = self.clock()
        try:
            if not w.host_allowed(request.headers.get("Host")):
                raise web.HTTPBadRequest(reason="Unknown host name")
            public = request.path in PUBLIC_PATHS
            session = self.sessions.get(request.cookies.get(w.COOKIE_NAME), now)
            request["session"] = session
            if not public and session is None:
                raise Redirect("/login")
            request["form"] = {}
            if request.method == "POST":
                origin = request.headers.get("Origin")
                if origin and origin != "null" and urlsplit(origin).netloc.lower() != (request.headers.get("Host") or "").lower():
                    raise web.HTTPForbidden(reason="Wrong origin")
                if origin == "null":
                    raise web.HTTPForbidden(reason="Wrong origin")
                if request.path not in STREAMING_POSTS:
                    data = await request.post()
                    request["form"] = {key: value for key, value in data.items() if isinstance(value, str)}
                    if request.path != "/login" and not w.csrf_ok(session, request["form"].get("csrf")):
                        raise web.HTTPForbidden(reason="This page has expired. Go back, reload it and try again.")
            response = await handler(request)
        except Redirect as moved:
            response = moved.response
        except web.HTTPException as exc:
            message = {400: "That request wasn't understood.", 403: exc.reason or "Not allowed.", 404: "There is no such page.",
                       405: "That isn't possible here."}.get(exc.status, "Something went wrong.")
            response = html(pages.error_page(exc.status, message), exc.status)
        except Exception:
            log.exception("The dashboard failed while answering %s %s", request.method, request.path)
            response = html(pages.error_page(500, "Something went wrong inside the bot. The Log page has the details."), 500)
        self._secure(response)
        return response

    @staticmethod
    def _secure(response: web.StreamResponse) -> None:
        headers = response.headers
        headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
                                              "img-src 'self' data: https://cdn.discordapp.com; manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "same-origin"  # not "no-referrer": with that, browsers send "Origin: null" on forms and the Origin check would refuse every login
        headers.setdefault("Cache-Control", "no-store")

    def _csrf(self, request: web.Request) -> str:
        session = request.get("session")
        return session.csrf if session else ""

    def _flashes(self, request: web.Request) -> list[tuple[str, str]]:
        session = request.get("session")
        return session.take_flashes() if session else []

    def _flash(self, request: web.Request, kind: str, text: str) -> None:
        session = request.get("session")
        if session:
            session.flash(kind, text)

    async def note(self, request: web.Request | None, kind: str, summary: str, detail: str = "") -> None:
        """Writes down something that was done on the website (the History page shows it). Never raises: a full disk must not stop the action."""
        try:
            await self.bot.db.history_add(kind, summary, detail, (request.remote or "") if request is not None else "")
        except Exception:
            log.exception("Could not write to the dashboard history")

    def _page(self, request: web.Request, render: Callable[..., str], *args: Any, status: int = 200, **kwargs: Any) -> web.Response:
        return html(render(*args, csrf=self._csrf(request), flashes=self._flashes(request), **kwargs), status)

    # ------------------------------------------------------------------ log in and out

    async def stylesheet(self, request: web.Request) -> web.Response:
        return web.Response(text=CSS, content_type="text/css", charset="utf-8", headers={"Cache-Control": "public, max-age=86400"})

    async def restart_script(self, request: web.Request) -> web.Response:
        return web.Response(text=RESTART_JS, content_type="application/javascript", charset="utf-8", headers={"Cache-Control": "public, max-age=86400"})

    async def update_script(self, request: web.Request) -> web.Response:
        return web.Response(text=UPDATE_JS, content_type="application/javascript", charset="utf-8", headers={"Cache-Control": "public, max-age=86400"})

    async def login_form(self, request: web.Request) -> web.Response:
        if request["session"] is not None:
            raise Redirect("/")
        wait = self.limiter.blocked_for(request.remote or "?", self.clock())
        return html(pages.login_page(wait_seconds=wait), 429 if wait else 200)

    async def login_submit(self, request: web.Request) -> web.Response:
        address = request.remote or "?"
        now = self.clock()
        wait = self.limiter.blocked_for(address, now)
        if wait:
            return html(pages.login_page(wait_seconds=wait), 429)
        if not w.check_password(request["form"].get("password", ""), self.password):
            self.limiter.failed(address, now)
            log.warning("A wrong dashboard password was typed (from %s).", address)
            if self.fail_delay:
                await asyncio.sleep(self.fail_delay)
            wait = self.limiter.blocked_for(address, now)
            if wait:  # this was the wrong password that locked the address out
                await self.note(request, "lockout", f"Too many wrong passwords from {address}: locked out for {int(wait // 60) + 1} minutes")
                self.alerts.locked_out(address)
            return html(pages.login_page(error="That isn't the password.", wait_seconds=wait), 429 if wait else 401)
        self.limiter.succeeded(address)
        session = self.sessions.create(now)
        log.info("Somebody logged in to the dashboard (from %s).", address)
        new_address = await self.alerts.signed_in(address)
        await self.note(request, "login", f"Signed in from {address}" + (" (an address not seen before)" if new_address else ""))
        response = redirect("/")
        response.set_cookie(w.COOKIE_NAME, session.id, max_age=w.SESSION_SECONDS, httponly=True, samesite="Strict", secure=request.secure, path="/")
        return response

    async def logout(self, request: web.Request) -> web.Response:
        await self.note(request, "logout", "Signed out")
        self.sessions.drop(request.cookies.get(w.COOKIE_NAME))
        response = redirect("/login")
        response.del_cookie(w.COOKIE_NAME, path="/")
        return response

    # ------------------------------------------------------------------ overview

    def _supervised(self) -> tuple[bool, str]:
        """Can the dashboard restart the bot? Only when the Raspberry Pi service runs it: it is what starts the bot again."""
        watchdog = self.bot.get_cog("Watchdog")
        if watchdog is None or not getattr(watchdog, "supervised", False):
            return False, ("The bot was not started by the Raspberry Pi service (it was started by hand), so a restart from here would "
                           "only stop it, and nothing would start it again. Restart it by hand instead.")
        if getattr(watchdog, "restart_requested", False):
            return False, "The bot is already restarting."
        return True, "The Raspberry Pi service starts the bot again about 15 seconds after it stops."

    def _newest_backup(self) -> Any:
        ops = self.bot.get_cog("Ops")
        folder = ops.backup_dir() if ops else None
        names = ops._listing(folder) if ops else []
        return (folder / names[-1]) if folder and names else None

    async def overview(self, request: web.Request) -> web.Response:
        bot = self.bot
        now = time.time()
        ops = bot.get_cog("Ops")
        cards: list[tuple[str, str]] = []
        versions: list[str] = []
        if ops is not None:
            try:
                lines, versions = await ops.status_lines(now)
                cards = lines[1:]  # the first line (online, uptime, servers) is in the tiles
            except Exception:
                log.exception("The dashboard couldn't read the bot's status")
        guilds = list(bot.guilds)
        latency = getattr(bot, "latency", None)
        ping = f"{latency * 1000:.0f} ms" if isinstance(latency, (int, float)) and latency == latency and latency != float("inf") else "–"
        online = health.looks_connected(bot.is_ready(), bot.is_closed(), latency)
        allowed, note = self._supervised()
        versions = [f"The One and Only Bot {engine.show_version(self.version)}", *versions]
        view = pages.OverviewView(
            online=online,
            tiles=[("Uptime", pages.uptime_text(now - getattr(bot, "started_at", now))), ("Ping", ping), ("Servers", f"{len(guilds):,}"),
                   ("Members", f"{sum(g.member_count or 0 for g in guilds):,}")],
            cards=cards, versions=versions, restart_allowed=allowed, restart_note=note, backup_available=self._newest_backup() is not None,
            notice=pages14.release_notice(self.release_view()),
        )
        self.start_look()  # (in the background: the notice appears the next time the page refreshes itself)
        return self._page(request, pages.overview_page, view)

    # ------------------------------------------------------------------ servers

    async def servers(self, request: web.Request) -> web.Response:
        cards = []
        for guild in sorted(self.bot.guilds, key=lambda g: g.name.casefold()):
            overview = await feature_overview(self.bot, guild.id)
            cards.append(pages.ServerCard(guild.id, guild.name, self._icon(guild), guild.member_count or 0,
                                          sum(1 for _, state in overview if state == "on"), len(overview)))
        return self._page(request, pages.servers_page, cards)

    @staticmethod
    def _icon(guild: Any) -> str | None:
        asset = getattr(guild, "icon", None)
        try:
            return asset.replace(size=128, static_format="png").url if asset else None
        except Exception:
            return None

    def _guild(self, request: web.Request) -> Any:
        guild_id = _int(request.match_info["guild_id"])
        guild = self.bot.get_guild(guild_id) if guild_id is not None else None
        if guild is None:
            raise web.HTTPNotFound()
        return guild

    @staticmethod
    def _who(guild: Any, user_id: int) -> str:
        member = guild.get_member(user_id)
        return f"{member.display_name} ({user_id})" if member else f"user {user_id}"

    async def build_guild_view(self, guild: Any, override: tuple[str, dict[str, str], str] | None = None) -> pages.GuildView:
        ctx = Context(self.bot, guild)
        groups = []
        for group in GROUPS:
            if override and override[0] == group.key:
                groups.append(pages.GroupView(group, pages.values_from_form(group, override[1]), error=override[2]))
                continue
            try:
                groups.append(pages.GroupView(group, await group.load(ctx)))
            except Exception:
                log.exception("The dashboard couldn't read the %s settings of server %s", group.key, guild.id)
                groups.append(pages.GroupView(group, None, error="These settings couldn't be read. The Log page has the details."))
        cases = []
        try:
            for case in await self.bot.db.recent_cases(guild.id, 15):
                cases.append(pages.CaseRow(case.case_number, case.action, self._who(guild, case.user_id), self._who(guild, case.moderator_id),
                                           case.reason or "", case.created_at, bool(case.active)))
        except Exception:
            log.exception("The dashboard couldn't read the cases of server %s", guild.id)
        owner = getattr(guild, "owner", None)
        created = getattr(guild, "created_at", None)
        return pages.GuildView(
            id=guild.id, name=guild.name, icon_url=self._icon(guild), members=guild.member_count or 0, channel_count=len(guild.text_channels),
            role_count=len(guild.roles), owner=f"{owner.display_name} ({owner.id})" if owner else f"id {getattr(guild, 'owner_id', '?')}",
            created=created.strftime("%b %d, %Y") if created else "?", features=await feature_overview(self.bot, guild.id),
            groups=groups, cases=cases, channels=ctx.channels(), roles=ctx.roles(), categories=ctx.categories(), voices=ctx.voices(),
        )

    async def server(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        return self._page(request, pages.server_page, await self.build_guild_view(guild))

    async def save_settings(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        group = BY_KEY.get(request.match_info["group"])
        if group is None:
            raise web.HTTPNotFound()
        form = {key: value for key, value in request["form"].items() if key != "csrf"}
        ctx = Context(self.bot, guild)
        try:
            before = await group.load(ctx)
        except Exception:
            before = None
        try:
            message = await group.save(ctx, form)
        except w.FormError as error:
            view = await self.build_guild_view(guild, (group.key, form, str(error)))
            return self._page(request, pages.server_page, view, status=400)
        except Exception:
            log.exception("The dashboard couldn't save the %s settings of server %s", group.key, guild.id)
            self._flash(request, "error", "That didn't work: something went wrong while saving. The Log page has the details. Nothing was changed.")
            raise Redirect(f"/servers/{guild.id}#{group.key}")
        log.info("%s settings of server %s changed from the dashboard", group.key, guild.id)
        try:
            after = await group.load(ctx)
            names = {**{cid: f"#{name}" for cid, name, _ in ctx.channels()}, **{rid: f"@{name}" for rid, name in ctx.roles()}}
            changes = describe_changes(group, before, after, names)
        except Exception:
            changes = []
        await self.note(request, "settings", f"{guild.name}: {group.title} saved" + (f" ({len(changes)} changed)" if changes else " (nothing was different)"), "\n".join(changes))
        self._flash(request, "ok", message)
        raise Redirect(f"/servers/{guild.id}#{group.key}")

    # ------------------------------------------------------------------ the log

    async def logs(self, request: web.Request) -> web.Response:
        level = request.query.get("level", "all")
        if level not in {key for key, _, _ in pages.LEVELS}:
            level = "all"
        query = request.query.get("q", "")[:100]
        lines = _int(request.query.get("n", "200")) or 200
        lines = lines if lines in pages.LINE_CHOICES else 200
        buffer = logbuffer.current()
        entries = buffer.entries(pages.level_floor(level), query, lines) if buffer else []
        return self._page(request, pages.logs_page, entries, level, query, lines, request.query.get("refresh") == "1", total=len(buffer) if buffer else 0)

    # ------------------------------------------------------------------ controls

    async def restart_form(self, request: web.Request) -> web.Response:
        allowed, note = self._supervised()
        return self._page(request, pages.restart_confirm_page, allowed=allowed, note=note)

    async def restart_submit(self, request: web.Request) -> web.Response:
        allowed, note = self._supervised()
        if not allowed:
            self._flash(request, "error", note)
            raise Redirect("/")
        log.warning("The bot is being restarted from the dashboard.")
        await self.note(request, "restart", "Restarted the bot")
        self._schedule_restart("it was restarted from the dashboard")
        raise Redirect("/restarting")

    def _schedule_restart(self, why: str) -> None:
        """Restarts the bot a moment from now, so the page that says "restarting" is already on its way to the browser."""
        watchdog = self.bot.get_cog("Watchdog")
        loop = asyncio.get_running_loop()

        def go() -> None:
            self._restart_task = loop.create_task(watchdog.restart(why, code=0, reason="stop", level=logging.WARNING))

        self._restart_handle = loop.call_later(RESTART_DELAY, go)

    async def restarting(self, request: web.Request) -> web.Response:
        return html(pages.restarting_page())

    async def backup_now(self, request: web.Request) -> web.Response:
        ops = self.bot.get_cog("Ops")
        if ops is None:
            self._flash(request, "error", "The backup part of the bot isn't loaded.")
            raise Redirect("/")
        from .cogs.ops import BackupError
        from .ops_engine import human_bytes

        try:
            result = await ops.make_backup()
        except BackupError as error:
            ops.backup_problem = str(error)
            self._flash(request, "error", f"The backup didn't work. {error}")
        except Exception:
            log.exception("The dashboard couldn't make a backup")
            self._flash(request, "error", "The backup didn't work. The Log page has the details.")
        else:
            note = f" {result.copy_note}" if result.copy_note else ""
            await self.note(request, "backup", f"Made a backup: {result.path.name} ({human_bytes(result.size)})")
            self._flash(request, "ok", f"Backed up: {result.path.name} ({human_bytes(result.size)}). {result.kept} saved on the computer.{note}")
        raise Redirect("/")

    async def backup_download(self, request: web.Request) -> web.StreamResponse:
        path = self._newest_backup()
        if path is None or not os.path.isfile(path):
            self._flash(request, "error", "There is no backup to download yet. Press “Back up now” first.")
            raise Redirect("/")
        log.info("The newest backup (%s) is being downloaded from the dashboard.", path.name)
        await self.note(request, "download", f"Downloaded the newest backup ({path.name})")
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{path.name}"', "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ updating the bot from a zip file

    def _can_update(self) -> tuple[bool, str]:
        if not self.updates_on:
            return False, "Updating from this page is switched off (WEB_UPDATES=false in the .env file)."
        if self.job is not None and self.job.running:
            return False, "An update is already running."
        watchdog = self.bot.get_cog("Watchdog")
        if watchdog is None or not getattr(watchdog, "supervised", False):
            return False, ("Updating from this page needs the bot to run as the Raspberry Pi service: the service starts the new version, and puts "
                           "the old one back if the new one can't start. This copy of the bot was started by hand, so update it the usual way "
                           "(unzip the new version and run ./install-pi.sh --from the old folder).")
        if getattr(watchdog, "restart_requested", False):
            return False, "The bot is already restarting."
        return True, ""

    @property
    def _updates(self) -> Path:
        return engine.updates_dir(self.project)

    def _refuse_update(self, request: web.Request, note: str) -> "Redirect":
        self._flash(request, "error", note)
        return Redirect("/update")

    async def update_page(self, request: web.Request) -> web.Response:
        if self.job is not None and self.job.running:
            raise Redirect("/update/progress")
        allowed, note = self._can_update()
        rolled_back = engine.take_rollback_note(self._updates)
        if rolled_back:
            self._flash(request, "error", rolled_back)
        staged = engine.load_staged(self._updates)
        release = pages14.release_card(await self.look_for_update_page(), self._csrf(request))
        view = pages.UpdateView(version=self.version, allowed=allowed, note=note, staged=staged, release=release,
                                newer=engine.is_newer(staged.version, self.version) if staged else True,
                                previous=engine.previous_info(self._updates), max_megabytes=engine.MAX_ZIP_BYTES // (1024 * 1024))
        return self._page(request, pages.update_page, view)

    async def update_upload(self, request: web.Request) -> web.Response:
        allowed, note = self._can_update()
        if not allowed:
            raise self._refuse_update(request, note)
        if request.content_length is not None and request.content_length > engine.MAX_ZIP_BYTES + 64 * 1024:
            raise self._refuse_update(request, f"That file is too big for a bot update (the limit is {engine.MAX_ZIP_BYTES // (1024 * 1024)} MB).")
        if not request.content_type.startswith("multipart/"):
            raise web.HTTPBadRequest(reason="Not a file upload")
        reader = await request.multipart()
        field = await reader.next()
        if field is None or getattr(field, "name", "") != "csrf":
            raise web.HTTPForbidden(reason="This page has expired. Go back, reload it and try again.")
        token = (await field.read_chunk(512)).decode("utf-8", errors="replace")
        if not w.csrf_ok(request["session"], token):
            raise web.HTTPForbidden(reason="This page has expired. Go back, reload it and try again.")
        field = await reader.next()
        if field is None or getattr(field, "name", "") != "bundle" or not getattr(field, "filename", None):
            raise self._refuse_update(request, "No file was chosen. Choose the DiscordBot-v….zip file.")
        updates = self._updates
        updates.mkdir(parents=True, exist_ok=True)
        part = updates / "upload.zip.part"
        size = 0
        try:
            with open(part, "wb") as out:
                while chunk := await field.read_chunk(1 << 16):
                    size += len(chunk)
                    if size > engine.MAX_ZIP_BYTES:
                        raise engine.UpdateError(f"That file is too big for a bot update (the limit is {engine.MAX_ZIP_BYTES // (1024 * 1024)} MB).")
                    out.write(chunk)
            bundle = await asyncio.to_thread(engine.stage_zip, part, updates, field.filename)
        except engine.UpdateError as error:
            raise self._refuse_update(request, str(error)) from None
        except Exception:
            log.exception("The dashboard couldn't check an uploaded zip")
            raise self._refuse_update(request, "Something went wrong while checking that file. The Log page has the details. Nothing was changed.") from None
        finally:
            try:
                os.unlink(part)
            except OSError:
                pass
        log.info("A bot zip (%s, %s) was uploaded to the dashboard and checked.", bundle.uploaded_name or "no name", engine.show_version(bundle.version))
        self._flash(request, "ok", f"The zip was checked: it holds {engine.show_version(bundle.version)} and nothing has been changed yet. "
                                   "Read the box below, then press Install.")
        raise Redirect("/update")

    async def _backup_for_update(self) -> str:
        ops = self.bot.get_cog("Ops")
        if ops is None:
            raise engine.UpdateError("The backup part of the bot isn't loaded.")
        from .cogs.ops import BackupError

        try:
            result = await ops.make_backup()
        except BackupError as error:
            if ops.backup_dir() is None:
                return "The database isn't a file on disk, so there was nothing to back up."
            raise engine.UpdateError(str(error)) from None
        return f"Saved {result.path.name}."

    def _start_job(self, job: engine.Job, work: Awaitable[None]) -> None:
        self.job = job
        self._job_task = asyncio.get_running_loop().create_task(self._run_job(job, work))

    async def _run_job(self, job: engine.Job, work: Awaitable[None]) -> None:
        try:
            await work
        except Exception:
            log.exception("The %s from the dashboard failed", job.kind)
        if job.swapped:
            log.warning("The files were swapped from the dashboard (%s -> %s): restarting the bot.", engine.show_version(job.from_version),
                        engine.show_version(job.to_version))
            job.steps[-1].state = "run"
            job.restarting = True
            self._schedule_restart("it was updated from the dashboard" if job.kind == "update" else "it was put back to the earlier version from the dashboard")
        elif job.error:
            log.error("The %s from the dashboard did not go ahead: %s", job.kind, job.error)

    async def update_apply(self, request: web.Request) -> web.Response:
        allowed, note = self._can_update()
        if not allowed:
            raise self._refuse_update(request, note)
        bundle = engine.load_staged(self._updates)
        if bundle is None:
            raise self._refuse_update(request, "There is no uploaded zip waiting. Upload it again.")
        if not engine.is_newer(bundle.version, self.version) and request["form"].get("allow_old") != "on":
            raise self._refuse_update(request, "That zip is not a newer version than the one running. Tick “Install it anyway” if you really want it.")
        job = engine.new_update_job(self.version, bundle.version)
        await self.note(request, "update", f"Started updating the bot: {engine.show_version(self.version)} → {engine.show_version(bundle.version)}")
        log.warning("Updating the bot from the dashboard: %s -> %s.", engine.show_version(self.version), engine.show_version(bundle.version))
        self._start_job(job, engine.run_update(job, project=self.project, updates=self._updates, backup=self._backup_for_update,
                                               installer=self.installer, checker=self.checker))
        raise Redirect("/update/progress")

    async def update_undo(self, request: web.Request) -> web.Response:
        allowed, note = self._can_update()
        if not allowed:
            raise self._refuse_update(request, note)
        info = engine.previous_info(self._updates)
        if info is None:
            raise self._refuse_update(request, "There is no earlier version to go back to.")
        job = engine.new_undo_job(self.version, str(info.get("version", "")))
        await self.note(request, "update", f"Went back to the earlier version: {engine.show_version(self.version)} → {engine.show_version(job.to_version)}")
        log.warning("Going back to the earlier version from the dashboard: %s -> %s.", engine.show_version(self.version), engine.show_version(job.to_version))
        self._start_job(job, engine.run_undo(job, project=self.project, updates=self._updates, backup=self._backup_for_update))
        raise Redirect("/update/progress")

    async def update_discard(self, request: web.Request) -> web.Response:
        engine.discard_staged(self._updates)
        self._flash(request, "ok", "The uploaded zip was thrown away. Nothing was changed.")
        raise Redirect("/update")

    async def update_progress(self, request: web.Request) -> web.Response:
        job = self.job
        if job is None:
            raise Redirect("/update")
        if job.restarting:
            raise Redirect("/restarting")
        return self._page(request, pages.update_progress_page, job)
