"""Fewer slash-command slots: folds many small top-level commands into a few bigger ones.

Discord lets a bot have 100 top-level slash commands, and a command with subcommands costs only one of them. So
instead of `/rob`, `/duel` and `/heist` taking three slots each, they live inside `/casino` (`/casino rob person`,
`/casino duel tictactoe`, `/casino heist start`). The code of every command stays in its own file; this table only
says where it shows up in Discord's menu. It is applied once when the bot starts, before the commands are sent to
Discord.

The everyday and important commands (moderation, `/setup`, `/help`, `/music`, `/balance`, `/daily`, `/work`, ...)
stay top-level on purpose.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from discord import app_commands

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Fold:
    into: str  # the command everything below moves into (made here when no cog owns it)
    members: tuple[str, ...]  # top-level commands that become subcommands (or subgroups) of `into`
    description: str = ""  # only used when `into` has to be made


FOLDS: tuple[Fold, ...] = (
    # The money games: /casino already holds the gambling games; the other games that play for coins join it.
    Fold("casino", ("rob", "duel", "heist")),
    # Going out for coins and items.
    Fold("gather", ("fish", "mine", "hunt"), "Go fishing, mining or hunting for things to sell"),
    # Staff: the one-time setup commands of the features live under /config (all need Manage Server).
    Fold(
        "config",
        (
            "logging", "voicelog", "membercount", "reports", "starboard", "counting",
            "welcome", "verification", "warnconfig", "selfroles", "notify",
            "netban", "modmail", "appeals",
        ),
    ),
    # Staff: the server shop's admin tools sit next to the other economy settings.
    Fold("economy", ("shopadmin",)),
)


def apply_folds(tree: app_commands.CommandTree, folds: tuple[Fold, ...] = FOLDS) -> list[str]:
    """Move each member command into its group. Returns a description of anything that could not be moved."""
    problems: list[str] = []
    for fold in folds:
        target = tree.get_command(fold.into)
        if target is None:
            target = app_commands.Group(name=fold.into, description=fold.description, guild_only=True)
            tree.add_command(target)
        elif not isinstance(target, app_commands.Group):
            problems.append(f"/{fold.into} is a single command, so nothing can be moved into it")
            continue
        for name in fold.members:
            if target.get_command(name) is not None:
                continue  # moved there already (folding is done in two rounds, see ModBot.setup_hook)
            member = tree.get_command(name)
            if member is None:
                problems.append(f"/{name} was not found, so it was not moved into /{fold.into}")
                continue
            try:
                tree.remove_command(name)
                target.add_command(member)
            except (ValueError, app_commands.CommandAlreadyRegistered) as error:
                tree.add_command(member)  # put it back where it was rather than lose it
                problems.append(f"/{name} could not be moved into /{fold.into}: {error}")
    for problem in problems:
        log.error("Command layout: %s", problem)
    return problems


def find_command(tree: app_commands.CommandTree, name: str) -> app_commands.Command | app_commands.Group | None:
    """A top-level command by name, or a folded one by its own name (`voicelog` is found inside `/config`)."""
    top = tree.get_command(name)
    if top is not None:
        return top
    for fold in FOLDS:
        if name in fold.members:
            parent = tree.get_command(fold.into)
            if isinstance(parent, app_commands.Group):
                return parent.get_command(name)
    return None
