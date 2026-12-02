"""The welcome picture."""

import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from modbot import welcome_card

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402


class RenderTests(unittest.TestCase):
    def test_it_makes_a_png_of_the_right_size(self):
        png = welcome_card.render("Alex", "My Server", 42)
        image = Image.open(io.BytesIO(png))
        self.assertEqual(image.size, (welcome_card.WIDTH, welcome_card.HEIGHT))
        self.assertEqual(image.format, "PNG")

    def test_odd_names_and_missing_pieces_do_not_break_it(self):
        welcome_card.render("日本語の名前", "サーバー", None)  # letters the built-in font cannot draw: left out, not a crash
        welcome_card.render("x" * 300, "y" * 300, 10**9)
        welcome_card.render("", "", 0, avatar=b"this is not a picture")

    def test_a_real_avatar_is_used(self):
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), (255, 0, 0)).save(buffer, format="PNG")
        with_avatar = Image.open(io.BytesIO(welcome_card.render("A", "B", 1, avatar=buffer.getvalue()))).convert("RGB")
        without = Image.open(io.BytesIO(welcome_card.render("A", "B", 1))).convert("RGB")
        self.assertNotEqual(with_avatar.getpixel((150, 150)), without.getpixel((150, 150)))

    def test_the_colour_changes_the_picture(self):
        one = welcome_card.render("A", "B", 1, accent=(255, 0, 0))
        two = welcome_card.render("A", "B", 1, accent=(0, 255, 0))
        self.assertNotEqual(one, two)

    def test_without_the_library_it_says_so(self):
        with patch.dict("sys.modules", {"PIL": None}):
            with self.assertRaises(welcome_card.CardUnavailable):
                welcome_card.render("A", "B", 1)


class ColourTests(unittest.TestCase):
    def test_colours(self):
        self.assertEqual(welcome_card.parse_color("#5865F2"), (88, 101, 242))
        self.assertEqual(welcome_card.parse_color("5865f2"), (88, 101, 242))
        self.assertEqual(welcome_card.parse_color("#f00"), (255, 0, 0))
        for bad in ("", "red", "#12", "#12345g", "1234567", None):
            self.assertIsNone(welcome_card.parse_color(bad), bad)


discord = pytest.importorskip("discord")
if hasattr(discord, "version_info"):
    pytest.importorskip("aiosqlite")
    from modbot.bot import ModBot  # noqa: E402
    from modbot.config import Config  # noqa: E402
    from modbot.utils import ModError  # noqa: E402

    class WelcomeCogTests(unittest.IsolatedAsyncioTestCase):
        async def asyncSetUp(self):
            self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
            await self.bot.setup_hook()
            self.cog = self.bot.get_cog("Welcome")

        async def asyncTearDown(self):
            await self.bot.close()

        def member(self):
            member = MagicMock(spec=discord.Member)
            member.display_name = "Alex"
            member.guild = SimpleNamespace(id=1, name="Home", member_count=7)
            member.display_avatar = MagicMock()
            member.display_avatar.replace.return_value.read = AsyncMock(return_value=b"")
            member.mention = "<@5>"
            return member

        async def test_off_by_default(self):
            self.assertIsNone(await self.cog.card_file(self.member()))

        async def test_on_gives_a_file(self):
            await self.bot.db.set_json(1, "welcome_card", {"enabled": True, "accent": "#ff0000"})
            picture = await self.cog.card_file(self.member())
            self.assertEqual(picture.filename, "welcome.png")

        async def test_a_missing_library_means_no_picture_and_no_crash(self):
            await self.bot.db.set_json(1, "welcome_card", {"enabled": True})
            with patch("modbot.welcome_card.render", side_effect=welcome_card.CardUnavailable("no")):
                self.assertIsNone(await self.cog.card_file(self.member()))

        async def test_the_welcome_message_carries_the_picture(self):
            await self.bot.db.set_json(1, "welcome_card", {"enabled": True})
            member = self.member()
            channel = MagicMock()
            channel.send = AsyncMock()
            member.guild.get_channel = lambda cid: channel
            await self.cog._send_welcome(member, {"welcome_channel_id": 5, "welcome_message": None})
            self.assertEqual(channel.send.await_args.kwargs["file"].filename, "welcome.png")

        async def test_the_command(self):
            interaction = MagicMock()
            interaction.guild = SimpleNamespace(id=1)
            interaction.response.send_message = AsyncMock()
            await self.cog.welcome_picture.callback(self.cog, interaction, True, "#00ff00")
            self.assertEqual(await self.bot.db.get_json(1, "welcome_card"), {"enabled": True, "accent": "#00ff00"})
            with self.assertRaises(ModError):
                await self.cog.welcome_picture.callback(self.cog, interaction, True, "nonsense")
            await self.cog.welcome_picture.callback(self.cog, interaction, False, None)
            self.assertFalse((await self.bot.db.get_json(1, "welcome_card"))["enabled"])


if __name__ == "__main__":
    unittest.main()
