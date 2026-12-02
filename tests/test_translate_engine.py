import unittest

from modbot import translate_engine as t
from modbot.translate_engine import MessageRef, TranslateError


class Languages(unittest.TestCase):
    def test_every_code_in_the_table_resolves_to_itself(self):
        for code in t.LANGUAGES:
            self.assertEqual(t.resolve_language(code), code)

    def test_names_in_english_and_in_the_language_itself(self):
        self.assertEqual(t.resolve_language("French"), "fr")
        self.assertEqual(t.resolve_language("français"), "fr")
        self.assertEqual(t.resolve_language("Espanol"), "es")  # no accent typed
        self.assertEqual(t.resolve_language("ESPAÑOL"), "es")
        self.assertEqual(t.resolve_language("日本語"), "ja")
        self.assertEqual(t.resolve_language("  german "), "de")

    def test_other_ways_people_write_a_language(self):
        self.assertEqual(t.resolve_language("Chinese"), "zh-CN")
        self.assertEqual(t.resolve_language("zh-tw"), "zh-TW")
        self.assertEqual(t.resolve_language("Tagalog"), "tl")
        self.assertEqual(t.resolve_language("pt-BR"), "pt")
        self.assertEqual(t.resolve_language("Farsi"), "fa")

    def test_unknown_or_empty_is_none(self):
        for typed in ("", "   ", None, "Klingon", "xx", "frenchh"):
            self.assertIsNone(t.resolve_language(typed), typed)

    def test_every_alias_points_at_a_language_we_have(self):
        for alias, code in t.ALIASES.items():
            self.assertIn(code, t.LANGUAGES, alias)

    def test_discord_language_settings(self):
        self.assertEqual(t.from_locale("fr"), "fr")
        self.assertEqual(t.from_locale("pt-BR"), "pt")
        self.assertEqual(t.from_locale("zh-TW"), "zh-TW")
        self.assertEqual(t.from_locale("es-ES"), "es")
        self.assertEqual(t.from_locale("en-US"), "en")

    def test_a_locale_object_works_like_its_text(self):
        class Locale:
            value = "ja"

        self.assertEqual(t.from_locale(Locale()), "ja")

    def test_an_unknown_discord_language_falls_back_to_english(self):
        self.assertEqual(t.from_locale("xx-YY"), "en")
        self.assertEqual(t.from_locale(None), "en")
        self.assertEqual(t.from_locale(""), "en")
        self.assertEqual(t.from_locale("de-AT"), "de")  # a regional variant of one we know

    def test_every_discord_language_maps_to_a_language_we_have(self):
        for locale, code in t.LOCALES.items():
            self.assertIn(code, t.LANGUAGES, locale)

    def test_names_show_both_spellings_only_when_they_differ(self):
        self.assertEqual(t.language_name("en"), "English")
        self.assertEqual(t.language_name("fr"), "French (Français)")
        self.assertEqual(t.language_name("qq"), "qq")


class Suggestions(unittest.TestCase):
    def test_nothing_typed_lists_languages_up_to_the_limit(self):
        self.assertEqual(len(t.suggest("", 25)), 25)
        self.assertEqual(len(t.suggest(None, 5)), 5)

    def test_starting_with_comes_before_containing(self):
        codes = [code for _, code in t.suggest("ar")]
        self.assertEqual(codes[0], "ar")  # Arabic starts with "ar"
        self.assertIn("hy", codes)  # Armenian starts with it too
        self.assertIn("hu", codes)  # Hungarian only contains it ...
        self.assertLess(codes.index("hy"), codes.index("hu"))  # ... so it comes after the ones that start with it

    def test_accents_do_not_matter(self):
        self.assertEqual(t.suggest("espa")[0][1], "es")

    def test_no_match_is_empty(self):
        self.assertEqual(t.suggest("zzzz"), [])

    def test_labels_fit_in_discords_100_characters(self):
        for label, _ in t.suggest("", 100):
            self.assertLessEqual(len(label), 100)


class Splitting(unittest.TestCase):
    def test_short_text_is_one_piece(self):
        self.assertEqual(t.split_text("  hello  "), ["hello"])

    def test_nothing_is_lost_and_nothing_is_too_long(self):
        text = ("Hello there. " * 100) + "\n" + ("x" * 900) + " end"
        pieces = t.split_text(text, 300)
        self.assertEqual("".join(pieces), text.strip())
        self.assertTrue(all(len(piece) <= 300 for piece in pieces))
        self.assertGreater(len(pieces), 3)

    def test_it_cuts_at_a_line_before_a_sentence_before_a_space(self):
        lines = "\n".join(["a" * 90] * 6)
        pieces = t.split_text(lines, 200)
        self.assertTrue(all(piece.strip().count("\n") <= 1 for piece in pieces))
        self.assertTrue(all(piece.strip().startswith("a") and piece.strip().endswith("a") for piece in pieces))
        sentences = "One two three. " * 20
        for piece in t.split_text(sentences, 100)[:-1]:
            self.assertTrue(piece.rstrip().endswith("."), piece)

    def test_a_word_longer_than_the_limit_is_cut_hard(self):
        pieces = t.split_text("y" * 1000, 300)
        self.assertEqual([len(p) for p in pieces], [300, 300, 300, 100])

    def test_the_byte_limit_is_kept_for_wide_characters(self):
        text = "日本語のテキスト。" * 200
        pieces = t.split_text(text, 700, max_bytes=450)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(len(p.encode("utf-8")) <= 450 for p in pieces))

    def test_empty_and_blank_give_nothing(self):
        self.assertEqual(t.split_text(""), [])
        self.assertEqual(t.split_text("   \n  "), [])

    def test_a_long_run_of_spaces_cannot_loop_forever(self):
        pieces = t.split_text("a" + " " * 5000 + "b", 300)
        self.assertEqual(pieces[0][0], "a")
        self.assertEqual(pieces[-1][-1], "b")


class WhatIsWorthTranslating(unittest.TestCase):
    def test_words_are(self):
        for text in ("hola", "Bonjour le monde", "こんにちは", "привет :)"):
            self.assertTrue(t.is_translatable(text), text)

    def test_links_mentions_emoji_and_numbers_are_not(self):
        for text in (None, "", "   ", "https://example.com/abc", "<@123456789012345678>", "<#123456789012345678>",
                     "<:wave:123456789012345678>", "<a:dance:123456789012345678>", "<t:1700000000:R>", "123 456", "😀😀",
                     "https://a.b/c <@123456789012345678> 😀"):
            self.assertFalse(t.is_translatable(text), text)

    def test_words_next_to_a_link_still_count(self):
        self.assertTrue(t.is_translatable("mira esto https://example.com"))


class GoogleAnswers(unittest.TestCase):
    def test_pieces_are_put_back_together_and_the_language_found(self):
        got = t.parse_gtx([[["Hello ", "Hola ", None, None, 1], ["world", "mundo", None, None, 1]], None, "es"])
        self.assertEqual((got.text, got.detected), ("Hello world", "es"))

    def test_a_regional_language_code_is_shortened(self):
        got = t.parse_gtx([[["Hi", "Ciao"]], None, "it-IT"])
        self.assertEqual(got.detected, "it")

    def test_chinese_keeps_its_variant(self):
        self.assertEqual(t.parse_gtx([[["Hi", "你好"]], None, "zh-CN"]).detected, "zh-CN")

    def test_an_unknown_language_is_just_unknown(self):
        self.assertIsNone(t.parse_gtx([[["Hi", "x"]], None, "und"]).detected)
        self.assertIsNone(t.parse_gtx([[["Hi", "x"]], None, "xx"]).detected)
        self.assertIsNone(t.parse_gtx([[["Hi", "x"]]]).detected)

    def test_garbage_is_an_error_not_a_crash(self):
        for payload in (None, [], {}, "text", 5, [None], [[]], [[[None]]], [[["", "x"]]], [[["  ", "x"]]]):
            with self.assertRaises(TranslateError, msg=repr(payload)):
                t.parse_gtx(payload)


class MyMemoryAnswers(unittest.TestCase):
    def ok(self, text="Hola", **extra):
        return {"responseData": {"translatedText": text}, "responseStatus": 200, "matches": [], **extra}

    def test_the_translation_is_read(self):
        self.assertEqual(t.parse_mymemory(self.ok("Hola")).text, "Hola")

    def test_html_escapes_are_undone(self):
        self.assertEqual(t.parse_mymemory(self.ok("It&#39;s &quot;fine&quot; &amp; good")).text, 'It\'s "fine" & good')

    def test_the_language_comes_from_the_first_match(self):
        got = t.parse_mymemory(self.ok(matches=[{"source": "it-IT", "target": "en-GB"}]))
        self.assertEqual(got.detected, "it")

    def test_the_status_is_a_string_sometimes(self):
        self.assertEqual(t.parse_mymemory(self.ok() | {"responseStatus": "200"}).text, "Hola")

    def test_failures_are_errors(self):
        bad = [
            None, [], "x", {}, {"responseData": None},
            {"responseData": {"translatedText": "x"}, "responseStatus": 403},
            {"responseData": {"translatedText": "x"}, "responseStatus": "abc"},
            {"responseData": {"translatedText": ""}, "responseStatus": 200},
            {"responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"}, "responseStatus": 200},
            {"responseData": {"translatedText": "PLEASE SELECT TWO DISTINCT LANGUAGES"}, "responseStatus": 200},
        ]
        for payload in bad:
            with self.assertRaises(TranslateError, msg=repr(payload)):
                t.parse_mymemory(payload)


class MessageLinks(unittest.TestCase):
    def test_a_normal_link(self):
        self.assertEqual(
            t.parse_message_ref("https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333"),
            MessageRef(111111111111111111, 222222222222222222, 333333333333333333),
        )

    def test_other_forms_of_the_same_link(self):
        want = MessageRef(111111111111111111, 222222222222222222, 333333333333333333)
        for link in (
            "<https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333>",
            "https://ptb.discord.com/channels/111111111111111111/222222222222222222/333333333333333333",
            "https://canary.discord.com/channels/111111111111111111/222222222222222222/333333333333333333/",
            "https://discordapp.com/channels/111111111111111111/222222222222222222/333333333333333333",
            "  http://discord.com/channels/111111111111111111/222222222222222222/333333333333333333  ",
        ):
            self.assertEqual(t.parse_message_ref(link), want, link)

    def test_a_private_message_link_is_marked_as_not_a_server(self):
        ref = t.parse_message_ref("https://discord.com/channels/@me/222222222222222222/333333333333333333")
        self.assertEqual(ref, MessageRef(0, 222222222222222222, 333333333333333333))

    def test_short_numbers_in_a_link_are_fine_but_a_short_bare_number_is_not(self):
        self.assertEqual(t.parse_message_ref("https://discord.com/channels/1/2/3"), MessageRef(1, 2, 3))
        self.assertIsNone(t.parse_message_ref("123"))

    def test_a_bare_message_id(self):
        self.assertEqual(t.parse_message_ref("333333333333333333"), MessageRef(None, None, 333333333333333333))

    def test_things_that_are_not_message_links(self):
        for text in (None, "", "hello", "12345", "https://example.com/channels/1/2/3",
                     "https://discord.com/channels/111111111111111111/222222222222222222",
                     "https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333/extra",
                     "https://discord.com.evil.example/channels/111111111111111111/222222222222222222/333333333333333333",
                     "see https://discord.com/channels/111111111111111111/222222222222222222/333333333333333333"):
            self.assertIsNone(t.parse_message_ref(text), text)


if __name__ == "__main__":
    unittest.main()
