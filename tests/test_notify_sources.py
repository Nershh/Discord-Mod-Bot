import asyncio
import json
import unittest
from types import SimpleNamespace

from modbot import notify_engine as n
from modbot import notify_sources as src
from modbot.notify_engine import NotifyError
from modbot.notify_sources import Keys, Response, Sources

UC = "UCabcdefghijklmnopqrstuv"
RSS = """<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
<title>Cool Channel</title>
<entry><yt:videoId>abcdefghijk</yt:videoId><title>One</title><published>2026-10-12T10:00:00Z</published></entry>
<entry><yt:videoId>lmnopqrstuv</yt:videoId><title>Two</title><published>2026-10-11T10:00:00Z</published></entry>
</feed>"""
LIVE_PAGE = ('<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghijk">'
             '<meta property="og:title" content="On air"> "isLiveNow":true')
CHANNEL_PAGE = f'<link rel="canonical" href="https://www.youtube.com/channel/{UC}">'


def ok(body="", status=200):
    return Response(status, body if isinstance(body, str) else json.dumps(body))


class Net:
    """Answers requests by their address. Routes are (method, address start, answer); the first match wins.
    An answer can be a Response, an Exception to raise, or a function of the request."""

    def __init__(self, *routes):
        self.routes, self.calls = list(routes), []

    def add(self, method, start, answer):
        self.routes.insert(0, (method, start, answer))

    async def __call__(self, method, url, params=None, headers=None, data=None, limit=0):
        call = SimpleNamespace(method=method, url=url, params=params, headers=headers or {}, data=data)
        self.calls.append(call)
        for route_method, start, answer in self.routes:
            if route_method == method and url.startswith(start):
                if callable(answer):
                    answer = answer(call)
                if isinstance(answer, BaseException):
                    raise answer
                return answer
        raise AssertionError(f"unexpected request {method} {url}")

    def to(self, start):
        return [c for c in self.calls if c.url.startswith(start)]

    def pages(self):
        """Requests for a YouTube channel's web page (not its upload feed or the API)."""
        return [c for c in self.calls if c.url.startswith((f"{src.YOUTUBE_SITE}/@", f"{src.YOUTUBE_SITE}/channel/",
                                                          f"{src.YOUTUBE_SITE}/c/", f"{src.YOUTUBE_SITE}/user/"))]


def make(net, **keys):
    return Sources(Keys(**keys), fetch=net)


def run(coro):
    return asyncio.run(coro)


class KeyHandling(unittest.TestCase):
    def test_keys_come_from_the_settings(self):
        config = SimpleNamespace(twitch_client_id=" id ", twitch_client_secret="secret", kick_client_id="", youtube_api_key=5)
        keys = Keys.from_config(config)
        self.assertEqual((keys.twitch_client_id, keys.twitch_client_secret, keys.kick_client_id, keys.youtube_api_key), ("id", "secret", "", ""))
        self.assertTrue(keys.twitch)
        self.assertFalse(keys.kick)
        self.assertFalse(keys.youtube_api)

    def test_no_settings_at_all(self):
        for config in (None, SimpleNamespace()):
            keys = Keys.from_config(config)
            self.assertFalse(keys.twitch or keys.kick or keys.youtube_api)

    def test_both_halves_of_a_key_pair_are_needed(self):
        self.assertFalse(Keys(twitch_client_id="a").twitch)
        self.assertFalse(Keys(kick_client_secret="b").kick)
        self.assertTrue(Keys(kick_client_id="a", kick_client_secret="b").kick)

    def test_the_check_command_says_what_is_missing(self):
        plain = {what: (good, text) for what, good, text in make(Net()).capabilities()}
        self.assertTrue(plain["YouTube uploads"][0])
        self.assertFalse(plain["Twitch"][0])
        self.assertIn("TWITCH_CLIENT_ID", plain["Twitch"][1])
        self.assertIn("KICK_CLIENT_ID", plain["Kick"][1])
        self.assertIn("YOUTUBE_API_KEY", plain["YouTube live"][1])
        full = {what: (good, text) for what, good, text in make(
            Net(), youtube_api_key="k", twitch_client_id="a", twitch_client_secret="b", kick_client_id="c", kick_client_secret="d").capabilities()}
        self.assertTrue(all(good for good, _ in full.values()))
        self.assertNotIn("TWITCH_CLIENT_ID", full["Twitch"][1])


class YouTube(unittest.TestCase):
    def net(self):
        return Net(
            ("GET", src.YOUTUBE_FEED, ok(RSS)),
            ("GET", f"{src.YOUTUBE_SITE}/channel/{UC}/live", ok(CHANNEL_PAGE)),
        )

    def test_adding_by_channel_id(self):
        net = self.net()
        found = run(make(net).resolve(n.parse_target("youtube", UC)))
        self.assertEqual((found.platform, found.key, found.name), ("youtube", UC, "Cool Channel"))
        self.assertEqual([v.id for v in found.status.videos], ["abcdefghijk", "lmnopqrstuv"])
        self.assertIsNone(found.status.live)
        self.assertTrue(found.status.live_known)
        self.assertEqual(net.to(src.YOUTUBE_FEED)[0].params, [("channel_id", UC)])

    def test_adding_by_name_finds_the_channel_id_on_the_page(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/@mkbhd", ok(CHANNEL_PAGE))
        found = run(make(net).resolve(n.parse_target("youtube", "@mkbhd")))
        self.assertEqual(found.key, UC)
        self.assertIn("CONSENT", net.to(f"{src.YOUTUBE_SITE}/@mkbhd")[0].headers["Cookie"])

    def test_old_style_names_use_their_own_address(self):
        for text, path in (("https://www.youtube.com/c/OldName", "/c/OldName"), ("https://www.youtube.com/user/legacy", "/user/legacy")):
            net = self.net()
            net.add("GET", src.YOUTUBE_SITE + path, ok(CHANNEL_PAGE))
            self.assertEqual(run(make(net).resolve(n.parse_target("youtube", text))).key, UC)

    def test_a_name_that_does_not_exist(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/@nobody", ok("", 404))
        with self.assertRaisesRegex(NotifyError, "couldn't find a YouTube channel called “nobody”"):
            run(make(net).resolve(n.parse_target("youtube", "@nobody")))

    def test_a_page_without_a_channel_in_it(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/@weird", ok("<html>Before you continue</html>"))
        with self.assertRaisesRegex(NotifyError, "channel's page link"):
            run(make(net).resolve(n.parse_target("youtube", "@weird")))

    def test_youtube_not_answering(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/@down", ok("", 503))
        with self.assertRaisesRegex(NotifyError, "didn't answer"):
            run(make(net).resolve(n.parse_target("youtube", "@down")))

    def test_an_id_that_is_not_a_channel(self):
        net = Net(("GET", src.YOUTUBE_FEED, ok("", 404)))
        with self.assertRaisesRegex(NotifyError, "couldn't find that YouTube channel"):
            run(make(net).resolve(n.parse_target("youtube", UC)))

    def test_a_channel_that_is_live_is_noticed_from_its_page(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/channel/{UC}/live", ok(LIVE_PAGE))
        found = run(make(net).resolve(n.parse_target("youtube", UC)))
        self.assertEqual((found.status.live.id, found.status.live.title), ("abcdefghijk", "On air"))
        self.assertEqual(found.status.live.name, "Cool Channel")

    def test_the_live_page_failing_is_not_a_failure_to_add(self):
        net = self.net()
        net.add("GET", f"{src.YOUTUBE_SITE}/channel/{UC}/live", ok("", 500))
        found = run(make(net).resolve(n.parse_target("youtube", UC)))
        self.assertFalse(found.status.live_known)

    def test_polling_without_a_key_reads_the_page_for_each_channel(self):
        other = "UCzzzzzzzzzzzzzzzzzzzzzz"
        net = Net(
            ("GET", src.YOUTUBE_FEED, lambda call: ok(RSS) if dict(call.params)["channel_id"] == UC else ok("", 404)),
            ("GET", f"{src.YOUTUBE_SITE}/channel/{UC}/live", ok(LIVE_PAGE)),
        )
        results = run(make(net).poll([("youtube", UC), ("youtube", other)]))
        self.assertEqual(list(results), [("youtube", UC)])  # the other could not be looked at: it is simply missing
        self.assertEqual(results[("youtube", UC)].live.id, "abcdefghijk")

    def test_a_failing_live_page_says_nothing_either_way(self):
        net = Net(("GET", src.YOUTUBE_FEED, ok(RSS)), ("GET", f"{src.YOUTUBE_SITE}/channel/", OSError("reset")))
        status = run(make(net).poll([("youtube", UC)]))[("youtube", UC)]
        self.assertFalse(status.live_known)
        self.assertEqual(len(status.videos), 2)  # the uploads still work

    def test_with_a_key_live_is_asked_of_the_api_in_one_request(self):
        other = "UCzzzzzzzzzzzzzzzzzzzzzz"
        api = {"items": [{"id": "abcdefghijk", "snippet": {"liveBroadcastContent": "live", "channelId": UC, "title": "Now", "channelTitle": "Cool"}}]}
        net = Net(("GET", src.YOUTUBE_FEED, ok(RSS)), ("GET", f"{src.YOUTUBE_API}/videos", ok(api)))
        results = run(make(net, youtube_api_key="K").poll([("youtube", UC), ("youtube", other)]))
        self.assertEqual(len(net.to(src.YOUTUBE_API)), 1)
        self.assertEqual(net.pages(), [])  # no page reading when there is a key
        self.assertEqual(results[("youtube", UC)].live.title, "Now")
        self.assertIsNone(results[("youtube", other)].live)
        params = dict(net.to(src.YOUTUBE_API)[0].params)
        self.assertEqual(params["key"], "K")
        self.assertEqual(params["part"], "snippet")
        self.assertEqual(params["id"].count(","), 3)  # two videos from each of the two channels, all in this one request

    def test_only_the_latest_few_videos_are_asked_about(self):
        many = RSS.replace("</feed>", "".join(
            f"<entry><yt:videoId>vid{i:08d}</yt:videoId><title>t</title></entry>" for i in range(8)) + "</feed>")
        net = Net(("GET", src.YOUTUBE_FEED, ok(many)), ("GET", f"{src.YOUTUBE_API}/videos", ok({"items": []})))
        run(make(net, youtube_api_key="K").poll([("youtube", UC)]))
        self.assertEqual(len(dict(net.to(src.YOUTUBE_API)[0].params)["id"].split(",")), src.VIDEOS_PER_CREATOR)

    def test_more_than_fifty_videos_go_in_several_requests(self):
        keys = [f"UC{i:022d}" for i in range(30)]
        net = Net(("GET", src.YOUTUBE_FEED, ok(RSS)), ("GET", f"{src.YOUTUBE_API}/videos", ok({"items": []})))
        run(make(net, youtube_api_key="K").poll([("youtube", k) for k in keys]))
        sizes = [len(dict(c.params)["id"].split(",")) for c in net.to(src.YOUTUBE_API)]
        self.assertEqual(sorted(sizes), [10, 50])  # 30 channels x 2 videos = 60 ids; YouTube takes 50 at a time

    def test_the_api_refusing_leaves_live_unknown_but_keeps_the_uploads(self):
        net = Net(("GET", src.YOUTUBE_FEED, ok(RSS)), ("GET", f"{src.YOUTUBE_API}/videos", ok({"error": {}}, 403)))
        status = run(make(net, youtube_api_key="K").poll([("youtube", UC)]))[("youtube", UC)]
        self.assertFalse(status.live_known)
        self.assertEqual(len(status.videos), 2)

    def test_a_name_can_be_looked_up_through_the_api_first(self):
        net = Net(("GET", src.YOUTUBE_API + "/channels", ok({"items": [{"id": UC}]})), ("GET", src.YOUTUBE_FEED, ok(RSS)),
                  ("GET", src.YOUTUBE_API + "/videos", ok({"items": []})))
        found = run(make(net, youtube_api_key="K").resolve(n.parse_target("youtube", "@mkbhd")))
        self.assertEqual(found.key, UC)
        params = dict(net.to(src.YOUTUBE_API + "/channels")[0].params)
        self.assertEqual((params["forHandle"], params["key"]), ("@mkbhd", "K"))
        self.assertEqual(net.pages(), [])

    def test_the_api_not_knowing_the_name_falls_back_to_the_page(self):
        net = Net(("GET", src.YOUTUBE_API + "/channels", ok({"items": []})), ("GET", src.YOUTUBE_FEED, ok(RSS)),
                  ("GET", f"{src.YOUTUBE_SITE}/@mkbhd", ok(CHANNEL_PAGE)), ("GET", src.YOUTUBE_API + "/videos", ok({"items": []})))
        self.assertEqual(run(make(net, youtube_api_key="K").resolve(n.parse_target("youtube", "@mkbhd"))).key, UC)

    def test_the_name_is_made_safe_in_the_address(self):
        net = Net(("GET", src.YOUTUBE_SITE, ok("", 404)))
        with self.assertRaises(NotifyError):
            run(make(net).resolve(n.Target("youtube", "handle", "../../evil?x=1#")))
        self.assertEqual(net.calls[0].url, f"{src.YOUTUBE_SITE}/@..%2F..%2Fevil%3Fx%3D1%23")


def twitch_token(call=None):
    return ok({"access_token": "TOKEN", "expires_in": 3600})


class Twitch(unittest.TestCase):
    KEYS = dict(twitch_client_id="CID", twitch_client_secret="SECRET")

    def net(self, streams=None, users=None):
        return Net(
            ("POST", src.TWITCH_TOKEN, twitch_token),
            ("GET", src.TWITCH_API + "/streams", ok({"data": streams or []})),
            ("GET", src.TWITCH_API + "/users", ok({"data": users if users is not None else [{"login": "shroud", "display_name": "Shroud"}]})),
        )

    STREAM = {"id": "1", "user_login": "shroud", "user_name": "Shroud", "type": "live", "title": "Hi", "game_name": "G", "viewer_count": 3}

    def test_adding_checks_the_channel_exists(self):
        found = run(make(self.net(), **self.KEYS).resolve(n.parse_target("twitch", "shroud")))
        self.assertEqual((found.key, found.name), ("shroud", "Shroud"))
        self.assertIsNone(found.status.live)

    def test_adding_a_channel_that_does_not_exist(self):
        with self.assertRaisesRegex(NotifyError, "couldn't find a Twitch channel called “nobody”"):
            run(make(self.net(users=[]), **self.KEYS).resolve(n.parse_target("twitch", "nobody")))

    def test_adding_one_that_is_live_right_now(self):
        found = run(make(self.net([self.STREAM]), **self.KEYS).resolve(n.parse_target("twitch", "shroud")))
        self.assertEqual((found.status.live.id, found.status.live.game), ("1", "G"))

    def test_the_keys_are_sent_the_right_way(self):
        net = self.net()
        run(make(net, **self.KEYS).resolve(n.parse_target("twitch", "shroud")))
        token_call = net.to(src.TWITCH_TOKEN)[0]
        self.assertEqual(token_call.data, {"client_id": "CID", "client_secret": "SECRET", "grant_type": "client_credentials"})
        api_call = net.to(src.TWITCH_API + "/streams")[0]
        self.assertEqual(api_call.headers, {"Client-Id": "CID", "Authorization": "Bearer TOKEN"})
        self.assertIn(("user_login", "shroud"), api_call.params)

    def test_polling_asks_once_for_everyone_and_keeps_the_token(self):
        net = self.net([self.STREAM])
        sources = make(net, **self.KEYS)
        results = run(sources.poll([("twitch", "shroud"), ("twitch", "quiet")]))
        run(sources.poll([("twitch", "shroud")]))
        self.assertEqual(len(net.to(src.TWITCH_TOKEN)), 1)  # the token is reused
        self.assertEqual(len(net.to(src.TWITCH_API + "/streams")), 2)
        self.assertEqual(sorted(k for _, k in results), ["quiet", "shroud"])
        self.assertIsNotNone(results[("twitch", "shroud")].live)
        self.assertIsNone(results[("twitch", "quiet")].live)
        self.assertEqual(results[("twitch", "quiet")].name, "")  # offline: no name, so the stored one is kept

    def test_the_token_is_renewed_when_it_runs_out(self):
        net = self.net()
        now = [0.0]
        sources = Sources(Keys(**self.KEYS), fetch=net, clock=lambda: now[0])
        run(sources.poll([("twitch", "a")]))
        now[0] = 1000
        run(sources.poll([("twitch", "a")]))
        self.assertEqual(len(net.to(src.TWITCH_TOKEN)), 1)
        now[0] = 4000
        run(sources.poll([("twitch", "a")]))
        self.assertEqual(len(net.to(src.TWITCH_TOKEN)), 2)

    def test_a_token_twitch_rejects_is_replaced_once(self):
        tokens = iter(["OLD", "NEW"])
        net = Net(("POST", src.TWITCH_TOKEN, lambda c: ok({"access_token": next(tokens), "expires_in": 3600})),
                  ("GET", src.TWITCH_API + "/streams",
                   lambda c: ok({"data": []}) if c.headers["Authorization"] == "Bearer NEW" else ok("", 401)))
        results = run(make(net, **self.KEYS).poll([("twitch", "a")]))
        self.assertEqual(len(net.to(src.TWITCH_TOKEN)), 2)
        self.assertIn(("twitch", "a"), results)

    def test_a_token_that_keeps_being_rejected_gives_up(self):
        net = Net(("POST", src.TWITCH_TOKEN, twitch_token), ("GET", src.TWITCH_API + "/streams", ok("", 401)))
        self.assertEqual(run(make(net, **self.KEYS).poll([("twitch", "a")])), {})
        self.assertEqual(len(net.to(src.TWITCH_TOKEN)), 2)  # one retry, not a loop

    def test_wrong_keys_are_explained(self):
        net = Net(("POST", src.TWITCH_TOKEN, ok({"message": "invalid client"}, 400)))
        with self.assertRaisesRegex(NotifyError, "TWITCH_CLIENT_ID"):
            run(make(net, **self.KEYS).resolve(n.parse_target("twitch", "shroud")))

    def test_more_than_a_hundred_go_in_several_requests(self):
        logins = [f"user{i:03d}" for i in range(130)]
        net = self.net()
        results = run(make(net, **self.KEYS).poll([("twitch", login) for login in logins]))
        self.assertEqual(len(results), 130)
        sizes = [sum(1 for k, _ in c.params if k == "user_login") for c in net.to(src.TWITCH_API + "/streams")]
        self.assertEqual(sorted(sizes), [30, 100])

    def test_twitch_down_is_missing_not_offline(self):
        net = Net(("POST", src.TWITCH_TOKEN, twitch_token), ("GET", src.TWITCH_API + "/streams", ok("", 500)))
        self.assertEqual(run(make(net, **self.KEYS).poll([("twitch", "a")])), {})


class TwitchWithoutKeys(unittest.TestCase):
    def net(self, uptime="shroud is offline"):
        return Net(("GET", src.TWITCH_BACKUP + "/uptime/", lambda c: ok(uptime(c) if callable(uptime) else uptime)),
                   ("GET", src.TWITCH_BACKUP + "/title/", ok("Ranked grind")), ("GET", src.TWITCH_BACKUP + "/game/", ok("Valorant")))

    def test_offline(self):
        results = run(make(self.net()).poll([("twitch", "shroud")]))
        self.assertIsNone(results[("twitch", "shroud")].live)

    def test_live_with_title_and_game(self):
        results = run(make(self.net("3 hours, 2 minutes")).poll([("twitch", "shroud")]))
        live = results[("twitch", "shroud")].live
        self.assertEqual((live.title, live.game, live.url), ("Ranked grind", "Valorant", "https://www.twitch.tv/shroud"))
        self.assertIn("live_user_shroud", live.thumbnail)

    def test_title_and_game_are_not_asked_again_and_again(self):
        net = self.net("3 hours")
        now = [0.0]
        sources = Sources(Keys(), fetch=net, clock=lambda: now[0])
        for _ in range(4):
            run(sources.poll([("twitch", "shroud")]))
        self.assertEqual((len(net.to(src.TWITCH_BACKUP + "/title/")), len(net.to(src.TWITCH_BACKUP + "/game/"))), (1, 1))
        now[0] = n.STREAM_SAVED_SECONDS + 1
        run(sources.poll([("twitch", "shroud")]))
        self.assertEqual(len(net.to(src.TWITCH_BACKUP + "/title/")), 2)

    def test_adding_a_channel_that_does_not_exist(self):
        with self.assertRaisesRegex(NotifyError, "couldn't find a Twitch channel called “nobody”"):
            run(make(self.net("A user with the name nobody could not be found.")).resolve(n.parse_target("twitch", "nobody")))

    def test_adding_while_the_checker_is_down(self):
        with self.assertRaisesRegex(NotifyError, "isn't answering"):
            run(make(self.net("Error: too many requests")).resolve(n.parse_target("twitch", "shroud")))

    def test_polling_while_the_checker_is_down_says_nothing(self):
        self.assertEqual(run(make(self.net("garbage")).poll([("twitch", "shroud")])), {})

    def test_one_channel_failing_does_not_hide_the_others(self):
        def uptime(call):
            return "boom" if call.url.endswith("/bad") else "shroud is offline"

        results = run(make(self.net(uptime)).poll([("twitch", "bad"), ("twitch", "good")]))
        self.assertEqual(list(results), [("twitch", "good")])

    def test_a_failing_title_lookup_does_not_stop_the_alert(self):
        net = Net(("GET", src.TWITCH_BACKUP + "/uptime/", ok("5 minutes")), ("GET", src.TWITCH_BACKUP + "/title/", OSError("x")))
        live = run(make(net).poll([("twitch", "shroud")]))[("twitch", "shroud")].live
        self.assertIsNotNone(live)
        self.assertEqual((live.title, live.game), ("", ""))


def kick_token(call=None):
    return ok({"access_token": "KTOKEN", "expires_in": 7200, "token_type": "Bearer"})


class Kick(unittest.TestCase):
    KEYS = dict(kick_client_id="KID", kick_client_secret="KSECRET")
    LIVE = {"slug": "xqc", "stream_title": "Hi", "category": {"name": "C"},
            "stream": {"is_live": True, "start_time": "2026-10-12T09:00:00Z", "viewer_count": 4, "thumbnail": "t"}}

    def net(self, data=None):
        return Net(("POST", src.KICK_TOKEN, kick_token), ("GET", src.KICK_API, ok({"data": data if data is not None else [self.LIVE]})))

    def test_the_keys_are_sent_the_right_way(self):
        net = self.net()
        run(make(net, **self.KEYS).resolve(n.parse_target("kick", "xqc")))
        self.assertEqual(net.to(src.KICK_TOKEN)[0].data, {"client_id": "KID", "client_secret": "KSECRET", "grant_type": "client_credentials"})
        call = net.to(src.KICK_API)[0]
        self.assertEqual(call.headers, {"Authorization": "Bearer KTOKEN"})
        self.assertEqual(call.params, [("slug", "xqc")])

    def test_adding(self):
        found = run(make(self.net(), **self.KEYS).resolve(n.parse_target("kick", "xqc")))
        self.assertEqual((found.key, found.status.live.title), ("xqc", "Hi"))

    def test_adding_a_channel_that_does_not_exist(self):
        with self.assertRaisesRegex(NotifyError, "couldn't find a Kick channel called “nobody”"):
            run(make(self.net([]), **self.KEYS).resolve(n.parse_target("kick", "nobody")))

    def test_a_channel_that_vanished_counts_as_offline_when_polling(self):
        results = run(make(self.net([]), **self.KEYS).poll([("kick", "gone")]))
        self.assertIsNone(results[("kick", "gone")].live)

    def test_polling_in_batches_of_fifty(self):
        slugs = [f"s{i:03d}" for i in range(120)]
        net = self.net([])
        results = run(make(net, **self.KEYS).poll([("kick", s) for s in slugs]))
        self.assertEqual(len(results), 120)
        self.assertEqual(sorted(len(c.params) for c in net.to(src.KICK_API)), [20, 50, 50])
        self.assertEqual(len(net.to(src.KICK_TOKEN)), 1)

    def test_wrong_keys_are_explained(self):
        net = Net(("POST", src.KICK_TOKEN, ok("", 401)))
        with self.assertRaisesRegex(NotifyError, "KICK_CLIENT_ID"):
            run(make(net, **self.KEYS).resolve(n.parse_target("kick", "xqc")))

    def test_a_rejected_token_is_replaced_once(self):
        tokens = iter(["OLD", "NEW"])
        net = Net(("POST", src.KICK_TOKEN, lambda c: ok({"access_token": next(tokens), "expires_in": 3600})),
                  ("GET", src.KICK_API, lambda c: ok({"data": []}) if c.headers["Authorization"] == "Bearer NEW" else ok("", 401)))
        self.assertIn(("kick", "a"), run(make(net, **self.KEYS).poll([("kick", "a")])))


class KickWithoutKeys(unittest.TestCase):
    PAGE = {"slug": "xqc", "user": {"username": "xQc"}, "livestream": None}

    def test_adding(self):
        net = Net(("GET", src.KICK_SITE_API + "/xqc", ok(self.PAGE)))
        found = run(make(net).resolve(n.parse_target("kick", "xqc")))
        self.assertEqual(found.name, "xQc")

    def test_not_found(self):
        net = Net(("GET", src.KICK_SITE_API, ok("", 404)))
        with self.assertRaisesRegex(NotifyError, "couldn't find a Kick channel"):
            run(make(net).resolve(n.parse_target("kick", "nobody")))

    def test_blocked_says_how_to_fix_it(self):
        net = Net(("GET", src.KICK_SITE_API, ok("blocked", 403)))
        with self.assertRaisesRegex(NotifyError, "KICK_CLIENT_ID"):
            run(make(net).resolve(n.parse_target("kick", "xqc")))

    def test_polling_when_blocked_says_nothing(self):
        net = Net(("GET", src.KICK_SITE_API, ok("blocked", 403)))
        self.assertEqual(run(make(net).poll([("kick", "xqc")])), {})

    def test_polling_when_gone_says_nothing(self):
        net = Net(("GET", src.KICK_SITE_API, ok("", 404)))
        self.assertEqual(run(make(net).poll([("kick", "xqc")])), {})


class Together(unittest.TestCase):
    def test_one_service_being_down_does_not_stop_the_others(self):
        net = Net(("GET", src.YOUTUBE_FEED, OSError("down")), ("GET", src.TWITCH_BACKUP + "/uptime/", ok("shroud is offline")),
                  ("GET", src.KICK_SITE_API, ok("blocked", 403)))
        results = run(make(net).poll([("youtube", UC), ("twitch", "shroud"), ("kick", "xqc")]))
        self.assertEqual(list(results), [("twitch", "shroud")])

    def test_nothing_to_look_at(self):
        net = Net()
        self.assertEqual(run(make(net).poll([])), {})
        self.assertEqual(net.calls, [])

    def test_the_same_creator_asked_for_twice_is_looked_at_once(self):
        net = Net(("GET", src.TWITCH_BACKUP + "/uptime/", ok("x is offline")))
        run(make(net).poll([("twitch", "a"), ("twitch", "a")]))
        self.assertEqual(len(net.to(src.TWITCH_BACKUP + "/uptime/")), 1)

    def test_closing_without_using_the_network_is_fine(self):
        run(Sources(Keys()).close())


if __name__ == "__main__":
    unittest.main()
