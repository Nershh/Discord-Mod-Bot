from __future__ import annotations

import re
from datetime import datetime
from typing import Callable, Sequence, TypeVar

import discord
from discord import app_commands

F = TypeVar("F", bound=Callable)

# Discord's hard limit for member timeouts.
MAX_TIMEOUT_SECONDS = 28 * 24 * 60 * 60
# Sanity cap so absurd input can never overflow the database.
MAX_DURATION_SECONDS = 10 * 365 * 24 * 60 * 60

DEFAULT_REASON = "No reason provided"

COLOR_INFO = 0x5865F2
COLOR_SUCCESS = 0x2ECC71
COLOR_WARN = 0xF1C40F
COLOR_DANGER = 0xE74C3C
COLOR_NEUTRAL = 0x95A5A6


class ModError(app_commands.AppCommandError):
    """An expected, user-facing failure. The message is shown to whoever ran the command."""


# --------------------------------------------------------------------------- durations

_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DURATION_PART = re.compile(r"(\d+)([smhdw])")
_DURATION_FULL = re.compile(r"(?:\d+[smhdw])+")


def parse_duration(text: str) -> int | None:
    """Parse '30m', '2h30m', '1w2d', '90s' into seconds. A bare number means minutes.

    Returns None when the text isn't a valid, positive duration.
    """
    cleaned = re.sub(r"[\s,]+", "", text.strip().lower())
    if not cleaned:
        return None
    if cleaned.isdigit():
        total = int(cleaned) * 60
    elif _DURATION_FULL.fullmatch(cleaned):
        total = sum(int(n) * _UNIT_SECONDS[unit] for n, unit in _DURATION_PART.findall(cleaned))
    else:
        return None
    return total if total > 0 else None


def format_duration(seconds: int | float) -> str:
    """Turn 93784 into '1d 2h 3m' (at most three units, largest first)."""
    seconds = int(seconds)
    if seconds <= 0:
        return "0s"
    parts: list[str] = []
    for suffix, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        quantity, seconds = divmod(seconds, size)
        if quantity:
            parts.append(f"{quantity}{suffix}")
    return " ".join(parts[:3])


def require_duration(text: str, maximum: int = MAX_DURATION_SECONDS) -> int:
    seconds = parse_duration(text)
    if seconds is None:
        raise ModError("I couldn't read that duration. Try something like `30m`, `2h`, `1d` or `1w2d`.")
    if seconds > maximum:
        raise ModError(f"That's too long. The maximum here is {format_duration(maximum)}.")
    return seconds


# --------------------------------------------------------------------------- small helpers


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))] + suffix


def ts(value: int | float | datetime, style: str = "f") -> str:
    """Discord timestamp markup, rendered in each viewer's own timezone."""
    if isinstance(value, datetime):
        value = value.timestamp()
    return f"<t:{int(value)}:{style}>"


async def try_dm(user: discord.abc.Snowflake, embed: discord.Embed) -> bool:
    """Send a DM, returning False if the user has DMs closed."""
    send = getattr(user, "send", None)
    if send is None:
        return False
    try:
        await send(embed=embed)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False


# --------------------------------------------------------------------------- permissions


def guarded(permission: str, bot_perms: Sequence[str] | None = None) -> Callable[[F], F]:
    """Top-level command guard: guild only, hidden from people without `permission`, and enforced
    at runtime. `bot_perms` are the permissions the bot itself needs in the channel: omit it to
    require the same permission, or pass `()` when the command never calls Discord."""
    needed_by_bot = (permission,) if bot_perms is None else tuple(bot_perms)

    def decorator(func: F) -> F:
        if needed_by_bot:
            func = app_commands.checks.bot_has_permissions(**{p: True for p in needed_by_bot})(func)
        func = app_commands.checks.has_permissions(**{permission: True})(func)
        func = app_commands.default_permissions(**{permission: True})(func)
        func = app_commands.guild_only()(func)
        return func

    return decorator


def guarded_sub(permission: str, bot_perms: Sequence[str] | None = None) -> Callable[[F], F]:
    """Same runtime checks as `guarded`, for subcommands (visibility is set on the group)."""
    needed_by_bot = (permission,) if bot_perms is None else tuple(bot_perms)

    def decorator(func: F) -> F:
        if needed_by_bot:
            func = app_commands.checks.bot_has_permissions(**{p: True for p in needed_by_bot})(func)
        func = app_commands.checks.has_permissions(**{permission: True})(func)
        return func

    return decorator


def hierarchy_error(
    guild: discord.Guild,
    moderator: discord.Member,
    target: discord.Member | discord.User,
    *,
    bot_acts: bool = True,
) -> str | None:
    """Return a human-readable reason the moderator can't act on target, or None if it's fine.

    `bot_acts=False` skips the check against the bot's own role, for actions (like warnings)
    that never make Discord change anything about the member.
    """
    if target.id == moderator.id:
        return "You can't do that to yourself."
    if target.id == guild.me.id:
        return "I can't do that to myself."
    if target.id == guild.owner_id:
        return "You can't moderate the server owner."
    if isinstance(target, discord.Member):
        if moderator.id != guild.owner_id and target.top_role >= moderator.top_role:
            return "That member's highest role is equal to or above yours."
        if bot_acts and target.top_role >= guild.me.top_role:
            return "That member's highest role is equal to or above mine, so I can't act on them. Move my role higher."
    return None


def ensure_actionable(
    interaction: discord.Interaction, target: discord.Member | discord.User, *, bot_acts: bool = True
) -> None:
    problem = hierarchy_error(interaction.guild, interaction.user, target, bot_acts=bot_acts)
    if problem:
        raise ModError(problem)


def role_error(guild: discord.Guild, moderator: discord.Member, role: discord.Role) -> str | None:
    if role.is_default():
        return "You can't manage the @everyone role."
    if role.managed:
        return "That role is managed by an integration and can't be assigned manually."
    if moderator.id != guild.owner_id and role >= moderator.top_role:
        return "That role is equal to or above your highest role."
    if role >= guild.me.top_role:
        return "That role is equal to or above my highest role. Move my role higher."
    return None


def require_postable(channel: discord.abc.GuildChannel, *, embeds: bool = True) -> None:
    """Raise a ModError unless the bot can see the channel and post (with embeds) in it.

    Used when saving a log/welcome/report channel, so a typo in permissions is caught while the
    admin is still looking at the command instead of silently never posting.
    """
    permissions = channel.permissions_for(channel.guild.me)
    needed = [("View Channel", permissions.view_channel), ("Send Messages", permissions.send_messages)]
    if embeds:
        needed.append(("Embed Links", permissions.embed_links))
    missing = [label for label, allowed in needed if not allowed]
    if missing:
        raise ModError(
            f"I'm missing **{', '.join(missing)}** in {channel.mention}. "
            "Fix that channel's permissions for my role and try again."
        )
