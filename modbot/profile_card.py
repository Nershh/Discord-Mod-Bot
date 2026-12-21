"""Draws the picture for /profile. Needs the optional Pillow library: without it `render` raises CardUnavailable and
the command shows a plain text card instead. Nothing in here touches Discord or the database."""

from __future__ import annotations

import io
from dataclasses import dataclass, field

WIDTH, HEIGHT = 900, 470
BACKGROUND = (30, 34, 48)
PANEL = (42, 47, 66)
TRACK = (24, 27, 38)
WHITE = (240, 242, 248)
GRAY = (150, 158, 178)
MAX_BADGE_PILLS = 8


@dataclass(frozen=True)
class Theme:
    name: str
    outer: tuple[int, int, int]  # the frame around the card
    top: tuple[int, int, int]  # the card itself shades from this colour...
    bottom: tuple[int, int, int]  # ...to this one
    track: tuple[int, int, int]  # the boxes and the empty part of the XP bar
    text: tuple[int, int, int]
    muted: tuple[int, int, int]


DEFAULT_THEME = "slate"
THEMES: dict[str, Theme] = {
    "slate": Theme("Slate (usual)", BACKGROUND, PANEL, PANEL, TRACK, WHITE, GRAY),
    "black": Theme("Black", (0, 0, 0), (18, 18, 20), (18, 18, 20), (6, 6, 8), WHITE, (140, 144, 154)),
    "ocean": Theme("Ocean", (8, 30, 48), (14, 74, 110), (10, 40, 72), (7, 28, 46), WHITE, (160, 196, 214)),
    "forest": Theme("Forest", (14, 32, 22), (34, 82, 54), (20, 48, 34), (12, 30, 20), WHITE, (166, 200, 172)),
    "sunset": Theme("Sunset", (52, 20, 40), (150, 62, 66), (70, 32, 84), (42, 18, 38), WHITE, (232, 188, 188)),
    "grape": Theme("Grape", (30, 18, 52), (80, 48, 128), (44, 28, 76), (26, 16, 46), WHITE, (194, 178, 224)),
    "crimson": Theme("Crimson", (40, 8, 14), (112, 24, 38), (56, 12, 22), (32, 6, 12), WHITE, (224, 170, 176)),
    "light": Theme("Light", (214, 218, 228), (248, 249, 252), (236, 238, 244), (222, 226, 236), (32, 36, 48), (92, 100, 120)),
}

# The names people can type for the card's colour; a code like #ff8800 works too.
COLORS: dict[str, tuple[int, int, int]] = {
    "Blurple": (88, 101, 242), "Blue": (52, 152, 219), "Teal": (26, 188, 156), "Green": (46, 204, 113), "Lime": (163, 228, 45),
    "Yellow": (241, 196, 15), "Gold": (255, 184, 28), "Orange": (230, 126, 34), "Red": (231, 76, 60), "Pink": (233, 30, 99),
    "Purple": (155, 89, 182), "Cyan": (0, 217, 255), "White": (240, 242, 248), "Silver": (149, 165, 166),
}


def parse_accent(text: str) -> tuple[int, int, int] | None:
    """A colour name from COLORS (any capitals) or a hex code. None when it is neither."""
    wanted = (text or "").strip()
    for name, value in COLORS.items():
        if name.casefold() == wanted.casefold():
            return value
    digits = wanted.removeprefix("#")
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    if len(digits) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in digits):
        return None
    return accent_from(int(digits, 16))


def _light(color: tuple[int, int, int]) -> float:
    """How bright a colour looks, 0 (black) to 1 (white)."""
    def channel(value: int) -> float:
        part = value / 255
        return part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    high, low = sorted((_light(a), _light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def text_on(color: tuple[int, int, int]) -> tuple[int, int, int]:
    """White or near-black, whichever can be read on this colour."""
    dark = (24, 27, 38)
    return WHITE if contrast(WHITE, color) >= contrast(dark, color) else dark


class CardUnavailable(Exception):
    """The picture library is not installed (or too old)."""


@dataclass
class CardData:
    name: str
    level: int
    xp_into: int
    xp_needed: int  # 0 when the member is at the top level
    fraction: float  # how full the XP bar is (0 to 1)
    rank: int | None
    coins: int
    messages: int
    streak: int
    prestige: int = 0  # how many times they went past level 100
    badges: list[str] = field(default_factory=list)  # names of earned badges
    badge_total: int = 0
    bio: str = ""
    accent: tuple[int, int, int] = (88, 101, 242)
    theme: str = DEFAULT_THEME


def printable(text: str, fallback: str = "Member") -> str:
    """The font that comes with Pillow has Latin letters only: leave out anything else (emoji, other alphabets)."""
    text = " ".join(text.split())  # line breaks and tabs become single spaces
    kept = "".join(char for char in text if 32 <= ord(char) < 0x250 or ord(char) in (0x2018, 0x2019, 0x201C, 0x201D, 0x2013, 0x2014, 0x2026))
    return " ".join(kept.split()) or fallback


def accent_from(color: int) -> tuple[int, int, int]:
    return (color >> 16) & 255, (color >> 8) & 255, color & 255


def int_color(accent: tuple[int, int, int]) -> int:
    return (accent[0] << 16) | (accent[1] << 8) | accent[2]


def render(data: CardData, avatar: bytes | None = None) -> bytes:
    """The card as PNG bytes. Raises CardUnavailable when Pillow is missing."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as error:  # pragma: no cover - depends on the machine
        raise CardUnavailable("Pillow is not installed") from error

    def font(size: int):
        try:
            return ImageFont.load_default(size=size)
        except TypeError as error:  # Pillow older than 10.1 can't change the size of its built-in font
            raise CardUnavailable("Pillow is too old (10.1 or newer is needed)") from error

    def fit(draw, text: str, face, width: int) -> str:
        if draw.textlength(text, font=face) <= width:
            return text
        while text and draw.textlength(text + "…", font=face) > width:
            text = text[:-1]
        return text.rstrip() + "…"

    theme = THEMES.get(data.theme) or THEMES[DEFAULT_THEME]
    image = Image.new("RGB", (WIDTH, HEIGHT), theme.outer)
    accent = data.accent
    inner = (WIDTH - 32, HEIGHT - 32)
    card = Image.new("RGB", inner, theme.top)
    if theme.bottom != theme.top:  # a soft shade from top to bottom
        shade = Image.linear_gradient("L").resize(inner)
        card = Image.composite(Image.new("RGB", inner, theme.bottom), card, shade)
    shape = Image.new("L", inner, 0)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, inner[0], inner[1]), radius=24, fill=255)
    image.paste(card, (16, 16), shape)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((16, 16, 30, HEIGHT - 16), radius=7, fill=accent)
    # The chosen colour is also used for small text: where it would be hard to read on this background, the text colour is used.
    accent_text = accent if contrast(accent, theme.top) >= 2.4 else theme.text

    # avatar
    size = 140
    holder = Image.new("RGB", (size, size), theme.track)
    if avatar:
        try:
            picture = Image.open(io.BytesIO(avatar)).convert("RGB").resize((size, size))
            holder.paste(picture)
        except Exception:  # a picture Pillow can't read: keep the plain square
            pass
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    image.paste(holder, (55, 45), mask)
    draw.ellipse((53, 43, 55 + size, 47 + size), outline=accent, width=4)

    # name, level, rank
    left = 225
    name = fit(draw, printable(data.name), font(40), WIDTH - left - 50)
    draw.text((left, 42), name, font=font(40), fill=theme.text)
    subtitle = f"Level {data.level}" + (f"   ·   Prestige {data.prestige}" if data.prestige else "") + (f"   ·   Rank #{data.rank}" if data.rank else "")
    draw.text((left, 94), subtitle, font=font(24), fill=accent_text)

    # XP bar
    bar_left, bar_top, bar_right, bar_bottom = left, 135, WIDTH - 50, 163
    draw.rounded_rectangle((bar_left, bar_top, bar_right, bar_bottom), radius=14, fill=theme.track)
    fraction = max(0.0, min(1.0, data.fraction))
    filled = bar_left + int((bar_right - bar_left) * fraction)
    if filled - bar_left >= 28:
        draw.rounded_rectangle((bar_left, bar_top, filled, bar_bottom), radius=14, fill=accent)
    elif fraction > 0:
        draw.rounded_rectangle((bar_left, bar_top, bar_left + 28, bar_bottom), radius=14, fill=accent)
    label = "MAX LEVEL" if not data.xp_needed else f"{data.xp_into:,} / {data.xp_needed:,} XP"
    draw.text((bar_left, 170), label, font=font(18), fill=theme.muted)

    # numbers
    boxes = (("Coins", f"{data.coins:,}"), ("Messages", f"{data.messages:,}"), ("Daily streak", f"{data.streak:,}"))
    box_width = (WIDTH - 50 - 60) // 3
    for index, (title, value) in enumerate(boxes):
        x = 60 + index * box_width
        draw.rounded_rectangle((x, 215, x + box_width - 14, 285), radius=12, fill=theme.track)
        draw.text((x + 16, 222), title, font=font(18), fill=theme.muted)
        draw.text((x + 16, 247), fit(draw, value, font(28), box_width - 46), font=font(28), fill=theme.text)

    # badges
    shown = data.badges[:MAX_BADGE_PILLS]
    draw.text((60, 302), f"Badges ({len(data.badges)}/{data.badge_total})", font=font(20), fill=theme.text)
    x, y = 60, 332
    pill_font = font(17)
    if not shown:
        draw.text((x, y + 4), "None yet. Check /profile badges to see how to earn them!", font=pill_font, fill=theme.muted)
    for badge in shown:
        text = printable(badge, "Badge")
        width = int(draw.textlength(text, font=pill_font)) + 24
        if x + width > WIDTH - 40:
            x, y = 60, y + 34
        draw.rounded_rectangle((x, y, x + width, y + 28), radius=14, fill=accent)
        draw.text((x + 12, y + 4), text, font=pill_font, fill=text_on(accent))
        x += width + 10
    extra = len(data.badges) - len(shown)
    if extra > 0:
        draw.text((x + 4, y + 4), f"+{extra} more", font=pill_font, fill=theme.muted)

    # bio
    if data.bio:
        draw.text((60, HEIGHT - 52), fit(draw, printable(data.bio, ""), font(18), WIDTH - 120), font=font(18), fill=theme.muted)

    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
