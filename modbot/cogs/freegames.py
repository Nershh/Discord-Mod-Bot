from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import freegames_engine as engine
from ..freegames_engine import FreeGame
from ..utils import COLOR_INFO, ModError, guarded_sub
from ..zone import FREE_GAMES as FREE_GAMES_CHANNEL
from ..zone import REASON, ensure_category, ensure_channel, pause, send_with_role_ping, why

try:  # discord.py needs aiohttp, so it is always installed next to it; the guard only helps tests without it
    import aiohttp
except ImportError:  # pragma: no cover
    aiohttp = None

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEY = engine.FREEGAMES_KEY
CHECK_MINUTES = 30
CACHE_SECONDS = 10 * 60  # /freegames now and manual checks reuse a list fetched in the last 10 minutes
STORE_COLORS = {"epic": 0x0078F2, "steam": 0x66C0F4}
USER_AGENT = "TheOneAndOnlyBot/1.0 (Discord free games tracker)"
TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    (aiohttp.ClientError, asyncio.TimeoutError, ValueError) if aiohttp else (OSError, asyncio.TimeoutError, ValueError)
)


@dataclass
class FreeGamesSetup:
    channel: discord.TextChannel | None = None
    channel_created: bool = False
    role: discord.Role | None = None
    role_created: bool = False
    problems: list[str] = field(default_factory=list)


def game_embed(game: FreeGame) -> discord.Embed:
    lines = []
    price = f"~~{game.normal_price}~~ " if game.normal_price else ""
    lines.append(f"{price}**FREE** on {game.store_name}")
    if game.ends_at:
        lines.append(f"⏰ Free until <t:{game.ends_at}:f> (<t:{game.ends_at}:R>)")
    lines.append(f"[Claim it here]({game.url})")
    embed = discord.Embed(title=game.title, url=game.url, description="\n".join(lines), color=STORE_COLORS.get(game.store, COLOR_INFO))
    if game.image:
        embed.set_image(url=game.image)
    embed.set_footer(text=game.store_name)
    return embed


class FreeGames(commands.Cog):
    """Watches the Epic Games Store and Steam for free games and posts them, pinging the Free Games role."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._session = None
        self._cache: tuple[float, list[FreeGame]] | None = None
        # Whether each list could be read the last time they were fetched (None until the first fetch)
        self.epic_read: bool | None = None
        self.steam_read: bool | None = None

    async def cog_load(self) -> None:
        self.check_loop.start()

    async def cog_unload(self) -> None:
        self.check_loop.cancel()
        if self._session is not None:
            await self._session.close()
            self._session = None

    # ------------------------------------------------------------------ fetching

    def _get_session(self):
        if self._session is None or self._session.closed:
            if aiohttp is None:  # pragma: no cover
                raise ModError("I can't reach the internet right now.")
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=20), headers={"User-Agent": USER_AGENT}
            )
        return self._session

    async def _get_json(self, url: str) -> Any:
        async with self._get_session().get(url) as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            return await response.json(content_type=None)

    async def _steam_games(self) -> list[FreeGame] | None:
        """The games Steam's own store lists as on special for nothing, or None if that list couldn't be read.

        An empty list means "nothing is free right now".
        """
        try:
            data = await self._get_json(engine.STEAM_SEARCH_URL)
            if not engine.is_steam_list(data):
                log.warning("Steam's free games list answered with something I don't recognise: %.200r", data)
                return None
            return engine.parse_steam_search(data)
        except TRANSPORT_ERRORS as error:
            log.warning("Couldn't read Steam's free games list: %s", error)
        except Exception:
            log.exception("Steam's free games list had an unexpected format")
        return None

    async def fetch_all(self, *, force: bool = False) -> list[FreeGame] | None:
        """Every game that is free right now on Epic and Steam, or None when neither list could be read."""
        now = time.time()
        if not force and self._cache is not None and now - self._cache[0] < CACHE_SECONDS:
            return self._cache[1]
        games: list[FreeGame] = []
        self.epic_read = False
        try:
            games += engine.parse_epic(await self._get_json(engine.EPIC_URL), now)
            self.epic_read = True
        except TRANSPORT_ERRORS as error:
            log.warning("Couldn't read the Epic free games list: %s", error)
        except Exception:
            log.exception("The Epic free games list had an unexpected format")
        steam = await self._steam_games()
        self.steam_read = steam is not None
        games += steam or []
        if not (self.epic_read or self.steam_read):
            return None
        self._cache = (now, games)
        return games

    # ------------------------------------------------------------------ announcing

    @tasks.loop(minutes=CHECK_MINUTES)
    async def check_loop(self) -> None:
        guild_ids = await self.bot.db.guilds_with_key(KEY)
        if not guild_ids:
            return
        games = await self.fetch_all(force=True)
        if games is None:
            return
        for guild_id in guild_ids:
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            try:
                await self.announce(guild, games)
            except Exception:
                log.exception("Free games check failed in guild %s", guild_id)

    @check_loop.before_loop
    async def _before_check_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def announce(self, guild: discord.Guild, games: list[FreeGame]) -> int:
        """Post the games this server hasn't seen yet. Returns how many were posted."""
        config = await self.bot.db.get_json(guild.id, KEY)
        if not config or not config.get("enabled", True):
            return 0
        channel = guild.get_channel(config.get("channel_id") or 0)
        if not isinstance(channel, discord.TextChannel):
            log.warning("The free games channel of guild %s is gone; run /freegames setup", guild.id)
            return 0
        fresh = engine.new_games(games, config.get("seen", []))
        if not fresh:
            return 0
        role = guild.get_role(config.get("role_id") or 0)
        sent: list[FreeGame] = []
        for game in fresh:
            try:
                ping = role if not sent else None  # only the first post of a batch pings
                await send_with_role_ping(
                    channel, ping, content=f"{ping.mention} 🎁 New free game!" if ping else None, embed=game_embed(game)
                )
            except discord.HTTPException as error:
                log.warning("Couldn't post a free game in guild %s: %s", guild.id, error)
                break
            sent.append(game)
        if sent:
            config["seen"] = engine.remember(config.get("seen", []), sent)
            await self.bot.db.set_json(guild.id, KEY, config)
        return len(sent)

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def ensure_role(self, guild: discord.Guild, config: dict) -> tuple[discord.Role | None, bool, list[str]]:
        role = guild.get_role(config.get("role_id") or 0) or discord.utils.get(guild.roles, name=engine.FREEGAMES_ROLE_NAME)
        if role is not None:
            return role, False, []
        try:
            role = await guild.create_role(
                name=engine.FREEGAMES_ROLE_NAME,
                colour=discord.Colour.gold(),
                permissions=discord.Permissions.none(),
                mentionable=False,
                reason=REASON,
            )
        except discord.HTTPException as error:
            return None, False, [f"Couldn't create the {engine.FREEGAMES_ROLE_NAME} role: {why(error)}"]
        await pause()
        return role, True, []

    async def configure(
        self, guild: discord.Guild, channel: discord.TextChannel | None = None, role: discord.Role | None = None
    ) -> FreeGamesSetup:
        """Create (or reuse) the channel and the ping role, and start tracking."""
        result = FreeGamesSetup()
        config = dict(await self.bot.db.get_json(guild.id, KEY) or {})
        # Only a channel the bot makes itself is kept to its own commands; one the admin picks is left alone.
        config["commands_only"] = channel is None
        if channel is None:
            category, _ = await ensure_category(self.bot, guild)
            channel, result.channel_created, problems = await ensure_channel(
                guild, FREE_GAMES_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
            result.problems += problems
        if role is None:
            role, result.role_created, problems = await self.ensure_role(guild, config)
            result.problems += problems
        config.update({"enabled": True, "channel_id": channel.id, "role_id": role.id if role else None})
        config.setdefault("seen", [])
        await self.bot.db.set_json(guild.id, KEY, config)
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None:
            rules.forget(guild.id)
        result.channel, result.role = channel, role
        return result

    # ------------------------------------------------------------------ commands

    # No default_permissions on this group: every member can use /freegames now.
    freegames = app_commands.Group(name="freegames", description="Free games on Epic and Steam", guild_only=True)

    @freegames.command(name="now", description="See which games are free right now")
    async def freegames_now(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        games = await self.fetch_all()
        if games is None:
            await interaction.followup.send("I couldn't reach Epic or Steam just now. Try again in a few minutes.")
            return
        if not games:
            await interaction.followup.send("No free games right now — I'll post here as soon as one appears. 🕵️")
            return
        lines = []
        for game in games:
            until = f" · until <t:{game.ends_at}:R>" if game.ends_at else ""
            lines.append(f"**[{game.title}]({game.url})** — {game.store_name}{until}")
        embed = discord.Embed(title="🎁 Free right now", description="\n".join(lines), color=COLOR_INFO)
        await interaction.followup.send(embed=embed)

    @freegames.command(name="setup", description="Start tracking free games: creates the channel and the Free Games role")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles"))
    @app_commands.describe(channel="Post in this channel instead of creating one", role="Ping this role instead of the Free Games role")
    async def freegames_setup(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None, role: discord.Role | None = None
    ) -> None:
        if role is not None and (role.is_default() or role.managed):
            raise ModError("Pick a normal role to ping, not @everyone or a bot's role.")
        await interaction.response.defer(ephemeral=True)
        result = await self.configure(interaction.guild, channel, role)
        lines = [
            f"✅ Free games will be posted in {result.channel.mention}" + (" (I created it)." if result.channel_created else "."),
            (f"🔔 Members who pick {result.role.mention} in the roles channel get pinged." if result.role else "⚠️ No ping role."),
        ]
        games = await self.fetch_all()
        if games is None:
            lines.append("⚠️ I couldn't reach Epic or Steam just now — I'll try again automatically every 30 minutes.")
        else:
            posted = await self.announce(interaction.guild, games)
            lines.append(f"🎮 {posted} free game(s) are posted right now." if posted else "No free games right now — I'll post as soon as one appears.")
        lines += [f"⚠️ {problem}" for problem in result.problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @freegames.command(name="check", description="Look for new free games right now")
    @guarded_sub("manage_guild", bot_perms=())
    async def freegames_check(self, interaction: discord.Interaction) -> None:
        if await self.bot.db.get_json(interaction.guild.id, KEY) is None:
            raise ModError("Free game tracking isn't set up. Start it with `/freegames setup`.")
        await interaction.response.defer(ephemeral=True)
        games = await self.fetch_all(force=True)
        if games is None:
            await interaction.followup.send("⚠️ I couldn't reach Epic or Steam just now. Try again in a few minutes.", ephemeral=True)
            return
        posted = await self.announce(interaction.guild, games)
        note = ""
        if not self.steam_read:
            note += "\n⚠️ I couldn't read Steam's list just now, so only Epic's games are included."
        if not self.epic_read:
            note += "\n⚠️ I couldn't read Epic's list just now, so only Steam's games are included."
        await interaction.followup.send(
            f"Found {len(games)} free game(s) in total; posted {posted} new one(s)." + note, ephemeral=True
        )

    @freegames.command(name="off", description="Stop posting free games")
    @guarded_sub("manage_guild", bot_perms=())
    async def freegames_off(self, interaction: discord.Interaction) -> None:
        config = await self.bot.db.get_json(interaction.guild.id, KEY)
        if config is None:
            raise ModError("Free game tracking isn't set up.")
        config["enabled"] = False
        await self.bot.db.set_json(interaction.guild.id, KEY, config)
        await interaction.response.send_message("⏸️ Free games are no longer posted. `/freegames setup` turns it back on.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(FreeGames(bot))
