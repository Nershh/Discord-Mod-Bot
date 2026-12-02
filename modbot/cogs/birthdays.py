from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import birthday_engine as engine
from .. import ranks
from ..economy_engine import coins
from ..ui import send_paged
from ..utils import ModError, guarded_sub
from ..zone import BIRTHDAYS, REASON, configure_channel, pages_from_lines, pause

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

BDAY_KEY = "birthdays"
ROLE_NAME = "🎂 Birthday"
PINK = 0xFF69B4


class Birthdays(commands.Cog):
    """Members add their birthday (just the day, never the year). On the day: a role, a gift and an announcement."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()

    # ------------------------------------------------------------------ setup

    async def config(self, guild_id: int) -> dict:
        return await self.bot.db.get_json(guild_id, BDAY_KEY) or {}

    async def configure(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel | None = None,
        *,
        gift: int | None = None,
        utc_offset: int | None = None,
    ):
        """Create (or reuse) the birthday channel and role. Returns (channel, created, problems)."""
        channel, created, problems, config = await configure_channel(
            self.bot, guild, BIRTHDAYS, BDAY_KEY, channel=channel, defaults={"gift": engine.DEFAULT_GIFT, "utc_offset": 0}
        )
        role = guild.get_role(config.get("role_id") or 0)
        if role is None:
            role = next((r for r in guild.roles if r.name == ROLE_NAME), None)
        if role is None:
            try:
                role = await guild.create_role(name=ROLE_NAME, reason=REASON)
                await pause()  # /setup goes slowly on purpose, so Discord doesn't rate-limit it
            except discord.HTTPException:
                problems.append("I couldn't make the birthday role, so there will be no role on birthdays.")
        if role is not None:
            config["role_id"] = role.id
        if gift is not None:
            config["gift"] = gift
        if utc_offset is not None:
            config["utc_offset"] = engine.clamp_offset(utc_offset)
        await self.bot.db.set_json(guild.id, BDAY_KEY, config)
        return channel, created, problems

    # ------------------------------------------------------------------ the daily check

    @tasks.loop(minutes=5)
    async def tick(self) -> None:
        for guild in list(self.bot.guilds):
            try:
                await self.run_day(guild)
            except Exception:
                log.exception("Couldn't handle the birthdays in guild %s", guild.id)

    @tick.before_loop
    async def _before_tick(self) -> None:
        await self.bot.wait_until_ready()

    async def run_day(self, guild: discord.Guild, now: float | None = None) -> list[int]:
        """Once per day (by the server's own clock): take the role from yesterday's people, then celebrate today's.

        Returns the ids of the members celebrated.
        """
        config = await self.config(guild.id)
        channel = guild.get_channel(config.get("channel_id") or 0)
        if channel is None:
            return []
        today = engine.local_date(time.time() if now is None else now, config.get("utc_offset", 0))
        if config.get("last_date") == today.isoformat():
            return []
        entries = await self.bot.db.bday_all(guild.id)
        todays = [user_id for user_id, month, day in entries if engine.celebrates_today(month, day, today)]
        role = guild.get_role(config.get("role_id") or 0)
        usable = role is not None and not await ranks.cannot_hand_out(guild, role)
        if usable:
            for member in list(role.members):
                if member.id not in todays:
                    try:
                        await member.remove_roles(role, reason="Birthday is over")
                    except discord.HTTPException:
                        log.info("Couldn't take the birthday role from %s", member.id)
        celebrated: list[int] = []
        gift = config.get("gift", engine.DEFAULT_GIFT)
        for user_id in todays:
            member = guild.get_member(user_id)
            if member is None or member.bot:
                continue
            celebrated.append(user_id)
            if usable and role not in member.roles:
                try:
                    await member.add_roles(role, reason="It's their birthday")
                except discord.HTTPException:
                    log.info("Couldn't give the birthday role to %s", user_id)
            if gift > 0 and not await self.bot.db.claim_cooldown(guild.id, user_id, "birthday", int(time.time()), engine.GIFT_COOLDOWN):
                await self.bot.db.eco_adjust(guild.id, user_id, wallet=gift)
        config["last_date"] = today.isoformat()
        await self.bot.db.set_json(guild.id, BDAY_KEY, config)
        if celebrated:
            await self._announce(channel, celebrated, gift)
        return celebrated

    async def _announce(self, channel, user_ids: list[int], gift: int) -> None:
        names = ", ".join(f"<@{user_id}>" for user_id in user_ids)
        text = f"🎂 **Happy birthday** {names}! 🎉"
        if gift > 0:
            text += f"\nA gift of {coins(gift)} is in {'their wallet' if len(user_ids) == 1 else 'their wallets'}."
        try:
            await channel.send(
                text, embed=None, allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=u) for u in user_ids])
            )
        except discord.HTTPException:
            log.info("Couldn't post the birthday announcement in %s", getattr(channel, "id", None))

    # ------------------------------------------------------------------ commands

    birthday = app_commands.Group(name="birthday", description="Birthdays: tell us yours, see who's next", guild_only=True)

    @birthday.command(name="set", description="Add your birthday (only the day and month are kept)")
    @app_commands.describe(month="The month, 1 to 12", day="The day of the month")
    async def birthday_set(
        self, interaction: discord.Interaction, month: app_commands.Range[int, 1, 12], day: app_commands.Range[int, 1, 31]
    ) -> None:
        if not engine.valid_date(month, day):
            raise ModError(f"{engine.MONTHS[month - 1]} doesn't have a day {day}.")
        await self.bot.db.bday_set(interaction.guild.id, interaction.user.id, month, day)
        config = await self.config(interaction.guild.id)
        extra = "" if config.get("channel_id") else " (This server isn't celebrating birthdays yet, but yours is saved.)"
        await interaction.response.send_message(f"🎂 Saved! Your birthday is **{engine.describe(month, day)}**.{extra}", ephemeral=True)

    @birthday.command(name="remove", description="Forget your birthday")
    async def birthday_remove(self, interaction: discord.Interaction) -> None:
        removed = await self.bot.db.bday_remove(interaction.guild.id, interaction.user.id)
        await interaction.response.send_message(
            "✅ Your birthday is forgotten." if removed else "You hadn't added a birthday.", ephemeral=True
        )

    @birthday.command(name="show", description="See when someone's birthday is")
    @app_commands.describe(member="Whose birthday (yours if empty)")
    async def birthday_show(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        found = await self.bot.db.bday_get(interaction.guild.id, member.id)
        if found is None:
            raise ModError(f"{member.display_name} hasn't added a birthday." if member.id != interaction.user.id else "You haven't added a birthday. Use `/birthday set`.")
        config = await self.config(interaction.guild.id)
        today = engine.local_date(time.time(), config.get("utc_offset", 0))
        left = engine.days_until(found[0], found[1], today)
        when = "**today**! 🎉" if left == 0 else f"in **{left}** day{'s' if left != 1 else ''}"
        await interaction.response.send_message(
            f"🎂 {member.mention}'s birthday is **{engine.describe(*found)}**, {when}", allowed_mentions=discord.AllowedMentions.none()
        )

    @birthday.command(name="upcoming", description="The birthdays in the next 30 days")
    async def birthday_upcoming(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        today = engine.local_date(time.time(), config.get("utc_offset", 0))
        entries = [e for e in await self.bot.db.bday_all(interaction.guild.id) if interaction.guild.get_member(e[0]) is not None]
        lines = [
            f"{'**today** 🎉' if left == 0 else f'in {left} day' + ('s' if left != 1 else '')} · <@{user_id}> · {engine.describe(month, day)}"
            for left, user_id, month, day in engine.upcoming(entries, today)
        ]
        await send_paged(
            interaction,
            pages_from_lines("🎂 Coming up", lines, color=PINK, empty="Nobody has a birthday in the next 30 days. Add yours with `/birthday set`."),
            ephemeral=False,
        )

    @birthday.command(name="setup", description="Start celebrating birthdays: a channel, a role and a gift")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        channel="An existing channel to use (empty = make a new one)",
        gift="Coins the birthday person gets (default 500, 0 = none)",
        utc_offset="Your server's time zone as hours from UTC (Chicago in winter is -6)",
    )
    async def birthday_setup(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        gift: app_commands.Range[int, 0, engine.MAX_GIFT] | None = None,
        utc_offset: app_commands.Range[int, engine.MIN_OFFSET, engine.MAX_OFFSET] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild, channel, gift=gift, utc_offset=utc_offset)
        config = await self.config(interaction.guild.id)
        role = interaction.guild.get_role(config.get("role_id") or 0)
        lines = [
            f"✅ Birthdays are announced in {channel.mention}" + (" (new channel)." if created else "."),
            f"Role: {role.mention if role else 'none'} · gift: {coins(config['gift']) if config['gift'] else 'none'} · "
            f"clock: {engine.offset_text(config['utc_offset'])}",
            "The day changes at midnight on that clock. (Daylight saving time moves it by an hour; change it with this command.)",
        ]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @birthday.command(name="off", description="Stop celebrating birthdays (the birthdays people added are kept)")
    @guarded_sub("manage_guild", bot_perms=())
    async def birthday_off(self, interaction: discord.Interaction) -> None:
        await self.bot.db.set_json(interaction.guild.id, BDAY_KEY, {})
        await interaction.response.send_message("✅ Birthdays are no longer announced.", ephemeral=True)

    @birthday.command(name="clear", description="Remove a member's birthday (for example, someone asked you to)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Whose birthday to remove")
    async def birthday_clear(self, interaction: discord.Interaction, member: discord.Member) -> None:
        removed = await self.bot.db.bday_remove(interaction.guild.id, member.id)
        await interaction.response.send_message(
            f"✅ Removed {member.mention}'s birthday." if removed else f"{member.mention} hadn't added one.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        """Someone who leaves takes their birthday with them."""
        await self.bot.db.bday_remove(member.guild.id, member.id)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Birthdays(bot))
