"""Pure logic for the shop, the tools and the gathering commands /gather fish, /gather mine and /gather hunt (no Discord objects).

Everyone starts with a basic tool for each activity. Better tools are bought in the shop and make the rare finds more
likely. What you find goes into your inventory and is sold with /sell. Everything random takes a `random.Random`, so
tests can control it.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .economy_engine import coins

# --------------------------------------------------------------------------- tools

TOP_TIER = 3
UPGRADE_PRICES = (2_500, 20_000, 100_000)  # the price of tier 1, 2 and 3


@dataclass(frozen=True, slots=True)
class Tool:
    key: str
    emoji: str
    activity: str  # the activity it is used for
    names: tuple[str, ...]  # tier 0 (free) to tier 3

    def name(self, tier: int) -> str:
        return self.names[max(0, min(tier, TOP_TIER))]


TOOLS: tuple[Tool, ...] = (
    Tool("rod", "🎣", "fish", ("Wooden Rod", "Sturdy Rod", "Pro Rod", "Legendary Rod")),
    Tool("pickaxe", "⛏️", "mine", ("Stone Pickaxe", "Iron Pickaxe", "Diamond Pickaxe", "Mythril Pickaxe")),
    Tool("bow", "🏹", "hunt", ("Wooden Bow", "Hunter's Bow", "Longbow", "Legendary Bow")),
)
TOOLS_BY_KEY = {tool.key: tool for tool in TOOLS}
TOOL_FOR_ACTIVITY = {tool.activity: tool for tool in TOOLS}

# --------------------------------------------------------------------------- what the shop sells


@dataclass(frozen=True, slots=True)
class Product:
    key: str
    emoji: str
    name: str
    description: str
    price: int
    kind: str  # "tool" or "boost"
    tool: str | None = None  # tools: which one
    tier: int = 0  # tools: the tier it upgrades to
    hours: int = 0  # boosts: how long one lasts


def _tool_products() -> tuple[Product, ...]:
    found = []
    for tool in TOOLS:
        for tier in range(1, TOP_TIER + 1):
            found.append(
                Product(
                    key=f"{tool.key}{tier}",
                    emoji=tool.emoji,
                    name=tool.name(tier),
                    description=f"Upgrade for /{tool.activity}: rarer finds, much better value.",
                    price=UPGRADE_PRICES[tier - 1],
                    kind="tool",
                    tool=tool.key,
                    tier=tier,
                )
            )
    return tuple(found)


BOOST_FACTOR = 2.0  # a boost doubles the XP you earn from chatting
PRODUCTS: tuple[Product, ...] = (
    *_tool_products(),
    Product("xp1h", "⚡", "Double XP (1 hour)", "Twice the XP from chatting for an hour.", 4_000, "boost", hours=1),
    Product("xp24h", "🚀", "Double XP (24 hours)", "Twice the XP from chatting for a whole day.", 50_000, "boost", hours=24),
)
PRODUCTS_BY_KEY = {product.key: product for product in PRODUCTS}


def find_product(text: str) -> Product | None:
    """A product by its key (`rod2`) or its name (`sturdy rod`), ignoring capitals."""
    wanted = " ".join((text or "").split()).casefold()
    for product in PRODUCTS:
        if wanted in (product.key.casefold(), product.name.casefold()):
            return product
    return None


def tool_problem(product: Product, owned_tier: int) -> str | None:
    """Why this tool upgrade can't be bought now (None when it can). Tools are bought one tier at a time."""
    if product.kind != "tool":
        return None
    if product.tier <= owned_tier:
        return f"You already have the {TOOLS_BY_KEY[product.tool].name(owned_tier)}, which is as good or better."
    if product.tier > owned_tier + 1:
        return f"Buy the {TOOLS_BY_KEY[product.tool].name(owned_tier + 1)} first. Tools are upgraded one step at a time."
    return None


def next_upgrade(tool: str, owned_tier: int) -> Product | None:
    if owned_tier >= TOP_TIER:
        return None
    return PRODUCTS_BY_KEY[f"{tool}{owned_tier + 1}"]


# --------------------------------------------------------------------------- finds


@dataclass(frozen=True, slots=True)
class Loot:
    key: str
    emoji: str
    name: str
    value: int  # what /sell pays for one
    weights: tuple[int, int, int, int]  # how likely, with a tier 0, 1, 2 and 3 tool


@dataclass(frozen=True, slots=True)
class Activity:
    key: str  # also the command name
    emoji: str
    action: str  # "fishing"
    cooldown: int  # seconds between two tries
    nothing: tuple[int, int, int, int]  # the weights of coming home empty-handed
    nothing_line: str
    loot: tuple[Loot, ...]
    lines: tuple[str, ...]  # what happened; {found} is replaced by the find


COOLDOWN = 10 * 60

ACTIVITIES: tuple[Activity, ...] = (
    Activity(
        "fish", "🎣", "fishing", COOLDOWN, (25, 15, 8, 3), "The fish got away. Nothing this time.",
        (
            Loot("fish:boot", "🥾", "Old Boot", 3, (20, 10, 5, 2)),
            Loot("fish:carp", "🐟", "Carp", 25, (40, 35, 25, 15)),
            Loot("fish:tropical", "🐠", "Tropical Fish", 70, (20, 25, 25, 20)),
            Loot("fish:puffer", "🐡", "Pufferfish", 160, (8, 15, 20, 22)),
            Loot("fish:shark", "🦈", "Shark", 650, (2, 5, 13, 20)),
            Loot("fish:octopus", "🐙", "Giant Octopus", 1_400, (0, 2, 6, 12)),
            Loot("fish:whale", "🐋", "Golden Whale", 9_000, (0, 0, 1, 3)),
        ),
        (
            "You cast your line and reeled in {found}!",
            "Something tugged hard. It was {found}!",
            "After a quiet wait you pulled up {found}.",
        ),
    ),
    Activity(
        "mine", "⛏️", "mining", COOLDOWN, (20, 12, 6, 2), "You only found dust and a few pebbles. Nothing this time.",
        (
            Loot("mine:stone", "🪨", "Stone", 4, (30, 15, 8, 3)),
            Loot("mine:iron", "🔩", "Iron Ore", 30, (35, 35, 25, 15)),
            Loot("mine:silver", "🥈", "Silver", 90, (15, 22, 25, 20)),
            Loot("mine:gold", "🥇", "Gold", 250, (6, 12, 20, 22)),
            Loot("mine:diamond", "💎", "Diamond", 1_100, (2, 5, 12, 20)),
            Loot("mine:ruby", "🔴", "Ruby", 2_600, (0, 2, 6, 13)),
            Loot("mine:mythril", "💠", "Mythril", 11_000, (0, 0, 1, 3)),
        ),
        (
            "Your pickaxe struck something shiny: {found}!",
            "Deep in the tunnel you dug out {found}.",
            "Crack! The rock split open to show {found}.",
        ),
    ),
    Activity(
        "hunt", "🏹", "hunting", COOLDOWN, (22, 14, 7, 3), "The woods were silent. Nothing this time.",
        (
            Loot("hunt:rabbit", "🐇", "Rabbit", 20, (30, 20, 12, 6)),
            Loot("hunt:duck", "🦆", "Duck", 45, (30, 30, 22, 14)),
            Loot("hunt:deer", "🦌", "Deer", 140, (15, 22, 25, 22)),
            Loot("hunt:boar", "🐗", "Wild Boar", 330, (6, 12, 20, 22)),
            Loot("hunt:bear", "🐻", "Bear", 800, (2, 5, 12, 20)),
            Loot("hunt:bison", "🦬", "Bison", 1_900, (0, 2, 6, 13)),
            Loot("hunt:stag", "👑", "Royal Stag", 9_500, (0, 0, 1, 3)),
        ),
        (
            "You tracked it through the trees and caught {found}!",
            "A steady shot brought down {found}.",
            "Patience paid off: you bagged {found}.",
        ),
    ),
)
ACTIVITIES_BY_KEY = {activity.key: activity for activity in ACTIVITIES}
LOOT_BY_KEY = {loot.key: loot for activity in ACTIVITIES for loot in activity.loot}


def loot_text(loot: Loot, quantity: int = 1) -> str:
    return f"{loot.emoji} {loot.name}" + (f" ×{quantity:,}" if quantity != 1 else "")


def roll(activity: Activity, tier: int, rng: random.Random) -> Loot | None:
    """What this try finds with a tool of this tier (None: nothing)."""
    tier = max(0, min(tier, TOP_TIER))
    options: list[Loot | None] = [None, *activity.loot]
    weights = [activity.nothing[tier], *(loot.weights[tier] for loot in activity.loot)]
    return rng.choices(options, weights=weights, k=1)[0]


def expected_value(activity: Activity, tier: int) -> float:
    """What one try is worth on average, in coins (used by the tests and to keep the tiers worth their price)."""
    tier = max(0, min(tier, TOP_TIER))
    total = activity.nothing[tier] + sum(loot.weights[tier] for loot in activity.loot)
    return sum(loot.value * loot.weights[tier] for loot in activity.loot) / total


def story(activity: Activity, loot: Loot | None, rng: random.Random) -> str:
    if loot is None:
        return activity.nothing_line
    return rng.choice(activity.lines).format(found=f"**{loot.emoji} {loot.name}** (worth {coins(loot.value)})")


# --------------------------------------------------------------------------- selling


def sellable(inventory: dict[str, int]) -> dict[str, int]:
    """The items in an inventory that /sell knows how to sell."""
    return {key: quantity for key, quantity in inventory.items() if key in LOOT_BY_KEY and quantity > 0}


def worth(items: dict[str, int]) -> int:
    return sum(LOOT_BY_KEY[key].value * quantity for key, quantity in items.items() if key in LOOT_BY_KEY)


def find_loot(text: str) -> Loot | None:
    """An item by its key (`fish:carp`) or its name (`carp`), ignoring capitals."""
    wanted = " ".join((text or "").split()).casefold()
    for loot in LOOT_BY_KEY.values():
        if wanted in (loot.key.casefold(), loot.name.casefold()):
            return loot
    return None


# --------------------------------------------------------------------------- the server's own items (roles)

MAX_SERVER_ITEMS = 20
MAX_HOURS = 24 * 365


def hours_text(hours: int) -> str:
    if hours <= 0:
        return "for good"
    if hours % 24 == 0:
        days = hours // 24
        return f"for {days} day{'s' if days != 1 else ''}"
    return f"for {hours} hour{'s' if hours != 1 else ''}"
