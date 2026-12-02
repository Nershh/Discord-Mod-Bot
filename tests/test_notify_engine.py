import unittest
from datetime import datetime, timedelta, timezone

from modbot import notify_engine as n
from modbot.notify_engine import NotifyError, Status, Stream, TargetError, Video

UC = "UCabcdefghijklmnopqrstuv"  # a channel ID: UC + 22 characters
NOW = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)


def video(vid, age_hours=1, title="T"):
    return Video(id=vid.ljust(11, "x")[:11], title=title, url=n.watch_url(vid.ljust(11, "x")[:11]), published=NOW - timedelta(hours=age_hours))


def live(stream_id="s1", **extra):
    return Stream(id=stream_id, title="Playing", url="https://example.test/live", name="Cool", **extra)


class Targets(unittest.TestCase):
    def test_youtube_forms(self):
        yt = lambda text: n.parse_target("youtube", text)  # noqa: E731
        self.assertEqual(yt(UC), n.Target("youtube", "id", UC))
        self.assertEqual(yt(f"https://www.youtube.com/channel/{UC}"), n.Target("youtube", "id", UC))
        self.assertEqual(yt(f"youtube.com/channel/{UC}/videos"), n.Target("youtube", "id", UC))
        self.assertEqual(yt("@mkbhd"), n.Target("youtube", "handle", "mkbhd"))
        self.assertEqual(yt("mkbhd"), n.Target("youtube", "handle", "mkbhd"))
        self.assertEqual(yt("https://www.youtube.com/@mkbhd"), n.Target("youtube", "handle", "mkbhd"))
        self.assertEqual(yt("<https://m.youtube.com/@Some.Name/streams>"), n.Target("youtube", "handle", "Some.Name"))
        self.assertEqual(yt("https://www.youtube.com/c/OldName"), n.Target("youtube", "custom", "OldName"))
        self.assertEqual(yt("https://www.youtube.com/user/legacy"), n.Target("youtube", "user", "legacy"))
        self.assertEqual(yt("  @mkbhd  "), n.Target("youtube", "handle", "mkbhd"))

    def test_youtube_refusals(self):
        for text, word in (
            ("https://www.youtube.com/watch?v=abcdefghijk", "video"),
            ("https://youtu.be/abcdefghijk", "YouTube"),
            ("https://www.youtube.com/shorts/abcdefghijk", "video"),
            ("https://www.youtube.com/playlist?list=PL123", "playlist"),
            ("https://twitch.tv/shroud", "YouTube"),
            ("https://www.youtube.com/", "channel"),
            ("https://www.youtube.com/feed/subscriptions", "video"),
            ("a", "doesn't look"),
            ("two words", "doesn't look"),
            ("", "Tell me"),
            ("   ", "Tell me"),
            (None, "Tell me"),
        ):
            with self.assertRaises(TargetError, msg=text) as caught:
                n.parse_target("youtube", text)
            self.assertIn(word, str(caught.exception), text)

    def test_twitch_forms(self):
        tw = lambda text: n.parse_target("twitch", text)  # noqa: E731
        self.assertEqual(tw("Shroud"), n.Target("twitch", "login", "shroud"))
        self.assertEqual(tw("@Shroud"), n.Target("twitch", "login", "shroud"))
        self.assertEqual(tw("https://www.twitch.tv/Shroud"), n.Target("twitch", "login", "shroud"))
        self.assertEqual(tw("twitch.tv/shroud/videos"), n.Target("twitch", "login", "shroud"))
        self.assertEqual(tw("<https://m.twitch.tv/some_name>"), n.Target("twitch", "login", "some_name"))

    def test_twitch_refusals(self):
        for text in ("https://kick.com/xqc", "https://www.twitch.tv/", "https://twitch.tv/directory", "directory",
                     "has space", "x" * 26, "bad-dash", "!!", ""):
            with self.assertRaises(TargetError, msg=text):
                n.parse_target("twitch", text)

    def test_kick_forms(self):
        kk = lambda text: n.parse_target("kick", text)  # noqa: E731
        self.assertEqual(kk("xQc"), n.Target("kick", "slug", "xqc"))
        self.assertEqual(kk("https://kick.com/XQC"), n.Target("kick", "slug", "xqc"))
        self.assertEqual(kk("kick.com/some_name"), n.Target("kick", "slug", "some-name"))  # Kick writes _ as -
        self.assertEqual(kk("some-name"), n.Target("kick", "slug", "some-name"))

    def test_kick_refusals(self):
        for text in ("https://twitch.tv/x", "https://kick.com/", "has space", "a" * 41, "categories", ""):
            with self.assertRaises(TargetError, msg=text):
                n.parse_target("kick", text)

    def test_an_unknown_platform_is_refused(self):
        with self.assertRaises(TargetError):
            n.parse_target("tiktok", "someone")

    def test_a_link_to_another_site_is_never_followed_anywhere(self):
        # nothing typed is ever used as an address; only checked names are
        for platform in n.PLATFORMS:
            with self.assertRaises(TargetError):
                n.parse_target(platform, "http://169.254.169.254/latest/meta-data")
            with self.assertRaises(TargetError):
                n.parse_target(platform, "https://evil.example/@someone")

    def test_target_errors_are_notify_errors(self):
        self.assertTrue(issubclass(TargetError, NotifyError))


class Remembering(unittest.TestCase):
    def feed(self):
        return n.new_feed("youtube", UC, "Cool")

    def seeded(self, videos=(), stream=None):
        feed = self.feed()
        self.assertEqual(n.advance(feed, Status(name="Cool", videos=list(videos), live=stream), NOW), [])
        return feed

    def test_the_first_look_announces_nothing_even_if_there_is_news(self):
        feed = self.feed()
        events = n.advance(feed, Status(name="Cool", videos=[video("a"), video("b")], live=live("s1")), NOW)
        self.assertEqual(events, [])
        self.assertTrue(feed["seeded"])
        self.assertEqual(feed["live_id"], "s1")

    def test_a_new_video_is_announced_once(self):
        feed = self.seeded([video("old")])
        status = Status(videos=[video("new", 1), video("old", 30)])
        events = n.advance(feed, status, NOW)
        self.assertEqual([(e.kind, e.video.id) for e in events], [("upload", video("new").id)])
        self.assertEqual(n.advance(feed, status, NOW), [])

    def test_videos_are_announced_oldest_first(self):
        feed = self.seeded()
        events = n.advance(feed, Status(videos=[video("c", 1), video("b", 2), video("a", 3)]), NOW)
        self.assertEqual([e.video.id[0] for e in events], ["a", "b", "c"])

    def test_at_most_three_at_once_the_newest(self):
        feed = self.seeded()
        videos = [video(chr(ord("a") + i), i + 1) for i in range(6)]  # f is the oldest, a the newest
        events = n.advance(feed, Status(videos=videos), NOW)
        self.assertEqual([e.video.id[0] for e in events], ["c", "b", "a"])
        self.assertEqual(n.advance(feed, Status(videos=videos), NOW), [])  # the other three are not announced later either

    def test_a_video_that_is_not_recent_is_remembered_but_not_announced(self):
        feed = self.seeded()
        old = video("old", age_hours=24 * 4)
        self.assertEqual(n.advance(feed, Status(videos=[old]), NOW), [])
        self.assertIn(old.id, feed["seen"])
        fresh = video("new", age_hours=24 * 2)
        self.assertEqual(len(n.advance(feed, Status(videos=[fresh, old]), NOW)), 1)

    def test_a_video_with_no_date_counts_as_new(self):
        feed = self.seeded()
        undated = Video(id="undated_vid", title="t", url="u", published=None)
        self.assertEqual(len(n.advance(feed, Status(videos=[undated]), NOW)), 1)

    def test_a_new_stream_is_announced_once(self):
        feed = self.seeded()
        events = n.advance(feed, Status(live=live("s1")), NOW)
        self.assertEqual([(e.kind, e.stream.id) for e in events], [("live", "s1")])
        self.assertEqual(n.advance(feed, Status(live=live("s1")), NOW), [])
        self.assertEqual(n.advance(feed, Status(live=live("s1")), NOW), [])

    def test_a_stream_already_on_when_following_began_is_not_announced(self):
        feed = self.seeded(stream=live("s1"))
        self.assertEqual(n.advance(feed, Status(live=live("s1")), NOW), [])

    def test_a_dropped_connection_that_comes_back_is_not_announced_again(self):
        feed = self.seeded()
        n.advance(feed, Status(live=live("s1")), NOW)
        self.assertEqual(n.advance(feed, Status(live=None), NOW), [])  # one look says offline ...
        self.assertEqual(n.advance(feed, Status(live=live("s1")), NOW), [])  # ... and it is back: same stream

    def test_a_stream_that_really_ended_is_announced_when_the_next_one_starts(self):
        feed = self.seeded()
        n.advance(feed, Status(live=live("s1")), NOW)
        for _ in range(n.OFFLINE_POLLS):
            n.advance(feed, Status(live=None), NOW)
        self.assertIsNone(feed["live_id"])
        events = n.advance(feed, Status(live=live("s1")), NOW)  # same id (some services reuse it): still a new session
        self.assertEqual(len(events), 1)

    def test_a_different_stream_is_announced_straight_away(self):
        feed = self.seeded()
        n.advance(feed, Status(live=live("s1")), NOW)
        self.assertEqual(len(n.advance(feed, Status(live=live("s2")), NOW)), 1)

    def test_being_live_resets_the_offline_count(self):
        feed = self.seeded()
        n.advance(feed, Status(live=live("s1")), NOW)
        n.advance(feed, Status(live=None), NOW)
        n.advance(feed, Status(live=live("s1")), NOW)
        n.advance(feed, Status(live=None), NOW)  # only one in a row: still the same stream
        self.assertEqual(feed["live_id"], "s1")

    def test_a_live_check_that_failed_at_the_start_does_not_count_as_live(self):
        feed = self.feed()
        n.advance(feed, Status(name="Cool", live=live("s1"), live_known=False), NOW)
        self.assertIsNone(feed["live_id"])
        self.assertNotIn("s1", feed["seen"])

    def test_a_failed_live_check_changes_nothing(self):
        feed = self.seeded()
        n.advance(feed, Status(live=live("s1")), NOW)
        for _ in range(5):
            self.assertEqual(n.advance(feed, Status(live=None, live_known=False), NOW), [])
        self.assertEqual(feed["live_id"], "s1")
        self.assertEqual(n.advance(feed, Status(live=live("s1")), NOW), [])

    def test_the_video_of_a_stream_is_not_announced_as_an_upload(self):
        feed = self.seeded()
        stream_video = video("stream")
        events = n.advance(feed, Status(live=live(stream_video.id), videos=[stream_video]), NOW)
        self.assertEqual([e.kind for e in events], ["live"])
        # and after it ends it is still just an old video
        for _ in range(3):
            self.assertEqual(n.advance(feed, Status(live=None, videos=[stream_video]), NOW), [])

    def test_a_live_and_a_new_video_at_once_are_both_announced(self):
        feed = self.seeded()
        events = n.advance(feed, Status(live=live("s9"), videos=[video("fresh")]), NOW)
        self.assertEqual([e.kind for e in events], ["live", "upload"])

    def test_the_name_is_kept_up_to_date_but_never_blanked(self):
        feed = self.seeded()
        n.advance(feed, Status(name="New Name"), NOW)
        self.assertEqual(feed["name"], "New Name")
        n.advance(feed, Status(name=""), NOW)
        self.assertEqual(feed["name"], "New Name")

    def test_only_the_newest_videos_are_remembered(self):
        feed = self.seeded()
        for number in range(n.MAX_SEEN + 15):
            n.advance(feed, Status(videos=[video(f"v{number:03d}", 1)]), NOW)
        self.assertEqual(len(feed["seen"]), n.MAX_SEEN)
        self.assertEqual(feed["seen"][-1], video(f"v{n.MAX_SEEN + 14:03d}").id)
        self.assertNotIn(video("v000").id, feed["seen"])

    def test_seeding_keeps_the_newest_videos_when_there_are_too_many(self):
        videos = [video(f"v{number:03d}", number + 1) for number in range(n.MAX_SEEN + 10)]  # v000 is the newest
        feed = self.seeded(videos)
        self.assertIn(videos[0].id, feed["seen"])
        self.assertNotIn(videos[-1].id, feed["seen"])

    def test_a_post_that_failed_is_tried_again(self):
        feed = self.seeded()
        stream_events = n.advance(feed, Status(live=live("s1")), NOW)
        n.retract(feed, stream_events[0])
        self.assertEqual(len(n.advance(feed, Status(live=live("s1")), NOW)), 1)
        upload_events = n.advance(feed, Status(videos=[video("new")]), NOW)
        n.retract(feed, upload_events[0])
        self.assertEqual(len(n.advance(feed, Status(videos=[video("new")]), NOW)), 1)

    def test_retracting_something_older_does_not_undo_a_newer_stream(self):
        feed = self.seeded()
        first = n.advance(feed, Status(live=live("s1")), NOW)[0]
        n.advance(feed, Status(live=live("s2")), NOW)
        n.retract(feed, first)
        self.assertEqual(feed["live_id"], "s2")

    def test_finding_and_naming_feeds(self):
        feed = self.feed()
        config = {"feeds": [feed]}
        self.assertIs(n.find_feed(config, "youtube", UC), feed)
        self.assertIsNone(n.find_feed(config, "twitch", UC))
        self.assertIsNone(n.find_feed({}, "youtube", UC))
        self.assertEqual(n.feed_id("twitch", "x"), "twitch:x")
        self.assertEqual(n.feed_url(n.new_feed("twitch", "shroud", "Shroud")), "https://www.twitch.tv/shroud")
        self.assertEqual(n.feed_url(n.new_feed("kick", "xqc", "xQc")), "https://kick.com/xqc")
        self.assertEqual(n.feed_url(feed), f"https://www.youtube.com/channel/{UC}")
        self.assertIn("Cool", n.feed_label(feed))
        self.assertIn("YouTube", n.feed_label(feed))


RSS = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
 <title>Cool Channel</title>
 <author><name>Cool Channel</name></author>
 <entry>
  <id>yt:video:abcdefghijk</id><yt:videoId>abcdefghijk</yt:videoId><yt:channelId>{UC}</yt:channelId>
  <title>First video</title>
  <link rel="alternate" href="https://evil.example/not-this"/>
  <published>2026-10-12T10:00:00+00:00</published>
  <media:group><media:title>First video</media:title>
   <media:thumbnail url="https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg" width="480" height="360"/></media:group>
 </entry>
 <entry>
  <yt:videoId>lmnopqrstuv</yt:videoId><title>Second &amp; last</title><published>2026-10-11T10:00:00Z</published>
 </entry>
 <entry><yt:videoId>bad id!</yt:videoId><title>Broken</title></entry>
</feed>"""


class YouTubeReading(unittest.TestCase):
    def test_the_upload_feed(self):
        status = n.parse_youtube_feed(RSS)
        self.assertEqual(status.name, "Cool Channel")
        self.assertEqual([v.id for v in status.videos], ["abcdefghijk", "lmnopqrstuv"])  # newest first, the broken one skipped
        first, second = status.videos
        self.assertEqual((first.title, second.title), ("First video", "Second & last"))
        self.assertEqual(first.url, "https://www.youtube.com/watch?v=abcdefghijk")  # built here, never taken from the feed
        self.assertEqual(first.thumbnail, "https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg")
        self.assertEqual(second.thumbnail, "")
        self.assertEqual(first.published, datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(second.published, datetime(2026, 10, 11, 10, 0, tzinfo=timezone.utc))

    def test_a_feed_with_no_videos(self):
        status = n.parse_youtube_feed('<feed xmlns="http://www.w3.org/2005/Atom"><title>Empty</title></feed>')
        self.assertEqual((status.name, status.videos), ("Empty", []))

    def test_something_that_is_not_xml_is_an_error(self):
        for text in ("", "not xml", "<feed>", "<html><body>Blocked</body>"):
            with self.assertRaises(NotifyError, msg=text):
                n.parse_youtube_feed(text)

    def test_channel_id_from_a_channel_page(self):
        pages = [
            f'<link rel="canonical" href="https://www.youtube.com/channel/{UC}">',
            f'<meta itemprop="channelId" content="{UC}">',
            f'<meta itemprop="identifier" content="{UC}">',
            f'<link rel="alternate" type="application/rss+xml" title="RSS" href="https://www.youtube.com/feeds/videos.xml?channel_id={UC}">',
            f'..."externalId":"{UC}","x":1...',
        ]
        for page in pages:
            self.assertEqual(n.parse_youtube_channel_id(page), UC, page)

    def test_the_canonical_channel_beats_a_recommended_one(self):
        other = "UCzzzzzzzzzzzzzzzzzzzzzz"
        page = f'..."externalId":"{other}"... <link rel="canonical" href="https://www.youtube.com/channel/{UC}">'
        self.assertEqual(n.parse_youtube_channel_id(page), UC)

    def test_a_page_without_a_channel(self):
        for page in ("", "<html></html>", '"externalId":"UCshort"'):
            self.assertIsNone(n.parse_youtube_channel_id(page))

    def test_a_live_page(self):
        page = (
            '<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghijk">'
            '<meta property="og:title" content="Live &amp; kicking">'
            '..."isLiveNow":true...'
        )
        stream = n.parse_youtube_live_page(page, "Cool")
        self.assertEqual((stream.id, stream.title, stream.name), ("abcdefghijk", "Live & kicking", "Cool"))
        self.assertEqual(stream.url, "https://www.youtube.com/watch?v=abcdefghijk")
        self.assertTrue(stream.thumbnail.startswith("https://i.ytimg.com/vi/abcdefghijk/"))

    def test_a_page_that_is_not_live(self):
        canonical = '<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghijk">'
        for page in (
            canonical + '"isLiveNow":false',  # an old broadcast
            canonical,
            f'<link rel="canonical" href="https://www.youtube.com/channel/{UC}">"isLiveNow":true',  # the channel page
            "",
        ):
            self.assertIsNone(n.parse_youtube_live_page(page), page)

    def test_the_api_answer_for_videos(self):
        payload = {"items": [
            {"id": "abcdefghijk", "snippet": {"liveBroadcastContent": "live", "channelId": UC, "title": "Now", "channelTitle": "Cool",
                                              "publishedAt": "2026-10-12T11:00:00Z",
                                              "thumbnails": {"medium": {"url": "m"}, "high": {"url": "h"}}}},
            {"id": "lmnopqrstuv", "snippet": {"liveBroadcastContent": "none", "channelId": UC, "title": "Old"}},
            {"id": "bad", "snippet": {"liveBroadcastContent": "live", "channelId": UC}},
            {"id": "wxyzabcdefg", "snippet": {"liveBroadcastContent": "live", "channelId": UC, "title": "Second live"}},
            "junk", {"id": "qqqqqqqqqqq"}, {"snippet": None},
        ]}
        streams = n.parse_youtube_videos(payload)
        self.assertEqual(list(streams), [UC])
        self.assertEqual((streams[UC].id, streams[UC].title, streams[UC].name, streams[UC].thumbnail), ("abcdefghijk", "Now", "Cool", "h"))

    def test_the_api_answer_when_nothing_is_live_or_is_garbage(self):
        for payload in ({"items": []}, {}, None, [], "x", {"items": "x"}):
            self.assertEqual(n.parse_youtube_videos(payload), {})

    def test_looking_a_name_up_through_the_api(self):
        self.assertEqual(n.parse_youtube_handle({"items": [{"id": UC}]}), UC)
        for payload in ({"items": []}, {"items": [{"id": "nope"}]}, {}, None, {"items": [5]}):
            self.assertIsNone(n.parse_youtube_handle(payload))


class TwitchReading(unittest.TestCase):
    def test_who_is_live(self):
        payload = {"data": [
            {"id": "123", "user_login": "Shroud", "user_name": "shroud", "game_name": "Valorant", "type": "live",
             "title": "Ranked", "viewer_count": 5000, "started_at": "2026-10-12T10:00:00Z",
             "thumbnail_url": "https://static-cdn.jtvnw.net/previews-ttv/live_user_shroud-{width}x{height}.jpg"},
            {"id": "9", "user_login": "broken", "type": ""},
            {"user_login": "", "type": "live"}, "junk",
        ]}
        streams = n.parse_twitch_streams(payload)
        self.assertEqual(list(streams), ["shroud"])
        s = streams["shroud"]
        self.assertEqual((s.id, s.title, s.game, s.viewers, s.name), ("123", "Ranked", "Valorant", 5000, "shroud"))
        self.assertEqual(s.url, "https://www.twitch.tv/shroud")
        self.assertTrue(s.thumbnail.endswith("live_user_shroud-1280x720.jpg"))
        self.assertEqual(s.started, datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc))

    def test_nobody_live_or_garbage(self):
        for payload in ({"data": []}, {}, None, [], "x", {"data": "x"}):
            self.assertEqual(n.parse_twitch_streams(payload), {})

    def test_users(self):
        payload = {"data": [{"login": "shroud", "display_name": "Shroud"}, {"login": "x"}, {"display_name": "nobody"}, 5]}
        self.assertEqual(n.parse_twitch_users(payload), {"shroud": "Shroud", "x": "x"})
        self.assertEqual(n.parse_twitch_users(None), {})

    def test_the_free_checkers_words(self):
        live = ("3 hours, 12 minutes", "1 minute", "45 seconds", "2 days, 1 hour", "  10 minutes  ", "1 week")
        for text in live:
            self.assertEqual(n.classify_uptime(text), "live", text)
        for text in ("shroud is offline", "Shroud IS OFFLINE"):
            self.assertEqual(n.classify_uptime(text), "offline", text)
        for text in ("A user with the name nobody could not be found.", "User does not exist", "channel not found"):
            self.assertEqual(n.classify_uptime(text), "missing", text)
        for text in ("", "Error: rate limited", "<html>blocked</html>", "hours", None):
            self.assertEqual(n.classify_uptime(text), "unknown", text)


class KickReading(unittest.TestCase):
    def test_the_official_answer(self):
        payload = {"message": "OK", "data": [
            {"slug": "XQC", "stream_title": "Chatting", "category": {"name": "Just Chatting"},
             "stream": {"is_live": True, "start_time": "2026-10-12T09:00:00Z", "viewer_count": 900, "thumbnail": "https://t/x.jpg"}},
            {"slug": "quiet", "stream": {"is_live": False}},
            {"slug": "nostream"},
            {"nothing": 1}, "junk",
        ]}
        found = n.parse_kick_channels(payload)
        self.assertEqual(sorted(found), ["nostream", "quiet", "xqc"])
        s = found["xqc"].live
        self.assertEqual((s.id, s.title, s.game, s.viewers, s.url), ("2026-10-12T09:00:00Z", "Chatting", "Just Chatting", 900, "https://kick.com/xqc"))
        self.assertIsNone(found["quiet"].live)
        self.assertIsNone(found["nostream"].live)

    def test_garbage(self):
        for payload in (None, [], {}, {"data": None}, "x"):
            self.assertEqual(n.parse_kick_channels(payload), {})

    def test_the_websites_answer(self):
        payload = {"slug": "xqc", "user": {"username": "xQc"}, "livestream": {
            "id": 77, "session_title": "Games", "viewer_count": 12, "created_at": "2026-10-12T09:00:00Z",
            "categories": [{"name": "Gaming"}], "thumbnail": {"url": "https://t/y.jpg"}}}
        status = n.parse_kick_page_api(payload, "xqc")
        self.assertEqual(status.name, "xQc")
        self.assertEqual((status.live.id, status.live.title, status.live.game, status.live.viewers), ("77", "Games", "Gaming", 12))
        self.assertEqual(status.live.thumbnail, "https://t/y.jpg")

    def test_the_websites_answer_when_offline_or_odd(self):
        self.assertIsNone(n.parse_kick_page_api({"slug": "xqc", "livestream": None}, "xqc").live)
        self.assertEqual(n.parse_kick_page_api({"livestream": None}, "xqc").name, "xqc")
        status = n.parse_kick_page_api({"livestream": {"categories": "x", "thumbnail": 5}}, "xqc")
        self.assertIsNotNone(status.live)
        with self.assertRaises(NotifyError):
            n.parse_kick_page_api("nope", "xqc")


class Times(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual(n.parse_time("2026-10-12T10:00:00Z"), datetime(2026, 10, 12, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(n.parse_time("2026-10-12T10:00:00+02:00").utcoffset(), timedelta(hours=2))
        self.assertEqual(n.parse_time("2026-10-12T10:00:00").tzinfo, timezone.utc)  # no zone: taken as UTC
        for bad in (None, "", "  ", "yesterday", 5):
            self.assertIsNone(n.parse_time(bad))


if __name__ == "__main__":
    unittest.main()
