from __future__ import annotations

import logging
import random
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import pet_engine, ranks
from .. import shop_engine as engine
from ..database import ShopItem
from ..economy_engine import coins
from ..events import quest_progress, remind_button
from ..ui import send_paged
from ..utils import COLOR_INFO, COLOR_SUCCESS, COLOR_WARN, ModError, format_duration, guarded_sub, truncate
from ..zone import pages_from_lines
from .selfroles import risky_permissions

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F
SERVER_PREFIX = "s:"  # the value of a server item in the /buy list (s:12 = server item number 12)
RETRY_AFTER_FAILURE = 3600  # a role that couldn't be taken away is tried again an hour later


def _tool_choices_for(current: str, items: list[ShopItem]) -> list[app_commands.Choice[str]]:
    wanted = current.strip().casefold()
    found: list[app_commands.Choice[str]] = []
    for product in engine.PRODUCTS:
        label = f"{product.emoji} {product.name} — {product.price:,} coins"
        if wanted in label.casefold():
            found.append(app_commands.Choice(name=truncate(label, 100), value=product.key))
    for item in items:
        label = f"🎭 {item.name} — {item.price:,} coins"
        if wanted in label.casefold():
            found.append(app_commands.Choice(name=truncate(label, 100), value=f"{SERVER_PREFIX}{item.id}"))
    return found[:25]


def _chunks(lines: list[str], limit: int = 1000) -> list[str]:
    """Join lines into blocks that each fit in one embed field."""
    blocks: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        line = truncate(line, limit)
        if current and size + len(line) + 1 > limit:
            blocks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += len(line) + 1
    if current:
        blocks.append("\n".join(current))
    return blocks


class Shop(commands.Cog):
    """Spend coins on better tools, double XP and roles; find things with /gather fish, /gather mine and /gather hunt and sell them."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot
        self.rng = random.Random()
        self._busy: set[tuple[int, int]] = set()

    async def cog_load(self) -> None:
        self.expire_roles.start()

    async def cog_unload(self) -> None:
        self.expire_roles.cancel()

    # ------------------------------------------------------------------ roles that run out

    @tasks.loop(seconds=60)
    async def expire_roles(self) -> None:
        try:
            await self.take_back_roles()
        except Exception:
            log.exception("Couldn't take back the shop roles that ran out")

    @expire_roles.before_loop
    async def _before_expire(self) -> None:
        await self.bot.wait_until_ready()

    async def take_back_roles(self, now: int | None = None) -> int:
        """Take away every shop role whose time is up. Returns how many members lost one."""
        now = int(time.time()) if now is None else now
        taken = 0
        for guild_id, user_id, role_id in await self.bot.db.timed_roles_due(now):
            guild = self.bot.get_guild(guild_id)
            if guild is None:  # the bot has left that server
                await self.bot.db.timed_role_delete(guild_id, user_id, role_id)
                continue
            member, role = guild.get_member(user_id), guild.get_role(role_id)
            if member is None or role is None:  # they left the server, or the role was deleted
                await self.bot.db.timed_role_delete(guild_id, user_id, role_id)
                continue
            if role in member.roles:
                try:
                    await member.remove_roles(role, reason="Shop role ran out")
                except discord.HTTPException as error:
                    log.warning("Couldn't take the shop role %s from %s in guild %s: %s", role_id, user_id, guild_id, error)
                    await self.bot.db.timed_role_set(guild_id, user_id, role_id, now + RETRY_AFTER_FAILURE)
                    continue
                taken += 1
            await self.bot.db.timed_role_delete(guild_id, user_id, role_id)
        return taken

    # ------------------------------------------------------------------ helpers

    def _enter(self, interaction: discord.Interaction) -> tuple[int, int]:
        key = (interaction.guild.id, interaction.user.id)
        if key in self._busy:
            raise ModError("One moment, I'm still busy with your last purchase.")
        self._busy.add(key)
        return key

    async def _cooldown(self, interaction: discord.Interaction, action: str, seconds: int, what: str) -> None:
        left = await self.bot.db.claim_cooldown(interaction.guild.id, interaction.user.id, action, int(time.time()), seconds)
        if left:
            raise ModError(f"⏳ You can {what} again <t:{int(time.time()) + left}:R> ({format_duration(left)}).")

    # ------------------------------------------------------------------ /shop

    @app_commands.command(name="shop", description="See what you can buy with your coins")
    @app_commands.guild_only()
    async def shop(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        tools = await self.bot.db.tools_get(guild_id, user_id)
        lines = ["**🛠️ Tools** — better tools find rarer things. Buy one step at a time with `/buy`."]
        for tool in engine.TOOLS:
            tier = tools.get(tool.key, 0)
            upgrade = engine.next_upgrade(tool.key, tier)
            line = f"{tool.emoji} **{tool.name(tier)}**"
            line += f" → next: **{upgrade.name}** for {coins(upgrade.price)}" if upgrade else " (the best there is!)"
            lines.append(line)
        lines.append("")
        lines.append("**⚡ Boosts**")
        for product in engine.PRODUCTS:
            if product.kind == "boost":
                lines.append(f"{product.emoji} **{product.name}** — {coins(product.price)}. {product.description}")
        embed = discord.Embed(title="🛒 The shop", description="\n".join(lines), color=GOLD)
        items = await self.bot.db.shop_list(guild_id)
        server_lines = []
        for item in items:
            role = interaction.guild.get_role(item.role_id)
            what = role.mention if role is not None else "*(role deleted)*"
            extra = f"\n> {item.description}" if item.description else ""
            server_lines.append(f"🎭 **{item.name}** — {coins(item.price)} · {what} {engine.hours_text(item.hours)}{extra}")
        for number, chunk in enumerate(_chunks(server_lines)):
            embed.add_field(name="🎭 Roles from this server" if number == 0 else "🎭 …more roles", value=chunk, inline=False)
        embed.set_footer(text="Buy with /buy · sell what you find with /sell")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="buy", description="Buy something from the shop")
    @app_commands.guild_only()
    @app_commands.describe(item="What to buy (pick from the list)", quantity="How many (only boosts can be bought more than once)")
    async def buy(self, interaction: discord.Interaction, item: str, quantity: app_commands.Range[int, 1, 50] = 1) -> None:
        server_item = await self._server_item(interaction.guild.id, item)
        product = None if server_item is not None else engine.find_product(item)
        if server_item is None and product is None:
            raise ModError("I don't have that in the shop. Pick something from the list that shows up while you type, or look at `/shop`.")
        key = self._enter(interaction)
        try:
            if server_item is not None:
                embed = await self._buy_role(interaction, server_item)
            elif product.kind == "tool":
                embed = await self._buy_tool(interaction, product)
            else:
                embed = await self._buy_boost(interaction, product, quantity)
        finally:
            self._busy.discard(key)
        await interaction.response.send_message(embed=embed)

    async def _server_item(self, guild_id: int, text: str) -> ShopItem | None:
        text = (text or "").strip()
        if text.startswith(SERVER_PREFIX) and text[len(SERVER_PREFIX):].isdigit():
            return await self.bot.db.shop_get(guild_id, int(text[len(SERVER_PREFIX):]))
        if engine.find_product(text) is not None:
            return None
        return await self.bot.db.shop_find(guild_id, text)

    @buy.autocomplete("item")
    async def _buy_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        items = await self.bot.db.shop_list(interaction.guild.id) if interaction.guild else []
        return _tool_choices_for(current, items)

    async def _charge(self, interaction: discord.Interaction, price: int):
        account = await self.bot.db.eco_adjust(interaction.guild.id, interaction.user.id, wallet=-price)
        if account is None:
            have = (await self.bot.db.eco_get(interaction.guild.id, interaction.user.id)).wallet
            raise ModError(f"You need {coins(price)} in your wallet for that and you have {coins(have)}. (`/withdraw` takes coins out of your bank.)")
        return account

    async def _buy_tool(self, interaction: discord.Interaction, product: engine.Product) -> discord.Embed:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        owned = await self.bot.db.tool_tier(guild_id, user_id, product.tool)
        problem = engine.tool_problem(product, owned)
        if problem:
            raise ModError(problem)
        account = await self._charge(interaction, product.price)
        await self.bot.db.tool_set(guild_id, user_id, product.tool, product.tier)
        tool = engine.TOOLS_BY_KEY[product.tool]
        embed = discord.Embed(
            title=f"{product.emoji} {product.name}",
            description=f"You bought the **{product.name}** for {coins(product.price)}!\nIt will find rarer things with `/{tool.activity}`.",
            color=COLOR_SUCCESS,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        return embed

    async def _buy_boost(self, interaction: discord.Interaction, product: engine.Product, quantity: int) -> discord.Embed:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        price = product.price * quantity
        account = await self._charge(interaction, price)
        until = await self.bot.db.boost_extend(guild_id, user_id, product.hours * 3600 * quantity, int(time.time()))
        embed = discord.Embed(
            title=f"{product.emoji} {product.name}",
            description=f"You bought {quantity} × **{product.name}** for {coins(price)}.\n"
            f"You earn **double XP** from chatting until <t:{until}:f> (<t:{until}:R>).",
            color=COLOR_SUCCESS,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        return embed

    async def _buy_role(self, interaction: discord.Interaction, item: ShopItem) -> discord.Embed:
        guild, member = interaction.guild, interaction.user
        role = guild.get_role(item.role_id)
        if role is None:
            raise ModError("The role for that item was deleted. Please tell a moderator.")
        protected = await ranks.protected_role_ids(self.bot.db, guild.id)
        if await ranks.cannot_hand_out(guild, role) or risky_permissions(role) or role.id in protected:
            raise ModError("I can't hand out that role right now. Please tell a moderator.")
        now = int(time.time())
        running = await self.bot.db.timed_role_get(guild.id, member.id, role.id)
        has = role in member.roles
        if has and (item.hours == 0 or running is None):
            raise ModError(f"You already have {role.mention}.")
        account = await self._charge(interaction, item.price)
        if not has:
            try:
                await member.add_roles(role, reason=f"Bought in the shop: {item.name}")
            except discord.HTTPException:
                await self.bot.db.eco_adjust(guild.id, member.id, wallet=item.price)  # nothing was given, so nothing is charged
                raise ModError("I couldn't give you that role, so you were not charged. Please tell a moderator.") from None
        if item.hours:
            until = max(running or 0, now) + item.hours * 3600
            await self.bot.db.timed_role_set(guild.id, member.id, role.id, until)
            when = f"You keep it until <t:{until}:f> (<t:{until}:R>)."
        else:
            when = "It's yours for good."
        embed = discord.Embed(
            title=f"🎭 {item.name}",
            description=f"You bought {role.mention} for {coins(item.price)}!\n{when}",
            color=COLOR_SUCCESS,
        )
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        return embed

    # ------------------------------------------------------------------ /inventory and /sell

    @app_commands.command(name="inventory", description="See your tools, your finds and your boost")
    @app_commands.guild_only()
    async def inventory(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        tools = await self.bot.db.tools_get(guild_id, user_id)
        items = engine.sellable(await self.bot.db.inv_list(guild_id, user_id))
        lines = [f"{tool.emoji} {tool.name(tools.get(tool.key, 0))}" for tool in engine.TOOLS]
        embed = discord.Embed(title=f"🎒 {interaction.user.display_name}'s inventory", color=GOLD)
        embed.add_field(name="Tools", value="\n".join(lines), inline=False)
        if items:
            found = [f"{engine.loot_text(engine.LOOT_BY_KEY[key], quantity)} — {coins(engine.LOOT_BY_KEY[key].value * quantity)}" for key, quantity in items.items()]
            embed.add_field(name="Finds", value=truncate("\n".join(found), 1024), inline=False)
            embed.set_footer(text=f"Everything is worth {engine.worth(items):,} coins · sell it with /sell")
        else:
            embed.add_field(name="Finds", value="Nothing yet. Try `/gather fish`, `/gather mine` or `/gather hunt`!", inline=False)
        until = await self.bot.db.boost_until(guild_id, user_id)
        if until > time.time():
            embed.add_field(name="⚡ Double XP", value=f"until <t:{int(until)}:f> (<t:{int(until)}:R>)", inline=False)
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="sell", description="Sell what you found for coins")
    @app_commands.guild_only()
    @app_commands.describe(item="What to sell (pick from the list, or 'all' for everything)", amount="How many: a number or all")
    async def sell(self, interaction: discord.Interaction, item: str = "all", amount: str = "all") -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        key = self._enter(interaction)
        try:
            owned = engine.sellable(await self.bot.db.inv_list(guild_id, user_id))
            if not owned:
                raise ModError("You have nothing to sell. Find things with `/gather fish`, `/gather mine` and `/gather hunt`.")
            sold: dict[str, int] = {}
            if item.strip().casefold() in {"all", "everything", ""}:
                for loot_key in owned:
                    quantity = await self.bot.db.inv_take_all(guild_id, user_id, loot_key)
                    if quantity:
                        sold[loot_key] = quantity
            else:
                loot = engine.find_loot(item)
                if loot is None or loot.key not in owned:
                    raise ModError("You don't have that. Check `/inventory`.")
                text = amount.strip().casefold().replace(",", "")
                if text in {"all", "everything", "max", ""}:
                    quantity = await self.bot.db.inv_take_all(guild_id, user_id, loot.key)
                elif text.isdigit() and int(text) > 0:
                    wanted = min(int(text), owned[loot.key])
                    quantity = wanted if await self.bot.db.inv_take(guild_id, user_id, loot.key, wanted) else 0
                else:
                    raise ModError("Type how many to sell, like `3`, or `all`.")
                if quantity:
                    sold[loot.key] = quantity
            if not sold:
                raise ModError("You don't have that any more.")
            total = engine.worth(sold)
            pet = await self.bot.db.pet_get(guild_id, user_id)
            extra = pet_engine.bonus_for(pet, total, int(time.time()))  # a happy pet adds a little to every sale
            prestige_extra = await self.bot.db.prestige_extra(guild_id, user_id, total + extra)  # and so does every prestige
            account = await self.bot.db.eco_adjust(guild_id, user_id, wallet=total + extra + prestige_extra)
        finally:
            self._busy.discard(key)
        lines = [f"{engine.loot_text(engine.LOOT_BY_KEY[key], quantity)} → {coins(engine.LOOT_BY_KEY[key].value * quantity)}" for key, quantity in sold.items()]
        if extra:
            species = pet_engine.BY_KEY[pet["species"]]
            lines.append(f"{species.emoji} {discord.utils.escape_markdown(pet['name'])} found you an extra {coins(extra)}!")
        if prestige_extra:
            lines.append(f"✨ Prestige bonus: +{coins(prestige_extra)}")
        embed = discord.Embed(title="💰 Sold!", description="\n".join(lines) + f"\n\n**Total: {coins(total + extra + prestige_extra)}**", color=COLOR_SUCCESS)
        embed.set_footer(text=f"Wallet: {account.wallet:,}")
        await interaction.response.send_message(embed=embed)
        quest_progress(self.bot, guild_id, user_id, "sell", channel_id=interaction.channel_id)

    @sell.autocomplete("item")
    async def _sell_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        owned = engine.sellable(await self.bot.db.inv_list(interaction.guild.id, interaction.user.id)) if interaction.guild else {}
        wanted = current.strip().casefold()
        choices = [app_commands.Choice(name=f"Everything ({engine.worth(owned):,} coins)", value="all")] if owned else []
        for key, quantity in owned.items():
            loot = engine.LOOT_BY_KEY[key]
            label = f"{loot.emoji} {loot.name} ×{quantity} ({loot.value * quantity:,} coins)"
            if wanted in label.casefold():
                choices.append(app_commands.Choice(name=truncate(label, 100), value=loot.name))
        return choices[:25]

    # ------------------------------------------------------------------ /gather fish /gather mine /gather hunt

    async def _gather(self, interaction: discord.Interaction, activity: engine.Activity) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        await self._cooldown(interaction, activity.key, activity.cooldown, activity.key)
        tool = engine.TOOL_FOR_ACTIVITY[activity.key]
        tier = await self.bot.db.tool_tier(guild_id, user_id, tool.key)
        loot = engine.roll(activity, tier, self.rng)
        if loot is not None:
            await self.bot.db.inv_add(guild_id, user_id, loot.key, 1)
        embed = discord.Embed(
            title=f"{activity.emoji} {activity.key.capitalize()}",
            description=engine.story(activity, loot, self.rng) + ("\nSell it with `/sell`." if loot is not None else ""),
            color=COLOR_SUCCESS if loot is not None else COLOR_WARN,
        )
        embed.set_footer(text=f"{tool.name(tier)} · you can go {activity.action} again in {format_duration(activity.cooldown)}")
        await interaction.response.send_message(embed=embed, **await remind_button(self.bot, guild_id, user_id, activity.key))
        quest_progress(self.bot, guild_id, user_id, activity.key, channel_id=interaction.channel_id)

    @app_commands.command(name="fish", description="Cast a line and see what bites (sell it with /sell)")
    @app_commands.guild_only()
    async def fish(self, interaction: discord.Interaction) -> None:
        await self._gather(interaction, engine.ACTIVITIES_BY_KEY["fish"])

    @app_commands.command(name="mine", description="Dig for ore and gems (sell them with /sell)")
    @app_commands.guild_only()
    async def mine(self, interaction: discord.Interaction) -> None:
        await self._gather(interaction, engine.ACTIVITIES_BY_KEY["mine"])

    @app_commands.command(name="hunt", description="Go hunting in the woods (sell your catch with /sell)")
    @app_commands.guild_only()
    async def hunt(self, interaction: discord.Interaction) -> None:
        await self._gather(interaction, engine.ACTIVITIES_BY_KEY["hunt"])

    # ------------------------------------------------------------------ staff: roles in the shop

    shopadmin = app_commands.Group(
        name="shopadmin",
        description="Put roles in the shop, or take them out",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @shopadmin.command(name="add", description="Sell a role in the shop")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(
        name="What it is called in the shop",
        role="The role members get",
        price="Its price in coins",
        hours="How long they keep it, in hours (0 = for good)",
        description="A few words about it",
    )
    async def shopadmin_add(
        self,
        interaction: discord.Interaction,
        name: app_commands.Range[str, 1, 40],
        role: discord.Role,
        price: app_commands.Range[int, 1, 1_000_000_000],
        hours: app_commands.Range[int, 0, engine.MAX_HOURS] = 0,
        description: app_commands.Range[str, 1, 100] | None = None,
    ) -> None:
        guild = interaction.guild
        name = " ".join(name.split())
        if engine.find_product(name) is not None or name.casefold().startswith(SERVER_PREFIX):
            raise ModError("That name is already used by something in the shop. Pick another.")
        from ..utils import role_error  # (kept here: only this command needs it)

        problem = role_error(guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        if role.id in await ranks.protected_role_ids(self.bot.db, guild.id):
            raise ModError(f"{role.mention} is one of the staff or restriction roles, so it can't be sold.")
        risky = risky_permissions(role)
        if risky:
            raise ModError(f"{role.mention} has powerful permissions ({', '.join(risky[:4])}), so I won't sell it.")
        if len(await self.bot.db.shop_list(guild.id)) >= engine.MAX_SERVER_ITEMS:
            raise ModError(f"The shop can hold {engine.MAX_SERVER_ITEMS} roles. Take one out with `/economy shopadmin remove` first.")
        item = await self.bot.db.shop_add(guild.id, name, description or "", price, role.id, hours)
        if item is None:
            raise ModError(f"There is already a shop item called **{name}**.")
        await interaction.response.send_message(
            f"✅ **{item.name}** is in the shop: {role.mention} for {coins(price)}, {engine.hours_text(hours)}.", ephemeral=True
        )

    @shopadmin.command(name="remove", description="Take a role out of the shop")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(item="The shop item to remove")
    async def shopadmin_remove(self, interaction: discord.Interaction, item: str) -> None:
        found = await self._server_item(interaction.guild.id, item)
        if found is None or not await self.bot.db.shop_remove(interaction.guild.id, found.id):
            raise ModError("I couldn't find that item. Pick it from the list.")
        await interaction.response.send_message(
            f"✅ **{found.name}** is no longer sold. (Members who already bought it keep it.)", ephemeral=True
        )

    @shopadmin_remove.autocomplete("item")
    async def _remove_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        wanted = current.strip().casefold()
        items = await self.bot.db.shop_list(interaction.guild.id) if interaction.guild else []
        return [
            app_commands.Choice(name=truncate(f"{item.name} — {item.price:,} coins", 100), value=f"{SERVER_PREFIX}{item.id}")
            for item in items
            if wanted in item.name.casefold()
        ][:25]

    @shopadmin.command(name="list", description="List the roles that are for sale")
    @guarded_sub("manage_guild", bot_perms=())
    async def shopadmin_list(self, interaction: discord.Interaction) -> None:
        items = await self.bot.db.shop_list(interaction.guild.id)
        lines = []
        for item in items:
            role = interaction.guild.get_role(item.role_id)
            lines.append(f"**{item.name}** — {coins(item.price)} · {role.mention if role else '*(role deleted)*'} {engine.hours_text(item.hours)}")
        await send_paged(
            interaction, pages_from_lines("🎭 Roles for sale", lines, color=COLOR_INFO, empty="No roles are for sale. Add one with `/economy shopadmin add`.")
        )

    # ------------------------------------------------------------------ staff: a role that runs out, given by hand

    @shopadmin.command(name="grant", description="Give a member a role that is taken back by itself")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    @app_commands.describe(member="Who gets the role", role="The role", days="How many days they keep it", hours="Extra hours on top of the days")
    async def shopadmin_grant(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        role: discord.Role,
        days: app_commands.Range[int, 0, 365] = 0,
        hours: app_commands.Range[int, 0, 23] = 0,
    ) -> None:
        guild = interaction.guild
        total = days * 24 + hours
        if total < 1:
            raise ModError("Say how long they keep it: give at least 1 hour (or some days).")
        from ..utils import role_error  # (kept here: only the staff commands need it)

        problem = role_error(guild, interaction.user, role)
        if problem:
            raise ModError(problem)
        if role.id in await ranks.protected_role_ids(self.bot.db, guild.id):
            raise ModError(f"{role.mention} is one of the staff or restriction roles. Use its own commands for that.")
        if member.bot:
            raise ModError("Bots don't need timed roles.")
        now = int(time.time())
        running = await self.bot.db.timed_role_get(guild.id, member.id, role.id)
        if role not in member.roles:
            try:
                await member.add_roles(role, reason=f"Timed role from {interaction.user} ({total} h)")
            except discord.HTTPException:
                raise ModError("I couldn't give them that role. Check that my role is above it.") from None
        until = max(running or 0, now) + total * 3600  # giving it again adds to the time that is left
        await self.bot.db.timed_role_set(guild.id, member.id, role.id, until)
        await interaction.response.send_message(
            f"✅ {member.mention} has {role.mention} until <t:{until}:f> (<t:{until}:R>), then I take it back.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @shopadmin.command(name="revoke", description="Take back a timed role right now")
    @guarded_sub("manage_guild", bot_perms=("manage_roles",))
    @app_commands.describe(member="Whose role", role="The role")
    async def shopadmin_revoke(self, interaction: discord.Interaction, member: discord.Member, role: discord.Role) -> None:
        guild = interaction.guild
        if await self.bot.db.timed_role_get(guild.id, member.id, role.id) is None:
            raise ModError("That member doesn't have a timed role like that. See `/economy shopadmin timed`.")
        if role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Timed role ended early by {interaction.user}")
            except discord.HTTPException:
                raise ModError("I couldn't take that role. Check that my role is above it.") from None
        await self.bot.db.timed_role_delete(guild.id, member.id, role.id)
        await interaction.response.send_message(
            f"✅ {member.mention} no longer has {role.mention}.", ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @shopadmin.command(name="timed", description="See who has a role that runs out")
    @guarded_sub("manage_guild", bot_perms=())
    async def shopadmin_timed(self, interaction: discord.Interaction) -> None:
        lines = []
        for user_id, role_id, expires_at in await self.bot.db.timed_roles_in_guild(interaction.guild.id):
            role = interaction.guild.get_role(role_id)
            lines.append(f"<@{user_id}> · {role.mention if role else '*(role deleted)*'} · ends <t:{expires_at}:R>")
        await send_paged(
            interaction, pages_from_lines("⏳ Roles that run out", lines, color=COLOR_INFO, empty="Nobody has a role that runs out.")
        )


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Shop(bot))
