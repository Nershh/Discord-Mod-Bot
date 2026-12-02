"""Pure rules for /market: fixed-price listings and auctions between members (no Discord objects, no database)."""

from __future__ import annotations

import re

FEE_BP = 500  # the server keeps 5% of every sale (in hundredths of a percent)
MAX_LISTINGS = 10  # open listings per member
MAX_AUCTIONS = 3  # running auctions per member
LISTING_DAYS = 7  # an unsold listing goes back to its owner after this long
LISTING_SECONDS = LISTING_DAYS * 86400
AUCTION_DEFAULT_HOURS = 24
AUCTION_MIN_HOURS = 1
AUCTION_MAX_HOURS = 72
SNIPE_SECONDS = 120  # a bid in the last two minutes gives everybody two more minutes
BID_STEP_BP = 500  # each bid must beat the last by at least 5% (and at least 1 coin)
MAX_PRICE = 1_000_000_000
MAX_QUANTITY = 100_000


class PriceError(ValueError):
    """The text isn't a usable price. The message is safe to show to the member."""


_PRICE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmb]?)$")
_SUFFIX = {"": 1, "k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def parse_price(text: str | None, *, what: str = "price") -> int:
    """250, 1,000, 1.5k, 2m... as a whole number of coins between 1 and MAX_PRICE."""
    raw = (text or "").strip().lower().replace(",", "").replace("_", "").replace(" ", "")
    match = _PRICE.match(raw) if len(raw) <= 20 else None
    if not match:
        raise PriceError(f"Type a {what} in coins, like `250`, `1.5k` or `2m`.")
    value = int(float(match.group(1)) * _SUFFIX[match.group(2)])
    if value < 1:
        raise PriceError(f"The {what} must be at least 1 coin.")
    if value > MAX_PRICE:
        raise PriceError(f"The {what} can't be more than {MAX_PRICE:,} coins.")
    return value


def fee(price: int) -> int:
    return price * FEE_BP // 10_000


def seller_gets(price: int) -> int:
    return price - fee(price)


def each(price: int, quantity: int) -> int:
    """What one item costs (rounded up, so the figure shown is never lower than it really is)."""
    return -(-price // max(quantity, 1))


def min_next_bid(start_price: int, top_bid: int) -> int:
    """The smallest bid allowed: the starting price for the first bid, then 5% more than the top bid."""
    if top_bid <= 0:
        return start_price
    return top_bid + max(1, top_bid * BID_STEP_BP // 10_000)


def extended_end(ends_at: int, now: int) -> int:
    """The end of an auction after a bid placed at `now` (pushed back if the bid came in the last minutes)."""
    return max(ends_at, now + SNIPE_SECONDS) if ends_at - now <= SNIPE_SECONDS else ends_at


def clean_number(text: str | None) -> int | None:
    """A listing / auction number typed as `12`, `#12` or `Listing 12`: the digits, or None."""
    digits = re.sub(r"\D", "", text or "")
    return int(digits) if digits and len(digits) <= 9 else None
