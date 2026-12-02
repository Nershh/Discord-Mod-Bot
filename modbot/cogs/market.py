from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from .. import market_engine as engine
from .. import shop_engine
from ..economy_engine import coins
from ..ui import build_pages, send_paged
from ..utils import COLOR_INFO, COLOR_SUCCESS, COLOR_WARN, ModError, truncate

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

GOLD = 0xF1C40F


def _label(item: str, quantity: int) -> str:
    loot = shop_engine.LOOT_BY_KEY.get(item)
    return shop_engine.loot_text(loot, quantity) if loot else f"{item} ×{quantity:,}"


def _users(*ids: int) -> discord.AllowedMentions:
    """Only these members may be pinged by a message."""
    return discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=user_id) for user_id in ids if user_id])


class Market(commands.Cog):
    """Members sell the things they found to each other: at a fixed price, or to the highest bidder."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    market = app_commands.Group(name="market", description="Buy and sell the things you found", guild_only=True)
    auction = app_commands.Group(name="auction", description="Sell to the highest bidder", parent=market)

    async def cog_load(self) -> None:
        self.settle_loop.start()

    async def cog_unload(self) -> None:
        self.settle_loop.cancel()

    # ------------------------------------------------------------------ helpers

    def _who(self, guild: discord.Guild, user_id: int) -> str:
        member = guild.get_member(user_id)
        return discord.utils.escape_markdown(member.display_name) if member is not None else "a former member"

    async def _owned(self, interaction: discord.Interaction, item: str, quantity: int) -> shop_engine.Loot:
        loot = shop_engine.find_loot(item)
        owned = shop_engine.sellable(await self.bot.db.inv_list(interaction.guild.id, interaction.user.id))
        if loot is None or loot.key not in owned:
            raise ModError("You don't have that. Check `/inventory`.")
        if quantity > owned[loot.key]:
            raise ModError(f"You only have {_label(loot.key, owned[loot.key])}.")
        return loot

    def _price(self, text: str, what: str = "price") -> int:
        try:
            return engine.parse_price(text, what=what)
        except engine.PriceError as error:
            raise ModError(str(error)) from None

    def _number(self, text: str, what: str) -> int:
        number = engine.clean_number(text)
        if number is None:
            raise ModError(f"Pick the {what} from the list, or type its number.")
        return number

    # ------------------------------------------------------------------ fixed prices

    @market.command(name="sell", description="Put something up for sale at a price you choose")
    @app_commands.describe(item="What to sell", quantity="How many", price="The price for all of them together, e.g. 500 or 1.5k")
    async def market_sell(self, interaction: discord.Interaction, item: str, price: str, quantity: app_commands.Range[int, 1, engine.MAX_QUANTITY] = 1) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        loot = await self._owned(interaction, item, quantity)
        amount = self._price(price)
        now = int(time.time())
        result = await self.bot.db.market_list(guild_id, user_id, loot.key, quantity, amount, now, now + engine.LISTING_SECONDS, engine.MAX_LISTINGS)
        if result["status"] == "too_many":
            raise ModError(f"You already have {engine.MAX_LISTINGS} things for sale. Sell or cancel one first (`/market mine`).")
        if result["status"] != "ok":
            raise ModError("You don't have that any more.")
        num = result["num"]
        embed = discord.Embed(
            title=f"🏪 For sale: #{num}",
            description=f"{_label(loot.key, quantity)} for **{coins(amount)}**" + (f" ({coins(engine.each(amount, quantity))} each)" if quantity > 1 else "")
            + f"\nAnyone can buy it with `/market buy {num}`.\nYou'll get {coins(engine.seller_gets(amount))} after the {engine.FEE_BP // 100}% market fee."
            f"\nIf nobody buys it within {engine.LISTING_DAYS} days it comes back to you. (`/market cancel {num}` to take it back now.)",
            color=GOLD,
        )
        await interaction.response.send_message(embed=embed)

    @market.command(name="browse", description="See what is for sale")
    @app_commands.describe(item="Only show this kind of item")
    async def market_browse(self, interaction: discord.Interaction, item: str = "") -> None:
        key = None
        if item.strip():
            loot = shop_engine.find_loot(item)
            if loot is None:
                raise ModError("I don't know that item. Pick one from the list.")
            key = loot.key
        listings = await self.bot.db.market_browse(interaction.guild.id, key, 100)
        lines = []
        for listing in listings:
            each = f" ({coins(engine.each(listing['price'], listing['qty']))} each)" if listing["qty"] > 1 else ""
            lines.append(f"**#{listing['num']}** {_label(listing['item'], listing['qty'])} — {coins(listing['price'])}{each}\nSold by {self._who(interaction.guild, listing['seller'])}")
        pages = build_pages("🏪 The market", lines, per_page=8, color=GOLD, empty="Nothing is for sale. Put something up with `/market sell`!", footer="Buy with /market buy <number>")
        await send_paged(interaction, pages, ephemeral=False)

    @market.command(name="buy", description="Buy something that is for sale")
    @app_commands.describe(listing="The listing (pick from the list, or type its number)")
    async def market_buy(self, interaction: discord.Interaction, listing: str) -> None:
        num = self._number(listing, "listing")
        guild, buyer = interaction.guild, interaction.user
        result = await self.bot.db.market_buy(guild.id, num, buyer.id, engine.FEE_BP)
        status = result["status"]
        if status == "gone":
            raise ModError("That listing is gone. Someone else may have bought it. Check `/market browse`.")
        if status == "own":
            raise ModError("That's your own listing. Use `/market cancel` to take it back.")
        if status == "short":
            account = await self.bot.db.eco_get(guild.id, buyer.id)
            raise ModError(f"That costs {coins(result['listing']['price'])} and you have {coins(account.wallet)} in your wallet.")
        sold = result["listing"]
        embed = discord.Embed(
            title="🛒 Sold!",
            description=f"**{discord.utils.escape_markdown(buyer.display_name)}** bought {_label(sold['item'], sold['qty'])} for {coins(sold['price'])}.\n"
            f"<@{sold['seller']}> gets {coins(result['seller_gets'])} (the market keeps {coins(result['fee'])}).",
            color=COLOR_SUCCESS,
        )
        await interaction.response.send_message(embed=embed, allowed_mentions=_users(sold["seller"]))

    @market.command(name="mine", description="See what you have for sale")
    async def market_mine(self, interaction: discord.Interaction) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        lines = []
        for listing in await self.bot.db.market_mine(guild_id, user_id):
            lines.append(f"**#{listing['num']}** {_label(listing['item'], listing['qty'])} — {coins(listing['price'])} · back to you <t:{listing['expires_at']}:R>")
        auctions = [a for a in await self.bot.db.auction_list(guild_id) if a["seller"] == user_id]
        for auction in auctions:
            top = f"top bid {coins(auction['top_bid'])}" if auction["top_bidder"] else "no bids yet"
            lines.append(f"🔨 **Auction #{auction['num']}** {_label(auction['item'], auction['qty'])} — {top} · ends <t:{auction['ends_at']}:R>")
        pages = build_pages("📦 Your sales", lines, per_page=8, color=GOLD, empty="You have nothing for sale. Try `/market sell`!")
        await send_paged(interaction, pages, ephemeral=True)

    @market.command(name="cancel", description="Take one of your listings off the market")
    @app_commands.describe(listing="The listing (pick from the list, or type its number)")
    async def market_cancel(self, interaction: discord.Interaction, listing: str) -> None:
        num = self._number(listing, "listing")
        result = await self.bot.db.market_cancel(interaction.guild.id, num, interaction.user.id)
        if result["status"] == "gone":
            raise ModError("That listing is gone already.")
        if result["status"] == "not_yours":
            raise ModError("That isn't your listing.")
        sold = result["listing"]
        await interaction.response.send_message(f"↩️ Listing **#{num}** is off the market. {_label(sold['item'], sold['qty'])} is back in your inventory.", ephemeral=True)

    # ------------------------------------------------------------------ auctions

    @auction.command(name="start", description="Auction something to the highest bidder")
    @app_commands.describe(item="What to auction", start_price="The lowest first bid, e.g. 500 or 1.5k", quantity="How many", hours="How long it runs")
    async def auction_start(
        self,
        interaction: discord.Interaction,
        item: str,
        start_price: str,
        quantity: app_commands.Range[int, 1, engine.MAX_QUANTITY] = 1,
        hours: app_commands.Range[int, engine.AUCTION_MIN_HOURS, engine.AUCTION_MAX_HOURS] = engine.AUCTION_DEFAULT_HOURS,
    ) -> None:
        guild_id, user_id = interaction.guild.id, interaction.user.id
        loot = await self._owned(interaction, item, quantity)
        price = self._price(start_price, "starting price")
        now = int(time.time())
        ends_at = now + hours * 3600
        result = await self.bot.db.auction_create(guild_id, interaction.channel_id, user_id, loot.key, quantity, price, now, ends_at, engine.MAX_AUCTIONS)
        if result["status"] == "too_many":
            raise ModError(f"You already have {engine.MAX_AUCTIONS} auctions running. Wait for one to end first.")
        if result["status"] != "ok":
            raise ModError("You don't have that any more.")
        num = result["num"]
        embed = discord.Embed(
            title=f"🔨 Auction #{num}",
            description=f"**{discord.utils.escape_markdown(interaction.user.display_name)}** is auctioning {_label(loot.key, quantity)}!\n"
            f"Starting bid: **{coins(price)}** · ends <t:{ends_at}:R>\nBid with `/market auction bid {num} <amount>`.",
            color=GOLD,
        )
        await interaction.response.send_message(embed=embed)

    @auction.command(name="bid", description="Bid on an auction")
    @app_commands.describe(auction="The auction (pick from the list, or type its number)", amount="Your bid, e.g. 500 or 1.5k")
    async def auction_bid(self, interaction: discord.Interaction, auction: str, amount: str) -> None:
        num = self._number(auction, "auction")
        bid = self._price(amount, "bid")
        guild, bidder = interaction.guild, interaction.user
        result = await self.bot.db.auction_bid(guild.id, num, bidder.id, bid, int(time.time()), engine.BID_STEP_BP, engine.SNIPE_SECONDS)
        status = result["status"]
        if status == "gone":
            raise ModError("That auction is over or doesn't exist. See `/market auction list`.")
        if status == "ended":
            raise ModError("That auction has just ended. The winner is announced in a moment.")
        if status == "own":
            raise ModError("You can't bid on your own auction.")
        if status == "low":
            top = result["auction"]["top_bid"]
            raise ModError(f"Your bid must be at least {coins(result['minimum'])}" + (f" (the top bid is {coins(top)})." if top else " (the starting price)."))
        if status == "short":
            account = await self.bot.db.eco_get(guild.id, bidder.id)
            raise ModError(f"You have {coins(account.wallet)} in your wallet. Bids are taken from it straight away (and returned if someone beats you).")
        won = result["auction"]
        text = f"💰 **{discord.utils.escape_markdown(bidder.display_name)}** bid **{coins(bid)}** on auction **#{num}** ({_label(won['item'], won['qty'])})."
        pings = []
        if result["previous_bidder"] and result["previous_bidder"] != bidder.id:
            text += f"\n<@{result['previous_bidder']}>, you were outbid! Your {coins(result['previous_bid'])} is back in your wallet."
            pings.append(result["previous_bidder"])
        if result["extended"]:
            text += f"\n⏱️ A late bid! The auction now ends <t:{won['ends_at']}:R>."
        await interaction.response.send_message(embed=discord.Embed(description=text, color=COLOR_INFO), allowed_mentions=_users(*pings))

    @auction.command(name="list", description="See the auctions that are running")
    async def auction_list(self, interaction: discord.Interaction) -> None:
        lines = []
        for auction in await self.bot.db.auction_list(interaction.guild.id):
            top = f"top bid {coins(auction['top_bid'])} by {self._who(interaction.guild, auction['top_bidder'])}" if auction["top_bidder"] else f"starts at {coins(auction['start_price'])}"
            lines.append(f"**#{auction['num']}** {_label(auction['item'], auction['qty'])} — {top}\nSold by {self._who(interaction.guild, auction['seller'])} · ends <t:{auction['ends_at']}:R>")
        pages = build_pages("🔨 Auctions", lines, per_page=6, color=GOLD, empty="No auctions are running. Start one with `/market auction start`!", footer="Bid with /market auction bid <number> <amount>")
        await send_paged(interaction, pages, ephemeral=False)

    @auction.command(name="cancel", description="Call off one of your auctions (only if nobody has bid)")
    @app_commands.describe(auction="The auction (pick from the list, or type its number)")
    async def auction_cancel(self, interaction: discord.Interaction, auction: str) -> None:
        num = self._number(auction, "auction")
        result = await self.bot.db.auction_cancel(interaction.guild.id, num, interaction.user.id)
        if result["status"] == "gone":
            raise ModError("That auction is over or doesn't exist.")
        if result["status"] == "not_yours":
            raise ModError("That isn't your auction.")
        if result["status"] == "has_bids":
            raise ModError("Somebody has already bid, so it has to run until the end.")
        held = result["auction"]
        await interaction.response.send_message(f"↩️ Auction **#{num}** is called off. {_label(held['item'], held['qty'])} is back in your inventory.", ephemeral=True)

    # ------------------------------------------------------------------ the clock: finishing auctions, returning old listings

    @tasks.loop(seconds=30)
    async def settle_loop(self) -> None:
        try:
            await self.settle_due()
        except Exception:
            log.exception("Couldn't settle the market")

    @settle_loop.before_loop
    async def _before_settle(self) -> None:
        await self.bot.wait_until_ready()

    async def settle_due(self, now: int | None = None) -> int:
        """Finish every auction whose time is up and return the listings that nobody bought. Safe to run any time."""
        now = int(time.time()) if now is None else now
        returned = await self.bot.db.market_expire(now)
        if returned:
            log.info("%d unsold market listing(s) went back to their owners", len(returned))
        finished = 0
        for guild_id, num in await self.bot.db.auction_due(now):
            try:
                done = await self.bot.db.auction_settle(guild_id, num, engine.FEE_BP)
            except Exception:
                log.exception("Couldn't settle auction %s in %s", num, guild_id)
                continue
            if done is None:
                continue
            finished += 1
            await self._announce(done)
        return finished

    async def _announce(self, done: dict) -> None:
        channel = self.bot.get_channel(done["channel_id"])
        if channel is None:
            return
        guild = getattr(channel, "guild", None)
        label = _label(done["item"], done["qty"])
        if done["top_bidder"]:
            text = (
                f"🔨 **Auction #{done['num']} is over!** <@{done['top_bidder']}> won {label} for **{coins(done['top_bid'])}**.\n"
                f"<@{done['seller']}> receives {coins(done['seller_gets'])} (the market keeps {coins(done['fee'])})."
            )
            pings = _users(done["top_bidder"], done["seller"])
            color = COLOR_SUCCESS
        else:
            text = f"🔨 **Auction #{done['num']} ended with no bids.** <@{done['seller']}> has their {label} back."
            pings = _users(done["seller"])
            color = COLOR_WARN
        try:
            await channel.send(embed=discord.Embed(description=truncate(text, 4000), color=color), allowed_mentions=pings)
        except discord.HTTPException:
            log.info("Couldn't announce auction %s in %s", done["num"], getattr(guild, "id", "?"))

    # ------------------------------------------------------------------ autocomplete

    @market_sell.autocomplete("item")
    @auction_start.autocomplete("item")
    async def _item_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        owned = shop_engine.sellable(await self.bot.db.inv_list(interaction.guild.id, interaction.user.id))
        wanted = current.strip().casefold()
        found = []
        for key, quantity in owned.items():
            loot = shop_engine.LOOT_BY_KEY[key]
            label = f"{loot.emoji} {loot.name} ×{quantity}"
            if wanted in label.casefold():
                found.append(app_commands.Choice(name=truncate(label, 100), value=loot.name))
        return found[:25]

    @market_browse.autocomplete("item")
    async def _browse_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        wanted = current.strip().casefold()
        seen: dict[str, None] = {}
        for listing in await self.bot.db.market_browse(interaction.guild.id, None, 200):
            seen.setdefault(listing["item"])
        found = []
        for key in seen:
            loot = shop_engine.LOOT_BY_KEY.get(key)
            if loot and wanted in f"{loot.emoji} {loot.name}".casefold():
                found.append(app_commands.Choice(name=truncate(f"{loot.emoji} {loot.name}", 100), value=loot.name))
        return found[:25]

    @market_buy.autocomplete("listing")
    async def _buy_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        wanted = current.strip().casefold()
        found = []
        for listing in await self.bot.db.market_browse(interaction.guild.id, None, 100):
            label = f"#{listing['num']} {_label(listing['item'], listing['qty'])} — {listing['price']:,} coins"
            if wanted in label.casefold():
                found.append(app_commands.Choice(name=truncate(label, 100), value=str(listing["num"])))
        return found[:25]

    @market_cancel.autocomplete("listing")
    async def _cancel_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        wanted = current.strip().casefold()
        found = []
        for listing in await self.bot.db.market_mine(interaction.guild.id, interaction.user.id):
            label = f"#{listing['num']} {_label(listing['item'], listing['qty'])} — {listing['price']:,} coins"
            if wanted in label.casefold():
                found.append(app_commands.Choice(name=truncate(label, 100), value=str(listing["num"])))
        return found[:25]

    async def _auctions_for(self, interaction: discord.Interaction, current: str, *, mine: bool) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        wanted = current.strip().casefold()
        found = []
        for auction in await self.bot.db.auction_list(interaction.guild.id):
            if mine and auction["seller"] != interaction.user.id:
                continue
            top = f"top {auction['top_bid']:,}" if auction["top_bidder"] else f"from {auction['start_price']:,}"
            label = f"#{auction['num']} {_label(auction['item'], auction['qty'])} — {top} coins"
            if wanted in label.casefold():
                found.append(app_commands.Choice(name=truncate(label, 100), value=str(auction["num"])))
        return found[:25]

    @auction_bid.autocomplete("auction")
    async def _bid_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._auctions_for(interaction, current, mine=False)

    @auction_cancel.autocomplete("auction")
    async def _auction_cancel_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return await self._auctions_for(interaction, current, mine=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Market(bot))
