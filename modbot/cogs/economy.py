from __future__ import annotations

import dataclasses
import logging
import random
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import economy_engine as engine
from .. import prestige_engine
from ..economy_engine import AmountError, coins
from ..events import quest_progress, remind_button
from ..ui import send_paged
from ..utils import (
    COLOR_DANGER,
    COLOR_INFO,
    COLOR_SUCCESS,
    COLOR_WARN,
    ModError,
    format_duration,
    guarded_sub,
)
from ..xp_engine import level_for_xp
from ..zone import ECONOMY as ECONOMY_CHANNEL
from ..zone import ensure_category, ensure_channel, find_bot_message, pages_from_lines

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

ECO_KEY = engine.ECO_KEY
GOLD = 0xF1C40F
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}

GUIDE = (
    "**Welcome to the economy!** 🪙\n\n"
    "**Earn coins**\n"
    "• `/daily` — free coins every day (come back daily for a streak bonus)\n"
    "• `/work` — do a job (better jobs unlock as your level goes up)\n"
    "• `/crime` — pays more than a job, but you can get fined\n"
    "• `/gather fish`, `/gather mine` and `/gather hunt` — go out every 10 minutes, then `/sell` what you find\n"
    "• `/quests` — three new quests every day, plus a bonus for finishing all of them\n"
    "• Level up by chatting — every new level pays coins, and more the higher you go\n"
    "• `/casino rob place` and `/casino rob person` — risky! The chances are shown before you pick\n"
    "• `/casino` — coinflip, slots, roulette, blackjack, cups and mines (bets up to 1,000,000 coins). Duels, rob and heist are in there too\n\n"
    "**Play with others**\n"
    "• `/casino duel` — tic-tac-toe, connect 4 or rock-paper-scissors, for fun or for coins\n"
    "• `/wordle guess` — the daily five-letter word game\n"
    "• `/pet adopt` — a pet that adds to everything you `/sell`\n"
    "• `/market sell` — sell to other members, or auction something\n"
    "• `/casino heist start` — team up for a risky job\n"
    "• `/boss attack` — fight the weekly boss together\n\n"
    "**Spend them**\n"
    "• `/shop` — better tools, double-XP boosts and roles; `/buy` to get one, `/inventory` to see what you own\n\n"
    "**Keep them safe**\n"
    "• `/deposit` puts coins in your bank where nobody can rob them; `/withdraw` takes them out\n"
    "• Coins in the bank earn a little interest every day\n\n"
    "**Weekly lottery**\n"
    "• `/lottery buy` — every Sunday evening one ticket wins the whole pot\n\n"
    "**Other**\n"
    "• `/balance`, `/pay`, `/richest`, `/rank`, `/levels`\n"
    "• `/notifications` — a private message when `/daily`, `/work` and more are ready"
)


def _job_choices() -> list[app_commands.Choice[str]]:
    return [app_commands.Choice(name=f"{job.emoji} {job.name} (level {job.min_level}+)", value=job.key) for job in engine.JOBS]


def _place_choices() -> list[app_commands.Choice[str]]:
    return [
        app_commands.Choice(
            name=f"{p.emoji} {p.name} — {p.chance_percent}% to win {p.low:,}-{p.high:,} (fine up to {p.fine_high:,})",
            value=p.key,
        )
        for p in engine.PLACES
    ]


class Economy(commands.Cog):
    """Coins: daily rewards, jobs, robberies, banking, and staff tools. The casino lives in its own module."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()

    async def cog_load(self) -> None:
        self.cleanup.start()

    async def cog_unload(self) -> None:
        self.cleanup.cancel()

    @tasks.loop(hours=6)
    async def cleanup(self) -> None:
        try:
            # a day's grace: the reminder messages still need to see a cooldown that has just run out
            await self.bot.db.prune_cooldowns(int(time.time()) - 24 * 60 * 60)
        except Exception:
            log.exception("Couldn't clean up old economy cooldowns")

    @cleanup.before_loop
    async def _before_cleanup(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ helpers

    async def level_of(self, guild_id: int, user_id: int) -> int:
        record = await self.bot.db.xp_get(guild_id, user_id)
        level = level_for_xp(record.xp) if record else 0
        return prestige_engine.effective_level(level, await self.bot.db.prestige_get(guild_id, user_id))  # prestige keeps level 100's perks

    @staticmethod
    def _amount(text: str, available: int, **kwargs) -> int:
        try:
            return engine.parse_amount(text, available, **kwargs)
        except AmountError as error:
            raise ModError(str(error)) from None

    @staticmethod
    def _wait_text(seconds: int) -> str:
        return f"<t:{int(time.time()) + seconds}:R> ({format_duration(seconds)})"

    async def _cooldown(self, interaction: discord.Interaction, action: str, seconds: int, what: str) -> None:
        left = await self.bot.db.claim_cooldown(interaction.guild.id, interaction.user.id, action, int(time.time()), seconds)
        if left:
            raise ModError(f"⏳ You can {what} again {self._wait_text(left)}.")

    # ------------------------------------------------------------------ setup (also used by /setup)

    async def configure(self, guild: discord.Guild, channel: discord.TextChannel | None = None):
        """Create (or reuse) the economy channel. Returns (channel, created, problems)."""
        config = dict(await self.bot.db.get_json(guild.id, ECO_KEY) or {})
        problems: list[str] = []
        created = False
        if channel is None:
            category, _ = await ensure_category(self.bot, guild)
            channel, created, problems = await ensure_channel(
                guild, ECONOMY_CHANNEL, stored_id=config.get("channel_id"), category=category
            )
        if created or config.get("channel_id") != channel.id:
            config["channel_id"] = channel.id
        await self.bot.db.set_json(guild.id, ECO_KEY, config)
        rules = self.bot.get_cog("ChannelRules")
        if rules is not None:
            rules.forget(guild.id)  # the economy commands now work in this channel
        if not created and not config.get("guide_posted"):
            # The database may have been lost: if the guide is already in the channel, keep it instead of posting another.
            earlier = await find_bot_message(channel, self.bot.user.id, description=GUIDE)
            if earlier is not None:
                config["guide_posted"] = earlier.id
                await self.bot.db.set_json(guild.id, ECO_KEY, config)
        if not created and config.get("guide_posted"):
            await self._refresh_guide(channel, config["guide_posted"])  # an older copy may not list newer commands
        if created or not config.get("guide_posted"):
            try:
                message = await channel.send(embed=discord.Embed(description=GUIDE, color=GOLD))
            except discord.HTTPException:
                problems.append(f"I couldn't post the economy guide in {channel.mention}.")
            else:
                config["guide_posted"] = message.id
                await self.bot.db.set_json(guild.id, ECO_KEY, config)
                try:
                    await message.pin(reason="Economy guide")
                except discord.HTTPException:
                    # Since February 2026 Discord wants the separate "Pin Messages" permission for this. The guide
                    # works fine unpinned, so this isn't worth calling a problem.
                    log.info("Couldn't pin the economy guide in guild %s (missing Pin Messages?)", guild.id)
        return channel, created, problems

    async def _refresh_guide(self, channel: discord.TextChannel, message_id: int) -> None:
        """Bring the posted guide up to date when it is out of date (best effort: if it can't be found or edited it is left as it is)."""
        try:
            message = await channel.fetch_message(message_id)
            if message.author.id != self.bot.user.id:
                return
            if message.embeds and message.embeds[0].description == GUIDE:
                return
            await message.edit(embed=discord.Embed(description=GUIDE, color=GOLD))
        except discord.HTTPException:
            log.info("Couldn't refresh the economy guide in %s", channel.id)

    # ------------------------------------------------------------------ everyday commands

    @app_commands.command(name="balance", description="See your coins (or someone else's)")
    @app_commands.guild_only()
    @app_commands.describe(member="Whose balance to show (yourself if empty)")
    async def balance(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        member = member or interaction.user
        if member.bot:
            raise ModError("Bots don't have coins.")
        account = await self.bot.db.eco_get(interaction.guild.id, member.id)
        position = await self.bot.db.eco_rank(interaction.guild.id, member.id)
        embed = discord.Embed(title=f"{member.display_name}'s balance", color=GOLD)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="👛 Wallet", value=coins(account.wallet), inline=True)
        embed.add_field(name="🏦 Bank", value=coins(account.bank), inline=True)
        embed.add_field(name="💎 Total", value=coins(account.total), inline=True)
        footer = [f"Richest #{position}" if position else "Not on the richest list yet"]
        if account.streak:
            footer.append(f"daily streak: {account.streak}")
        lottery = self.bot.get_cog("Lottery")
        if lottery is not None:
            percent, cap = await lottery.interest_settings(interaction.guild.id)
            if percent:
                footer.append(f"bank interest: {engine.interest_text(percent, cap)}")
        embed.set_footer(text=" · ".join(footer))
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="daily", description="Collect your daily coins (a streak makes them bigger)")
    @app_commands.guild_only()
    async def daily(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        now = int(time.time())
        left = await self.bot.db.claim_cooldown(guild_id, user_id, "daily", now, engine.DAILY_COOLDOWN)
        if left:
            raise ModError(f"⏳ You already collected your daily coins. Come back {self._wait_text(left)}.")
        account = await self.bot.db.eco_get(guild_id, user_id)
        streak = engine.next_streak(account.streak, account.last_daily, now)
        level = await self.level_of(guild_id, user_id)
        reward = engine.daily_reward(streak, level)
        prestige = await self.bot.db.prestige_get(guild_id, user_id)
        reward = prestige_engine.boosted(reward, prestige)
        account = await self.bot.db.eco_record_daily(guild_id, user_id, reward, streak, now)
        lines = [f"You collected {coins(reward)}!", f"🔥 Streak: **{streak}** day{'s' if streak != 1 else ''}"]
        if level:
            lines.append(f"⭐ Level {level} bonus: +{level}%")
        if prestige:
            lines.append(f"✨ Prestige {prestige} bonus: +{prestige_engine.bonus_percent(prestige)}%")
        lines.append(f"👛 Wallet: {coins(account.wallet)}")
        embed = discord.Embed(title="🎁 Daily reward", description="\n".join(lines), color=COLOR_SUCCESS)
        embed.set_footer(text="Come back within 2 days to keep your streak!")
        await interaction.response.send_message(embed=embed, **await remind_button(self.bot, guild_id, user_id, "daily"))
        quest_progress(self.bot, guild_id, user_id, "daily", channel_id=interaction.channel_id)

    @app_commands.command(name="work", description="Do a job for coins. Pay changes every time")
    @app_commands.guild_only()
    @app_commands.describe(job="Pick a job (leave empty for a random one you can do)")
    @app_commands.choices(job=_job_choices())
    async def work(self, interaction: discord.Interaction, job: app_commands.Choice[str] | None = None) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        level = await self.level_of(guild_id, user_id)
        if job is not None:
            chosen = engine.JOBS_BY_KEY[job.value]
            if chosen.min_level > level:
                raise ModError(f"You need to be **level {chosen.min_level}** to work as a {chosen.name}. You're level {level}.")
        else:
            chosen = self.rng.choice(engine.unlocked_jobs(level))
        await self._cooldown(interaction, "work", engine.WORK_COOLDOWN, "work")
        result = engine.work(chosen, level, self.rng)
        prestige = await self.bot.db.prestige_get(guild_id, user_id)
        if prestige:
            result = dataclasses.replace(result, pay=prestige_engine.boosted(result.pay, prestige))
        account = await self.bot.db.eco_adjust(guild_id, user_id, wallet=result.pay)
        lines = [result.story(self.rng)]
        if result.lucky:
            lines.append("🍀 **Lucky shift!** You got a 50% bonus.")
        if level:
            lines.append(f"⭐ Level {level} bonus: +{level}%")
        if prestige:
            lines.append(f"✨ Prestige {prestige} bonus: +{prestige_engine.bonus_percent(prestige)}%")
        embed = discord.Embed(title=f"{chosen.emoji} {chosen.name}", description="\n".join(lines), color=COLOR_SUCCESS)
        embed.set_footer(text=f"Wallet: {account.wallet:,} · you can work again in {format_duration(engine.WORK_COOLDOWN)}")
        await interaction.response.send_message(embed=embed, **await remind_button(self.bot, guild_id, user_id, "work"))
        quest_progress(self.bot, guild_id, user_id, "work", channel_id=interaction.channel_id)

    @app_commands.command(name="crime", description="Break a small law: better pay than a job, or a fine")
    @app_commands.guild_only()
    async def crime(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        level = await self.level_of(guild_id, user_id)
        await self._cooldown(interaction, "crime", engine.CRIME_COOLDOWN, "try another crime")
        result = engine.crime(level, self.rng)
        lines = []
        if result.success:
            prestige = await self.bot.db.prestige_get(guild_id, user_id)
            pay = prestige_engine.boosted(result.amount, prestige)
            account = await self.bot.db.eco_adjust(guild_id, user_id, wallet=pay)
            lines.append(result.crime.win.format(amount=coins(pay)))
            if level:
                lines.append(f"⭐ Level {level} bonus: +{level}%")
            if prestige:
                lines.append(f"✨ Prestige {prestige} bonus: +{prestige_engine.bonus_percent(prestige)}%")
        else:
            lost = await self.bot.db.eco_take_total(guild_id, user_id, result.amount)  # wallet first, then the bank
            account = await self.bot.db.eco_get(guild_id, user_id)
            lines.append(result.crime.lose.format(amount=coins(result.amount)))
            if lost < result.amount:
                lines.append(f"You could only pay {coins(lost)}.")
        embed = discord.Embed(title=f"{result.crime.emoji} {result.crime.name}", description="\n".join(lines),
                              color=COLOR_SUCCESS if result.success else COLOR_DANGER)
        embed.set_footer(text=f"Wallet: {account.wallet:,} · next try in {format_duration(engine.CRIME_COOLDOWN)}")
        await interaction.response.send_message(embed=embed, **await remind_button(self.bot, guild_id, user_id, "crime"))

    @app_commands.command(name="pay", description="Give some of your coins to another member")
    @app_commands.guild_only()
    @app_commands.describe(member="Who gets the coins", amount="How many: 250, 1.5k, half or all")
    async def pay(self, interaction: discord.Interaction, member: discord.Member, amount: str) -> None:
        if member.bot:
            raise ModError("Bots can't use coins.")
        if member.id == interaction.user.id:
            raise ModError("You can't pay yourself.")
        account = await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)
        value = self._amount(amount, account.wallet)
        if not await self.bot.db.eco_transfer(interaction.guild.id, interaction.user.id, member.id, value):
            raise ModError("You don't have that many coins in your wallet any more.")
        await interaction.response.send_message(
            f"💸 {interaction.user.mention} paid {member.mention} {coins(value)}.",
            allowed_mentions=discord.AllowedMentions(users=[member]),
        )

    @app_commands.command(name="deposit", description="Put coins in your bank, where they can't be robbed")
    @app_commands.guild_only()
    @app_commands.describe(amount="How many: 250, 1.5k, half or all")
    async def deposit(self, interaction: discord.Interaction, amount: str) -> None:
        account = await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)
        value = self._amount(amount, account.wallet)
        updated = await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=-value, bank=value)
        if updated is None:
            raise ModError("You don't have that many coins in your wallet any more.")
        await interaction.response.send_message(
            f"🏦 Deposited {coins(value)}. Wallet: {coins(updated.wallet)} · Bank: {coins(updated.bank)}", ephemeral=True
        )

    @app_commands.command(name="withdraw", description="Take coins out of your bank")
    @app_commands.guild_only()
    @app_commands.describe(amount="How many: 250, 1.5k, half or all")
    async def withdraw(self, interaction: discord.Interaction, amount: str) -> None:
        account = await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)
        value = self._amount(amount, account.bank)
        updated = await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=value, bank=-value)
        if updated is None:
            raise ModError("You don't have that many coins in your bank any more.")
        await interaction.response.send_message(
            f"👛 Withdrew {coins(value)}. Wallet: {coins(updated.wallet)} · Bank: {coins(updated.bank)}", ephemeral=True
        )

    @app_commands.command(name="richest", description="The members with the most coins")
    @app_commands.guild_only()
    async def richest(self, interaction: discord.Interaction) -> None:
        top = await self.bot.db.eco_top(interaction.guild.id, 100)
        lines = [
            f"{MEDALS.get(place, f'`{place}.`')} <@{account.user_id}> — {coins(account.total)}"
            for place, account in enumerate(top, start=1)
        ]
        pages = pages_from_lines("💎 Richest members", lines, empty="Nobody has any coins yet. Try `/daily`!", color=GOLD)
        await send_paged(interaction, pages, ephemeral=False)

    # ------------------------------------------------------------------ robbing

    rob = app_commands.Group(name="rob", description="Rob a place or another member (risky!)", guild_only=True)

    @rob.command(name="place", description="Rob a store, bank or casino. Bigger loot, bigger risk")
    @app_commands.describe(place="Where to rob. The chance of success is shown for each place")
    @app_commands.choices(place=_place_choices())
    async def rob_place(self, interaction: discord.Interaction, place: app_commands.Choice[str]) -> None:
        target = engine.PLACES_BY_KEY[place.value]
        guild_id, user_id = interaction.guild.id, interaction.user.id
        account = await self.bot.db.eco_get(guild_id, user_id)
        if account.wallet < target.needs:
            raise ModError(
                f"You need at least {coins(target.needs)} in your wallet to rob the {target.name}, "
                f"so you can pay the fine if you're caught. You have {coins(account.wallet)}."
            )
        await self._cooldown(interaction, "rob", engine.ROB_COOLDOWN, "rob anyone")
        outcome = engine.rob_place(target, self.rng)
        if outcome.success:
            updated = await self.bot.db.eco_adjust(guild_id, user_id, wallet=outcome.amount)
            text = self.rng.choice(target.win_lines).format(amount=coins(outcome.amount))
            embed = discord.Embed(title=f"{target.emoji} {target.name} — success!", description=text, color=COLOR_SUCCESS)
        else:
            lost = await self.bot.db.eco_take_up_to(guild_id, user_id, outcome.amount)
            updated = await self.bot.db.eco_get(guild_id, user_id)
            text = self.rng.choice(target.lose_lines).format(amount=coins(lost))
            embed = discord.Embed(title=f"{target.emoji} {target.name} — caught!", description=text, color=COLOR_DANGER)
        embed.set_footer(text=f"Odds were {target.chance_percent}% · Wallet: {updated.wallet:,}")
        await interaction.response.send_message(embed=embed)

    @rob.command(name="person", description="Try to steal from another member's wallet (bank coins are safe)")
    @app_commands.describe(member="Who to rob")
    async def rob_person(self, interaction: discord.Interaction, member: discord.Member) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        if member.bot:
            raise ModError("Bots don't carry any coins.")
        if member.id == user_id:
            raise ModError("You can't rob yourself.")
        victim = await self.bot.db.eco_get(guild_id, member.id)
        robber = await self.bot.db.eco_get(guild_id, user_id)
        problem = engine.rob_player_problem(victim.wallet, robber.wallet)
        if problem:
            raise ModError(problem)
        now = int(time.time())
        protected = await self.bot.db.cooldown_left(guild_id, member.id, "robbed", now)
        if protected:
            raise ModError(f"{member.display_name} was robbed recently and is protected {self._wait_text(protected)}.")
        await self._cooldown(interaction, "rob", engine.ROB_COOLDOWN, "rob anyone")

        outcome = engine.rob_player(victim.wallet, robber.wallet, self.rng)
        if outcome.success:
            moved = await self.bot.db.eco_transfer_up_to(guild_id, member.id, user_id, outcome.amount)
            await self.bot.db.set_cooldown(guild_id, member.id, "robbed", now + engine.ROBBED_PROTECTION)
            embed = discord.Embed(
                title="🦹 Robbery worked!",
                description=f"{interaction.user.mention} snatched {coins(moved)} from {member.mention}'s wallet!",
                color=COLOR_SUCCESS,
            )
            embed.set_footer(text="Tip: /deposit keeps your coins safe from robbers")
        else:
            moved = await self.bot.db.eco_transfer_up_to(guild_id, user_id, member.id, outcome.amount)
            embed = discord.Embed(
                title="🚔 Caught!",
                description=f"{interaction.user.mention} tried to rob {member.mention} and got caught. "
                f"The fine of {coins(moved)} goes to {member.mention}.",
                color=COLOR_DANGER,
            )
        await interaction.response.send_message(
            embed=embed, allowed_mentions=discord.AllowedMentions(users=[member, interaction.user])
        )

    @rob.command(name="odds", description="See the odds and rewards for every place you can rob")
    async def rob_odds(self, interaction: discord.Interaction) -> None:
        lines = [
            f"{p.emoji} **{p.name}** — {p.chance_percent}% chance · loot {p.low:,}-{p.high:,} · "
            f"fine {p.fine_low:,}-{p.fine_high:,} (needs {p.needs:,} in your wallet)"
            for p in engine.PLACES
        ]
        lines.append(
            f"🦹 **Another member** — {round(engine.ROB_PLAYER_CHANCE * 100)}% chance · you take "
            f"{round(engine.ROB_STEAL_RANGE[0] * 100)}-{round(engine.ROB_STEAL_RANGE[1] * 100)}% of their wallet · "
            f"a failed robbery costs you {round(engine.ROB_FINE_RANGE[0] * 100)}-{round(engine.ROB_FINE_RANGE[1] * 100)}% "
            "of yours, paid to them"
        )
        embed = discord.Embed(title="🚨 Robbery odds", description="\n\n".join(lines), color=COLOR_WARN)
        embed.set_footer(text=f"One attempt per {format_duration(engine.ROB_COOLDOWN)}. Coins in the bank can't be robbed.")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ------------------------------------------------------------------ /economy (staff)

    economy = app_commands.Group(
        name="economy",
        description="Set up the economy and give or take coins",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    async def _log(self, interaction: discord.Interaction, member: discord.Member, text: str) -> None:
        embed = discord.Embed(title="💰 Economy change", description=text, color=COLOR_INFO)
        embed.add_field(name="By", value=interaction.user.mention, inline=True)
        embed.add_field(name="Member", value=member.mention, inline=True)
        await self.bot.actions.send_modlog(interaction.guild, embed)

    @economy.command(name="setup", description="Start the economy: creates the economy channel")
    @guarded_sub("manage_guild", bot_perms=("manage_channels",))
    @app_commands.describe(channel="Use this channel instead of creating a new one")
    async def economy_setup(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None) -> None:
        await interaction.response.defer(ephemeral=True)
        channel, created, problems = await self.configure(interaction.guild, channel)
        lines = [
            f"✅ The economy is on. Its home is {channel.mention}" + (" (I created it)." if created else "."),
            "Everyone can start with `/daily` and `/work`.",
        ]
        lines += [f"⚠️ {problem}" for problem in problems]
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @economy.command(name="give", description="Add coins to a member's wallet")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Who gets the coins", amount="How many coins to add")
    async def economy_give(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, engine.MAX_AMOUNT]
    ) -> None:
        if member.bot:
            raise ModError("Bots don't have coins.")
        updated = await self.bot.db.eco_adjust(interaction.guild.id, member.id, wallet=amount)
        await interaction.response.send_message(
            f"✅ Gave {member.mention} {coins(amount)}. Their wallet: {coins(updated.wallet)}", ephemeral=True
        )
        await self._log(interaction, member, f"Gave {coins(amount)}")

    @economy.command(name="take", description="Remove coins from a member (wallet first, then bank)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Who to take coins from", amount="How many coins to remove")
    async def economy_take(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, engine.MAX_AMOUNT]
    ) -> None:
        taken = await self.bot.db.eco_take_total(interaction.guild.id, member.id, amount)
        account = await self.bot.db.eco_get(interaction.guild.id, member.id)
        note = "" if taken == amount else f" (that was everything they had, you asked for {coins(amount)})"
        await interaction.response.send_message(
            f"✅ Took {coins(taken)} from {member.mention}{note}. Left: {coins(account.total)}", ephemeral=True
        )
        await self._log(interaction, member, f"Took {coins(taken)}")

    @economy.command(name="set", description="Set a member's wallet (and bank) to an exact amount")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Whose account to change", wallet="New wallet amount", bank="New bank amount (leave empty to keep it)")
    async def economy_set(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        wallet: app_commands.Range[int, 0, engine.MAX_AMOUNT],
        bank: app_commands.Range[int, 0, engine.MAX_AMOUNT] | None = None,
    ) -> None:
        updated = await self.bot.db.eco_set(interaction.guild.id, member.id, wallet=wallet, bank=bank)
        await interaction.response.send_message(
            f"✅ {member.mention} now has {coins(updated.wallet)} in the wallet and {coins(updated.bank)} in the bank.",
            ephemeral=True,
        )
        await self._log(interaction, member, f"Set wallet to {coins(updated.wallet)}, bank to {coins(updated.bank)}")

    @economy.command(name="reset", description="Wipe a member's coins and cooldowns")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(member="Whose account to wipe")
    async def economy_reset(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self.bot.db.eco_reset(interaction.guild.id, member.id)
        await interaction.response.send_message(f"✅ {member.mention}'s account was reset.", ephemeral=True)
        await self._log(interaction, member, "Reset the account to zero")

    @economy.command(name="lottery", description="Turn the weekly lottery on or off and set the ticket price")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(enabled="Is the lottery running? (switching it off refunds the tickets)", price="Coins for one ticket")
    async def economy_lottery(
        self, interaction: discord.Interaction, enabled: bool, price: app_commands.Range[int, 1, 1_000_000] | None = None
    ) -> None:
        cog = self.bot.get_cog("Lottery")
        refunded = await cog.configure(interaction.guild.id, enabled, price)
        if enabled:
            config = await cog.settings(interaction.guild.id)
            text = f"✅ The lottery is on. A ticket costs {coins(config['price'])}."
        else:
            text = "✅ The lottery is off." + (f" {refunded} player{'s' if refunded != 1 else ''} got their ticket money back." if refunded else "")
        await interaction.response.send_message(text, ephemeral=True)

    @economy.command(name="interest", description="Set the daily interest on coins in the bank (0 turns it off)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(percent="Percent added every day (0 to 10)", most="The most one member can get in a day")
    async def economy_interest(
        self,
        interaction: discord.Interaction,
        percent: app_commands.Range[int, 0, engine.INTEREST_MAX_PERCENT],
        most: app_commands.Range[int, 1, 1_000_000] | None = None,
    ) -> None:
        percent, cap = await self.bot.get_cog("Lottery").set_interest(interaction.guild.id, percent, most)
        await interaction.response.send_message(f"✅ Bank interest is {engine.interest_text(percent, cap)}.", ephemeral=True)

    @economy.command(name="status", description="Show where the economy lives and how many accounts exist")
    @guarded_sub("manage_guild", bot_perms=())
    async def economy_status(self, interaction: discord.Interaction) -> None:
        config = await self.bot.db.get_json(interaction.guild.id, ECO_KEY)
        if config is None:
            raise ModError("The economy isn't set up yet. Start it with `/economy setup`.")
        channel = interaction.guild.get_channel(config.get("channel_id") or 0)
        accounts = await self.bot.db.eco_count(interaction.guild.id)
        await interaction.response.send_message(
            f"Economy channel: {channel.mention if channel else '*deleted — run `/economy setup`*'}\n"
            f"Members with coins: **{accounts}**",
            ephemeral=True,
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Economy(bot))
