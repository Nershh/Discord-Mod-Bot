from __future__ import annotations

import asyncio
import faulthandler
import logging
import signal
import time
from typing import Iterable

import discord
from discord import app_commands
from discord.ext import commands

from .actions import ModActions
from . import command_sync, error_report, health, logbuffer, restore
from .status_engine import DEFAULT_TEXT as DEFAULT_STATUS_TEXT
from .command_folds import apply_folds, oversized
from .config import EXIT_SETUP_PROBLEM, Config
from .database import Database
from .installs import set_install_places
from .utils import ModError

log = logging.getLogger(__name__)

EXTENSIONS = (
    "modbot.cogs.moderation",
    "modbot.cogs.automod",
    "modbot.cogs.antiraid",
    "modbot.cogs.eventlog",
    "modbot.cogs.voicelog",
    "modbot.cogs.audit_sync",
    "modbot.cogs.welcome",
    "modbot.cogs.gate",
    "modbot.cogs.antinuke",
    "modbot.cogs.reports",
    "modbot.cogs.tickets",
    "modbot.cogs.mute",
    "modbot.cogs.temproles",
    "modbot.cogs.giveaways",
    "modbot.cogs.voice",
    "modbot.cogs.membercount",
    "modbot.cogs.xp",
    "modbot.cogs.economy",
    "modbot.cogs.casino",
    "modbot.cogs.shop",
    "modbot.cogs.ready",
    "modbot.cogs.lottery",
    "modbot.cogs.quests",
    "modbot.cogs.polls",
    "modbot.cogs.starboard",
    "modbot.cogs.birthdays",
    "modbot.cogs.reminders",
    "modbot.cogs.lfg",
    "modbot.cogs.trivia",
    "modbot.cogs.duels",
    "modbot.cogs.wordle",
    "modbot.cogs.pets",
    "modbot.cogs.market",
    "modbot.cogs.boss",
    "modbot.cogs.heist",
    "modbot.cogs.weekly",
    "modbot.cogs.profile",
    "modbot.cogs.afk",
    "modbot.cogs.posts",
    "modbot.cogs.freegames",
    "modbot.cogs.counting",
    "modbot.cogs.music",
    "modbot.cogs.translate",
    "modbot.cogs.bookmarks",
    "modbot.cogs.notify",
    "modbot.cogs.brackets",
    "modbot.cogs.embeds",
    "modbot.cogs.selfroles",
    "modbot.cogs.staffroles",
    "modbot.cogs.channelrules",
    "modbot.cogs.setup",
    "modbot.cogs.settings",
    "modbot.cogs.netban",
    "modbot.cogs.evasion",
    "modbot.cogs.invites",
    "modbot.cogs.modmail",
    "modbot.cogs.appeals",
    "modbot.cogs.ops",
    "modbot.cogs.watchdog",
    "modbot.cogs.errorlog",
    "modbot.cogs.sampler",
    "modbot.cogs.timing",
    "modbot.cogs.activity",
    "modbot.cogs.status",
    "modbot.cogs.dashboard",
    "modbot.cogs.utility",
)


# Once this part is loaded, every command that belongs inside /casino, /gather, /config and /economy exists, so they are moved in at that
# point; the parts loaded after it (and the ones that add to /config) are folded at the end.
FOLD_EARLY_AFTER = "modbot.cogs.settings"


class ModTree(app_commands.CommandTree):
    """The command tree, with one extra rule: channels that only allow their own commands (see ChannelRules)."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        timing = self.client.get_cog("Timing")
        if timing is not None:
            timing.started(interaction)
        rules = self.client.get_cog("ChannelRules")
        if rules is not None and not await rules.allow(interaction):
            return False
        casino = self.client.get_cog("Casino")  # a game that staff switched off (/casino games) can't be started
        return True if casino is None else await casino.allow(interaction)


class ModBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.members = True  # privileged: join/leave logging, anti-raid, role changes
        intents.message_content = True  # privileged: AutoMod needs to read messages

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            tree_cls=ModTree,
            allowed_mentions=discord.AllowedMentions.none(),
            activity=discord.Activity(type=discord.ActivityType.watching, name=DEFAULT_STATUS_TEXT),  # until the Status page has its own messages
        )
        self.config = config
        self.started_at = time.time()  # for /botstatus
        self.db = Database(config.database_path)
        self.actions = ModActions(self)

        # Message IDs the bot deleted itself (AutoMod), so the event log doesn't also report them.
        self.suppress_delete_log: set[int] = set()
        # channel id -> unix time until which bulk-delete events are ignored (set by /purge).
        self.recent_purges: dict[int, float] = {}
        # (guild id, user id) -> until when: bans that are not meant for the shared ban list (temporary bans, softbans).
        self._quiet_bans: dict[tuple[int, int], float] = {}
        # Looking for commands left in single servers by an older run only needs doing once per start.
        self._looked_for_old_commands = False
        # Set when the bot is told to stop (SIGTERM); kept so the closing task is not forgotten half way.
        self.stop_task: asyncio.Task | None = None
        # How the program ends (the watchdog sets these when it restarts the bot on purpose; see health.py).
        self.exit_code = 0
        self.stop_reason = "stop"

    def quiet_ban(self, guild_id: int, user_id: int, seconds: float = 60.0) -> None:
        """The ban that is about to happen is a temporary one or a softban: other servers need not hear of it."""
        self._quiet_bans[(guild_id, user_id)] = time.time() + seconds

    def take_quiet_ban(self, guild_id: int, user_id: int) -> bool:
        """True (once) when a ban was announced with quiet_ban a moment ago."""
        until = self._quiet_bans.pop((guild_id, user_id), 0)
        for key in [k for k, v in self._quiet_bans.items() if v < time.time()]:
            del self._quiet_bans[key]
        return until > time.time()

    async def setup_hook(self) -> None:
        await self.db.connect()
        for extension in EXTENSIONS:
            await self.load_extension(extension)
            log.info("Loaded %s", extension)
            if extension == FOLD_EARLY_AFTER:
                apply_folds(self.tree)  # Discord allows 100 top-level commands and the tree counts them as they are added: fold the first lot now
        apply_folds(self.tree)  # fewer top-level slash commands: /casino rob, /casino duel, /gather fish ... become subcommands
        too_big = oversized(self.tree)
        if too_big:  # checked even when nothing is sent, so the Update page's trial start catches it before any file is swapped
            raise RuntimeError("Discord would refuse the slash commands, these are too big: " + ", ".join(too_big))

        self.tree.on_error = self.on_tree_error

        if self.config.sync_commands:
            user_install = False
            if not self.config.dev_guild_id:  # (where commands may be used is a setting of globally registered commands only)
                user_install = await self.user_install_allowed()
                set_install_places(self.tree, user_install=user_install)
            stamp = command_sync.stamp_path(self.config.database_path)
            scope = command_sync.scope_name(self.config.dev_guild_id)
            wanted = command_sync.fingerprint(self.tree, scope=scope, application_id=self.application_id)
            if command_sync.is_unchanged(stamp, wanted, scope):
                log.info("The slash commands are the same as at the last start, so Discord was not asked to update them")
            else:
                if self.config.dev_guild_id:
                    guild = discord.Object(id=self.config.dev_guild_id)
                    self.tree.copy_global_to(guild=guild)
                    synced = await self.tree.sync(guild=guild)
                    log.info("Synced %d commands to dev guild %s", len(synced), self.config.dev_guild_id)
                else:
                    try:
                        synced = await self.tree.sync()
                    except discord.HTTPException as error:
                        if not user_install or error.status != 400:
                            raise
                        log.warning("Discord refused the user-install settings, so the commands are registered for servers only: %s", error)
                        set_install_places(self.tree, user_install=False)
                        synced = await self.tree.sync()
                    log.info("Synced %d commands globally", len(synced))
                command_sync.remember_sync(stamp, wanted, scope)

    async def user_install_allowed(self) -> bool:
        """Is "User Install" switched on for this application (Developer Portal → Installation)? False when it can't be told."""
        try:
            info = await self.application_info()
        except Exception:  # a network problem here must never stop the bot from starting
            log.warning("Couldn't ask Discord how the application may be installed", exc_info=True)
            return False
        return getattr(info, "user_integration_config", None) is not None

    async def on_ready(self) -> None:
        log.info("Logged in as %s (%s) in %d server(s)", self.user, self.user.id, len(self.guilds))
        if self.config.sync_commands and not self.config.dev_guild_id and not self._looked_for_old_commands:
            self._looked_for_old_commands = True
            stamp = command_sync.stamp_path(self.config.database_path)
            if command_sync.cleanup_needed(stamp):  # once is enough: only a change of the dev server line leaves leftovers
                try:
                    await self.clear_old_server_commands(self.guilds)
                    command_sync.remember_cleanup(stamp)
                except Exception:  # tidying up must never stop the bot
                    log.exception("Could not clear old per-server commands")

    async def clear_old_server_commands(self, guilds: Iterable[discord.abc.Snowflake]) -> int:
        """Removes commands that an older run registered in single servers, and returns how many servers had some.

        With DEV_GUILD_ID set, the commands are registered in that one server only. When the line is later left
        blank they are registered everywhere instead, and the server that had its own copy would show every
        command twice until the old copy is removed. The bot has no commands that belong to one server, so
        anything found there is a leftover.
        """
        cleaned = 0
        for guild in list(guilds):
            try:
                leftovers = await self.tree.fetch_commands(guild=guild)
                if leftovers:
                    self.tree.clear_commands(guild=guild)
                    await self.tree.sync(guild=guild)  # an empty list for that server removes its own copies
                    cleaned += 1
                    log.info("Removed %d old per-server commands from server %s", len(leftovers), guild.id)
            except discord.HTTPException as error:
                log.warning("Could not check server %s for old commands: %s", guild.id, error)
            await asyncio.sleep(1)  # one server at a time, gently
        return cleaned

    async def close(self) -> None:
        await super().close()
        await self.db.close()
        try:  # remember that this run ended properly, so the next start can tell it from a power cut
            health.end_run(health.state_path(self.config.database_path), time.time(), self.stop_reason)
        except Exception:
            log.debug("Could not write the stop time", exc_info=True)

    async def remember_error(self, interaction: discord.Interaction, command: str, error: BaseException) -> None:
        """Keeps a note of a command that failed (the website shows it and the owner gets a weekly list). Never raises."""
        try:
            name, detail = error_report.describe_error(error)
            await self.db.error_add(interaction.guild.id if interaction.guild else 0, command, name, detail)
        except Exception:
            log.debug("Could not save the error note", exc_info=True)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        original = getattr(error, "original", error)
        unexpected = False

        if isinstance(error, ModError):
            message = str(error)
        elif isinstance(error, app_commands.MissingPermissions):
            needed = ", ".join(_pretty_perm(p) for p in error.missing_permissions)
            message = f"You need the **{needed}** permission to use this."
        elif isinstance(error, app_commands.BotMissingPermissions):
            needed = ", ".join(_pretty_perm(p) for p in error.missing_permissions)
            message = f"I'm missing the **{needed}** permission here. Please grant it and try again."
        elif isinstance(error, app_commands.NoPrivateMessage):
            message = "This command only works inside a server."
        elif isinstance(error, app_commands.CommandOnCooldown):
            message = f"Slow down — try again in {error.retry_after:.0f}s."
        elif isinstance(error, app_commands.CheckFailure):
            message = "You can't use this command."
        elif isinstance(original, discord.Forbidden):
            message = (
                "Discord refused that action. Check that my role is above the target's role "
                "and that I have the needed permissions."
            )
        elif isinstance(original, discord.NotFound):
            message = "Discord couldn't find that (it may have been deleted)."
        else:
            unexpected = True
            command = interaction.command.qualified_name if interaction.command else "unknown"
            log.exception("Unhandled error in /%s", command, exc_info=original)
            await self.remember_error(interaction, command, original)
            message = "Something went wrong on my end. The error has been logged."

        timing = self.get_cog("Timing")
        if timing is not None:
            timing.finished(interaction, ok=not unexpected)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass


def _pretty_perm(name: str) -> str:
    return name.replace("_", " ").title()


def close_when_told_to_stop(bot: ModBot) -> bool:
    """Treats the "please stop" signal (SIGTERM) like Ctrl+C, so the bot closes properly instead of being cut off.

    `systemctl stop`, a restart and a reboot of a Raspberry Pi all send it. A proper close settles the casino games that
    are still open and closes the database. Windows has no such signal; there this does nothing and returns False.
    """
    loop = asyncio.get_running_loop()

    def stop() -> None:
        log.info("Told to stop: closing down.")
        bot.stop_task = loop.create_task(bot.close())

    try:
        loop.add_signal_handler(signal.SIGTERM, stop)
    except (NotImplementedError, RuntimeError, ValueError, AttributeError):
        return False
    return True


async def _run(config: Config) -> int:
    """Runs the bot until it stops, and returns the exit code it asked for (0 unless the watchdog restarted it on purpose)."""
    async with ModBot(config) as bot:
        close_when_told_to_stop(bot)
        await bot.start(config.token)
    return bot.exit_code


def run() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    restore.apply_pending(getattr(config, "database_path", ""))  # a backup chosen on the dashboard's Backups page is put in place before the database is opened
    # The last few hundred log lines are kept in memory for the dashboard's Log page; secrets never go in.
    logbuffer.install().hide_secrets_of(config)
    faulthandler.enable()  # if the program is ever cut off in a crash or by the watchdog, what it was doing lands in the log
    try:
        code = asyncio.run(_run(config))
        if code:
            raise SystemExit(code)
    except KeyboardInterrupt:
        pass
    except discord.LoginFailure:
        log.critical(
            "Discord did not accept the bot token in the .env file. Copy a fresh token (Developer Portal -> your app -> "
            "Bot -> Reset Token), paste it right after DISCORD_TOKEN= with no spaces or quotes, then start the bot again."
        )
        raise SystemExit(EXIT_SETUP_PROBLEM) from None
    except discord.PrivilegedIntentsRequired:
        log.critical(
            "Discord says two switches are off. In the Developer Portal open your app -> Bot -> Privileged Gateway Intents "
            "and turn on both Server Members Intent and Message Content Intent, save, then start the bot again."
        )
        raise SystemExit(EXIT_SETUP_PROBLEM) from None
