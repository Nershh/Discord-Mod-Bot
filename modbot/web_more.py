"""The dashboard's version-10 pages and what they do: the case browser, history, Health, Backups (with restore), Music, and the phone
home-screen icon. `MoreRoutes` is mixed into `Dashboard` (web.py), which provides the gate every request goes through, the page frame
and the flash messages."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from aiohttp import web

from . import ops_engine
from . import restore
from . import web_cases as cases
from . import web_pages_more as more
from .music_engine import VOLUME_STEP, LOOP_LABELS, clamp_volume, format_duration
from .utils import ModError
from .web_http import Redirect, as_int
from .web_icons import ICONS
from .web_settings import Group

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

MANIFEST = {
    "name": "The One and Only Bot",
    "short_name": "Bot",
    "description": "The dashboard of the bot",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#120c2b",
    "theme_color": "#120c2b",
    "icons": [
        {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}
MUSIC_ACTIONS = ("pause", "resume", "skip", "stop", "quieter", "louder")
QUEUE_SHOWN = 8
RESTORE_WORD = "RESTORE"


# --------------------------------------------------------------------------- what a settings change was (for the History page)


def _shown(value: Any, kind: str, names: Mapping[int, str]) -> str:
    if kind == "bool":
        return "on" if value else "off"
    if kind in ("channel", "role"):
        if value in (None, "", 0, "0"):
            return "none"
        return names.get(int(value), f"id {value}") if str(value).isdigit() else str(value)
    if kind in ("text", "lines"):
        text = str(value or "")
        lines = [line for line in text.splitlines() if line.strip()]
        if kind == "lines":
            return f"{len(lines)} line{'s' if len(lines) != 1 else ''}"
        return "empty" if not text.strip() else (text if len(text) <= 60 else text[:57] + "…")
    return str(value)


def describe_changes(group: Group, before: Mapping[str, Any] | None, after: Mapping[str, Any] | None, names: Mapping[int, str]) -> list[str]:
    """One line for every setting that is different after the save ("Mod-log channel: #old → #new")."""
    if not before or not after:
        return []
    out = []
    for field in group.all_fields():
        old, new = before.get(field.name), after.get(field.name)
        if str(old) == str(new):
            continue
        out.append(f"{field.label}: {_shown(old, field.kind, names)} → {_shown(new, field.kind, names)}")
    return out


class MoreRoutes:
    bot: "ModBot"

    def add_more_routes(self, router: web.UrlDispatcher) -> None:
        router.add_get("/servers/{guild_id}/cases", self.cases)
        router.add_get("/servers/{guild_id}/cases.csv", self.cases_csv)
        router.add_get("/history", self.history)
        router.add_get("/health", self.health)
        router.add_get("/backups", self.backups)
        router.add_get("/backups/download", self.backup_download_named)
        router.add_get("/backups/restore", self.restore_form)
        router.add_post("/backups/restore", self.restore_submit)
        router.add_post("/backups/cancel", self.restore_cancel)
        router.add_post("/backups/dm", self.backup_dm)
        router.add_get("/music", self.music)
        router.add_post("/music/{guild_id}/{action}", self.music_action)
        router.add_get("/manifest.webmanifest", self.manifest)
        for name in ICONS:
            router.add_get(f"/static/{name}", self.icon)

    # ------------------------------------------------------------------ the phone icon

    async def manifest(self, request: web.Request) -> web.Response:
        return web.Response(text=json.dumps(MANIFEST), content_type="application/manifest+json", charset="utf-8",
                            headers={"Cache-Control": "public, max-age=86400"})

    async def icon(self, request: web.Request) -> web.Response:
        data = ICONS.get(request.path.rsplit("/", 1)[-1])
        if data is None:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    # ------------------------------------------------------------------ the case browser

    async def _case_filter(self, request: web.Request, guild: Any) -> tuple[cases.CaseFilter, list[str], list[str]]:
        actions = await self.bot.db.case_actions(guild.id)
        flt, problems = cases.parse_filter(request.query, actions)
        return flt, problems, actions

    async def cases(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        flt, problems, actions = await self._case_filter(request, guild)
        found, total = await self.bot.db.search_cases(guild.id, user_id=flt.user_id, moderator_id=flt.moderator_id, action=flt.action,
                                                      text=flt.text, limit=cases.PAGE_SIZE, offset=flt.offset)
        lines = [more.CaseLine(c.case_number, c.action, c.user_id, self._who(guild, c.user_id), c.moderator_id, self._who(guild, c.moderator_id),
                               c.reason or "", c.created_at, bool(c.active)) for c in found]
        counts = await self.bot.db.case_counts(guild.id, flt.user_id) if flt.user_id else {}
        view = more.CasesView(guild.id, guild.name, flt, actions, lines, total, problems,
                              member_name=self._who(guild, flt.user_id) if flt.user_id else "", member_counts=counts)
        return self._page(request, more.cases_page, view)

    async def cases_csv(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        flt, _, _ = await self._case_filter(request, guild)
        found, total = await self.bot.db.search_cases(guild.id, user_id=flt.user_id, moderator_id=flt.moderator_id, action=flt.action,
                                                      text=flt.text, limit=cases.CSV_LIMIT, offset=0)

        def name(user_id: int) -> str:
            member = guild.get_member(user_id)
            return member.display_name if member else ""

        text = cases.cases_csv([(c, name(c.user_id), name(c.moderator_id)) for c in found])
        await self.note(request, "download", f"Downloaded {len(found)} case(s) of {guild.name} as a spreadsheet")
        return web.Response(body=text.encode("utf-8"), content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="cases-{guild.id}.csv"', "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ history

    async def history(self, request: web.Request) -> web.Response:
        kind = request.query.get("kind", "")
        kind = kind if kind in more.KIND_LABELS else ""
        number = as_int(request.query.get("page", "1")) or 1
        number = max(1, min(number, 100000))
        rows = await self.bot.db.history_list(more.HISTORY_PAGE, (number - 1) * more.HISTORY_PAGE, kind or None)
        total = await self.bot.db.history_count(kind or None)
        return self._page(request, more.history_page, rows, total, number, kind)

    # ------------------------------------------------------------------ health

    async def health(self, request: web.Request) -> web.Response:
        key = request.query.get("range", "24h")
        key = key if key in {k for k, _, _ in more.RANGES} else "24h"
        seconds = next(s for k, _, s in more.RANGES if k == key)
        now = time.time()
        samples = await self.bot.db.samples_since(int(now - seconds))
        errors = await self.bot.db.errors_recent(15)
        timing = self.bot.get_cog("Timing")
        if timing is not None:
            await timing.flush()  # the newest numbers are still in memory
        timings = await self.bot.db.stats_since(int(now // 86400) - (more.TIMING_DAYS - 1))
        view = more.HealthView(key, now, samples, errors, sampling=self.bot.get_cog("Sampler") is not None, timings=timings, timing_days=more.TIMING_DAYS)
        return self._page(request, more.health_page, view)

    # ------------------------------------------------------------------ backups and restore

    def _backups(self) -> tuple[Path | None, list[str]]:
        ops = self.bot.get_cog("Ops")
        folder = ops.backup_dir() if ops else None
        return folder, (ops._listing(folder) if ops else [])

    def _database_path(self) -> str:
        return getattr(self.bot.config, "database_path", "") or ""

    def _can_restore(self) -> tuple[bool, str]:
        if restore.staged_path(self._database_path()) is None:
            return False, "The database isn't a file on disk, so there is nothing to put a backup into."
        if self.job is not None and self.job.running:
            return False, "An update is running."
        watchdog = self.bot.get_cog("Watchdog")
        if watchdog is None or not getattr(watchdog, "supervised", False):
            return False, ("Putting a backup back needs the bot to run as the Raspberry Pi service, because the bot has to restart to do it and "
                           "the service is what starts it again. This copy was started by hand: stop the bot, copy the backup over data/modbot.db "
                           "(delete modbot.db-wal and modbot.db-shm next to it), and start the bot again.")
        if getattr(watchdog, "restart_requested", False):
            return False, "The bot is already restarting."
        return True, ""

    def _safe_name(self, name: str) -> tuple[Path, str] | None:
        """The backup file for a name that came from the address bar: only a name that is really in the backup folder is accepted."""
        folder, names = self._backups()
        if folder is None or name not in names or ops_engine.parse_backup_name(name) is None:
            return None
        return folder / name, name

    async def backups(self, request: web.Request) -> web.Response:
        folder, names = self._backups()
        lines = []
        for name in names:
            try:
                size = ops_engine.human_bytes((folder / name).stat().st_size)  # type: ignore[operator]
            except OSError:
                size = "?"
            lines.append(more.BackupLine(name, ops_engine.parse_backup_name(name), size))
        allowed, note = self._can_restore()
        database = self._database_path()
        safety = sorted(p.name for p in Path(database).resolve().parent.glob(restore.SAFETY_PREFIX + "*.db")) if folder is not None else []
        ops = self.bot.get_cog("Ops")
        dm_on, dm_note = None, ""
        if ops is not None:
            state = await ops.dm_state()
            dm_on = bool(state["on"])
            if state.get("sent_at"):
                dm_note = f"Last updated {ops_engine.ago(time.time() - float(state['sent_at']))} ({state.get('name', 'a backup')})."
        view = more.BackupsView(lines, allowed, note, waiting="The backup you chose" if restore.is_pending(database) else "", folder_ok=folder is not None,
                                safety_copies=safety, dm_on=dm_on, dm_note=dm_note)
        return self._page(request, more.backups_page, view)

    async def backup_dm(self, request: web.Request) -> web.Response:
        ops = self.bot.get_cog("Ops")
        if ops is None:
            self._flash(request, "error", "The backup part of the bot isn't loaded.")
            raise Redirect("/backups")
        on = request["form"].get("on", "") == "1"
        await ops.set_dm(on)
        await self.note(request, "backup", f"Backup message to the owner: {'on' if on else 'off'}")
        self._flash(request, "ok", "From tonight the newest backup is sent to you in one private message that is edited every night." if on
                    else "The nightly backup is no longer sent to you.")
        raise Redirect("/backups")

    async def backup_download_named(self, request: web.Request) -> web.StreamResponse:
        found = self._safe_name(request.query.get("name", ""))
        if found is None or not os.path.isfile(found[0]):
            self._flash(request, "error", "There is no such backup.")
            raise Redirect("/backups")
        await self.note(request, "download", f"Downloaded the backup {found[1]}")
        log.info("The backup %s is being downloaded from the dashboard.", found[1])
        return web.FileResponse(found[0], headers={"Content-Disposition": f'attachment; filename="{found[1]}"', "Cache-Control": "no-store"})

    async def restore_form(self, request: web.Request) -> web.Response:
        found = self._safe_name(request.query.get("name", ""))
        allowed, note = self._can_restore()
        if found is None:
            self._flash(request, "error", "There is no such backup.")
            raise Redirect("/backups")
        if not allowed:
            self._flash(request, "error", note)
            raise Redirect("/backups")
        return self._page(request, more.restore_page, found[1], ops_engine.parse_backup_name(found[1]))

    async def restore_submit(self, request: web.Request) -> web.Response:
        found = self._safe_name(request.query.get("name", "") or request["form"].get("name", ""))
        allowed, note = self._can_restore()
        if found is None:
            self._flash(request, "error", "There is no such backup.")
            raise Redirect("/backups")
        if not allowed:
            self._flash(request, "error", note)
            raise Redirect("/backups")
        if request["form"].get("confirm", "").strip() != RESTORE_WORD:
            self._flash(request, "error", f"Nothing was changed: you have to type {RESTORE_WORD} to confirm.")
            raise Redirect(f"/backups/restore?name={found[1]}")
        database = self._database_path()
        try:
            restore.stage(database, found[0])  # first, so that the backup being copied can't be tidied away by the one made next
        except restore.RestoreError as error:
            self._flash(request, "error", str(error))
            raise Redirect("/backups") from None
        try:
            await self._backup_for_update()  # a backup of the data as it is now (the same step the updater uses)
        except Exception as error:
            restore.cancel(database)
            self._flash(request, "error", f"Nothing was changed: the safety backup of the current data didn't work ({error}).")
            raise Redirect("/backups") from None
        log.warning("The backup %s will be put back as the database: restarting the bot (from the dashboard).", found[1])
        await self.note(request, "restore", f"Put the backup {found[1]} back as the database (the bot restarts)")
        self._schedule_restart("a backup was put back from the dashboard")
        raise Redirect("/restarting")

    async def restore_cancel(self, request: web.Request) -> web.Response:
        if restore.cancel(self._database_path()):
            await self.note(request, "restore", "Cancelled the backup that was waiting to be put back")
            self._flash(request, "ok", "Cancelled. The database stays as it is.")
        raise Redirect("/backups")

    # ------------------------------------------------------------------ music

    def _players(self) -> list[Any]:
        cog = self.bot.get_cog("Music")
        if cog is None:
            return []
        return sorted((p for p in cog.players.values() if not p.closed), key=lambda p: p.guild.name.casefold())

    async def music(self, request: web.Request) -> web.Response:
        guilds = []
        for player in self._players():
            current = player.queue.current
            voice = player.voice
            channel = getattr(getattr(voice, "channel", None), "name", "") if voice is not None else ""
            guilds.append(more.MusicGuild(
                id=player.guild.id, name=player.guild.name, title=current.label() if current else "", requester=current.requester_name if current else "",
                paused=player.paused, volume=player.volume, loop=LOOP_LABELS.get(player.queue.loop, ""),
                elapsed=format_duration(player.watch.seconds()), length=format_duration(current.duration) if current else "",
                queue=[t.label() for t in player.queue.pending[:QUEUE_SHOWN]], queue_total=len(player.queue.pending), channel=channel))
        return self._page(request, more.music_page, guilds)

    async def music_action(self, request: web.Request) -> web.Response:
        guild_id = as_int(request.match_info["guild_id"])
        action = request.match_info["action"]
        if action not in MUSIC_ACTIONS:
            raise web.HTTPNotFound()
        cog = self.bot.get_cog("Music")
        player = cog.players.get(guild_id) if cog is not None and guild_id is not None else None
        if player is None or player.closed:
            self._flash(request, "error", "Nothing is playing there any more.")
            raise Redirect("/music")
        text = ""
        try:
            if action == "pause":
                player.pause()
                text = "Paused"
            elif action == "resume":
                player.resume()
                text = "Resumed"
            elif action == "skip":
                track = player.skip()
                text = f"Skipped {track.label()}"
            elif action == "stop":
                await player.close()
                text = "Stopped the music and made the bot leave"
            else:
                await cog._set_volume(player, clamp_volume(player.volume + (VOLUME_STEP if action == "louder" else -VOLUME_STEP)))
                text = f"Volume {player.volume}%"
            if action in ("pause", "resume"):
                await player.refresh()
        except ModError as error:
            self._flash(request, "error", str(error))
            raise Redirect("/music") from None
        except Exception:
            log.exception("The dashboard couldn't %s the music in server %s", action, guild_id)
            self._flash(request, "error", "That didn't work. The Log page has the details.")
            raise Redirect("/music") from None
        await self.note(request, "music", f"{text} in {player.guild.name}")
        self._flash(request, "ok", f"{text}.")
        raise Redirect("/music")
