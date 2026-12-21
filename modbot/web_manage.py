"""The dashboard's version-12 pages and what they do: the role menu and live alerts. `ManageRoutes` is mixed into `Dashboard` (web.py), which
provides the gate every request goes through, the page frame, the flash messages and the History notes."""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import discord
from aiohttp import web

from . import notify_engine as engine
from . import ranks, xp_engine
from . import web_engine as w
from . import web_pages_manage as pages
from .cogs.selfroles import DEFAULT_ROLES, MAX_ROLES, SELFROLES_KEY, risky_permissions
from .freegames_engine import FREEGAMES_KEY
from .utils import ModError, require_postable
from .web_http import Redirect, as_int
from .web_settings import Context

if TYPE_CHECKING:
    from .bot import ModBot

log = logging.getLogger(__name__)

LABEL_MAX, EMOJI_MAX, ABOUT_MAX = 60, 40, 80  # the same limits the slash command has
MEMBER_HITS = 25  # matches the member search shows
MEMBER_CASES = 10  # cases the member page lists (the case browser has all of them)


def plain(text: str) -> str:
    """Discord's bold and code marks mean nothing on a web page."""
    return str(text).replace("**", "").replace("`", "")


class ManageRoutes:
    bot: "ModBot"

    def add_manage_routes(self, router: web.UrlDispatcher) -> None:
        router.add_get("/servers/{guild_id}/roles", self.menu_page)
        router.add_post("/servers/{guild_id}/roles/setup", self.menu_setup)
        router.add_post("/servers/{guild_id}/roles/redraw", self.menu_redraw)
        router.add_post("/servers/{guild_id}/roles/add", self.menu_add)
        router.add_post("/servers/{guild_id}/roles/remove", self.menu_remove)
        router.add_get("/servers/{guild_id}/alerts", self.live_page)
        router.add_post("/servers/{guild_id}/alerts/setup", self.live_setup)
        router.add_post("/servers/{guild_id}/alerts/add", self.live_add)
        router.add_post("/servers/{guild_id}/alerts/remove", self.live_remove)
        router.add_get("/servers/{guild_id}/invites", self.invites_view)
        router.add_get("/servers/{guild_id}/members", self.members_search)
        router.add_get("/servers/{guild_id}/members/{user_id}", self.member_profile)

    # ------------------------------------------------------------------ small helpers

    def _cog_or_back(self, request: web.Request, name: str, back: str) -> Any:
        cog = self.bot.get_cog(name)
        if cog is None:
            self._flash(request, "error", "That part of the bot isn't loaded.")
            raise Redirect(back)
        return cog

    async def _done(self, request: web.Request, guild: Any, back: str, what: str, text: str, kind: str = "ok") -> None:
        """Write the change into History, tell the person, and go back to the page."""
        await self.note(request, "settings", f"{guild.name}: {what}")
        self._flash(request, kind, text)
        raise Redirect(back)

    def _failed(self, request: web.Request, back: str, text: str) -> None:
        self._flash(request, "error", text)
        raise Redirect(back)

    def _crashed(self, request: web.Request, back: str, what: str, guild: Any) -> None:
        log.exception("The dashboard couldn't %s in server %s", what, guild.id)
        self._failed(request, back, "That didn't work: something went wrong. The Log page has the details.")

    # ------------------------------------------------------------------ the role menu

    async def _menu_view(self, guild: Any) -> pages.RolesView:
        ctx = Context(self.bot, guild)
        config = await self.bot.db.get_json(guild.id, SELFROLES_KEY)
        starter = ", ".join(name for name, *_ in DEFAULT_ROLES)
        channels = [(cid, name) for cid, name, _ in ctx.channels()]
        if not config:
            return pages.RolesView(guild.id, guild.name, False, channels=channels, limit=MAX_ROLES, starter_roles=starter)
        home = guild.get_channel(config.get("channel_id") or 0)
        lines = []
        for entry in config.get("roles", []):
            role = guild.get_role(entry["role_id"])
            lines.append(pages.RoleLine(entry["role_id"], role.name if role else f"role {entry['role_id']}", entry.get("label") or "",
                                        entry.get("emoji") or "", entry.get("description") or "", gone=role is None))
        taken = {entry["role_id"] for entry in config.get("roles", [])}
        protected = await ranks.protected_role_ids(self.bot.db, guild.id)
        top = guild.me.top_role
        addable = []
        for role_id, name in ctx.roles():
            role = guild.get_role(role_id)
            if role is None or role_id in taken or role_id in protected or risky_permissions(role) or role >= top:
                continue
            addable.append((role_id, name))
        return pages.RolesView(guild.id, guild.name, True, channel=f"#{home.name}" if home else "", lines=lines, addable=addable,
                               channels=channels, limit=MAX_ROLES, starter_roles=starter)

    async def menu_page(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        return self._page(request, pages.roles_page, await self._menu_view(guild))

    async def menu_setup(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/roles"
        cog = self._cog_or_back(request, "SelfRoles", back)
        ctx = Context(self.bot, guild)
        channel = None
        try:
            channel_id = w.form_id(request["form"], "channel", ctx.channel_ids(), "Channel for the menu")
            if channel_id:
                channel = guild.get_channel(channel_id)
                require_postable(channel)
        except w.FormError as error:
            self._failed(request, back, str(error))
        except ModError as error:
            self._failed(request, back, plain(error))
        free_games = await self.bot.db.get_json(guild.id, FREEGAMES_KEY) or {}
        try:
            channel, created, problems = await cog.configure(guild, channel, extra_role=guild.get_role(free_games.get("role_id") or 0))
        except (discord.HTTPException, ModError) as error:
            self._failed(request, back, f"Discord wouldn't let me do that ({plain(getattr(error, 'text', '') or error)}). Check the bot's permissions: it needs Manage Channels and Manage Roles.")
        except Exception:
            self._crashed(request, back, "set up the role menu", guild)
        for problem in problems:
            self._flash(request, "warn", plain(problem))
        await self._done(request, guild, back, "role menu set up", f"The role menu is in #{channel.name}" + (" (I made the channel)." if created else "."))

    async def menu_redraw(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/roles"
        cog = self._cog_or_back(request, "SelfRoles", back)
        try:
            drawn = await cog.refresh_panel(guild)
        except discord.HTTPException as error:
            self._failed(request, back, f"Discord wouldn't let me redraw the menu ({plain(getattr(error, 'text', '') or error)}).")
        except Exception:
            self._crashed(request, back, "redraw the role menu", guild)
        if not drawn:
            self._failed(request, back, "There is no menu to redraw: set the menu up first.")
        await self._done(request, guild, back, "role menu drawn again", "The menu was drawn again.")

    async def menu_add(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/roles"
        cog = self._cog_or_back(request, "SelfRoles", back)
        form = request["form"]
        try:
            role_id = w.form_id(form, "role", Context(self.bot, guild).role_ids(), "Role")
            if not role_id:
                raise w.FormError("Role: pick the role to add.")
            label = w.form_text(form, "label", LABEL_MAX, "Shown as")
            emoji = w.form_text(form, "emoji", EMOJI_MAX, "Emoji")
            about = w.form_text(form, "description", ABOUT_MAX, "About")
        except w.FormError as error:
            self._failed(request, back, str(error))
        role = guild.get_role(role_id)
        actor = SimpleNamespace(id=guild.owner_id, top_role=None)  # the person at the website acts with the owner's rights
        try:
            warning = await cog.add_role(guild, actor, role, label or None, emoji or None, about or None)
        except ModError as error:
            self._failed(request, back, plain(error))
        except Exception:
            self._crashed(request, back, "add a role to the menu", guild)
        if warning:
            self._failed(request, back, warning)
        await self._done(request, guild, back, f"role menu: added {role.name}", f"{role.name} is in the role menu.")

    async def menu_remove(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/roles"
        cog = self._cog_or_back(request, "SelfRoles", back)
        role_id = as_int(str(request["form"].get("role", "")))
        if role_id is None:
            self._failed(request, back, "Pick a role to remove.")
        role = guild.get_role(role_id)
        try:
            await cog.remove_role(guild, role_id)
        except ModError as error:
            self._failed(request, back, plain(error))
        except discord.HTTPException as error:
            await self.note(request, "settings", f"{guild.name}: role menu: removed role {role_id}")
            self._flash(request, "warn", f"The role is out of the list, but Discord wouldn't let me redraw the menu ({plain(getattr(error, 'text', '') or error)}). Try “Draw the menu again”.")
            raise Redirect(back) from None
        except Exception:
            self._crashed(request, back, "remove a role from the menu", guild)
        name = role.name if role else f"role {role_id}"
        await self._done(request, guild, back, f"role menu: removed {name}", f"{name} is no longer in the menu. Members keep the role.")

    # ------------------------------------------------------------------ live alerts

    def _live_checks(self, guild: Any, cog: Any, config: dict[str, Any]) -> list[tuple[str, str, str]]:
        checks: list[tuple[str, str, str]] = []
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            checks.append(("bad", "Alerts channel", "missing. Press “Repair the channel and the role”."))
        else:
            mine = channel.permissions_for(guild.me)
            missing = [name for name, ok in (("View Channel", mine.view_channel), ("Send Messages", mine.send_messages), ("Embed Links", mine.embed_links)) if not ok]
            if missing:
                checks.append(("bad", "Alerts channel", f"#{channel.name}: the bot is missing {', '.join(missing)} there."))
            else:
                checks.append(("ok", "Alerts channel", f"#{channel.name}"))
            role = guild.get_role(config.get("role_id") or 0)
            if role is None:
                checks.append(("warn", "Ping role", "missing. Press “Repair the channel and the role”."))
            elif not role.mentionable and not mine.mention_everyone and not guild.me.guild_permissions.manage_roles:
                checks.append(("warn", "Ping role", f"{role.name} exists, but the bot can't ping it (it needs Mention Everyone or Manage Roles)."))
            else:
                checks.append(("ok", "Ping role", role.name))
        for what, ok, detail in cog.sources.capabilities():
            checks.append(("ok" if ok else "warn", what, detail))
        if cog.last_cycle:
            from datetime import datetime

            when, answered, asked = cog.last_cycle
            checks.append(("ok", "Last check", f"{datetime.fromtimestamp(when).strftime('%b %d, %H:%M')}, {answered} of {asked} creators answered"))
        else:
            checks.append(("ok", "Last check", "none yet (they happen every few minutes once someone is followed)"))
        return checks

    async def live_page(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = "/servers"
        cog = self._cog_or_back(request, "Notify", back)
        config = await cog.config(guild.id)
        platforms = [(key, f"{name} ({'uploads and live' if key == 'youtube' else 'live'})") for key, name in engine.NAMES.items()]
        if not config or not config.get("channel_id"):
            view = pages.AlertsView(guild.id, guild.name, False, limit=engine.MAX_FEEDS, platforms=platforms)
        else:
            feeds = [pages.FeedLine(engine.feed_id(f["platform"], f["key"]), engine.ICONS.get(f["platform"], "•"), engine.NAMES.get(f["platform"], f["platform"]),
                                    str(f.get("name") or f["key"]), engine.feed_url(f), bool(f.get("live_id"))) for f in config.get("feeds", [])]
            view = pages.AlertsView(guild.id, guild.name, True, checks=self._live_checks(guild, cog, config), feeds=feeds, limit=engine.MAX_FEEDS, platforms=platforms)
        return self._page(request, pages.alerts_page, view)

    async def live_setup(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/alerts"
        cog = self._cog_or_back(request, "Notify", back)
        try:
            channel, created, problems = await cog.configure(guild)
        except (discord.HTTPException, ModError) as error:
            self._failed(request, back, f"Discord wouldn't let me do that ({plain(getattr(error, 'text', '') or error)}). Check the bot's permissions: it needs Manage Channels and Manage Roles.")
        except Exception:
            self._crashed(request, back, "set up live alerts", guild)
        for problem in problems:
            self._flash(request, "warn", plain(problem))
        await self._done(request, guild, back, "live alerts set up", f"Live alerts are in #{channel.name}" + (" (I made the channel)." if created else "."))

    async def live_add(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/alerts"
        cog = self._cog_or_back(request, "Notify", back)
        form = request["form"]
        platform = str(form.get("platform", ""))
        try:
            text = w.form_text(form, "creator", 200, "Their name or link")
            if platform not in engine.NAMES:
                raise w.FormError("Where: pick YouTube, Twitch or Kick.")
            if not text:
                raise w.FormError("Their name or link: type who to follow.")
        except w.FormError as error:
            self._failed(request, back, str(error))
        try:
            message = await cog.add_feed(guild, platform, text)
        except ModError as error:
            self._failed(request, back, plain(error))
        except Exception:
            self._crashed(request, back, "follow a creator", guild)
        await self._done(request, guild, back, f"live alerts: followed {text}", plain(message).replace("✅ ", "").strip().replace("\n", " "))

    async def live_remove(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/alerts"
        cog = self._cog_or_back(request, "Notify", back)
        creator = w.form_text(request["form"], "creator", 200, "Creator") if request["form"].get("creator") else ""
        if not creator:
            self._failed(request, back, "Pick who to stop following.")
        try:
            message = await cog.remove_feed(guild, creator)
        except ModError as error:
            self._failed(request, back, plain(error))
        except Exception:
            self._crashed(request, back, "stop following a creator", guild)
        await self._done(request, guild, back, f"live alerts: stopped following {creator}", plain(message).replace("✅ ", "").strip())

    # ------------------------------------------------------------------ names

    def _name_of(self, guild: Any, user_id: int) -> str:
        """A person's name for a table: their name here, else what the bot remembers of the account, else "user 123"."""
        member = guild.get_member(user_id)
        if member is not None:
            return member.display_name
        user = self.bot.get_user(user_id)
        return getattr(user, "name", None) or f"user {user_id}"

    # ------------------------------------------------------------------ invites

    async def invites_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        cog = self.bot.get_cog("Invites")
        if cog is None:
            return self._page(request, pages.invites_page, pages.InvitesView(guild.id, guild.name, False, False, loaded=False))
        db = self.bot.db
        month = await db.invite_top_inviters(guild.id, since=int(time.time()) - 30 * 86400)
        ever = await db.invite_top_inviters(guild.id)
        recent = [pages.JoinLine(r["user_id"], self._name_of(guild, r["user_id"]), r["inviter_id"], self._name_of(guild, r["inviter_id"]) if r["inviter_id"] else "",
                                 r["code"], bool(r["certain"]), r["joined_at"]) for r in await db.invite_joins_recent(guild.id, 25)]
        view = pages.InvitesView(guild.id, guild.name, (await cog.config(guild.id))["enabled"], cog.can_look(guild),
                                 month=[(r["inviter_id"], self._name_of(guild, r["inviter_id"]), r["joins"]) for r in month],
                                 ever=[(r["inviter_id"], self._name_of(guild, r["inviter_id"]), r["joins"]) for r in ever],
                                 recent=recent, total=await db.invite_joins_count(guild.id))
        return self._page(request, pages.invites_page, view)

    # ------------------------------------------------------------------ one member

    async def members_search(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        query = request.query.get("q", "").strip()[:100]
        if query.isdigit() and 15 <= len(query) < 25:
            raise Redirect(f"/servers/{guild.id}/members/{int(query)}")  # an ID goes straight to the page
        hits: list[pages.MemberHit] = []
        more = False
        if query:
            needle = query.casefold().lstrip("@")
            found = [m for m in guild.members if needle in m.display_name.casefold() or needle in m.name.casefold() or needle in (getattr(m, "global_name", None) or "").casefold()]
            found.sort(key=lambda m: (not m.display_name.casefold().startswith(needle), m.display_name.casefold()))
            more = len(found) > MEMBER_HITS
            hits = [pages.MemberHit(m.id, f"{m.display_name} (@{m.name})" if m.display_name != m.name else m.name,
                                    int(m.joined_at.timestamp()) if getattr(m, "joined_at", None) else None) for m in found[:MEMBER_HITS]]
        return self._page(request, pages.members_page, pages.MembersView(guild.id, guild.name, query, hits, more, cached=len(guild.members)))

    async def member_profile(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        user_id = as_int(request.match_info["user_id"])
        if user_id is None or user_id < 1 or user_id >= 2 ** 63:
            raise web.HTTPNotFound()
        db = self.bot.db
        member = guild.get_member(user_id)
        user = member or self.bot.get_user(user_id)
        mark = await db.mark_get(guild.id, user_id)
        names_known = [line for line in (mark["names"].split("\n") if mark else []) if line]
        name = ""
        if member is not None:
            name = f"{member.display_name} (@{member.name})" if member.display_name != member.name else member.name
        elif user is not None:
            name = getattr(user, "name", "") or ""
        elif names_known:
            name = names_known[0]
        cases = await db.get_user_cases(guild.id, user_id)
        counts: dict[str, int] = {}
        for case in cases:
            counts[case.action] = counts.get(case.action, 0) + 1
        notes = [(self._name_of(guild, n.moderator_id), n.content, n.created_at) for n in await db.get_notes(guild.id, user_id)]
        xp = await db.xp_get(guild.id, user_id)
        xp_info = None
        if xp is not None:
            xp_info = (xp_engine.level_for_xp(xp.xp), xp.xp, await db.xp_rank(guild.id, user_id), xp.messages)
        shared = await db.netban_get(user_id)
        joined = await db.invite_join_for(guild.id, user_id)
        invite = ""
        if joined is not None:
            if joined["inviter_id"]:
                invite = f"invited by {self._name_of(guild, joined['inviter_id'])} with the invite {joined['code']}" + ("" if joined["certain"] else " (a guess)")
            else:
                invite = "couldn't tell which invite"
        avatar = None
        if user is not None and getattr(user, "avatar", None):
            try:
                avatar = user.avatar.replace(size=128, static_format="png").url
            except Exception:
                avatar = None
        view = pages.MemberView(
            guild.id, guild.name, user_id, name, avatar_url=avatar, in_server=member is not None, is_bot=bool(getattr(user, "bot", False)),
            created=int(user.created_at.timestamp()) if user is not None and getattr(user, "created_at", None) else None,
            joined=int(member.joined_at.timestamp()) if member is not None and getattr(member, "joined_at", None) else None,
            roles=[r.name for r in reversed(getattr(member, "roles", [])) if not r.is_default()] if member is not None else [],
            timed_out=bool(member is not None and getattr(member, "timed_out_until", None) and member.timed_out_until.timestamp() > time.time()),
            counts=counts, warnings=sum(1 for c in cases if c.action == "warn" and c.active),
            cases=[pages.MemberCase(c.case_number, c.action, self._name_of(guild, c.moderator_id), c.reason or "", c.created_at, bool(c.active)) for c in cases[:MEMBER_CASES]],
            notes=notes, appeals=await db.appeals_of(guild.id, user_id), modmail=await db.modmail_of(guild.id, user_id), xp=xp_info,
            coins=await db.eco_peek(guild.id, user_id), invite=invite, banned_on=mark["banned_at"] if mark else None,
            shared_ban=(shared.reason or "no reason given") if shared else "", names_known=names_known if not member else [],
            actions=await self.member_actions_for(guild, member))
        return self._page(request, pages.member_page, view)
