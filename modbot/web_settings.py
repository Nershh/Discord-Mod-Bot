"""The settings that can be changed on the dashboard, one group per feature.

Every group says which fields it has (so the page can be drawn from that), reads the current values, and saves a submitted form.
Saving goes through the same code the slash commands use (the feature's own cog when it keeps a remembered copy, the database
otherwise), so a change made here is in force straight away, exactly as if it had been typed in Discord. Every value is checked
first: nothing is saved unless the whole form is acceptable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping


from . import automod_engine, casino_switches
from . import web_engine as w
from .economy_engine import INTEREST_MAX_PERCENT
from .cogs.antiraid import CONFIG_KEY as RAID_KEY
from .cogs.antiraid import DEFAULTS as RAID_DEFAULTS
from .cogs.appeals import parse_invite
from .cogs.tickets import DEFAULT_PANEL_TEXT, DEFAULT_PANEL_TITLE, TICKET_KEY
from .cogs.welcome import GOODBYE_HELP, GOODBYE_KEY
from .utils import ModError, require_postable
from .xp_engine import ANNOUNCE_CHANNEL, ANNOUNCE_MODES, ANNOUNCE_PLACEHOLDERS, ANNOUNCE_TEXT_MAX, announce_mode, clamp_multiplier

if TYPE_CHECKING:
    from .bot import ModBot


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str  # bool, int, float, choice, channel, category, voice, role, text, lines
    help: str = ""
    low: float = 0
    high: float = 0
    choices: tuple[tuple[str, str], ...] = ()  # (value, what the person sees)
    max_len: int = 0
    rows: int = 4  # height of a text box
    unit: str = ""


@dataclass(frozen=True)
class Section:
    title: str
    fields: tuple[Field, ...] = ()
    blurb: str = ""
    columns: tuple[str, ...] = ()  # when set, the section is a table: one row per entry of `table`
    table: tuple[tuple[str, tuple[Field | None, ...]], ...] = ()  # (row label, one field or None per column)


@dataclass
class Context:
    bot: "ModBot"
    guild: Any  # a discord.Guild (the tests use a look-alike)

    def channels(self) -> list[tuple[int, str, str]]:
        """(id, name, category) of every text channel, in the order Discord shows them."""
        return [(c.id, c.name, getattr(getattr(c, "category", None), "name", "") or "") for c in self.guild.text_channels]

    def categories(self) -> list[tuple[int, str]]:
        """(id, name) of every channel category."""
        return [(c.id, c.name) for c in getattr(self.guild, "categories", [])]

    def category_ids(self) -> set[int]:
        return {cid for cid, _ in self.categories()}

    def voices(self) -> list[tuple[int, str]]:
        """(id, name) of every voice channel (not stages: the music bot can't play there)."""
        return [(c.id, c.name) for c in getattr(self.guild, "voice_channels", [])]

    def voice_ids(self) -> set[int]:
        return {cid for cid, _ in self.voices()}

    def roles(self) -> list[tuple[int, str]]:
        """(id, name) of the roles somebody could be given: not @everyone, not the roles that belong to a bot or a boost."""
        default = getattr(self.guild, "default_role", None)
        picked = [r for r in self.guild.roles if r is not default and not getattr(r, "managed", False)]
        picked.sort(key=lambda r: getattr(r, "position", 0), reverse=True)
        return [(r.id, r.name) for r in picked]

    def channel_ids(self) -> set[int]:
        return {cid for cid, _, _ in self.channels()}

    def role_ids(self) -> set[int]:
        return {rid for rid, _ in self.roles()}


def _postable(channel: Any, *, embeds: bool) -> None:
    """Same check the slash commands make before they accept a log or welcome channel."""
    try:
        require_postable(channel, embeds=embeds)
    except ModError as error:
        raise w.FormError(str(error).replace("**", "")) from None


class Group:
    key = ""
    title = ""
    blurb = ""
    not_set_up = ""  # shown instead of the form when load() says the feature isn't set up in this server
    actions: tuple[tuple[str, str], ...] = ()  # extra buttons next to Save: (what save() sees in form["do"], the button's words)

    def sections(self) -> tuple[Section, ...]:
        raise NotImplementedError

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        raise NotImplementedError

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        raise NotImplementedError

    def all_fields(self) -> list[Field]:
        out: list[Field] = []
        for section in self.sections():
            out.extend(section.fields)
            for _, cells in section.table:
                out.extend(cell for cell in cells if cell is not None)
        return out


# --------------------------------------------------------------------------- logs, welcome, warnings


class General(Group):
    key = "general"
    title = "Logs, welcome and warnings"
    blurb = "The same settings as `/config` in Discord."

    def sections(self) -> tuple[Section, ...]:
        return (
            Section("Where things are posted", (
                Field("modlog_channel", "Mod-log channel", "channel", "Cases and moderator alerts go here."),
                Field("log_channel", "Event-log channel", "channel", "Message edits and deletes, joins and leaves, role and channel changes."),
                Field("welcome_channel", "Welcome channel", "channel", "New members are welcomed here."),
            )),
            Section("New members", (
                Field("welcome_message", "Welcome message", "text", "Leave empty for the standard message. You can use {user}, {username}, {server} and {count}.", max_len=1000, rows=4),
                Field("autorole", "Role for new members", "role", "Given to everybody who joins. The bot's own role has to be above it."),
            )),
            Section("People who leave", (
                Field("goodbye_channel", "Goodbye channel", "channel", "Leave empty for no goodbye messages."),
                Field("goodbye_message", "Goodbye message", "text", f"Leave empty for the standard message. You can use {GOODBYE_HELP}.", max_len=1000, rows=3),
            )),
            Section("Moderation", (
                Field("dm_on_action", "Message people when they are punished", "bool", "A private message explains a warning, timeout, kick or ban."),
                Field("warn_expiry_days", "Warnings stop counting after", "int", "0 means warnings never expire.", low=0, high=365, unit="days"),
            )),
        )

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        s = await ctx.bot.db.get_settings(ctx.guild.id)
        return {
            "modlog_channel": s["modlog_channel_id"], "log_channel": s["log_channel_id"], "welcome_channel": s["welcome_channel_id"],
            "welcome_message": s["welcome_message"] or "", "autorole": s["autorole_id"],
            "dm_on_action": bool(s["dm_on_action"]), "warn_expiry_days": s["warn_expiry_days"],
            **await self._goodbye(ctx),
        }

    @staticmethod
    async def _goodbye(ctx: Context) -> dict[str, Any]:
        config = await ctx.bot.db.get_json(ctx.guild.id, GOODBYE_KEY) or {}
        return {"goodbye_channel": config.get("channel_id"), "goodbye_message": config.get("message") or ""}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        channels, roles = ctx.channel_ids(), ctx.role_ids()
        modlog = w.form_id(form, "modlog_channel", channels, "Mod-log channel")
        log_channel = w.form_id(form, "log_channel", channels, "Event-log channel")
        welcome = w.form_id(form, "welcome_channel", channels, "Welcome channel")
        autorole = w.form_id(form, "autorole", roles, "Role for new members")
        message = w.form_text(form, "welcome_message", 1000, "Welcome message")
        days = w.form_int(form, "warn_expiry_days", 0, 365, "Warnings stop counting after")
        guild = ctx.guild
        goodbye: tuple[int | None, str] | None = None
        if "goodbye_channel" in form:
            goodbye = (w.form_id(form, "goodbye_channel", channels, "Goodbye channel"),
                       w.form_text(form, "goodbye_message", 1000, "Goodbye message"))
            if goodbye[0]:
                _postable(guild.get_channel(goodbye[0]), embeds=False)
        if modlog:
            _postable(guild.get_channel(modlog), embeds=True)
        if log_channel:
            _postable(guild.get_channel(log_channel), embeds=True)
        if welcome:
            _postable(guild.get_channel(welcome), embeds=False)
        if autorole:
            role = guild.get_role(autorole)
            if role is None or not role.is_assignable():
                raise w.FormError("Role for new members: I can't give that role (my own role must be above it).")
        await ctx.bot.db.update_settings(
            guild.id, modlog_channel_id=modlog, log_channel_id=log_channel, welcome_channel_id=welcome,
            welcome_message=message or None, autorole_id=autorole, dm_on_action=int(w.form_bool(form, "dm_on_action")),
            warn_expiry_days=days,
        )
        if goodbye is not None:
            if goodbye[0]:
                await ctx.bot.db.set_json(guild.id, GOODBYE_KEY, {"channel_id": goodbye[0], "message": goodbye[1] or None})
            else:
                await ctx.bot.db.delete_json(guild.id, GOODBYE_KEY)
        return "Saved: logs, welcome and warnings."


# --------------------------------------------------------------------------- AutoMod

_ACTIONS = (("delete", "Delete the message"), ("warn", "Delete and warn"), ("timeout", "Delete and time out"))
_CASE_NOTE = "Staff and anybody with the AutoMod Bypass role are never touched by AutoMod."


class AutoModGroup(Group):
    key = "automod"
    title = "AutoMod"
    blurb = "Removes spam, invites, links and blocked words by itself. " + _CASE_NOTE

    def sections(self) -> tuple[Section, ...]:
        rules = automod_engine.DEFAULT_CONFIG["rules"]
        table: list[tuple[str, tuple[Field | None, ...]]] = []
        for rule, label in automod_engine.RULE_LABELS.items():
            options = rules[rule]
            limit = interval = None
            if "limit" in options:
                text, low, high = automod_engine.LIMIT_BOUNDS[rule]
                limit = Field(f"{rule}_limit", f"{label}: {text}", "int", low=low, high=high, unit="")
            if "interval" in options:
                low, high = automod_engine.INTERVAL_BOUNDS[rule]
                interval = Field(f"{rule}_interval", f"{label}: seconds", "int", low=low, high=high)
            table.append((label, (
                Field(f"{rule}_enabled", f"{label}: on", "bool"),
                Field(f"{rule}_action", f"{label}: what happens", "choice", choices=_ACTIONS),
                limit, interval,
            )))
        return (
            Section("AutoMod", (
                Field("enabled", "AutoMod is on", "bool", "The switch for everything below."),
                Field("timeout_minutes", "A timeout lasts", "int", "Used by every rule set to “time out”.", low=1, high=40320, unit="minutes"),
            )),
            Section("Rules", blurb="“Limit” is the most that is allowed; “seconds” is the time window the limit counts in.",
                    columns=("Rule", "On", "What happens", "Limit", "Seconds"), table=tuple(table)),
            Section("Words and links", (
                Field("banned_words", "Blocked words", "lines", "One word or phrase per line (at most 500). Only used when the “Blocked words” rule is on.", max_len=60, rows=6),
                Field("allowed_domains", "Allowed websites", "lines", "One per line, like youtube.com (their subdomains count too). Used by the “Links” rule and by “Scams and phishing” (a real site that is wrongly reported goes here).", max_len=100, rows=4),
            )),
        )

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("AutoMod")
        config = await cog.get_config(ctx.guild.id)
        values: dict[str, Any] = {"enabled": config["enabled"], "timeout_minutes": config["timeout_minutes"],
                                  "banned_words": "\n".join(config["banned_words"]), "allowed_domains": "\n".join(config["allowed_domains"])}
        for rule, options in config["rules"].items():
            values[f"{rule}_enabled"] = options.get("enabled", False)
            values[f"{rule}_action"] = options.get("action", "delete")
            values[f"{rule}_limit"] = options.get("limit", "")
            values[f"{rule}_interval"] = options.get("interval", "")
        return values

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("AutoMod")
        stored = await cog.get_config(ctx.guild.id)
        config = {**stored, "rules": {rule: dict(options) for rule, options in stored["rules"].items()}}
        config["enabled"] = w.form_bool(form, "enabled")
        config["timeout_minutes"] = w.form_int(form, "timeout_minutes", 1, 40320, "A timeout lasts")
        for rule, label in automod_engine.RULE_LABELS.items():
            options = config["rules"][rule]
            options["enabled"] = w.form_bool(form, f"{rule}_enabled")
            options["action"] = w.form_choice(form, f"{rule}_action", [a for a, _ in _ACTIONS], f"{label}: what happens")
            if "limit" in options:
                text, low, high = automod_engine.LIMIT_BOUNDS[rule]
                options["limit"] = w.form_int(form, f"{rule}_limit", low, high, f"{label}: {text}")
            if "interval" in options:
                low, high = automod_engine.INTERVAL_BOUNDS[rule]
                options["interval"] = w.form_int(form, f"{rule}_interval", low, high, f"{label}: seconds")
        words = []
        for item in w.form_lines(form, "banned_words", 500, 60, "Blocked words"):
            word = item.lower()
            if len(word) < 2:
                raise w.FormError(f"Blocked words: “{item}” is too short (at least 2 characters).")
            words.append(word)
        config["banned_words"] = words
        domains = []
        for item in w.form_lines(form, "allowed_domains", 200, 100, "Allowed websites"):
            domain = item.lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").split("/")[0]
            if "." not in domain or " " in domain:
                raise w.FormError(f"Allowed websites: “{item}” doesn't look like a website (try youtube.com).")
            if domain not in domains:
                domains.append(domain)
        config["allowed_domains"] = domains
        await cog.save_config(ctx.guild.id, config)
        return "Saved: AutoMod."


# --------------------------------------------------------------------------- anti-raid


class AntiRaidGroup(Group):
    key = "antiraid"
    title = "Raid protection"
    blurb = "When many accounts join at once, raid mode turns the newcomers away for a while."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Raid protection", (
            Field("enabled", "Notice raids by itself", "bool", "Off means only staff can start raid mode by hand."),
            Field("join_threshold", "Raid when this many join", "int", low=2, high=100, unit="people"),
            Field("join_interval", "…within", "int", low=2, high=300, unit="seconds"),
            Field("action", "Newcomers during a raid are", "choice", choices=(("kick", "Kicked"), ("ban", "Banned"))),
            Field("duration_minutes", "Raid mode lasts", "int", low=1, high=1440, unit="minutes"),
            Field("min_account_age_days", "Turn away accounts younger than", "int", "0 means any age is fine.", low=0, high=365, unit="days"),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        stored = await ctx.bot.db.get_json(ctx.guild.id, RAID_KEY, {}) or {}
        config = {**RAID_DEFAULTS, **stored}
        return {"enabled": bool(config["enabled"]), "join_threshold": config["join_threshold"], "join_interval": config["join_interval"],
                "action": config["action"], "duration_minutes": config["duration_minutes"], "min_account_age_days": config["min_account_age_days"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        stored = await ctx.bot.db.get_json(ctx.guild.id, RAID_KEY, {}) or {}
        config = {**RAID_DEFAULTS, **stored}
        config["enabled"] = w.form_bool(form, "enabled")
        config["join_threshold"] = w.form_int(form, "join_threshold", 2, 100, "Raid when this many join")
        config["join_interval"] = w.form_int(form, "join_interval", 2, 300, "…within")
        config["action"] = w.form_choice(form, "action", ["kick", "ban"], "Newcomers during a raid are")
        config["duration_minutes"] = w.form_int(form, "duration_minutes", 1, 1440, "Raid mode lasts")
        config["min_account_age_days"] = w.form_int(form, "min_account_age_days", 0, 365, "Turn away accounts younger than")
        await ctx.bot.db.set_json(ctx.guild.id, RAID_KEY, config)
        return "Saved: raid protection."


# --------------------------------------------------------------------------- XP


class XpGroup(Group):
    key = "xp"
    title = "XP and levels"
    blurb = "Chatting earns XP. The level roles and the XP channel are made by `/xp setup` in Discord."
    not_set_up = "XP isn't set up in this server yet. Run `/xp setup` in Discord first; after that you can change it here."

    def sections(self) -> tuple[Section, ...]:
        return (Section("XP", (
            Field("enabled", "Members earn XP", "bool"),
            Field("multiplier", "XP speed", "float", "1 is normal, 2 is a double-XP weekend, 0.5 is half.", low=0.1, high=10, unit="×"),
            Field("voice", "XP for time in voice", "bool", "Only with somebody else there; not while deafened or in the AFK channel."),
        )), Section("Level-up messages", (
            Field("announce", "Where they go", "choice", choices=ANNOUNCE_MODES),
            Field("announce_channel", "The channel", "channel", "Only used with “In one channel you pick”."),
            Field("announce_text", "Your own wording", "text", f"Leave empty for the standard message. You can use {ANNOUNCE_PLACEHOLDERS}.", max_len=ANNOUNCE_TEXT_MAX, rows=3),
        )))

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("XP")
        config = await cog.config(ctx.guild.id) if cog else None
        if not config:
            return None
        return {"enabled": bool(config.get("enabled", True)), "multiplier": float(config.get("multiplier", 1.0)),
                "voice": bool(config.get("voice", True)), "announce": announce_mode(config),
                "announce_channel": config.get("announce_channel_id"), "announce_text": config.get("announce_text") or ""}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("XP")
        config = await cog.config(ctx.guild.id) if cog else None
        if not config:
            raise w.FormError("XP isn't set up in this server yet (use /xp setup in Discord).")
        updated = dict(config)
        updated["enabled"] = w.form_bool(form, "enabled")
        updated["multiplier"] = clamp_multiplier(w.form_float(form, "multiplier", 0.1, 10.0, "XP speed"))
        updated["voice"] = w.form_bool(form, "voice")
        if "announce" in form:  # the whole level-up box is sent together
            where = w.form_choice(form, "announce", [mode for mode, _ in ANNOUNCE_MODES], "Where level-up messages go")
            channel = w.form_id(form, "announce_channel", ctx.channel_ids(), "Level-up channel")
            if where == ANNOUNCE_CHANNEL:
                if not channel:
                    raise w.FormError("Level-up messages: pick the channel too.")
                _postable(ctx.guild.get_channel(channel), embeds=True)
            updated["announce"] = where
            updated["announce_channel_id"] = channel
            updated["announce_text"] = w.form_text(form, "announce_text", ANNOUNCE_TEXT_MAX, "Your own wording") or None
        await cog.save_config(ctx.guild.id, updated)
        return "Saved: XP."


# --------------------------------------------------------------------------- the lottery and bank interest


class EconomyGroup(Group):
    key = "economy"
    title = "Lottery and bank interest"
    blurb = "The lottery is drawn every Sunday at 8 pm. Interest is added once a day to the coins members keep in the bank."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Weekly lottery", (
            Field("lottery", "The lottery is running", "bool", "Switching it off refunds every ticket."),
            Field("price", "One ticket costs", "int", low=1, high=1_000_000, unit="coins"),
        )), Section("Bank interest", (
            Field("percent", "Added every day", "int", "0 turns interest off.", low=0, high=INTEREST_MAX_PERCENT, unit="%"),
            Field("cap", "Most one member gets in a day", "int", low=1, high=1_000_000, unit="coins"),
        )))

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Lottery")
        if cog is None:
            return None
        config = await cog.settings(ctx.guild.id)
        percent, cap = await cog.interest_settings(ctx.guild.id)
        return {"lottery": config["on"], "price": config["price"], "percent": percent, "cap": cap}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Lottery")
        if cog is None:
            raise w.FormError("The lottery isn't loaded.")
        price = w.form_int(form, "price", 1, 1_000_000, "One ticket costs")
        percent = w.form_int(form, "percent", 0, INTEREST_MAX_PERCENT, "Added every day")
        cap = w.form_int(form, "cap", 1, 1_000_000, "Most one member gets in a day")
        await cog.configure(ctx.guild.id, w.form_bool(form, "lottery"), price)
        await cog.set_interest(ctx.guild.id, percent, cap)
        return "Saved: lottery and bank interest."


# --------------------------------------------------------------------------- the casino games


class CasinoGroup(Group):
    key = "casino"
    title = "Casino games"
    blurb = "A game that is switched off can't be started by anybody (staff included)."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Games", tuple(
            Field(f"game_{game.key}", f"{game.emoji} {game.label}", "bool", game.blurb) for game in casino_switches.GAMES
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Casino")
        off = await cog.switched_off(ctx.guild.id) if cog else frozenset()
        return {f"game_{game.key}": game.key not in off for game in casino_switches.GAMES}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Casino")
        if cog is None:
            raise w.FormError("The casino isn't loaded.")
        off = [game.key for game in casino_switches.GAMES if not w.form_bool(form, f"game_{game.key}")]
        await cog.set_games_off(ctx.guild.id, off)
        return "Saved: casino games."


# --------------------------------------------------------------------------- the shared ban list, modmail and appeals


def _staff_channel(ctx: Context, form: Mapping[str, str], name: str, label: str, *, threads: bool = False) -> int | None:
    """A channel picked from the list, checked the way /config modmail setup and /config appeals setup check it."""
    channel_id = w.form_id(form, name, ctx.channel_ids(), label)
    if channel_id:
        channel = ctx.guild.get_channel(channel_id)
        _postable(channel, embeds=True)
        if threads:
            permissions = channel.permissions_for(ctx.guild.me)
            if not (permissions.create_public_threads and permissions.send_messages_in_threads):
                raise w.FormError(f"{label}: I also need Create Public Threads and Send Messages in Threads in that channel.")
    return channel_id


class NetBanGroup(Group):
    key = "netban"
    title = "Shared ban list"
    blurb = "A ban list shared between the servers this bot is in. Both halves are opt-in: sharing your bans, and what happens when somebody on the list joins."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Shared ban list", (
            Field("mode", "When somebody on the list joins", "choice", choices=(("off", "Do nothing"), ("alert", "Tell the staff"), ("ban", "Ban them straight away"))),
            Field("share", "Put this server's bans on the list", "bool", "Temporary bans and softbans are never shared."),
            Field("channel", "Where the alerts go", "channel", "Leave empty to use the mod-log channel."),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("NetBan")
        if cog is None:
            return None
        config = await cog.config(ctx.guild.id)
        return {"mode": config["mode"], "share": config["share"], "channel": config["channel_id"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("NetBan")
        if cog is None:
            raise w.FormError("The shared ban list isn't loaded.")
        config = await cog.config(ctx.guild.id)
        config["mode"] = w.form_choice(form, "mode", ["off", "alert", "ban"], "When somebody on the list joins")
        config["share"] = w.form_bool(form, "share")
        config["channel_id"] = _staff_channel(ctx, form, "channel", "Where the alerts go") or 0
        await cog.save_config(ctx.guild.id, config)
        return "Saved: shared ban list."


class ModmailGroup(Group):
    key = "modmail"
    title = "Modmail"
    blurb = "Members write to the bot in a private message; every conversation becomes a thread in a staff channel."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Modmail", (
            Field("enabled", "Modmail is on", "bool"),
            Field("channel", "Staff channel", "channel", "Make it a channel only staff can see: every conversation is read there."),
            Field("role", "Staff role to mention", "role", "Mentioned when a new conversation starts. Optional."),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Modmail")
        if cog is None:
            return None
        config = await cog.config(ctx.guild.id)
        return {"enabled": config["enabled"], "channel": config["channel_id"], "role": config["role_id"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Modmail")
        if cog is None:
            raise w.FormError("Modmail isn't loaded.")
        config = await cog.config(ctx.guild.id)
        config["enabled"] = w.form_bool(form, "enabled")
        config["channel_id"] = _staff_channel(ctx, form, "channel", "Staff channel", threads=True) or 0
        config["role_id"] = w.form_id(form, "role", ctx.role_ids(), "Staff role to mention") or 0
        if config["enabled"] and not config["channel_id"]:
            raise w.FormError("Staff channel: choose the channel for the conversations before switching modmail on.")
        await cog.save_config(ctx.guild.id, config)
        return "Saved: modmail."


class AppealsGroup(Group):
    key = "appeals"
    title = "Ban appeals"
    blurb = "A banned person writes “appeal” to the bot and fills in a short form; the staff decide with two buttons."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Appeals", (
            Field("enabled", "Appeals are on", "bool"),
            Field("channel", "Staff channel", "channel", "Make it a channel only staff can see."),
            Field("cooldown_days", "Wait after a refused appeal", "int", "0 means no wait.", low=0, high=365, unit="days"),
            Field("invite", "Link to your appeals server", "text",
                  "A banned person can only write to the bot when they share a server with it. Make a small extra server that has the bot "
                  "(run /config appeals prepare there), paste its link that never expires here, and it goes into every ban message. Leave empty for none.",
                  max_len=80, rows=1),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Appeals")
        if cog is None:
            return None
        config = await cog.config(ctx.guild.id)
        return {"enabled": config["enabled"], "channel": config["channel_id"], "cooldown_days": config["cooldown_days"], "invite": config["invite"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Appeals")
        if cog is None:
            raise w.FormError("Appeals aren't loaded.")
        config = await cog.config(ctx.guild.id)
        config["enabled"] = w.form_bool(form, "enabled")
        config["channel_id"] = _staff_channel(ctx, form, "channel", "Staff channel") or 0
        config["cooldown_days"] = w.form_int(form, "cooldown_days", 0, 365, "Wait after a refused appeal")
        if config["enabled"] and not config["channel_id"]:
            raise w.FormError("Staff channel: choose the channel for the appeals before switching them on.")
        link = w.form_text(form, "invite", 80, "Link to your appeals server")
        notes: list[str] = []
        if not link:
            config["invite"], config["home_id"] = "", 0
        elif parse_invite(link) != config["invite"]:  # a link that is already saved is not asked about again
            try:
                config["invite"], config["home_id"], notes = await cog.check_invite(ctx.guild, link)
            except ModError as error:
                raise w.FormError(f"Link to your appeals server: {error}") from None
        await cog.save_config(ctx.guild.id, config)
        return "Saved: ban appeals." + "".join(" " + note.replace("⚠️ ", "Note: ") for note in notes)


class WelcomePictureGroup(Group):
    key = "welcomepicture"
    title = "Welcome picture"
    blurb = "A picture with the new member's avatar and name that goes with the welcome message (needs the Pillow library, like the /profile cards)."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Picture", (
            Field("enabled", "Add the picture", "bool"),
            Field("color", "Colour", "text", "A hex code like #5865F2. Leave empty for the standard blue.", max_len=9, rows=1),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Welcome")
        if cog is None:
            return None
        card = await cog.card_settings(ctx.guild.id)
        return {"enabled": card["enabled"], "color": card["accent"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        from . import welcome_card
        from .cogs.welcome import WELCOME_CARD_KEY

        color = w.form_text(form, "color", 9, "Colour")
        if color and welcome_card.parse_color(color) is None:
            raise w.FormError("Colour: that doesn't look like a colour. Write it like #5865F2.")
        card = {"enabled": w.form_bool(form, "enabled"), "accent": (color if color.startswith("#") or not color else "#" + color)}
        await ctx.bot.db.set_json(ctx.guild.id, WELCOME_CARD_KEY, card)
        return "Saved: welcome picture."


class StarboardGroup(Group):
    key = "starboard"
    title = "Starboard"
    blurb = "Messages that get enough ⭐ are shown in the starboard channel. The channel itself is made by `/starboard setup` in Discord."
    not_set_up = "The starboard isn't set up in this server yet. Run `/starboard setup` in Discord first; after that you can change it here."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Starboard", (
            Field("threshold", "Stars needed", "int", low=1, high=50, unit="stars"),
            Field("reward", "Coins for the author", "int", "Paid once when a message reaches the number of stars. 0 means no reward.", low=0, high=100_000, unit="coins"),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        config = await ctx.bot.db.get_json(ctx.guild.id, "starboard") or {}
        if not config.get("channel_id"):
            return None
        return {"threshold": int(config.get("threshold", 3)), "reward": int(config.get("reward", 100))}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        config = dict(await ctx.bot.db.get_json(ctx.guild.id, "starboard") or {})
        if not config.get("channel_id"):
            raise w.FormError("The starboard isn't set up in this server yet (use /starboard setup in Discord).")
        config["threshold"] = w.form_int(form, "threshold", 1, 50, "Stars needed")
        config["reward"] = w.form_int(form, "reward", 0, 100_000, "Coins for the author")
        await ctx.bot.db.set_json(ctx.guild.id, "starboard", config)
        return "Saved: starboard."


class EvasionGroup(Group):
    key = "evasion"
    title = "Ban-evasion alert"
    blurb = ("Tells the staff when somebody who just joined looks like a person who was banned: the same profile picture, a name like theirs, or a "
             "brand-new account right after a ban. It only tells; it never bans anyone. A server that uses the shared ban list is also checked against it.")

    def sections(self) -> tuple[Section, ...]:
        return (Section("Alert", (
            Field("enabled", "Alert is on", "bool"),
            Field("channel", "Where the alert goes", "channel", "Leave empty to use the mod-log channel."),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Evasion")
        if cog is None:
            return None
        config = await cog.config(ctx.guild.id)
        return {"enabled": config["enabled"], "channel": config["channel_id"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Evasion")
        if cog is None:
            raise w.FormError("The ban-evasion alert isn't loaded.")
        channel_id = w.form_id(form, "channel", ctx.channel_ids(), "Where the alert goes") or 0
        if channel_id:
            _postable(ctx.guild.get_channel(channel_id), embeds=True)
        await cog.save_config(ctx.guild.id, {"enabled": w.form_bool(form, "enabled"), "channel_id": channel_id})
        return "Saved: the ban-evasion alert."


class InvitesGroup(Group):
    key = "invites"
    title = "Invite tracking"
    blurb = ("Writes down which invite each new member used and who made it, so the Invites page and the member page can show who brought whom. "
             "The bot needs the **Manage Server** permission to read invites. The answer is a good guess, not a proof.")

    def sections(self) -> tuple[Section, ...]:
        return (Section("Invites", (Field("enabled", "Invite tracking is on", "bool"),)),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Invites")
        if cog is None:
            return None
        return {"enabled": (await cog.config(ctx.guild.id))["enabled"]}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Invites")
        if cog is None:
            raise w.FormError("Invite tracking isn't loaded.")
        enabled = w.form_bool(form, "enabled")
        await cog.save_config(ctx.guild.id, {"enabled": enabled})
        if not enabled:
            return "Saved: invite tracking is off. What was written down stays."
        if not cog.can_look(ctx.guild):
            return "Saved, but the bot can't read invites yet: give its role the Manage Server permission."
        await cog.refresh(ctx.guild)
        return "Saved: invite tracking is on. From now on every new member's invite is written down."


class MusicGroup(Group):
    key = "music"
    title = "Music"
    blurb = ("Extra settings for the music bot. **Vote to skip** makes skipping need more than half of the people listening (staff, the person who "
             "asked for the song, and a lone listener can still skip at once). **24/7 mode** keeps the bot waiting in one voice channel day and night, "
             "even when nothing is playing, and it comes back by itself if it is disconnected.")
    not_set_up = "The music bot isn't set up in this server yet. Run `/music setup` in Discord first; after that you can change it here."

    def sections(self) -> tuple[Section, ...]:
        return (Section("Music", (
            Field("vote_skip", "Skipping needs a vote", "bool"),
            Field("stay", "Wait in this voice channel all day", "voice", "Optional. Leave it on “— none —” and the bot leaves when nothing is playing."),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        cog = ctx.bot.get_cog("Music")
        if cog is None:
            return None
        config = await cog.config(ctx.guild.id)
        if not config:
            return None
        return {"vote_skip": bool(config.get("vote_skip")), "stay": config.get("stay_channel_id") or 0}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        cog = ctx.bot.get_cog("Music")
        if cog is None:
            raise w.FormError("The music bot isn't loaded.")
        vote = w.form_bool(form, "vote_skip")
        stay = w.form_id(form, "stay", ctx.voice_ids(), "Voice channel") or 0
        try:
            notes = await cog.save_options(ctx.guild, vote_skip=vote, stay_channel_id=stay)
        except ModError as error:
            def channel_name(match: "re.Match[str]") -> str:
                found = ctx.guild.get_channel(int(match.group(1)))
                return f"#{found.name}" if found is not None else "that channel"

            raise w.FormError(re.sub(r"<#(\d+)>", channel_name, str(error)).replace("**", "").replace("`", "")) from None
        text = "Saved: music."
        if stay:
            text += " The bot is joining the voice channel now and will keep coming back to it."
        return " ".join([text, *notes])


class TicketsGroup(Group):
    key = "tickets"
    title = "Tickets"
    blurb = ("Members press a button to open a private channel with the staff. **Save and send the ticket message** puts the button message in the "
             "channel you pick; pressing it again edits that same message instead of posting a second one.")
    actions = (("send", "Save and send the ticket message"), ("off", "Switch tickets off"))

    def sections(self) -> tuple[Section, ...]:
        return (Section("Tickets", (
            Field("support_role", "Staff role", "role", "This role sees and answers every ticket."),
            Field("category", "Category for new tickets", "category", "Optional. New tickets are made in this category."),
            Field("panel_channel", "Channel for the ticket message", "channel", "Where the “Open a ticket” button message goes."),
            Field("panel_title", "Heading of the ticket message", "text", max_len=100, rows=1),
            Field("panel_text", "Text of the ticket message", "text", max_len=1500, rows=3),
        )),)

    async def load(self, ctx: Context) -> dict[str, Any] | None:
        if ctx.bot.get_cog("Tickets") is None:
            return None
        config = await ctx.bot.db.get_json(ctx.guild.id, TICKET_KEY) or {}
        return {"support_role": config.get("support_role_id") or 0, "category": config.get("category_id") or 0,
                "panel_channel": config.get("panel_channel_id") or 0, "panel_title": config.get("panel_title") or DEFAULT_PANEL_TITLE,
                "panel_text": config.get("panel_text") or DEFAULT_PANEL_TEXT}

    async def save(self, ctx: Context, form: Mapping[str, str]) -> str:
        import discord

        cog = ctx.bot.get_cog("Tickets")
        if cog is None:
            raise w.FormError("Tickets aren't loaded.")
        guild, action = ctx.guild, str(form.get("do", ""))
        if action == "off":
            if await ctx.bot.db.get_json(guild.id, TICKET_KEY) is None:
                return "Tickets were not switched on."
            await ctx.bot.db.delete_json(guild.id, TICKET_KEY)
            return "Tickets are switched off. Open tickets stay until they are closed; delete the ticket message yourself."
        role_id = w.form_id(form, "support_role", ctx.role_ids(), "Staff role")
        if not role_id:
            raise w.FormError("Staff role: choose the role that answers tickets.")
        category_id = w.form_id(form, "category", ctx.category_ids(), "Category for new tickets")
        channel_id = w.form_id(form, "panel_channel", ctx.channel_ids(), "Channel for the ticket message")
        title = w.form_text(form, "panel_title", 100, "Heading of the ticket message") or DEFAULT_PANEL_TITLE
        text = w.form_text(form, "panel_text", 1500, "Text of the ticket message") or DEFAULT_PANEL_TEXT
        channel = guild.get_channel(channel_id) if channel_id else None
        post = action == "send"
        if post:
            if channel is None:
                raise w.FormError("Channel for the ticket message: choose where the message goes.")
            _postable(channel, embeds=True)
        try:
            result = await cog.save_and_post(guild, guild.get_role(role_id), guild.get_channel(category_id) if category_id else None, channel, title, text, post=post)
        except discord.HTTPException as error:
            raise w.FormError(f"Discord wouldn't let me post the ticket message there ({getattr(error, 'text', '') or error}). Nothing was changed.") from None
        if result == "posted":
            return f"Saved, and the ticket message was sent to #{channel.name}."
        if result == "edited":
            return f"Saved, and the ticket message in #{channel.name} was updated."
        return "Saved: tickets."


GROUPS: tuple[Group, ...] = (General(), AutoModGroup(), AntiRaidGroup(), XpGroup(), EconomyGroup(), CasinoGroup(), StarboardGroup(), WelcomePictureGroup(),
                           NetBanGroup(), ModmailGroup(), AppealsGroup(), TicketsGroup(), EvasionGroup(), InvitesGroup(), MusicGroup())
BY_KEY = {group.key: group for group in GROUPS}


# --------------------------------------------------------------------------- what is switched on (read only)

FEATURES: tuple[tuple[str, str], ...] = (
    ("AutoMod", "automod"), ("Raid protection", "antiraid"), ("Anti-nuke", "antinuke"), ("Verification gate", "gate"),
    ("XP and levels", "xp"), ("Economy", "economy"), ("Music channel", "music"), ("Daily trivia", "trivia"),
    ("Starboard", "starboard"), ("Counting", "counting"), ("Free games", "freegames"), ("Live alerts", "notify"),
    ("Tickets", "tickets"), ("Birthdays", "birthdays"), ("Weekly contest", "weekly"), ("Weekly boss", "boss"),
    ("Suggestions", "suggestions"), ("Member counter", "membercount"), ("Voice rooms", "voice"), ("Self-assign roles", "selfroles"),
    ("Shared ban list", "netban"), ("Modmail", "modmail"), ("Ban appeals", "appeals"),
)


def feature_state(value: Any) -> str:
    """'on', 'off' or 'not set up' for something kept in the server's saved settings."""
    if not value:
        return "not set up"
    if isinstance(value, Mapping) and "enabled" in value:
        return "on" if value["enabled"] else "off"
    if isinstance(value, Mapping) and "mode" in value:  # the shared ban list: off, alert or ban
        return "off" if value["mode"] == "off" else "on"
    return "on"


async def feature_overview(bot: "ModBot", guild_id: int) -> list[tuple[str, str]]:
    settings = await bot.db.get_settings(guild_id)
    rows: list[tuple[str, str]] = [
        ("Mod-log", "on" if settings["modlog_channel_id"] else "not set up"),
        ("Welcome message", "on" if settings["welcome_channel_id"] else "not set up"),
    ]
    for label, key in FEATURES:
        try:
            value = await bot.db.get_json(guild_id, key)
        except Exception:  # a broken saved value must not break the page
            value = None
        rows.append((label, feature_state(value)))
    return rows
