"""The dashboard's version-13 pages and what they do: a server's activity, temporary roles, and the status text. `V13Routes` is mixed
into `Dashboard` (web.py), which provides the gate every request goes through, the page frame, the flash messages and the History notes."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiohttp import web

from . import activity_engine as act
from . import status_engine as status
from . import web_engine as w
from . import web_pages_v13 as pages
from .utils import ModError
from .web_http import Redirect, as_int

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)


class V13Routes:
    bot: "ModBot"

    def add_v13_routes(self, router: web.UrlDispatcher) -> None:
        router.add_get("/servers/{guild_id}/activity", self.activity_view)
        router.add_get("/servers/{guild_id}/temproles", self.temproles_view)
        router.add_post("/servers/{guild_id}/temproles/remove", self.temproles_remove)
        router.add_get("/status", self.status_view)
        router.add_post("/status", self.status_save)

    # ------------------------------------------------------------------ activity

    async def activity_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        key, _, days, per_bar = act.range_for(request.query.get("range"))
        cog = self.bot.get_cog("Activity")
        if cog is None:
            return self._page(request, pages.activity_page, pages.ActivityView(guild.id, guild.name, key, act.summarize([], now=self.clock(), days=days, per_bar=per_bar), loaded=False))
        try:
            await cog.flush()  # the newest numbers are still in memory
        except Exception:
            log.debug("Couldn't save the activity numbers before showing them", exc_info=True)
        now = self.clock()
        rows = await self.bot.db.activity_hours_since(guild.id, act.first_hour_for(now, days))
        summary = act.summarize(rows, now=now, days=days, per_bar=per_bar)
        top = await self.bot.db.activity_top_channels(guild.id, summary.first_day.toordinal(), act.MAX_TOP_CHANNELS)
        channels = []
        for channel_id, messages in act.top_channels(top):
            channel = guild.get_channel_or_thread(channel_id) if hasattr(guild, "get_channel_or_thread") else guild.get_channel(channel_id)
            channels.append((f"#{channel.name}" if channel is not None else "a deleted channel", messages))
        return self._page(request, pages.activity_page, pages.ActivityView(guild.id, guild.name, key, summary, channels))

    # ------------------------------------------------------------------ temporary roles

    async def temproles_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        cog = self.bot.get_cog("TempRoles")
        if cog is None:
            return self._page(request, pages.temproles_page, pages.TempRolesView(guild.id, guild.name, loaded=False))
        lines = []
        for row in await self.bot.db.temp_roles_for_guild(guild.id):
            role = guild.get_role(row["role_id"])
            member = guild.get_member(row["user_id"])
            lines.append(pages.TempRoleLine(
                row["user_id"], self._name_of(guild, row["user_id"]), row["role_id"], role.name if role is not None else f"role {row['role_id']}",
                role is None, row["expires_at"], self._name_of(guild, row["given_by"]) if row["given_by"] else "—", row["reason"], member is not None))
        return self._page(request, pages.temproles_page, pages.TempRolesView(guild.id, guild.name, lines))

    async def temproles_remove(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/temproles"
        cog = self.bot.get_cog("TempRoles")
        if cog is None:
            self._flash(request, "error", "That part of the bot isn't loaded.")
            raise Redirect(back)
        form = request["form"]
        user_id, role_id = as_int(str(form.get("user", ""))), as_int(str(form.get("role", "")))
        if not user_id or not role_id:
            self._flash(request, "error", "Pick which temporary role to take away.")
            raise Redirect(back)
        try:
            text = await cog.end_now(guild, user_id, role_id)
        except ModError as error:
            self._flash(request, "error", str(error))
            raise Redirect(back) from None
        except Exception:
            log.exception("The dashboard couldn't end a temporary role in server %s", guild.id)
            self._flash(request, "error", "That didn't work: something went wrong. The Log page has the details.")
            raise Redirect(back) from None
        await self.note(request, "temprole", f"{guild.name}: ended a temporary role early", f"member {user_id}, role {role_id}")
        self._flash(request, "ok", text)
        raise Redirect(back)

    # ------------------------------------------------------------------ the status text

    def _status_view(self, config: status.StatusConfig, values: dict[str, str] | None = None) -> pages.StatusView:
        cog = self.bot.get_cog("Status")
        activity = getattr(self.bot, "activity", None)
        showing = f"{status.kind_word(config.kind)} {activity.name}" if activity is not None and getattr(activity, "name", None) else "nothing yet"
        if activity is not None and getattr(activity, "name", None) and cog is not None and cog.applied is not None:
            showing = f"{status.kind_word(cog.applied[0])} {cog.applied[1]}"
        preview = []
        if config.rotating and cog is not None:
            guilds = list(self.bot.guilds)
            members = sum(getattr(g, "member_count", 0) or 0 for g in guilds)
            from .cogs.status import clock_text

            preview = [status.render(m, servers=len(guilds), members=members, clock=clock_text()) for m in config.messages]
        typos = status.unknown_placeholders(config.messages)
        return pages.StatusView(config, showing, values or {}, preview, typos)

    async def status_view(self, request: web.Request) -> web.Response:
        cog = self.bot.get_cog("Status")
        config = await cog.load() if cog is not None else status.normalize(await self.bot.db.get_json(0, status.STATUS_KEY))
        return self._page(request, pages.status_page, self._status_view(config))

    async def status_save(self, request: web.Request) -> web.Response:
        cog = self.bot.get_cog("Status")
        form = request["form"]
        typed = {"enabled": "on" if w.form_bool(form, "enabled") else "", "kind": str(form.get("kind", "")), "seconds": str(form.get("seconds", "")),
                 "messages": str(form.get("messages", ""))}
        old = status.normalize(await self.bot.db.get_json(0, status.STATUS_KEY))
        try:
            kind = w.form_choice(form, "kind", [k for k, _ in status.KINDS], "Show it as")
            seconds = status.parse_seconds(form.get("seconds", ""))
            messages = status.parse_messages(str(form.get("messages", "")))
            enabled = w.form_bool(form, "enabled")
            if enabled and not messages:
                raise status.StatusError("Rotate through my messages is on, but there are no messages. Type at least one, or switch it off.")
        except (w.FormError, status.StatusError) as error:
            self._flash(request, "error", str(error))
            return self._page(request, pages.status_page, self._status_view(old, typed), status=400)
        new = status.StatusConfig(enabled, kind, seconds, messages)
        try:
            if cog is not None:
                await cog.save(new)
            else:
                await self.bot.db.set_json(0, status.STATUS_KEY, new.to_json())
        except Exception:
            log.exception("The dashboard couldn't save the status text")
            self._flash(request, "error", "That didn't work: something went wrong. The Log page has the details.")
            return self._page(request, pages.status_page, self._status_view(old, typed), status=500)
        detail = f"before: {_describe(old)}\nafter: {_describe(new)}"
        await self.note(request, "status", "Status text changed", detail)
        if cog is None:
            self._flash(request, "warn", "Saved, but the part of the bot that changes the status isn't loaded, so nothing will change.")
        elif new.rotating:
            self._flash(request, "ok", f"Saved. The bot now goes through {len(messages)} message{'s' if len(messages) != 1 else ''}, one every {seconds} seconds.")
        else:
            self._flash(request, "ok", "Saved. The bot shows its usual status text.")
        raise Redirect("/status")


def _describe(config: status.StatusConfig) -> str:
    if not config.rotating:
        return "off (usual text)" if not config.enabled else "on, no messages"
    return f"{status.kind_word(config.kind)}, every {config.seconds}s: " + " | ".join(config.messages)

