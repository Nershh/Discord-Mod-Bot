"""Looking on GitHub for a newer version: reading the answer, remembering it, and the dashboard's Update page and Overview.

Nothing here touches the internet: the answers are made up, and the one real request goes to a small server on this computer."""

import asyncio
import html
import json
import unittest

from aiohttp import web
from aiohttp.test_utils import TestServer

from modbot import update_check as check
from modbot import web_pages_v14 as pages
from test_web import WebCase


def release(**changes):
    data = {
        "tag_name": "v1.1", "name": "DiscordBot 1.1", "draft": False, "prerelease": False,
        "html_url": "https://github.com/me/repo/releases/tag/v1.1", "published_at": "2026-12-01T12:00:00Z",
        "body": "New:\n- prestige\n- bookmarks",
        "assets": [{"name": "DiscordBot-v1.1.zip", "browser_download_url": "https://github.com/me/repo/releases/download/v1.1/DiscordBot-v1.1.zip"}],
    }
    data.update(changes)
    return data


def answer(status=200, data=None, raw=None):
    body = raw if raw is not None else json.dumps(data if data is not None else release()).encode()

    async def fetcher(url):
        fetcher.urls.append(url)
        return status, body

    fetcher.urls = []
    return fetcher


# --------------------------------------------------------------------------- the repository name


class CleanRepoTests(unittest.TestCase):
    def test_the_usual_ways_to_write_it(self):
        for text, want in [("me/repo", "me/repo"), ("  me/repo \n", "me/repo"), ("https://github.com/me/repo", "me/repo"),
                           ("https://github.com/me/repo/", "me/repo"), ("http://www.github.com/me/repo.git", "me/repo"),
                           ("github.com/me/my.repo-2_x", "me/my.repo-2_x"), ("me/repo.git", "me/repo")]:
            self.assertEqual(check.clean_repo(text), want, text)

    def test_anything_else_is_not_a_repository(self):
        for text in ["", None, "   ", "me", "me/", "/repo", "me/repo/extra", "me/re po", "me/repo?x=1", "-me/repo", "me/..", "me/.",
                     "https://evil.example/me/repo", "https://github.com.evil.example/me/repo", "https://github.com/me",
                     "me/repo\nHost: evil", "me/rep%2Fo", "me\\repo", "a" * 60 + "/repo", "me/" + "r" * 101]:
            self.assertEqual(check.clean_repo(text), "", repr(text))


# --------------------------------------------------------------------------- reading GitHub's answer


class ParseReleaseTests(unittest.TestCase):
    def test_a_normal_release(self):
        found = check.parse_release(release())
        self.assertEqual((found.tag, found.version, found.name), ("v1.1", "1.1", "DiscordBot 1.1"))
        self.assertEqual(found.url, "https://github.com/me/repo/releases/tag/v1.1")
        self.assertEqual(found.published, 1_796_126_400)
        self.assertEqual(found.notes, "New: - prestige - bookmarks")
        self.assertEqual((found.zip_name, found.zip_url), ("DiscordBot-v1.1.zip", "https://github.com/me/repo/releases/download/v1.1/DiscordBot-v1.1.zip"))

    def test_drafts_and_prereleases_are_not_offered(self):
        self.assertIsNone(check.parse_release(release(draft=True)))
        self.assertIsNone(check.parse_release(release(prerelease=True)))

    def test_answers_that_are_not_releases(self):
        for data in [None, [], "text", 5, {}, {"tag_name": ""}, {"tag_name": "   "}, {"tag_name": 7}, {"message": "Not Found"}]:
            self.assertIsNone(check.parse_release(data), repr(data))

    def test_the_version_is_the_first_number_in_the_tag(self):
        for tag, want in [("v14", "14"), ("1.0", "1.0"), ("release-2.5.1-final", "2.5.1"), ("DiscordBot v3", "3"), ("beta", "")]:
            self.assertEqual(check.parse_release(release(tag_name=tag)).version, want, tag)

    def test_only_links_on_github_are_kept(self):
        for bad in ["https://evil.example/x", "http://github.com/me/repo", "javascript:alert(1)", "https://github.com.evil.example/x",
                    "https://github.com/me/repo with space", "https://github.com/" + "a" * 600, None, 5, ""]:
            found = check.parse_release(release(html_url=bad, assets=[{"name": "a.zip", "browser_download_url": bad}]))
            self.assertEqual((found.url, found.zip_url), ("", ""), repr(bad))

    def test_only_a_zip_file_counts_as_the_download(self):
        assets = [{"name": "notes.pdf", "browser_download_url": "https://github.com/a/b/c.pdf"}, "junk", None,
                  {"name": "x.zip", "browser_download_url": "https://evil.example/x.zip"},
                  {"name": "Bot.ZIP", "browser_download_url": "https://github.com/a/b/Bot.ZIP"}]
        found = check.parse_release(release(assets=assets))
        self.assertEqual((found.zip_name, found.zip_url), ("Bot.ZIP", "https://github.com/a/b/Bot.ZIP"))
        self.assertEqual(check.parse_release(release(assets="nope")).zip_url, "")
        self.assertEqual(check.parse_release(release(assets=[])).zip_url, "")

    def test_odd_fields_are_tolerated(self):
        found = check.parse_release(release(published_at="yesterday", body=None, name=None))
        self.assertEqual((found.published, found.notes, found.name), (0, "", ""))
        self.assertEqual(check.parse_release(release(published_at=12345)).published, 0)

    def test_long_text_is_cut(self):
        found = check.parse_release(release(body="word " * 1000, name="n" * 500, tag_name="v" + "1" * 500))
        self.assertLessEqual(len(found.notes), check.NOTES_LIMIT)
        self.assertLessEqual(len(found.name), 120)
        self.assertLessEqual(len(found.tag), 100)

    def test_which_release_is_newer(self):
        found = check.parse_release(release(tag_name="v15"))
        self.assertTrue(check.is_newer(found, "14"))
        self.assertFalse(check.is_newer(found, "15"))
        self.assertFalse(check.is_newer(found, "16"))
        self.assertTrue(check.is_newer(check.parse_release(release(tag_name="1.10")), "1.9"))  # 1.10 is after 1.9
        self.assertFalse(check.is_newer(check.parse_release(release(tag_name="beta")), "1"))  # no number: never "newer"


class LatestReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_good_answer(self):
        fetcher = answer()
        found = await check.latest_release("me/repo", fetcher)
        self.assertEqual(found.tag, "v1.1")
        self.assertEqual(fetcher.urls, ["https://api.github.com/repos/me/repo/releases/latest"])

    async def test_each_bad_status_has_its_own_plain_message(self):
        messages = {}
        for status in (301, 302, 307, 308, 404, 403, 429, 500, 502):
            with self.assertRaises(check.CheckError) as caught:
                await check.latest_release("me/repo", answer(status=status, raw=b"{}"))
            messages[status] = str(caught.exception)
        self.assertIn("moved or been renamed", messages[301])
        self.assertEqual(messages[301], messages[308])
        self.assertIn("UPDATE_CHECK_REPO", messages[404])
        self.assertIn("published", messages[404])
        self.assertIn("limiting", messages[403])
        self.assertEqual(messages[403], messages[429])
        self.assertIn("500", messages[500])
        self.assertIn("502", messages[502])

    async def test_an_answer_that_is_not_json_or_not_a_release(self):
        for fetcher in (answer(raw=b"<html>oops</html>"), answer(raw=b""), answer(raw=b"\xff\xfe\x00"), answer(data={"message": "x"}),
                        answer(data=release(draft=True)), answer(raw=b"[1, 2]")):
            with self.assertRaises(check.CheckError) as caught:
                await check.latest_release("me/repo", fetcher)
            self.assertIn("release I could read", str(caught.exception))


# --------------------------------------------------------------------------- the real request (to a server on this computer)


class FetchTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, handler):
        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        return str(server.make_url("/x"))

    async def test_the_answer_arrives_whole_even_when_it_comes_in_pieces(self):
        body = json.dumps(release()).encode()

        async def handler(request):
            reply = web.StreamResponse()
            await reply.prepare(request)
            for start in range(0, len(body), 40):
                await reply.write(body[start:start + 40])
                await asyncio.sleep(0.01)
            return reply

        status, got = await check.fetch(await self.serve(handler))
        self.assertEqual((status, got), (200, body))
        self.assertEqual(check.parse_release(json.loads(got)).tag, "v1.1")

    async def test_the_asking_is_plain_no_password_and_a_name_for_the_bot(self):
        seen = {}

        async def handler(request):
            seen.update(request.headers)
            return web.json_response({})

        await check.fetch(await self.serve(handler))
        self.assertEqual(seen["User-Agent"], check.USER_AGENT)
        self.assertNotIn("Authorization", seen)
        self.assertNotIn("Cookie", seen)

    async def test_a_redirect_is_reported_not_followed(self):
        hits = []

        async def handler(request):
            hits.append(request.path)
            if request.path == "/x":
                raise web.HTTPFound("/elsewhere")
            return web.Response(text="you should not be here")

        status, body = await check.fetch(await self.serve(handler))
        self.assertEqual(status, 302)
        self.assertNotIn("not be here", body.decode())
        self.assertEqual(hits, ["/x"])

    async def test_a_huge_answer_is_cut_off(self):
        async def handler(request):
            return web.Response(body=b"a" * (check.MAX_BYTES * 3))

        status, body = await check.fetch(await self.serve(handler))
        self.assertEqual((status, len(body)), (200, check.MAX_BYTES))

    async def test_a_server_that_is_not_there_is_a_plain_message(self):
        with self.assertRaises(check.CheckError) as caught:
            await check.fetch("http://127.0.0.1:9/x")  # nothing listens on the discard port
        self.assertIn("couldn't reach GitHub", str(caught.exception))

    async def test_a_server_that_never_answers_is_given_up_on(self):
        async def handler(request):
            await asyncio.sleep(5)
            return web.Response()

        url = await self.serve(handler)
        old = check.TIMEOUT
        check.TIMEOUT = 0.2
        self.addCleanup(setattr, check, "TIMEOUT", old)
        with self.assertRaises(check.CheckError):
            await check.fetch(url)


# --------------------------------------------------------------------------- remembering the answer


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class CheckerTests(unittest.IsolatedAsyncioTestCase):
    def make(self, repo="me/repo", fetcher=None):
        self.clock = Clock()
        return check.UpdateChecker(repo, clock=self.clock, fetcher=fetcher or answer())

    async def test_without_a_repository_it_is_off_and_never_asks(self):
        fetcher = answer()
        for repo in ("", "   ", None):
            checker = self.make(repo, fetcher)
            self.assertFalse(checker.enabled)
            self.assertFalse(checker.stale())
            self.assertIsNone(await checker.refresh(force=True))
        self.assertEqual(fetcher.urls, [])

    async def test_something_that_is_not_a_repository_is_off_but_remembered_as_typed(self):
        checker = self.make("not a repo")
        self.assertFalse(checker.enabled)
        self.assertTrue(checker.configured)
        self.assertEqual(checker.repo, "")
        self.assertIsNone(await checker.refresh())

    async def test_a_web_address_is_accepted(self):
        self.assertEqual(self.make("https://github.com/me/repo").repo, "me/repo")

    async def test_the_first_look_is_made_and_remembered(self):
        fetcher = answer()
        checker = self.make(fetcher=fetcher)
        self.assertTrue(checker.stale())
        result = await checker.refresh()
        self.assertEqual((result.repo, result.release.tag, result.error), ("me/repo", "v1.1", ""))
        self.assertIs(checker.result, result)
        self.assertFalse(checker.stale())

    async def test_it_does_not_ask_again_until_six_hours_have_passed(self):
        fetcher = answer()
        checker = self.make(fetcher=fetcher)
        first = await checker.refresh()
        self.clock.now += check.REFRESH_AFTER - 1
        self.assertIs(await checker.refresh(), first)
        self.assertEqual(len(fetcher.urls), 1)
        self.clock.now += 1
        self.assertTrue(checker.stale())
        second = await checker.refresh()
        self.assertIsNot(second, first)
        self.assertEqual(len(fetcher.urls), 2)

    async def test_forcing_still_waits_a_minute_between_looks(self):
        fetcher = answer()
        checker = self.make(fetcher=fetcher)
        first = await checker.refresh()
        self.clock.now += check.MIN_GAP - 1
        self.assertIs(await checker.refresh(force=True), first)
        self.assertEqual(len(fetcher.urls), 1)
        self.clock.now += 1
        self.assertIsNot(await checker.refresh(force=True), first)
        self.assertEqual(len(fetcher.urls), 2)

    async def test_a_failed_look_is_remembered_as_a_message_and_retried_later(self):
        fetcher = answer(status=404)
        checker = self.make(fetcher=fetcher)
        result = await checker.refresh()
        self.assertIsNone(result.release)
        self.assertIn("UPDATE_CHECK_REPO", result.error)
        await checker.refresh()  # not due, so it is not asked again right away
        self.assertEqual(len(fetcher.urls), 1)

    async def test_whatever_goes_wrong_never_escapes(self):
        async def broken(url):
            raise ZeroDivisionError("bug")

        checker = self.make(fetcher=broken)
        with self.assertLogs("modbot.update_check", level="ERROR"):
            result = await checker.refresh()
        self.assertIn("Something went wrong", result.error)

    async def test_two_looks_at_the_same_moment_ask_once(self):
        fetcher = answer()
        checker = self.make(fetcher=fetcher)
        await asyncio.gather(*(checker.refresh() for _ in range(6)))
        self.assertEqual(len(fetcher.urls), 1)


# --------------------------------------------------------------------------- what the page shows


def view(repo="me/repo", running="14", result=None, typed=None, enabled=None):
    enabled = bool(check.clean_repo(repo)) if enabled is None else enabled
    return pages.ReleaseView(enabled=enabled, typed=bool(repo) if typed is None else typed, repo=check.clean_repo(repo), running=running, result=result)


def found(tag="v15", error="", **changes):
    return check.Result("me/repo", 1_000_000.0, release=None if error else check.parse_release(release(tag_name=tag, **changes)), error=error)


class CardTests(unittest.TestCase):
    def test_the_states(self):
        self.assertEqual(pages.state(view(repo="", enabled=False, typed=False)), "off")
        self.assertEqual(pages.state(view(repo="nonsense", enabled=False, typed=True)), "bad-repo")
        self.assertEqual(pages.state(view()), "waiting")
        self.assertEqual(pages.state(view(result=found(error="no"))), "error")
        self.assertEqual(pages.state(view(result=found("v15"))), "newer")
        self.assertEqual(pages.state(view(result=found("v14"))), "same")
        self.assertEqual(pages.state(view(result=found("v1.1"))), "ahead")  # public numbers are lower than this bot's own
        self.assertEqual(pages.state(view(result=found("beta"))), "ahead")

    def text(self, v):
        return html.unescape(str(pages.release_card(v, "tok")))

    def test_off_explains_how_to_turn_it_on(self):
        text = self.text(view(repo="", enabled=False, typed=False))
        self.assertIn("UPDATE_CHECK_REPO=yourname/yourrepo", text)
        self.assertNotIn("<form", text)

    def test_a_bad_name_says_what_to_write(self):
        text = self.text(view(repo="nonsense", enabled=False, typed=True))
        self.assertIn("yourname/yourrepo", text)
        self.assertNotIn("<form", text)

    def test_waiting_offers_another_try(self):
        text = self.text(view())
        self.assertIn("Looking at me/repo", text)
        self.assertIn('action="/update/check"', text)

    def test_a_newer_release_shows_the_news_the_links_and_how_to_install(self):
        text = self.text(view(result=found("v15")))
        self.assertIn("v15 is out. You are running v14.", text)
        self.assertIn("DiscordBot 1.1 (v15)", text)
        self.assertIn("prestige", text)
        self.assertIn('href="https://github.com/me/repo/releases/tag/v1.1"', text)
        self.assertIn("Download DiscordBot-v1.1.zip", text)
        self.assertIn("drop it in the box below", text)
        self.assertIn('name="csrf" value="tok"', text)
        self.assertIn('rel="noopener noreferrer"', text)

    def test_up_to_date_and_ahead_say_so(self):
        self.assertIn("up to date", self.text(view(result=found("v14"))))
        ahead = self.text(view(result=found("v1.1")))
        self.assertIn("newer than the newest release on GitHub", ahead)
        self.assertNotIn("is out", ahead)

    def test_an_error_is_shown_as_a_warning_with_the_time_and_another_try(self):
        text = self.text(view(result=found(error="GitHub is limiting requests")))
        self.assertIn("GitHub is limiting requests", text)
        self.assertIn("notice warn", text)
        self.assertIn("Looked at github.com/me/repo", text)
        self.assertIn('action="/update/check"', text)

    def test_nothing_from_github_can_inject_markup(self):
        evil = found("v15", name="<script>alert(1)</script>", body="<img src=x onerror=alert(2)> **text**")
        text = str(pages.release_card(view(result=evil), "tok"))
        self.assertNotIn("<script", text)
        self.assertNotIn("<img", text)
        self.assertIn("&lt;script&gt;", text)

    def test_the_notice_on_the_overview_only_appears_for_a_newer_release(self):
        self.assertEqual(pages.release_notice(view(result=found("v14"))), "")
        self.assertEqual(pages.release_notice(view(result=found("v1.1"))), "")
        self.assertEqual(pages.release_notice(view(result=found(error="x"))), "")
        self.assertEqual(pages.release_notice(view()), "")
        self.assertEqual(pages.release_notice(view(repo="", enabled=False, typed=False)), "")
        notice = html.unescape(str(pages.release_notice(view(result=found("v15")))))
        self.assertIn("v15 is out on GitHub", notice)
        self.assertIn('href="/update"', notice)


# --------------------------------------------------------------------------- the dashboard


class SiteCase(WebCase):
    repo = "me/repo"
    data = None

    def dashboard_options(self):
        return {"update_repo": self.repo, "version": "14"}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.login()
        self.clock = Clock()
        self.fetcher = answer(data=self.data or release(tag_name="v15"))
        self.dash.release_check.clock = self.clock
        self.dash.release_check.fetcher = self.fetcher

    async def asyncTearDown(self):
        await self.dash.stop_look()
        await super().asyncTearDown()

    async def page(self, path):
        reply, text = await self.get(path)
        self.assertEqual(reply.status, 200, text[:300])
        return html.unescape(text)


class UpdatePageTests(SiteCase):
    async def test_the_first_visit_waits_for_the_answer_and_shows_it(self):
        text = await self.page("/update")
        self.assertIn("Newest version on GitHub", text)
        self.assertIn("v15 is out. You are running v14.", text)
        self.assertEqual(len(self.fetcher.urls), 1)

    async def test_visiting_again_does_not_ask_again(self):
        await self.page("/update")
        await self.page("/update")
        await self.page("/")
        self.assertEqual(len(self.fetcher.urls), 1)

    async def test_the_overview_shows_the_notice_once_the_look_is_done(self):
        await self.page("/")  # starts the look in the background
        await asyncio.sleep(0.05)
        self.assertIn("v15 is out on GitHub", await self.page("/"))

    async def test_a_slow_github_does_not_hold_the_page_up_for_long(self):
        gate = asyncio.Event()

        async def slow(url):
            await gate.wait()
            return 200, json.dumps(release()).encode()

        self.dash.release_check.fetcher = slow
        import modbot.web_v14 as v14

        old = v14.WAIT_FOR_FIRST_LOOK
        v14.WAIT_FOR_FIRST_LOOK = 0.1
        self.addCleanup(setattr, v14, "WAIT_FOR_FIRST_LOOK", old)
        text = await self.page("/update")
        self.assertIn("Looking at me/repo", text)
        gate.set()

    async def test_a_failed_look_shows_why(self):
        self.dash.release_check.fetcher = answer(status=404)
        text = await self.page("/update")
        self.assertIn("UPDATE_CHECK_REPO", text)
        self.assertIn("notice warn", text)

    async def test_the_page_is_safe(self):
        text = await self.page("/update")
        self.assertNotIn("<script", text)
        self.assertNotIn("style=", text)


class CheckAgainTests(SiteCase):
    async def test_the_button_looks_again_after_a_minute(self):
        await self.page("/update")
        self.clock.now += check.MIN_GAP
        self.fetcher.urls.clear()
        reply, _ = await self.post("/update/check")
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/update"))
        self.assertEqual(len(self.fetcher.urls), 1)

    async def test_pressing_it_again_at_once_says_to_wait(self):
        await self.page("/update")
        reply, _ = await self.post("/update/check")
        self.assertEqual(len(self.fetcher.urls), 1)  # still just the first look
        self.assertIn("I looked a moment ago", await self.page(reply.headers["Location"]))

    async def test_it_needs_the_login_and_the_page_token(self):
        reply, _ = await self.post("/update/check", token=False)
        self.assertIn(reply.status, (400, 403))
        await self.client.post("/logout", data={"csrf": await self.csrf()}, allow_redirects=False)
        reply = await self.client.post("/update/check", data={"csrf": "x"}, allow_redirects=False)
        self.assertEqual((reply.status, reply.headers["Location"]), (303, "/login"))
        self.assertEqual(len(self.fetcher.urls), 0)


class SwitchedOffTests(SiteCase):
    repo = ""

    async def test_nothing_is_asked_and_the_page_explains(self):
        text = await self.page("/update")
        self.assertIn("UPDATE_CHECK_REPO=yourname/yourrepo", text)
        await self.page("/")
        self.assertEqual(self.fetcher.urls, [])

    async def test_the_button_says_what_to_do_first(self):
        reply, _ = await self.post("/update/check")
        self.assertIn("UPDATE_CHECK_REPO", await self.page(reply.headers["Location"]))
        self.assertEqual(self.fetcher.urls, [])


class NotRepositoryTests(SiteCase):
    repo = "this is not a repo"

    async def test_the_page_says_how_to_write_it(self):
        self.assertIn("yourname/yourrepo", await self.page("/update"))
        self.assertEqual(self.fetcher.urls, [])


class UpToDateTests(SiteCase):
    data = release(tag_name="v14")

    async def test_up_to_date_has_no_notice_on_the_overview(self):
        self.assertIn("up to date", await self.page("/update"))
        self.assertNotIn("is out on GitHub", await self.page("/"))
