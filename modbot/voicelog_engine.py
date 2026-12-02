"""Pure logic for the voice log (no Discord objects, so it is easy to unit test).

The voice log writes one line to its own channel whenever somebody joins, leaves or moves between voice channels,
gets muted or deafened (by a moderator, or by themselves), starts streaming or turns the camera on or off.

Discord reports a change in somebody's voice state as a "before" and an "after". `diff` turns the pair into events.
Moves, disconnects and server mutes done by a moderator also appear in the audit log a moment later, which is the only
place that says *who* did it. `Hints` remembers those audit entries for a few seconds so the matching event can name
the moderator.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

VOICELOG_KEY = "voicelog"  # kv_config: {"channel_id": ..., "disabled": [...]}

# What the log can be told to leave out (see /config voicelog toggle). Everything is on to begin with.
CATEGORIES: dict[str, str] = {
    "movement": "Joining, leaving and moving between voice channels",
    "moderator": "Moderators muting, deafening, moving or disconnecting people",
    "self": "People muting or deafening themselves",
    "streams": "Going live (screen share) and turning the camera on or off",
}

MATCH_WINDOW_SECONDS = 10.0  # an audit entry only counts for events this close to it
MAX_HINTS = 200

# (voice state field, event when it turns on, event when it turns off), in the order they are reported
FLAGS: tuple[tuple[str, str, str], ...] = (
    ("mute", "server_mute", "server_unmute"),
    ("deaf", "server_deaf", "server_undeaf"),
    ("self_mute", "self_mute", "self_unmute"),
    ("self_deaf", "self_deaf", "self_undeaf"),
    ("stream", "stream_on", "stream_off"),
    ("video", "camera_on", "camera_off"),
)

CATEGORY_OF_KIND: dict[str, str] = {
    "join": "movement",
    "leave": "movement",
    "move": "movement",
    "server_mute": "moderator",
    "server_unmute": "moderator",
    "server_deaf": "moderator",
    "server_undeaf": "moderator",
    "self_mute": "self",
    "self_unmute": "self",
    "self_deaf": "self",
    "self_undeaf": "self",
    "stream_on": "streams",
    "stream_off": "streams",
    "camera_on": "streams",
    "camera_off": "streams",
}

# Events a moderator can cause, so the log waits a moment to see whether the audit log names someone.
MAYBE_BY_A_MODERATOR = frozenset({"leave", "move", "server_mute", "server_unmute", "server_deaf", "server_undeaf"})


@dataclass(frozen=True, slots=True)
class VoiceView:
    """The parts of one member's voice state that the log cares about."""

    channel_id: int | None = None
    mute: bool = False  # muted by a moderator ("server mute")
    deaf: bool = False  # deafened by a moderator
    self_mute: bool = False
    self_deaf: bool = False
    stream: bool = False
    video: bool = False

    @classmethod
    def of(cls, state: Any) -> "VoiceView":
        """From a discord.VoiceState (or anything shaped like one)."""
        channel = getattr(state, "channel", None)
        return cls(
            channel_id=getattr(channel, "id", None),
            mute=bool(getattr(state, "mute", False)),
            deaf=bool(getattr(state, "deaf", False)),
            self_mute=bool(getattr(state, "self_mute", False)),
            self_deaf=bool(getattr(state, "self_deaf", False)),
            stream=bool(getattr(state, "self_stream", False)),
            video=bool(getattr(state, "self_video", False)),
        )

    def tags(self) -> list[str]:
        """How the member is when they arrive, for example ["muted", "deafened"]."""
        found = []
        if self.mute or self.self_mute:
            found.append("muted")
        if self.deaf or self.self_deaf:
            found.append("deafened")
        if self.stream:
            found.append("streaming")
        if self.video:
            found.append("camera on")
        return found


@dataclass(frozen=True, slots=True)
class VoiceEvent:
    kind: str
    before: int | None = None  # the channel they were in
    after: int | None = None  # the channel they are in now

    @property
    def category(self) -> str:
        return CATEGORY_OF_KIND[self.kind]


def diff(before: VoiceView, after: VoiceView) -> list[VoiceEvent]:
    """What changed between two voice states, as events (empty when nothing worth logging changed)."""
    if before.channel_id != after.channel_id:
        if before.channel_id is None:
            return [VoiceEvent("join", None, after.channel_id)]
        if after.channel_id is None:
            return [VoiceEvent("leave", before.channel_id, None)]
        return [VoiceEvent("move", before.channel_id, after.channel_id)]
    if after.channel_id is None:
        return []  # not in voice before or after: nothing to say
    events = []
    for field_name, turned_on, turned_off in FLAGS:
        was, now = getattr(before, field_name), getattr(after, field_name)
        if was != now:
            events.append(VoiceEvent(turned_on if now else turned_off, after.channel_id, after.channel_id))
    # Deafening yourself usually mutes you as well in the same moment: one line is enough.
    kinds = {event.kind for event in events}
    for both, redundant in (("self_deaf", "self_mute"), ("self_undeaf", "self_unmute")):
        if both in kinds and redundant in kinds:
            events = [event for event in events if event.kind != redundant]
    return events


# --------------------------------------------------------------------------- who did it (from the audit log)


@dataclass(slots=True)
class Hint:
    kind: str  # an event kind, or "move" / "leave" for a moderator's move or disconnect
    by: int | None
    at: float
    target: int | None = None  # the member (mutes and deafens say who; moves and disconnects don't)
    channel_id: int | None = None  # where a moderator moved people to
    left: int = 1  # how many members this audit entry still covers


@dataclass
class Hints:
    """Audit-log entries seen in the last few seconds, waiting for the voice event they belong to."""

    clock: Callable[[], float] = time.monotonic
    window: float = MATCH_WINDOW_SECONDS
    _by_guild: dict[int, list[Hint]] = field(default_factory=dict)

    def add(
        self,
        guild_id: int,
        kind: str,
        by: int | None,
        *,
        target: int | None = None,
        channel_id: int | None = None,
        count: int = 1,
    ) -> None:
        now = self.clock()
        kept = [hint for hint in self._by_guild.get(guild_id, []) if now - hint.at <= self.window and hint.left > 0]
        kept.append(Hint(kind, by, now, target, channel_id, max(1, count)))
        self._by_guild[guild_id] = kept[-MAX_HINTS:]

    def claim(
        self, guild_id: int, kind: str, *, target: int | None = None, channel_id: int | None = None
    ) -> Hint | None:
        """The oldest fresh hint that fits this event (each hint can be claimed as many times as it covers members)."""
        now = self.clock()
        hints = self._by_guild.get(guild_id, [])
        for hint in hints:
            if hint.kind != kind or hint.left <= 0 or now - hint.at > self.window:
                continue
            if hint.target is not None and hint.target != target:
                continue
            if hint.channel_id is not None and hint.channel_id != channel_id:
                continue
            hint.left -= 1
            if hint.left <= 0:
                hints.remove(hint)
            return hint
        return None


# --------------------------------------------------------------------------- the words

_TITLES: dict[str, tuple[str, str]] = {
    # kind: (title, what happened; {who} {before} {after} are filled in)
    "join": ("🔊 Joined voice", "{who} joined {after}"),
    "leave": ("🔇 Left voice", "{who} left {before}"),
    "move": ("🔀 Moved voice", "{who} moved from {before} to {after}"),
    "server_mute": ("🤐 Server muted", "{who} was muted by a moderator in {after}"),
    "server_unmute": ("🗣️ Server unmuted", "{who} was unmuted by a moderator in {after}"),
    "server_deaf": ("🙉 Server deafened", "{who} was deafened by a moderator in {after}"),
    "server_undeaf": ("👂 Server undeafened", "{who} was undeafened by a moderator in {after}"),
    "self_mute": ("🎙️ Muted themselves", "{who} muted themselves in {after}"),
    "self_unmute": ("🎤 Unmuted themselves", "{who} unmuted themselves in {after}"),
    "self_deaf": ("🔕 Deafened themselves", "{who} deafened themselves in {after}"),
    "self_undeaf": ("🔔 Undeafened themselves", "{who} undeafened themselves in {after}"),
    "stream_on": ("📺 Started streaming", "{who} started sharing their screen in {after}"),
    "stream_off": ("⏹️ Stopped streaming", "{who} stopped sharing their screen in {after}"),
    "camera_on": ("📷 Camera on", "{who} turned their camera on in {after}"),
    "camera_off": ("📷 Camera off", "{who} turned their camera off in {after}"),
}


def describe(
    event: VoiceEvent,
    who: str,
    *,
    by: int | None = None,
    arrived_as: list[str] | None = None,
    show: Callable[[int | None], str] = lambda channel_id: f"<#{channel_id}>" if channel_id else "*a channel*",
) -> tuple[str, str]:
    """(title, text) for one event. `who` is a mention, `by` the moderator's id when the audit log named one."""
    if by is not None and event.kind == "move":
        title, template = "🚚 Moved by a moderator", "{who} was moved from {before} to {after}"
    elif by is not None and event.kind == "leave":
        title, template = "🔌 Disconnected by a moderator", "{who} was disconnected from {before}"
    else:
        title, template = _TITLES[event.kind]
    text = template.format(who=who, before=show(event.before), after=show(event.after))
    if by is not None:
        text += f"\nBy: <@{by}>"
    if event.kind == "join" and arrived_as:
        text += f" ({', '.join(arrived_as)})"
    return title, text


def category_for(event: VoiceEvent, by: int | None) -> str:
    """Which switch controls this event. A move or disconnect that a moderator did belongs with the moderator events."""
    if by is not None and event.kind in {"move", "leave"}:
        return "moderator"
    return event.category
