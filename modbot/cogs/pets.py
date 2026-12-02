from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from .. import pet_engine as engine
from ..economy_engine import coins
from ..utils import COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, ModError, format_duration

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F


def _species_choices() -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=f"{s.emoji} {s.name} — {s.price:,} coins (up to +{engine.percent_text(s.cap_bp)} on /sell)", value=s.key) for s in engine.SPECIES]


def _pet_name(pet: dict) -> str:
    return discord.utils.escape_markdown(pet["name"])


class ReleaseView(discord.ui.View):
    """'Are you sure?' before a pet is given away for good."""

    def __init__(self, cog: "Pets", user: discord.abc.User, pet: dict) -> None:
        super().__init__(timeout=60)
        self.cog, self.user, self.pet = cog, user, pet

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id:
            await interaction.response.send_message("This isn't your pet.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Yes, say goodbye", emoji="👋", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        gone = await self.cog.bot.db.pet_release(interaction.guild.id, self.user.id)
        text = f"👋 {_pet_name(self.pet)} went off to find a new home. You can adopt another any time with `/pet adopt`." if gone else "You don't have a pet any more."
        await interaction.response.edit_message(content=None, embed=discord.Embed(description=text, color=COLOR_NEUTRAL), view=None)

    @discord.ui.button(label="Keep my pet", emoji="💛", style=discord.ButtonStyle.secondary)
    async def keep(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content=None, embed=discord.Embed(description=f"💛 {_pet_name(self.pet)} is staying.", color=COLOR_SUCCESS), view=None)


class Pets(commands.Cog):
    """One pet each. Feed it and play with it and it adds a little to everything you sell."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    pet = app_commands.Group(name="pet", description="Adopt a pet that helps you earn more coins", guild_only=True)

    # ------------------------------------------------------------------ looks

    def card(self, pet: dict, owner: discord.abc.User, now: int) -> discord.Embed:
        species = engine.BY_KEY[pet["species"]]
        food, fun = engine.food_now(pet, now), engine.fun_now(pet, now)
        level = engine.level_for(pet["xp"])
        embed = discord.Embed(title=f"{species.emoji} {_pet_name(pet)}", color=GOLD)
        embed.description = f"{species.name} · **Level {level}** · {engine.mood(food, fun)}\nOwner: {discord.utils.escape_markdown(owner.display_name)}"
        embed.add_field(name="Food", value=f"{engine.bar(food)} {food}%")
        embed.add_field(name="Fun", value=f"{engine.bar(fun)} {fun}%")
        into, needed = engine.progress(pet["xp"])
        embed.add_field(name="Level", value=f"{engine.bar(into * 100 // needed)} {into}/{needed} XP" if needed else "⭐ Top level!")
        bp = engine.bonus_bp(pet["species"], pet["xp"], food, fun)
        if bp:
            embed.add_field(name="Bonus", value=f"+{engine.percent_text(bp)} on everything you `/sell`", inline=False)
        else:
            embed.add_field(name="Bonus", value="None right now: feed it and play with it first!", inline=False)
        return embed

    async def _need_pet(self, interaction: discord.Interaction) -> dict:
        pet = await self.bot.db.pet_get(interaction.guild.id, interaction.user.id)
        if pet is None:
            raise ModError("You don't have a pet yet. Adopt one with `/pet adopt`!")
        return pet

    def _level_up(self, before_xp: int, after_xp: int, pet: dict) -> str:
        level = engine.level_for(after_xp)
        if level <= engine.level_for(before_xp):
            return ""
        return f"\n🎉 **{_pet_name(pet)} reached level {level}!**"

    # ------------------------------------------------------------------ commands

    @pet.command(name="adopt", description="Adopt a pet (one per member)")
    @app_commands.describe(species="Which pet", name="What to call it (you can change it later)")
    @app_commands.choices(species=_species_choices())
    async def pet_adopt(self, interaction: discord.Interaction, species: str, name: str = "") -> None:
        kind = engine.find_species(species)
        if kind is None:
            raise ModError("Pick a pet from the list.")
        guild_id, user_id = interaction.guild.id, interaction.user.id
        chosen = engine.clean_name(name, kind.name)
        result = await self.bot.db.pet_adopt(guild_id, user_id, kind.key, chosen, kind.price, int(time.time()))
        if result == "has_pet":
            existing = await self.bot.db.pet_get(guild_id, user_id)
            raise ModError(f"You already have {discord.utils.escape_markdown(existing['name'])}. Only one pet each! (`/pet release` if you want a different one.)")
        if result == "short":
            account = await self.bot.db.eco_get(guild_id, user_id)
            raise ModError(f"A {kind.name.lower()} costs {coins(kind.price)} and you have {coins(account.wallet)} in your wallet.")
        pet = await self.bot.db.pet_get(guild_id, user_id)
        embed = self.card(pet, interaction.user, int(time.time()))
        embed.title = f"🎉 You adopted {kind.emoji} {_pet_name(pet)}!"
        embed.set_footer(text=f"Feed it ({coins(engine.FEED_COST)}) with /pet feed and play with it for free with /pet play.")
        await interaction.response.send_message(embed=embed)

    @pet.command(name="show", description="See a pet")
    @app_commands.describe(member="Whose pet (yours, if left out)")
    async def pet_show(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        pet = await self.bot.db.pet_get(interaction.guild.id, member.id)
        if pet is None:
            who = "You don't have a pet yet. Adopt one with `/pet adopt`!" if member.id == interaction.user.id else f"{discord.utils.escape_markdown(member.display_name)} doesn't have a pet yet."
            raise ModError(who)
        await interaction.response.send_message(embed=self.card(pet, member, int(time.time())))

    @pet.command(name="feed", description=f"Feed your pet ({engine.FEED_COST} coins)")
    async def pet_feed(self, interaction: discord.Interaction) -> None:
        pet = await self._need_pet(interaction)
        now = int(time.time())
        if not engine.can_feed(pet, now):
            wait = engine.seconds_until_ready(pet["food"], pet["food_at"], now, engine.FOOD_HOURS)
            raise ModError(f"{_pet_name(pet)} isn't hungry yet. Try again <t:{now + wait}:R> ({format_duration(wait)}).")
        result = await self.bot.db.pet_feed(interaction.guild.id, interaction.user.id, pet["food_at"], now, engine.FEED_COST, engine.FEED_XP)
        if result == "short":
            raise ModError(f"Pet food costs {coins(engine.FEED_COST)} and you don't have that in your wallet.")
        if result != "ok":
            raise ModError("Your pet was just fed. Check `/pet show`!")
        species = engine.BY_KEY[pet["species"]]
        text = f"{species.emoji} You fed {_pet_name(pet)} for {coins(engine.FEED_COST)}. *{species.sound}!* +{engine.FEED_XP} XP"
        text += self._level_up(pet["xp"], pet["xp"] + engine.FEED_XP, pet)
        await interaction.response.send_message(embed=discord.Embed(description=text, color=COLOR_SUCCESS))

    @pet.command(name="play", description="Play with your pet (free)")
    async def pet_play(self, interaction: discord.Interaction) -> None:
        pet = await self._need_pet(interaction)
        now = int(time.time())
        if not engine.can_play(pet, now):
            wait = engine.seconds_until_ready(pet["fun"], pet["fun_at"], now, engine.FUN_HOURS)
            raise ModError(f"{_pet_name(pet)} is worn out from playing. Try again <t:{now + wait}:R> ({format_duration(wait)}).")
        result = await self.bot.db.pet_play(interaction.guild.id, interaction.user.id, pet["fun_at"], now, engine.PLAY_XP)
        if result != "ok":
            raise ModError("You just played with your pet. Check `/pet show`!")
        species = engine.BY_KEY[pet["species"]]
        text = f"{species.emoji} You played with {_pet_name(pet)}! *{species.sound}!* +{engine.PLAY_XP} XP"
        text += self._level_up(pet["xp"], pet["xp"] + engine.PLAY_XP, pet)
        await interaction.response.send_message(embed=discord.Embed(description=text, color=COLOR_SUCCESS))

    @pet.command(name="rename", description="Give your pet a new name")
    @app_commands.describe(name=f"The new name (up to {engine.MAX_NAME} characters)")
    async def pet_rename(self, interaction: discord.Interaction, name: str) -> None:
        pet = await self._need_pet(interaction)
        fresh = engine.clean_name(name, "")
        if not fresh:
            raise ModError("Type a name for your pet.")
        await self.bot.db.pet_rename(interaction.guild.id, interaction.user.id, fresh)
        species = engine.BY_KEY[pet["species"]]
        await interaction.response.send_message(embed=discord.Embed(description=f"{species.emoji} {_pet_name(pet)} is now called **{discord.utils.escape_markdown(fresh)}**.", color=COLOR_INFO))

    @pet.command(name="release", description="Say goodbye to your pet for good")
    async def pet_release(self, interaction: discord.Interaction) -> None:
        pet = await self._need_pet(interaction)
        embed = discord.Embed(description=f"Really say goodbye to **{_pet_name(pet)}**? You won't get the adoption price back and its level is lost.", color=COLOR_NEUTRAL)
        await interaction.response.send_message(embed=embed, view=ReleaseView(self, interaction.user, pet), ephemeral=True)

    @pet.command(name="top", description="The highest-level pets in the server")
    async def pet_top(self, interaction: discord.Interaction) -> None:
        rows = await self.bot.db.pet_top(interaction.guild.id, 10)
        if not rows:
            embed = discord.Embed(title="🏆 Best pets", description="Nobody has a pet yet. Be the first with `/pet adopt`!", color=COLOR_INFO)
        else:
            lines = []
            for place, row in enumerate(rows, start=1):
                species = engine.BY_KEY[row["species"]]
                owner = interaction.guild.get_member(row["user_id"])
                who = discord.utils.escape_markdown(owner.display_name) if owner is not None else "Former member"
                lines.append(f"**{place}.** {species.emoji} {_pet_name(row)} — level {engine.level_for(row['xp'])} ({who})")
            embed = discord.Embed(title="🏆 Best pets", description="\n".join(lines), color=GOLD)
        await interaction.response.send_message(embed=embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Pets(bot))
