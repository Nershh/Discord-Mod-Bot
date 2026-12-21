from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import translate_engine as engine
from ..installs import home_guild_id
from ..translate_engine import TranslateError
from ..translate_service import Result, Translator
from ..utils import COLOR_INFO, ModError, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

KEY = "translate"
MAX_SAVED_LANGUAGES = 5000  # per server
COOLDOWN = 3.0  # seconds between two translations by the same member
MAX_REMEMBERED = 5000  # members in the cooldown table before it is tidied
LOOK_BACK = 15  # how many recent messages /translate looks through when you don't say which one
MAX_TEXT = 4000
DEFAULT_WORDS = ("default", "auto", "discord", "reset")


def message_text(message: discord.Message) -> str:
    """Everything readable in a message: its text, the text of its embeds, and the text of a forwarded message."""
    parts: list[str] = [message.content or ""]
    for embed in message.embeds:
        parts.extend(str(part) for part in (embed.title, embed.description) if part)
    for snapshot in getattr(message, "message_snapshots", None) or []:
        parts.append(getattr(snapshot, "content", "") or "")
        for embed in getattr(snapshot, "embeds", None) or []:
            parts.extend(str(part) for part in (embed.title, embed.description) if part)
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


class Translate(commands.Cog):
    """Private translations: right-click a message → Apps → Translate, or use /translate."""

    def __init__(self, bot: "ModBot", translator: Translator | None = None) -> None:
        self.bot = bot
        self.translator = translator or Translator()
        self.message_menu = app_commands.ContextMenu(name="Translate", callback=self.translate_message)
        self._last_used: dict[int, float] = {}
        self._saved: dict[int, dict[str, str]] = {}

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.message_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.message_menu.name, type=self.message_menu.type)
        await self.translator.close()

    # ------------------------------------------------------------------ each member's own language

    async def _languages(self, guild_id: int) -> dict[str, str]:
        saved = self._saved.get(guild_id)
        if saved is None:
            data = await self.bot.db.get_json(guild_id, KEY) or {}
            saved = {str(user): code for user, code in (data.get("languages") or {}).items() if code in engine.LANGUAGES}
            self._saved[guild_id] = saved
        return saved

    async def language_for(self, interaction: discord.Interaction) -> str:
        """What to translate into when they didn't say: the language they saved, else their Discord language."""
        saved = (await self._languages(home_guild_id(self.bot, interaction))).get(str(interaction.user.id))
        return saved or engine.from_locale(interaction.locale)

    async def _remember(self, guild_id: int, user_id: int, code: str | None) -> None:
        saved = await self._languages(guild_id)
        if code is None:
            saved.pop(str(user_id), None)
        else:
            if str(user_id) not in saved and len(saved) >= MAX_SAVED_LANGUAGES:
                raise ModError("This server has saved as many language choices as I can keep. Try again later.")
            saved[str(user_id)] = code
        await self.bot.db.set_json(guild_id, KEY, {"languages": saved})

    # ------------------------------------------------------------------ doing it

    def _slow_down(self, user_id: int) -> None:
        now = time.monotonic()
        if len(self._last_used) >= MAX_REMEMBERED:
            self._last_used = {user: at for user, at in self._last_used.items() if now - at < COOLDOWN}
        wait = COOLDOWN - (now - self._last_used.get(user_id, -COOLDOWN))
        if wait > 0:
            raise ModError(f"Slow down a little — try again in {max(1, round(wait))}s.")
        self._last_used[user_id] = now

    async def _translate(self, text: str, target: str) -> Result:
        if not engine.is_translatable(text):
            raise ModError("There's no text there to translate (links, emoji and pictures stay as they are).")
        try:
            return await self.translator.translate(text, target)
        except TranslateError as error:
            log.warning("Translation failed: %s", error)
            raise ModError("The translation services aren't answering right now. Try again in a minute.") from error

    def _embed(self, result: Result, target: str, original: str, source: discord.Message | None) -> discord.Embed:
        same = result.detected == target
        title = f"🌐 That's already in {engine.language_name(target)}" if same else f"🌐 Translated to {engine.language_name(target)}"
        embed = discord.Embed(title=title, description=truncate(result.text, MAX_TEXT), color=COLOR_INFO)
        if source is not None:
            who = getattr(source.author, "display_name", None) or str(source.author)
            embed.add_field(name="Original message", value=f"By **{truncate(who, 60)}** · [jump to it]({source.jump_url})", inline=False)
        else:
            embed.add_field(name="Original", value=truncate(original, 300), inline=False)
        notes = []
        if result.detected and not same:
            notes.append(f"From {engine.language_name(result.detected)}")
        notes.append(f"via {result.service}")
        if result.cut:
            notes.append("only the first part was translated")
        embed.set_footer(text=" · ".join(notes) + " · only you can see this")
        return embed

    async def _answer(self, interaction: discord.Interaction, text: str, target: str, source: discord.Message | None) -> None:
        text = text[: engine.CHUNK * engine.MAX_CHUNKS + 500]
        result = await self._translate(text, target)
        await interaction.followup.send(
            embed=self._embed(result, target, text, source), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    # ------------------------------------------------------------------ right-click → Apps → Translate

    @app_commands.guild_only()
    async def translate_message(self, interaction: discord.Interaction, message: discord.Message) -> None:
        self._slow_down(interaction.user.id)
        text = message_text(message)
        if not engine.is_translatable(text):
            raise ModError("There's no text in that message to translate (links, emoji and pictures stay as they are).")
        target = await self.language_for(interaction)
        await interaction.response.defer(ephemeral=True)
        await self._answer(interaction, text, target, message)

    # ------------------------------------------------------------------ /translate

    async def _find_message(self, interaction: discord.Interaction, link: str) -> discord.Message:
        ref = engine.parse_message_ref(link)
        if ref is None:
            raise ModError("That isn't a message link. Right-click a message → **Copy Message Link**, then paste it here.")
        if ref.guild_id not in (None, interaction.guild.id):
            raise ModError("That message isn't from this server, and I can only translate this server's messages.")
        channel = interaction.guild.get_channel_or_thread(ref.channel_id) if ref.channel_id else interaction.channel
        if channel is None or not hasattr(channel, "fetch_message"):
            raise ModError("I can't find that message's channel.")
        allowed = channel.permissions_for(interaction.user)
        if not (allowed.view_channel and allowed.read_message_history):
            raise ModError("You can't read that channel, so I can't translate its messages for you.")
        try:
            return await channel.fetch_message(ref.message_id)
        except discord.NotFound as error:
            raise ModError("I couldn't find that message. Was it deleted?") from error
        except discord.Forbidden as error:
            raise ModError("I'm not allowed to read that channel.") from error

    async def _latest_from_someone_else(self, interaction: discord.Interaction) -> discord.Message:
        channel = interaction.channel
        if channel is None or not hasattr(channel, "history"):
            raise ModError("I can't read the messages here. Paste a message link instead.")
        if not interaction.permissions.read_message_history:
            raise ModError("You can't read the older messages in this channel, so I can't pick one for you.")
        try:
            async for message in channel.history(limit=LOOK_BACK):
                if message.author.id != interaction.user.id and engine.is_translatable(message_text(message)):
                    return message
        except discord.Forbidden as error:
            raise ModError("I'm not allowed to read the messages in this channel. Paste a message link instead.") from error
        raise ModError("I couldn't find a recent message from someone else to translate. Paste a message link or type the text.")

    @app_commands.command(name="translate", description="Privately translate a message — or any text — into your language")
    @app_commands.guild_only()
    @app_commands.describe(
        text="Text to translate. Leave everything empty to translate the latest message from someone else here",
        message="Or a message link to translate (right-click a message → Copy Message Link)",
        to="Language to translate into. Default: your saved language, or your Discord language",
        remember="Keep this language for the right-click Translate too (type 'default' in 'to' to go back)",
    )
    async def translate(
        self,
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, 2000] | None = None,
        message: str | None = None,
        to: str | None = None,
        remember: bool = False,
    ) -> None:
        if text and message:
            raise ModError("Use either `text` or `message`, not both.")
        chosen: str | None = None
        reset = False
        if to and to.strip().casefold() in DEFAULT_WORDS:
            reset = True
        elif to:
            chosen = engine.resolve_language(to)
            if chosen is None:
                raise ModError(f"I don't know the language “{truncate(to, 40)}”. Start typing and pick one from the list.")
        if remember and chosen is None and not reset:
            raise ModError("Choose a language in `to` to remember.")
        self._slow_down(interaction.user.id)

        home = home_guild_id(self.bot, interaction)
        if not home and not text:  # private messages and other servers: the bot can't read what was said there
            if message:
                raise ModError("I can only open message links in servers I'm in. Paste the words into `text`, "
                               "or right-click the message → Apps → **Translate**.")
            if not remember:
                raise ModError("Here, put the words in `text`, or right-click a message → Apps → **Translate**.")

        if remember and not text and not message:  # only saving the choice
            await self._remember(home, interaction.user.id, chosen)
            if chosen:
                note = f"✅ Right-click **Translate** will now translate into **{engine.language_name(chosen)}** for you."
            else:
                note = "✅ Back to your Discord language for the right-click **Translate**."
            await interaction.response.send_message(note, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        source: discord.Message | None = None
        if text:
            body = text
        else:
            source = await self._find_message(interaction, message) if message else await self._latest_from_someone_else(interaction)
            body = message_text(source)
        if remember:
            await self._remember(home, interaction.user.id, chosen)
        target = chosen or (None if reset else await self.language_for(interaction))
        if target is None:
            target = engine.from_locale(interaction.locale)
        await self._answer(interaction, body, target, source)

    @translate.autocomplete("to")
    async def translate_to_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        choices = [app_commands.Choice(name=label[:100], value=code) for label, code in engine.suggest(current, 24)]
        needle = current.strip().casefold()
        if not needle or any(word.startswith(needle) for word in DEFAULT_WORDS):
            choices.insert(0, app_commands.Choice(name="↩️ My Discord language (default)", value="default"))
        return choices[:25]


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Translate(bot))
