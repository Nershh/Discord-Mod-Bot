"""Live-alert rules with no Discord and no network code in them (so they are easy to test).

* turning what an admin types (a name, a link, an @handle) into something to look up
* reading what YouTube, Twitch and Kick answer
* deciding what is NEW since the last look, so nobody is told about the same stream or video twice
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote, urlparse

NOTIFY_KEY = "notify"  # where the settings live (kv_config)
ROLE_NAME = "🔔 Live Alerts"
ROLE_LABEL = "Live Alerts"
ROLE_EMOJI = "🔔"
ROLE_DESCRIPTION = "Get pinged when a followed creator goes live or uploads"

PLATFORMS = ("youtube", "twitch", "kick")
NAMES = {"youtube": "YouTube", "twitch": "Twitch", "kick": "Kick"}
ICONS = {"youtube": "▶️", "twitch": "🟣", "kick": "🟢"}
COLORS = {"youtube": 0xFF0000, "twitch": 0x9146FF, "kick": 0x53FC18}

MAX_FEEDS = 25  # creators one server can follow
MAX_SEEN = 30  # videos remembered per creator
OFFLINE_POLLS = 2  # looks in a row that must say "offline" before the next stream counts as a new one
MAX_NEW_PER_LOOK = 3  # at most this many new videos are announced at once
MAX_AGE = timedelta(days=3)  # a video older than this is never announced as "new"
STREAM_SAVED_SECONDS = 1800  # how long a Twitch title/game is reused (backup lookups only)


class NotifyError(Exception):
    """Something to tell the admin in plain words (not found, keys missing, service down)."""


class TargetError(NotifyError):
    """What they typed isn't a channel we can follow."""


# --------------------------------------------------------------------------- what they typed


@dataclass(frozen=True, slots=True)
class Target:
    platform: str
    kind: str  # "id" (YouTube channel ID), "handle", "custom", "user" (older YouTube names), "login" (Twitch), "slug" (Kick)
    value: str


_YT_ID = re.compile(r"^UC[\w-]{22}$")
_YT_NAME = re.compile(r"^[\w.\-]{3,60}$")
_TWITCH_LOGIN = re.compile(r"^[A-Za-z0-9_]{1,25}$")
_KICK_SLUG = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
_LINK = re.compile(r"^(?:https?://)?(?:[a-z0-9\-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#]|$)", re.I)
_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_TWITCH_HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}
_KICK_HOSTS = {"kick.com", "www.kick.com"}
_NOT_A_CHANNEL = {
    "directory", "videos", "settings", "downloads", "p", "search", "login", "signup", "turbo", "store", "jobs",
    "categories", "browse", "following", "popout", "embed", "u", "dashboard", "subscriptions", "clips", "about",
}


def _clean(text: str | None) -> str:
    return (text or "").strip().strip("<>").strip()


def _link_parts(text: str) -> tuple[str, list[str]] | None:
    """(host, path pieces) when the text is a web address (with or without https://); None for a plain name."""
    if not _LINK.match(text):
        return None
    parsed = urlparse(text if "://" in text else "https://" + text)
    return (parsed.hostname or "").lower(), [unquote(piece) for piece in parsed.path.split("/") if piece]


def parse_target(platform: str, text: str | None) -> Target:
    """Turn a name or link into a Target. Raises TargetError with a sentence to show the admin."""
    if platform not in PLATFORMS:
        raise TargetError("Pick YouTube, Twitch or Kick.")
    typed = _clean(text)
    if not typed:
        raise TargetError(f"Tell me which {NAMES[platform]} channel: its name or its link.")
    return {"youtube": _youtube, "twitch": _twitch, "kick": _kick}[platform](typed)


def _youtube(typed: str) -> Target:
    if _YT_ID.match(typed):
        return Target("youtube", "id", typed)
    link = _link_parts(typed)
    if link:
        host, parts = link
        if host not in _YT_HOSTS:
            raise TargetError("That isn't a YouTube link.")
        if not parts:
            raise TargetError("That link doesn't point at a channel. Send the channel's page link or its @name.")
        first = parts[0]
        if first == "channel" and len(parts) > 1 and _YT_ID.match(parts[1]):
            return Target("youtube", "id", parts[1])
        if first.startswith("@") and _YT_NAME.match(first[1:]):
            return Target("youtube", "handle", first[1:])
        if first in ("c", "user") and len(parts) > 1 and _YT_NAME.match(parts[1]):
            return Target("youtube", "custom" if first == "c" else "user", parts[1])
        if first in ("watch", "shorts", "live", "playlist", "embed", "results", "feed"):
            raise TargetError(
                "That's a link to a video or a playlist. Send the channel's page link, its @name or its channel ID instead."
            )
        raise TargetError("I couldn't find a YouTube channel in that link. Send the channel's page link or its @name.")
    name = typed[1:] if typed.startswith("@") else typed
    if _YT_NAME.match(name):
        return Target("youtube", "handle", name)
    raise TargetError("That doesn't look like a YouTube channel. Use its @name, its page link or its channel ID (starts with UC).")


def _twitch(typed: str) -> Target:
    name = typed
    link = _link_parts(typed)
    if link:
        host, parts = link
        if host not in _TWITCH_HOSTS:
            raise TargetError("That isn't a Twitch link.")
        if not parts:
            raise TargetError("That link doesn't point at a channel. Send the channel's name or its link.")
        name = parts[0]
    name = name.lstrip("@")
    if not _TWITCH_LOGIN.match(name) or name.lower() in _NOT_A_CHANNEL:
        raise TargetError("That doesn't look like a Twitch channel name. Use the name from twitch.tv/<name>.")
    return Target("twitch", "login", name.lower())


def _kick(typed: str) -> Target:
    name = typed
    link = _link_parts(typed)
    if link:
        host, parts = link
        if host not in _KICK_HOSTS:
            raise TargetError("That isn't a Kick link.")
        if not parts:
            raise TargetError("That link doesn't point at a channel. Send the channel's name or its link.")
        name = parts[0]
    name = name.lstrip("@")
    if not _KICK_SLUG.match(name) or name.lower() in _NOT_A_CHANNEL:
        raise TargetError("That doesn't look like a Kick channel name. Use the name from kick.com/<name>.")
    return Target("kick", "slug", name.lower().replace("_", "-"))


# --------------------------------------------------------------------------- what we learn about a creator


@dataclass(slots=True)
class Video:
    id: str
    title: str
    url: str
    published: datetime | None = None
    thumbnail: str = ""


@dataclass(slots=True)
class Stream:
    id: str  # tells two streams apart (Twitch's stream ID, YouTube's video ID, Kick's start time)
    title: str = ""
    url: str = ""
    name: str = ""
    game: str = ""
    viewers: int | None = None
    thumbnail: str = ""
    started: datetime | None = None


@dataclass(slots=True)
class Status:
    """Everything one look at a creator found."""

    name: str = ""
    live: Stream | None = None
    videos: list[Video] = field(default_factory=list)  # newest first
    live_known: bool = True  # False when the "are they live?" check itself failed (so it says nothing either way)


@dataclass(slots=True)
class Event:
    kind: str  # "live" or "upload"
    stream: Stream | None = None
    video: Video | None = None


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def feed_url(feed: dict[str, Any]) -> str:
    key = feed.get("key", "")
    return {
        "youtube": f"https://www.youtube.com/channel/{key}",
        "twitch": f"https://www.twitch.tv/{key}",
        "kick": f"https://kick.com/{key}",
    }.get(feed.get("platform"), "")


def feed_label(feed: dict[str, Any]) -> str:
    return f"{ICONS.get(feed.get('platform'), '•')} {feed.get('name') or feed.get('key')} · {NAMES.get(feed.get('platform'), '?')}"


def feed_id(platform: str, key: str) -> str:
    return f"{platform}:{key}"


# --------------------------------------------------------------------------- remembering what was announced


def new_feed(platform: str, key: str, name: str) -> dict[str, Any]:
    return {"platform": platform, "key": key, "name": name, "seeded": False, "seen": [], "live_id": None, "off": 0}


def find_feed(config: dict[str, Any], platform: str, key: str) -> dict[str, Any] | None:
    return next((f for f in config.get("feeds", []) if f.get("platform") == platform and f.get("key") == key), None)


def advance(feed: dict[str, Any], status: Status, now: datetime) -> list[Event]:
    """Take in a new look at a creator. Updates what is remembered in `feed` and returns what is worth announcing.

    The first look only remembers: nothing that already exists is announced. After that:
    * a stream is announced once; it counts as over only after OFFLINE_POLLS looks in a row say so, so a
      connection drop and reconnect isn't announced twice
    * a video is announced once, if it is recent, and never the video of a stream (that was the stream alert)
    """
    if status.name:
        feed["name"] = status.name
    seen: list[str] = feed.setdefault("seen", [])
    live = status.live if status.live_known else None
    if not feed.get("seeded"):
        feed["seeded"] = True
        feed["live_id"] = live.id if live else None
        feed["off"] = 0
        for video in reversed(status.videos):
            if video.id not in seen:
                seen.append(video.id)
        if live and live.id not in seen:
            seen.append(live.id)
        del seen[:-MAX_SEEN]
        return []

    events: list[Event] = []
    if status.live_known:
        if live is not None:
            feed["off"] = 0
            if feed.get("live_id") != live.id:
                feed["live_id"] = live.id
                events.append(Event("live", stream=live))
            if live.id not in seen:
                seen.append(live.id)
        elif feed.get("live_id") is not None:
            feed["off"] = int(feed.get("off") or 0) + 1
            if feed["off"] >= OFFLINE_POLLS:
                feed["live_id"], feed["off"] = None, 0

    fresh = [video for video in status.videos if video.id not in seen]
    for video in reversed(fresh):
        seen.append(video.id)
    del seen[:-MAX_SEEN]
    recent = [v for v in fresh if v.published is None or now - v.published <= MAX_AGE]
    recent.sort(key=lambda v: v.published or now)
    events += [Event("upload", video=video) for video in recent[-MAX_NEW_PER_LOOK:]]
    return events


def retract(feed: dict[str, Any], event: Event) -> None:
    """The announcement couldn't be posted: forget that it was made, so the next look tries again."""
    if event.kind == "live" and event.stream is not None and feed.get("live_id") == event.stream.id:
        feed["live_id"] = None
    if event.kind == "upload" and event.video is not None and event.video.id in feed.get("seen", []):
        feed["seen"].remove(event.video.id)


# --------------------------------------------------------------------------- YouTube

_ATOM, _YT, _MEDIA = "{http://www.w3.org/2005/Atom}", "{http://www.youtube.com/xml/schemas/2015}", "{http://search.yahoo.com/mrss/}"
_VIDEO_ID = re.compile(r"^[\w-]{11}$")


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def parse_youtube_feed(text: str) -> Status:
    """A channel's public upload feed (newest first)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise NotifyError("YouTube's answer wasn't readable.") from error
    videos: list[Video] = []
    for entry in root.findall(f"{_ATOM}entry"):
        video_id = (entry.findtext(f"{_YT}videoId") or "").strip()
        if not _VIDEO_ID.match(video_id):
            continue
        thumb = entry.find(f"{_MEDIA}group/{_MEDIA}thumbnail")
        videos.append(
            Video(
                id=video_id,
                title=(entry.findtext(f"{_ATOM}title") or "").strip(),
                url=watch_url(video_id),
                published=parse_time(entry.findtext(f"{_ATOM}published")),
                thumbnail=thumb.get("url", "") if thumb is not None else "",
            )
        )
    return Status(name=(root.findtext(f"{_ATOM}title") or "").strip(), videos=videos)


_CANONICAL_CHANNEL = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"')
_META_CHANNEL = re.compile(r'<meta itemprop="(?:channelId|identifier)" content="(UC[\w-]{22})"')
_RSS_CHANNEL = re.compile(r'rel="alternate" type="application/rss\+xml"[^>]*channel_id=(UC[\w-]{22})')
_EXTERNAL_ID = re.compile(r'"externalId":"(UC[\w-]{22})"')


def parse_youtube_channel_id(page: str) -> str | None:
    """The channel ID in a channel's web page (None when the page isn't a channel's)."""
    for pattern in (_CANONICAL_CHANNEL, _META_CHANNEL, _RSS_CHANNEL, _EXTERNAL_ID):
        found = pattern.search(page)
        if found:
            return found.group(1)
    return None


_CANONICAL_WATCH = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([\w-]{11})"')
_OG_TITLE = re.compile(r'<meta property="og:title" content="([^"]*)"')


def parse_youtube_live_page(page: str, channel_name: str = "") -> Stream | None:
    """A channel's /live page: a Stream when it is showing a broadcast that is on right now."""
    watching = _CANONICAL_WATCH.search(page)
    if not watching or '"isLiveNow":true' not in page:
        return None
    title = _OG_TITLE.search(page)
    video_id = watching.group(1)
    return Stream(
        id=video_id,
        title=html.unescape(title.group(1)) if title else "",
        url=watch_url(video_id),
        name=channel_name,
        thumbnail=f"https://i.ytimg.com/vi/{video_id}/hqdefault_live.jpg",
    )


def parse_youtube_videos(payload: Any) -> dict[str, Stream]:
    """The YouTube API's answer for some videos -> {channel ID: the stream that is on right now}."""
    streams: dict[str, Stream] = {}
    items = payload.get("items") if isinstance(payload, dict) else None
    for item in items if isinstance(items, list) else []:
        snippet = item.get("snippet") if isinstance(item, dict) else None
        if not isinstance(snippet, dict) or snippet.get("liveBroadcastContent") != "live":
            continue
        video_id, channel = str(item.get("id") or ""), str(snippet.get("channelId") or "")
        if not _VIDEO_ID.match(video_id) or not channel or channel in streams:
            continue
        thumbs = snippet.get("thumbnails") if isinstance(snippet.get("thumbnails"), dict) else {}
        best = thumbs.get("maxres") or thumbs.get("high") or thumbs.get("medium") or {}
        streams[channel] = Stream(
            id=video_id,
            title=str(snippet.get("title") or ""),
            url=watch_url(video_id),
            name=str(snippet.get("channelTitle") or ""),
            thumbnail=str(best.get("url") or "") if isinstance(best, dict) else "",
            started=parse_time(snippet.get("publishedAt")),
        )
    return streams


def parse_youtube_handle(payload: Any) -> str | None:
    """The YouTube API's answer when looking a channel up by name -> its channel ID."""
    items = payload.get("items") if isinstance(payload, dict) else None
    if isinstance(items, list) and items and isinstance(items[0], dict):
        found = str(items[0].get("id") or "")
        return found if _YT_ID.match(found) else None
    return None


# --------------------------------------------------------------------------- Twitch


def parse_twitch_streams(payload: Any) -> dict[str, Stream]:
    """Twitch's answer for "who is live among these?" -> {login: Stream}. Channels that aren't live are not in it."""
    streams: dict[str, Stream] = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or item.get("type") not in (None, "live"):
            continue
        login = str(item.get("user_login") or "").lower()
        if not login:
            continue
        thumb = str(item.get("thumbnail_url") or "").replace("{width}", "1280").replace("{height}", "720")
        viewers = item.get("viewer_count")
        streams[login] = Stream(
            id=str(item.get("id") or item.get("started_at") or "live"),
            title=str(item.get("title") or ""),
            url=f"https://www.twitch.tv/{login}",
            name=str(item.get("user_name") or login),
            game=str(item.get("game_name") or ""),
            viewers=viewers if isinstance(viewers, int) else None,
            thumbnail=thumb,
            started=parse_time(item.get("started_at")),
        )
    return streams


def parse_twitch_users(payload: Any) -> dict[str, str]:
    """Twitch's answer for "who are these people?" -> {login: the name as they write it}."""
    users: dict[str, str] = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict) and item.get("login"):
            users[str(item["login"]).lower()] = str(item.get("display_name") or item["login"])
    return users


_UPTIME = re.compile(r"^\s*\d+\s+(?:second|minute|hour|day|week|month|year)s?\b", re.I)


def classify_uptime(text: str) -> str:
    """The backup Twitch check answers in words. -> "live", "offline", "missing" or "unknown"."""
    cleaned = (text or "").strip()
    lowered = cleaned.lower()
    if _UPTIME.match(cleaned):
        return "live"
    if "offline" in lowered:
        return "offline"
    if "could not be found" in lowered or "does not exist" in lowered or "not found" in lowered:
        return "missing"
    return "unknown"


# --------------------------------------------------------------------------- Kick


def _kick_stream(slug: str, name: str, item: dict[str, Any]) -> Stream | None:
    stream = item.get("stream")
    if not isinstance(stream, dict) or not stream.get("is_live"):
        return None
    category = item.get("category") if isinstance(item.get("category"), dict) else {}
    viewers = stream.get("viewer_count")
    start = stream.get("start_time")
    return Stream(
        id=str(start or "live"),
        title=str(item.get("stream_title") or ""),
        url=f"https://kick.com/{slug}",
        name=name,
        game=str(category.get("name") or ""),
        viewers=viewers if isinstance(viewers, int) else None,
        thumbnail=str(stream.get("thumbnail") or ""),
        started=parse_time(start),
    )


def parse_kick_channels(payload: Any) -> dict[str, Status]:
    """Kick's official answer for some channels -> {slug: Status}. A channel that doesn't exist is not in it."""
    found: dict[str, Status] = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not item.get("slug"):
            continue
        slug = str(item["slug"]).lower()
        found[slug] = Status(name=slug, live=_kick_stream(slug, slug, item))
    return found


def parse_kick_page_api(payload: Any, slug: str) -> Status:
    """Kick's website answer for one channel (the backup way when there are no keys)."""
    if not isinstance(payload, dict):
        raise NotifyError("Kick's answer wasn't readable.")
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    name = str(user.get("username") or payload.get("slug") or slug)
    live = payload.get("livestream")
    stream = None
    if isinstance(live, dict):
        categories = live.get("categories") if isinstance(live.get("categories"), list) else []
        first = categories[0] if categories and isinstance(categories[0], dict) else {}
        thumb = live.get("thumbnail") if isinstance(live.get("thumbnail"), dict) else {}
        viewers = live.get("viewer_count")
        start = live.get("created_at") or live.get("start_time")
        stream = Stream(
            id=str(live.get("id") or start or "live"),
            title=str(live.get("session_title") or ""),
            url=f"https://kick.com/{slug}",
            name=name,
            game=str(first.get("name") or ""),
            viewers=viewers if isinstance(viewers, int) else None,
            thumbnail=str(thumb.get("url") or thumb.get("src") or ""),
            started=parse_time(start),
        )
    return Status(name=name, live=stream)
