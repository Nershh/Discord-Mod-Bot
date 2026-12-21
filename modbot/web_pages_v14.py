"""The dashboard pieces that came with version 14: the "newer version on GitHub" card of the Update page and the notice on the Overview.
Like web_pages.py, everything here takes plain data and returns text, and every piece of text goes through `tag()`."""

from __future__ import annotations

from dataclasses import dataclass

from . import update_check as check
from . import update_engine as engine
from .web_engine import Markup, tag
from .web_pages import hidden_csrf, when


@dataclass
class ReleaseView:
    enabled: bool  # UPDATE_CHECK_REPO holds a repository
    typed: bool  # something is in UPDATE_CHECK_REPO (even if it isn't a repository name)
    repo: str
    running: str  # the version that is running
    result: check.Result | None = None


def _link(text: str, url: str, cls: str = "btn quiet") -> Markup:
    return tag("a", text, href=url, cls=cls, target="_blank", rel="noopener noreferrer")


def state(view: ReleaseView) -> str:
    """One word for what the check found: off, bad-repo, waiting, error, newer, same, ahead."""
    if not view.enabled:
        return "bad-repo" if view.typed else "off"
    result = view.result
    if result is None:
        return "waiting"
    if result.release is None:
        return "error"
    release = result.release
    if check.is_newer(release, view.running):
        return "newer"
    if release.version and engine.version_key(release.version) == engine.version_key(view.running):
        return "same"
    return "ahead"


def release_card(view: ReleaseView, csrf: str) -> Markup:
    kind = state(view)
    running = engine.show_version(view.running)
    again = tag("form", hidden_csrf(csrf), tag("button", "Check again", cls="quiet", type_="submit"), method="post", action="/update/check", cls="inline-form")
    heading = tag("h2", "🔔 Newest version on GitHub")
    if kind == "off":
        return tag("div", heading, tag("p", "The bot can look on GitHub for a newer version and tell you here. Add a line like ", tag("code", "UPDATE_CHECK_REPO=yourname/yourrepo"),
                                       " to the .env file and restart the bot. It only looks; it never downloads or installs anything by itself.", cls="muted"), cls="card")
    if kind == "bad-repo":
        return tag("div", heading, tag("p", "UPDATE_CHECK_REPO doesn't look like a GitHub repository. Write it as ", tag("code", "yourname/yourrepo"), ".", cls="muted"), cls="card")
    if kind == "waiting":
        return tag("div", heading, tag("p", f"Looking at {view.repo} … reload this page in a few seconds.", cls="muted"), again, cls="card")
    result = view.result
    assert result is not None
    checked = tag("p", f"Looked at github.com/{view.repo} {when(result.checked_at)}.", cls="faint small")
    if kind == "error":
        return tag("div", heading, tag("div", result.error, cls="notice warn", role="alert"), checked, again, cls="card")
    release = result.release
    assert release is not None
    shown = engine.show_version(release.version) if release.version else release.tag
    title = f"{release.name} ({release.tag})" if release.name and release.name != release.tag else release.tag
    if kind == "newer":
        buttons = [_link("Open the release page", release.url, "btn")] if release.url else []
        if release.zip_url:
            buttons.append(_link(f"Download {release.zip_name}", release.zip_url))
        return tag("div", heading,
                   tag("div", f"🎉 {shown} is out. You are running {running}.", cls="notice ok", role="status"),
                   tag("p", tag("strong", title), tag("span", f" · {when(release.published)}" if release.published else "", cls="muted")),
                   tag("p", release.notes + ("…" if len(release.notes) >= check.NOTES_LIMIT else ""), cls="muted") if release.notes else "",
                   tag("div", *buttons, cls="actions") if buttons else "",
                   tag("p", "Download the zip in your browser, then drop it in the box below. It is checked before anything changes, "
                            "and you see what is in it before you install.", cls="help"),
                   checked, again, cls="card")
    if kind == "same":
        line = f"✅ You are up to date: {running} is the newest release."
    else:
        line = (f"You are running {running}, which is newer than the newest release on GitHub ({shown}). "
                "That happens when the numbers you publish releases under aren't the numbers of this bot.")
    return tag("div", heading, tag("p", line), checked, again, cls="card")


def release_notice(view: ReleaseView) -> Markup | str:
    """A line for the top of the Overview, only when a newer version is out."""
    if state(view) != "newer" or view.result is None or view.result.release is None:
        return ""
    release = view.result.release
    shown = engine.show_version(release.version) if release.version else release.tag
    return tag("div", f"🔔 {shown} is out on GitHub (you have {engine.show_version(view.running)}). ", tag("a", "See the Update page", href="/update"),
               cls="notice ok", role="status")
