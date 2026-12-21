"""Pure logic for the free-games tracker: reading the Epic and Steam lists (no network here, so it is testable).

Epic comes from its public free-games feed. Steam comes from Steam's own store search for games that are on sale for
nothing (a limited-time "free to keep" offer). That list has no end times, so Steam offers are announced once.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

FREEGAMES_KEY = "freegames"  # where the settings are stored (kv_config)
FREEGAMES_ROLE_NAME = "🎁 Free Games"

EPIC_URL = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US"
# Games (category 998) that are on special for nothing: a limited-time "free to keep" offer.
STEAM_SEARCH_URL = (
    "https://store.steampowered.com/search/results/?query&start=0&count=100&category1=998"
    "&specials=1&maxprice=free&json=1&cc=us&l=english"
)

MAX_REMEMBERED = 300  # how many already-announced games to remember
EPIC_FREE_GAMES_PAGE = "https://store.epicgames.com/en-US/free-games"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-/]*$")  # what a store page name looks like (Epic sometimes sends "[]" instead)


@dataclass(frozen=True, slots=True)
class FreeGame:
    store: str  # "epic" or "steam"
    game_id: str
    title: str
    url: str
    image: str | None
    normal_price: str | None  # what it normally costs, e.g. "$14.99"
    ends_at: int | None  # unix time the offer ends, if known

    @property
    def key(self) -> str:
        """Identifies this offer. The end time is part of it, so a game that is free again later is announced again."""
        return f"{self.store}:{self.game_id}:{self.ends_at or 0}"

    @property
    def store_name(self) -> str:
        return {"epic": "Epic Games Store", "steam": "Steam"}.get(self.store, self.store.title())


def _parse_time(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _clean_slug(value: Any) -> str | None:
    return value if isinstance(value, str) and _SLUG.match(value) else None


def _is_giveaway_campaign(element: dict) -> bool:
    """True for Epic's holiday "mystery game" giveaways. Epic keeps a price of 0 on those even after the game is revealed,
    and their urlSlug names the campaign (for example "holidaysale-mysterygame1-2026") instead of the game."""
    slug = str(element.get("urlSlug") or "").lower()
    return "mystery" in slug or "holidaysale" in slug


def _is_wrapped_gift(element: dict) -> bool:
    """A mystery game Epic hasn't revealed yet: there is no game name or page to show."""
    return str(element.get("title") or "").strip().lower().startswith("mystery game")


def _epic_slug(element: dict, *, campaign: bool = False) -> str | None:
    for container in (element.get("offerMappings"), (element.get("catalogNs") or {}).get("mappings")):
        for mapping in container or []:
            slug = _clean_slug(mapping.get("pageSlug")) if isinstance(mapping, dict) else None
            if slug:
                return slug
    slug = _clean_slug(element.get("productSlug"))
    if slug or campaign:  # a campaign's urlSlug is the name of the giveaway, not a page of the game
        return slug
    return _clean_slug(element.get("urlSlug"))


def _epic_image(element: dict) -> str | None:
    images = {
        image.get("type"): image.get("url")
        for image in element.get("keyImages") or []
        if isinstance(image, dict) and isinstance(image.get("url"), str) and image["url"].startswith("https://")
    }
    for kind in ("OfferImageWide", "DieselStoreFrontWide", "featuredMedia", "Thumbnail", "OfferImageTall"):
        if images.get(kind):
            return images[kind]
    return None


def parse_epic(data: Any, now: float) -> list[FreeGame]:
    """Games that are free on Epic right now (the offer has started, hasn't ended, and costs nothing)."""
    try:
        elements = data["data"]["Catalog"]["searchStore"]["elements"]
    except (KeyError, TypeError):
        return []
    games: list[FreeGame] = []
    for element in elements or []:
        if not isinstance(element, dict):
            continue
        promotions = element.get("promotions") or {}
        window = None
        for group in promotions.get("promotionalOffers") or []:
            for offer in (group or {}).get("promotionalOffers") or []:
                start, end = _parse_time(offer.get("startDate")), _parse_time(offer.get("endDate"))
                percent = (offer.get("discountSetting") or {}).get("discountPercentage")
                if start is not None and end is not None and start <= now < end and percent == 0:
                    window = (start, end)
        if window is None or _is_wrapped_gift(element):
            continue
        total = (element.get("price") or {}).get("totalPrice") or {}
        campaign = _is_giveaway_campaign(element)
        if total.get("discountPrice") != 0:
            continue  # not actually free
        if not total.get("originalPrice") and not campaign:
            continue  # always free (no real discount to announce)
        slug, title, game_id = _epic_slug(element, campaign=campaign), element.get("title"), element.get("id")
        if not (title and game_id and (slug or campaign)):
            continue
        games.append(
            FreeGame(
                store="epic",
                game_id=str(game_id),
                title=str(title),
                url=f"https://store.epicgames.com/en-US/p/{slug}" if slug else EPIC_FREE_GAMES_PAGE,
                image=_epic_image(element),
                normal_price=(total.get("fmtPrice") or {}).get("originalPrice") if total.get("originalPrice") else None,
                ends_at=int(window[1]),
            )
        )
    return games


# --------------------------------------------------------------------------- Steam


def is_steam_list(data: Any) -> bool:
    """True if this looks like Steam's search answer (a list of items, possibly empty) and not an error or something new."""
    return isinstance(data, dict) and isinstance(data.get("items"), list)


def parse_steam_search(data: Any) -> list[FreeGame]:
    """Games Steam's own store search lists as on special for nothing.

    The list has no end times, so each offer read from it is announced once and not again.
    """
    items = data.get("items") if isinstance(data, dict) else None
    games: dict[str, FreeGame] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        name, logo = item.get("name"), item.get("logo")
        found = re.search(r"/apps/(\d+)/", logo) if isinstance(logo, str) else None
        if not (isinstance(name, str) and name.strip() and found):
            continue
        app_id = found.group(1)
        games.setdefault(
            app_id,
            FreeGame(
                store="steam",
                game_id=app_id,
                title=name.strip(),
                url=f"https://store.steampowered.com/app/{app_id}/",
                image=f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{app_id}/header.jpg",
                normal_price=None,
                ends_at=None,
            ),
        )
    return list(games.values())


def _already_announced(game: FreeGame, known: set[str]) -> bool:
    if game.key in known:
        return True
    if game.store != "steam":
        return False
    # Steam's list has no end times, so a Steam game counts as announced under any key it was remembered with
    # (earlier versions of the bot remembered Steam games together with an end time).
    prefix = f"steam:{game.game_id}:"
    return any(key.startswith(prefix) for key in known)


def new_games(games: list[FreeGame], seen: list[str]) -> list[FreeGame]:
    """The games not announced yet (each offer once, even when two lists mention it)."""
    known = set(seen)
    fresh = []
    for game in games:
        if not _already_announced(game, known):
            known.add(game.key)
            fresh.append(game)
    return fresh


def remember(seen: list[str], announced: list[FreeGame]) -> list[str]:
    result = list(seen)
    for game in announced:
        if game.key not in result:
            result.append(game.key)
    return result[-MAX_REMEMBERED:]
