"""Who owns the bot (the person that messages like the weekly error report and the login alerts are sent to)."""

from __future__ import annotations

import discord


async def find_owner(bot) -> discord.User | None:
    """The owner of the bot's application (the owner of the team when it belongs to one); None when Discord can't be asked."""
    try:
        info = await bot.application_info()
    except discord.HTTPException:
        return None
    team = getattr(info, "team", None)
    return team.owner if team and getattr(team, "owner", None) else info.owner
