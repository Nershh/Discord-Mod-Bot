"""Which slash commands can be used outside the servers the bot is in.

`/translate` (with its right-click menu) and `/remind` work in private messages with the bot. When "User Install" is switched
on for the application in the Discord Developer Portal, people can also add them to their own account and use them in any
server or group chat. Every other command needs the bot to be in the server, so it is marked "servers only" then: without that
mark Discord would offer it to people who added the bot to their account, where it can't work.
"""

from __future__ import annotations

import discord
from discord import app_commands

ANYWHERE_SLASH = ("translate", "remind")
ANYWHERE_MENUS = ("Translate",)


def set_install_places(tree: app_commands.CommandTree, *, user_install: bool) -> None:
    """Write onto the commands where they may be used. Only for global registration (Discord refuses it for single servers)."""
    anywhere = [command for command in tree.get_commands(type=discord.AppCommandType.chat_input) if command.name in ANYWHERE_SLASH]
    anywhere += [menu for menu in tree.get_commands(type=discord.AppCommandType.message) if menu.name in ANYWHERE_MENUS]
    for command in anywhere:
        command.guild_only = False
        command.allowed_contexts = app_commands.AppCommandContext(guild=True, dm_channel=True, private_channel=user_install)
        command.allowed_installs = app_commands.AppInstallationType(guild=True, user=user_install)
    if not user_install:
        return
    for kind in (discord.AppCommandType.chat_input, discord.AppCommandType.message, discord.AppCommandType.user):
        for command in tree.get_commands(type=kind):
            if command not in anywhere:
                command.allowed_installs = app_commands.AppInstallationType(guild=True, user=False)


def home_guild_id(bot: object, interaction: discord.Interaction) -> int:
    """The server whose data a command should use: 0 in private messages and in servers the bot has not joined."""
    guild = interaction.guild
    if guild is None:
        return 0
    lookup = getattr(bot, "get_guild", None)
    if lookup is not None and lookup(guild.id) is None:
        return 0
    return guild.id
