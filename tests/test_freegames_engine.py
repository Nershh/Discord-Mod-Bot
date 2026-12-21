import copy
from datetime import datetime, timezone

from modbot import freegames_engine as fg

NOW = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc).timestamp()


def epic_element(title, game_id, *, price=1499, discount=0, start="2026-10-08T15:00:00.000Z", end="2026-10-15T15:00:00.000Z",
                 slug="game-b96ca8", upcoming=False, percent=0):
    window = {"startDate": start, "endDate": end, "discountSetting": {"discountType": "PERCENTAGE", "discountPercentage": percent}}
    offers = [{"promotionalOffers": [window]}]
    return {
        "title": title,
        "id": game_id,
        "productSlug": None,
        "urlSlug": "ugly-internal-slug",
        "offerMappings": [{"pageSlug": slug, "pageType": "productHome"}] if slug else [],
        "catalogNs": {"mappings": []},
        "keyImages": [
            {"type": "OfferImageTall", "url": "https://cdn1.epicgames.com/tall.jpg"},
            {"type": "OfferImageWide", "url": "https://cdn1.epicgames.com/wide.jpg"},
            {"type": "heroCarouselVideo", "url": "com.epicgames.video://abc"},
        ],
        "price": {"totalPrice": {"discountPrice": price if upcoming else discount, "originalPrice": price,
                                 "fmtPrice": {"originalPrice": f"${price / 100:.2f}"}}},
        "promotions": {"promotionalOffers": [] if upcoming else offers, "upcomingPromotionalOffers": offers if upcoming else []},
    }


def epic_payload(*elements):
    return {"data": {"Catalog": {"searchStore": {"elements": list(elements)}}}}


# --------------------------------------------------------------------------- Epic


def test_epic_free_game_is_read_correctly():
    games = fg.parse_epic(epic_payload(epic_element("Out of Sight", "abc123")), NOW)
    assert len(games) == 1
    game = games[0]
    assert (game.store, game.game_id, game.title) == ("epic", "abc123", "Out of Sight")
    assert game.url == "https://store.epicgames.com/en-US/p/game-b96ca8"
    assert game.image == "https://cdn1.epicgames.com/wide.jpg"  # the wide image is preferred; the video is ignored
    assert game.normal_price == "$14.99"
    assert game.ends_at == int(datetime(2026, 10, 15, 15, 0, tzinfo=timezone.utc).timestamp())
    assert game.store_name == "Epic Games Store"


def test_epic_upcoming_expired_and_not_free_offers_are_ignored():
    payload = epic_payload(
        epic_element("Next week", "u1", upcoming=True, start="2026-10-15T15:00:00.000Z", end="2026-10-22T15:00:00.000Z"),
        epic_element("Already over", "e1", start="2026-09-01T15:00:00.000Z", end="2026-09-08T15:00:00.000Z"),
        epic_element("Not started", "n1", start="2026-10-11T15:00:00.000Z", end="2026-10-18T15:00:00.000Z"),
        epic_element("Just a sale", "s1", percent=50, discount=750),
        epic_element("Always free", "f1", price=0),
    )
    assert fg.parse_epic(payload, NOW) == []


def test_epic_needs_a_store_page_to_link_to():
    broken = epic_element("No page", "x1", slug=None)
    broken["urlSlug"] = None
    assert fg.parse_epic(epic_payload(broken), NOW) == []
    fallback = epic_element("Old style", "x2", slug=None)
    games = fg.parse_epic(epic_payload(fallback), NOW)
    assert games[0].url.endswith("/ugly-internal-slug")


def test_epic_survives_missing_and_strange_data():
    for payload in (None, {}, {"data": None}, {"data": {"Catalog": {"searchStore": {"elements": None}}}}, [], "nope"):
        assert fg.parse_epic(payload, NOW) == []
    odd = epic_element("Odd", "o1")
    odd["promotions"] = None
    odd2 = epic_element("Odd2", "o2")
    odd2["keyImages"] = None
    odd2["price"] = None
    good = epic_element("Good", "g1")
    games = fg.parse_epic(epic_payload("junk", odd, odd2, good), NOW)
    assert [g.title for g in games] == ["Good"]
    no_image = epic_element("NoImage", "ni")
    no_image["keyImages"] = [{"type": "OfferImageWide", "url": "http://insecure/x.jpg"}]
    assert fg.parse_epic(epic_payload(no_image), NOW)[0].image is None


# --------------------------------------------------------------------------- Epic's holiday mystery games
# Epic keeps a price of 0 on these even after the game is revealed, and names the campaign (not the game) in urlSlug.


def mystery_game(title="Skull and Bones Deluxe Edition", *, number=1, live=True, start="2026-12-10T16:00:00.000Z", end="2026-12-17T16:00:00.000Z",
                 product_slug="skull-and-bones--deluxe-edition", percent=0, discount=0):
    """The entry as Epic's list gave it for Skull and Bones Deluxe Edition on 10 December 2026 (only the fields the bot reads)."""
    window = {"startDate": start, "endDate": end, "discountSetting": {"discountType": "PERCENTAGE", "discountPercentage": percent}}
    return {
        "title": title,
        "id": f"mystery{number}",
        "productSlug": product_slug,
        "urlSlug": f"holidaysale-mysterygame{number}-2026",
        "offerMappings": [],
        "price": {"totalPrice": {"discountPrice": discount, "originalPrice": 0, "fmtPrice": {"originalPrice": "0", "discountPrice": "0"}}},
        "promotions": {"promotionalOffers": [{"promotionalOffers": [window]}] if live else [],
                       "upcomingPromotionalOffers": [] if live else [{"promotionalOffers": [window]}]},
    }


AFTER_UNLOCK = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc).timestamp()


def test_a_revealed_mystery_game_is_announced_even_though_epic_lists_its_price_as_zero():
    (game,) = fg.parse_epic(epic_payload(mystery_game()), AFTER_UNLOCK)
    assert (game.store, game.title, game.game_id) == ("epic", "Skull and Bones Deluxe Edition", "mystery1")
    assert game.url == "https://store.epicgames.com/en-US/p/skull-and-bones--deluxe-edition"
    assert game.ends_at == int(datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc).timestamp())
    assert game.normal_price is None  # Epic gives no real price, and "0" must not be shown as one


def test_a_mystery_game_is_only_announced_while_its_window_is_open():
    entry = epic_payload(mystery_game())
    assert fg.parse_epic(entry, datetime(2026, 12, 10, 15, 59, tzinfo=timezone.utc).timestamp()) == []
    assert len(fg.parse_epic(entry, datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc).timestamp())) == 1
    assert fg.parse_epic(entry, datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc).timestamp()) == []
    assert fg.parse_epic(epic_payload(mystery_game(live=False)), AFTER_UNLOCK) == []  # listed as "coming up" only


def test_a_gift_epic_has_not_unwrapped_yet_is_not_announced():
    wrapped = mystery_game("Mystery Game 2 - Holiday Sale 2026", number=2, product_slug="[]",
                           start="2026-12-17T16:00:00.000Z", end="2026-12-18T16:00:00.000Z")
    assert fg.parse_epic(epic_payload(wrapped), datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc).timestamp()) == []
    assert fg.parse_epic(epic_payload(mystery_game("mystery game 1", product_slug="[]")), AFTER_UNLOCK) == []


def test_a_mystery_game_without_a_page_links_to_epics_free_games_page_not_to_the_giveaways_name():
    for slug in ("[]", None, "", 7, "a b"):
        (game,) = fg.parse_epic(epic_payload(mystery_game(product_slug=slug)), AFTER_UNLOCK)
        assert game.url == "https://store.epicgames.com/en-US/free-games"
    paged = mystery_game(product_slug="[]")
    paged["offerMappings"] = [{"pageSlug": "skull-and-bones-deluxe-edition-ab12cd"}]
    assert fg.parse_epic(epic_payload(paged), AFTER_UNLOCK)[0].url.endswith("/p/skull-and-bones-deluxe-edition-ab12cd")


def test_a_mystery_game_still_has_to_really_be_free():
    assert fg.parse_epic(epic_payload(mystery_game(percent=50)), AFTER_UNLOCK) == []
    assert fg.parse_epic(epic_payload(mystery_game(discount=750)), AFTER_UNLOCK) == []


def test_games_that_are_always_free_are_still_left_out():
    always = mystery_game("Some Free To Play Game", product_slug="some-game")
    always["urlSlug"] = "some-game"  # not part of a giveaway campaign
    assert fg.parse_epic(epic_payload(always), AFTER_UNLOCK) == []


def test_the_mystery_game_and_the_weekly_game_can_be_announced_together_and_only_once():
    weekly = epic_element("Out of Sight", "abc123", start="2026-12-10T16:00:00.000Z", end="2026-12-17T16:00:00.000Z")
    games = fg.parse_epic(epic_payload(weekly, mystery_game()), AFTER_UNLOCK)
    assert [g.title for g in games] == ["Out of Sight", "Skull and Bones Deluxe Edition"]
    fresh = fg.new_games(games, [])
    assert len(fresh) == 2
    assert fg.new_games(games, fg.remember([], fresh)) == []


def test_a_page_name_of_the_wrong_shape_is_not_used_for_the_link():
    odd = epic_element("Odd page", "p1", slug="[]")
    odd["urlSlug"] = "fine-slug"
    assert fg.parse_epic(epic_payload(odd), NOW)[0].url.endswith("/p/fine-slug")
    worse = epic_element("Worse page", "p2", slug="../../evil?x=1")
    worse["urlSlug"] = None
    assert fg.parse_epic(epic_payload(worse), NOW) == []


def test_the_post_of_a_game_without_a_price_does_not_show_a_price():
    discord = __import__("pytest").importorskip("discord")
    if not hasattr(discord, "Embed"):
        return
    from modbot.cogs.freegames import game_embed

    (game,) = fg.parse_epic(epic_payload(mystery_game()), AFTER_UNLOCK)
    text = game_embed(game).description
    assert text.startswith("**FREE** on Epic Games Store")
    assert "~~" not in text
    (weekly,) = fg.parse_epic(epic_payload(epic_element("Out of Sight", "abc123")), NOW)
    assert game_embed(weekly).description.startswith("~~$14.99~~ **FREE**")


# --------------------------------------------------------------------------- Steam (the store's own list)


def search_payload(*apps):
    return {"desc": "", "items": [
        {"name": name, "logo": f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{app}/abc/capsule_sm_120.jpg"}
        for name, app in apps]}


def test_the_store_list_gives_free_to_keep_games_without_end_times():
    games = fg.parse_steam_search(search_payload(("Pony Island", 405640), ("Fireside Feelings", 2990600)))
    assert [(g.game_id, g.title) for g in games] == [("405640", "Pony Island"), ("2990600", "Fireside Feelings")]
    assert games[0].url == "https://store.steampowered.com/app/405640/"
    assert games[0].image.endswith("/apps/405640/header.jpg")
    assert games[0].ends_at is None and games[0].store == "steam"


def test_only_a_list_of_items_counts_as_steams_answer():
    assert fg.is_steam_list({"desc": "", "items": []})  # nothing free right now is still an answer
    assert fg.is_steam_list(search_payload(("A", 1)))
    for other in (None, {}, [], "<html>", {"items": None}, {"items": "x"}, {"success": 0}, {"desc": ""}):
        assert not fg.is_steam_list(other)


def test_steamdb_is_gone_from_the_engine():
    assert not hasattr(fg, "STEAMDB_URL") and not hasattr(fg, "parse_steamdb")
    assert fg.STEAM_SEARCH_URL.startswith("https://store.steampowered.com/search/results/")


def test_steams_own_list_asks_for_games_on_special_for_nothing_as_json():
    query = fg.STEAM_SEARCH_URL.split("?", 1)[1].split("&")
    for part in ("specials=1", "maxprice=free", "category1=998", "json=1"):
        assert part in query, part


def test_the_store_list_survives_strange_input():
    for payload in (None, {}, [], "x", {"items": None}, {"items": "x"}, {"items": ["junk", None, 5, {}]},
                    {"items": [{"name": "No logo"}, {"name": "Bad logo", "logo": "https://x/y.jpg"}, {"logo": "/apps/5/x.jpg"}]}):
        assert fg.parse_steam_search(payload) == []
    twice = fg.parse_steam_search(search_payload(("A", 1), ("A", 1)))
    assert len(twice) == 1


# --------------------------------------------------------------------------- remembering what was posted


def sample(game_id="1", store="epic", ends=100):
    return fg.FreeGame(store, game_id, "T", "https://x", None, None, ends)


def test_an_offer_is_identified_by_store_game_and_end_time():
    assert sample().key == "epic:1:100"
    assert sample().key != sample(ends=200).key  # the same game free again later counts as new
    assert sample().key != sample(store="steam").key
    assert sample(ends=None).key == "epic:1:0"


def test_only_unseen_games_are_announced_once_each():
    a, b = sample("1"), sample("2")
    assert fg.new_games([a, b], []) == [a, b]
    assert fg.new_games([a, b], [a.key]) == [b]
    assert fg.new_games([a, b], [a.key, b.key]) == []
    assert fg.new_games([a, copy.copy(a)], []) == [a]  # listed twice, announced once


def test_a_steam_game_is_announced_once_even_though_its_list_has_no_end_time():
    game = sample("5", "steam", ends=None)
    assert game.key == "steam:5:0"
    assert fg.new_games([game], []) == [game]
    assert fg.new_games([game], [game.key]) == []


def test_steam_games_remembered_by_an_earlier_version_are_not_announced_again():
    # earlier versions remembered a Steam offer together with the time it ended
    older = sample("5", "steam", ends=1000)
    now_listed = sample("5", "steam", ends=None)
    assert fg.new_games([now_listed], [older.key]) == []
    other = sample("6", "steam", ends=None)
    assert fg.new_games([other], [older.key]) == [other]  # a different game is still new
    assert fg.new_games([sample("55", "steam", ends=None)], [sample("5", "steam", ends=1000).key]) != []  # 55 is not 5
    assert fg.new_games([sample("5", "steam", ends=None)], [sample("55", "steam", ends=1000).key]) != []  # and 5 is not 55


def test_an_epic_game_is_never_mistaken_for_a_steam_one_with_the_same_number():
    steam = sample("570", "steam", ends=None)
    epic_open_ended = sample("570", "epic", ends=None)
    epic_timed = sample("570", "epic", ends=1000)
    assert fg.new_games([epic_open_ended, epic_timed], [steam.key]) == [epic_open_ended, epic_timed]


def test_an_epic_game_free_again_at_a_different_time_is_a_new_offer():
    first = sample("5", "epic", ends=1000)
    again = sample("5", "epic", ends=9999)
    assert fg.new_games([again], [first.key]) == [again]


def test_the_memory_is_kept_short_and_without_duplicates():
    seen = fg.remember([], [sample("1")])
    assert fg.remember(seen, [sample("1")]) == seen
    many = [sample(str(i)) for i in range(fg.MAX_REMEMBERED + 50)]
    kept = fg.remember([], many)
    assert len(kept) == fg.MAX_REMEMBERED
    assert kept[-1] == many[-1].key
