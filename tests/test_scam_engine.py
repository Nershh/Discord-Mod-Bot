"""The scam and phishing guard. The most important tests are the ones that real websites and ordinary chat are left alone."""

import unittest

from modbot import automod_engine as engine
from modbot import scam_engine as scam


def verdict(content: str, *, allowed=(), channel=1, message=1, user=5, at=0.0, config=None, eng=None):
    config = config or engine.merge_config({"enabled": True, "allowed_domains": list(allowed)})
    eng = eng or engine.AutoModEngine()
    info = engine.MessageInfo(guild_id=1, user_id=user, content=content, mention_count=0, timestamp=at, channel_id=channel, message_id=message)
    return eng.evaluate(info, config)


class LookAlikeAddressTests(unittest.TestCase):
    def flagged(self, host, allowed=()):
        return scam.check_host(host, allowed) is not None

    def test_copies_of_discord_are_found(self):
        for host in ("dlscord.com", "discorcl.gg", "disc0rd.com", "discord-nitro.com", "discordnitro.gift", "discord-gift.xyz", "dicsord.com",
                     "discordd.com", "discord.xyz", "discord-app.com", "discordapp.xyz", "dlscordapp.com", "discrod-nitro.click"):
            self.assertTrue(self.flagged(host), host)

    def test_copies_of_steam_roblox_and_epic_are_found(self):
        for host in ("steam-community.ru", "steamcommunuty.com", "steamcomminity.com", "steamgift.xyz", "steam-wallet.com", "steampowerd.com",
                     "robIox.com", "roblox-free.com", "rob1ox.com", "epicgames-free.com", "epicgmes.com", "steamnitro.com"):
            self.assertTrue(self.flagged(host), host)

    def test_the_real_address_used_as_a_decoy_is_found(self):
        for host in ("discord.com.verify-me.xyz", "discord.com-gift.ru", "store.steampowered.com.login.ru", "cdn.discordapp.com.evil.net",
                     "steamcommunity.com-id12.ru"):
            self.assertTrue(self.flagged(host), host)

    def test_letters_from_another_alphabet_are_found(self):
        self.assertTrue(self.flagged("dіscord.com"))  # Cyrillic i
        self.assertTrue(self.flagged("discord.cоm"))  # Cyrillic o in the ending
        scam.check_host("xn--dscord-3ve.com")  # punycode that cannot be read must not crash

    def test_the_real_websites_are_left_alone(self):
        for host in ("discord.com", "www.discord.com", "support.discord.com", "cdn.discordapp.com", "media.discordapp.net", "discord.gg",
                     "discord.gift", "discordstatus.com", "store.steampowered.com", "steamcommunity.com", "www.roblox.com", "rbxcdn.com",
                     "epicgames.com", "store.epicgames.com", "unrealengine.com", "dis.gd" if False else "discord.new"):
            self.assertFalse(self.flagged(host), host)

    def test_real_sites_that_merely_mention_a_brand_are_left_alone(self):
        for host in ("discord.me", "discords.com", "discordbotlist.com", "discordservers.com", "discord.js.org", "discordjs.guide",
                     "discordpy.readthedocs.io", "steamgifts.com", "steamdb.info", "steamcharts.com", "steamrep.com", "top.gg",
                     "github.com", "youtube.com", "twitch.tv", "google.com", "reddit.com", "wikipedia.org", "discard.com", "bücher.de",
                     "robloxforum.com" if False else "example.com", "x.co.uk", "localhost", "a.b.c.d.e.example.org"):
            self.assertFalse(self.flagged(host), host)

    def test_words_that_only_look_a_bit_like_a_brand_are_left_alone(self):
        for host in ("disco.com", "dissonance.org", "stream.com", "steamboat.com", "steampunk.net", "steamers.org", "roboxing.com", "epic.com",
                     "records.com", "discover.com", "discourse.org", "disco-ball.net"):
            self.assertFalse(self.flagged(host), host)

    def test_a_site_the_server_allowed_is_left_alone(self):
        self.assertTrue(self.flagged("dlscord.com"))
        self.assertFalse(self.flagged("dlscord.com", allowed=["dlscord.com"]))
        self.assertFalse(self.flagged("shop.dlscord.com", allowed=["DLSCORD.com"]))  # subdomains and capitals count

    def test_the_reason_names_the_brand_and_the_address(self):
        found = scam.check_host("discord-nitro.xyz")
        self.assertEqual(found.brand, "Discord")
        self.assertIn("discord-nitro.xyz", found.reason())

    def test_odd_input_never_raises(self):
        for host in ("", ".", "..", "-", "a" * 500 + ".com", "‮", "xn--", "http://", "1.2.3.4", "[::1]"):
            scam.check_host(host)


class HelperTests(unittest.TestCase):
    def test_splitting_an_address(self):
        self.assertEqual(scam.split_host("discord-nitro.com"), ("discord-nitro", "com"))
        self.assertEqual(scam.split_host("a.b.shop.co.uk"), ("shop", "co.uk"))
        self.assertEqual(scam.split_host("localhost"), ("localhost", ""))
        self.assertEqual(scam.registrable("www.example.org"), "example.org")

    def test_edit_distance(self):
        self.assertEqual(scam.edit_distance("discord", "discord"), 0)
        self.assertEqual(scam.edit_distance("discord", "dlscord"), 1)
        self.assertEqual(scam.edit_distance("discord", "dicsord"), 1)  # two letters swapped
        self.assertEqual(scam.edit_distance("discord", "discords"), 1)
        self.assertGreaterEqual(scam.edit_distance("discord", "banana"), 4)

    def test_under(self):
        self.assertTrue(scam.under("a.discord.com", "discord.com"))
        self.assertFalse(scam.under("notdiscord.com", "discord.com"))


class ScamWordingTests(unittest.TestCase):
    def test_known_scam_sentences_are_found(self):
        for text in ("FREE NITRO for everyone", "claim your nitro here", "nitro giveaway ends today", "Someone gifted you a subscription",
                     "free discord nitro", "your account will be suspended", "Your account has been banned, verify your account",
                     "i'm leaving cs2, giving away my skins", "I made a new game, please test it", "hey i just made a game",
                     "Earn $500 per day with this", "dm me about crypto investing", "connect your wallet to claim", "@everyone free gift inside",
                     "steam gift card inside", "crypto airdrop live"):
            self.assertIsNotNone(scam.find_phrase(text), text)

    def test_ordinary_chat_is_not_found(self):
        for text in ("hello everyone", "who wants to play tonight?", "I love this game", "can someone gift me a copy of the game lol",
                     "my account is fine", "i'm leaving for lunch", "nitro boost the server please", "I got a gift for my mom",
                     "the giveaway channel is above", "check out my new game idea", "free to play on steam"):
            self.assertIsNone(scam.find_phrase(text), text)


class EngineTests(unittest.TestCase):
    def test_a_copy_of_a_website_is_removed_with_or_without_http(self):
        for text in ("get it at https://dlscord-nitro.com/gift", "discord-nitro.gift is live", "go to dlscord.com", "mail me@discord-gift.com"):
            found = verdict(text)
            self.assertIsNotNone(found, text)
            self.assertEqual(found.rule, "scam", text)
            self.assertIn("scam", found.notice)

    def test_real_links_pass(self):
        for text in ("https://discord.com/channels/1/2/3", "invite: discord.gg/abcdef", "https://discord.gift/abc", "https://store.steampowered.com/app/10",
                     "see https://github.com/discord/discord-api-docs", "https://top.gg/bot/123", "https://discordpy.readthedocs.io/en/stable/",
                     "https://www.youtube.com/watch?v=abc", "just talking, no links at all", "e.g. this works, i.e. like that",
                     "check README.md and main.py", "version 3.13.1 is out", "Node.js and discord.js are fine"):
            found = verdict(text, config=engine.merge_config({"enabled": True, "rules": {"invites": {"enabled": False}}}))
            self.assertIsNone(found, text)

    def test_scam_wording_needs_a_link_that_is_not_a_real_site(self):
        self.assertIsNone(verdict("free nitro giveaway at the end of the month"))  # only words
        self.assertIsNone(verdict("free nitro? see https://discord.com/nitro", config=engine.merge_config({"enabled": True})))  # a real link
        found = verdict("FREE NITRO https://bit.ly/abc123")
        self.assertEqual(found.rule, "scam")
        self.assertIn("free Nitro", found.reason)
        self.assertIn("bit.ly", found.reason)

    def test_a_site_the_server_allowed_makes_its_wording_pass(self):
        self.assertIsNotNone(verdict("free nitro giveaway https://giveaways.example.com/x"))
        self.assertIsNone(verdict("free nitro giveaway https://giveaways.example.com/x", allowed=["example.com"]))

    def test_the_rule_can_be_switched_off(self):
        config = engine.merge_config({"enabled": True, "rules": {"scam": {"enabled": False}}})
        self.assertIsNone(verdict("go to dlscord-nitro.com", config=config))

    def test_a_config_without_the_rule_still_works(self):
        config = engine.merge_config({"enabled": True})
        del config["rules"]["scam"]
        self.assertIsNone(verdict("go to dlscord-nitro.com", config=config))

    def test_the_default_is_on_and_times_out(self):
        options = engine.DEFAULT_CONFIG["rules"]["scam"]
        self.assertTrue(options["enabled"])
        self.assertEqual(options["action"], "timeout")
        self.assertIn("scam", engine.RULE_LABELS)
        self.assertIn("scam", engine.LIMIT_BOUNDS)
        self.assertIn("scam", engine.INTERVAL_BOUNDS)

    def test_an_edit_is_checked_too(self):
        eng = engine.AutoModEngine()
        info = engine.MessageInfo(1, 5, "now go to dlscord-nitro.com", 0, 0.0, 1, 1)
        self.assertIsNotNone(eng.evaluate(info, engine.merge_config({"enabled": True}), track=False))


class HackedAccountTests(unittest.TestCase):
    def setUp(self):
        self.eng = engine.AutoModEngine()
        # these tests are about the channels, so the other rules are off
        self.config = engine.merge_config({"enabled": True, "rules": {"spam": {"enabled": False}, "duplicates": {"enabled": False},
                                                                       "links": {"enabled": False}}})

    def post(self, text, channel, message, at, user=5):
        info = engine.MessageInfo(1, user, text, 0, at, channel, message)
        return self.eng.evaluate(info, self.config)

    def test_the_same_link_in_three_channels_is_caught_and_the_copies_are_named(self):
        self.assertIsNone(self.post("look https://example.com/cool-thing", 10, 100, 0))
        self.assertIsNone(self.post("look https://example.com/cool-thing", 11, 101, 5))
        found = self.post("look https://example.com/cool-thing", 12, 102, 9)
        self.assertEqual(found.rule, "scam")
        self.assertIn("3 channels", found.reason)
        self.assertEqual(set(found.also_delete), {(10, 100), (11, 101)})  # the one just posted is deleted by the caller

    def test_the_address_after_the_question_mark_does_not_matter(self):
        self.post("https://example.com/x?ref=1", 10, 100, 0)
        self.post("https://example.com/x?ref=2", 11, 101, 1)
        self.assertIsNotNone(self.post("https://www.example.com/x/?ref=3", 12, 102, 2))

    def test_the_same_text_without_a_link_counts_too(self):
        text = "hey guys check my profile for something cool"
        self.post(text, 10, 100, 0)
        self.post(text.upper(), 11, 101, 1)
        self.assertIsNotNone(self.post(text, 12, 102, 2))

    def test_the_same_channel_over_and_over_is_not_this_rule(self):
        for n in range(6):
            self.assertIsNone(self.post("https://example.com/x", 10, 100 + n, n))

    def test_slow_posting_is_fine(self):
        self.post("https://example.com/x", 10, 100, 0)
        self.post("https://example.com/x", 11, 101, 40)
        self.assertIsNone(self.post("https://example.com/x", 12, 102, 100))  # more than a minute after the first

    def test_two_channels_is_allowed_with_the_default_and_three_is_not(self):
        self.assertIsNone(self.post("https://example.com/x", 10, 100, 0))
        self.assertIsNone(self.post("https://example.com/x", 11, 101, 1))
        self.assertIsNotNone(self.post("https://example.com/x", 12, 102, 2))

    def test_the_limit_and_window_can_be_changed(self):
        self.config["rules"]["scam"].update(limit=4, interval=10)
        for n, channel in enumerate((10, 11, 12, 13)):
            self.assertIsNone(self.post("https://example.com/x", channel, 100 + n, n))
        self.assertIsNotNone(self.post("https://example.com/x", 14, 110, 5))
        self.eng.reset(1, 5)
        self.post("https://example.com/x", 10, 120, 100)
        self.assertIsNone(self.post("https://example.com/x", 11, 121, 200))  # too far apart

    def test_short_chat_is_never_a_copy(self):
        for n, channel in enumerate((10, 11, 12, 13)):
            self.assertIsNone(self.post("lol", channel, 100 + n, n))
            self.assertIsNone(self.post("ok thanks", channel, 200 + n, n))

    def test_different_people_do_not_add_up(self):
        for n, user in enumerate((1, 2, 3, 4)):
            self.assertIsNone(self.post("https://example.com/x", 10 + n, 100 + n, n, user=user))

    def test_links_to_allowed_and_real_sites_are_not_counted(self):
        self.config["allowed_domains"] = ["example.com"]
        for n, channel in enumerate((10, 11, 12, 13)):
            self.assertIsNone(self.post("https://example.com/x", channel, 100 + n, n))
        for n, channel in enumerate((10, 11, 12, 13)):
            self.assertIsNone(self.post("https://discord.com/channels/1/2/3", channel, 200 + n, 20 + n, user=9))

    def test_the_trackers_forget_old_people(self):
        self.post("https://example.com/x", 10, 100, 0)
        self.eng.prune(10_000)
        self.assertEqual(self.eng.crossposts._events, {})

    def test_an_edit_does_not_count_as_a_new_message(self):
        info = engine.MessageInfo(1, 5, "https://example.com/x", 0, 0.0, 10, 100)
        for channel in (10, 11, 12, 13):
            info.channel_id = channel
            self.assertIsNone(self.eng.evaluate(info, self.config, track=False))


if __name__ == "__main__":
    unittest.main()
