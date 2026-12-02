"""Draws the picture that can go with the welcome message. Needs the optional Pillow library (the same one the /profile cards use):
without it the welcome message is sent without a picture. Nothing in here touches Discord or the database."""

from __future__ import annotations

import io

from .profile_card import BACKGROUND, GRAY, PANEL, TRACK, WHITE, CardUnavailable, accent_from, printable

WIDTH, HEIGHT = 900, 300
DEFAULT_ACCENT = (88, 101, 242)

__all__ = ["CardUnavailable", "DEFAULT_ACCENT", "parse_color", "render"]


def parse_color(text: str) -> tuple[int, int, int] | None:
    """'#5865F2', '5865f2' or '#58f' to (r, g, b); None when it is not a colour."""
    text = (text or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        return None
    try:
        return accent_from(int(text, 16))
    except ValueError:
        return None


def render(name: str, server: str, count: int | None, avatar: bytes | None = None, accent: tuple[int, int, int] = DEFAULT_ACCENT) -> bytes:
    """The picture as PNG bytes. Raises CardUnavailable when Pillow is missing or too old."""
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

    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((12, 12, WIDTH - 12, HEIGHT - 12), radius=26, fill=PANEL)
    # a stripe that fades from the accent colour into the panel
    for step in range(120):
        blend = 1 - step / 120
        colour = tuple(int(PANEL[i] + (accent[i] - PANEL[i]) * blend) for i in range(3))
        draw.line((24 + step, 40, 24 + step, HEIGHT - 40), fill=colour, width=1)
    draw.rounded_rectangle((12, 12, 26, HEIGHT - 12), radius=7, fill=accent)

    size = 180
    holder = Image.new("RGB", (size, size), TRACK)
    if avatar:
        try:
            holder.paste(Image.open(io.BytesIO(avatar)).convert("RGB").resize((size, size)))
        except Exception:  # a picture Pillow can't read: keep the plain square
            pass
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    image.paste(holder, (58, 60), mask)
    draw.ellipse((55, 57, 61 + size, 63 + size), outline=accent, width=5)

    left = 280
    room = WIDTH - left - 50
    draw.text((left, 62), "WELCOME", font=font(26), fill=accent)
    draw.text((left, 100), fit(draw, printable(name), font(54), room), font=font(54), fill=WHITE)
    draw.text((left, 172), fit(draw, "to " + printable(server, "the server"), font(30), room), font=font(30), fill=GRAY)
    if count:
        draw.rounded_rectangle((left, 222, left + 220, 256), radius=17, fill=TRACK)
        draw.text((left + 16, 227), f"Member #{count:,}", font=font(22), fill=WHITE)

    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
