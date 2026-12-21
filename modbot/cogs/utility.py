from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..helpers import chunk_lines
from ..ui import send_paged
from ..utils import COLOR_INFO, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot


def _usage(command: app_commands.Command) -> str:
    parts = [f"/{command.qualified_name}"]
    for parameter in command.parameters:
        name = parameter.display_name
        parts.append(f"<{name}>" if parameter.required else f"[{name}]")
    return " ".join(parts)


def _visible_to(command: app_commands.Command | app_commands.Group, permissions: discord.Permissions) -> bool:
    """Hide commands the person couldn't use anyway (based on each command's default permissions)."""
    required = command.default_permissions
    return required is None or permissions.administrator or permissions.is_superset(required)


def commands_of(cog: commands.Cog, permissions: discord.Permissions) -> list[app_commands.Command]:
    """The commands one cog runs that this person can use. They are found through the command tree, because some commands of
    a cog are folded into another command's group (see command_folds.py); each leaf belongs to the cog that runs it."""
    found: list[app_commands.Command] = []
    tops = cog.bot.tree.get_commands(type=discord.AppCommandType.chat_input)
    for top in sorted(tops, key=lambda c: c.name):
        if not _visible_to(top, permissions):
            continue
        if isinstance(top, app_commands.Group):
            leaves = [c for c in top.walk_commands() if isinstance(c, app_commands.Command)]
        else:
            leaves = [top]
        found.extend(c for c in sorted(leaves, key=lambda c: c.qualified_name) if c.binding is cog)
    return found


def _line(command: app_commands.Command) -> str:
    return f"`{_usage(command)}`\n{command.description}"


def command_lines(cog: commands.Cog, permissions: discord.Permissions) -> list[str]:
    """The help lines for one cog."""
    return [_line(command) for command in commands_of(cog, permissions)]


# --------------------------------------------------------------------------- the categories of /help


@dataclass(frozen=True)
class Category:
    key: str
    emoji: str
    name: str
    about: str
    cogs: tuple[str, ...]


CATEGORIES: tuple[Category, ...] = (
    Category("economy", "🪙", "Economy", "Coins, jobs, shop, market and the lottery",
             ("Economy", "Shop", "Lottery", "Market", "Quests", "Pets")),
    Category("games", "🎲", "Games", "Casino, duels, trivia, words and bosses",
             ("Casino", "Duels", "Heists", "Bosses", "Wordle", "Trivia", "Brackets")),
    Category("levels", "⭐", "Levels and profile", "XP, ranks, your card and the weekly recap", ("XP", "Profile", "Weekly")),
    Category("music", "🎵", "Music", "Play songs in a voice channel", ("Music",)),
    Category("community", "🎉", "Community", "Polls, giveaways, birthdays, tickets and voice rooms",
             ("Polls", "Giveaways", "Starboard", "Birthdays", "Lfg", "Counting", "Posts", "Embeds", "Tickets", "Voice", "FreeGames",
              "Notify", "Afk")),
    Category("tools", "🧰", "Tools", "Reminders, translation, bookmarks and information",
             ("Utility", "Reminders", "ReadyPings", "Translate", "Bookmarks")),
    Category("moderation", "🛡️", "Moderation", "Warn, mute, ban, reports and appeals",
             ("Moderation", "Mute", "TempRoles", "Reports", "Appeals", "NetBan", "Modmail")),
    Category("protection", "🚨", "Protection", "AutoMod, anti-raid, anti-nuke, verification and logs",
             ("AutoMod", "AntiRaid", "AntiNuke", "Gate", "EventLog", "VoiceLog", "AuditSync", "Evasion", "Invites")),
    Category("setup", "⚙️", "Setup", "Set the bot up and change how it behaves",
             ("ServerSetup", "Settings", "Welcome", "SelfRoles", "StaffRoles", "MemberCount", "ChannelRules", "Ops")),
)
OTHER = Category("other", "📦", "Other", "Everything else", ())
PAGE_LIMIT = 1800  # characters of commands on one page: short pages are easier to read on a phone


def grouped(bot: commands.Bot, permissions: discord.Permissions) -> list[tuple[Category, list[app_commands.Command]]]:
    """(category, its commands) for every category this person can use something in."""
    home = {name: category.key for category in CATEGORIES for name in category.cogs}
    buckets: dict[str, list[app_commands.Command]] = {}
    for name, cog in bot.cogs.items():
        found = commands_of(cog, permissions)
        if found:
            buckets.setdefault(home.get(name, OTHER.key), []).extend(found)
    return [(category, sorted(buckets[category.key], key=lambda c: c.qualified_name))
            for category in (*CATEGORIES, OTHER) if category.key in buckets]


def search_commands(bot: commands.Bot, permissions: discord.Permissions, query: str) -> list[app_commands.Command]:
    """Commands where every word of the query appears in the name, the description, an option or the category.
    Matches in the name come first."""
    words = query.casefold().replace("/", " ").split()
    if not words:
        return []
    hits: list[tuple[int, str, app_commands.Command]] = []
    for category, found in grouped(bot, permissions):
        for command in found:
            name = command.qualified_name.casefold()
            rest = " ".join([command.description, category.name, *(p.display_name for p in command.parameters)]).casefold()
            if all(word in name or word in rest for word in words):
                hits.append((0 if all(word in name for word in words) else 1, name, command))
    return [command for _, _, command in sorted(hits, key=lambda hit: hit[:2])]


def _pages(title: str, found: list[app_commands.Command]) -> list[discord.Embed]:
    chunks = chunk_lines([_line(command) for command in found], limit=PAGE_LIMIT)
    return [discord.Embed(title=title, description="\n\n".join(chunk), color=COLOR_INFO) for chunk in chunks]


def command_detail(command: app_commands.Command) -> discord.Embed:
    embed = discord.Embed(title=f"/{command.qualified_name}", description=f"{command.description}\n\n`{_usage(command)}`",
                          color=COLOR_INFO)
    for parameter in command.parameters[:25]:
        need = "required" if parameter.required else "optional"
        embed.add_field(name=f"{parameter.display_name} ({need})", value=truncate(str(parameter.description), 200), inline=False)
    return embed


def overview(groups: list[tuple[Category, list[app_commands.Command]]]) -> discord.Embed:
    lines = [f"{category.emoji} **{category.name}** ({len(found)})\n{category.about}" for category, found in groups]
    embed = discord.Embed(title="📖 Help", description="Pick a category in the menu below, or look something up with "
                          "`/help search:`.\n\n" + "\n".join(lines), color=COLOR_INFO)
    return embed


class HelpView(discord.ui.View):
    """The category menu and the page buttons under /help. Only the person who asked can use it."""

    def __init__(self, groups: list[tuple[Category, list[app_commands.Command]]], author_id: int) -> None:
        super().__init__(timeout=300)
        self.groups = {category.key: (category, found) for category, found in groups}
        self.author_id = author_id
        self.home = overview(groups)
        self.pages: list[discord.Embed] = [self.home]
        self.index = 0
        options = [discord.SelectOption(label="Overview", value="home", emoji="📖")]
        options += [discord.SelectOption(label=category.name, value=category.key, emoji=category.emoji,
                                         description=category.about[:100]) for category, _ in groups]
        self.pick.options = options[:25]
        self._paint()

    def open(self, key: str) -> discord.Embed:
        if key in self.groups:
            category, found = self.groups[key]
            self.pages = _pages(f"{category.emoji} {category.name}", found)
        else:
            self.pages = [self.home]
        self.index = 0
        self._paint()
        return self.pages[0]

    def _paint(self) -> None:
        self.previous.disabled = self.index <= 0
        self.next.disabled = self.index >= len(self.pages) - 1
        self.counter.label = f"{self.index + 1}/{len(self.pages)}"
        for number, page in enumerate(self.pages, start=1):
            page.set_footer(text="<required> [optional]" + (f" • page {number}/{len(self.pages)}" if len(self.pages) > 1 else ""))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This menu belongs to someone else. Use `/help` for your own.", ephemeral=True)
            return False
        return True

    @discord.ui.select(placeholder="Choose a category", row=0, options=[])
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        await interaction.response.edit_message(embed=self.open(select.values[0]), view=self)

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = max(0, self.index - 1)
        self._paint()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True, row=1)
    async def counter(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.index = min(len(self.pages) - 1, self.index + 1)
        self._paint()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)


class Utility(commands.Cog):
    """Help and information commands."""

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    @app_commands.command(name="help", description="The commands you can use, by category, with a search")
    @app_commands.describe(search="A command or a word, like: remind, coins, ban")
    async def help(self, interaction: discord.Interaction, search: app_commands.Range[str, 1, 100] | None = None) -> None:
        permissions = interaction.permissions
        groups = grouped(self.bot, permissions)
        if not groups:
            await interaction.response.send_message("There's nothing you can use here yet.", ephemeral=True)
            return
        if search:
            found = search_commands(self.bot, permissions, search)
            wanted = " ".join(search.casefold().replace("/", " ").split())
            exact = next((command for command in found if command.qualified_name == wanted), None)
            if exact is not None:
                await interaction.response.send_message(embed=command_detail(exact), ephemeral=True)
            elif found:
                await send_paged(interaction, _pages(f"🔎 {len(found)} command{'s' if len(found) != 1 else ''} found", found))
            else:
                await interaction.response.send_message(
                    f"Nothing matches **{discord.utils.escape_markdown(search)}**. Try one word, or run `/help` and browse.",
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            return
        view = HelpView(groups, interaction.user.id)
        await interaction.response.send_message(embed=view.pages[0], view=view, ephemeral=True)

    @help.autocomplete("search")
    async def _help_autocomplete(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        found = search_commands(self.bot, interaction.permissions, current) if current.strip() else []
        return [app_commands.Choice(name=f"/{command.qualified_name}", value=command.qualified_name) for command in found[:25]]

    @app_commands.command(name="ping", description="Check that the bot is responding")
    async def ping(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(f"🏓 Pong! {round(self.bot.latency * 1000)} ms", ephemeral=True)

    @app_commands.command(name="userinfo", description="Show information about a user")
    @app_commands.guild_only()
    @app_commands.describe(user="Who to look up (defaults to you)")
    async def userinfo(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        guild = interaction.guild
        user = user or interaction.user
        member = guild.get_member(user.id)

        embed = discord.Embed(
            title=str(user),
            description=f"{user.mention} · `{user.id}`" + (" · 🤖 bot" if user.bot else ""),
            color=(member.color if member and member.color.value else discord.Color(COLOR_INFO)),
        )
        embed.set_thumbnail(url=(member or user).display_avatar.url)
        embed.add_field(name="Account created", value=ts(user.created_at, "R"))
        if member is None:
            embed.add_field(name="In this server", value="No")
        else:
            if member.joined_at:
                embed.add_field(name="Joined", value=ts(member.joined_at, "R"))
            if member.nick:
                embed.add_field(name="Nickname", value=discord.utils.escape_markdown(member.nick))
            if member.is_timed_out():
                embed.add_field(name="Timed out until", value=ts(member.timed_out_until, "R"))
            roles = [role.mention for role in reversed(member.roles) if not role.is_default()]
            if roles:
                shown = roles[:15]
                extra = f" +{len(roles) - len(shown)} more" if len(roles) > len(shown) else ""
                embed.add_field(name=f"Roles ({len(roles)})", value=" ".join(shown) + extra, inline=False)

        # Moderation history is for moderators' eyes only; this reply is private either way.
        if interaction.permissions.moderate_members:
            warnings = await self.bot.db.count_active_warnings(guild.id, user.id)
            cases = await self.bot.db.get_user_cases(guild.id, user.id)
            notes = await self.bot.db.get_notes(guild.id, user.id)
            embed.add_field(
                name="Moderation",
                value=f"{warnings} active warning(s) · {len(cases)} case(s) · {len(notes)} note(s)\nSee `/history`.",
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="serverinfo", description="Show information about this server")
    @app_commands.guild_only()
    async def serverinfo(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        total = guild.member_count or len(guild.members)
        bots = sum(1 for member in guild.members if member.bot)
        embed = discord.Embed(title=guild.name, description=guild.description, color=COLOR_INFO)
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        embed.add_field(name="Owner", value=f"<@{guild.owner_id}>")
        embed.add_field(name="Created", value=ts(guild.created_at, "R"))
        embed.add_field(name="Members", value=f"{total} ({total - bots} people, {bots} bots)")
        embed.add_field(
            name="Channels",
            value=f"{len(guild.text_channels)} text · {len(guild.voice_channels)} voice · {len(guild.categories)} categories",
        )
        embed.add_field(name="Roles", value=str(len(guild.roles) - 1))
        embed.add_field(name="Boosts", value=f"Level {guild.premium_tier} ({guild.premium_subscription_count} boosts)")
        embed.add_field(name="Verification level", value=str(guild.verification_level).title())
        embed.set_footer(text=f"Server ID {guild.id}")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="avatar", description="Show someone's avatar at full size")
    @app_commands.guild_only()
    @app_commands.describe(user="Whose avatar (defaults to you)")
    async def avatar(self, interaction: discord.Interaction, user: discord.User | None = None) -> None:
        user = user or interaction.user
        member = interaction.guild.get_member(user.id)
        shown = (member or user).display_avatar
        embed = discord.Embed(title=f"{user.display_name}'s avatar", color=COLOR_INFO)
        embed.set_image(url=shown.with_size(1024).url)
        if member and member.guild_avatar:
            embed.set_footer(text="This is their server-specific avatar.")
        await interaction.response.send_message(embed=embed)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Utility(bot))
