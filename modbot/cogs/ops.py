from __future__ import annotations

import asyncio
import logging
import os
import platform
import shutil
import sqlite3
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import ops_engine as engine
from ..owner import find_owner
from ..utils import COLOR_INFO, COLOR_SUCCESS, ModError

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

RETRY_AFTER_FAILURE = 3600  # after a failed nightly backup, wait this long before trying again
SEND_LIMIT = 9 * 1024 * 1024  # the biggest file sent in a private message (Discord's limit is a little higher)
STALE_PARTIAL = 3600  # an unfinished backup file older than this is a leftover and is removed
HEARTBEAT_TIMEOUT = 10
DM_KEY = "backup_dm"  # kv (guild 0): {"on": bool, "channel_id", "message_id", "sent_at", "name"} of the one message that is edited every night


class BackupError(Exception):
    """Something stopped a backup. The message is plain words for the person who asked."""


@dataclass(slots=True)
class BackupResult:
    path: Path
    size: int
    kept: int
    removed: int
    copy_note: str = ""  # "" when no second folder is set; otherwise what happened to the copy


async def owner_only(interaction: discord.Interaction) -> bool:
    """Only the person (or team) that owns the bot application may use these commands."""
    if await interaction.client.is_owner(interaction.user):
        return True
    raise ModError("Only the person who owns this bot can use this command.")


def _quick_check(path: str) -> str | None:
    """Opens a finished backup and makes sure it is a healthy database (None when it is; otherwise what's wrong)."""
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as error:
        return f"it can't be opened ({error})"
    try:
        answer = connection.execute("PRAGMA quick_check").fetchone()
        if not answer or answer[0] != "ok":
            return "the database check failed"
        if connection.execute("SELECT count(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0] < 1:
            return "it has no tables in it"
    except sqlite3.Error as error:
        return f"the database check failed ({error})"
    finally:
        connection.close()
    return None


def _zip_file(source: Path, destination: Path) -> int:
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.write(source, arcname=source.name)
    return destination.stat().st_size


class Ops(commands.Cog):
    """Keeps the bot healthy: /botstatus, nightly backups with /backup, and an optional "is it up?" ping."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.started = getattr(bot, "started_at", None) or time.time()
        self.backup_lock = asyncio.Lock()
        self.last_backup: BackupResult | None = None
        self.last_backup_time: datetime | None = None
        self.backup_problem: str = ""
        self._retry_at = 0.0
        # The heartbeat
        self.heartbeat_url: str = ""
        self.heartbeat_problem: str = ""
        self.heartbeat_ok_at: float | None = None
        self.heartbeat_failures = 0
        self._heartbeat_tried = 0.0
        self._session = None
        self.http_get = self._http_get  # replaced by the tests

    # ------------------------------------------------------------------ settings

    @property
    def config(self):
        return self.bot.config

    def backup_dir(self) -> Path | None:
        path = getattr(self.config, "database_path", "") or ""
        if not path or path == ":memory:":
            return None
        return Path(path).resolve().parent / "backups"

    def copy_dir(self) -> Path | None:
        text = (getattr(self.config, "backup_copy_to", "") or "").strip()
        return Path(text).expanduser() if text else None

    async def cog_load(self) -> None:
        url = (getattr(self.config, "heartbeat_url", "") or "").strip()
        if url:
            problem = engine.heartbeat_problem(url)
            if problem:
                self.heartbeat_problem = problem
                log.warning("HEARTBEAT_URL is not being used: %s", problem)
            else:
                self.heartbeat_url = url
                log.info("The heartbeat ping is on (%s, every %d s)", engine.heartbeat_label(url), self.heartbeat_seconds())
        self.backup_tick.start()
        self.heartbeat_tick.start()

    async def cog_unload(self) -> None:
        self.backup_tick.cancel()
        self.heartbeat_tick.cancel()
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def heartbeat_seconds(self) -> int:
        return engine.clamp_heartbeat(getattr(self.config, "heartbeat_seconds", None))

    # ------------------------------------------------------------------ backups

    def _listing(self, folder: Path | None) -> list[str]:
        if folder is None:
            return []
        try:
            return engine.own_backups(os.listdir(folder))
        except OSError:
            return []

    def newest_backup(self) -> datetime | None:
        names = self._listing(self.backup_dir())
        return engine.parse_backup_name(names[-1]) if names else None

    async def make_backup(self, now: datetime | None = None) -> BackupResult:
        """Makes a checked copy of the database, tidies up the old ones, and copies it to the second folder if one is set."""
        async with self.backup_lock:
            return await self._make_backup(now or datetime.now())

    async def _make_backup(self, now: datetime) -> BackupResult:
        folder = self.backup_dir()
        if folder is None:
            raise BackupError("This bot's database isn't a file on disk, so there is nothing to copy.")
        keep = engine.clamp_keep(getattr(self.config, "backup_keep", None))
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        except OSError as error:
            raise BackupError(f"I couldn't make the backup folder ({error.strerror or error}).") from error
        await asyncio.to_thread(self._remove_leftovers, folder)

        database = Path(self.config.database_path)
        size = database.stat().st_size if database.exists() else 0
        free = await asyncio.to_thread(engine.disk_space, str(folder))
        if free is not None and not engine.enough_space(free[0], size):
            raise BackupError(
                f"There isn't enough free disk space for a backup ({engine.human_bytes(free[0])} free, "
                f"the database is {engine.human_bytes(size)}). Free some space and try again."
            )

        final = folder / engine.backup_name(now)
        partial = folder / (final.name + ".partial")
        if partial.exists():
            partial.unlink()
        try:
            await self.bot.db.backup_to(str(partial))
            problem = await asyncio.to_thread(_quick_check, str(partial))
            if problem:
                raise BackupError(f"The copy was thrown away because {problem}.")
            os.chmod(partial, 0o600)
            os.replace(partial, final)
        except BackupError:
            raise
        except Exception as error:
            raise BackupError(f"The copy failed ({error}).") from error
        finally:
            if partial.exists():
                try:
                    partial.unlink()
                except OSError:
                    pass

        removed = await asyncio.to_thread(self._prune, folder, keep)
        result = BackupResult(final, final.stat().st_size, len(self._listing(folder)), removed)
        result.copy_note = await asyncio.to_thread(self._copy_elsewhere, final, keep)
        self.last_backup, self.last_backup_time, self.backup_problem = result, now, ""
        log.info("Backed up the database to %s (%s)", final.name, engine.human_bytes(result.size))
        return result

    @staticmethod
    def _remove_leftovers(folder: Path) -> None:
        """Unfinished backup files from a crash or a power cut."""
        now = time.time()
        for name in os.listdir(folder):
            if name.endswith(".partial"):
                path = folder / name
                try:
                    if now - path.stat().st_mtime > STALE_PARTIAL:
                        path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _prune(folder: Path, keep: int) -> int:
        removed = 0
        for name in engine.old_backups(os.listdir(folder), keep):
            try:
                (folder / name).unlink()
                removed += 1
            except OSError:
                log.warning("Couldn't remove the old backup %s", name)
        return removed

    def _copy_elsewhere(self, source: Path, keep: int) -> str:
        """Copies a finished backup to BACKUP_COPY_TO. Never raises: a missing USB stick must not spoil the main backup."""
        target = self.copy_dir()
        if target is None:
            return ""
        # The folder has to exist already: if a USB stick isn't plugged in, "creating" its folder would quietly
        # fill the memory card instead.
        if not target.is_dir():
            note = "⚠️ The second folder wasn't found, so no extra copy was made (is the USB stick plugged in?)."
            log.warning("BACKUP_COPY_TO folder not found: %s", target)
            return note
        partial = target / (source.name + ".partial")
        try:
            free = shutil.disk_usage(target).free
            if not engine.enough_space(free, source.stat().st_size):
                return "⚠️ The second folder is almost full, so no extra copy was made."
            shutil.copyfile(source, partial)
            os.replace(partial, target / source.name)
            self._prune(target, keep)
        except OSError as error:
            log.warning("Couldn't copy the backup to the second folder", exc_info=True)
            try:
                partial.unlink()
            except OSError:
                pass
            return f"⚠️ The extra copy failed ({error.strerror or error})."
        return "✅ A copy was also saved in the second folder."

    async def run_due_backup(self, now: datetime | None = None) -> BackupResult | None:
        """The nightly check: makes a backup when one is due. Never raises."""
        now = now or datetime.now()
        if self.backup_dir() is None or time.time() < self._retry_at:
            return None
        if not engine.backup_due(now, getattr(self.config, "backup_hour", engine.DEFAULT_HOUR), self.newest_backup()):
            return None
        try:
            result = await self.make_backup(now)
        except BackupError as error:
            self._backup_failed(str(error))
            return None
        except Exception as error:
            log.exception("The nightly backup failed")
            self._backup_failed(f"Something unexpected went wrong ({error}).")
            return None
        try:
            if (await self.dm_state())["on"]:
                await self.send_to_owner(result)
        except Exception:
            log.exception("The backup message to the owner failed")
        return result

    def _backup_failed(self, why: str) -> None:
        self.backup_problem = why
        self._retry_at = time.time() + RETRY_AFTER_FAILURE
        log.warning("The nightly backup didn't work: %s", why)

    @tasks.loop(seconds=60)
    async def backup_tick(self) -> None:
        try:
            await self.run_due_backup()
        except Exception:
            log.exception("The backup timer failed")

    @backup_tick.before_loop
    async def _before_backup(self) -> None:
        await self.bot.wait_until_ready()

    async def dm_state(self) -> dict:
        """The saved state of the backup message. The first time it is asked for, the switch is turned ON: sending the backup to the owner
        is on from version 12 on (it can be switched off on the dashboard's Backups page)."""
        stored = await self.bot.db.get_json(0, DM_KEY, None)
        if not isinstance(stored, dict) or "on" not in stored:
            stored = {"on": True}
            await self.bot.db.set_json(0, DM_KEY, stored)
        return stored

    async def set_dm(self, on: bool) -> None:
        state = dict(await self.dm_state())
        state["on"] = bool(on)
        await self.bot.db.set_json(0, DM_KEY, state)

    async def send_to_owner(self, result: BackupResult) -> str:
        """Zips a backup and puts it in the bot owner's private messages. There is ONE message: after the first night it is edited with the
        newest backup (no new message, no new notification), and a new one is only sent when it was deleted. Returns a sentence about what happened."""
        archive = result.path.with_suffix(".zip")
        try:
            size = await asyncio.to_thread(_zip_file, result.path, archive)
            if size > SEND_LIMIT:
                return f"It is too big to send in a message ({engine.human_bytes(size)}). It is saved on the computer instead."
            owner = await find_owner(self.bot)
            if owner is None:
                return "I couldn't find out who owns the bot, so I couldn't send it to you in a private message."
            made = int(self.last_backup_time.timestamp()) if self.last_backup_time else int(time.time())
            text = (f"🗄️ **Latest backup** `{result.path.name}` ({engine.human_bytes(size)}), made <t:{made}:R>.\n"
                    "This one message is updated every night with the newest backup. Keep it private: it holds every server's data.")
            state = dict(await self.dm_state())
            channel = owner.dm_channel or await owner.create_dm()
            message_id = int(state.get("message_id") or 0)
            edited = False
            if message_id and int(state.get("channel_id") or 0) == channel.id:
                try:
                    await channel.get_partial_message(message_id).edit(content=text, attachments=[discord.File(str(archive), filename=archive.name)])
                    edited = True
                except discord.HTTPException as error:  # the message was deleted (or can't be changed): send a new one below
                    log.info("The backup message can't be edited any more (%s); sending a new one.", error)
            if not edited:
                sent = await channel.send(text, file=discord.File(str(archive), filename=archive.name))
                message_id = sent.id
            state.update(channel_id=channel.id, message_id=message_id, sent_at=time.time(), name=result.path.name)
            await self.bot.db.set_json(0, DM_KEY, state)
            return ("📨 The backup message in your private messages was updated." if edited
                    else "📨 A zipped copy was sent to you in a private message. From now on this one message is edited every night.")
        except discord.HTTPException as error:
            log.warning("Couldn't send the backup to the owner: %s", error)
            return "I couldn't send it to you in a private message (are your private messages from this server closed?)."
        except Exception:
            log.exception("Couldn't send the backup to the owner")
            return "I couldn't send it to you in a private message."
        finally:
            try:
                archive.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ the heartbeat

    async def _http_get(self, url: str) -> int:
        import aiohttp

        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={"User-Agent": "modbot-heartbeat"})
        async with self._session.get(
            url, timeout=aiohttp.ClientTimeout(total=HEARTBEAT_TIMEOUT), max_redirects=3
        ) as response:
            return response.status

    async def beat(self, now: float | None = None) -> bool | None:
        """Sends one ping if it is time and the bot is really connected. True/False for worked/failed, None for nothing to do.

        The address is never logged: it usually contains a secret.
        """
        if not self.heartbeat_url:
            return None
        now = time.time() if now is None else now
        if now - self._heartbeat_tried < self.heartbeat_seconds():
            return None
        if not self.bot.is_ready() or self.bot.is_closed():
            return None  # a monitor should notice when the bot is NOT connected, so say nothing then
        self._heartbeat_tried = now
        try:
            status = await asyncio.wait_for(self.http_get(self.heartbeat_url), HEARTBEAT_TIMEOUT + 5)
            worked = status < 400
            why = f"the answer was {status}"
        except Exception as error:
            worked, why = False, type(error).__name__
        label = engine.heartbeat_label(self.heartbeat_url)
        if worked:
            if self.heartbeat_failures:
                log.info("The heartbeat ping to %s works again", label)
            self.heartbeat_ok_at, self.heartbeat_failures = now, 0
            return True
        self.heartbeat_failures += 1
        if self.heartbeat_failures == 1:  # once, not every five minutes
            log.warning("The heartbeat ping to %s didn't work (%s)", label, why)
        return False

    @tasks.loop(seconds=60)
    async def heartbeat_tick(self) -> None:
        try:
            await self.beat()
        except Exception:
            log.exception("The heartbeat timer failed")

    @heartbeat_tick.before_loop
    async def _before_heartbeat(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ /botstatus

    async def status_embed(self, now: float | None = None) -> discord.Embed:
        lines, versions = await self.status_lines(now)
        embed = discord.Embed(title="🤖 Bot status", color=COLOR_INFO)
        for name, value in lines:
            embed.add_field(name=name, value=value[:1024], inline=False)
        embed.set_footer(text=" · ".join(versions))
        return embed

    async def status_lines(self, now: float | None = None) -> tuple[list[tuple[str, str]], list[str]]:
        """The status as (heading, text) pairs plus the version numbers. The text is written for Discord (`**bold**`, new lines);
        /botstatus puts it in an embed and the dashboard (the local website) turns it into a page."""
        now = time.time() if now is None else now
        bot = self.bot
        lines: list[tuple[str, str]] = []

        latency = getattr(bot, "latency", None)
        ping = f" · ping {latency * 1000:.0f} ms" if isinstance(latency, (int, float)) and latency == latency else ""
        lines.append(("🟢 Online", f"Up for **{engine.format_uptime(now - self.started)}**{ping}\nIn **{len(bot.guilds)}** server{'s' if len(bot.guilds) != 1 else ''}"))

        computer = []
        model = engine.computer_model()
        if model:
            computer.append(model)
        degrees = engine.cpu_temperature()
        if degrees is not None:
            computer.append(f"{engine.temperature_mark(degrees)} Temperature: **{degrees:.0f} °C**")
        load = engine.load_average()
        if load:
            computer.append(f"Load: {load[0]:.2f} · {load[1]:.2f} · {load[2]:.2f}")
        power = await asyncio.to_thread(engine.power_state)
        if power is not None:
            now_bad, before_bad = power
            if now_bad:
                computer.append("⚠️ Right now: " + "; ".join(now_bad) + ".")
            elif before_bad:
                computer.append("⚠️ Since the last restart: " + "; ".join(before_bad) + ". Check the power supply.")
            else:
                computer.append("⚡ Power: no problems")
        lines.append(("🖥️ Computer", "\n".join(computer) if computer else f"{platform.system()} {platform.machine()} (no temperature sensor)"))

        memory = engine.system_memory()
        mine = engine.process_memory()
        parts = []
        if memory:
            parts.append(f"{engine.bar(memory[0] / memory[1])} {engine.human_bytes(memory[0])} of {engine.human_bytes(memory[1])} in use")
        if mine:
            parts.append(f"The bot itself: **{engine.human_bytes(mine)}**")
        if parts:
            lines.append(("🧠 Memory", "\n".join(parts)))

        folder = Path(getattr(self.config, "database_path", "") or ".").resolve().parent
        disk = engine.disk_space(str(folder))
        database = Path(getattr(self.config, "database_path", "") or "")
        size = database.stat().st_size if database.is_file() else None
        parts = []
        if disk:
            parts.append(f"{engine.bar(1 - disk[0] / disk[1])} {engine.human_bytes(disk[0])} free of {engine.human_bytes(disk[1])}")
        if size is not None:
            parts.append(f"Database: **{engine.human_bytes(size)}**")
        if parts:
            lines.append(("💾 Disk", "\n".join(parts)))

        watchdog = bot.get_cog("Watchdog")
        if watchdog is not None:
            lines.append(("🛡️ Staying online", watchdog.summary(now)))

        lines.append(("🗄️ Backups", self._backup_summary()))
        lines.append(("📡 \"Is it up?\" ping", self._heartbeat_summary(now)))

        music = bot.get_cog("Music")
        if music is not None:
            from .. import music_engine

            playing = len(getattr(music, "players", {}))
            cookies = getattr(getattr(music, "sources", None), "cookie_file", "")
            text = f"YouTube: **{'on' if music_engine.YOUTUBE else 'off'}**" + (" · cookies file set" if cookies and music_engine.YOUTUBE else "")
            text += f"\nVoice channels in use: **{playing}**"
            lines.append(("🎶 Music", text))

        versions = [f"Python {platform.python_version()}", f"discord.py {discord.__version__}"]
        try:
            from importlib.metadata import version

            versions.append(f"yt-dlp {version('yt-dlp')}")
        except Exception:
            pass
        return lines, versions

    def _backup_summary(self) -> str:
        folder = self.backup_dir()
        if folder is None:
            return "Off (the database isn't a file on disk)."
        names = self._listing(folder)
        hour = engine.clamp_hour(getattr(self.config, "backup_hour", None))
        text = f"Every night at **{hour:02d}:00** · keeping the last **{engine.clamp_keep(getattr(self.config, 'backup_keep', None))}**"
        if names:
            newest = engine.parse_backup_name(names[-1])
            try:
                size = (folder / names[-1]).stat().st_size
            except OSError:
                size = 0
            text += f"\nLast: **{engine.ago((datetime.now() - newest).total_seconds())}** ({engine.human_bytes(size)}) · {len(names)} saved"
        else:
            text += "\nNone made yet."
        if self.backup_problem:
            text += f"\n⚠️ The last try failed: {self.backup_problem}"
        if self.copy_dir() is not None:
            text += "\nA second folder is set."
        return text

    def _heartbeat_summary(self, now: float) -> str:
        if self.heartbeat_problem:
            return f"Not used: {self.heartbeat_problem}."
        if not self.heartbeat_url:
            return "Off. (Set `HEARTBEAT_URL` in `.env` to use one.)"
        label = engine.heartbeat_label(self.heartbeat_url)
        if self.heartbeat_failures:
            return f"⚠️ **{label}** isn't answering ({self.heartbeat_failures} tr{'y' if self.heartbeat_failures == 1 else 'ies'} in a row)."
        if self.heartbeat_ok_at is None:
            return f"On: **{label}** every {self.heartbeat_seconds() // 60 or 1} min. Nothing sent yet."
        return f"✅ **{label}** · last ping {engine.ago(now - self.heartbeat_ok_at)}"

    @app_commands.command(name="botstatus", description="How the bot and its computer are doing (bot owner only)")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(owner_only)
    async def botstatus(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(embed=await self.status_embed(), ephemeral=True)

    # ------------------------------------------------------------------ /backup

    backup = app_commands.Group(
        name="backup",
        description="Back up the bot's database (bot owner only)",
        guild_only=True,
        default_permissions=discord.Permissions(administrator=True),
    )

    @backup.command(name="now", description="Make a backup right now")
    @app_commands.describe(send_me="Also send me the backup, zipped, in a private message")
    @app_commands.check(owner_only)
    async def backup_now(self, interaction: discord.Interaction, send_me: bool = False) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.make_backup()
        except BackupError as error:
            self.backup_problem = str(error)
            raise ModError(f"The backup didn't work. {error}") from error
        lines = [
            f"✅ Backed up: `{result.path.name}` ({engine.human_bytes(result.size)}).",
            f"{result.kept} backup{'s' if result.kept != 1 else ''} saved on the computer"
            + (f" ({result.removed} old one{'s' if result.removed != 1 else ''} removed)." if result.removed else "."),
        ]
        if result.copy_note:
            lines.append(result.copy_note)
        if send_me:
            lines.append(await self.send_to_owner(result))
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @backup.command(name="list", description="Show the backups that are saved")
    @app_commands.check(owner_only)
    async def backup_list(self, interaction: discord.Interaction) -> None:
        folder = self.backup_dir()
        if folder is None:
            raise ModError("This bot's database isn't a file on disk, so there are no backups.")
        names = self._listing(folder)
        if not names:
            raise ModError("There are no backups yet. `/backup now` makes one.")
        lines = []
        for name in reversed(names[-20:]):
            made = engine.parse_backup_name(name)
            try:
                size = engine.human_bytes((folder / name).stat().st_size)
            except OSError:
                size = "?"
            lines.append(f"`{name}` · {size} · {engine.ago((datetime.now() - made).total_seconds())}")
        embed = discord.Embed(title="🗄️ Backups", description="\n".join(lines), color=COLOR_SUCCESS)
        embed.set_footer(text=f"{len(names)} saved · to restore one, see “Backups” in the README")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Ops(bot))

