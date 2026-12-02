import pytest

from modbot.embed_engine import EmbedInputError, check_link, check_size, parse_color


def test_colours_in_every_format():
    assert parse_color("#5865F2") == 0x5865F2
    assert parse_color("5865f2") == 0x5865F2
    assert parse_color("  #FF0000 ") == 0xFF0000
    assert parse_color("#fa0") == 0xFFAA00
    assert parse_color("RED") == 0xE74C3C
    assert parse_color("Gold") == 0xFFD700
    assert parse_color("") == 0x5865F2
    assert parse_color("   ") == 0x5865F2


@pytest.mark.parametrize("text", ["#12345", "#1234567", "banana", "rgb(1,2,3)", "#gggggg", "0x5865F2"])
def test_bad_colours_say_what_is_accepted(text):
    with pytest.raises(EmbedInputError, match="hex"):
        parse_color(text)


def test_image_links_must_be_https():
    assert check_link("https://example.com/cat.png", "image link") == "https://example.com/cat.png"
    assert check_link("", "image link") is None
    assert check_link("   ", "image link") is None
    for bad in ("http://example.com/cat.png", "example.com/cat.png", "javascript:alert(1)", "https://a b.png", "https://" + "x" * 600):
        with pytest.raises(EmbedInputError, match="https"):
            check_link(bad, "image link")


def test_total_size_limit():
    check_size("t" * 256, "d" * 4000, "f" * 200)
    with pytest.raises(EmbedInputError, match="too long"):
        check_size("t" * 2000, "d" * 4000, "f" * 200)
