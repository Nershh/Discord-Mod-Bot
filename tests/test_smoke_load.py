"""Loads the real bot (without logging in) and inspects the command tree.

This is the test that catches wiring mistakes the logic tests can't: a bad decorator stack, an unsupported
parameter type, a missing description, a moderation command that anyone could run, a cog that fails to load.
It needs the real discord.py (`pip install -r requirements-dev.txt`) and is skipped without it.
"""

import unittest

import pytest

discord = pytest.importorskip("discord")
if not hasattr(discord, "version_info"):
    pytest.skip("real discord.py is not installed", allow_module_level=True)
pytest.importorskip("aiosqlite")

from discord import app_commands  # noqa: E402

from modbot.bot import EXTENSIONS, ModBot  # noqa: E402
from modbot.cogs.utility import command_lines  # noqa: E402
from modbot.command_folds import find_command  # noqa: E402
from modbot.config import Config  # noqa: E402

# Everyone may run these. Everything else must be restricted.
PUBLIC_TOP_LEVEL = {
    "help", "ping", "userinfo", "serverinfo", "avatar", "ticket", "vc",
    # the Bot Zone: games, levels, brackets and the free-games list are for every member
    "balance", "daily", "work", "pay", "deposit", "withdraw", "richest", "casino",
    "rank", "leaderboard", "levels", "bracket", "freegames",
    # the shop, the gathering commands and the daily quests
    "shop", "buy", "inventory", "sell", "gather", "quests",
    # community features: members use them, the staff-only subcommands are listed further down
    "poll", "suggest", "birthday", "remind", "lfg", "trivia", "bookmark",
    # the music bot: everybody asks for songs (in the music channel only); setup/off/check are restricted below
    "music",
    # anyone may translate a message for themselves; the answer is only shown to them
    "translate",
    # version 16: each member chooses their own reminder messages; crime and the lottery are part of the economy
    "notifications", "crime", "lottery",
    # /bypass is open in the menu on purpose: Staff has no Discord permission to key it on, so staff are checked
    # every time it runs instead (see test_bypass_is_checked_when_it_runs)
    "bypass",
    # v5: games and member features (their staff-only subcommands are listed further down)
    "afk", "wordle", "pet", "market", "boss", "weekly", "profile",
    # v10: anybody who is banned may appeal (it only works for them, in a server that turned appeals on)
    "appeal",
}
# Subcommands of the public groups that decide for themselves (ticket owners can close their own ticket,
# room owners control their own voice room).
CHECKED_INSIDE = {
    "ticket close", "ticket add", "ticket remove",
    "vc lock", "vc unlock", "vc allow", "vc deny", "vc limit", "vc rename", "vc transfer", "vc claim", "vc panel",
    "freegames now",  # everyone may look at what is free right now
    "bypass give", "bypass remove", "bypass list",  # staff only, decided when they run
    "poll close", "lfg close", "lfg teams",  # the author / host or a moderator, decided when they run
}
# Admin-only subcommands inside those public groups: these must be restricted like everything else.
# (The group itself is open to everyone, so Discord's "hidden from non-admins" setting can't be used on them;
# the permission is checked every time the command runs instead.)
RESTRICTED_INSIDE_PUBLIC_GROUPS = {
    "ticket setup", "ticket disable", "vc setup", "vc disable",
    "freegames setup", "freegames check", "freegames off",
    "music setup", "music off", "music check", "music test",
    "casino games",
    "suggest approve", "suggest deny", "suggest consider", "suggest setup", "suggest off",
    "birthday setup", "birthday off", "birthday clear",
    "trivia setup", "trivia post", "trivia off",
    "boss spawn", "boss auto", "weekly setup", "weekly off", "weekly status", "profile clearbio",
}
# New in the one-command-setup release: all of these must exist and none may be public.
RESTRICTED_TOP_LEVEL = {
    "setup", "mute", "unmute", "muterole", "giveaway", "gate", "antinuke",
    # new in the Bot Zone release
    "xp", "economy", "embed", "config",
    # new in the v4 release: the shop's server items, the starboard and the voice log are for staff
    # the bot owner's tools: hidden from everybody but administrators, and only the owner passes the check when they run
    "botstatus", "backup",
    # v5: scheduled announcements and sticky notes are for staff
    "post",
}


def slash_leaves(tree):
    """Every runnable slash command, with groups flattened: (top-level name, command)."""
    for top in tree.get_commands(type=discord.AppCommandType.chat_input):
        if isinstance(top, app_commands.Group):
            for sub in top.walk_commands():
                if isinstance(sub, app_commands.Command):
                    yield top.name, sub
        else:
            yield top.name, top


class SmokeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = ModBot(Config(token="not-a-real-token", database_path=":memory:", sync_commands=False))
        await self.bot.setup_hook()
        self.tree = self.bot.tree

    async def asyncTearDown(self):
        await self.bot.close()

    def test_every_extension_loads(self):
        self.assertEqual(set(self.bot.extensions), set(EXTENSIONS))

    def test_stays_inside_discords_command_limits(self):
        self.assertLessEqual(len(self.tree.get_commands(type=discord.AppCommandType.chat_input)), 100)
        self.assertLessEqual(len(self.tree.get_commands(type=discord.AppCommandType.message)), 15)
        self.assertLessEqual(len(self.tree.get_commands(type=discord.AppCommandType.user)), 15)

    def test_every_command_is_described_properly(self):
        for _, command in slash_leaves(self.tree):
            name = command.qualified_name
            self.assertTrue(1 <= len(command.description) <= 100, name)
            self.assertLessEqual(len(command.parameters), 25, name)
            for parameter in command.parameters:
                self.assertNotEqual(parameter.description, "…", f"/{name}: option '{parameter.name}' has no description")
                # discord.py cuts a description over 100 characters short with "…", so the help text would end mid-sentence
                self.assertFalse(
                    parameter.description.endswith("…"),
                    f"/{name}: option '{parameter.name}' description is over 100 characters: {parameter.description}",
                )

    def test_moderation_commands_are_never_public(self):
        for top_name, command in slash_leaves(self.tree):
            name = command.qualified_name
            if top_name in PUBLIC_TOP_LEVEL and name not in RESTRICTED_INSIDE_PUBLIC_GROUPS:
                continue
            # Hidden from people without the permission in Discord's UI ...
            if name not in RESTRICTED_INSIDE_PUBLIC_GROUPS:
                owner = command.parent or command
                while getattr(owner, "parent", None) is not None:
                    owner = owner.parent
                self.assertIsNotNone(owner.default_permissions, f"/{name} is visible to everyone")
            # ... AND enforced when run, because server admins can override the UI default.
            self.assertTrue(command.checks, f"/{name} has no permission check at runtime")

    def test_subcommands_that_decide_for_themselves_exist(self):
        names = {command.qualified_name for _, command in slash_leaves(self.tree)}
        self.assertTrue(CHECKED_INSIDE <= names)

    def test_new_admin_features_exist_and_are_restricted(self):
        tops = {top.name: top for top in self.tree.get_commands(type=discord.AppCommandType.chat_input)}
        self.assertTrue(RESTRICTED_TOP_LEVEL <= set(tops))
        for name in RESTRICTED_TOP_LEVEL:
            self.assertIsNotNone(tops[name].default_permissions, f"/{name} is visible to everyone")

    def test_the_owner_tools_check_who_runs_them(self):
        """/botstatus and /backup show the computer's insides and copy every server's data: only the bot's owner may run them."""
        from modbot.cogs.ops import owner_only

        tops = {c.name: c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input)}
        self.assertIn(owner_only, tops["botstatus"].checks)
        self.assertTrue(tops["botstatus"].default_permissions.administrator)
        self.assertTrue(tops["backup"].default_permissions.administrator)
        subcommands = list(tops["backup"].walk_commands())
        self.assertEqual({c.name for c in subcommands}, {"now", "list"})
        for command in subcommands:
            self.assertIn(owner_only, command.checks, command.qualified_name)

    def test_the_readme_counts_and_names_every_command(self):
        """The README says how many commands there are and lists them: a new command must be added there too."""
        import pathlib
        import re

        readme = (pathlib.Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        count = len(list(slash_leaves(self.tree)))
        match = re.search(r"(\d+) slash commands plus four right-click actions", readme)
        self.assertIsNotNone(match, "the README no longer says how many slash commands there are")
        self.assertEqual(int(match.group(1)), count, "the command count in the README is out of date")
        menus = len(self.tree.get_commands(type=discord.AppCommandType.message)) + len(
            self.tree.get_commands(type=discord.AppCommandType.user)
        )
        self.assertEqual(menus, 4)
        for top in self.tree.get_commands(type=discord.AppCommandType.chat_input):
            self.assertIn(f"`/{top.name}", readme, f"/{top.name} is not in the README")

    def test_every_setting_is_in_the_example_file_and_the_readme(self):
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parent.parent
        source = (root / "modbot" / "config.py").read_text(encoding="utf-8")
        names = set(re.findall(r'(?:getenv|whole_number)\(\s*"([A-Z_]+)"', source))
        self.assertIn("DISCORD_TOKEN", names)
        self.assertGreaterEqual(len(names), 15)
        example = (root / ".env.example").read_text(encoding="utf-8")
        readme = (root / "README.md").read_text(encoding="utf-8") + (root / "RASPBERRY-PI.md").read_text(encoding="utf-8")
        for name in sorted(names):
            self.assertRegex(example, rf"(?m)^{name}=", f"{name} is missing from .env.example")
            if name not in ("DISCORD_TOKEN", "DATABASE_PATH", "SYNC_COMMANDS", "LOG_LEVEL", "DEV_GUILD_ID"):
                self.assertIn(name, readme, f"{name} is not explained in the README")

    def test_setup_needs_administrator(self):
        setup = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "setup")
        self.assertTrue(setup.default_permissions.administrator)

    def test_gate_and_antinuke_are_for_administrators_only(self):
        tops = {c.name: c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input)}
        for name in ("gate", "antinuke"):
            self.assertTrue(tops[name].default_permissions.administrator, f"/{name} must need Administrator")
            for command in tops[name].walk_commands():
                self.assertTrue(command.checks, f"/{command.qualified_name} has no runtime permission check")

    def test_gate_and_antinuke_commands_exist(self):
        names = {command.qualified_name for _, command in slash_leaves(self.tree)}
        self.assertTrue({"gate on", "gate off", "gate status", "gate keep"} <= names)
        self.assertTrue(
            {
                "antinuke status", "antinuke enable", "antinuke disable", "antinuke punishment", "antinuke limit",
                "antinuke window", "antinuke trust", "antinuke untrust", "antinuke restore",
            }
            <= names
        )

    def test_choice_lists_fit_discords_limits(self):
        for _, command in slash_leaves(self.tree):
            for parameter in command.parameters:
                self.assertLessEqual(len(parameter.choices), 25, f"/{command.qualified_name} {parameter.name}")
                for choice in parameter.choices:
                    self.assertLessEqual(len(str(choice.name)), 100, f"/{command.qualified_name} {parameter.name}")

    def test_cogs_for_the_gate_and_anti_nuke_are_loaded(self):
        self.assertTrue({"Gate", "AntiNuke"} <= set(self.bot.cogs))

    def test_the_bot_zone_cogs_are_loaded(self):
        zone = {"XP", "Economy", "Casino", "FreeGames", "Brackets", "Embeds", "SelfRoles"}
        self.assertTrue(zone <= set(self.bot.cogs), zone - set(self.bot.cogs))
        self.assertNotIn("AiChat", self.bot.cogs)  # the AI chatbot was removed

    def test_the_rank_and_channel_rule_cogs_are_loaded_and_the_tree_checks_channels(self):
        from modbot.bot import ModTree

        self.assertTrue({"StaffRoles", "ChannelRules"} <= set(self.bot.cogs))
        self.assertIsInstance(self.tree, ModTree)  # every slash command passes through the commands-only channel check

    def test_every_member_command_of_the_rank_and_economy_cogs_has_a_home_channel(self):
        """A new /rank-style or economy command added later must be listed in HOMES, or it would work in every channel."""
        from modbot.cogs.channelrules import HOMES

        listed = {name.split(" ")[0] for _, _, names in HOMES for name in names if not name.startswith("music ")}
        staff_groups = {"xp", "economy"}  # the admin commands work anywhere (/economy shopadmin ... is inside /economy)
        cogs = [
            self.bot.get_cog(name)
            for name in ("XP", "Economy", "Casino", "Shop", "Quests", "Duels", "Wordle", "Pets", "Market", "Bosses", "Heists", "Lottery")
        ]
        # Some of these cogs' commands are folded into another command (/rob is /casino rob): what counts is the
        # top-level command a member actually types.
        member_commands = {
            top.name
            for top in self.tree.get_commands(type=discord.AppCommandType.chat_input)
            if top.name not in staff_groups
            for leaf in ([top] if isinstance(top, app_commands.Command) else top.walk_commands())
            if isinstance(leaf, app_commands.Command) and leaf.binding in cogs
        }
        self.assertEqual(member_commands, listed)

    def test_the_boss_staff_commands_work_anywhere_but_the_member_ones_stay_in_the_economy_channel(self):
        from modbot.cogs.channelrules import HOMES

        names = {name for _, _, names in HOMES for name in names if name.startswith("boss")}
        self.assertEqual(names, {"boss status", "boss attack"})
        boss = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "boss")
        self.assertEqual({c.name for c in boss.walk_commands()}, {"status", "attack", "spawn", "auto"})

    def test_the_commands_that_work_in_any_channel_are_not_in_a_home(self):
        from modbot.cogs.channelrules import HOMES

        homed = {name.split(" ")[0] for _, _, names in HOMES for name in names}
        for name in ("afk", "profile", "weekly", "post"):
            self.assertNotIn(name, homed)

    def test_the_music_commands_and_their_channel_rules_agree(self):
        """Every /music subcommand is either a playback command (limited to the music channel, listed in HOMES and in
        the commands-only list) or an admin one (which works anywhere). A new subcommand must be put in one of them."""
        from modbot import music_engine
        from modbot.cogs.channelrules import COMMANDS_ONLY, HOMES

        music = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "music")
        actual = {c.name for c in music.walk_commands()}
        self.assertEqual(actual, set(music_engine.PLAYBACK_COMMANDS) | set(music_engine.ADMIN_COMMANDS))
        homes = {n for _, _, names in HOMES for n in names if n.startswith("music ")}
        only = {n for _, _, names in COMMANDS_ONLY for n in names if n.startswith("music ")}
        expected = {f"music {n}" for n in music_engine.PLAYBACK_COMMANDS}
        self.assertEqual((homes, only), (expected, expected))
        self.assertTrue(music.guild_only)
        self.assertIsNone(music.default_permissions)

    def test_music_options_have_the_right_shape(self):
        music = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "music")
        by_name = {c.name: c for c in music.walk_commands()}
        self.assertTrue(by_name["play"].parameters[0].required)
        self.assertEqual(by_name["play"].parameters[0].min_value, 1)  # the length limits of the song box
        self.assertFalse(by_name["volume"].parameters[0].required)
        self.assertEqual((by_name["volume"].parameters[0].min_value, by_name["volume"].parameters[0].max_value), (1, 100))
        self.assertEqual([c.value for c in by_name["loop"].parameters[0].choices], ["off", "track", "queue"])
        for command in by_name.values():
            self.assertLessEqual(len(command.description), 100, command.name)
            self.assertFalse(command.description.endswith("…"), command.name)
            for parameter in command.parameters:
                self.assertTrue(parameter.description and parameter.description != "…", f"{command.name} {parameter.name}")
        for name in ("setup", "off", "check"):
            self.assertTrue(by_name[name].checks, name)

    def test_the_voicelog_toggle_offers_exactly_the_real_categories(self):
        from modbot.voicelog_engine import CATEGORIES

        group = find_command(self.tree, "voicelog")
        by_name = {c.name: c for c in group.walk_commands()}
        self.assertEqual(set(by_name), {"setup", "off", "status", "toggle"})
        category = next(p for p in by_name["toggle"].parameters if p.name == "category")
        self.assertEqual([choice.value for choice in category.choices], list(CATEGORIES))
        for choice in category.choices:
            self.assertLessEqual(len(choice.name), 100)

    def test_selfroles_create_has_the_options_the_guide_describes(self):
        group = find_command(self.tree, "selfroles")
        create = next(c for c in group.walk_commands() if c.name == "create")
        names = [p.name for p in create.parameters]
        self.assertEqual(names, ["name", "color", "emoji", "description", "separate"])
        required = {p.name: p.required for p in create.parameters}
        self.assertEqual(required, {"name": True, "color": False, "emoji": False, "description": False, "separate": False})
        for parameter in create.parameters:
            self.assertTrue(parameter.description, parameter.name)
            self.assertLessEqual(len(parameter.description), 100, parameter.name)
        self.assertTrue(create.checks)

    def test_the_voice_calls_exist_in_this_version_of_discordpy(self):
        """The music cog calls these with these names; a library that renamed them would only fail while playing."""
        import inspect

        pcm = inspect.signature(discord.FFmpegPCMAudio.__init__).parameters
        self.assertTrue({"executable", "before_options", "options"} <= set(pcm))
        self.assertIn("volume", inspect.signature(discord.PCMVolumeTransformer.__init__).parameters)
        connect = inspect.signature(discord.VoiceChannel.connect).parameters
        self.assertTrue({"timeout", "reconnect", "self_deaf"} <= set(connect))
        for name in ("play", "stop", "pause", "resume", "is_playing", "is_paused", "is_connected", "disconnect", "move_to"):
            self.assertTrue(callable(getattr(discord.VoiceClient, name, None)), name)
        self.assertIn("after", inspect.signature(discord.VoiceClient.play).parameters)
        self.assertIn("force", inspect.signature(discord.VoiceClient.disconnect).parameters)
        self.assertTrue(hasattr(discord.PCMVolumeTransformer, "volume"))
        self.assertTrue(issubclass(discord.ClientException, Exception))

    def test_bypass_is_checked_when_it_runs(self):
        bypass = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "bypass")
        self.assertEqual({c.name for c in bypass.walk_commands()}, {"give", "remove", "list"})
        self.assertIsNone(bypass.default_permissions)  # Staff has no permissions of its own to hide it behind
        self.assertTrue(bypass.guild_only)

    def test_the_ai_chatbot_is_gone(self):
        names = {command.qualified_name for _, command in slash_leaves(self.tree)}
        self.assertFalse({n for n in names if n == "ask" or n.startswith("aichat")}, names)
        self.assertNotIn("modbot.cogs.aichat", self.bot.extensions)

    def test_everyday_game_commands_are_open_to_every_member(self):
        tops = {c.name: c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input)}
        for name in ("balance", "daily", "work", "pay", "rank", "bracket", "casino", "gather", "freegames"):
            self.assertIn(name, tops)
            self.assertIsNone(tops[name].default_permissions, f"/{name} should be usable by everyone")

    def test_staff_economy_xp_and_role_menu_commands_exist(self):
        names = {command.qualified_name for _, command in slash_leaves(self.tree)}
        self.assertTrue(
            {
                "economy give", "economy take", "economy set", "economy reset", "economy setup", "economy status",
                "xp setup", "xp give", "xp take", "xp setlevel", "xp reset", "xp multiplier",
                "bypass give", "bypass remove", "bypass list",
                "config selfroles setup", "config selfroles add", "config selfroles remove", "config selfroles list",
                "casino coinflip", "casino slots", "casino roulette", "casino blackjack", "casino cups", "casino mines", "casino odds",
                "casino rob place", "casino rob person", "casino rob odds", "casino duel tictactoe", "casino heist start",
                "gather fish", "gather mine", "gather hunt", "economy shopadmin add", "config notify add",
                "freegames now", "freegames setup",
                "embed",
            }
            <= names,
            names,
        )

    def test_the_anonymous_embed_command_is_staff_only(self):
        embed = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "embed")
        self.assertTrue(embed.default_permissions.manage_messages)
        self.assertTrue(embed.checks)

    def test_mute_takes_a_number_of_seconds(self):
        mute = next(c for c in self.tree.get_commands(type=discord.AppCommandType.chat_input) if c.name == "mute")
        seconds = next(p for p in mute.parameters if p.name == "seconds")
        self.assertEqual(seconds.type, discord.AppCommandOptionType.integer)
        self.assertTrue(seconds.required)
        self.assertEqual(seconds.min_value, 1)

    def test_report_context_menus_are_registered(self):
        self.assertIn("Report message", {c.name for c in self.tree.get_commands(type=discord.AppCommandType.message)})
        self.assertIn("Translate", {c.name for c in self.tree.get_commands(type=discord.AppCommandType.message)})
        self.assertIn("Report user", {c.name for c in self.tree.get_commands(type=discord.AppCommandType.user)})

    def test_persistent_buttons_are_registered_so_they_survive_restarts(self):
        custom_ids = {
            item.custom_id for view in self.bot.persistent_views for item in view.children if hasattr(item, "custom_id")
        }
        self.assertTrue(
            {"modbot:verify", "modbot:ticket:open", "modbot:ticket:close", "modbot:giveaway:enter"} <= custom_ids
        )
        panel = {
            f"modbot:vc:{name}"
            for name in ("lock", "unlock", "hide", "show", "rename", "limit", "claim", "allow", "block", "give")
        }
        self.assertTrue(panel <= custom_ids, panel - custom_ids)  # the voice room control panel
        self.assertIn("modbot:selfroles", custom_ids)  # the role menu

    def test_voice_panel_forms_build_with_the_real_library(self):
        from modbot.cogs.voice import LimitModal, RenameModal

        for modal in (RenameModal(self.bot), LimitModal(self.bot)):
            self.assertEqual(len(modal.children), 1)
            self.assertLessEqual(len(modal.title), 45)

    def test_the_embed_form_builds_with_the_real_library(self):
        from modbot.cogs.embeds import EmbedModal

        modal = EmbedModal(self.bot.get_cog("Embeds"), channel=None)
        self.assertEqual(len(modal.children), 5)  # Discord allows at most 5 boxes in a form
        self.assertLessEqual(len(modal.title), 45)
        for box in modal.children:
            self.assertLessEqual(len(box.label), 45)

    def test_the_role_menu_and_shuffle_button_build_with_the_real_library(self):
        from types import SimpleNamespace

        from modbot.cogs.brackets import ShuffleView
        from modbot.cogs.selfroles import MAX_ROLES, RolesView

        options = [discord.SelectOption(label=f"Role {i}", value=str(i), emoji="🎮") for i in range(MAX_ROLES)]
        view = RolesView(self.bot.get_cog("SelfRoles"), options)
        self.assertEqual(view.select.max_values, MAX_ROLES)
        self.assertTrue(view.is_persistent())
        shuffle = ShuffleView(["a", "b"], "Cup", SimpleNamespace(id=1))
        self.assertEqual(len(shuffle.children), 1)

    def test_the_level_role_names_fit_discords_limits(self):
        from modbot import xp_engine

        for tier in xp_engine.LEVEL_TIERS:
            self.assertLessEqual(len(tier.role_name), 100)
        self.assertEqual(xp_engine.LEVEL_TIERS[-1].level, xp_engine.MAX_LEVEL)

    def test_help_lists_every_slash_command(self):
        everything = discord.Permissions.all()
        listed = sum(len(command_lines(cog, everything)) for cog in self.bot.cogs.values())
        self.assertEqual(listed, len(list(slash_leaves(self.tree))))


class SetupHelperTests(unittest.TestCase):
    """The permission helpers /setup relies on, checked against the real PermissionOverwrite."""

    def test_covers_is_true_when_everything_wanted_is_already_set(self):
        from modbot.zone import covers

        wanted = discord.PermissionOverwrite(view_channel=False, send_messages=False)
        current = discord.PermissionOverwrite(view_channel=False, send_messages=False, add_reactions=True)
        self.assertTrue(covers(current, wanted))  # extra settings an admin added don't matter

    def test_covers_is_false_when_something_is_missing_or_the_wrong_way_round(self):
        from modbot.zone import covers

        wanted = discord.PermissionOverwrite(view_channel=False, send_messages=True)
        self.assertFalse(covers(discord.PermissionOverwrite(), wanted))
        self.assertFalse(covers(discord.PermissionOverwrite(view_channel=True, send_messages=True), wanted))
        self.assertFalse(covers(discord.PermissionOverwrite(view_channel=False), wanted))

    def test_updating_an_overwrite_keeps_what_was_already_there(self):
        merged = discord.PermissionOverwrite(add_reactions=True)
        merged.update(**{name: value for name, value in discord.PermissionOverwrite(view_channel=False) if value is not None})
        self.assertIs(merged.add_reactions, True)
        self.assertIs(merged.view_channel, False)

    def test_an_overwrite_with_nothing_set_reports_itself_empty(self):
        overwrite = discord.PermissionOverwrite(connect=False)
        overwrite.connect = None
        self.assertTrue(overwrite.is_empty())


class LayoutPermissionTests(unittest.TestCase):
    """The permission names and role helpers the new channels use, checked against the real library."""

    @staticmethod
    def guild():
        class Thing:  # something permission overwrites can be keyed by, like a role or the bot's own member
            def __init__(self, **attributes):
                self.__dict__.update(attributes)

        everyone, staff = Thing(name="@everyone"), Thing(name="Staff")
        me = Thing(guild_permissions=discord.Permissions.all())
        return Thing(me=me, default_role=everyone), staff

    def test_the_announcement_channel_lets_everyone_read_and_react_but_only_staff_write(self):
        from modbot.zone import announcement_overwrites

        guild, staff = self.guild()
        wanted = announcement_overwrites(guild, [staff, None])
        everyone = wanted[guild.default_role]
        self.assertIs(everyone.send_messages, False)
        self.assertIsNone(everyone.add_reactions)
        self.assertIs(everyone.create_public_threads, False)
        self.assertIs(wanted[staff].send_messages, True)
        self.assertIs(wanted[staff].view_channel, True)
        self.assertEqual(len(wanted), 3)  # everyone, the bot, staff - the None writer is skipped

    def test_the_new_overwrites_hold_only_what_the_bot_has_itself(self):
        from modbot.zone import announcement_overwrites

        guild, staff = self.guild()
        guild.me.guild_permissions = discord.Permissions(view_channel=True, send_messages=True)
        wanted = announcement_overwrites(guild, [staff])
        self.assertIs(wanted[staff].send_messages, True)
        self.assertIsNone(wanted[staff].embed_links)  # the bot lacks it, so it is left out instead of failing the channel
        self.assertIsNone(wanted[guild.default_role].create_public_threads)

    def test_planning_works_with_real_roles_sorted_by_position(self):
        from modbot.ranks import new_positions, plan_role_order

        class Stand:  # a role's position and identity are all the planner reads
            def __init__(self, name, position):
                self.name, self.position = name, position

        a, b, c = Stand("owner", 1), Stand("member", 3), Stand("other", 2)
        plan = plan_role_order([b, c, a], head=[a], tail=[b])
        self.assertEqual([r.name for r in plan], ["owner", "other", "member"])
        self.assertEqual({r.name: v for r, v in new_positions(plan).items()}, {"owner": 3, "member": 1})

    def test_the_member_role_name_and_category_order_are_what_was_asked_for(self):
        from modbot.cogs import setup as setup_module

        self.assertEqual(setup_module.MEMBER_ROLE_NAME, "Member")
        self.assertEqual(
            setup_module.CATEGORY_ORDER_TEXT, "Start Here, Hangout, Voice Rooms, Tickets, Bot Zone, Staff"
        )
        self.assertEqual(len(setup_module.CATEGORY_ORDER), 6)


class RankPermissionTests(unittest.TestCase):
    """The permission sets of Owner, Admin, Staff and Member, checked against the real library's list."""

    def test_every_name_in_the_sets_is_a_real_permission(self):
        from modbot import ranks

        for names in (ranks.STAFF_PERMISSIONS, ranks.MEMBER_PERMISSIONS):
            for name in names:
                discord.Permissions(**{name: True})  # raises TypeError for a name the library doesn't know

    def test_owner_has_administrator_and_admin_has_everything_else(self):
        from modbot import ranks

        everything = {name for name, on in discord.Permissions.all() if on}
        self.assertEqual(set(ranks.owner_permissions()), everything)
        self.assertIn("administrator", ranks.owner_permissions())
        self.assertEqual(set(ranks.admin_permissions()), everything - {"administrator"})

    def test_staff_gets_the_basic_moderation_tools_and_nothing_to_run_the_server(self):
        from modbot import ranks

        staff = set(ranks.STAFF_PERMISSIONS)
        self.assertTrue({"kick_members", "moderate_members", "manage_messages", "manage_nicknames"} <= staff)
        for dangerous in ("administrator", "ban_members", "manage_guild", "manage_roles", "manage_channels", "mention_everyone", "manage_webhooks"):
            self.assertNotIn(dangerous, staff)

    def test_members_can_see_channels_and_chat_but_not_moderate(self):
        from modbot import ranks

        member = set(ranks.MEMBER_PERMISSIONS)
        self.assertTrue({"view_channel", "send_messages", "read_message_history", "connect", "speak"} <= member)
        for name in ("administrator", "kick_members", "ban_members", "manage_messages", "manage_roles", "mention_everyone"):
            self.assertNotIn(name, member)

    def test_a_role_only_gets_what_the_bot_holds(self):
        from types import SimpleNamespace

        from modbot import ranks

        guild = SimpleNamespace(me=SimpleNamespace(guild_permissions=discord.Permissions(kick_members=True, view_channel=True)))
        wanted = ranks.role_permissions(guild, ranks.owner_permissions())
        self.assertTrue(wanted.kick_members)
        self.assertFalse(wanted.administrator)
        self.assertFalse(wanted.ban_members)
        self.assertIn("Administrator", ranks.missing_permissions(guild, ranks.owner_permissions()))

    def test_a_bot_with_administrator_can_hand_out_all_of_it(self):
        from types import SimpleNamespace

        from modbot import ranks

        guild = SimpleNamespace(me=SimpleNamespace(guild_permissions=discord.Permissions.all()))
        wanted = ranks.role_permissions(guild, ranks.owner_permissions())
        self.assertTrue(wanted.administrator)
        self.assertEqual(ranks.missing_permissions(guild, ranks.owner_permissions()), [])
