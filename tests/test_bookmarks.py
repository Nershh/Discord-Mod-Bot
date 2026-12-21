"""Bookmarks ("Save for later"): the small helpers, the database, the right-click menu and the /bookmark commands."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from modbot import bookmark_engine as engine

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from modbot.bot import ModBot  # noqa: E402
from modbot.config import Config  # noqa: E402
from modbot.database import Database  # noqa: E402
from modbot.utils import ModError  # noqa: E402

G, CH, ME, OTHER = 1000, 50, 11, 22


def row(**changes):
    base = dict(guild_id=G, channel_id=CH, message_id=700, author_name="Sam", guild_name="Test Server", channel_name="general",
                content="hello there", files="", saved_at=1_700_000_000)
    base.update(changes)
    return base


# --------------------------------------------------------------------------- the helpers


class EngineTests(unittest.TestCase):
    def test_the_link_goes_back_to_the_message(self):
        self.assertEqual(engine.jump_url(1, 2, 3), "https://discord.com/channels/1/2/3")

    def test_text_is_trimmed_and_long_text_is_cut_with_an_ellipsis(self):
        self.assertEqual(engine.clean_text("  hi \n"), "hi")
        self.assertEqual(engine.clean_text(None), "")
        long = engine.clean_text("a" * 5000)
        self.assertEqual(len(long), engine.MAX_TEXT)
        self.assertTrue(long.endswith("…"))
        self.assertEqual(engine.clean_text("x" * engine.MAX_TEXT), "x" * engine.MAX_TEXT)  # exactly the limit is kept whole

    def test_one_line_squeezes_whitespace_and_cuts(self):
        self.assertEqual(engine.one_line("a\n\n  b\tc"), "a b c")
        cut = engine.one_line("word " * 100)
        self.assertLessEqual(len(cut), engine.LIST_TEXT)
        self.assertTrue(cut.endswith("…"))

    def test_file_names_one_per_line_at_most_ten_and_no_blanks(self):
        self.assertEqual(engine.file_names(["a.png", "", "  ", "b.txt"]), "a.png\nb.txt")
        self.assertEqual(len(engine.file_names(f"f{n}.png" for n in range(30)).splitlines()), engine.MAX_FILES)
        self.assertEqual(engine.file_names(["a\nb.png"]), "a b.png")  # a name can't smuggle in a second line
        self.assertLessEqual(len(engine.file_names(["x" * 500])), 80)

    def test_the_list_entry_has_the_text_who_where_when_and_a_link(self):
        text = engine.describe(row())
        self.assertIn("hello there", text)
        self.assertIn("by **Sam**", text)
        self.assertIn("Test Server · #general", text)
        self.assertIn("<t:1700000000:R>", text)
        self.assertIn("(https://discord.com/channels/1000/50/700)", text)

    def test_a_message_with_only_files_shows_the_first_file(self):
        text = engine.describe(row(content="", files="cat.png\ndog.png\nfish.png"))
        self.assertIn("📎 cat.png (+2 more)", text)
        self.assertIn("📎 cat.png", engine.describe(row(content="", files="cat.png")))
        self.assertNotIn("more", engine.describe(row(content="", files="cat.png")))

    def test_text_with_files_says_how_many(self):
        self.assertIn("📎×2", engine.describe(row(files="a.png\nb.png")))

    def test_a_message_with_nothing_says_so_and_unknown_people_and_places_are_covered(self):
        text = engine.describe(row(content="", files="", author_name="", guild_name="", channel_name=""))
        self.assertIn("*(no text)*", text)
        self.assertIn("by **someone**", text)
        self.assertNotIn("#", text.split("↳")[1].split("saved")[0])


# --------------------------------------------------------------------------- the database


class DbCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = Database(":memory:")
        await self.db.connect()

    async def asyncTearDown(self):
        await self.db.close()

    async def add(self, user=ME, message=700, guild=G, saved_at=1000, limit=50, **kwargs):
        values = dict(author_id=5, author_name="Sam", guild_name="Test", channel_name="general", content="hi", files="", saved_at=saved_at, limit=limit)
        values.update(kwargs)
        return await self.db.bookmark_add(user, guild, CH, message, **values)


class BookmarkDatabaseTests(DbCase):
    async def test_a_new_message_is_saved_and_listed(self):
        self.assertEqual(await self.add(), "saved")
        (found,) = await self.db.bookmark_list(ME)
        self.assertEqual((found["message_id"], found["content"], found["author_name"], found["guild_id"]), (700, "hi", "Sam", G))
        self.assertEqual(await self.db.bookmark_count(ME), 1)

    async def test_saving_the_same_message_again_says_so_and_keeps_one(self):
        await self.add()
        self.assertEqual(await self.add(saved_at=9999), "again")
        self.assertEqual(await self.db.bookmark_count(ME), 1)
        self.assertEqual((await self.db.bookmark_list(ME))[0]["saved_at"], 1000)

    async def test_two_people_can_save_the_same_message(self):
        self.assertEqual(await self.add(user=ME), "saved")
        self.assertEqual(await self.add(user=OTHER), "saved")

    async def test_the_limit_is_per_person_and_a_full_list_refuses_more(self):
        for n in range(3):
            self.assertEqual(await self.add(message=n + 1, limit=3), "saved")
        self.assertEqual(await self.add(message=99, limit=3), "full")
        self.assertEqual(await self.db.bookmark_count(ME), 3)
        self.assertEqual(await self.add(user=OTHER, message=99, limit=3), "saved")

    async def test_saving_something_already_saved_is_again_even_when_the_list_is_full(self):
        for n in range(3):
            await self.add(message=n + 1, limit=3)
        self.assertEqual(await self.add(message=2, limit=3), "again")

    async def test_the_list_is_newest_first_and_the_last_saved_wins_a_tie(self):
        await self.add(message=1, saved_at=100)
        await self.add(message=2, saved_at=300)
        await self.add(message=3, saved_at=300)
        await self.add(message=4, saved_at=200)
        self.assertEqual([r["message_id"] for r in await self.db.bookmark_list(ME)], [3, 2, 4, 1])
        self.assertEqual([r["message_id"] for r in await self.db.bookmark_list(ME, 2)], [3, 2])

    async def test_one_person_never_sees_anothers_list(self):
        await self.add(user=ME, message=1)
        await self.add(user=OTHER, message=2)
        self.assertEqual([r["message_id"] for r in await self.db.bookmark_list(OTHER)], [2])

    async def test_long_names_are_cut(self):
        await self.add(author_name="n" * 300, guild_name="g" * 300, channel_name="c" * 300)
        found = (await self.db.bookmark_list(ME))[0]
        self.assertEqual((len(found["author_name"]), len(found["guild_name"]), len(found["channel_name"])), (100, 100, 100))

    async def test_remove_is_only_for_the_owner(self):
        await self.add()
        found = (await self.db.bookmark_list(ME))[0]
        self.assertFalse(await self.db.bookmark_remove(OTHER, found["id"]))
        self.assertIsNone(await self.db.bookmark_get(OTHER, found["id"]))
        self.assertEqual((await self.db.bookmark_get(ME, found["id"]))["message_id"], 700)
        self.assertTrue(await self.db.bookmark_remove(ME, found["id"]))
        self.assertFalse(await self.db.bookmark_remove(ME, found["id"]))
        self.assertEqual(await self.add(), "saved")  # and it can be saved again afterwards

    async def test_clear_removes_only_that_persons_messages(self):
        await self.add(user=ME, message=1)
        await self.add(user=ME, message=2)
        await self.add(user=OTHER, message=3)
        self.assertEqual(await self.db.bookmark_clear(ME), 2)
        self.assertEqual(await self.db.bookmark_clear(ME), 0)
        self.assertEqual(await self.db.bookmark_count(OTHER), 1)

    async def test_leaving_a_server_forgets_what_was_saved_from_it(self):
        await self.add(message=1, guild=G)
        await self.add(message=2, guild=G)
        await self.add(message=3, guild=2000)
        self.assertEqual(await self.db.bookmark_delete_guild(G), 2)
        self.assertEqual([r["message_id"] for r in await self.db.bookmark_list(ME)], [3])


# --------------------------------------------------------------------------- the cog


class Channel:
    def __init__(self, nsfw=False):
        self.id, self.name, self._nsfw = CH, "general", nsfw

    def is_nsfw(self):
        return self._nsfw


def make_message(message_id=700, content="remember this", nsfw=False, files=(), embeds=(), author="Sam"):
    return SimpleNamespace(id=message_id, content=content, channel=Channel(nsfw), embeds=list(embeds),
                           author=SimpleNamespace(id=5, display_name=author),
                           attachments=[SimpleNamespace(filename=name) for name in files])


class CogCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.cog = self.bot.get_cog("Bookmarks")
        self.dm = AsyncMock()
        self.sent, self.followup = AsyncMock(), AsyncMock()
        self.guild = SimpleNamespace(id=G, name="Test Server")
        self.interaction = SimpleNamespace(
            guild=self.guild, user=SimpleNamespace(id=ME, send=self.dm),
            response=SimpleNamespace(send_message=self.sent, defer=AsyncMock(), is_done=lambda: False),
            followup=SimpleNamespace(send=self.followup), edit_original_response=AsyncMock())

    async def asyncTearDown(self):
        await self.bot.close()

    async def save(self, message=None):
        self.cog._last.clear()  # the two-second pause between saves is tested on its own
        await self.cog.save_message(self.interaction, message or make_message())

    def said(self):
        return self.followup.await_args.args[0]


class RightClickTests(CogCase):
    async def test_the_menu_is_registered_under_its_name(self):
        names = {command.name for command in self.bot.tree.get_commands(type=discord.AppCommandType.message)}
        self.assertIn("Save for later", names)

    async def test_saving_keeps_the_message_and_sends_a_private_copy(self):
        await self.save(make_message(content="  the wifi password is on the fridge ", files=("map.png", "list.txt")))
        (found,) = await self.bot.db.bookmark_list(ME)
        self.assertEqual(found["content"], "the wifi password is on the fridge")
        self.assertEqual(found["files"], "map.png\nlist.txt")
        self.assertEqual((found["guild_id"], found["channel_id"], found["guild_name"], found["channel_name"]), (G, CH, "Test Server", "general"))
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        embed = self.dm.await_args.kwargs["embed"]
        self.assertIn("the wifi password", embed.description)
        self.assertEqual(embed.url, "https://discord.com/channels/1000/50/700")
        self.assertEqual(self.dm.await_args.kwargs["allowed_mentions"].everyone, False)
        self.assertIn("Saved", self.said())
        self.assertTrue(self.followup.await_args.kwargs["ephemeral"])

    async def test_a_message_with_only_an_embed_keeps_the_embed_heading(self):
        await self.save(make_message(content="", embeds=[SimpleNamespace(title="Patch notes", description="Fixed bugs")]))
        self.assertEqual((await self.bot.db.bookmark_list(ME))[0]["content"], "Patch notes — Fixed bugs")

    async def test_saving_it_twice_says_so_and_sends_nothing_more(self):
        await self.save()
        self.dm.reset_mock()
        await self.save()
        self.assertIn("already saved", self.said())
        self.dm.assert_not_awaited()
        self.assertEqual(await self.bot.db.bookmark_count(ME), 1)

    async def test_a_full_list_is_refused_with_the_way_out(self):
        for n in range(engine.MAX_PER_USER):
            await self.bot.db.bookmark_add(ME, G, CH, 5000 + n, author_id=1, author_name="a", guild_name="g", channel_name="c",
                                           content="x", files="", saved_at=n, limit=engine.MAX_PER_USER)
        with self.assertRaises(ModError) as caught:
            await self.save(make_message(message_id=1))
        self.assertIn("/bookmark remove", str(caught.exception))
        self.assertEqual(await self.bot.db.bookmark_count(ME), engine.MAX_PER_USER)

    async def test_a_message_from_an_age_restricted_channel_is_kept_as_a_link_only(self):
        await self.save(make_message(content="not for the database", nsfw=True, files=("secret.png",)))
        (found,) = await self.bot.db.bookmark_list(ME)
        self.assertEqual((found["content"], found["files"]), ("", ""))
        embed = self.dm.await_args.kwargs["embed"]
        self.assertIn("age-restricted", embed.description)
        self.assertNotIn("not for the database", embed.description)
        self.assertEqual(embed.url, "https://discord.com/channels/1000/50/700")

    async def test_closed_private_messages_do_not_lose_the_save_and_the_member_is_told(self):
        self.dm.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="no"), "closed")
        await self.save()
        self.assertEqual(await self.bot.db.bookmark_count(ME), 1)
        self.assertIn("couldn't send you a private message", self.said())

    async def test_two_quick_saves_in_a_row_are_slowed_down(self):
        self.cog._last.clear()
        await self.cog.save_message(self.interaction, make_message(message_id=1))
        with self.assertRaises(ModError):
            await self.cog.save_message(self.interaction, make_message(message_id=2))
        self.assertEqual(await self.bot.db.bookmark_count(ME), 1)

    async def test_the_menu_is_refused_outside_a_server(self):
        self.interaction.guild = None
        with self.assertRaises(ModError):
            await self.cog.save_message(self.interaction, make_message())

    async def test_markdown_in_a_name_cannot_dress_up_the_list(self):
        await self.save(make_message(author="**Admin**"))
        self.assertEqual((await self.bot.db.bookmark_list(ME))[0]["author_name"], "Admin")

    async def test_the_bot_leaving_a_server_forgets_its_bookmarks(self):
        await self.save()
        await self.cog.on_guild_remove(self.guild)
        self.assertEqual(await self.bot.db.bookmark_count(ME), 0)


class CommandTests(CogCase):
    async def fill(self, count):
        for n in range(count):
            await self.bot.db.bookmark_add(ME, G, CH, 100 + n, author_id=1, author_name=f"person{n}", guild_name="Test Server",
                                           channel_name="general", content=f"message number {n}", files="", saved_at=1000 + n, limit=50)

    def embed(self):
        return self.sent.await_args.kwargs["embed"]

    async def test_the_list_says_how_to_start_when_it_is_empty(self):
        await self.cog.bookmark_list.callback(self.cog, self.interaction)
        self.assertIn("Save for later", self.embed().description)
        self.assertTrue(self.sent.await_args.kwargs["ephemeral"])

    async def test_the_list_is_newest_first_and_numbered(self):
        await self.fill(3)
        await self.cog.bookmark_list.callback(self.cog, self.interaction)
        text = self.embed().description
        self.assertLess(text.index("message number 2"), text.index("message number 1"))
        self.assertIn("**1.**", text)
        self.assertIn("(3/50)", self.embed().title)

    async def test_a_long_list_is_split_into_pages(self):
        await self.fill(14)
        pages = []
        with patch("modbot.cogs.bookmarks.send_paged", new=AsyncMock(side_effect=lambda interaction, built: pages.extend(built))):
            await self.cog.bookmark_list.callback(self.cog, self.interaction)
        self.assertEqual(len(pages), 3)
        self.assertTrue(all(len(page.description) < 4096 for page in pages))

    async def test_remove_forgets_the_one_with_that_number(self):
        await self.fill(3)
        await self.cog.bookmark_remove.callback(self.cog, self.interaction, 1)  # the newest
        left = [r["content"] for r in await self.bot.db.bookmark_list(ME)]
        self.assertEqual(left, ["message number 1", "message number 0"])
        self.assertIn("Removed", self.sent.await_args.args[0])

    async def test_remove_with_a_number_that_does_not_exist_changes_nothing(self):
        await self.fill(2)
        with self.assertRaises(ModError):
            await self.cog.bookmark_remove.callback(self.cog, self.interaction, 3)
        self.assertEqual(await self.bot.db.bookmark_count(ME), 2)

    async def test_clear_asks_first_and_does_nothing_when_declined(self):
        await self.fill(2)
        with patch("modbot.cogs.bookmarks.ask_confirmation", new=AsyncMock(return_value=False)) as ask:
            await self.cog.bookmark_clear.callback(self.cog, self.interaction)
        self.assertIn("2", ask.await_args.args[1])
        self.assertEqual(await self.bot.db.bookmark_count(ME), 2)

    async def test_clear_removes_everything_once_confirmed(self):
        await self.fill(2)
        with patch("modbot.cogs.bookmarks.ask_confirmation", new=AsyncMock(return_value=True)):
            await self.cog.bookmark_clear.callback(self.cog, self.interaction)
        self.assertEqual(await self.bot.db.bookmark_count(ME), 0)
        self.assertIn("Removed 2 saved messages", self.followup.await_args.args[0])

    async def test_clearing_an_empty_list_says_so(self):
        with self.assertRaises(ModError):
            await self.cog.bookmark_clear.callback(self.cog, self.interaction)
