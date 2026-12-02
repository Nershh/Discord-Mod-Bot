import random
from datetime import datetime, timedelta, timezone

from modbot.helpers import (
    TICKET_TOPIC_PREFIX,
    chunk_lines,
    format_audit_reason,
    format_transcript_line,
    make_ticket_topic,
    member_count_name,
    parse_audit_reason,
    parse_ticket_topic,
    pick_winners,
    render_template,
    voice_room_name,
)


# --------------------------------------------------------------------------- render_template


def test_render_template_fills_known_placeholders():
    text = render_template("Hi {user}, welcome to {server}! You're #{count}.", {"user": "@Sam", "server": "Den", "count": 42})
    assert text == "Hi @Sam, welcome to Den! You're #42."


def test_render_template_leaves_unknown_placeholders_alone():
    assert render_template("Hello {nobody} and {user}", {"user": "Sam"}) == "Hello {nobody} and Sam"


def test_render_template_does_not_allow_attribute_lookups():
    # str.format would happily evaluate this; we must not.
    template = "{user.__class__} {user.__class__.__mro__} {0}"
    assert render_template(template, {"user": "Sam"}) == template


def test_render_template_does_not_expand_substituted_text():
    # A hostile display name must not be able to pull in other placeholders.
    assert render_template("{username} joined {server}", {"username": "{server}", "server": "Den"}) == "{server} joined Den"


def test_render_template_handles_text_without_placeholders():
    assert render_template("no placeholders {} here {", {"user": "x"}) == "no placeholders {} here {"


# --------------------------------------------------------------------------- ticket topics


def test_ticket_topic_round_trip():
    topic = make_ticket_topic(123456789012345678, "Sam")
    assert topic.startswith(TICKET_TOPIC_PREFIX)
    assert parse_ticket_topic(topic) == 123456789012345678


def test_ticket_topic_without_name_round_trips():
    assert parse_ticket_topic(make_ticket_topic(42)) == 42


def test_parse_ticket_topic_rejects_other_topics():
    assert parse_ticket_topic(None) is None
    assert parse_ticket_topic("") is None
    assert parse_ticket_topic("general chat about tickets") is None
    assert parse_ticket_topic("modbot-ticket-owner:notanumber") is None
    # The marker must be at the start, so a member can't fake one in the middle of a topic.
    assert parse_ticket_topic("hello modbot-ticket-owner:123") is None


def test_ticket_topic_is_capped_to_discords_limit():
    assert len(make_ticket_topic(1, "x" * 5000)) <= 1024


# --------------------------------------------------------------------------- transcripts

WHEN = datetime(2026, 10, 10, 15, 3, 9, tzinfo=timezone.utc)


def test_transcript_line_basic():
    line = format_transcript_line(WHEN, "Sam", 7, "hello there")
    assert line == "[2026-10-10 15:03:09 UTC] Sam (7): hello there"


def test_transcript_line_converts_to_utc():
    chicago = timezone(timedelta(hours=-5))
    line = format_transcript_line(WHEN.astimezone(chicago), "Sam", 7, "hi")
    assert line.startswith("[2026-10-10 15:03:09 UTC]")


def test_transcript_line_indents_continuation_lines():
    line = format_transcript_line(WHEN, "Sam", 7, "first\nsecond\r\nthird")
    assert line.splitlines() == [
        "[2026-10-10 15:03:09 UTC] Sam (7): first",
        "    second",
        "    third",
    ]


def test_transcript_line_lists_attachments():
    line = format_transcript_line(WHEN, "Sam", 7, "look", ["https://cdn.example/a.png"])
    assert line.splitlines()[-1] == "    [attachment] https://cdn.example/a.png"


def test_transcript_line_with_no_text_still_shows_author_and_attachments():
    line = format_transcript_line(WHEN, "Sam", 7, "", ["https://cdn.example/a.png"])
    assert line.splitlines() == ["[2026-10-10 15:03:09 UTC] Sam (7):", "    [attachment] https://cdn.example/a.png"]


# --------------------------------------------------------------------------- chunk_lines


def test_chunk_lines_empty():
    assert chunk_lines([]) == []


def test_chunk_lines_keeps_everything_in_order_within_the_limit():
    lines = [f"line number {i} " + "x" * 30 for i in range(100)]
    pages = chunk_lines(lines, limit=200)
    assert [line for page in pages for line in page] == lines
    assert len(pages) > 1
    assert all(len("\n".join(page)) <= 200 for page in pages)


def test_chunk_lines_single_page_when_it_fits():
    assert chunk_lines(["a", "b", "c"], limit=100) == [["a", "b", "c"]]


def test_chunk_lines_cuts_a_line_longer_than_the_limit():
    pages = chunk_lines(["y" * 500, "short"], limit=100)
    assert all(len("\n".join(page)) <= 100 for page in pages)
    assert pages[0][0].endswith("…")
    assert pages[-1][-1] == "short"


# --------------------------------------------------------------------------- giveaway winners


def test_pick_winners_returns_distinct_people_from_the_candidates():
    winners = pick_winners([1, 2, 3, 4, 5], 3, rng=random.Random(1))
    assert len(winners) == 3
    assert len(set(winners)) == 3
    assert set(winners) <= {1, 2, 3, 4, 5}


def test_pick_winners_never_returns_more_people_than_entered():
    assert sorted(pick_winners([1, 2], 5)) == [1, 2]
    assert pick_winners([], 3) == []


def test_pick_winners_counts_a_duplicate_entry_once():
    assert pick_winners([7, 7, 7], 3) == [7]


def test_pick_winners_skips_excluded_people_such_as_earlier_winners():
    assert sorted(pick_winners([1, 2, 3], 3, exclude=[2])) == [1, 3]
    assert pick_winners([1, 2], 1, exclude=[1, 2]) == []


def test_pick_winners_with_a_zero_or_negative_count_picks_nobody():
    assert pick_winners([1, 2, 3], 0) == []
    assert pick_winners([1, 2, 3], -2) == []


def test_pick_winners_is_repeatable_with_a_seeded_generator():
    first = pick_winners(list(range(50)), 5, rng=random.Random(42))
    second = pick_winners(list(range(50)), 5, rng=random.Random(42))
    assert first == second


def test_pick_winners_gives_everyone_a_chance():
    seen = set()
    rng = random.Random(7)
    for _ in range(200):
        seen.update(pick_winners([1, 2, 3, 4], 1, rng=rng))
    assert seen == {1, 2, 3, 4}


# --------------------------------------------------------------------------- voice room and counter names


def test_voice_room_name_uses_the_display_name():
    assert voice_room_name("Sam") == "Sam's Room"


def test_voice_room_name_tidies_whitespace_and_newlines():
    assert voice_room_name("  Sam   Lee ") == "Sam Lee's Room"
    assert voice_room_name("a\nb") == "a b's Room"


def test_voice_room_name_falls_back_when_there_is_no_usable_name():
    assert voice_room_name("") == "Voice Room"
    assert voice_room_name("   \n ") == "Voice Room"


def test_voice_room_name_stays_inside_discords_100_character_limit():
    name = voice_room_name("x" * 500)
    assert len(name) <= 100
    assert name.endswith("'s Room")


def test_member_count_name_shows_the_number_and_never_goes_negative():
    assert member_count_name(1234) == "👥 Members: 1234"
    assert member_count_name(-5) == "👥 Members: 0"



# --------------------------------------------------------------------------- audit-log reasons


def test_a_reason_the_bot_wrote_gives_back_the_moderator():
    reason = format_audit_reason("alice", 123456789012345678, "spamming links")
    assert reason == "alice (123456789012345678): spamming links"
    assert parse_audit_reason(reason) == 123456789012345678


def test_only_the_first_part_counts_so_a_reason_cannot_name_somebody_else():
    assert parse_audit_reason(format_audit_reason("alice", 111, "bob (222): framed")) == 111


def test_reasons_the_bot_did_not_write_are_not_recognised():
    for text in (None, "", "Temporary ban from case #3 expired", "Softban: alice (111): x", "no id (abc): x",
                 "(111): nothing before it", "alice (111) missing colon"):
        assert parse_audit_reason(text) is None, text


def test_names_with_brackets_are_not_guessed_at():
    assert parse_audit_reason(format_audit_reason("Bot (beta)", 111, "x")) is None


def test_the_moderator_survives_the_512_character_cut():
    assert parse_audit_reason(format_audit_reason("alice", 111, "x" * 2000)[:512]) == 111


# --------------------------------------------------------------------------- parse_color (custom role colours)


def test_parse_color_reads_names_and_hex_codes():
    from modbot.helpers import COLOR_NAMES, parse_color

    assert parse_color("blue") == COLOR_NAMES["blue"]
    assert parse_color("  GOLD ") == COLOR_NAMES["gold"]
    assert parse_color("#ff8800") == 0xFF8800
    assert parse_color("ff8800") == 0xFF8800
    assert parse_color("0xFF8800") == 0xFF8800
    assert parse_color("#f80") == 0xFF8800  # short codes double each digit


def test_parse_color_returns_none_for_anything_else():
    from modbot.helpers import parse_color

    for bad in (None, "", "   ", "notacolour", "#ggg", "#12345", "#1234567", "rgb(1,2,3)", "12 34 56"):
        assert parse_color(bad) is None, bad


def test_parse_color_never_returns_zero_because_zero_means_no_colour():
    from modbot.helpers import parse_color

    assert parse_color("#000000") == 0x010101
    assert parse_color("#000") == 0x010101
    assert parse_color("000000") != 0


def test_every_named_colour_is_a_real_non_zero_colour():
    from modbot.helpers import COLOR_NAMES, parse_color

    assert len(COLOR_NAMES) >= 10
    for name, value in COLOR_NAMES.items():
        assert 0 < value <= 0xFFFFFF, name
        assert parse_color(name) == value
