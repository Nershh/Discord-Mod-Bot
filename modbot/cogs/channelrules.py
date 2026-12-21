"""Which commands work in which channel.

Two rules, both checked before a slash command runs:

* **Commands that belong to a channel only work there.** `/rank`, `/leaderboard` and `/levels` work only in the XP
  channel; `/balance`, `/daily`, `/work`, `/pay`, `/deposit`, `/withdraw`, `/richest`, `/gather` and `/casino` (which
  holds the games, `/casino rob`, `/casino duel` and `/casino heist`) only in the economy channel. Anywhere else
  the member is told which channel to use. This applies to everyone, staff included; the admin commands (`/xp ...`, `/economy ...`) work anywhere. To move a feature, point it at another
  channel with `/xp setup channel:#x` or `/economy setup channel:#x`.
* **Commands-only channels.** `/setup` makes 📈・xp-levels and 🎁・free-games that way: everyone can type there, but
  the only things that work are `/rank`, `/leaderboard` and `/levels` in the first and `/freegames now` in the
  second. Anything else a member writes is removed, and any other command is refused. Staff (Staff, Admin, Owner,
  or anyone who runs the server) are exempt from this second rule. Only channels the bot made itself are affected:
  if an admin points XP or free games at a channel of their own, that channel is left alone.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Mapping

import discord
from discord.ext import commands

from .. import music_engine, ranks

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

# (kv record, field holding the channel id, the commands that are allowed in it)
COMMANDS_ONLY = (
    ("xp", "channel_id", ("rank", "leaderboard", "levels")),
    ("freegames", "channel_id", ("freegames now",)),
    ("music", "channel_id", tuple(f"music {name}" for name in music_engine.PLAYBACK_COMMANDS)),
)
# Commands-only channels where a removed message is explained in a private message (the others get a short note in the
# channel). Members with closed DMs get the short note too.
PRIVATE_NOTICE = frozenset({"music"})
# (kv record, field holding the channel id, the commands that only work in that channel). A group such as /casino or
# /gather is listed by its name and covers every subcommand; /music lists its playback subcommands one by one, so
# its admin subcommands (/music setup, …) keep working anywhere.
HOMES = (
    ("xp", "channel_id", ("rank", "leaderboard", "levels")),
    (
        "economy",
        "channel_id",
        (
            "balance", "daily", "work", "crime", "pay", "deposit", "withdraw", "richest", "casino", "lottery",
            # v6: /casino holds the games (coinflip ... mines) and also rob, duel and heist; /gather holds fish, mine and hunt
            "shop", "buy", "inventory", "sell", "gather", "quests",
            # v5: the games and features that move coins. (/boss lists its two member commands, so its staff ones work anywhere.)
            "wordle", "pet", "market", "boss status", "boss attack",
        ),
    ),
    ("music", "channel_id", tuple(f"music {name}" for name in music_engine.PLAYBACK_COMMANDS)),
)
CACHE_SECONDS = 300
REMINDER_COOLDOWN = 30  # seconds between "only commands work here" notices to the same member


def command_path(data: Mapping[str, Any]) -> str:
    """'freegames now' for a slash command interaction's data (name plus any subcommands)."""
    parts = [str(data.get("name", ""))]
    options = data.get("options") or []
    while options and options[0].get("type") in (1, 2):  # 1 = subcommand, 2 = subcommand group
        parts.append(str(options[0]["name"]))
        options = options[0].get("options") or []
    return " ".join(parts)


class ChannelRules(commands.Cog):
    """Keeps the rank and economy commands in their own channels, and the XP and free-games channels to their own commands."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self._cache: dict[int, tuple[float, dict[int, tuple[str, ...]], frozenset[int]]] = {}
        self._homes: dict[int, tuple[float, dict[str, int]]] = {}
        self._reminded: dict[tuple[int, int], float] = {}

    def forget(self, guild_id: int) -> None:
        """Re-read the settings next time (called when /setup or a setup command changed them)."""
        self._cache.pop(guild_id, None)
        self._homes.pop(guild_id, None)

    async def channels(self, guild_id: int) -> dict[int, tuple[str, ...]]:
        """{channel id: allowed commands} for the command-only channels of this server."""
        return (await self._load(guild_id))[1]

    async def _load(self, guild_id: int) -> tuple[float, dict[int, tuple[str, ...]], frozenset[int]]:
        cached = self._cache.get(guild_id)
        if cached is not None and cached[0] > time.time():
            return cached
        result: dict[int, tuple[str, ...]] = {}
        private: set[int] = set()
        for record, field_name, allowed in COMMANDS_ONLY:
            config = await self.bot.db.get_json(guild_id, record)
            channel_id = (config or {}).get(field_name)
            if channel_id and config.get("commands_only"):
                result[channel_id] = (*result.get(channel_id, ()), *allowed)
                if record in PRIVATE_NOTICE:
                    private.add(channel_id)
        loaded = (time.time() + CACHE_SECONDS, result, frozenset(private))
        self._cache[guild_id] = loaded
        return loaded

    async def homes(self, guild_id: int) -> dict[str, int]:
        """{command name: id of the one channel it works in} for the rank and economy commands of this server."""
        cached = self._homes.get(guild_id)
        if cached is not None and cached[0] > time.time():
            return cached[1]
        result: dict[str, int] = {}
        for record, field_name, names in HOMES:
            channel_id = ((await self.bot.db.get_json(guild_id, record)) or {}).get(field_name)
            if channel_id:
                result.update({name: channel_id for name in names})
        self._homes[guild_id] = (time.time() + CACHE_SECONDS, result)
        return result

    async def is_commands_only(self, guild_id: int, channel_id: int) -> bool:
        return channel_id in await self.channels(guild_id)

    @staticmethod
    def _list(allowed: tuple[str, ...]) -> str:
        """'`/rank`, `/leaderboard`' — and '`/music` commands' when one command has many subcommands."""
        groups: dict[str, list[str]] = {}
        for name in allowed:
            groups.setdefault(name.split(" ", 1)[0], []).append(name)
        parts: list[str] = []
        for top, names in groups.items():
            if len(names) > 3 and all(" " in name for name in names):
                parts.append(f"`/{top}` commands")
            else:
                parts.extend(f"`/{name}`" for name in names)
        return ", ".join(parts)

    # ------------------------------------------------------------------ slash commands

    async def allow(self, interaction: discord.Interaction) -> bool:
        """The command tree asks this before running any slash command. False means the member was already told why."""
        try:
            if interaction.guild is None or getattr(interaction, "type", None) is discord.InteractionType.autocomplete:
                return True
            data = getattr(interaction, "data", None) or {}
            if data.get("type", 1) != 1:  # only slash commands, not right-click menus
                return True
            path = command_path(data)
            home = await self._wrong_channel(interaction, path)
            if home is not None:
                await interaction.response.send_message(
                    f"🚫 `/{path}` only works in {home.mention}. Head over there to use it!", ephemeral=True
                )
                return False
            allowed = (await self.channels(interaction.guild.id)).get(interaction.channel_id)
            if allowed is None or path in allowed:
                return True
            if await ranks.is_staff(self.bot.db, interaction.user):
                return True
        except Exception:
            log.exception("Couldn't check where a command may be used")
            return True  # never block everything because of a bug in this check
        await interaction.response.send_message(
            f"Only {self._list(allowed)} work in this channel. Use other commands in another channel — "
            "for example the economy channel.",
            ephemeral=True,
        )
        return False

    async def _wrong_channel(self, interaction: discord.Interaction, path: str) -> discord.abc.GuildChannel | None:
        """The channel this command belongs in, if it is being used somewhere else (None if all is well)."""
        homes = await self.homes(interaction.guild.id)
        home_id = homes.get(path) or homes.get(path.split(" ", 1)[0])  # a command can be listed alone ("music play") or as a whole
        home = interaction.guild.get_channel(home_id or 0)
        if home is None:  # no home set up, or it was deleted: the command works anywhere rather than nowhere
            return None
        here = getattr(interaction, "channel", None)
        if interaction.channel_id == home.id or getattr(here, "parent_id", None) == home.id:  # a thread inside it counts
            return None
        return home

    # ------------------------------------------------------------------ everything else people type

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or message.webhook_id is not None:
            return
        _, channels, private = await self._load(message.guild.id)
        allowed = channels.get(message.channel.id)
        if allowed is None:
            return
        member = message.author
        if await ranks.is_staff(self.bot.db, member):
            return
        try:
            await message.delete()
        except discord.NotFound:
            return
        except discord.HTTPException:
            log.warning("Couldn't remove a message from the commands-only channel %s", message.channel.id)
            return
        key = (message.guild.id, member.id)
        now = time.time()
        if self._reminded.get(key, 0) > now:
            return
        if len(self._reminded) > 5000:
            self._reminded = {k: t for k, t in self._reminded.items() if t > now}
        self._reminded[key] = now + REMINDER_COOLDOWN
        if message.channel.id in private:
            try:
                await member.send(
                    f"Hi! In **#{message.channel.name}** only {self._list(allowed)} work, so I removed your message. "
                    "Use `/music play` with a song name or a link to ask for a song."
                )
                return
            except discord.HTTPException:
                pass  # their DMs are closed: the short note in the channel does the job
        try:
            await message.channel.send(
                f"{member.mention}, only {self._list(allowed)} work in this channel.",
                delete_after=8,
                allowed_mentions=discord.AllowedMentions(users=[member]),
            )
        except discord.HTTPException:
            pass


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(ChannelRules(bot))
