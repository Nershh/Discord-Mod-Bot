from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import poll_engine as engine
from ..database import Poll
from ..events import quest_progress
from ..ui import send_paged
from ..utils import (
    COLOR_INFO,
    COLOR_NEUTRAL,
    ModError,
    guarded_sub,
    require_postable,
    truncate,
    try_dm,
    ts,
)
from ..zone import SUGGESTIONS, configure_channel, pages_from_lines

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

SUGGEST_KEY = "suggestions"
VOTE_ID = "modbot:poll:vote:"  # + the number of the choice, 0 to 9
SUGGEST_COOLDOWN = 60
MAX_IDEA_LENGTH = 1500


async def _say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


class PollView(discord.ui.View):
    """The voting buttons under a poll or a suggestion.

    One copy with all ten buttons is registered when the bot starts, so buttons on old messages keep working after a
    restart; the copy sent with a message only has the buttons that poll needs.
    """

    def __init__(self, cog: "Polls", options: list[str] | tuple[str, ...] | None = None, emojis: tuple[str, ...] | None = None) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        count = len(options) if options else engine.MAX_OPTIONS
        for index in range(count):
            button = discord.ui.Button(
                style=discord.ButtonStyle.secondary,
                label=engine.button_label(index, options[index]) if options and not emojis else (options[index] if options else str(index + 1)),
                emoji=emojis[index] if emojis else None,
                custom_id=f"{VOTE_ID}{index}",
                row=index // 5,
            )
            button.callback = self._callback(index)
            self.add_item(button)

    def _callback(self, index: int):
        async def vote(interaction: discord.Interaction) -> None:
            try:
                await self.cog.vote(interaction, index)
            except ModError as error:
                await _say(interaction, str(error))

        return vote


def poll_embed(poll: Poll, counts: list[int]) -> discord.Embed:
    total = sum(counts)
    suggestion = poll.kind == "suggestion"
    emojis = engine.SUGGESTION_EMOJIS if suggestion else None
    lines = engine.result_lines(poll.options, counts, emojis)
    if suggestion:
        label, colour, _ = engine.STATUSES.get(poll.status, engine.STATUSES[""])
        embed = discord.Embed(title=f"💡 Suggestion #{poll.number}", description=truncate(poll.title, 3000), color=colour)
        embed.add_field(name="Suggested by", value=f"<@{poll.author_id}>", inline=True)
        embed.add_field(name="Status", value=f"{engine.STATUS_EMOJI.get(poll.status, '🕐')} {label}", inline=True)
        if poll.note:
            embed.add_field(name="Reason", value=truncate(poll.note, 1000), inline=False)
        embed.add_field(name="Votes", value="\n".join(lines), inline=False)
        embed.set_footer(text=f"{total} vote{'s' if total != 1 else ''}")
        return embed
    embed = discord.Embed(
        title=f"📊 {truncate(poll.title, 240)}",
        description="\n\n".join(lines),
        color=COLOR_NEUTRAL if poll.closed else COLOR_INFO,
    )
    when = "Closed" if poll.closed else (f"Ends {ts(poll.ends_at, 'R')}" if poll.ends_at else "Open until closed with /poll close")
    embed.add_field(name="​", value=f"{when} · asked by <@{poll.author_id}>", inline=False)
    embed.set_footer(text=f"Poll #{poll.id} · {total} vote{'s' if total != 1 else ''}")
    return embed


class Polls(commands.Cog):
    """Polls with buttons, and a suggestion box where staff decide: approved, denied or being considered."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(PollView(self))
        self.close_due.start()

    async def cog_unload(self) -> None:
        self.close_due.cancel()

    # ------------------------------------------------------------------ voting

    async def vote(self, interaction: discord.Interaction, index: int) -> None:
        if interaction.message is None or interaction.guild is None:
            raise ModError("Voting only works inside a server.")
        poll = await self.bot.db.poll_by_message(interaction.message.id)
        if poll is None or poll.guild_id != interaction.guild.id:
            raise ModError("I don't know this poll any more.")
        if poll.closed or (poll.ends_at and poll.ends_at <= time.time()):
            raise ModError("Voting on this is closed.")
        if index >= len(poll.options):
            raise ModError("That choice doesn't exist.")
        result = await self.bot.db.poll_cast(poll.id, interaction.user.id, index)
        counts = await self.bot.db.poll_counts(poll.id, len(poll.options))
        await interaction.response.edit_message(embed=poll_embed(poll, counts))
        text = {
            "added": f"✅ You voted for **{poll.options[index]}**.",
            "changed": f"🔁 You changed your vote to **{poll.options[index]}**.",
            "removed": "↩️ Your vote was taken back.",
        }[result]
        await interaction.followup.send(text, ephemeral=True)
        if result != "removed":
            quest_progress(self.bot, interaction.guild.id, interaction.user.id, "vote", channel_id=interaction.channel_id)

    # ------------------------------------------------------------------ closing

    @tasks.loop(seconds=30)
    async def close_due(self) -> None:
        for poll in await self.bot.db.polls_due(int(time.time())):
            try:
                await self.close(poll)
            except Exception:
                log.exception("Couldn't close poll %s", poll.id)

    @close_due.before_loop
    async def _before_close(self) -> None:
        await self.bot.wait_until_ready()

    async def close(self, poll: Poll, *, announce: bool = True) -> bool:
        """Close a poll: freeze the message and post the result. Only the first caller does anything."""
        if not await self.bot.db.poll_close(poll.id):
            return False
        poll.closed = True
        counts = await self.bot.db.poll_counts(poll.id, len(poll.options))
        channel = self.bot.get_channel(poll.channel_id)
        if channel is None or poll.message_id is None:
            return True
        try:
            message = await channel.fetch_message(poll.message_id)
            await message.edit(embed=poll_embed(poll, counts), view=None)
            if announce and poll.kind == "poll":
                await message.reply(
                    f"📊 **The poll is closed!** {engine.verdict(poll.options, counts)}",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except discord.HTTPException:
            log.info("Couldn't update the closed poll %s", poll.id)
        return True

    async def start_in(self, channel: discord.TextChannel, author_id: int, question: str, choices: list[str], seconds: int) -> Poll:
        """Post a new poll in `channel` (used by the dashboard; /poll create answers its own command instead)."""
        poll = await self.bot.db.poll_create(
            channel.guild.id, channel.id, "poll", author_id, question, choices, int(time.time()) + seconds if seconds else 0
        )
        try:
            message = await channel.send(embed=poll_embed(poll, [0] * len(poll.options)), view=PollView(self, poll.options),
                                         allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await self.bot.db.poll_delete(poll.id)
            raise ModError(f"I couldn't post in {channel.mention}. Check my permissions there.") from None
        await self.bot.db.poll_set_message(poll.id, message.id)
        return poll

    # ------------------------------------------------------------------ /poll

    poll = app_commands.Group(name="poll", description="Ask everyone a question with buttons", guild_only=True)

    @poll.command(name="create", description="Start a poll in this channel")
    @app_commands.describe(
        question="What you want to ask",
        choices="2 to 10 choices, one per line or separated with | (like: Pizza | Tacos | Sushi)",
        duration="How long it runs, like 30m, 2h or 3d (empty = until you close it)",
    )
    async def poll_create(
        self,
        interaction: discord.Interaction,
        question: app_commands.Range[str, 3, engine.MAX_QUESTION_LENGTH],
        choices: str,
        duration: str | None = None,
    ) -> None:
        parsed = engine.parse_options(choices)
        if parsed.problem:
            raise ModError(parsed.problem)
        seconds = 0
        if duration:
            from ..utils import parse_duration

            seconds = parse_duration(duration) or 0
            if not engine.MIN_SECONDS <= seconds <= engine.MAX_SECONDS:
                raise ModError("The duration must be between 1 minute and 30 days, like `30m`, `2h` or `3d`.")
        require_postable(interaction.channel)
        guild_id = interaction.guild.id
        mine = [p for p in await self.bot.db.polls_open(guild_id) if p.author_id == interaction.user.id]
        if len(mine) >= engine.MAX_OPEN_PER_MEMBER:
            raise ModError(f"You already have {engine.MAX_OPEN_PER_MEMBER} open polls. Close one with `/poll close` first.")
        if len(await self.bot.db.polls_open(guild_id)) >= engine.MAX_OPEN_PER_SERVER:
            raise ModError("There are too many open polls in this server right now.")
        question = " ".join(question.split())
        poll = await self.bot.db.poll_create(
            guild_id, interaction.channel.id, "poll", interaction.user.id, question, list(parsed.values), int(time.time()) + seconds if seconds else 0
        )
        await interaction.response.send_message(
            embed=poll_embed(poll, [0] * len(poll.options)),
            view=PollView(self, poll.options),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        message = await interaction.original_response()
        await self.bot.db.poll_set_message(poll.id, message.id)

    @poll.command(name="close", description="Close one of your polls and show the result")
    @app_commands.describe(number="The poll number (it is in the poll's footer)")
    async def poll_close(self, interaction: discord.Interaction, number: int) -> None:
        poll = await self.bot.db.poll_get(number)
        if poll is None or poll.guild_id != interaction.guild.id or poll.kind != "poll":
            raise ModError("I couldn't find a poll with that number in this server.")
        if poll.closed:
            raise ModError("That poll is already closed.")
        if poll.author_id != interaction.user.id and not interaction.permissions.manage_messages:
            raise ModError("Only the person who started the poll, or a moderator, can close it.")
        await interaction.response.defer(ephemeral=True)
        await self.close(poll)
        await interaction.followup.send(f"✅ Poll #{poll.id} is closed.", ephemeral=True)

    @poll.command(name="list", description="See the polls that are open right now")
    async def poll_list(self, interaction: discord.Interaction) -> None:
        polls = await self.bot.db.polls_open(interaction.guild.id)
        lines = []
        for poll in polls:
            link = f"https://discord.com/channels/{poll.guild_id}/{poll.channel_id}/{poll.message_id}" if poll.message_id else None
            title = f"[{truncate(poll.title, 80)}]({link})" if link else truncate(poll.title, 80)
            ends = f"ends {ts(poll.ends_at, 'R')}" if poll.ends_at else "no end"
            lines.append(f"**#{poll.id}** {title} · {ends}")
        await send_paged(interaction, pages_from_lines("📊 Open polls", lines, color=COLOR_INFO, empty="No polls are open."))

    # ------------------------------------------------------------------ suggestions

    suggest = app_commands.Group(name="suggest", description="The suggestion box", guild_only=True)

    async def configure(self, guild: discord.Guild, channel: discord.TextChannel | None = None):
        """Create (or reuse) the suggestions channel. Returns (channel, created, problems)."""
        channel, created, problems, _ = await configure_channel(self.bot, guild, SUGGESTIONS, SUGGEST_KEY, channel=channel)
        return channel, created, problems

    async def suggestion_channel(self, guild: discord.Guild) -> discord.TextChannel:
        config = await self.bot.db.get_json(guild.id, SUGGEST_KEY) or {}
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            raise ModError("The suggestion box isn't set up. An admin can start it with `/suggest setup`.")
        return channel

    @suggest.command(name="new", description="Share an idea for the server")
    @app_commands.describe(idea="Your idea. Be clear and kind!")
    async def suggest_new(self, interaction: discord.Interaction, idea: app_commands.Range[str, 5, MAX_IDEA_LENGTH]) -> None:
        guild = interaction.guild
        channel = await self.suggestion_channel(guild)
        require_postable(channel)
        left = await self.bot.db.claim_cooldown(guild.id, interaction.user.id, "suggest", int(time.time()), SUGGEST_COOLDOWN)
        if left:
            raise ModError(f"⏳ Please wait a little before the next suggestion ({left}s).")
        poll = await self.bot.db.poll_create(
            guild.id, channel.id, "suggestion", interaction.user.id, idea.strip(), list(engine.SUGGESTION_OPTIONS), 0
        )
        try:
            message = await channel.send(
                embed=poll_embed(poll, [0, 0]),
                view=PollView(self, engine.SUGGESTION_OPTIONS, engine.SUGGESTION_EMOJIS),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            await self.bot.db.poll_delete(poll.id)
            await self.bot.db.clear_cooldown(guild.id, interaction.user.id, "suggest")
            raise ModError(f"I couldn't post in {channel.mention}. Please tell a moderator.") from None
        await self.bot.db.poll_set_message(poll.id, message.id)
        await interaction.response.send_message(f"✅ Your suggestion is posted in {channel.mention} as **#{poll.number}**.", ephemeral=True)

    async def _decide(self, interaction: discord.Interaction, number: int, status: str, reason: str | None) -> None:
        poll = await self.bot.db.poll_by_number(interaction.guild.id, "suggestion", number)
        if poll is None:
            raise ModError(f"There is no suggestion #{number} in this server.")
        _, _, closes = engine.STATUSES[status]
        note = (reason or "").strip()
        await self.bot.db.poll_set_status(poll.id, status, note)
        poll.status, poll.note = status, note
        if closes:
            await self.bot.db.poll_close(poll.id)
            poll.closed = True
        elif poll.closed:
            await self.bot.db.poll_reopen(poll.id)  # "approved" can be changed back to "being considered"
            poll.closed = False
        counts = await self.bot.db.poll_counts(poll.id, len(poll.options))
        channel = self.bot.get_channel(poll.channel_id)
        shown = True
        if channel is not None and poll.message_id is not None:
            try:
                message = await channel.fetch_message(poll.message_id)
                keep = None if closes else PollView(self, engine.SUGGESTION_OPTIONS, engine.SUGGESTION_EMOJIS)
                await message.edit(embed=poll_embed(poll, counts), view=keep)
            except discord.HTTPException:
                shown = False
        label = engine.STATUSES[status][0].lower()
        author = interaction.guild.get_member(poll.author_id)
        told = False
        if author is not None and status in ("approved", "denied", "considering"):
            embed = discord.Embed(
                title=f"💡 Your suggestion was {label}",
                description=f"{truncate(poll.title, 500)}" + (f"\n\n**Reason:** {truncate(note, 800)}" if note else ""),
                color=engine.STATUSES[status][1],
            )
            embed.set_footer(text=interaction.guild.name)
            told = await try_dm(author, embed)
        text = f"✅ Suggestion #{number} is now **{label}**." + (" The author was told." if told else " (I couldn't message the author.)")
        if not shown:
            text += " ⚠️ I couldn't update the message in the channel."
        await interaction.response.send_message(text, ephemeral=True)

    @suggest.command(name="approve", description="Mark a suggestion as approved")
    @guarded_sub("manage_messages", bot_perms=())
    @app_commands.describe(number="The suggestion number", reason="Why (the author is told)")
    async def suggest_approve(self, interaction: discord.Interaction, number: int, reason: str | None = None) -> None:
        await self._decide(interaction, number, "approved", reason)

    @suggest.command(name="deny", description="Mark a suggestion as denied")
    @guarded_sub("manage_messages", bot_perms=())
    @app_commands.describe(number="The suggestion number", reason="Why (the author is told)")
    async def suggest_deny(self, interaction: discord.Interaction, number: int, reason: str | None = None) -> None:
        await self._decide(interaction, number, "denied", reason)

    @suggest.command(name="consider", description="Mark a suggestion as being considered")
    @guarded_sub("manage_messages", bot_perms=())
    @app_commands.describe(number="The suggestion number", reason="A note for the author")
    async def suggest_consider(self, interaction: discord.Interaction, number: int, reason: str | None = None) -> None:
        await self._decide(interaction, number, "considering", reason)

    @suggest.command(name="setup", description="Create the suggestions channel (or use one you already have)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="An existing channel to use (empty = make a new one)")
    async def suggest_setup(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild, channel)
        lines = [f"✅ Suggestions go to {channel.mention}" + (" (new channel)." if created else ".")]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @suggest.command(name="off", description="Stop taking new suggestions")
    @guarded_sub("manage_guild", bot_perms=())
    async def suggest_off(self, interaction: discord.Interaction) -> None:
        await self.bot.db.set_json(interaction.guild.id, SUGGEST_KEY, {})
        await interaction.response.send_message("✅ The suggestion box is closed. Old suggestions stay where they are.", ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Polls(bot))
