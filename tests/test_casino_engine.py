import random

import pytest

from modbot import casino_engine as casino
from modbot.casino_engine import Blackjack, hand_value, is_blackjack


# --------------------------------------------------------------------------- coin flip and slots


def test_coinflip_wins_a_little_under_half_the_time():
    rng = random.Random(1)
    wins = sum(casino.coinflip(rng) for _ in range(40_000))
    assert abs(wins / 40_000 - casino.COINFLIP_CHANCE) < 0.01
    assert casino.COINFLIP_CHANCE < 0.5  # the house has an edge
    assert casino.COINFLIP_CHANCE * casino.COINFLIP_MULTIPLIER < 1


def test_slots_pay_out_a_bit_less_than_they_take_in():
    rtp = casino.slots_return_to_player()
    assert 0.85 < rtp < 0.97


def test_slots_simulation_matches_the_exact_odds():
    rng = random.Random(2)
    spins = 200_000
    returned = sum(casino.slots_multiplier(casino.spin_slots(rng)) for _ in range(spins))
    assert abs(returned / spins - casino.slots_return_to_player()) < 0.06  # the rare jackpots make this noisy


def test_slot_payout_rules():
    assert casino.slots_multiplier(("🍒", "🍒", "🍒")) == 8
    assert casino.slots_multiplier(("💎", "💎", "💎")) == 300
    assert casino.slots_multiplier(("🍒", "🍒", "🍋")) == casino.SLOT_PAIR
    assert casino.slots_multiplier(("🍒", "🍋", "🍒")) == casino.SLOT_PAIR
    assert casino.slots_multiplier(("🍋", "🍒", "🍒")) == casino.SLOT_PAIR
    assert casino.slots_multiplier(("🍒", "🍋", "🍊")) == 0
    # rarer symbols pay more
    ordered = sorted(casino.SLOT_WEIGHTS, key=lambda s: -casino.SLOT_WEIGHTS[s])
    pays = [casino.SLOT_TRIPLE[s] for s in ordered]
    assert pays == sorted(pays)
    assert set(casino.SLOT_TRIPLE) == set(casino.SLOT_WEIGHTS)


def test_spun_reels_only_use_known_symbols():
    rng = random.Random(3)
    for _ in range(300):
        assert set(casino.spin_slots(rng)) <= set(casino.SLOT_WEIGHTS)


# --------------------------------------------------------------------------- roulette


def test_roulette_colours():
    assert casino.roulette_color(0) == "green"
    assert casino.roulette_color(1) == "red"
    assert casino.roulette_color(2) == "black"
    assert casino.roulette_color(36) == "red"
    assert len(casino.RED_NUMBERS) == 18


def test_every_roulette_bet_has_a_small_house_edge():
    for bet in casino.ROULETTE_BETS:
        if bet.numbers is None:
            chance = 1 / 37
        else:
            chance = len(bet.numbers) / 37
        expected = chance * bet.multiplier
        assert 0.97 <= expected <= 0.98, (bet.key, expected)


def test_roulette_bets_pay_only_when_they_should():
    red, black = casino.ROULETTE_BY_KEY["red"], casino.ROULETTE_BY_KEY["black"]
    assert casino.roulette_multiplier(red, 1) == 2
    assert casino.roulette_multiplier(red, 2) == 0
    assert casino.roulette_multiplier(red, 0) == 0  # zero beats red and black
    assert casino.roulette_multiplier(black, 0) == 0
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["green"], 0) == 36
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["odd"], 0) == 0
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["even"], 0) == 0
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["low"], 18) == 2
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["low"], 19) == 0
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["high"], 19) == 2
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["dozen1"], 12) == 3
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["dozen1"], 13) == 0
    assert casino.roulette_multiplier(casino.ROULETTE_BY_KEY["dozen3"], 36) == 3


def test_a_single_number_bet_needs_a_valid_number():
    single = casino.ROULETTE_BY_KEY["number"]
    assert casino.roulette_multiplier(single, 17, 17) == 36
    assert casino.roulette_multiplier(single, 17, 18) == 0
    assert casino.roulette_multiplier(single, 0, 0) == 36
    with pytest.raises(ValueError):
        casino.roulette_multiplier(single, 17)
    with pytest.raises(ValueError):
        casino.roulette_multiplier(single, 17, 37)


def test_the_groups_of_numbers_are_the_right_size():
    sizes = {bet.key: len(bet.numbers) for bet in casino.ROULETTE_BETS if bet.numbers is not None}
    assert sizes == {
        "red": 18, "black": 18, "odd": 18, "even": 18, "low": 18, "high": 18,
        "dozen1": 12, "dozen2": 12, "dozen3": 12, "green": 1,
    }
    assert casino.ROULETTE_BY_KEY["red"].numbers.isdisjoint(casino.ROULETTE_BY_KEY["black"].numbers)


# --------------------------------------------------------------------------- blackjack


def C(text):
    """'AS' -> ('A', '♠'), '10H' -> ('10', '♥')"""
    suits = {"S": "♠", "H": "♥", "D": "♦", "C": "♣"}
    return text[:-1], suits[text[-1]]


class Stacked(random.Random):
    """A random generator whose shuffle deals exactly the cards given, in order, then a plain deck."""

    def __init__(self, *cards):
        super().__init__(0)
        self.order = [C(card) for card in cards]

    def shuffle(self, deck):
        rest = [card for card in deck if card not in self.order]
        deck[:] = rest + list(reversed(self.order))


def game(bet, *cards):
    """Cards are dealt in this order: player, player, dealer, dealer, then draws."""
    return Blackjack(bet, Stacked(*cards))


def test_hand_values():
    assert hand_value([C("KS"), C("QH")]) == 20
    assert hand_value([C("AS"), C("KH")]) == 21
    assert hand_value([C("AS"), C("AH")]) == 12
    assert hand_value([C("AS"), C("AH"), C("9D")]) == 21
    assert hand_value([C("AS"), C("6H"), C("5D")]) == 12
    assert hand_value([C("10S"), C("10H"), C("5D")]) == 25
    assert hand_value([C("9S"), C("2H")]) == 11
    assert hand_value([C("AS"), C("AH"), C("AD"), C("AC"), C("9S")]) == 13


def test_a_natural_blackjack_is_two_cards_only():
    assert is_blackjack([C("AS"), C("KH")])
    assert not is_blackjack([C("7S"), C("7H"), C("7D")])


def test_player_blackjack_pays_three_to_two_right_away():
    hand = game(100, "AS", "KH", "9S", "8H")
    assert hand.finished and hand.outcome == "blackjack"
    assert hand.payout == 250
    odd = game(15, "AS", "KH", "9S", "8H")
    assert odd.payout == 15 + 15 * 3 // 2


def test_both_blackjack_is_a_push_and_dealer_blackjack_only_loses():
    both = game(100, "AS", "KH", "AD", "QC")
    assert both.finished and both.outcome == "push" and both.payout == 100
    dealer = game(100, "9S", "8H", "AD", "QC")
    assert dealer.finished and dealer.outcome == "lose" and dealer.payout == 0


def test_busting_loses_immediately():
    hand = game(100, "10S", "6H", "9D", "8C", "KS")
    assert not hand.finished
    hand.hit()
    assert hand.finished and hand.outcome == "bust" and hand.payout == 0


def test_standing_makes_the_dealer_draw_to_seventeen():
    hand = game(100, "10S", "9H", "10D", "6C", "5S")  # dealer 16 draws a 5 -> 21
    hand.stand()
    assert [hand_value(hand.dealer), hand.outcome, hand.payout] == [21, "lose", 0]

    hand = game(100, "10S", "9H", "10D", "6C", "10S")  # dealer 16 draws a 10 -> bust
    hand.stand()
    assert hand.outcome == "dealer_bust" and hand.payout == 200

    hand = game(100, "10S", "9H", "10D", "7C")  # dealer has 17 and stands
    hand.stand()
    assert hand.outcome == "win" and hand.payout == 200 and len(hand.dealer) == 2


def test_dealer_stands_on_a_soft_seventeen():
    hand = game(100, "10S", "8H", "AD", "6C")
    hand.stand()
    assert len(hand.dealer) == 2 and hand_value(hand.dealer) == 17
    assert hand.outcome == "win"


def test_equal_totals_push():
    hand = game(100, "10S", "8H", "10D", "8C")
    hand.stand()
    assert hand.outcome == "push" and hand.payout == 100


def test_reaching_21_by_hitting_ends_the_hand_without_a_blackjack_bonus():
    hand = game(100, "7S", "7H", "10D", "8C", "7D")
    hand.hit()
    assert hand.finished and hand_value(hand.player) == 21
    assert hand.outcome == "win" and hand.payout == 200  # three cards: not a natural


def test_doubling_doubles_the_bet_and_gives_exactly_one_card():
    hand = game(50, "5S", "6H", "10D", "7C", "10S")
    assert hand.can_double
    hand.double()
    assert hand.finished and len(hand.player) == 3 and hand.total_bet == 100
    assert hand.outcome == "win" and hand.payout == 200

    lost = game(50, "5S", "6H", "10D", "7C", "2S")
    lost.double()
    assert lost.outcome == "lose" and lost.payout == 0 and lost.total_bet == 100


def test_doubling_into_a_bust_loses_the_doubled_bet():
    hand = game(50, "10S", "6H", "10D", "7C", "9S")
    hand.double()
    assert hand.outcome == "bust" and hand.payout == 0 and hand.total_bet == 100


def test_you_cant_double_after_hitting_or_on_a_finished_hand():
    hand = game(50, "2S", "3H", "10D", "7C", "2D", "9S")
    hand.hit()
    assert not hand.can_double
    with pytest.raises(ValueError):
        hand.double()
    finished = game(50, "AS", "KH", "9D", "7C")
    assert not finished.can_double


def test_moves_after_the_hand_is_over_do_nothing():
    hand = game(100, "10S", "9H", "10D", "7C")
    hand.stand()
    cards = list(hand.player)
    hand.hit()
    hand.stand()
    assert hand.player == cards and hand.outcome == "win"


def test_no_random_hand_ever_breaks_the_rules():
    rng = random.Random(8)
    for _ in range(4000):
        hand = Blackjack(100, rng)
        while not hand.finished:
            move = rng.choice(["hit", "stand", "double"])
            if move == "hit":
                hand.hit()
            elif move == "double" and hand.can_double:
                hand.double()
            else:
                hand.stand()
        assert hand.outcome in {"blackjack", "win", "dealer_bust", "push", "lose", "bust"}
        assert 0 <= hand.payout <= hand.total_bet * 2.5
        if hand.outcome in {"lose", "bust"}:
            assert hand.payout == 0
        if hand.outcome == "bust":
            assert hand_value(hand.player) > 21
        if hand.outcome in {"win", "lose", "push", "dealer_bust"} and not is_blackjack(hand.player):
            assert hand_value(hand.dealer) >= 17
        assert len({card for card in hand.player + hand.dealer + hand.deck}) == 52  # no card appears twice


def test_basic_play_loses_a_little_to_the_house():
    rng = random.Random(21)
    total = 0
    hands = 20_000
    for _ in range(hands):
        hand = Blackjack(10, rng)
        while not hand.finished:
            hand.hit() if hand_value(hand.player) < 15 else hand.stand()
        total += hand.payout - hand.total_bet
    assert -0.12 < total / (hands * 10) < 0.0


def test_hand_text_hides_the_dealers_second_card():
    assert casino.hand_text([C("AS"), C("KH")], hide_second=True) == "`A♠` `??`"
    assert casino.hand_text([C("AS"), C("KH")]) == "`A♠` `K♥`"


# --------------------------------------------------------------------------- cups


class Hidden(random.Random):
    """Hides the ball under a chosen cup."""

    def __init__(self, cup):
        super().__init__(0)
        self.cup = cup

    def randrange(self, *args, **kwargs):
        return self.cup


def test_the_cups_pay_three_times_for_a_one_in_three_chance_and_so_are_fair():
    assert casino.CUPS == 3 and casino.CUPS_MULTIPLIER == 3
    assert casino.cups_return_to_player() == 1.0


def test_picking_the_cup_with_the_ball_pays_three_times_the_bet():
    for ball in range(3):
        game = casino.Cups(200, Hidden(ball))
        assert not game.finished and game.payout == 0
        assert game.pick(ball) is True
        assert game.finished and game.won and game.payout == 600


def test_picking_an_empty_cup_loses_the_bet():
    for ball in range(3):
        for cup in range(3):
            if cup != ball:
                game = casino.Cups(200, Hidden(ball))
                assert game.pick(cup) is False
                assert game.finished and not game.won and game.payout == 0


def test_only_the_first_pick_counts_and_the_cups_are_numbered_zero_to_two():
    game = casino.Cups(100, Hidden(1))
    game.pick(0)
    assert game.pick(1) is False  # too late: cup 0 was already lifted
    assert game.picked == 0 and game.payout == 0
    for bad in (-1, 3, 99):
        with pytest.raises(ValueError):
            casino.Cups(100, Hidden(0)).pick(bad)


def test_the_ball_is_under_each_cup_a_third_of_the_time():
    rng = random.Random(7)
    counts = [0, 0, 0]
    for _ in range(30_000):
        counts[casino.Cups(10, rng).ball] += 1
    assert all(abs(count / 30_000 - 1 / 3) < 0.015 for count in counts)


def test_always_picking_the_same_cup_breaks_even_over_many_games():
    rng = random.Random(8)
    games, bet = 60_000, 10
    returned = 0
    for _ in range(games):
        game = casino.Cups(bet, rng)
        game.pick(0)
        returned += game.payout
    assert abs(returned / (games * bet) - 1.0) < 0.03


# --------------------------------------------------------------------------- mines


class Laid(random.Random):
    """Puts the mines on chosen tiles."""

    def __init__(self, *tiles):
        super().__init__(0)
        self.tiles = list(tiles)

    def sample(self, population, k, **kwargs):
        assert k == len(self.tiles)
        return list(self.tiles)


def test_the_board_is_five_by_five_and_mines_go_from_one_to_twenty_four():
    assert (casino.MINES_SIDE, casino.MINES_TILES) == (5, 25)
    assert (casino.MINES_MIN, casino.MINES_MAX) == (1, 24)
    for bad in (0, 25, -3):
        with pytest.raises(ValueError):
            casino.Mines(100, bad, random.Random(1))


def test_the_requested_number_of_distinct_mines_is_laid_on_the_board():
    for mines in range(1, 25):
        game = casino.Mines(100, mines, random.Random(mines))
        assert len(game.mine_tiles) == mines
        assert all(0 <= tile < 25 for tile in game.mine_tiles)
        assert game.safe_total == 25 - mines


def test_the_payout_table_for_a_few_known_cases():
    table = casino.mines_multiplier_hundredths
    assert table(1, 0) == 100  # nothing opened: just the bet
    assert table(1, 1) == 101
    assert table(3, 1) == 110
    assert table(3, 3) == 144
    assert table(5, 5) == 332
    assert table(24, 1) == 2425
    assert table(15, 5) == 20450


def test_the_payout_is_the_fair_odds_minus_three_percent_rounded_down():
    from fractions import Fraction
    from math import comb, floor

    for mines in range(1, 25):
        for found in range(1, 25 - mines + 1):
            chance = Fraction(comb(25 - mines, found), comb(25, found))
            fair = floor(Fraction(97, 100) / chance * 100)
            assert casino.mines_multiplier_hundredths(mines, found) == min(fair, casino.MINES_MAX_MULTIPLIER_HUNDREDTHS)


def test_payouts_grow_with_every_tile_and_with_every_extra_mine():
    table = casino.mines_multiplier_hundredths
    for mines in range(1, 25):
        row = [table(mines, found) for found in range(0, 25 - mines + 1)]
        for before, after in zip(row, row[1:]):
            assert after > before or after == casino.MINES_MAX_MULTIPLIER_HUNDREDTHS  # grows each tile, until the cap
        assert all(value >= 101 for value in row[1:])  # opening a tile always pays something
    for found in range(1, 10):
        column = [table(mines, found) for mines in range(1, 25 - found + 1)]
        assert column == sorted(column)


def test_no_payout_is_above_the_cap():
    assert casino.MINES_MAX_MULTIPLIER_HUNDREDTHS == 30_000
    assert all(
        casino.mines_multiplier_hundredths(mines, found) <= 30_000
        for mines in range(1, 25)
        for found in range(0, 25 - mines + 1)
    )


def test_the_house_keeps_about_three_percent_of_every_strategy_below_the_cap():
    from math import comb

    for mines in range(1, 25):
        for found in range(1, 25 - mines + 1):
            multiplier = casino.mines_multiplier_hundredths(mines, found)
            if multiplier >= casino.MINES_MAX_MULTIPLIER_HUNDREDTHS:
                continue
            returned = comb(25 - mines, found) / comb(25, found) * multiplier / 100
            assert 0.95 < returned <= 0.97 + 1e-9, (mines, found, returned)


def test_the_payout_is_the_bet_times_the_multiplier_rounded_down():
    assert casino.mines_payout(1000, 3, 3) == 1440
    assert casino.mines_payout(10, 1, 1) == 10  # 1.01x of 10 rounds down to the bet itself
    assert casino.mines_payout(333, 3, 3) == 479
    assert casino.mines_payout(100_000, 24, 1) == 2_425_000
    assert casino.mines_payout(500, 7, 0) == 500


def test_the_chance_that_the_next_tile_is_safe():
    assert casino.mines_chance_next_is_safe(5, 0) == 20 / 25
    assert casino.mines_chance_next_is_safe(5, 4) == 16 / 21
    assert casino.mines_chance_next_is_safe(24, 0) == 1 / 25
    assert casino.mines_chance_next_is_safe(24, 1) == 0.0  # the only safe tile is open, so none are left


def test_opening_safe_tiles_raises_the_cash_out_value():
    game = casino.Mines(1000, 3, Laid(0, 1, 2))
    assert game.multiplier_hundredths == 100 and game.payout == 0 and not game.finished
    assert game.reveal(10) == "safe"
    assert game.safe_found == 1 and game.multiplier_hundredths == 110
    assert game.next_multiplier_hundredths == 125
    assert game.reveal(11) == "safe" and game.reveal(12) == "safe"
    assert game.multiplier_hundredths == 144
    game.cash_out()
    assert game.state == "cashed" and game.finished and game.payout == 1440


def test_opening_a_mine_loses_everything():
    game = casino.Mines(1000, 3, Laid(0, 1, 2))
    game.reveal(10)
    assert game.reveal(1) == "mine"
    assert game.state == "boom" and game.hit == 1 and game.finished and game.payout == 0
    assert game.next_multiplier_hundredths is None


def test_a_tile_cannot_be_opened_twice_or_after_the_game_is_over():
    game = casino.Mines(100, 3, Laid(0, 1, 2))
    assert game.reveal(5) == "safe"
    assert game.reveal(5) == "already"
    assert game.safe_found == 1
    game.cash_out()
    assert game.reveal(6) == "over" and game.safe_found == 1
    for bad in (-1, 25):
        with pytest.raises(ValueError):
            casino.Mines(100, 3, Laid(0, 1, 2)).reveal(bad)


def test_cashing_out_before_opening_anything_returns_the_bet():
    game = casino.Mines(250, 5, random.Random(3))
    game.cash_out()
    assert game.state == "returned" and game.payout == 250


def test_a_game_can_only_be_cashed_out_once():
    game = casino.Mines(100, 3, Laid(0, 1, 2))
    game.reveal(5)
    game.cash_out()
    with pytest.raises(ValueError):
        game.cash_out()
    boom = casino.Mines(100, 3, Laid(0, 1, 2))
    boom.reveal(0)
    with pytest.raises(ValueError):
        boom.cash_out()


def test_finding_every_gem_clears_the_board_and_pays_out_by_itself():
    game = casino.Mines(1000, 24, Laid(*range(1, 25)))
    assert game.reveal(0) == "safe"
    assert game.state == "cleared" and game.finished and game.payout == 24_250
    assert game.next_multiplier_hundredths is None


def test_reaching_the_cap_pays_out_by_itself():
    game = casino.Mines(1000, 20, Laid(*range(5, 25)))
    outcomes = [game.reveal(tile) for tile in range(5)]
    assert outcomes[:3] == ["safe"] * 3
    assert game.state == "cleared"  # the 4th tile reached 300x, so the game ended there
    assert game.safe_found == 4 and game.payout == 1000 * 300
    assert outcomes[4] == "over"


def test_a_payout_never_goes_past_the_cap_even_on_a_big_bet():
    game = casino.Mines(casino.MAX_BET, 20, Laid(*range(5, 25)))
    for tile in range(4):
        game.reveal(tile)
    assert game.payout == casino.MAX_BET * 300


def test_a_game_in_progress_pays_nothing_yet():
    game = casino.Mines(100, 3, Laid(0, 1, 2))
    game.reveal(5)
    assert game.state == "playing" and game.payout == 0


def test_the_next_tile_shows_nothing_when_there_is_none():
    game = casino.Mines(100, 24, Laid(*range(1, 25)))
    assert game.next_multiplier_hundredths == 2425
    game.reveal(0)
    assert game.next_multiplier_hundredths is None


def test_playing_mines_for_real_loses_a_little_to_the_house():
    rng = random.Random(11)
    games, bet = 40_000, 100
    returned = 0
    for _ in range(games):
        game = casino.Mines(bet, 5, rng)
        for tile in range(25):  # open tiles 0, 1, 2 (whatever they are), then cash out
            if game.finished or game.safe_found >= 3:
                break
            game.reveal(tile)
        if not game.finished:
            game.cash_out()
        returned += game.payout
    expected = 0.9665 * games * bet
    assert abs(returned - expected) / expected < 0.03
