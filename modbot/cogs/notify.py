from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import notify_engine as engine
from ..notify_engine import NotifyError, Status
from ..notify_sources import Keys, Sources
from ..ui import ask_confirmation
from ..utils import COLOR_INFO, COLOR_SUCCESS, COLOR_WARN, ModError, guarded_sub, truncate
from ..zone import LIVE_ALERTS as ALERTS_CHANNEL
from ..zone import REASON, ensure_category, ensure_channel, find_bot_message, pause, send_with_role_ping, why

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEY = engine.NOTIFY_KEY
GUIDE_TITLE = "📡 How live alerts work"
GUIDE_TEXT = (
    "This channel tells you when a creator this server follows **goes live** on YouTube, Twitch or Kick, "
    "or **uploads a new video** on YouTube.\n\n"
    "**Want a ping?** Pick **🔔 Live Alerts** in the roles menu (the 🎭・get-roles channel). "
    "Pick it again to stop. Without the role you can still read everything here.\n\n"
    "**Staff:** `/config notify add` follows a creator, `/config notify remove` stops, `/config notify list` shows who is followed."
)
POLL_SECONDS = 240
UNLOADED = object()


def alert_content(role: discord.Role | None, feed: dict[str, Any], event: engine.Event) -> str:
    name = feed.get("name") or feed.get("key")
    platform = engine.NAMES.get(feed.get("platform"), "")
    line = f"**{name}** is live on {platform}!" if event.kind == "live" else f"**{name}** just uploaded a new video!"
    return f"{role.mention} {line}" if role is not None else line


def alert_embed(feed: dict[str, Any], event: engine.Event, now: float) -> discord.Embed:
    platform = feed.get("platform", "")
    name = feed.get("name") or feed.get("key") or "?"
    color = engine.COLORS.get(platform, COLOR_INFO)
    if event.kind == "live" and event.stream is not None:
        stream = event.stream
        text = truncate(stream.title, 300) if stream.title else "Come and watch!"
        if stream.game:
            text += f"\n🎮 **{truncate(stream.game, 100)}**"
        embed = discord.Embed(
            title=truncate(f"{engine.ICONS.get(platform, '')} {name} is live on {engine.NAMES.get(platform, '')}!", 256),
            url=stream.url or engine.feed_url(feed),
            description=text,
            color=color,
        )
        if stream.thumbnail:  # the preview picture changes while they stream, so ask for a fresh one each time
            embed.set_image(url=stream.thumbnail + ("&" if "?" in stream.thumbnail else "?") + f"t={int(now)}")
        if stream.viewers is not None:
            embed.set_footer(text=f"{stream.viewers:,} watching when it started")
        if stream.started is not None:
            embed.timestamp = stream.started
        return embed
    video = event.video
    embed = discord.Embed(
        title=truncate(f"📺 {name} uploaded a new video", 256),
        url=video.url,
        description=f"**[{truncate(video.title or 'New video', 200)}]({video.url})**",
        color=color,
    )
    if video.thumbnail:
        embed.set_image(url=video.thumbnail)
    if video.published is not None:
        embed.timestamp = video.published
    return embed


class Notify(commands.Cog):
    """Live and upload alerts: a channel and a pingable role, fed by the creators the staff follow."""

    def __init__(self, bot: "ModBot", sources: Sources | None = None) -> None:
        self.bot = bot
        self.sources = sources or Sources(Keys.from_config(getattr(bot, "config", None)))
        self._configs: dict[int, Any] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self.last_cycle: tuple[float, int, int] | None = None  # (when, creators answered, creators asked)

    async def cog_load(self) -> None:
        self.check_loop.start()

    async def cog_unload(self) -> None:
        self.check_loop.cancel()
        await self.sources.close()

    # ------------------------------------------------------------------ saved settings

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    async def config(self, guild_id: int) -> dict[str, Any] | None:
        cached = self._configs.get(guild_id, UNLOADED)
        if cached is UNLOADED:
            cached = await self.bot.db.get_json(guild_id, KEY)
            self._configs[guild_id] = cached
        return cached

    async def _save(self, guild_id: int, config: dict[str, Any]) -> None:
        self._configs[guild_id] = config
        await self.bot.db.set_json(guild_id, KEY, config)

    async def _forget(self, guild_id: int) -> None:
        self._configs[guild_id] = None
        await self.bot.db.delete_json(guild_id, KEY)

    # ------------------------------------------------------------------ the channel, the role, the menu entry

    async def _ensure_role(self, guild: discord.Guild, config: dict[str, Any]) -> tuple[discord.Role | None, list[str]]:
        role = guild.get_role(config.get("role_id") or 0) or discord.utils.get(guild.roles, name=engine.ROLE_NAME)
        if role is not None:
            return role, []
        try:
            role = await guild.create_role(
                name=engine.ROLE_NAME,
                colour=discord.Colour.purple(),
                permissions=discord.Permissions.none(),
                mentionable=False,
                reason=REASON,
            )
        except discord.HTTPException as error:
            return None, [f"Couldn't create the {engine.ROLE_NAME} role: {why(error)}"]
        await pause()
        return role, []

    async def configure(self, guild: discord.Guild) -> tuple[discord.TextChannel, bool, list[str]]:
        """Create (or repair) the alerts channel, its role and the role-menu entry. Returns (channel, created, problems)."""
        async with self._lock(guild.id):
            config = dict(await self.config(guild.id) or {})
            category, _ = await ensure_category(self.bot, guild)
            channel, created, problems = await ensure_channel(
                guild, ALERTS_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
            if config.get("channel_id") != channel.id:
                config["guide_id"] = None  # messages of an older channel are gone
            config["channel_id"] = channel.id
            config.setdefault("feeds", [])
            role, role_problems = await self._ensure_role(guild, config)
            problems += role_problems
            config["role_id"] = role.id if role else None
            await self._save(guild.id, config)

            if not config.get("guide_id"):
                earlier = None if created else await find_bot_message(channel, self.bot.user.id, titles=(GUIDE_TITLE,))
                if earlier is not None:
                    config["guide_id"] = earlier.id
                else:
                    try:
                        message = await channel.send(embed=self._guide_embed())
                    except discord.HTTPException:
                        problems.append(f"I couldn't post the how-to in {channel.mention}.")
                    else:
                        config["guide_id"] = message.id
                        try:
                            await message.pin(reason="How live alerts work")
                        except discord.HTTPException:
                            log.info("Couldn't pin the live-alerts how-to (missing Pin Messages, or 50 pins already)")
                await self._save(guild.id, config)

            menu = self.bot.get_cog("SelfRoles")
            if role is not None and menu is not None:
                problems += await menu.add_to_menu(
                    guild, role, engine.ROLE_LABEL, engine.ROLE_EMOJI, engine.ROLE_DESCRIPTION
                )
        return channel, created, problems

    @staticmethod
    def _guide_embed() -> discord.Embed:
        embed = discord.Embed(title=GUIDE_TITLE, description=GUIDE_TEXT, color=COLOR_INFO)
        embed.set_footer(text="Checked every few minutes, so an alert can come a little after the stream starts.")
        return embed

    async def teardown(self, guild: discord.Guild, config: dict[str, Any], *, delete_channel: bool) -> list[str]:
        """Remove everything the alerts made: the settings, the role, its menu entry and (optionally) the channel."""
        problems: list[str] = []
        await self._forget(guild.id)  # first, so the deletions below can't trigger this again
        role_id = config.get("role_id")
        role = guild.get_role(role_id or 0)
        menu = self.bot.get_cog("SelfRoles")
        if role_id and menu is not None:
            try:
                await menu.remove_from_menu(guild, role_id)
            except Exception:
                log.exception("Couldn't take the live-alerts role out of the role menu")
        if role is not None:
            try:
                await role.delete(reason="Live alerts were turned off")
            except discord.HTTPException as error:
                problems.append(f"Couldn't delete the {role.name} role: {why(error)}")
        if delete_channel:
            channel = guild.get_channel(config.get("channel_id") or 0)
            if channel is not None:
                try:
                    await channel.delete(reason="Live alerts were turned off")
                except discord.HTTPException as error:
                    problems.append(f"Couldn't delete the channel: {why(error)}")
        return problems

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        config = await self.config(channel.guild.id)
        if config and config.get("channel_id") == channel.id:
            async with self._lock(channel.guild.id):
                config = await self.config(channel.guild.id)
                if config and config.get("channel_id") == channel.id:
                    log.info("The live-alerts channel of guild %s was deleted; removing its role", channel.guild.id)
                    await self.teardown(channel.guild, config, delete_channel=False)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        config = await self.config(role.guild.id)
        if config and config.get("role_id") == role.id:
            async with self._lock(role.guild.id):
                config = await self.config(role.guild.id)
                if config and config.get("role_id") == role.id:
                    config["role_id"] = None
                    await self._save(role.guild.id, config)
                    menu = self.bot.get_cog("SelfRoles")
                    if menu is not None:
                        await menu.remove_from_menu(role.guild, role.id)

    # ------------------------------------------------------------------ looking for news

    @tasks.loop(seconds=POLL_SECONDS)
    async def check_loop(self) -> None:
        try:
            await self.run_cycle()
        except Exception:  # one bad look must never stop the next one
            log.exception("Checking the followed creators failed")

    @check_loop.before_loop
    async def _before_check_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def run_cycle(self) -> None:
        """Look at every followed creator once, and post whatever is new."""
        guilds: list[discord.Guild] = []
        for guild_id in await self.bot.db.guilds_with_key(KEY):
            guild = self.bot.get_guild(guild_id)
            if guild is not None and await self.config(guild_id):
                guilds.append(guild)
        wanted = {
            (feed["platform"], feed["key"]) for guild in guilds for feed in (self._configs[guild.id] or {}).get("feeds", [])
        }
        results = await self.sources.poll(wanted) if wanted else {}
        if wanted:
            self.last_cycle = (time.time(), len(results), len(wanted))
        for guild in guilds:
            try:
                await self._apply(guild, results)
            except Exception:
                log.exception("Couldn't post live alerts in guild %s", guild.id)

    async def _channel_is_gone(self, guild: discord.Guild, channel_id: int) -> bool:
        """The channel isn't in the cache: ask Discord before believing it (a gap in the cache must not delete anything)."""
        try:
            await guild.fetch_channel(channel_id)
        except discord.NotFound:
            return True
        except discord.HTTPException:
            return False
        return False

    async def _apply(self, guild: discord.Guild, results: dict[tuple[str, str], Status]) -> None:
        async with self._lock(guild.id):
            config = await self.config(guild.id)
            if not config:
                return
            channel = guild.get_channel(config.get("channel_id") or 0)
            if not isinstance(channel, discord.TextChannel):
                if await self._channel_is_gone(guild, config.get("channel_id") or 0):
                    log.info("The live-alerts channel of guild %s is gone; removing its role", guild.id)
                    await self.teardown(guild, config, delete_channel=False)
                return
            role = guild.get_role(config.get("role_id") or 0)
            now = datetime.now(timezone.utc)
            changed = False
            for feed in config.get("feeds", []):
                status = results.get((feed["platform"], feed["key"]))
                if status is None:
                    continue
                before = json.dumps(feed, sort_keys=True)
                for event in engine.advance(feed, status, now):
                    try:
                        await send_with_role_ping(
                            channel, role, content=alert_content(role, feed, event), embed=alert_embed(feed, event, now.timestamp())
                        )
                    except discord.HTTPException as error:
                        log.warning("Couldn't post a live alert in guild %s: %s", guild.id, error)
                        engine.retract(feed, event)  # try again at the next look
                if json.dumps(feed, sort_keys=True) != before:
                    changed = True
            if changed:
                await self._save(guild.id, config)

    # ------------------------------------------------------------------ /config notify (staff)

    notify = app_commands.Group(
        name="notify",
        description="Alerts when creators go live or upload (YouTube, Twitch, Kick)",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    async def _need_setup(self, guild: discord.Guild) -> dict[str, Any]:
        config = await self.config(guild.id)
        if not config or not config.get("channel_id"):
            raise ModError("Live alerts aren't set up yet. Run `/config notify setup` first.")
        return config

    @notify.command(name="setup", description="Create the live-alerts channel and its 🔔 role (or fix them)")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles"))
    async def notify_setup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild)
        config = await self.config(interaction.guild.id) or {}
        role = interaction.guild.get_role(config.get("role_id") or 0)
        lines = [f"✅ Live alerts are in {channel.mention}" + (" (I created it)." if created else ".")]
        if role is not None:
            lines.append(f"🔔 Members who pick **{role.name}** in the roles menu get pinged.")
        lines += [f"⚠️ {problem}" for problem in problems]
        lines.append("Next: `/config notify add` to follow a YouTube, Twitch or Kick channel.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @notify.command(name="add", description="Follow a YouTube, Twitch or Kick channel")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(platform="Where they stream or post", channel="Their name or link, like @mkbhd, twitch.tv/shroud or kick.com/xqc")
    @app_commands.choices(
        platform=[
            app_commands.Choice(name="YouTube (uploads and live)", value="youtube"),
            app_commands.Choice(name="Twitch (live)", value="twitch"),
            app_commands.Choice(name="Kick (live)", value="kick"),
        ]
    )
    async def notify_add(
        self, interaction: discord.Interaction, platform: str, channel: app_commands.Range[str, 1, 200]
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        await interaction.followup.send(await self.add_feed(interaction.guild, platform, channel), ephemeral=True)

    async def add_feed(self, guild: discord.Guild, platform: str, name_or_link: str) -> str:
        """Follow a creator (used by /config notify add and by the website). Raises ModError; returns what to tell the admin."""
        config = await self._need_setup(guild)
        if len(config.get("feeds", [])) >= engine.MAX_FEEDS:
            raise ModError(f"This server already follows {engine.MAX_FEEDS} creators, which is the most I keep. Remove one first.")
        try:
            target = engine.parse_target(platform, name_or_link)
        except NotifyError as error:
            raise ModError(str(error)) from error
        try:
            found = await self.sources.resolve(target)
        except NotifyError as error:
            raise ModError(str(error)) from error
        except Exception as error:
            log.warning("Looking up %s failed: %s", target, error)
            raise ModError(f"I couldn't reach {engine.NAMES[platform]} just now. Try again in a minute.") from error

        async with self._lock(guild.id):
            config = await self._need_setup(guild)
            if engine.find_feed(config, found.platform, found.key) is not None:
                raise ModError(f"**{found.name}** is already followed on {engine.NAMES[found.platform]}.")
            if len(config.get("feeds", [])) >= engine.MAX_FEEDS:
                raise ModError(f"This server already follows {engine.MAX_FEEDS} creators. Remove one first.")
            feed = engine.new_feed(found.platform, found.key, found.name)
            engine.advance(feed, found.status, datetime.now(timezone.utc))  # remember what exists now: only NEW things are announced
            config.setdefault("feeds", []).append(feed)
            await self._save(guild.id, config)

        home = guild.get_channel(config.get("channel_id") or 0)
        lines = [f"✅ Following **{found.name}** on {engine.NAMES[found.platform]}. " + (f"Alerts go to {home.mention}." if home else "")]
        if found.status.live is not None:
            lines.append("They're live right now, so I'll announce their **next** stream instead of this one.")
        if found.status.videos:
            lines.append("Videos they already have won't be announced; only new ones.")
        return "\n".join(lines).strip()

    @notify.command(name="remove", description="Stop following a creator")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(creator="Who to stop following (start typing to pick)")
    async def notify_remove(self, interaction: discord.Interaction, creator: str) -> None:
        await interaction.response.send_message(await self.remove_feed(interaction.guild, creator), ephemeral=True)

    async def remove_feed(self, guild: discord.Guild, creator: str) -> str:
        """Stop following a creator, found by id ("youtube:abc"), name or key (used by /config notify remove and the website)."""
        async with self._lock(guild.id):
            config = await self._need_setup(guild)
            wanted = creator.strip().casefold()
            feeds = config.get("feeds", [])
            match = next(
                (f for f in feeds if engine.feed_id(f["platform"], f["key"]).casefold() == wanted), None
            ) or next((f for f in feeds if str(f.get("name") or "").casefold() == wanted or f["key"].casefold() == wanted), None)
            if match is None:
                raise ModError("I'm not following anyone by that name. `/config notify list` shows who is followed.")
            feeds.remove(match)
            await self._save(guild.id, config)
        return f"✅ No longer following **{match.get('name') or match['key']}** on {engine.NAMES[match['platform']]}."

    @notify_remove.autocomplete("creator")
    async def notify_remove_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        config = await self.config(interaction.guild.id) if interaction.guild else None
        needle = current.strip().casefold()
        choices = []
        for feed in (config or {}).get("feeds", []):
            label = engine.feed_label(feed)
            if needle in label.casefold():
                choices.append(app_commands.Choice(name=truncate(label, 100), value=engine.feed_id(feed["platform"], feed["key"])[:100]))
        return choices[:25]

    @notify.command(name="list", description="Show the creators this server follows")
    @guarded_sub("manage_guild", bot_perms=())
    async def notify_list(self, interaction: discord.Interaction) -> None:
        config = await self._need_setup(interaction.guild)
        feeds = config.get("feeds", [])
        if not feeds:
            await interaction.response.send_message("Nobody is followed yet. Use `/config notify add`.", ephemeral=True)
            return
        lines = []
        for feed in feeds:
            live = " · 🔴 live now" if feed.get("live_id") else ""
            lines.append(f"{engine.ICONS[feed['platform']]} [{truncate(str(feed.get('name') or feed['key']), 60)}]({engine.feed_url(feed)}) · {engine.NAMES[feed['platform']]}{live}")
        home = interaction.guild.get_channel(config.get("channel_id") or 0)
        embed = discord.Embed(
            title=f"📡 Following {len(feeds)} of {engine.MAX_FEEDS}",
            description=truncate("\n".join(lines), 4000),
            color=COLOR_INFO,
        )
        embed.set_footer(text=f"Alerts go to #{home.name}" if home else "The alerts channel is missing: run /config notify setup")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @notify.command(name="check", description="Check that live alerts can work, and what is missing")
    @guarded_sub("manage_guild", bot_perms=())
    async def notify_check(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        config = await self.config(guild.id)
        lines: list[str] = []
        good = True
        channel = guild.get_channel((config or {}).get("channel_id") or 0)
        if not config or channel is None:
            lines.append("❌ **Alerts channel** — not set up. Run `/config notify setup`.")
            good = False
        else:
            mine = channel.permissions_for(guild.me)
            missing = [name for name, ok in (("View Channel", mine.view_channel), ("Send Messages", mine.send_messages), ("Embed Links", mine.embed_links)) if not ok]
            if missing:
                lines.append(f"❌ **Alerts channel** — {channel.mention}: I'm missing {', '.join(missing)} there.")
                good = False
            else:
                lines.append(f"✅ **Alerts channel** — {channel.mention}")
            role = guild.get_role(config.get("role_id") or 0)
            if role is None:
                lines.append("⚠️ **Ping role** — missing. `/config notify setup` makes it again.")
                good = False
            elif not role.mentionable and not mine.mention_everyone and not guild.me.guild_permissions.manage_roles:
                lines.append(f"⚠️ **Ping role** — {role.mention} exists, but I can't ping it (I need Mention Everyone or Manage Roles).")
                good = False
            else:
                lines.append(f"✅ **Ping role** — {role.mention}")
            lines.append(f"👀 **Following** — {len(config.get('feeds', []))} of {engine.MAX_FEEDS}")
        for what, ok, detail in self.sources.capabilities():
            lines.append(f"{'✅' if ok else '⚠️'} **{what}** — {detail}")
        if self.last_cycle:
            when, answered, asked = self.last_cycle
            lines.append(f"🕒 **Last check** — <t:{int(when)}:R>, {answered} of {asked} creators answered")
        else:
            lines.append("🕒 **Last check** — none yet (they happen every few minutes once someone is followed)")
        embed = discord.Embed(title="📡 Live alerts check", description="\n".join(lines), color=COLOR_SUCCESS if good else COLOR_WARN)
        embed.set_footer(text="Keys go in the .env file next to start-bot.bat; see the README, section “Live alerts”.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @notify.command(name="off", description="Delete the live-alerts channel, its role and the follow list")
    @guarded_sub("manage_guild", bot_perms=())
    async def notify_off(self, interaction: discord.Interaction) -> None:
        config = await self._need_setup(interaction.guild)
        prompt = (
            "This deletes the live-alerts channel, the 🔔 Live Alerts role (members lose it) and the list of followed creators. "
            "`/config notify setup` makes them again, but you would have to add the creators again.\n**Go ahead?**"
        )
        if not await ask_confirmation(interaction, prompt, timeout=60):
            return
        async with self._lock(interaction.guild.id):
            problems = await self.teardown(interaction.guild, config, delete_channel=True)
        text = "✅ Live alerts are off: the channel, the role and the follow list are gone."
        if problems:
            text += "\n" + "\n".join(f"⚠️ {problem}" for problem in problems)
        await interaction.edit_original_response(content=text, view=None)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Notify(bot))
