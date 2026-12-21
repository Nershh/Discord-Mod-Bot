from __future__ import annotations

import asyncio
import io
import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import badge_engine as badges
from .. import pet_engine, prestige_engine, profile_card, xp_engine
from ..utils import COLOR_INFO, ModError, guarded_sub, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

NO_PINGS = discord.AllowedMentions.none()
FILENAME = "profile.png"
STYLE_KEY = "profile_style:{}"  # one per member and server: {"color": "#rrggbb", "background": "ocean"}


class Profile(commands.Cog):
    """A profile card for every member: level, coins, streaks and badges they earn for playing."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    profile = app_commands.Group(name="profile", description="Profile cards and badges", guild_only=True)

    # ------------------------------------------------------------------ counting what members do

    @commands.Cog.listener()
    async def on_quest_progress(self, guild_id: int, user_id: int, kind: str, amount: int = 1, channel_id: int | None = None) -> None:
        """The same events the daily quests listen to also feed the badge counters."""
        if not badges.counts_for(kind):
            return
        try:
            await self.bot.db.stat_add(guild_id, user_id, kind, max(1, int(amount)))
        except Exception:
            log.exception("Couldn't count %s for the profile badges", kind)

    # ------------------------------------------------------------------ gathering the numbers

    async def stats(self, guild_id: int, user_id: int) -> dict:
        """Everything a profile shows or a badge checks, from the other features' own records."""
        db = self.bot.db
        record = await db.xp_get(guild_id, user_id)
        xp = record.xp if record else 0
        account = await db.eco_get(guild_id, user_id)
        quest_streak, _last_day = await db.quest_streak(guild_id, user_id)
        duels = await db.duel_stats_get(guild_id, user_id)
        wordle = await db.wordle_stats_get(guild_id, user_id)
        pet = await db.pet_get(guild_id, user_id)
        prestige = await db.prestige_get(guild_id, user_id)
        numbers = dict(await db.stat_all(guild_id, user_id))
        numbers.update(
            messages=record.messages if record else 0,
            xp=xp,
            level=prestige_engine.effective_level(xp_engine.level_for_xp(xp), prestige),  # a prestiged member keeps their level-100 badges
            prestige=prestige,
            worth=account.wallet + account.bank,
            coins=account.wallet + account.bank,
            daily_streak=account.streak,
            quest_streak=quest_streak,
            duel_wins=duels["wins"],
            wordle_won=wordle["won"],
            wordle_best_streak=wordle["best_streak"],
            pet_level=pet_engine.level_for(pet["xp"]) if pet else 0,
        )
        return numbers

    async def update_badges(self, guild_id: int, user_id: int, numbers: dict) -> tuple[dict[str, int], list[str]]:
        """Save any badge the numbers now qualify for. Returns (all the member's badges with dates, the ones that are new)."""
        qualified = badges.earned(numbers)
        new = await self.bot.db.badges_award(guild_id, user_id, qualified, int(time.time())) if qualified else []
        return await self.bot.db.badges_get(guild_id, user_id), new

    @staticmethod
    def _new_line(new: list[str]) -> str | None:
        names = ", ".join(f"{badges.BY_KEY[key].emoji} **{badges.BY_KEY[key].name}**" for key in new if key in badges.BY_KEY)
        return f"🆕 New badge{'s' if len(new) != 1 else ''}: {names}" if names else None

    # ------------------------------------------------------------------ the card

    async def style(self, guild_id: int, user_id: int) -> dict:
        """The colour and background a member picked (empty when they haven't)."""
        return await self.bot.db.get_json(guild_id, STYLE_KEY.format(user_id)) or {}

    def card_data(
        self, member: discord.Member, numbers: dict, owned: dict[str, int], rank: int | None, bio: str, style: dict | None = None
    ) -> profile_card.CardData:
        style = style or {}
        info = xp_engine.progress(numbers["xp"])
        tier = xp_engine.tier_for_level(info.level)
        color = tier.color if tier else COLOR_INFO
        accent = profile_card.parse_accent(style.get("color") or "") or profile_card.accent_from(color)
        names = [badges.BY_KEY[key].name for key in owned if key in badges.BY_KEY]
        into, needed, fraction = info.into, info.needed, info.fraction
        if info.maxed:  # past level 100 the bar shows the climb to the next prestige
            into, needed, fraction = prestige_engine.toward_prestige(numbers["xp"])
        return profile_card.CardData(
            name=member.display_name,
            level=info.level,
            xp_into=into,
            xp_needed=needed,
            fraction=fraction,
            prestige=numbers.get("prestige", 0),
            rank=rank,
            coins=numbers["coins"],
            messages=numbers["messages"],
            streak=numbers["daily_streak"],
            badges=names,
            badge_total=len(badges.BADGES),
            bio=bio,
            accent=accent,
            theme=style.get("background") or profile_card.DEFAULT_THEME,
        )

    def text_embed(self, member: discord.Member, data: profile_card.CardData, owned: dict[str, int]) -> discord.Embed:
        """The profile as plain text: used when the picture library is missing (or the picture couldn't be made)."""
        embed = discord.Embed(title=f"{member.display_name}'s profile", color=profile_card.int_color(data.accent))
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Level", value=f"**{data.level}**" + (f" · ✨ prestige {data.prestige}" if data.prestige else "") + (f" · rank #{data.rank}" if data.rank else ""), inline=True)
        embed.add_field(name="Coins", value=f"{data.coins:,}", inline=True)
        embed.add_field(name="Messages", value=f"{data.messages:,}", inline=True)
        embed.add_field(name="Daily streak", value=f"{data.streak:,}", inline=True)
        embed.add_field(name="XP", value="MAX LEVEL 🏆" if not data.xp_needed else f"{data.xp_into:,} / {data.xp_needed:,}", inline=True)
        shown = [f"{badges.BY_KEY[key].emoji} {badges.BY_KEY[key].name}" for key in owned if key in badges.BY_KEY]
        embed.add_field(name=f"Badges ({len(shown)}/{len(badges.BADGES)})", value=truncate(", ".join(shown), 1000) if shown else "None yet. See `/profile badges`.", inline=False)
        if data.bio:
            embed.add_field(name="About", value=truncate(data.bio, 200), inline=False)
        return embed

    async def _avatar(self, member: discord.Member) -> bytes | None:
        try:
            return await member.display_avatar.with_size(128).read()
        except Exception:  # (a network hiccup must not stop the card: it is drawn with an empty circle instead)
            log.debug("Couldn't download the avatar of %s", member.id, exc_info=True)
            return None

    async def build(self, member: discord.Member) -> tuple[discord.Embed, discord.File | None, list[str]]:
        guild = member.guild
        numbers = await self.stats(guild.id, member.id)
        owned, new = await self.update_badges(guild.id, member.id, numbers)
        rank = await self.bot.db.xp_rank(guild.id, member.id)
        bio = await self.bot.db.bio_get(guild.id, member.id)
        data = self.card_data(member, numbers, owned, rank, bio, await self.style(guild.id, member.id))
        try:
            avatar = await self._avatar(member)
            png = await asyncio.to_thread(profile_card.render, data, avatar)
        except profile_card.CardUnavailable:
            log.info("Pillow is not available, so /profile shows a text card")
            return self.text_embed(member, data, owned), None, new
        except Exception:
            log.exception("Couldn't draw the profile card")
            return self.text_embed(member, data, owned), None, new
        embed = discord.Embed(color=profile_card.int_color(data.accent))
        embed.set_image(url=f"attachment://{FILENAME}")
        return embed, discord.File(io.BytesIO(png), filename=FILENAME), new

    # ------------------------------------------------------------------ commands

    @profile.command(name="show", description="See a profile card (yours or someone else's)")
    @app_commands.describe(member="Whose profile to show (you, if you leave this empty)")
    async def profile_show(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        if member.bot:
            raise ModError("Bots don't have profiles.")
        await interaction.response.defer()
        embed, file, new = await self.build(member)
        kwargs = {"embed": embed, "allowed_mentions": NO_PINGS}
        if file is not None:
            kwargs["file"] = file
        line = self._new_line(new)
        if line:
            kwargs["content"] = line
        await interaction.followup.send(**kwargs)

    @profile.command(name="style", description="Pick the colour and background of your profile card")
    @app_commands.describe(
        color="A colour name, or a code like #ff8800", background="The background of your card", reset="Go back to the usual look"
    )
    @app_commands.choices(background=[app_commands.Choice(name=theme.name, value=key) for key, theme in profile_card.THEMES.items()])
    async def profile_style(
        self, interaction: discord.Interaction, color: app_commands.Range[str, 1, 20] | None = None,
        background: str | None = None, reset: bool = False,
    ) -> None:
        guild, member = interaction.guild, interaction.user
        if not reset and color is None and background is None:
            raise ModError("Pick a `color`, a `background`, or both. For example `/profile style color:Teal background:Ocean`.")
        style = {} if reset else dict(await self.style(guild.id, member.id))
        if color is not None:
            accent = profile_card.parse_accent(color)
            if accent is None:
                names = ", ".join(profile_card.COLORS)
                raise ModError(f"I don't know that colour. Pick one of {names}, or write a code like `#ff8800`.")
            style["color"] = f"#{profile_card.int_color(accent):06x}"
        if background is not None:
            if background not in profile_card.THEMES:
                raise ModError("Pick a background from the list.")
            style["background"] = background
        key = STYLE_KEY.format(member.id)
        if style:
            await self.bot.db.set_json(guild.id, key, style)
        else:
            await self.bot.db.delete_json(guild.id, key)
        await interaction.response.defer(ephemeral=True)
        embed, file, _new = await self.build(member)
        kwargs = {"embed": embed, "ephemeral": True, "allowed_mentions": NO_PINGS}
        if file is not None:
            kwargs["file"] = file
        await interaction.followup.send("✅ Saved. This is your card now:", **kwargs)

    @profile_style.autocomplete("color")
    async def _color_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        wanted = current.strip().casefold()
        return [app_commands.Choice(name=name, value=name) for name in profile_card.COLORS if wanted in name.casefold()][:25]

    @profile.command(name="badges", description="See the badges you have earned and how to earn the rest")
    @app_commands.describe(member="Whose badges to show (you, if you leave this empty)")
    async def profile_badges(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        if member.bot:
            raise ModError("Bots don't have profiles.")
        numbers = await self.stats(member.guild.id, member.id)
        owned, new = await self.update_badges(member.guild.id, member.id, numbers)
        embed = discord.Embed(title=f"{member.display_name}'s badges · {len(owned)}/{len(badges.BADGES)}", color=COLOR_INFO)
        for group in badges.GROUPS:
            lines = []
            for badge in badges.BADGES:
                if badge.group != group:
                    continue
                if badge.key in owned:
                    lines.append(f"✅ {badge.emoji} **{badge.name}** — {badge.how}")
                else:
                    have, need = badges.progress(badge, numbers)
                    lines.append(f"🔒 {badge.emoji} {badge.name} — {badge.how} ({have:,}/{need:,})")
            embed.add_field(name=group, value=truncate("\n".join(lines), 1000), inline=False)
        embed.set_footer(text="Badges are added to your profile whenever you open /profile.")
        await interaction.response.send_message(content=self._new_line(new), embed=embed, allowed_mentions=NO_PINGS)

    @profile.command(name="bio", description="Write a short line about yourself for your profile card")
    @app_commands.describe(text="Up to 100 characters, no links. Leave empty to remove your bio.")
    async def profile_bio(self, interaction: discord.Interaction, text: str | None = None) -> None:
        try:
            bio = badges.clean_bio(text)
        except ValueError as error:
            raise ModError(str(error)) from None
        await self.bot.db.bio_set(interaction.guild.id, interaction.user.id, bio)
        message = f"✅ Your bio is now: *{bio}*" if bio else "✅ Your bio was removed."
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=NO_PINGS)

    @profile.command(name="clearbio", description="(Staff) Remove someone's bio")
    @app_commands.describe(member="Whose bio to remove")
    @guarded_sub("manage_messages", bot_perms=())
    async def profile_clearbio(self, interaction: discord.Interaction, member: discord.Member) -> None:
        had = await self.bot.db.bio_get(interaction.guild.id, member.id)
        await self.bot.db.bio_set(interaction.guild.id, member.id, "")
        text = f"✅ Removed {member.mention}'s bio." if had else f"{member.mention} doesn't have a bio."
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=NO_PINGS)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Profile(bot))
