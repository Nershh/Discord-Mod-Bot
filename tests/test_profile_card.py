import importlib.util
import io
import struct
import sys
import unittest
from unittest import mock

from modbot import profile_card as card

HAS_PILLOW = importlib.util.find_spec("PIL") is not None
needs_pillow = unittest.skipUnless(HAS_PILLOW, "Pillow is not installed")


def data(**changes):
    base = dict(name="Sam", level=12, xp_into=340, xp_needed=1200, fraction=0.5, rank=3, coins=123_456, messages=2345, streak=8,
                badges=["Chatterbox", "Rookie"], badge_total=33, bio="hello there", accent=(200, 40, 40))
    base.update(changes)
    return card.CardData(**base)


def decode(png):
    from PIL import Image

    return Image.open(io.BytesIO(png)).convert("RGB")


class PrintableTests(unittest.TestCase):
    def test_plain_text_is_kept(self):
        self.assertEqual(card.printable("Sam the Great"), "Sam the Great")

    def test_accents_are_kept(self):
        self.assertEqual(card.printable("José Müller"), "José Müller")

    def test_emoji_and_other_alphabets_are_dropped(self):
        self.assertEqual(card.printable("Sam ✨ 日本 the 😀 Great"), "Sam the Great")

    def test_nothing_left_means_the_fallback(self):
        self.assertEqual(card.printable("😀😀"), "Member")
        self.assertEqual(card.printable("日本語", "Badge"), "Badge")
        self.assertEqual(card.printable("", ""), "")

    def test_line_breaks_and_tabs_become_spaces(self):
        self.assertEqual(card.printable("a\nb\tc"), "a b c")

    def test_typographic_quotes_and_dashes_survive(self):
        self.assertEqual(card.printable("it’s – “fine”…"), "it’s – “fine”…")


class ColourTests(unittest.TestCase):
    def test_a_colour_number_round_trips(self):
        for value in (0x000000, 0xFFFFFF, 0x5865F2, 0x123456):
            self.assertEqual(card.int_color(card.accent_from(value)), value)

    def test_the_parts_are_in_order(self):
        self.assertEqual(card.accent_from(0x102030), (0x10, 0x20, 0x30))


class WithoutPillowTests(unittest.TestCase):
    def test_a_missing_library_is_reported_not_crashed_on(self):
        with mock.patch.dict(sys.modules, {"PIL": None}):
            with self.assertRaises(card.CardUnavailable):
                card.render(data())

    def test_an_old_library_that_cannot_resize_its_font_is_reported(self):
        if not HAS_PILLOW:
            self.skipTest("Pillow is not installed")
        from PIL import ImageFont

        with mock.patch.object(ImageFont, "load_default", side_effect=TypeError("no size")):
            with self.assertRaises(card.CardUnavailable):
                card.render(data())


@needs_pillow
class RenderTests(unittest.TestCase):
    def test_it_is_a_png_of_the_right_size(self):
        png = card.render(data())
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", png[16:24])
        self.assertEqual((width, height), (card.WIDTH, card.HEIGHT))
        self.assertLess(len(png), 500_000)

    def bar_pixel(self, image, fraction_along):
        left, right = 225, card.WIDTH - 50
        return image.getpixel((int(left + (right - left) * fraction_along), 149))

    def test_the_xp_bar_is_filled_as_far_as_the_fraction(self):
        image = decode(card.render(data(fraction=0.5)))
        self.assertEqual(self.bar_pixel(image, 0.25), (200, 40, 40))
        self.assertEqual(self.bar_pixel(image, 0.75), card.TRACK)

    def test_an_empty_bar_has_no_fill(self):
        image = decode(card.render(data(fraction=0.0)))
        self.assertEqual(self.bar_pixel(image, 0.5), card.TRACK)
        self.assertEqual(self.bar_pixel(image, 0.05), card.TRACK)

    def test_a_full_bar_is_full(self):
        image = decode(card.render(data(fraction=1.0, xp_needed=0)))
        self.assertEqual(self.bar_pixel(image, 0.05), (200, 40, 40))
        self.assertEqual(self.bar_pixel(image, 0.95), (200, 40, 40))

    def test_silly_fractions_are_kept_inside_the_bar(self):
        low = decode(card.render(data(fraction=-3)))
        high = decode(card.render(data(fraction=7)))
        self.assertEqual(self.bar_pixel(low, 0.5), card.TRACK)
        self.assertEqual(self.bar_pixel(high, 0.95), (200, 40, 40))
        self.assertEqual(high.getpixel((card.WIDTH - 30, 149)), card.PANEL)  # ...and it does not spill out of the bar

    def test_the_accent_colour_is_used(self):
        blue = decode(card.render(data(fraction=0.5, accent=(10, 20, 250))))
        self.assertEqual(self.bar_pixel(blue, 0.25), (10, 20, 250))

    def test_the_avatar_is_drawn_in_its_circle(self):
        from PIL import Image

        picture = io.BytesIO()
        Image.new("RGB", (64, 64), (12, 200, 33)).save(picture, "PNG")
        image = decode(card.render(data(), picture.getvalue()))
        self.assertEqual(image.getpixel((125, 115)), (12, 200, 33))
        self.assertEqual(image.getpixel((60, 50)), card.PANEL)  # a corner of the square is cut off by the circle

    def test_without_an_avatar_or_with_a_broken_one_the_circle_is_empty_but_the_card_is_fine(self):
        for avatar in (None, b"", b"this is not a picture"):
            image = decode(card.render(data(), avatar))
            self.assertEqual(image.getpixel((125, 115)), card.TRACK)

    def test_awkward_names_and_texts_do_not_break_it(self):
        for changes in (
            dict(name="x" * 300),
            dict(name="😀😀😀"),
            dict(name=""),
            dict(bio="y" * 500),
            dict(bio="日本語 😀"),
            dict(badges=[], badge_total=0),
            dict(badges=[f"Badge number {n}" for n in range(33)], badge_total=33),
            dict(coins=10**15, messages=10**12, streak=10**6),
            dict(rank=None, xp_needed=0, fraction=1.0),
            dict(level=100, xp_needed=0),
        ):
            png = card.render(data(**changes))
            self.assertEqual(png[:4], b"\x89PNG", changes)

    def test_a_long_name_stays_inside_the_card(self):
        image = decode(card.render(data(name="W" * 300)))
        for x in range(card.WIDTH - 40, card.WIDTH - 20):  # the panel's right edge has nothing drawn over it at name height
            self.assertEqual(image.getpixel((x, 60)), card.PANEL)

    def test_the_badge_names_appear_as_pills(self):
        with_badges = decode(card.render(data(badges=["Chatterbox", "Rookie", "Saver"])))
        without = decode(card.render(data(badges=[])))
        self.assertEqual(with_badges.getpixel((64, 346)), (200, 40, 40))
        self.assertNotEqual(without.getpixel((64, 346)), (200, 40, 40))

    def test_only_the_first_pills_are_drawn(self):
        long_names = ["Hard Worker"] * (card.MAX_BADGE_PILLS + 5)
        image = decode(card.render(data(badges=long_names, badge_total=40, bio="")))
        self.assertEqual(image.getpixel((64, 346)), (200, 40, 40))  # the first row
        self.assertEqual(image.getpixel((64, 380)), (200, 40, 40))  # the second row
        self.assertEqual(image.getpixel((64, 414)), card.PANEL)  # there is no third row: the rest are only counted

    def gray_pixels(self, image, box):
        left, top, right, bottom = box
        return sum(1 for x in range(left, right) for y in range(top, bottom) if image.getpixel((x, y)) not in (card.PANEL, (200, 40, 40)))

    def test_the_rest_are_counted_in_a_note(self):
        names = ["Aa"] * (card.MAX_BADGE_PILLS + 1)
        with_note = decode(card.render(data(badges=names, badge_total=40, bio="")))
        without = decode(card.render(data(badges=names[:-1], badge_total=40, bio="")))
        box = (505, 336, 600, 356)  # just after the eighth pill
        self.assertGreater(self.gray_pixels(with_note, box), 20)
        self.assertEqual(self.gray_pixels(without, box), 0)


if __name__ == "__main__":
    unittest.main()
