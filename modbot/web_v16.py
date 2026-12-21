"""The dashboard's version-16 pages and what they do. `V16Routes` is mixed into `Dashboard` (web.py), which provides the gate
every request goes through, the page frame, the flash messages and the History notes."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any

import discord
from aiohttp import web

from . import compose, poll_engine
from . import web_engine as w
from . import web_pages_v16 as pages
from .actions import action_label
from .checkup import check_guild
from .cogs.giveaways import MAX_ACTIVE, MAX_SECONDS, MIN_SECONDS
from .cogs.mute import MUTE_KEY
from .helpers import parse_ticket_topic
from .settings_copy import CHOICES, copy_settings
from .utils import ModError, parse_duration, require_postable
from .web_http import Redirect, as_int
from .web_settings import Context

if TYPE_CHECKING:
    from .bot import ModBot

MEMBER_ACTIONS = ("warn", "timeout", "untimeout", "mute", "unmute", "note")
DASHBOARD = " (from the dashboard)"
_LINK = re.compile(r"^\s*<?https://(?:\w+\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)>?\s*$")


def _plain(text: Any) -> str:
    return str(text).replace("**", "").replace("`", "")


def _refused(error: discord.HTTPException) -> str:
    return f"Discord refused: {getattr(error, 'text', '') or error}"


class V16Routes:
    bot: "ModBot"

    def add_v16_routes(self, router: web.UrlDispatcher) -> None:
        base = "/servers/{guild_id}"
        router.add_post(base + "/members/{user_id}/{action}", self.member_action)
        router.add_get(base + "/messages", self.messages_view)
        router.add_post(base + "/messages", self.messages_send)
        router.add_post(base + "/messages/edit", self.messages_edit)
        router.add_post(base + "/messages/cancel", self.messages_cancel)
        router.add_get(base + "/giveaways", self.events_view)
        router.add_post(base + "/giveaways/start", self.giveaway_start)
        router.add_post(base + "/giveaways/{number}/{action}", self.giveaway_action)
        router.add_post(base + "/polls/start", self.poll_start)
        router.add_post(base + "/polls/{number}/close", self.poll_close)
        router.add_get(base + "/tickets", self.tickets_view)
        router.add_get(base + "/tickets/{number}.txt", self.ticket_download)
        router.add_get(base + "/tickets/{number}", self.ticket_read)
        router.add_get(base + "/broken", self.broken_view)
        router.add_get(base + "/copy", self.copy_view)
        router.add_post(base + "/copy", self.copy_run)

    def _number(self, request: web.Request, name: str = "number") -> int:
        value = as_int(request.match_info[name])
        if value is None or value < 1 or value >= 2 ** 63:
            raise web.HTTPNotFound()
        return value

    def _say_back(self, request: web.Request, back: str, text: str, kind: str = "error") -> None:
        self._flash(request, kind, text)
        raise Redirect(back)

    # ------------------------------------------------------------------ actions on a member

    async def member_actions_for(self, guild: Any, member: Any) -> pages.MemberActions:
        """What can be done to this person right now, and why not when it can't."""
        keys = ("warn", "timeout", "mute")
        if member is None:
            return pages.MemberActions(dict.fromkeys(keys, "They aren't in the server."))
        me = guild.me
        if member.bot:
            return pages.MemberActions(dict.fromkeys(keys, "Bots can't be warned or muted from here."))
        if member.id == guild.owner_id:
            return pages.MemberActions(dict.fromkeys(keys, "The server owner can't be moderated."))
        actions = pages.MemberActions()
        higher = member.top_role >= me.top_role
        above = "Their highest role is equal to or above the bot's, so Discord won't let it act on them."
        if not me.guild_permissions.moderate_members:
            actions.blocked["timeout"] = "The bot needs the Time Out Members permission."
        elif member.guild_permissions.administrator:
            actions.blocked["timeout"] = "Discord doesn't allow timing out administrators."
        elif higher:
            actions.blocked["timeout"] = above
        until = getattr(member, "timed_out_until", None)
        actions.timed_out = bool(until and until.timestamp() > time.time())
        stored = await self.bot.db.get_json(guild.id, MUTE_KEY) or {}
        role = guild.get_role(stored.get("role_id") or 0)
        if not me.guild_permissions.manage_roles:
            actions.blocked["mute"] = "The bot needs the Manage Roles permission."
        elif role is None:
            actions.blocked["mute"] = "There is no Muted role yet. Run /muterole setup in Discord first."
        elif role >= me.top_role:
            actions.blocked["mute"] = "The Muted role is above the bot's own role."
        elif higher:
            actions.blocked["mute"] = above
        actions.muted = bool((role is not None and role in member.roles)
                             or await self.bot.db.get_active_mute(guild.id, member.id, int(time.time())))
        return actions

    async def member_action(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        user_id = self._number(request, "user_id")
        action = request.match_info["action"]
        if action not in MEMBER_ACTIONS:
            raise web.HTTPNotFound()
        back = f"/servers/{guild.id}/members/{user_id}"
        form = request["form"]
        member = guild.get_member(user_id)
        who = member.display_name if member is not None else f"user {user_id}"
        try:
            reason = w.form_text(form, "reason", 400, "Reason")
            if action == "note":
                text = w.form_text(form, "text", 1000, "Note")
                if not text:
                    raise w.FormError("Note: write something first.")
                await self.bot.db.add_note(guild.id, user_id, guild.me.id, text)
                await self.note(request, "moderation", f"{guild.name}: note added for {who}", text)
                self._say_back(request, back, "The note is saved.", "ok")
            state = await self.member_actions_for(guild, member)
            why = state.blocked.get({"untimeout": "timeout", "unmute": "mute"}.get(action, action), "")
            if why:
                raise w.FormError(why)
            if action == "warn" and not reason:
                raise w.FormError("Reason: say why they are being warned.")
            seconds = 0
            if action in ("timeout", "mute"):
                seconds = int(w.form_choice(form, "seconds", [value for value, _ in pages.DURATIONS], "For how long"))
        except w.FormError as error:
            self._say_back(request, back, str(error))
        said = (reason or "No reason given") + DASHBOARD
        actions, me = self.bot.actions, guild.me
        try:
            if action == "warn":
                result = await actions.warn(guild, member, me, said)
            elif action == "timeout":
                result = await actions.timeout(guild, member, me, said, seconds)
            elif action == "untimeout":
                result = await actions.untimeout(guild, member, me, said)
            else:
                stored = await self.bot.db.get_json(guild.id, MUTE_KEY) or {}
                role = guild.get_role(stored.get("role_id") or 0)
                if role is None:
                    self._say_back(request, back, "There is no Muted role any more.")
                if action == "mute":
                    result = await actions.mute(guild, member, me, said, seconds, role)
                else:
                    result = await actions.unmute(guild, member, me, said, role)
        except discord.HTTPException as error:
            self._say_back(request, back, _refused(error))
        label = action_label(action)
        text = f"{label}: case #{result.case.case_number} for {who}."
        if result.dm_sent is True:
            text += " They were told by private message."
        elif result.dm_sent is False:
            text += " They couldn't be told (their private messages are closed)."
        if result.auto_case is not None:
            text += f" Their warnings reached a limit, so this also happened: {action_label(result.auto_case.action)}."
        await self.note(request, "moderation", f"{guild.name}: {action} {who} (case #{result.case.case_number})", reason)
        self._say_back(request, back, text, "ok")

    # ------------------------------------------------------------------ messages

    def _channel_name(self, guild: Any, channel_id: int) -> str:
        channel = guild.get_channel(channel_id)
        return f"#{channel.name}" if channel is not None else "(deleted channel)"

    async def _messages(self, guild: Any, **shown: Any) -> pages.MessagesView:
        ctx = Context(self.bot, guild)
        view = pages.MessagesView(guild.id, guild.name, channels=[(cid, f"#{name}") for cid, name, _ in ctx.channels()],
                                  roles=[(rid, f"@{name}") for rid, name in ctx.roles()], **shown)

        def row(item: Any) -> pages.PostRow:
            link = ""
            if item["state"] == "sent" and item["message_id"]:
                link = f"https://discord.com/channels/{guild.id}/{item['channel_id']}/{item['message_id']}"
            return pages.PostRow(item["id"], self._channel_name(guild, item["channel_id"]),
                                 compose.summary(compose.loads(item["data"])), item["send_at"], item["state"], item["note"], link)

        view.waiting = [row(item) for item in await self.bot.db.web_post_waiting(guild.id)]
        view.recent = [row(item) for item in await self.bot.db.web_post_recent(guild.id)]
        return view

    def _preview(self, guild: Any, draft: dict[str, Any]) -> pages.Preview:
        content = compose.full_content(draft)
        for role_id, name in Context(self.bot, guild).roles():
            content = content.replace(f"<@&{role_id}>", f"@{name}")
        return pages.Preview(content, draft.get("title", ""), draft.get("text", ""), f"#{compose.color_of(draft):06X}",
                             draft.get("image", ""), draft.get("footer", ""), compose.has_box(draft))

    async def _editable(self, guild: Any, channel_id: int, message_id: int) -> Any:
        """The message, if it is one the dashboard may change. Raises FormError saying why not."""
        channel = guild.get_channel_or_thread(channel_id)
        if channel is None or not hasattr(channel, "fetch_message"):
            raise w.FormError("I can't find that channel in this server.")
        try:
            message = await channel.fetch_message(message_id)
        except discord.HTTPException:
            raise w.FormError("I couldn't read that message. It may be deleted, or the bot can't see the channel.") from None
        if message.author.id != guild.me.id:
            raise w.FormError("That message wasn't posted by the bot, so it can't be changed.")
        if message.components:
            raise w.FormError("That message has buttons or a menu that belong to a feature of the bot, so it isn't edited here.")
        if getattr(message, "poll", None) is not None:
            raise w.FormError("A poll can't be edited.")
        if len([embed for embed in message.embeds if embed.type == "rich"]) > 1:
            raise w.FormError("That message has several boxes, which this page can't edit without losing some.")
        sticky = await self.bot.db.sticky_get(guild.id, channel_id)
        if sticky is not None and sticky[1] == message_id:
            raise w.FormError("That is a sticky note. Change it with /post sticky set, or it would be replaced again.")
        return message

    @staticmethod
    def _box_of(message: Any) -> Any:
        return next((embed for embed in message.embeds if embed.type == "rich"), None)

    async def messages_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/messages"
        link = request.query.get("edit", "")[:200]
        if not link:
            return self._page(request, pages.messages_page, await self._messages(guild))
        found = _LINK.match(link)
        if found is None or int(found.group(1)) != guild.id:
            self._say_back(request, back, "That isn't a link to a message in this server.")
        channel_id, message_id = int(found.group(2)), int(found.group(3))
        try:
            message = await self._editable(guild, channel_id, message_id)
        except w.FormError as error:
            self._say_back(request, back, str(error))
        draft = compose.draft_from_message(message.content, self._box_of(message))
        view = await self._messages(guild, draft=draft, editing=(channel_id, message_id),
                                    editing_where=self._channel_name(guild, channel_id))
        return self._page(request, pages.messages_page, view)

    async def messages_send(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/messages"
        form = request["form"]
        ctx = Context(self.bot, guild)
        typed = {name: form.get(name, "") for name in compose.FIELDS}
        what = str(form.get("do", "preview"))
        send_at = str(form.get("when", ""))[:40]
        channel_id = as_int(str(form.get("channel", ""))) or 0

        async def again(error: str = "", preview: pages.Preview | None = None, status: int = 200) -> web.Response:
            view = await self._messages(guild, draft=typed, channel_id=channel_id, send_at=send_at, preview=preview, error=error)
            return self._page(request, pages.messages_page, view, status=status)

        try:
            draft = compose.read_draft(typed, ctx.role_ids())
            if what == "preview":
                return await again(preview=self._preview(guild, draft))
            if what not in ("send", "schedule"):
                raise w.FormError("Press Preview, Send now or Schedule.")
            if channel_id not in ctx.channel_ids():
                raise w.FormError("Channel: pick where the message goes.")
            channel = guild.get_channel(channel_id)
            require_postable(channel, embeds=compose.has_box(draft))
            at = int(time.time())
            if what == "schedule":
                try:
                    at = int(datetime.fromisoformat(send_at).timestamp())
                except (ValueError, OverflowError, OSError):
                    raise w.FormError("Send later: pick a date and a time.") from None
                if at <= time.time():
                    raise w.FormError("Send later: that time has already passed.")
                if at > time.time() + compose.AHEAD_MAX:
                    raise w.FormError("Send later: pick a time within a year.")
                if len(await self.bot.db.web_post_waiting(guild.id)) >= compose.MAX_WAITING:
                    raise w.FormError(f"There are already {compose.MAX_WAITING} messages waiting. Cancel one first.")
        except (compose.DraftError, w.FormError, ModError) as error:
            return await again(error=_plain(error), status=400)

        if what == "schedule":
            await self.bot.db.web_post_add(guild.id, channel_id, compose.dumps(draft), at)
            shown = datetime.fromtimestamp(at).strftime("%b %d at %H:%M")
            await self.note(request, "message", f"{guild.name}: message scheduled in #{channel.name} for {shown}", compose.summary(draft))
            self._say_back(request, back, f"It will be posted in #{channel.name} on {shown}.", "ok")
        try:
            message = await channel.send(**compose.send_kwargs(draft))
        except discord.HTTPException as error:
            return await again(error=_refused(error), status=400)
        await self.bot.db.web_post_add(guild.id, channel_id, compose.dumps(draft), at, "sent", message.id)
        await self.note(request, "message", f"{guild.name}: message sent in #{channel.name}", compose.summary(draft))
        self._say_back(request, back, f"Sent in #{channel.name}.", "ok")

    async def messages_edit(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/messages"
        form = request["form"]
        channel_id = as_int(str(form.get("channel", ""))) or 0
        message_id = as_int(str(form.get("message", ""))) or 0
        typed = {name: form.get(name, "") for name in compose.FIELDS}
        typed["role"] = ""  # a ping that is already there is part of the text
        try:
            message = await self._editable(guild, channel_id, message_id)
        except w.FormError as error:
            self._say_back(request, back, str(error))
        old = self._box_of(message)
        keeps = old is not None and bool(old.fields)
        try:
            draft = compose.read_draft(typed, set(), allow_empty=keeps)
        except compose.DraftError as error:
            view = await self._messages(guild, draft=typed, editing=(channel_id, message_id),
                                        editing_where=self._channel_name(guild, channel_id), error=str(error))
            return self._page(request, pages.messages_page, view, status=400)
        if str(form.get("do", "")) != "save":
            view = await self._messages(guild, draft=typed, editing=(channel_id, message_id),
                                        editing_where=self._channel_name(guild, channel_id), preview=self._preview(guild, draft))
            return self._page(request, pages.messages_page, view)
        changes: dict[str, Any] = {"content": compose.full_content(draft) or None, "allowed_mentions": discord.AllowedMentions.none()}
        box = compose.build_embed(draft, old)
        if box is not None:
            changes["embed"] = box
        elif old is not None:
            changes["embed"] = None
        try:
            await message.edit(**changes)
        except discord.HTTPException as error:
            self._say_back(request, back, _refused(error))
        await self.note(request, "message", f"{guild.name}: message edited in {self._channel_name(guild, channel_id)}", compose.summary(draft))
        self._say_back(request, back, "The message is changed.", "ok")

    async def messages_cancel(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/messages"
        post_id = as_int(str(request["form"].get("id", ""))) or 0
        if not await self.bot.db.web_post_cancel(guild.id, post_id):
            self._say_back(request, back, "That message isn't waiting any more.")
        await self.note(request, "message", f"{guild.name}: a scheduled message was cancelled")
        self._say_back(request, back, "Cancelled: it will not be sent.", "ok")

    # ------------------------------------------------------------------ giveaways and polls

    async def events_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        db = self.bot.db

        async def row(item: Any) -> pages.GiveawayRow:
            names = ", ".join(self._name_of(guild, user_id) for user_id in item.winners)
            return pages.GiveawayRow(item.id, item.prize, self._channel_name(guild, item.channel_id), item.ends_at, item.winner_count,
                                     await db.count_giveaway_entries(item.id), names)

        running = [await row(item) for item in await db.list_active_giveaways(guild.id)]
        ended = []
        for number in await db.giveaway_ids_ended(guild.id):
            item = await db.get_giveaway(guild.id, number)
            if item is not None:
                ended.append(await row(item))
        polls = [pages.PollRow(p.id, p.title, self._channel_name(guild, p.channel_id), p.ends_at,
                               sum(await db.poll_counts(p.id, len(p.options)))) for p in await db.polls_open(guild.id)]
        view = pages.EventsView(guild.id, guild.name, [(cid, f"#{name}") for cid, name, _ in Context(self.bot, guild).channels()],
                                running, ended, polls)
        return self._page(request, pages.events_page, view)

    def _post_channel(self, guild: Any, form: Any) -> Any:
        channel_id = w.form_id(form, "channel", Context(self.bot, guild).channel_ids(), "Channel")
        if not channel_id:
            raise w.FormError("Channel: pick where it is posted.")
        channel = guild.get_channel(channel_id)
        require_postable(channel)
        return channel

    async def giveaway_start(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/giveaways"
        cog = self._cog_or_back(request, "Giveaways", back)
        form = request["form"]
        try:
            channel = self._post_channel(guild, form)
            prize = " ".join(w.form_text(form, "prize", 200, "Prize").split())
            if not prize:
                raise w.FormError("Prize: say what is being given away.")
            seconds = parse_duration(str(form.get("duration", ""))) or 0
            if not MIN_SECONDS <= seconds <= MAX_SECONDS:
                raise w.FormError("How long: write it like 30m, 2h, 1d or 1w (at most 90 days).")
            winners = w.form_int(form, "winners", 1, 20, "Winners")
            if len(await self.bot.db.list_active_giveaways(guild.id)) >= MAX_ACTIVE:
                raise w.FormError(f"There are already {MAX_ACTIVE} giveaways running. End one first.")
            giveaway = await cog.start(channel, guild.me.id, prize, winners, seconds)
        except (w.FormError, ModError) as error:
            self._say_back(request, back, _plain(error).replace(f"<#{form.get('channel', '')}>", "that channel"))
        await self.note(request, "giveaway", f"{guild.name}: giveaway #{giveaway.id} started in #{channel.name}", prize)
        self._say_back(request, back, f"Giveaway #{giveaway.id} is running in #{channel.name}.", "ok")

    async def giveaway_action(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/giveaways"
        cog = self._cog_or_back(request, "Giveaways", back)
        number, action = self._number(request), request.match_info["action"]
        if action not in ("end", "cancel", "reroll"):
            raise web.HTTPNotFound()
        giveaway = await self.bot.db.get_giveaway(guild.id, number)
        if giveaway is None:
            self._say_back(request, back, f"There is no giveaway #{number} here.")
        if action == "reroll" and not giveaway.ended:
            self._say_back(request, back, "That giveaway is still running.")
        try:
            if action == "end":
                winners = None if giveaway.ended else await cog.finish(giveaway)
                if winners is None:
                    raise ModError("That giveaway had already ended.")
                names = ", ".join(self._name_of(guild, user_id) for user_id in winners)
                text = f"Giveaway #{number} ended. " + (f"Won by: {names}." if winners else "Nobody had entered.")
            elif action == "cancel":
                if giveaway.ended or not await cog.cancel(giveaway):
                    raise ModError("That giveaway had already ended.")
                text = f"Giveaway #{number} is cancelled."
            else:
                fresh = await cog.reroll(guild, giveaway, 1)
                text = "New winner: " + ", ".join(self._name_of(guild, user_id) for user_id in fresh) + "."
        except ModError as error:
            self._say_back(request, back, _plain(error))
        await self.note(request, "giveaway", f"{guild.name}: giveaway #{number}: {action}", text)
        self._say_back(request, back, text, "ok")

    async def poll_start(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/giveaways"
        cog = self._cog_or_back(request, "Polls", back)
        form = request["form"]
        try:
            channel = self._post_channel(guild, form)
            question = " ".join(w.form_text(form, "question", poll_engine.MAX_QUESTION_LENGTH, "Question").split())
            if len(question) < 3:
                raise w.FormError("Question: write what you want to ask.")
            parsed = poll_engine.parse_options(w.form_text(form, "choices", 900, "Choices"))
            if parsed.problem:
                raise w.FormError(f"Choices: {_plain(parsed.problem)}")
            duration = str(form.get("duration", "")).strip()
            seconds = (parse_duration(duration) or 0) if duration else 0
            if duration and not poll_engine.MIN_SECONDS <= seconds <= poll_engine.MAX_SECONDS:
                raise w.FormError("How long: between 1 minute and 30 days, like 30m, 2h or 3d.")
            if len(await self.bot.db.polls_open(guild.id)) >= poll_engine.MAX_OPEN_PER_SERVER:
                raise w.FormError("There are too many open polls. Close one first.")
            poll = await cog.start_in(channel, guild.me.id, question, list(parsed.values), seconds)
        except (w.FormError, ModError) as error:
            self._say_back(request, back, _plain(error).replace(f"<#{form.get('channel', '')}>", "that channel"))
        await self.note(request, "giveaway", f"{guild.name}: poll #{poll.id} started in #{channel.name}", question)
        self._say_back(request, back, f"Poll #{poll.id} is open in #{channel.name}.", "ok")

    async def poll_close(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/giveaways"
        cog = self._cog_or_back(request, "Polls", back)
        poll = await self.bot.db.poll_get(self._number(request))
        if poll is None or poll.guild_id != guild.id or poll.kind != "poll" or not await cog.close(poll):
            self._say_back(request, back, "That poll isn't open.")
        await self.note(request, "giveaway", f"{guild.name}: poll #{poll.id} closed")
        self._say_back(request, back, f"Poll #{poll.id} is closed.", "ok")

    # ------------------------------------------------------------------ tickets

    def _closed_ticket(self, guild: Any, row: Any) -> pages.ClosedTicket:
        owner = row["owner_name"] or self._name_of(guild, row["owner_id"])
        return pages.ClosedTicket(row["id"], f"#{row['channel_name']}", owner, row["owner_id"],
                                  row["closed_by_name"] or self._name_of(guild, row["closed_by"]), row["closed_at"], row["messages"])

    async def tickets_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        number = max(1, min(as_int(request.query.get("page", "1")) or 1, 1000))
        still_open = []
        for channel in guild.text_channels:
            owner_id = parse_ticket_topic(getattr(channel, "topic", None))
            if owner_id is None:
                continue
            created = getattr(channel, "created_at", None)
            still_open.append(pages.OpenTicket(f"#{channel.name}", self._name_of(guild, owner_id), owner_id,
                                               int(created.timestamp()) if created else None,
                                               f"https://discord.com/channels/{guild.id}/{channel.id}"))
        rows, total = await self.bot.db.ticket_log_list(guild.id, pages.TICKET_PAGE, (number - 1) * pages.TICKET_PAGE)
        view = pages.TicketsView(guild.id, guild.name, still_open, [self._closed_ticket(guild, row) for row in rows], total, number)
        return self._page(request, pages.tickets_page, view)

    async def _ticket(self, request: web.Request) -> tuple[Any, Any]:
        guild = self._guild(request)
        row = await self.bot.db.ticket_log_get(guild.id, self._number(request))
        if row is None:
            raise web.HTTPNotFound()
        return guild, row

    async def ticket_read(self, request: web.Request) -> web.Response:
        guild, row = await self._ticket(request)
        return self._page(request, pages.transcript_page, guild.id, self._closed_ticket(guild, row), row["transcript"])

    async def ticket_download(self, request: web.Request) -> web.Response:
        guild, row = await self._ticket(request)
        name = re.sub(r"[^A-Za-z0-9._-]", "-", row["channel_name"] or "ticket")[:60]
        await self.note(request, "download", f"{guild.name}: transcript of #{row['channel_name']} downloaded")
        return web.Response(text=row["transcript"], content_type="text/plain", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{name}-{row["id"]}.txt"'})

    # ------------------------------------------------------------------ what's broken, and copying settings

    async def broken_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        problems = await check_guild(self.bot, guild)
        return self._page(request, pages.broken_page, guild.id, guild.name, problems)

    def _other_servers(self, guild: Any) -> list[tuple[int, str]]:
        return [(g.id, g.name) for g in sorted(self.bot.guilds, key=lambda g: g.name.casefold()) if g.id != guild.id]

    async def copy_view(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        return self._page(request, pages.copy_page, guild.id, guild.name, self._other_servers(guild), CHOICES)

    async def copy_run(self, request: web.Request) -> web.Response:
        guild = self._guild(request)
        back = f"/servers/{guild.id}/copy"
        form = request["form"]
        target = next((g for g in self.bot.guilds if str(g.id) == str(form.get("target", "")) and g.id != guild.id), None)
        keys = {key for key, _ in CHOICES if w.form_bool(form, f"copy_{key}")}
        if target is None:
            self._say_back(request, back, "Pick the server to copy to.")
        if not keys:
            self._say_back(request, back, "Tick what to copy.")
        if not w.form_bool(form, "sure"):
            self._say_back(request, back, "Tick the box that says you want to replace those settings.")
        results = await copy_settings(self.bot, guild, target, keys)
        await self.note(request, "settings", f"Settings copied from {guild.name} to {target.name}",
                        "\n".join(f"{r.title}: {r.note}" for r in results))
        return self._page(request, pages.copy_page, guild.id, guild.name, self._other_servers(guild), CHOICES,
                          results=results, target_name=target.name)
