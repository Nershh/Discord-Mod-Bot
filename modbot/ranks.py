"""The server's staff ranks and the two special roles, as `/setup` created (or adopted) them.

Everything is remembered in the same "setup" record `/setup` keeps, so these helpers only read it:
Staff < Admin < Owner are the ranks, "AutoMod Bypass" lets someone skip AutoMod, and "No Embeds/GIFs" is a role
staff hand out by hand to stop someone posting embeds, link previews, GIFs and uploads.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Iterable, Mapping, Sequence, TypeVar

import discord

if TYPE_CHECKING:
    from .database import Database

R = TypeVar("R")  # a Role (anything with a `position`)

SETUP_KEY = "setup"

STAFF_ROLE_NAME = "Staff"
ADMIN_ROLE_NAME = "Admin"
OWNER_ROLE_NAME = "Owner"
BYPASS_ROLE_NAME = "AutoMod Bypass"
NO_EMBEDS_ROLE_NAME = "No Embeds/GIFs"

STAFF_KEY = "staff_role_id"
ADMIN_KEY = "admin_role_id"
OWNER_KEY = "owner_role_id"
BYPASS_KEY = "bypass_role_id"
NO_EMBEDS_KEY = "no_embeds_role_id"

RANK_KEYS = (STAFF_KEY, ADMIN_KEY, OWNER_KEY)  # lowest to highest

# What each rank can do. Discord only lets a bot hand out permissions it holds itself, so a role only ever gets the
# ones from its list that the bot has (`role_permissions` leaves the rest out, and /setup says which).
#   Owner  = Administrator, which includes everything.
#   Admin  = every permission except Administrator.
#   Staff  = the basic moderation tools (no banning, no managing the server).
#   Member = what a normal member needs to see the channels and chat.
STAFF_PERMISSIONS = (
    "view_audit_log",
    "manage_messages",
    "manage_threads",
    "manage_nicknames",
    "kick_members",
    "moderate_members",  # timeouts
    "mute_members",
    "deafen_members",
    "move_members",
)
MEMBER_PERMISSIONS = (
    "view_channel",
    "send_messages",
    "send_messages_in_threads",
    "read_message_history",
    "add_reactions",
    "embed_links",
    "attach_files",
    "external_emojis",
    "external_stickers",
    "use_application_commands",
    "connect",
    "speak",
    "use_voice_activation",
    "change_nickname",
)


def every_permission() -> tuple[str, ...]:
    """Every permission Discord has, by name (read from the library, so new ones are included)."""
    return tuple(name for name, on in discord.Permissions.all() if on)


def admin_permissions() -> tuple[str, ...]:
    return tuple(name for name in every_permission() if name != "administrator")


def owner_permissions() -> tuple[str, ...]:
    return every_permission()


# What the No Embeds/GIFs role is stopped from doing in every channel.
NO_EMBEDS_DENIED = ("embed_links", "attach_files")


async def _state(db: "Database", guild_id: int) -> dict:
    return await db.get_json(guild_id, SETUP_KEY) or {}


async def rank_roles(db: "Database", guild: discord.Guild) -> list[discord.Role]:
    """Staff, Admin and Owner (whichever of them exist), lowest first."""
    state = await _state(db, guild.id)
    roles = [guild.get_role(state.get(key) or 0) for key in RANK_KEYS]
    return [role for role in roles if role is not None]


async def is_staff(db: "Database", member: discord.abc.User) -> bool:
    """Staff, Admin or Owner, or someone who runs the server (Administrator / Manage Server)."""
    if not isinstance(member, discord.Member):
        return False
    permissions = member.guild_permissions
    if permissions.administrator or permissions.manage_guild:
        return True
    state = await _state(db, member.guild.id)
    ranks = {state.get(key) for key in RANK_KEYS} - {None}
    return any(role.id in ranks for role in member.roles)


async def exempt_role_ids(db: "Database", guild_id: int) -> set[int]:
    """Roles AutoMod never acts on: the three ranks and AutoMod Bypass."""
    state = await _state(db, guild_id)
    return {state[key] for key in (*RANK_KEYS, BYPASS_KEY) if state.get(key)}


async def protected_role_ids(db: "Database", guild_id: int) -> set[int]:
    """Roles the self-role menu must never hand out: the ranks, AutoMod Bypass and No Embeds/GIFs."""
    state = await _state(db, guild_id)
    return {state[key] for key in (*RANK_KEYS, BYPASS_KEY, NO_EMBEDS_KEY) if state.get(key)}


def role_permissions(guild: discord.Guild, names: tuple[str, ...]) -> discord.Permissions:
    """A permission set holding only the named permissions the bot has itself (Discord refuses the rest)."""
    mine = guild.me.guild_permissions
    return discord.Permissions(**{name: True for name in names if getattr(mine, name, False)})


def missing_permissions(guild: discord.Guild, names: tuple[str, ...]) -> list[str]:
    mine = guild.me.guild_permissions
    return [name.replace("_", " ").title() for name in names if not getattr(mine, name, False)]


# --------------------------------------------------------------------------- where the roles sit in the list


def rank_key(role: object) -> tuple[int, int]:
    """Sorts roles the way Discord does: a higher position is higher; with equal positions the older role (smaller id) is."""
    return (role.position, -role.id)  # type: ignore[attr-defined]


async def highest_own_role(guild: discord.Guild, fresh: Mapping[int, discord.Role]) -> discord.Role | None:
    """The bot's highest role, with its position as Discord reports it (`fresh` is a {id: role} dict just fetched).

    The bot's own roles are the ones it remembers having, the ones Discord says it has (a member lookup), and the
    role Discord made for it when it joined, so one stale source can't hide its real rank.
    """
    ids = {role.id for role in guild.me.roles}
    try:
        ids |= {role.id for role in (await guild.fetch_member(guild.me.id)).roles}
    except discord.HTTPException:
        pass  # what the bot remembers will do
    ids |= {
        role.id
        for role in fresh.values()
        if role.managed and getattr(getattr(role, "tags", None), "bot_id", None) == guild.me.id
    }
    mine = [fresh[role_id] for role_id in ids if role_id in fresh and not fresh[role_id].is_default()]
    return max(mine, key=rank_key) if mine else None


async def cannot_hand_out(guild: discord.Guild, role: discord.Role | None) -> bool:
    """True if the bot can't give `role` to people (it is a bot's own role, or sits at or above the bot's highest role).

    The bot's own list of roles can be out of date, above all for roles it made a moment ago, so when that list says
    "too high" Discord is asked for the real positions before the answer is "no".
    """
    if role is None or role.is_default() or role.managed:
        return True
    if not role >= guild.me.top_role:
        return False
    try:
        fresh = {r.id: r for r in await guild.fetch_roles()}
    except discord.HTTPException:
        return True
    top = await highest_own_role(guild, fresh)
    if role.id not in fresh or top is None:
        return True
    return rank_key(fresh[role.id]) >= rank_key(top)


def plan_role_order(movable: Sequence[R], head: Iterable[R | None], tail: Iterable[R | None]) -> list[R]:
    """The new top-to-bottom order of the roles the bot is allowed to move.

    `movable` is every such role, top to bottom. The `head` roles (in the order given) go first, the `tail` roles
    (in the order given) go last, and everything else stays between them in the order it already had. Roles that
    aren't in `movable` (the bot can't move them) are ignored.
    """
    allowed = set(movable)
    first: list[R] = []
    for role in head:
        if role is not None and role in allowed and role not in first:
            first.append(role)
    last: list[R] = []
    for role in tail:
        if role is not None and role in allowed and role not in first and role not in last:
            last.append(role)
    taken = set(first) | set(last)
    return [*first, *(role for role in movable if role not in taken), *last]


def new_positions(plan: Sequence[R], ceiling: int | None = None, *, renumber: bool = False) -> dict[R, int]:
    """{role: new position} for the roles in `plan` (top to bottom) that have to move, using the places they hold now.

    The roles just swap places among themselves, so every other role in the server stays exactly where it is.
    If two of them share a place (or one sits level with `ceiling`, the position of the bot's own highest role, which
    nothing can be moved up to), they are numbered afresh, counting down from just under `ceiling`. `renumber=True`
    does that numbering even when the places are fine (a second try with different numbers).
    The result is ordered lowest place first.
    """
    slots = sorted((role.position for role in plan), reverse=True)  # type: ignore[attr-defined]
    reaches_the_ceiling = ceiling is not None and bool(slots) and slots[0] >= ceiling  # a place nothing can be moved to
    if renumber or len(set(slots)) != len(slots) or reaches_the_ceiling:
        top = ceiling - 1 if ceiling is not None and ceiling - 1 >= len(plan) else len(plan)
        slots = list(range(top, top - len(plan), -1))
    changes = {role: slot for role, slot in zip(plan, slots) if role.position != slot}  # type: ignore[attr-defined]
    # Lowest place first, the way discord.py itself sends role moves.
    return dict(sorted(changes.items(), key=lambda item: item[1]))
