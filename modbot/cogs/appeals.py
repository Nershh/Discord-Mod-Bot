from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..utils import COLOR_DANGER, COLOR_INFO, COLOR_NEUTRAL, COLOR_SUCCESS, COLOR_WARN, ModError, guarded_sub, truncate, ts

if TYPE_CHECKING:
    from ..bot import ModBot

log = logging.getLogger(__name__)

APPEALS_KEY = "appeals"
DEFAULT = {"enabled": False, "channel_id": 0, "cooldown_days": 7, "invite": "", "home_id": 0}
BANNING_ACTIONS = ("ban", "tempban")
_REQUEST = re.compile(r"^\W*(?:appeal|/appeal|!appeal)\W*$", re.IGNORECASE)
_INVITE = re.compile(r"^(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/([A-Za-z0-9-]{2,32})/?$", re.IGNORECASE)
HELP_CHANNEL = "how-to-appeal"  # the one channel of the appeals server that people can read
MAX_LOCK_MEMBERS = 50  # a server with more members than this is not an appeals server, so its channels are never hidden


def parse_invite(text: str | None) -> str:
    """The standard form of a Discord invite link (https://discord.gg/code), or "" when the text is not one.
    Only Discord's own invite addresses count: a ban message must never carry some other website."""
    match = _INVITE.match((text or "").strip().strip("<>").strip())
    return f"https://discord.gg/{match.group(1)}" if match else ""


def merge(stored: dict | None) -> dict:
    config = dict(DEFAULT)
    if isinstance(stored, dict):
        config.update({k: v for k, v in stored.items() if k in DEFAULT})
    config["enabled"] = bool(config["enabled"])
    config["channel_id"] = int(config["channel_id"] or 0)
    try:
        config["cooldown_days"] = max(0, min(365, int(config["cooldown_days"])))
    except (TypeError, ValueError):
        config["cooldown_days"] = DEFAULT["cooldown_days"]
    config["invite"] = parse_invite(config["invite"]) if isinstance(config["invite"], str) else ""
    try:
        config["home_id"] = int(config["home_id"] or 0) if config["invite"] else 0
    except (TypeError, ValueError):
        config["home_id"] = 0
    return config


def looks_like_request(text: str) -> bool:
    """A private message that just says "appeal" (with or without a slash, a mark or capitals)."""
    return bool(_REQUEST.match(text or ""))


def wait_left(last_denied_at: int | None, cooldown_days: int, now: float | None = None) -> int:
    """Seconds until the person may appeal again after a refusal (0 when they may)."""
    if not last_denied_at or cooldown_days <= 0:
        return 0
    return max(0, int(last_denied_at + cooldown_days * 86400 - (now if now is not None else time.time())))


def appeal_hint() -> str:
    return "To appeal this ban, reply to me with the word  appeal"


def appeal_steps(invite: str) -> str:
    """The part of the ban message for a person who can't write to the bot: join the small appeals server first."""
    return ("Write the word **appeal** to me in a private message.\n"
            f"If Discord says your message can't be delivered, join this server first (nobody can write there, it only lets us talk): {invite}")


class AppealModal(discord.ui.Modal, title="Your ban appeal"):
    text = discord.ui.TextInput(label="Why should the ban be lifted?", style=discord.TextStyle.paragraph, min_length=20, max_length=1500,
                                placeholder="Be honest and polite. The staff read this once and decide.")

    def __init__(self, cog: "Appeals", guild_id: int, case_number: int) -> None:
        super().__init__()
        self.cog, self.guild_id, self.case_number = cog, guild_id, case_number

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.submit(interaction, self.guild_id, self.case_number, self.text.value)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("Appeal form failed", exc_info=error)
        text = "Something went wrong sending your appeal. Please try again later."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


class DenyModal(discord.ui.Modal, title="Turn the appeal down"):
    note = discord.ui.TextInput(label="Reason (the person is told)", required=False, max_length=300, style=discord.TextStyle.paragraph)

    def __init__(self, cog: "Appeals", appeal_id: int) -> None:
        super().__init__()
        self.cog, self.appeal_id = cog, appeal_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.decide(interaction, self.appeal_id, "denied", self.note.value)


class Chooser(discord.ui.View):
    """A button (one ban) or a list (several) that opens the form."""

    def __init__(self, cog: "Appeals", user_id: int, found: list[tuple[int, str, int]]) -> None:
        super().__init__(timeout=300)
        self.cog, self.user_id, self.found = cog, user_id, {guild_id: case for guild_id, _, case in found}
        if len(found) == 1:
            button = discord.ui.Button(label=truncate(f"Write my appeal for {found[0][1]}", 80), style=discord.ButtonStyle.primary)
            button.callback = self.pressed
            self.only = found[0][0]
            self.add_item(button)
        else:
            select = discord.ui.Select(placeholder="Which ban do you want to appeal?", options=[
                discord.SelectOption(label=truncate(name, 100), value=str(guild_id)) for guild_id, name, _ in found[:25]])
            select.callback = self.picked
            self.select = select
            self.add_item(select)

    async def pressed(self, interaction: discord.Interaction) -> None:
        await self._open(interaction, self.only)

    async def picked(self, interaction: discord.Interaction) -> None:
        await self._open(interaction, int(self.select.values[0]))

    async def _open(self, interaction: discord.Interaction, guild_id: int) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This is not yours.", ephemeral=True)
            return
        await interaction.response.send_modal(AppealModal(self.cog, guild_id, self.found[guild_id]))


class DecisionButton(discord.ui.DynamicItem[discord.ui.Button], template=r"modbot:appeal:(?P<action>approve|deny):(?P<id>\d+)"):
    """Approve / Deny under an appeal. Stays working after a restart because the appeal's number is in the button's own id."""

    def __init__(self, action: str, appeal_id: int) -> None:
        approve = action == "approve"
        super().__init__(discord.ui.Button(label="Approve and unban" if approve else "Deny", emoji="✅" if approve else "✖️",
                                           style=discord.ButtonStyle.success if approve else discord.ButtonStyle.danger,
                                           custom_id=f"modbot:appeal:{action}:{appeal_id}"))
        self.action, self.appeal_id = action, appeal_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]) -> "DecisionButton":
        return cls(match["action"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog: Appeals = interaction.client.get_cog("Appeals")
        member = interaction.user
        if cog is None or interaction.guild is None or not isinstance(member, discord.Member) or not member.guild_permissions.ban_members:
            await interaction.response.send_message("You need the Ban Members permission to decide an appeal.", ephemeral=True)
            return
        if self.action == "deny":
            await interaction.response.send_modal(DenyModal(cog, self.appeal_id))
        else:
            await cog.decide(interaction, self.appeal_id, "approved", "")


class Appeals(commands.Cog):
    """People who were banned write an appeal; the staff approve (which unbans) or deny it with one press."""

    appeals = app_commands.Group(
        name="appeals",
        description="Let banned people appeal",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    def __init__(self, bot: "ModBot") -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(DecisionButton)

    async def cog_unload(self) -> None:
        self.bot.remove_dynamic_items(DecisionButton)

    async def config(self, guild_id: int) -> dict:
        return merge(await self.bot.db.get_json(guild_id, APPEALS_KEY))

    async def save_config(self, guild_id: int, config: dict) -> None:
        await self.bot.db.set_json(guild_id, APPEALS_KEY, merge(config))

    async def hint_for(self, guild_id: int, action: str) -> str | None:
        """The line that goes into the message a banned person gets (None when this server takes no appeals)."""
        if action not in BANNING_ACTIONS:
            return None
        config = await self.config(guild_id)
        return appeal_hint() if config["enabled"] and config["channel_id"] else None

    async def steps_for(self, guild_id: int, action: str) -> str | None:
        """The "how to appeal" text with the link to the appeals server (None when there is no link, or no appeals)."""
        if action not in BANNING_ACTIONS:
            return None
        config = await self.config(guild_id)
        return appeal_steps(config["invite"]) if config["enabled"] and config["channel_id"] and config["invite"] else None

    async def check_invite(self, guild: discord.Guild, text: str) -> tuple[str, int, list[str]]:
        """Ask Discord about an invite link. Returns (the clean link, the id of the server it leads to, warnings) or raises ModError."""
        url = parse_invite(text)
        if not url:
            raise ModError("That doesn't look like a Discord invite link. It should look like https://discord.gg/abcdEFG")
        try:
            invite = await self.bot.fetch_invite(url, with_counts=False, with_expiration=True)
        except discord.NotFound:
            raise ModError("Discord says that invite doesn't exist (any more). Make a new one that never expires.") from None
        except discord.HTTPException:
            raise ModError("I couldn't check that link with Discord just now. Please try again in a minute.") from None
        home = int(getattr(getattr(invite, "guild", None), "id", 0) or 0)
        if not home:
            raise ModError("That link doesn't lead to a server. Make an invite link of the appeals server.")
        if home == guild.id:
            raise ModError("That link leads to this server. It must lead to a **different** server, because a banned person can't join this one.")
        warnings: list[str] = []
        expires = getattr(invite, "expires_at", None)
        if expires:
            warnings.append(f"⚠️ This link stops working {ts(int(expires.timestamp()), 'R')}. Make a link that never expires "
                            "(or run `/config appeals prepare` in the appeals server) and set it again.")
        if home and self.bot.get_guild(home) is None:
            warnings.append("⚠️ I am **not in that server yet**. Add me to it: people who join it can only write to me when we share a server.")
        return url, home, warnings

    # ------------------------------------------------------------------ finding the bans a person can appeal

    async def bans_of(self, user_id: int) -> list[tuple[int, str, int]]:
        """(server id, server name, case number) for every server where this person is banned and appeals are open."""
        found = []
        for guild in self.bot.guilds:
            config = await self.config(guild.id)
            if not (config["enabled"] and isinstance(guild.get_channel(config["channel_id"]), discord.TextChannel)):
                continue
            try:
                await guild.fetch_ban(discord.Object(id=user_id))
            except discord.NotFound:
                continue
            except discord.HTTPException:
                continue
            cases = await self.bot.db.get_user_cases(guild.id, user_id, BANNING_ACTIONS)
            found.append((guild.id, guild.name, cases[0].case_number if cases else 0))
        return found

    async def handle_dm(self, message: discord.Message) -> bool:
        """The word "appeal" in a private message. Returns True when this part answered it."""
        if not looks_like_request(message.content):
            return False
        found = await self.bans_of(message.author.id)
        if not found:
            await message.channel.send("I can't find a ban of yours that can be appealed here. Either you are not banned from a server I am in, "
                                       "or that server does not take appeals through me.")
            return True
        await message.channel.send("Press the button to write your appeal. The staff of that server will read it and decide.",
                                   view=Chooser(self, message.author.id, found))
        return True

    @app_commands.command(name="appeal", description="Appeal a ban in a server that takes appeals")
    async def appeal(self, interaction: discord.Interaction) -> None:
        found = await self.bans_of(interaction.user.id)
        if not found:
            raise ModError("I can't find a ban of yours that can be appealed. (This works when you are banned from a server I am in "
                           "and its staff turned appeals on.)")
        await interaction.response.send_message("Press the button to write your appeal.", view=Chooser(self, interaction.user.id, found), ephemeral=True)

    # ------------------------------------------------------------------ sending and deciding

    async def submit(self, interaction: discord.Interaction, guild_id: int, case_number: int, text: str) -> None:
        guild = self.bot.get_guild(guild_id)
        config = await self.config(guild_id) if guild else None
        channel = guild.get_channel(config["channel_id"]) if guild and config["enabled"] else None
        if not isinstance(channel, discord.TextChannel):
            raise ModError("That server does not take appeals right now.")
        user = interaction.user
        try:
            await guild.fetch_ban(discord.Object(id=user.id))
        except discord.NotFound:
            raise ModError("You are not banned there any more.") from None
        if await self.bot.db.appeal_open_for(guild_id, user.id):
            raise ModError("You already have an appeal waiting there. Please give the staff some time.")
        last = await self.bot.db.appeal_last_denied(guild_id, user.id)
        left = wait_left(last.decided_at if last else None, config["cooldown_days"])
        if left:
            days = max(1, round(left / 86400))
            raise ModError(f"Your last appeal there was turned down. You can try again in about {days} day(s).")
        appeal_id = await self.bot.db.appeal_create(guild_id, user.id, case_number, text)
        case = await self.bot.db.get_case(guild_id, case_number) if case_number else None
        embed = discord.Embed(title=f"Ban appeal #{appeal_id}", description=truncate(text, 3500), color=COLOR_WARN)
        embed.set_author(name=f"{user.name} ({user.id})", icon_url=user.display_avatar.url)
        embed.add_field(name="Person", value=f"<@{user.id}>")
        if case:
            embed.add_field(name=f"Ban (case #{case.case_number})", value=f"{ts(case.created_at, 'R')}: {truncate(case.reason or 'No reason given', 300)}", inline=False)
        embed.set_footer(text="Approve unbans them. Deny asks you for a reason that is sent to them.")
        view = discord.ui.View(timeout=None)
        view.add_item(DecisionButton("approve", appeal_id))
        view.add_item(DecisionButton("deny", appeal_id))
        try:
            posted = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await self.bot.db.appeal_decide(appeal_id, "denied", 0, "Could not be delivered")
            raise ModError("I could not deliver your appeal to the staff. Please try again later.") from None
        await self.bot.db.appeal_set_message(appeal_id, channel.id, posted.id)
        await interaction.response.send_message(embed=discord.Embed(
            title="Your appeal was sent", description=f"The staff of **{guild.name}** will read it. You will get a message from me with their answer.",
            color=COLOR_SUCCESS), ephemeral=interaction.guild is not None)

    async def decide(self, interaction: discord.Interaction, appeal_id: int, outcome: str, note: str) -> None:
        appeal = await self.bot.db.appeal_get(appeal_id)
        if appeal is None or appeal.guild_id != (interaction.guild.id if interaction.guild else 0):
            await interaction.response.send_message("I can't find that appeal.", ephemeral=True)
            return
        if not await self.bot.db.appeal_decide(appeal_id, outcome, interaction.user.id, note):
            await interaction.response.send_message("Somebody has already decided this appeal.", ephemeral=True)
            return
        guild = interaction.guild
        problem = ""
        if outcome == "approved":
            try:
                await self.bot.actions.unban(guild, discord.Object(id=appeal.user_id), interaction.user, f"Appeal #{appeal_id} approved")
            except discord.NotFound:
                problem = "They were not banned any more."
            except discord.HTTPException:
                problem = "⚠️ I could not unban them (check my Ban Members permission and my role). Please do it by hand with /unban."
        embed = interaction.message.embeds[0] if interaction.message and interaction.message.embeds else discord.Embed(title=f"Ban appeal #{appeal_id}")
        embed.color = COLOR_SUCCESS if outcome == "approved" else COLOR_DANGER
        embed.set_footer(text=f"{'Approved' if outcome == 'approved' else 'Denied'} by {interaction.user.display_name}" + (f": {note}" if note else ""))
        if problem:
            embed.add_field(name="Note", value=problem, inline=False)
        if interaction.response.is_done():
            await interaction.followup.send("Done.", ephemeral=True)
            if interaction.message:
                await interaction.message.edit(embed=embed, view=None)
        else:
            await interaction.response.edit_message(embed=embed, view=None)
        user = self.bot.get_user(appeal.user_id)
        try:
            user = user or await self.bot.fetch_user(appeal.user_id)
            if outcome == "approved":
                body = f"Your appeal to **{guild.name}** was approved and your ban is lifted. You can join the server again with an invite link."
            else:
                config = await self.config(guild.id)
                body = f"Your appeal to **{guild.name}** was turned down." + (f"\nThe staff said: {note}" if note else "")
                if config["cooldown_days"]:
                    body += f"\nYou can appeal again after {config['cooldown_days']} day(s)."
            await user.send(embed=discord.Embed(description=body, color=COLOR_SUCCESS if outcome == "approved" else COLOR_NEUTRAL))
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------ commands

    @appeals.command(name="setup", description="Turn appeals on: choose the channel where the staff see them")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(channel="A staff-only channel", cooldown_days="How long a person must wait after a refused appeal (0 = no wait)",
                           invite="Link to your small appeals server (see /config appeals prepare); it goes into the ban message")
    async def setup(self, interaction: discord.Interaction, channel: discord.TextChannel, cooldown_days: app_commands.Range[int, 0, 365] = 7,
                    invite: str | None = None) -> None:
        permissions = channel.permissions_for(interaction.guild.me)
        if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
            raise ModError(f"In {channel.mention} I need View Channel, Send Messages and Embed Links.")
        warning = "\n⚠️ **Everybody can see this channel.** Make it staff-only." if channel.permissions_for(interaction.guild.default_role).view_channel else ""
        config = await self.config(interaction.guild.id)
        found: tuple[str, int, list[str]] | None = await self.check_invite(interaction.guild, invite) if invite else None  # before anything is saved
        config.update(enabled=True, channel_id=channel.id, cooldown_days=cooldown_days)
        if found:
            config.update(invite=found[0], home_id=found[1])
        await self.save_config(interaction.guild.id, config)
        text = f"✅ Appeals are on. Appeals appear in {channel.mention}. People who are banned from now on are told how to appeal.{warning}\n"
        if config["invite"]:
            text += "🔗 The ban message carries your link to the appeals server, so a banned person can join it and write to me.\n" + "\n".join(found[2] if found else [])
        else:
            text += ("Note: a banned person can only write to me if Discord lets them message me (they must share another server with me, "
                     "or have the earlier message from me open). **Easy fix:** make a small extra server, add me, run `/config appeals prepare` there, "
                     "and give me the link it shows with `/config appeals invite`.")
        await interaction.response.send_message(text.strip(), ephemeral=True)

    @appeals.command(name="invite", description="The link banned people use to join your small appeals server (leave empty to remove it)")
    @guarded_sub("manage_guild", bot_perms=())
    @app_commands.describe(link="An invite link of the appeals server, like https://discord.gg/abcdEFG")
    async def invite_cmd(self, interaction: discord.Interaction, link: str | None = None) -> None:
        config = await self.config(interaction.guild.id)
        if not link:
            config.update(invite="", home_id=0)
            await self.save_config(interaction.guild.id, config)
            await interaction.response.send_message("The link is removed. Ban messages no longer carry it.", ephemeral=True)
            return
        url, home, warnings = await self.check_invite(interaction.guild, link)
        config.update(invite=url, home_id=home)
        await self.save_config(interaction.guild.id, config)
        text = f"✅ Saved: {url}\n"
        text += ("People who are banned from now on get this link in their message." if config["enabled"] and config["channel_id"]
                 else "It goes into ban messages once appeals are on (`/config appeals setup`).")
        await interaction.response.send_message("\n".join([text, *warnings]), ephemeral=True)

    @appeals.command(name="prepare", description="Run this in your small appeals server: it makes the read-only channel and a link that never expires")
    @guarded_sub("manage_guild", bot_perms=("manage_channels", "manage_roles", "create_instant_invite", "view_channel", "send_messages", "embed_links",
                                            "read_message_history"))
    @app_commands.describe(lock_others="Hide every other channel from newcomers so they can't read or write anything else (default: yes)")
    async def prepare(self, interaction: discord.Interaction, lock_others: bool = True) -> None:
        guild = interaction.guild
        if (await self.config(guild.id))["enabled"]:
            raise ModError("Appeals are switched on in **this** server, so this is where bans are decided. Run this in a different, small server "
                           "that is only there for banned people to join.")
        members = guild.member_count or 0
        if lock_others and members > MAX_LOCK_MEMBERS:
            raise ModError(f"This server has {members} members, so it doesn't look like a server only for appeals. I won't hide its channels. "
                           "Run the command again with `lock_others` set to False to only make the channel and the link.")
        everyone, me = guild.default_role, guild.me
        overwrites = {
            everyone: discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=False, add_reactions=False,
                                                  create_public_threads=False, create_private_threads=False, send_messages_in_threads=False,
                                                  use_application_commands=False, attach_files=False, embed_links=False),
            me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True, read_message_history=True),
        }
        reason = "Appeals server set up by the bot"
        channel = discord.utils.get(guild.text_channels, name=HELP_CHANNEL)
        if channel is None:
            channel = await guild.create_text_channel(HELP_CHANNEL, overwrites=overwrites, topic="How to appeal a ban. Nobody can write here.", reason=reason)
            await channel.send(embed=discord.Embed(
                title="How to appeal a ban",
                description=("Nobody can write in this server. It only exists so that I can get your message.\n\n"
                             f"**1.** Open a private message with me: click {self.bot.user.mention} and press **Message**.\n"
                             "**2.** Write the word **appeal** and press the button that appears.\n"
                             "**3.** Fill in the short form. The staff of the server you were banned from read it and decide.\n\n"
                             "Stay in this server until you get their answer."),
                color=COLOR_INFO))
        else:
            await channel.edit(overwrites=overwrites, reason=reason)
        hidden, failed = [], []
        open_ones = []
        for other in guild.channels:
            if other.id == channel.id:
                continue
            if lock_others:
                try:
                    await other.set_permissions(everyone, view_channel=False, reason=reason)
                    hidden.append(other.name)
                except discord.HTTPException:
                    failed.append(other.name)
            elif getattr(other, "permissions_for", None) and other.permissions_for(everyone).view_channel:
                open_ones.append(other.name)
        invite = await channel.create_invite(max_age=0, max_uses=0, unique=False, reason="The link banned people use to join and appeal")
        lines = [f"✅ This server is ready for banned people. {channel.mention} explains what to do; nobody can write in it.",
                 f"🔗 Your link (it never expires): {invite.url}"]
        if hidden:
            lines.append(f"🙈 Hidden from newcomers: {len(hidden)} other channel(s).")
        if failed:
            lines.append("⚠️ I couldn't hide: " + ", ".join(f"#{name}" for name in failed[:10]) + ". Hide or delete them yourself.")
        if open_ones:
            lines.append("⚠️ Newcomers can still see: " + ", ".join(f"#{name}" for name in open_ones[:10]) + ". Delete or hide them, or run this again with `lock_others` on.")
        lines.append(f"**Last step** — in your real server run:\n`/config appeals invite link:{invite.url}`")
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @appeals.command(name="off", description="Stop taking appeals")
    @guarded_sub("manage_guild", bot_perms=())
    async def off(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        config["enabled"] = False
        await self.save_config(interaction.guild.id, config)
        await interaction.response.send_message("Appeals are off.", ephemeral=True)

    @appeals.command(name="status", description="Show the appeal settings")
    @guarded_sub("manage_guild", bot_perms=())
    async def status(self, interaction: discord.Interaction) -> None:
        config = await self.config(interaction.guild.id)
        counts = await self.bot.db.appeal_counts(interaction.guild.id)
        embed = discord.Embed(title="Ban appeals", color=COLOR_INFO)
        embed.add_field(name="On", value="Yes" if config["enabled"] else "No")
        embed.add_field(name="Channel", value=f"<#{config['channel_id']}>" if config["channel_id"] else "Not set")
        embed.add_field(name="Wait after a refusal", value=f"{config['cooldown_days']} day(s)")
        embed.add_field(name="So far", value=", ".join(f"{n} {status}" for status, n in sorted(counts.items())) or "No appeals yet")
        if config["invite"]:
            home = self.bot.get_guild(config["home_id"]) if config["home_id"] else None
            where = f"**{home.name}**, and I am in it ✅" if home else "⚠️ I am **not** in that server (add me there, or banned people who join it can't write to me)"
            embed.add_field(name="Appeals server", value=f"{config['invite']}\n{where}", inline=False)
        else:
            embed.add_field(name="Appeals server", value="No link yet. Without one, a banned person can only write to me when Discord allows it. "
                            "Run `/config appeals prepare` in a small extra server that has me in it.", inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: "ModBot") -> None:
    await bot.add_cog(Appeals(bot))
