"""The bot's rotating status text ("Watching ...") that changes every few seconds, with messages typed in on the website.

Nothing here talks to Discord. `normalize` reads what is saved, `parse_messages` reads what was typed into the form, and `render`
fills in the little placeholders ({servers}, {members}, {time})."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

STATUS_KEY = "status"  # in the key/value table, under server 0 (it belongs to the bot, not to a server)
DEFAULT_TEXT = "the server · /help"
DEFAULT_KIND = "watching"
MIN_SECONDS = 10  # Discord allows about 5 changes per 20 seconds; one every 10 seconds is well inside that
MAX_SECONDS = 3600
DEFAULT_SECONDS = 10
MAX_MESSAGES = 20
MAX_LENGTH = 100  # Discord cuts it at 128; the words "Watching " go in front

KINDS = (("watching", "Watching"), ("playing", "Playing"), ("listening", "Listening to"), ("competing", "Competing in"))
PLACEHOLDERS = (("{servers}", "how many servers the bot is in"), ("{members}", "how many people are in them all"), ("{time}", "the time where the bot runs, like 3:45 PM"))


class StatusError(ValueError):
    """What the person typed can't be used; the text says why, in words they can act on."""


@dataclass
class StatusConfig:
    enabled: bool = False
    kind: str = DEFAULT_KIND
    seconds: int = DEFAULT_SECONDS
    messages: list[str] = field(default_factory=list)

    @property
    def rotating(self) -> bool:
        return self.enabled and bool(self.messages)

    def to_json(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "kind": self.kind, "seconds": self.seconds, "messages": list(self.messages)}


def kind_word(kind: str) -> str:
    return next((word for key, word in KINDS if key == kind), "Watching")


def normalize(raw: Any) -> StatusConfig:
    """Whatever is saved, made safe: wrong types, a bad kind or a too-quick change time never get through."""
    if not isinstance(raw, dict):
        return StatusConfig()
    kind = raw.get("kind") if raw.get("kind") in {k for k, _ in KINDS} else DEFAULT_KIND
    try:
        seconds = int(raw.get("seconds", DEFAULT_SECONDS))
    except (TypeError, ValueError):
        seconds = DEFAULT_SECONDS
    seconds = max(MIN_SECONDS, min(MAX_SECONDS, seconds))
    messages = [str(m).strip() for m in raw.get("messages", []) if isinstance(m, str) and str(m).strip()][:MAX_MESSAGES] if isinstance(raw.get("messages"), list) else []
    return StatusConfig(bool(raw.get("enabled")), kind, seconds, [m[:MAX_LENGTH] for m in messages])


def parse_messages(text: str) -> list[str]:
    """One message per line. Empty lines are skipped; too many or too long ones are refused with a sentence that says which."""
    lines = [line.strip() for line in text.replace("\r", "").split("\n")]
    lines = [line for line in lines if line]
    if len(lines) > MAX_MESSAGES:
        raise StatusError(f"That's {len(lines)} messages. The most is {MAX_MESSAGES}; take some out.")
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LENGTH:
            raise StatusError(f"Message {number} is {len(line)} characters long. The most is {MAX_LENGTH}.")
    return lines


def parse_seconds(text: str) -> int:
    try:
        seconds = int(str(text).strip())
    except ValueError:
        raise StatusError("How often it changes: type a whole number of seconds, like 10.") from None
    if seconds < MIN_SECONDS:
        raise StatusError(f"How often it changes: at least {MIN_SECONDS} seconds. Discord only lets a bot change its status about 5 times every 20 seconds.")
    if seconds > MAX_SECONDS:
        raise StatusError(f"How often it changes: at most {MAX_SECONDS} seconds (one hour).")
    return seconds


def render(template: str, *, servers: int, members: int, clock: str) -> str:
    """Fills in {servers}, {members} and {time}. Anything else in curly brackets is left exactly as typed (nothing can go wrong with it)."""
    return template.replace("{servers}", f"{servers:,}").replace("{members}", f"{members:,}").replace("{time}", clock)[:128]


def unknown_placeholders(messages: Iterable[str]) -> list[str]:
    """Words in {curly brackets} that aren't one of the three, so the page can warn about a typo."""
    import re

    known = {p for p, _ in PLACEHOLDERS}
    found = {m for line in messages for m in re.findall(r"\{[^{}\s]{1,20}\}", line)}
    return sorted(found - known)


def current_text(config: StatusConfig, step: int) -> str | None:
    """The template shown at this step of the rotation (None when the status is not rotating)."""
    if not config.rotating:
        return None
    return config.messages[step % len(config.messages)]
