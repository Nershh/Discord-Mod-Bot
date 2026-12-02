import unittest

from modbot import market_engine as engine


class PriceTests(unittest.TestCase):
    def test_ways_of_typing_a_price(self):
        for text, value in (("250", 250), ("1,000", 1000), ("1.5k", 1500), ("2m", 2_000_000), (" 3 K ", 3000), ("1_000", 1000), ("1b", 1_000_000_000), ("0.5k", 500)):
            self.assertEqual(engine.parse_price(text), value, text)

    def test_things_that_are_not_prices(self):
        for text in ("", "   ", "all", "half", "50%", "-5", "abc", "1.2.3", "5 coins", "1e5", None, "9" * 30):
            with self.assertRaises(engine.PriceError, msg=text):
                engine.parse_price(text)

    def test_zero_and_too_much(self):
        with self.assertRaises(engine.PriceError) as caught:
            engine.parse_price("0")
        self.assertIn("at least 1", str(caught.exception))
        with self.assertRaises(engine.PriceError):
            engine.parse_price("0.0001k")  # rounds to 0
        with self.assertRaises(engine.PriceError) as caught:
            engine.parse_price("2b")
        self.assertIn("1,000,000,000", str(caught.exception))
        self.assertEqual(engine.parse_price("1b"), engine.MAX_PRICE)

    def test_the_message_names_what_was_asked_for(self):
        with self.assertRaises(engine.PriceError) as caught:
            engine.parse_price("x", what="starting price")
        self.assertIn("starting price", str(caught.exception))


class FeeTests(unittest.TestCase):
    def test_five_percent_rounded_down(self):
        self.assertEqual(engine.fee(1000), 50)
        self.assertEqual(engine.seller_gets(1000), 950)
        self.assertEqual(engine.fee(19), 0)
        self.assertEqual(engine.fee(20), 1)
        self.assertEqual(engine.seller_gets(1), 1)

    def test_the_two_halves_always_add_up(self):
        for price in (1, 7, 19, 20, 99, 12345, 10**9):
            self.assertEqual(engine.fee(price) + engine.seller_gets(price), price)

    def test_price_each_is_rounded_up(self):
        self.assertEqual(engine.each(100, 3), 34)
        self.assertEqual(engine.each(100, 4), 25)
        self.assertEqual(engine.each(5, 1), 5)
        self.assertEqual(engine.each(5, 0), 5)


class BidTests(unittest.TestCase):
    def test_the_first_bid_can_be_the_starting_price(self):
        self.assertEqual(engine.min_next_bid(100, 0), 100)

    def test_later_bids_must_beat_the_top_by_five_percent_or_one_coin(self):
        self.assertEqual(engine.min_next_bid(100, 100), 105)
        self.assertEqual(engine.min_next_bid(100, 1000), 1050)
        self.assertEqual(engine.min_next_bid(1, 1), 2)  # never less than one more coin
        self.assertEqual(engine.min_next_bid(5, 5), 6)

    def test_a_late_bid_extends_the_end_but_an_early_one_does_not(self):
        end = 10_000
        self.assertEqual(engine.extended_end(end, end - 3600), end)
        self.assertEqual(engine.extended_end(end, end - engine.SNIPE_SECONDS - 1), end)
        self.assertEqual(engine.extended_end(end, end - 30), end - 30 + engine.SNIPE_SECONDS)
        self.assertEqual(engine.extended_end(end, end - engine.SNIPE_SECONDS), end)  # exactly two minutes left: already two minutes

    def test_an_extension_never_shortens_an_auction(self):
        for left in range(0, engine.SNIPE_SECONDS + 1, 10):
            self.assertGreaterEqual(engine.extended_end(10_000, 10_000 - left), 10_000)


class NumberTests(unittest.TestCase):
    def test_ways_of_typing_a_number(self):
        for text in ("12", "#12", " Listing 12 ", "no. 12"):
            self.assertEqual(engine.clean_number(text), 12, text)

    def test_not_numbers(self):
        for text in ("", "abc", None, "1" * 12):
            self.assertIsNone(engine.clean_number(text))


class LimitsTests(unittest.TestCase):
    def test_sensible_limits(self):
        self.assertGreater(engine.MAX_LISTINGS, 0)
        self.assertGreater(engine.MAX_AUCTIONS, 0)
        self.assertLess(engine.AUCTION_MIN_HOURS, engine.AUCTION_DEFAULT_HOURS)
        self.assertLessEqual(engine.AUCTION_DEFAULT_HOURS, engine.AUCTION_MAX_HOURS)
        self.assertEqual(engine.LISTING_SECONDS, 7 * 86400)


if __name__ == "__main__":
    unittest.main()
