"""Pure logic for the verification gate (no Discord objects, so it is easy to unit test).

How the gate works, in one paragraph: everybody who is already in the server is given the Member role
first. Only then does the bot take "View Channels" away from @everyone and give it to Member, so a
member is never locked out. New members see only the #verify channel until they press the button.
"""

from __future__ import annotations

from typing import Collection, Mapping, Sequence

GATE_KEY = "gate"  # where the gate's state is stored (kv_config)
STATES_ACTIVE = ("granting", "on")

# How many members get the role per round, and when to stop trying because nothing works at all.
BATCH_SIZE = 40
GIVE_UP_AFTER = 5

# Permissions the gate sets for @everyone on a channel that has to stay visible to people who haven't verified.
KEEP_VISIBLE: dict[str, bool] = {"view_channel": True, "read_message_history": True}
# The verify channel is also read-only, so unverified accounts can't chat or spam in it.
VERIFY_CHANNEL: dict[str, bool] = {
    **KEEP_VISIBLE,
    "send_messages": False,
    "add_reactions": False,
    "create_public_threads": False,
    "create_private_threads": False,
}

Tri = bool | None  # a permission overwrite value: allowed, denied, or "not set"


def gate_active(state: Mapping | None) -> bool:
    """True while the gate is being switched on or is on."""
    return bool(state) and state.get("state") in STATES_ACTIVE


def needs_grant(*, has_role: bool, is_bot: bool, joined_at: float | None, started_at: float) -> bool:
    """Should the initial hand-out give this member the Member role?

    Everyone who was already in the server when the gate was switched on is let through, so nobody is
    locked out. Humans who joined after that moment have to press the button. Bots are always let through
    (an admin had to add them).
    """
    if has_role:
        return False
    if is_bot:
        return True
    if joined_at is None:
        return True  # unknown join date: better to let someone through than to lock them out
    return joined_at <= started_at


def pick_batch(candidates: Sequence[int], skip: Collection[int], size: int = BATCH_SIZE) -> list[int]:
    """The next few member IDs to hand the role to, leaving out the ones that already failed."""
    batch: list[int] = []
    for user_id in candidates:
        if user_id in skip:
            continue
        batch.append(user_id)
        if len(batch) >= size:
            break
    return batch


def should_give_up(successes: int, failures: int, limit: int = GIVE_UP_AFTER) -> bool:
    """True when handing out the role plainly doesn't work: several failures and not one success."""
    return successes == 0 and failures >= limit


def remember_original(saved: Mapping[str, Tri] | None, current: Mapping[str, Tri]) -> dict[str, Tri]:
    """The values to put back when the gate is switched off.

    The first snapshot wins. Applying the gate twice must never record the gate's own changes as if
    they were the original settings.
    """
    return dict(saved) if saved is not None else dict(current)


def restore_values(
    saved: Mapping[str, Tri], applied: Mapping[str, Tri], current: Mapping[str, Tri]
) -> dict[str, Tri]:
    """What to write back on 'off': each setting the gate changed, but only if nobody has changed it again.

    A setting that no longer holds the value the gate gave it was changed by an admin since, and is left alone.
    """
    return {name: value for name, value in saved.items() if current.get(name) == applied.get(name)}


def applied_for(saved: Mapping[str, Tri], wanted: Mapping[str, bool]) -> dict[str, bool]:
    """The values the gate sets, limited to the permissions that were saved (the ones the bot is able to set)."""
    return {name: wanted[name] for name in saved if name in wanted}


def eta_text(remaining: int, seconds_each: float = 1.0) -> str:
    """A rough 'about N minutes' for handing out the role (Discord allows about one change per second)."""
    seconds = int(remaining * seconds_each)
    if seconds < 60:
        return "under a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} minute{'s' if minutes != 1 else ''}"
    return f"about {round(minutes / 60, 1):g} hours"
