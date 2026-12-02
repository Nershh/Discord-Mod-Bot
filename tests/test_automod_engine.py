import copy

from modbot.automod_engine import (
    DEFAULT_CONFIG,
    AutoModEngine,
    DuplicateTracker,
    MessageInfo,
    SlidingWindow,
    caps_percent,
    count_emojis,
    domain_allowed,
    extract_domains,
    find_banned_word,
    find_invites,
    max_combining_run,
    merge_config,
)

G, U = 1, 100


def config(**overrides):
    """A fresh default config with the given top-level / per-rule overrides applied."""
    cfg = merge_config(None)
    for key, value in overrides.items():
        if key in cfg["rules"]:
            cfg["rules"][key].update(value)
        else:
            cfg[key] = value
    return cfg


def only(rule, **options):
    """A config where every rule is off except `rule`."""
    cfg = merge_config(None)
    for name in cfg["rules"]:
        cfg["rules"][name]["enabled"] = False
    cfg["rules"][rule].update({"enabled": True, **options})
    return cfg


def msg(content="hello", mentions=0, at=0.0, user=U):
    return MessageInfo(guild_id=G, user_id=user, content=content, mention_count=mentions, timestamp=at)


# --------------------------------------------------------------------------- config merging


def test_merge_config_defaults_and_partial_overrides():
    cfg = merge_config({"timeout_minutes": 30, "rules": {"caps": {"enabled": True, "limit": 50}}})
    assert cfg["timeout_minutes"] == 30
    assert cfg["rules"]["caps"]["enabled"] is True
    assert cfg["rules"]["caps"]["limit"] == 50
    assert cfg["rules"]["caps"]["min_length"] == DEFAULT_CONFIG["rules"]["caps"]["min_length"]  # untouched option kept
    assert cfg["rules"]["invites"] == DEFAULT_CONFIG["rules"]["invites"]


def test_merge_config_ignores_unknown_keys_and_rules():
    cfg = merge_config({"bogus": 1, "rules": {"not_a_rule": {"enabled": True}}})
    assert "bogus" not in cfg
    assert "not_a_rule" not in cfg["rules"]


def test_merge_config_never_mutates_the_defaults():
    before = copy.deepcopy(DEFAULT_CONFIG)
    cfg = merge_config(None)
    cfg["banned_words"].append("x")
    cfg["rules"]["spam"]["limit"] = 99
    merge_config({"rules": {"spam": {"limit": 7}}})
    assert DEFAULT_CONFIG == before


# --------------------------------------------------------------------------- invites & links


def test_find_invites_matches_common_invite_forms():
    for text in (
        "join discord.gg/abcDEF",
        "https://discord.com/invite/abc-123",
        "http://discordapp.com/invite/xyz",
        "come to dsc.gg/cool",
        "DISCORD.GG/Loud",
    ):
        assert find_invites(text), text


def test_find_invites_ignores_normal_chat():
    for text in ("discord is fun", "I use discord every day", "see discord.com/developers for docs"):
        assert not find_invites(text), text


def test_extract_domains_handles_schemes_www_case_and_punctuation():
    assert extract_domains("see https://www.Example.com/path?q=1, and also foo.org.") == ["example.com", "foo.org"]
    assert extract_domains("no links in this sentence at all") == []
    assert extract_domains("check example.com!") == ["example.com"]


def test_domain_allowed_covers_subdomains_but_not_lookalikes():
    allowed = ["youtube.com"]
    assert domain_allowed("youtube.com", allowed)
    assert domain_allowed("music.youtube.com", allowed)
    assert not domain_allowed("evilyoutube.com", allowed)
    assert not domain_allowed("youtube.com.evil.io", allowed)


# --------------------------------------------------------------------------- word filter


def test_banned_words_match_whole_words_by_default():
    assert find_banned_word("that was bad!", ["bad"]) == "bad"
    assert find_banned_word("badminton is fun", ["bad"]) is None


def test_banned_words_wildcards():
    assert find_banned_word("badminton", ["*bad*"]) == "*bad*"  # anywhere inside
    assert find_banned_word("badminton", ["bad*"]) == "bad*"  # prefix
    assert find_banned_word("a sad day", ["bad*"]) is None
    assert find_banned_word("so bad", ["*bad"]) == "*bad"  # suffix


def test_banned_words_see_through_common_evasions():
    assert find_banned_word("you are b4d", ["bad"])  # leetspeak
    assert find_banned_word("you are ｂａｄ", ["bad"])  # full-width letters
    assert find_banned_word("you are b\u200bad", ["bad"])  # zero-width space inside the word
    assert find_banned_word("you are BAD", ["bad"])  # case


def test_banned_words_phrases_and_empty_list():
    assert find_banned_word("this is a very bad word indeed", ["bad word"])
    assert find_banned_word("anything", []) is None


# --------------------------------------------------------------------------- measurements


def test_caps_percent_respects_minimum_length():
    assert caps_percent("HELLO", min_length=12) == 0.0  # too short to judge
    assert caps_percent("HELLO WORLD OK", min_length=12) == 100.0
    # 18 letters, 6 of them capitals (H + WORLD)
    assert caps_percent("Hello WORLD ok bye now", min_length=12) == 100.0 * 6 / 18
    assert caps_percent("1234 !!!! ....", min_length=1) == 0.0  # no letters at all


def test_count_emojis_counts_custom_and_unicode():
    assert count_emojis("<:pog:123456> <a:dance:98765> 😀😀🎉") == 5
    assert count_emojis("plain text") == 0


def test_zalgo_detection_ignores_normal_text_and_emoji():
    zalgo = "h" + "̀́̂̃̄̅" + "i"
    assert max_combining_run(zalgo) == 6
    assert max_combining_run("café résumé naïve") == 0
    assert max_combining_run("café") == 1  # one accent is normal
    assert max_combining_run("I ❤️ you") == 0  # variation selector on an emoji


# --------------------------------------------------------------------------- trackers


def test_sliding_window_counts_only_recent_events():
    window = SlidingWindow()
    key = (G, U)
    assert [window.hit(key, t, interval=5) for t in (0, 1, 2)] == [1, 2, 3]
    assert window.hit(key, 6.5, interval=5) == 2  # events at 0 and 1 aged out; 2 and 6.5 remain
    assert window.hit((G, 999), 6.5, interval=5) == 1  # other users are independent


def test_sliding_window_reset_and_prune():
    window = SlidingWindow()
    window.hit((G, 1), 0, 5)
    window.hit((G, 2), 100, 5)
    window.prune(now=200, max_age=50)
    assert window.hit((G, 1), 200, 5) == 1 and window.hit((G, 2), 200, 5) == 1
    window.reset((G, 1))
    assert window.hit((G, 1), 201, 5) == 1


def test_duplicate_tracker_normalises_case_and_whitespace():
    tracker = DuplicateTracker()
    key = (G, U)
    assert tracker.hit(key, "Buy  my   stuff", 0, 30) == 1
    assert tracker.hit(key, "buy my stuff", 1, 30) == 2
    assert tracker.hit(key, "something else", 2, 30) == 1  # counts the *latest* text only
    assert tracker.hit(key, "BUY MY STUFF", 3, 30) == 3
    assert tracker.hit(key, "buy my stuff", 100, 30) == 1  # everything earlier has aged out


# --------------------------------------------------------------------------- engine verdicts


def test_clean_message_passes_every_default_rule():
    assert AutoModEngine().evaluate(msg("good morning everyone"), merge_config(None)) is None


def test_invite_rule():
    verdict = AutoModEngine().evaluate(msg("join discord.gg/spam"), only("invites"))
    assert verdict and verdict.rule == "invites"


def test_links_rule_with_allowlist():
    cfg = only("links")
    cfg["allowed_domains"] = ["youtube.com"]
    engine = AutoModEngine()
    assert engine.evaluate(msg("watch https://www.youtube.com/watch?v=1"), cfg) is None
    verdict = engine.evaluate(msg("free stuff at scam.example.com"), cfg)
    assert verdict and verdict.rule == "links"


def test_badwords_rule():
    cfg = only("badwords")
    cfg["banned_words"] = ["heck"]
    verdict = AutoModEngine().evaluate(msg("oh HECK no"), cfg)
    assert verdict and verdict.rule == "badwords"
    assert AutoModEngine().evaluate(msg("check it out"), cfg) is None


def test_mentions_rule_triggers_above_the_limit_only():
    cfg = only("mentions", limit=5)
    engine = AutoModEngine()
    assert engine.evaluate(msg("hey", mentions=5), cfg) is None
    verdict = engine.evaluate(msg("hey", mentions=6), cfg)
    assert verdict and verdict.rule == "mentions"


def test_spam_rule_triggers_on_the_message_that_crosses_the_limit():
    cfg = only("spam", limit=5, interval=5)
    engine = AutoModEngine()
    verdicts = [engine.evaluate(msg(f"message {i}", at=i * 0.5), cfg) for i in range(6)]  # 6 messages in 2.5s
    assert all(v is None for v in verdicts[:5])
    assert verdicts[5] and verdicts[5].rule == "spam"


def test_spam_rule_does_not_trigger_when_messages_are_spread_out():
    cfg = only("spam", limit=5, interval=5)
    engine = AutoModEngine()
    assert all(engine.evaluate(msg(f"message {i}", at=i * 3.0), cfg) is None for i in range(20))


def test_duplicates_rule():
    cfg = only("duplicates", limit=3, interval=30)
    engine = AutoModEngine()
    results = [engine.evaluate(msg("BUY NOW", at=i), cfg) for i in range(4)]
    assert results[:3] == [None, None, None]
    assert results[3] and results[3].rule == "duplicates"


def test_caps_rule():
    cfg = only("caps", limit=70, min_length=12)
    assert AutoModEngine().evaluate(msg("STOP SHOUTING AT EVERYONE"), cfg).rule == "caps"
    assert AutoModEngine().evaluate(msg("OK"), cfg) is None  # too short to count
    assert AutoModEngine().evaluate(msg("Just a normal sentence here."), cfg) is None


def test_emoji_rule():
    cfg = only("emojis", limit=10)
    assert AutoModEngine().evaluate(msg("😀" * 11), cfg).rule == "emojis"
    assert AutoModEngine().evaluate(msg("😀" * 10), cfg) is None


def test_zalgo_rule():
    cfg = only("zalgo", limit=4)
    assert AutoModEngine().evaluate(msg("h" + "̀" * 8 + "i"), cfg).rule == "zalgo"


def test_disabled_rules_never_fire():
    cfg = only("invites")
    cfg["rules"]["invites"]["enabled"] = False
    assert AutoModEngine().evaluate(msg("discord.gg/abc"), cfg) is None


def test_track_false_skips_rate_rules_so_edits_dont_count_as_new_messages():
    cfg = only("spam", limit=2, interval=5)
    engine = AutoModEngine()
    for i in range(10):
        assert engine.evaluate(msg("x", at=i * 0.1), cfg, track=False) is None


def test_reset_clears_a_users_counters():
    cfg = only("spam", limit=2, interval=5)
    engine = AutoModEngine()
    assert engine.evaluate(msg("a", at=0), cfg) is None
    assert engine.evaluate(msg("b", at=1), cfg) is None
    assert engine.evaluate(msg("c", at=2), cfg).rule == "spam"
    engine.reset(G, U)
    assert engine.evaluate(msg("d", at=3), cfg) is None


def test_users_are_tracked_independently():
    cfg = only("spam", limit=2, interval=5)
    engine = AutoModEngine()
    for i in range(3):
        engine.evaluate(msg("a", at=i, user=1), cfg)
    assert engine.evaluate(msg("a", at=3, user=2), cfg) is None


def test_first_matching_rule_wins():
    cfg = merge_config(None)
    cfg["banned_words"] = ["heck"]
    verdict = AutoModEngine().evaluate(msg("heck discord.gg/abc"), cfg)
    assert verdict.rule == "invites"  # invites are checked before blocked words
