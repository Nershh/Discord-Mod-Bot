"""Small helpers for telling one part of the bot that something happened in another part."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def quest_progress(bot: Any, guild_id: int, user_id: int, kind: str, amount: int = 1, channel_id: int | None = None) -> None:
    """Tell the daily quests that a member did something (`kind` is "work", "fish", "casino", ...).

    `channel_id` is where the member just did it, used when a finished quest needs announcing and the server has no
    economy channel.

    Fire and forget: the quests listen for it (see cogs/quests.py), and nothing here can ever break the command that
    called it.
    """
    try:
        bot.dispatch("quest_progress", guild_id, user_id, kind, amount, channel_id)
    except Exception:  # a missing listener or a stand-in bot must not matter
        log.debug("Couldn't pass on quest progress", exc_info=True)
