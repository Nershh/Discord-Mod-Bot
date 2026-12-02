from __future__ import annotations

import asyncio
import logging
import shlex
import tempfile
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import music_engine as engine
from .. import music_sources as sources_mod
from .. import ranks
from ..music_engine import MusicError, Track
from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, ModError, guarded_sub, truncate
from ..zone import MUSIC as MUSIC_CHANNEL
from ..zone import ensure_category, ensure_channel, find_bot_message

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEY = engine.MUSIC_KEY
GUIDE_TITLE = "🎶 How the music bot works"

IDLE_LEAVE_SECONDS = 180  # the queue ended and nobody added anything
ALONE_LEAVE_SECONDS = 60  # everybody left the voice channel
CONNECT_TIMEOUT = 20
FAILURE_LIMIT = 4  # songs in a row that won't start before I stop trying
MAX_PER_PERSON = engine.MAX_IMPORT  # one member can't fill the whole queue
NOTICE_SECONDS = 20  # how long a public "that failed" message stays
SHORT_PLAY_SECONDS = 3  # a song that "finishes" this fast (and isn't that short) never really played
RETRY_WITHIN_SECONDS = 15  # a song that breaks within this long gets one more try, looked up afresh
TEST_BEEP_SECONDS = 2
FFMPEG_BEFORE = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"

STAY_REJOIN_DELAY = 3  # seconds to wait before going back to the "stay" channel, so Discord has settled
STAY_CHECK_MINUTES = 5  # how often a stay channel that was lost is looked at again

QUIET = discord.AllowedMentions.none()

GUIDE_TEXT = (
    "**Ask for a song:** `/music play` and type a song name, or paste a link (YouTube, SoundCloud, Spotify songs, "
    "albums and playlists…).\n"
    "**First, join a voice channel** — I come to the one you're in.\n\n"
    "▶️ `/music play` · `/music playnext` · `/music pause` · `/music resume` · `/music skip` · `/music stop`\n"
    "📜 `/music queue` · `/music nowplaying` · `/music remove` · `/music move` · `/music jump` · `/music clear`\n"
    "🔀 `/music shuffle` · 🔁 `/music loop` · 🔊 `/music volume` · 💾 `/music playlist`\n\n"
    "Everybody in the channel sees what you ask for. Music commands only work here, and anything else typed in this "
    "channel is removed (you'll get a private note)."
)

GUIDE_TEXT_NO_YOUTUBE = (
    "**Ask for a song:** `/music play` and type a song name, or paste a link (SoundCloud, Spotify songs, "
    "albums and playlists, or a direct link to an audio file). YouTube links can't be played.\n"
    "**First, join a voice channel** — I come to the one you're in.\n\n"
    "▶️ `/music play` · `/music playnext` · `/music pause` · `/music resume` · `/music skip` · `/music stop`\n"
    "📜 `/music queue` · `/music nowplaying` · `/music remove` · `/music move` · `/music jump` · `/music clear`\n"
    "🔀 `/music shuffle` · 🔁 `/music loop` · 🔊 `/music volume` · 💾 `/music playlist`\n\n"
    "Everybody in the channel sees what you ask for. Music commands only work here, and anything else typed in this "
    "channel is removed (you'll get a private note)."
)


@dataclass(slots=True)
class SkipOutcome:
    """What pressing skip did: the song was skipped, or a vote was counted. `public` is posted in the channel (empty: nothing to
    post), `private` is the answer only the person who asked sees."""

    skipped: bool
    public: str
    private: str


def _name(member: discord.abc.User) -> str:
    return getattr(member, "display_name", None) or getattr(member, "name", "someone")


class GuildPlayer:
    """The music in one server: what is playing and waiting, and the voice connection that plays it."""

    def __init__(self, cog: "Music", guild: discord.Guild, volume: int) -> None:
        self.cog = cog
        self.guild = guild
        self.queue = engine.Queue()
        self.volume = volume
        self.text_channel_id: int | None = None
        self.now_message: discord.Message | None = None
        self.watch = engine.Stopwatch(time.monotonic)
        self.closed = False
        self._generation = 0
        self._failures = 0
        self._skip_requested = False  # skip pressed while the next song was still being looked up
        self._force_next = False  # the song that is ending was skipped (so "repeat this song" must not replay it)
        self.votes = engine.SkipVote()  # who voted to skip the song that is playing (when the server uses vote-to-skip)
        self._lock = asyncio.Lock()
        self._idle_task: asyncio.Task | None = None
        self._alone_task: asyncio.Task | None = None
        self._retried: Track | None = None  # the song that already got its second try after breaking right away
        self._logs: dict[int, Any] = {}  # generation -> the file ffmpeg writes its complaints to

    # ------------------------------------------------------------------ the pieces

    @property
    def voice(self) -> Any:
        voice = self.guild.voice_client
        return voice if voice is not None and voice.is_connected() else None

    @property
    def paused(self) -> bool:
        voice = self.voice
        return bool(voice is not None and voice.is_paused())

    @property
    def active(self) -> bool:
        """Is there anything playing, paused or waiting?"""
        return self.queue.current is not None or bool(self.queue.pending)

    def text_channel(self) -> Any:
        return self.guild.get_channel(self.text_channel_id) if self.text_channel_id else None

    async def tell(self, text: str, *, delete_after: float | None = None) -> None:
        channel = self.text_channel()
        if channel is None:
            return
        try:
            await channel.send(text, allowed_mentions=QUIET, delete_after=delete_after)
        except discord.HTTPException:
            log.warning("Couldn't post in the music channel of guild %s", self.guild.id)

    # ------------------------------------------------------------------ playing

    async def play_next(self, *, skip: bool = False, retry: bool = False) -> None:
        """Start the next song (or finish up when there is none). `retry` plays the current song again, looked up afresh."""
        async with self._lock:
            if self.closed:
                return
            await self._play_next(skip, retry=retry)

    async def start_if_idle(self) -> None:
        """Begin playing if nothing is (two requests at once must not start two songs)."""
        async with self._lock:
            if self.closed or self.queue.current is not None:
                return
            await self._play_next(False)

    async def _play_next(self, skip: bool, *, retry: bool = False) -> None:
        self._cancel(self._idle_task)
        while not self.closed:
            if self.voice is None:
                return
            if retry and self.queue.current is not None:
                track = self.queue.current
            else:
                retry = False
                track = self.queue.advance(skip=skip)
            skip = False
            if track is None:
                self.watch.stop()
                await self._finished()
                return
            try:
                url = await self.cog.sources.stream_url(track, retry=retry)
                retry = False
                if self._skip_requested:  # somebody skipped while this one was still being looked up
                    self._skip_requested = False
                    skip = True
                    continue
                source = self.cog.make_source(url, self.volume / 100, track.headers)
                voice = self.voice  # the connection may have changed while the song was being looked up
                if voice is None:
                    self._drop_log(getattr(source, "ffmpeg_log", None))
                    return
                self._generation += 1
                generation = self._generation
                self._keep_log(generation, getattr(source, "ffmpeg_log", None))
                voice.play(source, after=lambda error, generation=generation: self._after(generation, error))
            except MusicError as error:
                retry = False
                self.queue.current = None  # a song that won't play must not come round again when the queue repeats
                if not await self._failed(track, error.message):
                    return
                continue
            except discord.ClientException as error:
                retry = False
                log.warning("Couldn't start playing in guild %s: %s", self.guild.id, error)
                self.queue.current = None
                if not await self._failed(track, "I couldn't start playing that one."):
                    return
                continue
            self._skip_requested = False
            self._force_next = False
            self.votes.reset()
            self.watch.start()
            await self._announce(track)
            return

    async def _failed(self, track: Track, reason: str) -> bool:
        """Tell the channel a song was skipped. False means too many failed in a row and the music has stopped."""
        self._failures += 1
        await self.tell(f"⚠️ Skipping **{engine._clean(track.label(), 80)}**: {reason}", delete_after=NOTICE_SECONDS * 2)
        if self._failures >= FAILURE_LIMIT:
            await self.tell(
                "⚠️ Several songs in a row wouldn't play, so I've stopped. If this keeps happening, an admin can run "
                "`/music check`."
            )
            await self.close(announce=False)
            return False
        return True

    def _after(self, generation: int, error: Exception | None) -> None:
        """Called by the audio thread when a song ends (or breaks). Hand over to the bot's own thread."""
        try:
            asyncio.run_coroutine_threadsafe(self._ended(generation, error), self.cog.bot.loop)
        except RuntimeError:  # the bot is shutting down
            pass

    # ffmpeg writes what went wrong into a small temporary file; it is read when a song ends early (and thrown away).

    def _keep_log(self, generation: int, handle: Any) -> None:
        for old in [g for g in self._logs if g < generation - 1]:  # anything older than the previous song is long finished
            self._drop_log(self._logs.pop(old))
        if handle is not None:
            self._logs[generation] = handle

    @staticmethod
    def _drop_log(handle: Any) -> None:
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    def _read_log(self, generation: int) -> str:
        """The end of what ffmpeg complained about for this song (no web addresses: they carry the song's access keys)."""
        handle = self._logs.pop(generation, None)
        if handle is None:
            return ""
        try:
            handle.seek(0)
            text = handle.read()[-1500:].decode("utf-8", "replace").strip()
        except Exception:
            text = ""
        finally:
            self._drop_log(handle)
        return engine.scrub_urls(text)

    async def _ended(self, generation: int, error: Exception | None) -> None:
        try:
            ffmpeg_said = self._read_log(generation)
            if self.closed or generation != self._generation:
                return
            track, played = self.queue.current, self.watch.seconds()
            skipped, self._force_next = self._force_next, False
            self.watch.stop()
            broke = not skipped and (
                error is not None
                or (track is not None and played < SHORT_PLAY_SECONDS and (track.duration or 0) > SHORT_PLAY_SECONDS * 5)
            )
            if broke:
                why = engine.explain_ffmpeg(ffmpeg_said) or engine.explain_ffmpeg(str(error or ""))
                log.warning(
                    "A song ended early in guild %s after %.1f seconds (%s). Python said: %s. ffmpeg said: %s",
                    self.guild.id, played, why or "no known reason", engine.scrub_urls(str(error or "nothing")),
                    ffmpeg_said.replace("\n", " | ")[-600:] or "nothing",
                )
                if track is not None and self._retried is not track and played < RETRY_WITHIN_SECONDS:
                    # The first time a song breaks right away, look it up again (a fresh address, a plainer format) and
                    # play it once more before giving up on it.
                    self._retried = track
                    await self.play_next(retry=True)
                    return
                self._failures += 1
                if track is not None:
                    reason = f" ({why})" if why else ""
                    await self.tell(f"⚠️ **{engine._clean(track.label(), 80)}** stopped unexpectedly{reason}, so I moved on.", delete_after=NOTICE_SECONDS)
                if self._failures >= FAILURE_LIMIT:
                    await self.tell("⚠️ Songs keep breaking, so I've stopped. An admin can run `/music check`, and `/music test` to check the sound.")
                    await self.close(announce=False)
                    return
            else:
                self._failures = 0
                self._retried = None
            await self.play_next(skip=broke or skipped)
        except Exception:
            log.exception("The music queue hit a problem in guild %s", self.guild.id)

    async def _finished(self) -> None:
        await self._retire_message("✅ The queue is finished.")
        staying = self.cog.stays_here(self.guild)
        await self.tell(
            "✅ That's everything in the queue. Add more with `/music play`."
            + ("" if staying else " I'll leave in a few minutes if nothing's added."),
            delete_after=60,
        )
        self._cancel(self._idle_task)
        if staying:
            return  # 24/7 mode: I wait in this channel for the next song instead of leaving
        self._idle_task = asyncio.create_task(
            self._leave_after(IDLE_LEAVE_SECONDS, "Nothing was added for a while, so I left the voice channel.", only_if_idle=True)
        )

    async def _leave_after(self, seconds: float, why: str, *, only_if_idle: bool = False) -> None:
        try:
            await asyncio.sleep(seconds)
            if self.closed or (only_if_idle and self.active):
                return
            await self.close(announce=False)
            await self.tell(f"👋 {why}", delete_after=60)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Couldn't leave the voice channel of guild %s", self.guild.id)

    @staticmethod
    def _cancel(task: asyncio.Task | None) -> None:
        if task is not None and not task.done():
            task.cancel()

    def check_alone(self) -> None:
        """Leave after a while when no person is left in the voice channel; stay when somebody comes back."""
        voice = self.voice
        if voice is None or voice.channel is None:
            return
        if any(not member.bot for member in voice.channel.members) or self.cog.stays_here(self.guild):
            self._cancel(self._alone_task)
            self._alone_task = None
        elif self._alone_task is None or self._alone_task.done():
            self._alone_task = asyncio.create_task(
                self._leave_after(ALONE_LEAVE_SECONDS, "Everybody left the voice channel, so I did too.")
            )

    async def close(self, *, announce: bool = True) -> int:
        """Stop, forget the queue and leave the voice channel. Returns how many waiting songs were dropped."""
        if self.closed:
            return 0
        dropped = len(self.queue.pending)
        self.closed = True
        for task in (self._idle_task, self._alone_task):
            self._cancel(task)
        self.queue.clear()
        self.queue.current = None
        self.watch.stop()
        for handle in self._logs.values():
            self._drop_log(handle)
        self._logs.clear()
        voice = self.guild.voice_client
        if voice is not None:
            try:
                voice.stop()
                await voice.disconnect(force=True)
            except Exception:
                log.exception("Couldn't leave the voice channel of guild %s cleanly", self.guild.id)
        await self._retire_message("⏹️ Stopped." if announce else "⏹️ The music has stopped.")
        if self.cog.players.get(self.guild.id) is self:
            del self.cog.players[self.guild.id]
        self.cog.go_home_soon(self.guild)  # 24/7 mode: back to the waiting channel
        return dropped

    # ------------------------------------------------------------------ the "now playing" message

    def now_embed(self, track: Track | None = None) -> discord.Embed:
        track = track or self.queue.current
        embed = discord.Embed(color=COLOR_SUCCESS if not self.paused else COLOR_WARN)
        if track is None:
            embed.title = "🎶 Nothing is playing"
            embed.description = "Add a song with `/music play`."
            return embed
        embed.title = "⏸️ Paused" if self.paused else "🎶 Now playing"
        elapsed = self.watch.seconds()
        embed.description = (
            f"**{track.link(100)}**\n"
            f"`{engine.format_duration(elapsed)}` {engine.progress_bar(elapsed, track.duration)} `{engine.format_duration(track.duration)}`"
        )
        if track.requester_id:
            embed.add_field(name="Asked by", value=f"<@{track.requester_id}>")
        embed.add_field(name="Volume", value=f"{self.volume}%")
        embed.add_field(name="Loop", value=engine.LOOP_LABELS[self.queue.loop])
        upcoming = self.queue.pending[0] if self.queue.pending else None
        embed.add_field(
            name="Up next",
            value=(upcoming.link(60) if upcoming else "*nothing yet*") + (f"\n+{len(self.queue) - 1} more" if len(self.queue) > 1 else ""),
            inline=False,
        )
        if track.thumbnail.startswith("http"):
            embed.set_thumbnail(url=track.thumbnail)
        return embed

    async def _announce(self, track: Track) -> None:
        channel = self.text_channel()
        if channel is None:
            return
        await self._retire_message(None, delete=True)
        try:
            self.now_message = await channel.send(embed=self.now_embed(track), view=ControlsView(self.cog), allowed_mentions=QUIET)
        except discord.HTTPException:
            log.warning("Couldn't post the now-playing message in guild %s", self.guild.id)

    async def refresh(self) -> None:
        """Redraw the now-playing message (after a pause, a volume change, …)."""
        message = self.now_message
        if message is None or self.queue.current is None:
            return
        try:
            await message.edit(embed=self.now_embed())
        except discord.HTTPException:
            pass

    async def _retire_message(self, text: str | None, *, delete: bool = False) -> None:
        """Take the buttons off the old now-playing message (or remove it)."""
        message, self.now_message = self.now_message, None
        if message is None:
            return
        try:
            if delete:
                await message.delete()
            else:
                await message.edit(embed=discord.Embed(title=text, color=COLOR_NEUTRAL), view=None)
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ what members can do

    def pause(self) -> None:
        voice = self.voice
        if self.queue.current is None or voice is None or not voice.is_playing():
            raise ModError("Nothing is playing right now." if self.queue.current is None else "It's already paused.")
        voice.pause()
        self.watch.pause()

    def resume(self) -> None:
        voice = self.voice
        if self.queue.current is None or voice is None or not voice.is_paused():
            raise ModError("Nothing is paused right now.")
        voice.resume()
        self.watch.resume()

    def skip(self) -> Track:
        track = self.queue.current
        voice = self.voice
        if track is None or voice is None:
            raise ModError("Nothing is playing right now.")
        self.votes.reset()
        if voice.is_playing() or voice.is_paused():
            self._force_next = True
            voice.stop()  # the player's "song ended" call moves on to the next one
        else:
            self._skip_requested = True  # between songs: the next one is dropped as soon as it's ready
        return track

    def set_volume(self, percent: int) -> int:
        self.volume = engine.clamp_volume(percent)
        voice = self.voice
        source = getattr(voice, "source", None) if voice is not None else None
        if source is not None and hasattr(source, "volume"):
            source.volume = self.volume / 100
        return self.volume

    def cycle_loop(self) -> str:
        modes = engine.LOOP_MODES
        self.queue.loop = modes[(modes.index(self.queue.loop) + 1) % len(modes)]
        return self.queue.loop


class ControlsView(discord.ui.View):
    """The buttons under the now-playing message."""

    def __init__(self, cog: "Music") -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(emoji="⏯️", style=discord.ButtonStyle.secondary, row=0)
    async def pause_resume(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "pause_resume")

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "skip")

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "stop")

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0)
    async def loop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "loop")

    @discord.ui.button(emoji="🔀", style=discord.ButtonStyle.secondary, row=0)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "shuffle")

    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, row=1)
    async def quieter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "quieter")

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, row=1)
    async def louder(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog.press(interaction, "louder")


class Music(commands.Cog):
    """Plays songs in the voice channel of whoever asks, in one dedicated text channel."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self.sources = sources_mod.Sources()
        self.make_source: Callable[..., Any] = self._ffmpeg_source
        self._locks: dict[int, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._ffmpeg: str | None = None
        self._stay: dict[int, int] = {}  # server id -> the voice channel I wait in all day (24/7 mode)
        self._limits: dict[int, engine.RejoinLimit] = {}
        self._homing: set[int] = set()  # servers where I'm going back to the waiting channel right now
        self._stopping = False

    async def cog_load(self) -> None:
        engine.set_youtube(getattr(self.bot.config, "music_youtube", True))  # MUSIC_YOUTUBE=false in .env switches it off
        self.sources.cookie_file = (getattr(self.bot.config, "music_cookies_file", "") or "").strip()  # MUSIC_COOKIES_FILE in .env
        sources_mod.tool_paths()
        problem = sources_mod.davey_problem()
        if problem:
            log.error("Music will be silent: %s", problem)
        self.stay_check.start()

    async def cog_unload(self) -> None:
        self._stopping = True  # closing the players below must not send me back to the waiting channel
        self.stay_check.cancel()
        for player in list(self.players.values()):
            await player.close(announce=False)
        await self.sources.close()
        for task in list(self._tasks):
            task.cancel()

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    def _later(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _ffmpeg_source(self, url: str, volume: float, headers: dict[str, str] | None = None) -> Any:
        self._ffmpeg = self._ffmpeg or sources_mod.find_ffmpeg()
        if self._ffmpeg is None:
            raise MusicError(
                f"I can't find ffmpeg, which turns songs into sound. Run {engine.rerun_launcher()} again (it installs it), "
                "or ask the server admin to run `/music check`."
            )
        before = FFMPEG_BEFORE
        sent = engine.ffmpeg_header_option(headers or {})
        if sent:  # what the site asked for (its User-Agent and so on); never any cookies
            before += " -headers " + shlex.quote(sent)
        ffmpeg_log = tempfile.TemporaryFile()  # what ffmpeg complains about lands here, so a failure can be explained
        try:
            audio = discord.FFmpegPCMAudio(url, executable=self._ffmpeg, before_options=before, options="-vn", stderr=ffmpeg_log)
        except discord.ClientException as error:
            ffmpeg_log.close()
            raise MusicError("ffmpeg wouldn't start. Ask the server admin to run `/music check`.") from error
        source = discord.PCMVolumeTransformer(audio, volume=volume)
        source.ffmpeg_log = ffmpeg_log  # type: ignore[attr-defined]
        return source

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def config(self, guild_id: int) -> dict[str, Any] | None:
        return await self.bot.db.get_json(guild_id, KEY)

    async def configure(self, guild: discord.Guild) -> tuple[discord.TextChannel, bool, list[str]]:
        """Create (or reuse) the music channel in the Bot Zone and post the how-to. Returns (channel, created, problems)."""
        async with self._lock(guild.id):
            config = dict(await self.config(guild.id) or {})
            category, _ = await ensure_category(self.bot, guild)
            channel, created, problems = await ensure_channel(
                guild, MUSIC_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
            if config.get("channel_id") != channel.id:
                config["guide_id"] = None  # messages of an older channel are gone
            config.update(channel_id=channel.id, commands_only=True)
            config.setdefault("volume", engine.DEFAULT_VOLUME)
            await self.bot.db.set_json(guild.id, KEY, config)
            if config.get("guide_id"):
                await self._refresh_guide(channel, config["guide_id"])  # an older copy may describe things that changed
            if not config.get("guide_id"):
                earlier = None if created else await find_bot_message(channel, self.bot.user.id, titles=(GUIDE_TITLE,))
                if earlier is not None:
                    config["guide_id"] = earlier.id
                else:
                    try:
                        message = await channel.send(embed=self._guide_embed())
                    except discord.HTTPException:
                        problems.append(f"I couldn't post the music how-to in {channel.mention}.")
                    else:
                        config["guide_id"] = message.id
                        try:
                            await message.pin(reason="How the music bot works")
                        except discord.HTTPException:
                            log.info("Couldn't pin the music how-to (missing Pin Messages, or 50 pins already)")
                await self.bot.db.set_json(guild.id, KEY, config)
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None:
            rules.forget(guild.id)  # after the save, so the rules apply straight away
        return channel, created, problems

    async def _refresh_guide(self, channel: discord.TextChannel, message_id: int) -> None:
        """Bring the posted how-to up to date (best effort: if it can't be found or edited it is simply left as it is)."""
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(embed=self._guide_embed())
        except discord.HTTPException:
            log.info("Couldn't refresh the music how-to in %s", channel.id)

    @staticmethod
    def _guide_embed() -> discord.Embed:
        if engine.YOUTUBE:
            embed = discord.Embed(title=GUIDE_TITLE, description=GUIDE_TEXT, color=COLOR_INFO)
            embed.set_footer(text="Songs come from YouTube and similar sites; Spotify links are matched to a playable version.")
        else:
            embed = discord.Embed(title=GUIDE_TITLE, description=GUIDE_TEXT_NO_YOUTUBE, color=COLOR_INFO)
            embed.set_footer(text="Songs are found on SoundCloud; Spotify links are matched to a SoundCloud version, which may not be the exact recording.")
        return embed

    def missing(self) -> list[str]:
        """Plain names of the parts that are missing on this computer (empty when music can work)."""
        return [part.name for part in sources_mod.missing_parts()]

    # ------------------------------------------------------------------ checks shared by the commands

    async def _home_check(self, interaction: discord.Interaction) -> int | None:
        """Music commands only work in the music channel. Returns that channel's id."""
        config = await self.config(interaction.guild.id)
        if not config or not config.get("channel_id"):
            raise ModError("The music bot isn't set up yet. An admin can run `/music setup` (or `/setup`).")
        home = interaction.guild.get_channel(config["channel_id"])
        if home is None:
            return None  # the channel was deleted: work anywhere rather than nowhere, until it is set up again
        here = getattr(interaction, "channel", None)
        if interaction.channel_id != home.id and getattr(here, "parent_id", None) != home.id:
            raise ModError(f"🚫 Music commands only work in {home.mention}. Head over there!")
        return home.id

    @staticmethod
    def _voice_channel_of(member: discord.abc.User) -> Any:
        state = getattr(member, "voice", None)
        channel = getattr(state, "channel", None)
        if channel is None:
            raise ModError("Join a voice channel first, then ask for a song. I'll come to you.")
        return channel

    @staticmethod
    def _check_voice_channel(channel: Any) -> None:
        if isinstance(channel, discord.StageChannel):
            raise ModError("I can't play music in a Stage channel. Join a normal voice channel instead.")
        me = channel.guild.me
        permissions = channel.permissions_for(me)
        missing = [
            label
            for label, allowed in (("View Channel", permissions.view_channel), ("Connect", permissions.connect), ("Speak", permissions.speak))
            if not allowed
        ]
        if missing:
            raise ModError(f"I need the **{' and '.join(missing)}** permission in {channel.mention} to play music there.")
        limit = getattr(channel, "user_limit", 0)
        if limit and len(channel.members) >= limit and me not in channel.members and not (permissions.administrator or permissions.move_members):
            raise ModError(f"{channel.mention} is full, so I can't join it.")

    def _busy_elsewhere(self, guild: discord.Guild, channel: Any) -> Any:
        """The voice channel I'm busy playing in for other people, if it's not the one asked from."""
        voice, player = guild.voice_client, self.players.get(guild.id)
        if voice is None or not voice.is_connected() or voice.channel is None or voice.channel.id == channel.id:
            return None
        if player is not None and player.active and any(not member.bot for member in voice.channel.members):
            return voice.channel
        return None

    async def _control_player(self, interaction: discord.Interaction) -> GuildPlayer:
        """For commands that act on the music: it must be playing, and the member must be listening (staff may always)."""
        await self._home_check(interaction)
        return await self._player_for_member(interaction.guild, interaction.user)

    async def _player_for_member(self, guild: discord.Guild, member: discord.Member) -> GuildPlayer:
        player = self.players.get(guild.id)
        if player is None or player.closed or player.voice is None:
            raise ModError("I'm not playing anything right now. Start with `/music play`.")
        channel = player.voice.channel
        listening = getattr(getattr(member, "voice", None), "channel", None)
        if listening is None or listening.id != channel.id:
            if not await ranks.is_staff(self.bot.db, member):
                raise ModError(f"Join {channel.mention} to control the music.")
        return player

    # ------------------------------------------------------------------ asking for songs

    music = app_commands.Group(name="music", description="Play music in a voice channel", guild_only=True)

    @music.command(name="play", description="Play a song: type its name, or paste a link (YouTube, Spotify, SoundCloud…)")
    @app_commands.describe(song="A song name, or a link")
    async def music_play(self, interaction: discord.Interaction, song: app_commands.Range[str, 1, engine.MAX_QUERY]) -> None:
        await self._request(interaction, song, front=False)

    @music.command(name="playnext", description="Like /music play, but the song plays right after this one")
    @app_commands.describe(song="A song name, or a link")
    async def music_playnext(self, interaction: discord.Interaction, song: app_commands.Range[str, 1, engine.MAX_QUERY]) -> None:
        await self._request(interaction, song, front=True)

    async def _check_request(self, interaction: discord.Interaction) -> tuple[int, Any]:
        """What every request for songs needs first. Returns (the text channel to talk in, the voice channel to play in)."""
        guild, member = interaction.guild, interaction.user
        text_channel_id = await self._home_check(interaction) or interaction.channel_id
        channel = self._voice_channel_of(member)
        self._check_voice_channel(channel)
        if sources_mod.davey_problem():  # nobody would hear it: say so instead of playing into the void
            raise ModError("🔇 I can't make any sound right now: the voice part on my computer is the wrong version. "
                           "The server admin can see how to fix it with `/music check`.")
        busy = self._busy_elsewhere(guild, channel)
        if busy is not None:
            raise ModError(f"I'm already playing in {busy.mention}. Join it to add songs, or wait until it's finished.")
        return text_channel_id, channel

    def _room_for(self, guild: discord.Guild, member: discord.abc.User) -> int:
        """How many more songs this member may add right now (raises when it is none)."""
        player = self.players.get(guild.id)
        allowed = engine.MAX_QUEUE if player is None else player.queue.room
        mine = 0 if player is None else sum(1 for t in player.queue.pending if t.requester_id == member.id)
        if allowed <= 0:
            raise ModError(f"The queue is full ({engine.MAX_QUEUE} songs). Wait for a few to play.")
        if mine >= MAX_PER_PERSON:
            raise ModError(f"You already have {mine} songs waiting. Let some play first.")
        return min(allowed, MAX_PER_PERSON - mine)

    async def _request(self, interaction: discord.Interaction, text: str, *, front: bool) -> None:
        guild, member = interaction.guild, interaction.user
        text_channel_id, channel = await self._check_request(interaction)
        query = engine.classify(text)
        if query.kind == "empty":
            raise ModError("Tell me a song name, or paste a link.")
        if query.kind == "unsupported":
            raise ModError(query.value)
        self._room_for(guild, member)

        await interaction.response.defer()  # from here on everything is public: requests are visible to the whole channel
        try:
            found = await self.sources.lookup(query, requester_id=member.id, requester_name=_name(member))
            player = await self._join(guild, channel, text_channel_id)
        except (MusicError, ModError) as error:
            await self._fail(interaction, getattr(error, "message", None) or str(error))
            return
        except Exception:
            log.exception("Music request failed in guild %s", guild.id)
            await self._fail(interaction, "Something went wrong with that request. Try again in a moment.")
            return

        tracks = found.tracks[: max(0, MAX_PER_PERSON - sum(1 for t in player.queue.pending if t.requester_id == member.id))]
        was_idle = player.queue.current is None
        first_position = len(player.queue) + 1
        added = player.queue.add(tracks, front=front)
        if added == 0:
            await self._fail(interaction, "The queue is full, so nothing was added.")
            if not player.active:
                await player.close(announce=False)
            return
        await interaction.edit_original_response(
            embed=self._added_embed(member, found, tracks[:added], added, first_position, was_idle, front),
            allowed_mentions=QUIET,
        )
        if was_idle:
            await player.start_if_idle()

    async def _fail(self, interaction: discord.Interaction, text: str) -> None:
        """A request that couldn't be done: say so where everybody can see it, then tidy it away after a bit."""
        try:
            await interaction.edit_original_response(content=f"❌ {text}", embed=None)
        except discord.HTTPException:
            return
        self._later(self._delete_later(interaction))

    @staticmethod
    async def _delete_later(interaction: discord.Interaction) -> None:
        await asyncio.sleep(NOTICE_SECONDS)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            pass

    def _added_embed(
        self, member: discord.abc.User, found: sources_mod.Lookup, tracks: list[Track], added: int,
        first_position: int, was_idle: bool, front: bool,
    ) -> discord.Embed:
        embed = discord.Embed(color=COLOR_INFO)
        if found.is_list:
            embed.title = f"🎶 Added {added} song{'s' if added != 1 else ''}" + (f" from “{truncate(found.title, 60)}”" if found.title else "")
            shown = [f"• {t.link(70)}" for t in tracks[:5]]
            if added > len(shown):
                shown.append(f"…and {added - len(shown)} more")
            if found.cut or len(found.tracks) > added:
                shown.append(f"*Only {added} fit — the queue holds {engine.MAX_QUEUE} songs and each person up to {MAX_PER_PERSON}.*")
            embed.description = "\n".join(shown)
        else:
            track = tracks[0]
            embed.title = "▶️ Starting now" if was_idle else ("⏭️ Up next" if front else "🎶 Added to the queue")
            embed.description = f"**{track.link(100)}**"
            embed.add_field(name="Length", value=engine.format_duration(track.duration))
            if not was_idle:
                embed.add_field(name="Position", value=str(1 if front else first_position))
            if track.thumbnail.startswith("http"):
                embed.set_thumbnail(url=track.thumbnail)
        embed.set_footer(text=f"Asked by {_name(member)}")
        return embed

    async def _join(self, guild: discord.Guild, channel: Any, text_channel_id: int) -> GuildPlayer:
        """The player for this server, connected to `channel` (moving or connecting as needed)."""
        async with self._lock(guild.id):
            busy = self._busy_elsewhere(guild, channel)
            if busy is not None:
                raise ModError(f"I'm already playing in {busy.mention}. Join it to add songs, or wait until it's finished.")
            voice = guild.voice_client
            if voice is not None and voice.is_connected():
                if voice.channel.id != channel.id:
                    await voice.move_to(channel)
            else:
                await self._connect(channel)
            player = self.players.get(guild.id)
            if player is None or player.closed:
                config = await self.config(guild.id) or {}
                player = GuildPlayer(self, guild, engine.clamp_volume(config.get("volume", engine.DEFAULT_VOLUME)))
                self.players[guild.id] = player
            player.text_channel_id = text_channel_id
            player.check_alone()
            return player

    async def _connect(self, channel: Any) -> None:
        try:
            await channel.connect(timeout=CONNECT_TIMEOUT, reconnect=True, self_deaf=True)
        except asyncio.TimeoutError as error:
            raise ModError(f"I couldn't join {channel.mention} in time. Check that I may Connect and Speak there, then try again.") from error
        except RuntimeError as error:  # discord.py says which voice library is missing
            log.warning("Voice isn't available: %s", error)
            raise ModError(
                f"Voice isn't set up on this computer yet. {engine.rerun_sentence()}; "
                "if it still fails, ask the server admin to run `/music check`."
            ) from error
        except discord.ClientException as error:
            log.warning("Couldn't join voice: %s", error)
            raise ModError("I'm already in a voice channel here, or Discord is still closing my old connection. Try again in a few seconds.") from error
        except discord.HTTPException as error:
            log.warning("Couldn't join voice: %s", error)
            raise ModError(f"Discord wouldn't let me into {channel.mention}. Check my Connect and Speak permissions.") from error

    # ------------------------------------------------------------------ controlling the music

    @music.command(name="pause", description="Pause the music")
    async def music_pause(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        player.pause()
        await interaction.response.send_message(f"⏸️ {interaction.user.mention} paused the music.", allowed_mentions=QUIET)
        await player.refresh()

    @music.command(name="resume", description="Carry on playing")
    async def music_resume(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        player.resume()
        await interaction.response.send_message(f"▶️ {interaction.user.mention} resumed the music.", allowed_mentions=QUIET)
        await player.refresh()

    @music.command(name="skip", description="Skip the song that's playing (a vote, if the server uses vote-to-skip)")
    async def music_skip(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        outcome = await self.skip_or_vote(player, interaction.user)
        if outcome.public:
            await interaction.response.send_message(outcome.public, allowed_mentions=QUIET)
        else:
            await interaction.response.send_message(outcome.private, ephemeral=True)

    async def skip_or_vote(self, player: GuildPlayer, user: discord.abc.User) -> SkipOutcome:
        """Skip the song, or count a vote to skip it when the server uses vote-to-skip.

        Skipping is at once for staff, for the person who asked for the song, and when only one person is listening.
        Otherwise it takes more than half of the people in the voice channel."""
        track, voice = player.queue.current, player.voice
        if track is None or voice is None:
            raise ModError("Nothing is playing right now.")
        label = engine._clean(track.label(), 80)
        config = await self.config(player.guild.id) or {}
        listeners = [m for m in getattr(voice.channel, "members", []) if not getattr(m, "bot", False)]
        at_once = (
            not config.get("vote_skip")
            or len(listeners) <= 1
            or track.requester_id == user.id
            or await ranks.is_staff(self.bot.db, user)
        )
        if at_once:
            player.skip()
            return SkipOutcome(True, f"⏭️ {user.mention} skipped **{label}**.", "⏭️ Skipped.")
        result = player.votes.add(user.id, [m.id for m in listeners])
        if result.passed:
            player.skip()
            return SkipOutcome(True, f"⏭️ **{label}** was skipped by vote ({result.votes}/{result.needed}).", "⏭️ Your vote skipped it.")
        count = f"{result.votes} of {result.needed} votes needed"
        if result.already:
            return SkipOutcome(False, "", f"🗳️ You already voted to skip this song ({count}).")
        return SkipOutcome(False, f"🗳️ {user.mention} voted to skip **{label}** ({count}).", f"🗳️ Your vote is counted ({count}).")

    @music.command(name="stop", description="Stop the music, clear the queue and leave the voice channel")
    async def music_stop(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        dropped = await player.close()
        extra = f" {dropped} waiting song{'s' if dropped != 1 else ''} cleared." if dropped else ""
        await interaction.response.send_message(f"⏹️ {interaction.user.mention} stopped the music.{extra} See you!", allowed_mentions=QUIET)

    @music.command(name="volume", description="Show or change the volume (1-100%)")
    @app_commands.describe(level="The new volume, from 1 to 100. Leave empty to see the current one")
    async def music_volume(self, interaction: discord.Interaction, level: Optional[app_commands.Range[int, 1, 100]] = None) -> None:
        await self._home_check(interaction)
        if level is None:
            player = self.players.get(interaction.guild.id)
            current = player.volume if player else engine.clamp_volume((await self.config(interaction.guild.id) or {}).get("volume", engine.DEFAULT_VOLUME))
            await interaction.response.send_message(f"🔊 The volume is **{current}%**.", ephemeral=True)
            return
        player = await self._control_player(interaction)
        await self._set_volume(player, level)
        await interaction.response.send_message(f"🔊 {interaction.user.mention} set the volume to **{player.volume}%**.", allowed_mentions=QUIET)

    async def _set_volume(self, player: GuildPlayer, level: int) -> None:
        player.set_volume(level)
        config = dict(await self.config(player.guild.id) or {})
        config["volume"] = player.volume  # the next time I'm called in, I start at the same volume
        await self.bot.db.set_json(player.guild.id, KEY, config)
        await player.refresh()

    @music.command(name="shuffle", description="Shuffle the songs that are waiting")
    async def music_shuffle(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        if len(player.queue) < 2:
            raise ModError("There need to be at least two songs waiting to shuffle them.")
        player.queue.shuffle()
        await interaction.response.send_message(f"🔀 {interaction.user.mention} shuffled the queue.", allowed_mentions=QUIET)
        await player.refresh()

    @music.command(name="loop", description="Repeat the song, the whole queue, or nothing")
    @app_commands.describe(mode="What to repeat")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Off", value="off"),
            app_commands.Choice(name="This song", value="track"),
            app_commands.Choice(name="The whole queue", value="queue"),
        ]
    )
    async def music_loop(self, interaction: discord.Interaction, mode: str) -> None:
        player = await self._control_player(interaction)
        if mode not in engine.LOOP_MODES:
            raise ModError("Pick off, this song, or the whole queue.")
        player.queue.loop = mode
        await interaction.response.send_message(f"🔁 {engine.LOOP_LABELS[mode]}.", allowed_mentions=QUIET)
        await player.refresh()

    @music.command(name="remove", description="Take a waiting song out of the queue (use its number from /music queue)")
    @app_commands.describe(position="The song's number in the queue")
    async def music_remove(self, interaction: discord.Interaction, position: app_commands.Range[int, 1, engine.MAX_QUEUE]) -> None:
        player = await self._control_player(interaction)
        track = self._or_error(player.queue.remove, position)
        await interaction.response.send_message(
            f"🗑️ {interaction.user.mention} removed **{engine._clean(track.label(), 80)}** from the queue.", allowed_mentions=QUIET
        )

    @music.command(name="move", description="Move a waiting song to another place in the queue")
    @app_commands.describe(position="The song's number now", to="The number it should have")
    async def music_move(
        self, interaction: discord.Interaction,
        position: app_commands.Range[int, 1, engine.MAX_QUEUE], to: app_commands.Range[int, 1, engine.MAX_QUEUE],
    ) -> None:
        player = await self._control_player(interaction)
        track = self._or_error(player.queue.move, position, to)
        await interaction.response.send_message(
            f"↕️ {interaction.user.mention} moved **{engine._clean(track.label(), 80)}** to place {min(to, len(player.queue))}.", allowed_mentions=QUIET
        )

    @music.command(name="jump", description="Play a waiting song next (use its number from /music queue)")
    @app_commands.describe(position="The song's number in the queue")
    async def music_jump(self, interaction: discord.Interaction, position: app_commands.Range[int, 1, engine.MAX_QUEUE]) -> None:
        player = await self._control_player(interaction)
        track = self._or_error(player.queue.jump, position)
        if player.queue.current is not None:
            player.skip()
        await interaction.response.send_message(
            f"⏩ {interaction.user.mention} jumped to **{engine._clean(track.label(), 80)}**.", allowed_mentions=QUIET
        )

    @music.command(name="clear", description="Empty the queue (what's playing keeps playing)")
    async def music_clear(self, interaction: discord.Interaction) -> None:
        player = await self._control_player(interaction)
        count = player.queue.clear()
        if not count:
            raise ModError("The queue is already empty.")
        await interaction.response.send_message(
            f"🧹 {interaction.user.mention} cleared {count} song{'s' if count != 1 else ''} from the queue.", allowed_mentions=QUIET
        )

    @staticmethod
    def _or_error(action: Callable[..., Track], *args: int) -> Track:
        try:
            return action(*args)
        except MusicError as error:
            raise ModError(error.message) from error

    # ------------------------------------------------------------------ looking at the music

    @music.command(name="queue", description="See what's playing and what's waiting")
    @app_commands.describe(page="Which page of the queue")
    async def music_queue(self, interaction: discord.Interaction, page: app_commands.Range[int, 1, 50] = 1) -> None:
        await self._home_check(interaction)
        player = self.players.get(interaction.guild.id)
        if player is None or not player.active:
            await interaction.response.send_message("The queue is empty. Add a song with `/music play`.", ephemeral=True)
            return
        queue = player.queue
        pages = engine.page_count(queue)
        page = min(page, pages)
        embed = discord.Embed(title="🎶 The queue", color=COLOR_INFO)
        if queue.current is not None:
            embed.add_field(
                name="Playing now",
                value=f"{queue.current.link(80)} · `{engine.format_duration(player.watch.seconds())}` / `{engine.format_duration(queue.current.duration)}`",
                inline=False,
            )
        embed.add_field(name="Up next", value=engine.format_queue(queue, page), inline=False)
        total = engine.format_duration(queue.total_seconds())
        embed.set_footer(text=f"Page {page}/{pages} · {len(queue)} waiting · {total} · {engine.LOOP_LABELS[queue.loop]}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @music.command(name="nowplaying", description="Show the song that's playing")
    async def music_nowplaying(self, interaction: discord.Interaction) -> None:
        await self._home_check(interaction)
        player = self.players.get(interaction.guild.id)
        if player is None or player.queue.current is None:
            await interaction.response.send_message("Nothing is playing right now.", ephemeral=True)
            return
        await interaction.response.send_message(embed=player.now_embed(), ephemeral=True)

    # ------------------------------------------------------------------ saved playlists

    @music.command(name="playlist", description="Saved playlists: save the queue, play one, see them all, or delete one")
    @app_commands.describe(action="What to do", name="The playlist's name (not needed to see the list)")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Save the songs that are in the queue now", value="save"),
            app_commands.Choice(name="Play a saved playlist", value="play"),
            app_commands.Choice(name="Show the saved playlists", value="list"),
            app_commands.Choice(name="Delete a saved playlist", value="delete"),
        ]
    )
    async def music_playlist(
        self, interaction: discord.Interaction, action: str, name: Optional[app_commands.Range[str, 1, engine.MAX_PLAYLIST_NAME]] = None
    ) -> None:
        try:
            if action == "list":
                await self._home_check(interaction)
                records = engine.read_playlists(await self.bot.db.get_json(interaction.guild.id, engine.PLAYLISTS_KEY))
                await interaction.response.send_message(
                    embed=discord.Embed(title="💾 Saved playlists", description=truncate(engine.format_playlists(records), 4000), color=COLOR_INFO),
                    ephemeral=True,
                )
                return
            if action not in ("save", "play", "delete"):
                raise ModError("Pick what to do with the playlist: save, play or delete.")
            label = engine.clean_playlist_name(name)
            if action == "save":
                await self._playlist_save(interaction, label)
            elif action == "play":
                await self._playlist_play(interaction, label)
            else:
                await self._playlist_delete(interaction, label)
        except MusicError as error:
            raise ModError(error.message) from error

    @music_playlist.autocomplete("name")
    async def playlist_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        records = engine.read_playlists(await self.bot.db.get_json(interaction.guild.id, engine.PLAYLISTS_KEY))
        needle = engine.playlist_key(current)
        names = sorted((r["name"] for r in records.values() if needle in engine.playlist_key(r["name"])), key=engine.playlist_key)
        return [app_commands.Choice(name=truncate(n, 100), value=n[: engine.MAX_PLAYLIST_NAME]) for n in names[:25]]

    async def _playlist_save(self, interaction: discord.Interaction, label: str) -> None:
        guild, member = interaction.guild, interaction.user
        player = await self._control_player(interaction)
        songs = ([player.queue.current] if player.queue.current is not None else []) + list(player.queue.pending)
        if not songs:
            raise ModError("The queue is empty, so there's nothing to save. Add some songs first.")
        async with self._lock(guild.id):
            records = engine.read_playlists(await self.bot.db.get_json(guild.id, engine.PLAYLISTS_KEY))
            key = engine.playlist_key(label)
            old = records.get(key)
            if old is not None and old.get("by") != member.id and not await ranks.is_staff(self.bot.db, member):
                raise ModError(f"There is already a playlist called “{engine._clean(label, 40)}” made by someone else. Pick another name.")
            if old is None and len(records) >= engine.MAX_PLAYLISTS:
                raise ModError(f"This server already has {engine.MAX_PLAYLISTS} playlists. Delete one with `/music playlist` first.")
            record = engine.playlist_record(label, member.id, _name(member), songs)
            if not record["songs"]:
                raise ModError("None of the songs in the queue can be saved.")
            records[key] = record
            await self.bot.db.set_json(guild.id, engine.PLAYLISTS_KEY, records)
        saved = len(record["songs"])
        extra = f" Only the first {engine.MAX_PLAYLIST_SONGS} fit." if len(songs) > engine.MAX_PLAYLIST_SONGS else ""
        verb = "updated" if old is not None else "saved"
        await interaction.response.send_message(
            f"💾 {member.mention} {verb} the playlist **{engine._clean(label, 40)}** ({saved} song{'s' if saved != 1 else ''}).{extra}",
            allowed_mentions=QUIET,
        )

    async def _playlist_play(self, interaction: discord.Interaction, label: str) -> None:
        guild, member = interaction.guild, interaction.user
        text_channel_id, channel = await self._check_request(interaction)
        records = engine.read_playlists(await self.bot.db.get_json(guild.id, engine.PLAYLISTS_KEY))
        record = records.get(engine.playlist_key(label))
        if record is None:
            raise ModError(f"There's no playlist called “{engine._clean(label, 40)}”. `/music playlist` with *Show the saved playlists* lists them.")
        room = self._room_for(guild, member)
        tracks: list[Track] = []
        unusable = 0
        for entry in record["songs"]:
            track = engine.track_from_entry(entry, member.id, _name(member))
            if track is None or (not engine.YOUTUBE and track.url and engine.is_youtube_url(track.url)):
                unusable += 1
                continue
            tracks.append(track)
        if not tracks:
            raise ModError("None of the songs in that playlist can be played here.")
        await interaction.response.defer()
        try:
            player = await self._join(guild, channel, text_channel_id)
        except (MusicError, ModError) as error:
            await self._fail(interaction, getattr(error, "message", None) or str(error))
            return
        except Exception:
            log.exception("Music playlist failed in guild %s", guild.id)
            await self._fail(interaction, "Something went wrong with that request. Try again in a moment.")
            return
        mine = sum(1 for t in player.queue.pending if t.requester_id == member.id)
        tracks = tracks[: max(0, min(room, MAX_PER_PERSON - mine))]
        was_idle = player.queue.current is None
        first_position = len(player.queue) + 1
        added = player.queue.add(tracks)
        if added == 0:
            await self._fail(interaction, "The queue is full, so nothing was added.")
            if not player.active:
                await player.close(announce=False)
            return
        found = sources_mod.Lookup(tracks, title=record["name"], is_list=True)
        embed = self._added_embed(member, found, tracks[:added], added, first_position, was_idle, False)
        notes = []
        if len(record["songs"]) - unusable > added:
            notes.append(f"{len(record['songs']) - unusable - added} didn't fit in the queue")
        if unusable:
            notes.append(f"{unusable} couldn't be used")
        if notes:
            embed.description = (embed.description or "") + f"\n*Left out: {', '.join(notes)}.*"
        await interaction.edit_original_response(embed=embed, allowed_mentions=QUIET)
        if was_idle:
            await player.start_if_idle()

    async def _playlist_delete(self, interaction: discord.Interaction, label: str) -> None:
        guild, member = interaction.guild, interaction.user
        await self._home_check(interaction)
        async with self._lock(guild.id):
            records = engine.read_playlists(await self.bot.db.get_json(guild.id, engine.PLAYLISTS_KEY))
            key = engine.playlist_key(label)
            record = records.get(key)
            if record is None:
                raise ModError(f"There's no playlist called “{engine._clean(label, 40)}”.")
            if record.get("by") != member.id and not await ranks.is_staff(self.bot.db, member):
                raise ModError("Only the person who saved a playlist, or the staff, can delete it.")
            del records[key]
            if records:
                await self.bot.db.set_json(guild.id, engine.PLAYLISTS_KEY, records)
            else:
                await self.bot.db.delete_json(guild.id, engine.PLAYLISTS_KEY)
        await interaction.response.send_message(f"🗑️ Deleted the playlist **{engine._clean(record['name'], 40)}**.", ephemeral=True)

    # ------------------------------------------------------------------ the buttons

    async def press(self, interaction: discord.Interaction, action: str) -> None:
        """A button under the now-playing message. Answers are private so the channel stays clean."""
        try:
            player = await self._player_for_member(interaction.guild, interaction.user)
            text = await self._do_button(player, action, interaction.user)
        except ModError as error:
            text = str(error)
        await interaction.response.send_message(text, ephemeral=True)

    async def _do_button(self, player: GuildPlayer, action: str, user: discord.abc.User) -> str:
        if action == "pause_resume":
            if player.paused:
                player.resume()
                text = "▶️ Resumed."
            else:
                player.pause()
                text = "⏸️ Paused."
            await player.refresh()
            return text
        if action == "skip":
            outcome = await self.skip_or_vote(player, user)
            if outcome.public:
                await player.tell(outcome.public)
            return outcome.private
        if action == "stop":
            await player.close()
            await player.tell(f"⏹️ {user.mention} stopped the music. See you!")
            return "⏹️ Stopped."
        if action == "loop":
            mode = player.cycle_loop()
            await player.refresh()
            return f"🔁 {engine.LOOP_LABELS[mode]}."
        if action == "shuffle":
            if len(player.queue) < 2:
                raise ModError("There need to be at least two songs waiting to shuffle them.")
            player.queue.shuffle()
            return "🔀 Shuffled."
        if action in ("quieter", "louder"):
            step = engine.VOLUME_STEP if action == "louder" else -engine.VOLUME_STEP
            await self._set_volume(player, player.volume + step)
            return f"🔊 Volume {player.volume}%."
        raise ModError("That button doesn't do anything any more.")

    # ------------------------------------------------------------------ voice connection events

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState) -> None:
        me = member.guild.me
        if me is not None and member.id == me.id and member.guild.id in self._stay and before.channel != after.channel:
            if after.channel is None or after.channel.id != self._stay[member.guild.id]:
                self.go_home_soon(member.guild)  # disconnected, or moved by somebody: back to the waiting channel
        player = self.players.get(member.guild.id)
        if player is None:
            return
        try:
            me = member.guild.me
            if me is not None and member.id == me.id:
                if after.channel is None and before.channel is not None:
                    # Somebody disconnected me, or the channel was deleted: forget everything.
                    await player.close(announce=False)
                elif after.channel is not None:
                    player.check_alone()
                return
            voice = player.voice
            if voice is not None and voice.channel is not None and voice.channel in (before.channel, after.channel):
                player.check_alone()
        except Exception:
            log.exception("Couldn't handle a voice change in guild %s", member.guild.id)

    # ------------------------------------------------------------------ 24/7 mode: waiting in one voice channel

    async def load_stays(self) -> None:
        """Read which servers use 24/7 mode (at start-up)."""
        for guild in list(self.bot.guilds):
            await self.load_stay(guild.id)

    async def load_stay(self, guild_id: int) -> None:
        """Remember (or forget) this server's waiting channel from its saved settings."""
        try:
            config = await self.config(guild_id) or {}
        except Exception:
            log.exception("Couldn't read the music settings of guild %s", guild_id)
            return
        channel_id = config.get("stay_channel_id")
        if isinstance(channel_id, int) and channel_id:
            self._stay[guild_id] = channel_id
        else:
            self._stay.pop(guild_id, None)

    def stay_channel(self, guild: discord.Guild) -> Any:
        channel_id = self._stay.get(guild.id)
        return guild.get_channel(channel_id) if channel_id else None

    def stays_here(self, guild: discord.Guild) -> bool:
        """Am I in this server's waiting channel right now? (Then nothing makes me leave.)"""
        channel, voice = self.stay_channel(guild), guild.voice_client
        return bool(channel is not None and voice is not None and voice.is_connected() and voice.channel is not None and voice.channel.id == channel.id)

    def go_home_soon(self, guild: discord.Guild) -> None:
        """After a player closed: go back to the waiting channel (when there is one)."""
        if not self._stopping and guild.id in self._stay:
            self._later(self.go_home(guild))

    async def go_home(self, guild: discord.Guild, *, delay: float | None = None) -> str:
        """Join (or return to) the waiting channel. Returns a plain-words problem, or "" when all is well or there is nothing to do."""
        if self._stopping or guild.id in self._homing or guild.id not in self._stay:
            return ""
        self._homing.add(guild.id)
        try:
            await asyncio.sleep(STAY_REJOIN_DELAY if delay is None else delay)
            channel = self.stay_channel(guild)
            if self._stopping or channel is None:
                return ""
            player = self.players.get(guild.id)
            if player is not None and not player.closed and player.active:
                return ""  # people are listening elsewhere right now; I go back when they are done
            voice = guild.voice_client
            if voice is not None and voice.is_connected() and voice.channel is not None and voice.channel.id == channel.id:
                return ""
            limit = self._limits.setdefault(guild.id, engine.RejoinLimit())
            if not limit.allow(time.monotonic()):
                log.warning("Not going back to the waiting voice channel of guild %s: too many tries just now", guild.id)
                return "I tried to rejoin too many times just now. I'll try again in a few minutes."
            self._check_voice_channel(channel)
            if voice is not None and voice.is_connected():
                await voice.move_to(channel)
            else:
                await self._connect(channel)
            return ""
        except (ModError, MusicError) as error:
            problem = getattr(error, "message", None) or str(error)
            log.warning("Couldn't wait in the voice channel of guild %s: %s", guild.id, problem)
            return problem
        except Exception:
            log.exception("Couldn't go back to the waiting voice channel of guild %s", guild.id)
            return "Something went wrong while joining the voice channel."
        finally:
            self._homing.discard(guild.id)

    async def release(self, guild: discord.Guild) -> None:
        """24/7 mode was switched off: leave the voice channel, unless people are listening to music in it."""
        player = self.players.get(guild.id)
        if player is not None and not player.closed and player.active:
            player.check_alone()  # the normal "leave when everybody is gone" rule applies again
            return
        voice = guild.voice_client
        if voice is not None and voice.is_connected():
            try:
                await voice.disconnect(force=True)
            except Exception:
                log.exception("Couldn't leave the voice channel of guild %s", guild.id)
        if player is not None and not player.closed:
            await player.close(announce=False)

    @tasks.loop(minutes=STAY_CHECK_MINUTES)
    async def stay_check(self) -> None:
        """Every few minutes: a waiting channel I'm not in any more (a lost connection that never reported) is rejoined."""
        for guild_id in list(self._stay):
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                await self.go_home(guild, delay=0)

    @stay_check.before_loop
    async def _before_stay_check(self) -> None:
        await self.bot.wait_until_ready()
        await self.load_stays()

    @stay_check.error
    async def _stay_check_error(self, error: BaseException) -> None:
        log.error("The check of the 24/7 voice channels stopped: %r", error)

    async def save_options(self, guild: discord.Guild, *, vote_skip: bool | None = None, stay_channel_id: int | None = None) -> list[str]:
        """Change the music settings of a server: vote-to-skip (None: leave it) and the waiting channel (None: leave it, 0: none).
        Returns plain-words notes (for example that I couldn't join the channel). Raises ModError when the channel can't be used."""
        if stay_channel_id:
            channel = guild.get_channel(stay_channel_id)
            if channel is None or not isinstance(channel, discord.VoiceChannel):
                raise ModError("That isn't a voice channel on this server.")
            self._check_voice_channel(channel)
        async with self._lock(guild.id):
            config = await self.config(guild.id)
            if config is None:
                raise ModError("The music bot isn't set up yet. An admin can run `/music setup` (or `/setup`).")
            config = dict(config)
            if vote_skip is not None:
                config["vote_skip"] = bool(vote_skip)
            if stay_channel_id is not None:
                if stay_channel_id:
                    config["stay_channel_id"] = stay_channel_id
                else:
                    config.pop("stay_channel_id", None)
            await self.bot.db.set_json(guild.id, KEY, config)
        notes: list[str] = []
        if stay_channel_id is not None:
            had = guild.id in self._stay
            await self.load_stay(guild.id)
            if stay_channel_id:
                self._limits.pop(guild.id, None)
                problem = await self.go_home(guild, delay=0)
                if problem:
                    notes.append(problem)
            elif had:
                await self.release(guild)
        return notes

    # ------------------------------------------------------------------ /music (admins)

    @music.command(name="setup", description="Create the music channel in the Bot Zone (or fix it)")
    @guarded_sub("manage_guild", bot_perms=("manage_channels",))
    async def music_setup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild)
        lines = [f"✅ Music is in {channel.mention}" + (" (I created it)." if created else ".")]
        lines += [f"⚠️ {problem}" for problem in problems]
        missing = self.missing()
        if missing:
            lines.append("⚠️ Not installed yet: " + ", ".join(missing) + ". Run `/music check` for what to do.")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @music.command(name="off", description="Turn the music bot off (the channel is kept)")
    @guarded_sub("manage_guild", bot_perms=())
    async def music_off(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        if config is None:
            raise ModError("The music bot isn't set up, so there's nothing to turn off.")
        self._stay.pop(interaction.guild.id, None)  # no more 24/7 mode: closing the player below must not send me back
        player = self.players.get(interaction.guild.id)
        if player is not None:
            await player.close(announce=False)
        voice = interaction.guild.voice_client
        if voice is not None and voice.is_connected():
            try:
                await voice.disconnect(force=True)
            except Exception:
                log.exception("Couldn't leave the voice channel of guild %s", interaction.guild.id)
        await self.bot.db.delete_json(interaction.guild.id, KEY)
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None:
            rules.forget(interaction.guild.id)
        await interaction.response.send_message(
            "✅ The music bot is off. The channel is still there; delete it if you don't want it. `/music setup` turns it back on.",
            ephemeral=True,
        )

    @music.command(name="options", description="Staff: vote-to-skip, and keeping the bot in a voice channel all day")
    @app_commands.describe(
        vote_skip="On: skipping a song needs most of the listeners to agree. Off: anybody can skip",
        stay="On: wait in the voice channel you are in, day and night. Off: leave when nothing is playing",
    )
    @guarded_sub("manage_guild", bot_perms=())
    async def music_options(self, interaction: discord.Interaction, vote_skip: Optional[bool] = None, stay: Optional[bool] = None) -> None:
        guild = interaction.guild
        config = await self.config(guild.id)
        if config is None:
            raise ModError("The music bot isn't set up yet. An admin can run `/music setup` (or `/setup`).")
        await interaction.response.defer(ephemeral=True)
        stay_id: int | None = None
        if stay is True:
            channel = self._voice_channel_of(interaction.user)
            self._check_voice_channel(channel)
            stay_id = channel.id
        elif stay is False:
            stay_id = 0
        notes = await self.save_options(guild, vote_skip=vote_skip, stay_channel_id=stay_id)
        config = await self.config(guild.id) or {}
        waiting = self.stay_channel(guild)
        lines = [
            "✅ Music settings" if vote_skip is not None or stay is not None else "ℹ️ Music settings",
            "🗳️ Vote to skip: **" + ("on" if config.get("vote_skip") else "off") + "**",
            "🌙 Stay in a voice channel: **" + (f"on, in {waiting.mention}" if waiting is not None else "off") + "**",
        ]
        lines += [f"⚠️ {note}" for note in notes]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @music.command(name="test", description="Play a short beep in your voice channel, to check that sound reaches you")
    @guarded_sub("manage_guild", bot_perms=())
    async def music_test(self, interaction: discord.Interaction) -> None:
        guild, member = interaction.guild, interaction.user
        channel = getattr(getattr(member, "voice", None), "channel", None)
        if channel is None:
            raise ModError("Join a voice channel first, then run this again: I'll come to it and play a short beep.")
        player = self.players.get(guild.id)
        if player is not None and player.active:
            raise ModError("Music is playing right now. Stop it with `/music stop`, then run the test again.")
        ffmpeg = self._ffmpeg or sources_mod.find_ffmpeg()
        if ffmpeg is None:
            raise ModError(f"I can't find ffmpeg. Run {engine.rerun_launcher()} again; it installs it.")
        await interaction.response.defer(ephemeral=True)
        async with self._lock(guild.id):
            report = await self._beep(guild, channel, ffmpeg)
        await interaction.followup.send(report, ephemeral=True)

    async def _beep(self, guild: discord.Guild, channel: Any, ffmpeg: str) -> str:
        """Join, play a beep made by ffmpeg itself (no website involved), leave. Returns the report for the admin."""
        joined_here = False
        try:
            voice = guild.voice_client
            if voice is not None and voice.is_connected():
                if voice.channel.id != channel.id:
                    await voice.move_to(channel)
            else:
                await self._connect(channel)
                joined_here = True
            voice = guild.voice_client
            if voice is None or not voice.is_connected():
                return "❌ I couldn't stay connected to the voice channel."
            finished = asyncio.Event()
            loop = asyncio.get_running_loop()
            outcome: list[Any] = []

            def after(error: Exception | None) -> None:
                outcome.append(error)
                loop.call_soon_threadsafe(finished.set)

            ffmpeg_log = tempfile.TemporaryFile()
            started = time.monotonic()
            try:
                audio = discord.FFmpegPCMAudio(
                    f"sine=frequency=660:duration={TEST_BEEP_SECONDS}", executable=ffmpeg, before_options="-f lavfi", options="-vn", stderr=ffmpeg_log
                )
                voice.play(discord.PCMVolumeTransformer(audio, volume=0.3), after=after)
            except discord.opus.OpusNotLoaded:
                ffmpeg_log.close()
                return ("❌ **Opus isn't loaded**, so I can't make any sound. On a Raspberry Pi run `sudo apt install libopus0`, "
                        "then restart me (`./install-pi.sh` does both).")
            except (discord.ClientException, OSError) as error:
                ffmpeg_log.close()
                return f"❌ I couldn't start the beep: {engine.scrub_urls(str(error))[:200]}"
            try:
                await asyncio.wait_for(finished.wait(), TEST_BEEP_SECONDS + 8)
            except asyncio.TimeoutError:
                voice.stop()
            took = time.monotonic() - started
            ffmpeg_log.seek(0)
            said = ffmpeg_log.read()[-600:].decode("utf-8", "replace").strip()
            ffmpeg_log.close()
            facts = sources_mod.voice_facts(voice)
            if outcome and outcome[0] is not None:
                return f"❌ The beep broke: {engine.scrub_urls(str(outcome[0]))[:300]}\n{facts}"
            if took < TEST_BEEP_SECONDS * 0.5:
                return f"❌ ffmpeg stopped right away, so there was no beep. It said: `{engine.scrub_urls(said)[:300] or 'nothing'}`\n{facts}"
            hint = sources_mod.encryption_hint(voice)
            if hint:
                return f"🔇 The beep played, but **nobody can hear it**: {hint}.\n{facts}"
            return (
                f"🔊 I just played a {TEST_BEEP_SECONDS}-second beep in {channel.mention}.\n"
                "**Did you hear it?**\n"
                "• **Yes:** voice works, so if songs fail the problem is getting them from the website. Run `/music check`; "
                "the bot's log says why each song stopped.\n"
                "• **No:** the sound isn't reaching you. Check that you haven't muted me (right-click me in the voice channel), "
                "that I'm allowed to **Speak** in that channel, then try another voice region (channel settings → Region override). "
                "If it's still silent the details below are what to send me.\n"
                f"{facts}"
            )
        except ModError as error:
            return f"❌ {error}"
        finally:
            if joined_here:
                try:
                    voice = guild.voice_client
                    if voice is not None:
                        await voice.disconnect(force=True)
                except Exception:
                    log.exception("Couldn't leave the voice channel after the test in guild %s", guild.id)

    @music.command(name="check", description="Check that everything the music bot needs is installed")
    @guarded_sub("manage_guild", bot_perms=())
    async def music_check(self, interaction: discord.Interaction) -> None:
        parts = sources_mod.check_parts(self.sources.cookie_file)
        lines = [f"{'✅' if part.ok else '❌'} **{part.name}** — {part.detail}" for part in parts]
        required_ok = all(part.ok for part in parts if part.needed)
        runs, version = sources_mod.ffmpeg_version(sources_mod.find_ffmpeg())
        if not runs and any(part.name == "ffmpeg" and part.ok for part in parts):  # it is there but won't start (wrong kind of computer?)
            lines.append(f"❌ **ffmpeg starts** — {version}")
            required_ok = False
        lines.append(f"ℹ️ {sources_mod.library_versions()}")
        if required_ok:
            footer = "Everything is here. If a song won't play, the site may be blocking it; try another one."
            if engine.YOUTUBE and not self.sources.cookie_file:
                footer += (" If YouTube keeps saying it wants proof I'm not a robot, the README explains the cookies option"
                           " (MUSIC_COOKIES_FILE).")
            footer += "\nTo test the sound itself, join a voice channel and run `/music test`."
        else:
            if engine.on_windows():
                fix = "Close the bot window and double-click **start-bot.bat** again: it installs what's missing."
            else:
                fix = "Run **./install-pi.sh** again in the bot's folder: it installs what's missing and restarts me."
            footer = f"Something is missing. {fix} If a line is still ❌ afterwards, send me that line."
        embed = discord.Embed(title="🎶 Music check", description="\n".join(lines) + "\n\n" + footer,
                              color=COLOR_SUCCESS if required_ok else COLOR_DANGER)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Music(bot))
