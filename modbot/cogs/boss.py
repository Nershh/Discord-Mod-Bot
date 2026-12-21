from __future__ import annotations

import logging
import random
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import boss_engine as engine
from .. import prestige_engine
from ..economy_engine import ECO_KEY, coins
from ..events import quest_progress
from ..utils import COLOR_DANGER, COLOR_NEUTRAL, COLOR_SUCCESS, ModError, format_duration, guarded_sub, truncate
from ..xp_engine import level_for_xp

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

BOSS_KEY = "boss"  # the server's boss settings (kv_config): {"enabled": true}
GOLD = 0xF1C40F
NO_PINGS = discord.AllowedMentions.none()


class Bosses(commands.Cog):
    """A big monster appears every Monday. Everybody hits it when they can; the more damage you do, the more you win."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()

    boss = app_commands.Group(name="boss", description="Fight the community boss that appears every week", guild_only=True)

    async def cog_load(self) -> None:
        self.boss_loop.start()

    async def cog_unload(self) -> None:
        self.boss_loop.cancel()

    # ------------------------------------------------------------------ looks

    def _mention(self, user_id: int) -> str:
        return f"<@{user_id}>"  # shown as a name; nobody is pinged because the messages use AllowedMentions.none()

    def _top_lines(self, rows: list[dict], limit: int = 5) -> list[str]:
        return [f"**{place}.** {self._mention(row['user_id'])} — {row['damage']:,} damage ({row['hits']} hit{'s' if row['hits'] != 1 else ''})" for place, row in enumerate(rows[:limit], start=1)]

    async def _with_prestige(self, guild_id: int, paid: dict[int, int]) -> tuple[dict[int, int], set[int]]:
        """Add every member's prestige bonus on top of their prize. Returns the new amounts and who got a bonus."""
        total, boosted = dict(paid), set()
        for user, amount in paid.items():
            try:
                bonus = await self.bot.db.prestige_extra(guild_id, user, amount)
                if bonus:
                    await self.bot.db.eco_adjust(guild_id, user, wallet=bonus)
                    total[user] = amount + bonus
                    boosted.add(user)
            except Exception:
                log.exception("Couldn't pay the prestige bonus of a boss prize to %s", user)
        return total, boosted

    def _paid_lines(self, paid: dict[int, int], limit: int = 8, boosted: set[int] = frozenset()) -> list[str]:
        ranked = sorted(paid.items(), key=lambda item: (-item[1], item[0]))
        lines = [f"{self._mention(user)} — {coins(amount)}" + (" ✨" if user in boosted else "") for user, amount in ranked[:limit]]
        if len(ranked) > limit:
            lines.append(f"…and {len(ranked) - limit} more")
        return lines

    def status_embed(self, boss: dict, rows: list[dict], now: int) -> discord.Embed:
        kind = f"{boss['emoji']} {boss['name']}"
        if boss["state"] == "active":
            embed = discord.Embed(title=f"{kind}", color=COLOR_DANGER)
            embed.description = f"{engine.hp_bar(boss['hp'], boss['max_hp'])}\n**{boss['hp']:,}** / {boss['max_hp']:,} health"
            embed.add_field(name="Runs away", value=f"<t:{boss['ends_at']}:R>", inline=True)
            embed.add_field(name="Prize", value=f"{coins(engine.pool_for(boss['max_hp']))} shared by damage if it is beaten", inline=True)
            embed.set_footer(text=f"Hit it with /boss attack (once every {format_duration(engine.ATTACK_COOLDOWN)})")
        elif boss["state"] == "defeated":
            embed = discord.Embed(title=f"{kind} — defeated! 🏆", description="The next boss shows up on Monday.", color=COLOR_SUCCESS)
        else:
            embed = discord.Embed(title=f"{kind} — got away 💨", description="Nobody could finish it in time. The next boss shows up on Monday.", color=COLOR_NEUTRAL)
        if rows:
            embed.add_field(name="Biggest hitters", value="\n".join(self._top_lines(rows)), inline=False)
        return embed

    # ------------------------------------------------------------------ commands

    @boss.command(name="status", description="See the boss and who has hurt it most")
    async def boss_status(self, interaction: discord.Interaction) -> None:
        boss = await self.bot.db.boss_get(interaction.guild.id)
        if boss is None:
            raise ModError("There is no boss yet. A new one appears every Monday!")
        rows = await self.bot.db.boss_damage_list(interaction.guild.id, 50)
        embed = self.status_embed(boss, rows, int(time.time()))
        mine = next((row for row in rows if row["user_id"] == interaction.user.id), None)
        if mine:
            embed.add_field(name="You", value=f"{mine['damage']:,} damage in {mine['hits']} hit{'s' if mine['hits'] != 1 else ''}", inline=False)
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_PINGS)

    @boss.command(name="attack", description="Hit the boss! (once an hour)")
    async def boss_attack(self, interaction: discord.Interaction) -> None:
        guild, user = interaction.guild, interaction.user
        now = int(time.time())
        boss = await self.bot.db.boss_get(guild.id)
        if boss is None or boss["state"] != "active" or boss["ends_at"] <= now:
            raise ModError("There is no boss to fight right now. A new one appears every Monday!")
        left = await self.bot.db.claim_cooldown(guild.id, user.id, "boss", now, engine.ATTACK_COOLDOWN)
        if left:
            raise ModError(f"⏳ You're still catching your breath. Attack again <t:{now + left}:R> ({format_duration(left)}).")
        record = await self.bot.db.xp_get(guild.id, user.id)
        level = level_for_xp(record.xp) if record else 0
        level = prestige_engine.effective_level(level, await self.bot.db.prestige_get(guild.id, user.id))
        damage = engine.attack_damage(self.rng, level)
        result = await self.bot.db.boss_attack(guild.id, user.id, damage, now, engine.POOL_PERCENT, engine.LAST_HIT_PERCENT)
        if result["status"] != "ok":
            await self.bot.db.clear_cooldown(guild.id, user.id, "boss")  # too late: don't make them wait for nothing
            raise ModError("The boss is gone. A new one appears every Monday!")
        boss = result["boss"]
        quest_progress(self.bot, guild.id, user.id, "boss", channel_id=interaction.channel_id)  # (for the profile badges)
        if result["defeated"]:
            quest_progress(self.bot, guild.id, user.id, "boss_kill", channel_id=interaction.channel_id)
        name = discord.utils.escape_markdown(user.display_name)
        if not result["defeated"]:
            embed = discord.Embed(
                description=f"⚔️ **{name}** hit {boss['emoji']} **{boss['name']}** for **{result['dealt']:,}** damage!\n{engine.hp_bar(boss['hp'], boss['max_hp'])} {boss['hp']:,} / {boss['max_hp']:,}",
                color=COLOR_DANGER,
            )
            await interaction.response.send_message(embed=embed, allowed_mentions=NO_PINGS)
            return
        rows = await self.bot.db.boss_damage_list(guild.id, 50)
        embed = discord.Embed(
            title=f"🏆 {boss['emoji']} {boss['name']} is defeated!",
            description=f"**{name}** landed the last hit ({result['dealt']:,} damage) and wins an extra bonus!",
            color=GOLD,
        )
        paid, boosted = await self._with_prestige(guild.id, result["paid"])
        embed.add_field(name="Prizes", value=truncate("\n".join(self._paid_lines(paid, boosted=boosted)), 1000), inline=False)
        embed.add_field(name="Biggest hitters", value="\n".join(self._top_lines(rows, 3)), inline=False)
        await interaction.response.send_message(embed=embed, allowed_mentions=NO_PINGS)

    @boss.command(name="spawn", description="(Staff) Bring in a new boss right now")
    @guarded_sub("manage_guild", bot_perms=())
    async def boss_spawn(self, interaction: discord.Interaction) -> None:
        now = int(time.time())
        made = await self.spawn(interaction.guild, interaction.channel_id, now)
        if made is None:
            raise ModError("A boss is still being fought. Wait until it is beaten or runs away.")
        await interaction.response.send_message(embed=made, allowed_mentions=NO_PINGS)

    @boss.command(name="auto", description="(Staff) Turn the weekly boss on or off")
    @app_commands.describe(enabled="True: a boss appears every Monday in the economy channel. False: no more bosses.")
    @guarded_sub("manage_guild", bot_perms=())
    async def boss_auto(self, interaction: discord.Interaction, enabled: bool) -> None:
        config = dict(await self.bot.db.get_json(interaction.guild.id, BOSS_KEY) or {})
        config["enabled"] = enabled
        await self.bot.db.set_json(interaction.guild.id, BOSS_KEY, config)
        if enabled:
            channel = await self._economy_channel(interaction.guild)
            where = f"in {channel.mention}" if channel is not None else "once the economy channel is set (see `/economy setup`)"
            text = f"✅ A new boss will appear every Monday {where}."
        else:
            text = "✅ No more weekly bosses. (A boss that is already here can still be fought; `/boss spawn` still works.)"
        await interaction.response.send_message(text, ephemeral=True)

    # ------------------------------------------------------------------ spawning and finishing

    async def _economy_channel(self, guild: discord.Guild):
        config = await self.bot.db.get_json(guild.id, ECO_KEY) or {}
        return guild.get_channel(config.get("channel_id") or 0)

    def _humans(self, guild: discord.Guild) -> int:
        counted = sum(1 for member in guild.members if not member.bot)
        return counted or (guild.member_count or 0)

    async def spawn(self, guild: discord.Guild, channel_id: int, now: int) -> discord.Embed | None:
        """Bring in this week's boss. Returns its announcement, or None when one is still being fought."""
        week = engine.week_number(now)
        kind = engine.boss_for(week)
        hp = engine.boss_hp(self._humans(guild))
        ends_at = engine.ends_at(now)
        if not await self.bot.db.boss_spawn(guild.id, kind.name, kind.emoji, hp, week, channel_id, now, ends_at):
            return None
        embed = discord.Embed(
            title=f"{kind.emoji} A {kind.name} appears!",
            description=f"*\"{kind.taunt}\"*\n\n{engine.hp_bar(hp, hp)}\n**{hp:,}** health · runs away <t:{ends_at}:R>\n"
            f"Everyone can help: use `/boss attack` once an hour.\nIf it is beaten, {coins(engine.pool_for(hp))} is shared out by damage dealt!",
            color=COLOR_DANGER,
        )
        return embed

    @tasks.loop(seconds=60)
    async def boss_loop(self) -> None:
        try:
            await self.tick()
        except Exception:
            log.exception("The boss loop failed")

    @boss_loop.before_loop
    async def _before_boss(self) -> None:
        await self.bot.wait_until_ready()

    async def tick(self, now: int | None = None) -> None:
        """Let bosses that ran out of time get away, and bring in this week's boss where there is none. Safe to repeat."""
        now = int(time.time()) if now is None else now
        for guild in list(self.bot.guilds):
            try:
                await self._tick_guild(guild, now)
            except Exception:
                log.exception("The boss check failed in server %s", guild.id)

    async def _tick_guild(self, guild: discord.Guild, now: int) -> None:
        expired = await self.bot.db.boss_expire(guild.id, now, engine.ESCAPE_PERCENT)
        if expired:
            await self._announce_escape(guild, expired)
        config = await self.bot.db.get_json(guild.id, BOSS_KEY) or {}
        if config.get("enabled") is False:
            return
        channel = await self._economy_channel(guild)
        if channel is None:
            return
        current = await self.bot.db.boss_get(guild.id)
        if current is not None and (current["state"] == "active" or current["week"] >= engine.week_number(now)):
            return
        embed = await self.spawn(guild, channel.id, now)
        if embed is None:
            return
        try:
            await channel.send(embed=embed, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            log.info("Couldn't announce the boss in server %s", guild.id)

    async def _announce_escape(self, guild: discord.Guild, expired: dict) -> None:
        boss = expired["boss"]
        channel = guild.get_channel(boss["channel_id"]) or await self._economy_channel(guild)
        if channel is None:
            return
        text = f"💨 **{boss['emoji']} {boss['name']} got away!** Nobody finished it in time."
        paid, boosted = await self._with_prestige(guild.id, expired["paid"])
        embed = discord.Embed(description=text, color=COLOR_NEUTRAL)
        if paid:
            embed.add_field(name="Thanks for fighting! A smaller prize for everyone who hit it", value=truncate("\n".join(self._paid_lines(paid, boosted=boosted)), 1000), inline=False)
        try:
            await channel.send(embed=embed, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            log.info("Couldn't announce that the boss got away in server %s", guild.id)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Bosses(bot))
