# The One and Only Bot

A Discord moderation and community bot with one-command server setup: moderation, tickets and verification, plus an economy, XP levels with roles, a casino, a free-games tracker, a counting game, a music bot, private translations, live alerts for streamers and a role menu, and games to play together: duels, a daily word game, pets, a market with auctions, a weekly boss, heists, profile cards with badges and a weekly contest.

A self-hosted moderation bot for one or many Discord servers. Python 3.10+, [discord.py](https://discordpy.readthedocs.io) 2.4+, and a single SQLite file for storage. It runs on Windows and on a Raspberry Pi (see [RASPBERRY-PI.md](RASPBERRY-PI.md)). No account or key is needed for the basics; a few extras (the music bot, live alerts) use free outside services and are described in their own sections.

Everything is a slash command. Moderation commands are hidden from members who lack the matching Discord permission, **and** re-checked when they run.

## What it does

| Area | Features |
| --- | --- |
| **Moderation** | `warn`, `timeout`, `kick`, `ban`, `banid` (by ID, even if they left), `tempban`, `softban`, `unban` (with autocomplete from the ban list), `nick`, `role add/remove`. Every action is a numbered **case**, DMs the user (switchable), and posts to your mod-log. Role-hierarchy checks stop moderators acting on equals/superiors and stop the bot trying things it can't do. |
| **Records** | `history` (full record), `case view/reason`, private moderator `note`s, `modstats`, `warnings`/`delwarn`/`clearwarnings`. |
| **Automatic punishments** | `warnconfig`: e.g. 3 warnings → 1h timeout, 5 → 3-day tempban. Optional warning expiry. |
| **Channel tools** | `purge` (filter by member, text, bots, links, attachments; skips pinned), `slowmode`, `lock`/`unlock`. |
| **AutoMod** | Invites, links (with a domain allowlist), blocked words (wildcards, sees through leetspeak/fullwidth/zero-width tricks), mass mentions, message spam, repeated messages, excessive caps, emoji spam, zalgo text. Per rule: delete / delete + warn / delete + timeout. Exempt channels, categories and roles. Edited messages are re-checked. |
| **Anti-raid** | Detects join floods and automatically enters raid mode (kick or ban joiners), minimum account age, manual `raid enable/disable`, and one-command server `lockdown` that puts each channel's previous send permission back when it ends. `/setup` switches the detection on. |
| **Logging** | Everything goes to `#event-log`: message edits/deletes, **members joining, leaving and being kicked**, nickname and role changes, channel and role creation/deletion, and in voice **moderators server-muting, deafening, moving or disconnecting someone** (who did it, and who it was done to). Once you set up the [voice log](#the-voice-log), all voice events go to that channel instead. Each category can be toggled with `/config logging toggle`. [Details](#the-event-log) |
| **Audit-log sync** | Bans, kicks and timeouts done by hand in Discord (or by another bot) are recorded as cases too, so `history` is never missing something. |
| **Community** | Welcome message with placeholders, autorole (waits for rules screening), click-to-verify button, an optional **goodbye** message, private **tickets** with saved transcripts, and member **reports** (right-click a message or user → Apps → *Report*). |
| **Verification gate** | `/gate on`: new members see **only** `✅・verify` until they press the Verify button. Everyone already in the server gets the Member role first, so nobody is locked out. `/setup` switches it on for you at the end; `/gate off` puts everything back exactly. [Details](#the-verification-gate) |
| **Anti-nuke** | Stops a hijacked admin account or a rogue bot from wrecking the server: too many channel/role deletions, mass bans or kicks, webhook floods, or `@everyone` being given Administrator. The offender loses their roles, you get an alert, and `/antinuke restore` rebuilds what they deleted. Only the server owner can change it. [Details](#anti-nuke) |
| **One-command setup** | `/setup` builds the whole layout in one go, **slowly** so Discord doesn't rate-limit it, and **checks what already exists first** so it never makes a second copy: six categories in a fixed order (Start Here, Hangout, Voice Rooms, Tickets, Bot Zone, Staff), an announcements channel and a Hangout area (general, pictures, memes), the Owner / Admin / Staff roles **sorted to the top of the role list**, a verification channel with the server rules + **Member** role, a welcome channel, the **Muted** role, voice rooms, the member counters, and it switches AutoMod, anti-raid, anti-nuke and warning punishments on. Starts the verification gate last (turn that off with `gate:False`). Safe to run again. [Details](#what-setup-creates) |
| **Owner, Admin, Staff** | Three ranks that `/setup` creates, **Owner** on top, then **Admin**, then **Staff**. All three see the private channels and tickets, none of them can be muted by AutoMod. [Details](#ranks-and-special-roles) |
| **AutoMod Bypass** | A role that makes AutoMod ignore someone completely. **Only staff can give it**, with `/bypass give @member`. [Details](#ranks-and-special-roles) |
| **No Embeds/GIFs** | A role you give **by hand** to stop someone posting embeds, link previews, GIFs and uploads in every channel. [Details](#ranks-and-special-roles) |
| **Mute** | `/mute @member seconds` gives the Muted role for that many seconds, then removes it by itself (survives restarts and leaving/rejoining). `/unmute` lifts it early. |
| **Temporary roles** | `/temprole give @member @Role 7d` hands out a role that takes itself away when the time is up (survives restarts; someone who leaves and comes back keeps it for the time that was left). `/temprole list` and `/temprole remove` too, and a **Temporary roles** page on the dashboard. [Details](#temporary-roles) |
| **Server activity (dashboard only)** | A page per server on the dashboard with charts of messages per day, the busiest hours of the day, people joining and leaving, time spent in voice channels and the busiest channels. Only counts are kept. There is no slash command for it. [Details](#server-activity) |
| **Rotating status text** | The "Watching ..." text next to the bot's name changes every 10 seconds (or as slow as you like) through the messages you type on the dashboard's **Status text** page, with `{servers}`, `{members}` and `{time}` filled in. [Details](#rotating-status-text) |
| **Voice rooms** | Join the "➕ Create your room" channel and the bot makes you your own voice room and moves you in. A **control panel with buttons** appears in the room's chat so the owner can lock, hide, rename and limit it, let people in, block people or hand the room over. The `/vc` commands do the same. Empty rooms delete themselves. |
| **Member counters** | Two locked voice channels at the top of the channel list, kept current automatically: `👥 Members: 128` and `🟢 Online: 17`. |
| **Giveaways** | `/giveaway start prize duration winners` posts a button; winners are drawn when time is up. `end`, `reroll`, `cancel`, `list`. |
| **Info** | `help` (a menu by category that shows only what you can use; `search:` finds a command), `userinfo`, `serverinfo`, `avatar`, `ping`. |
| **Economy** | Coins you earn with `daily` (streaks), `work` (10 jobs, pay varies every shift, better jobs unlock with your level), `rob place` / `rob person` (real chances of failing, with fines), `crime`, a weekly **lottery**, **bank interest**, and level-ups. `pay`, `deposit` / `withdraw` (the bank is safe from robbers), `richest`. Staff can `economy give|take|set|reset`. [Details](#economy) |
| **XP and levels** | Chatting earns XP (25-35 every 45 seconds) up to **level 100**. 13 coloured level roles (🌱 Newcomer … 🏆 The One and Only) are handed out automatically, and **every level pays coins**, more each level. Time in voice with someone else counts too, and staff choose where level-ups are announced and what they say. Higher levels also make `daily` and `work` pay more. `rank`, `leaderboard`, `levels`. Go past level 100 and you **prestige**: your level starts again and you earn +10% XP and +10% coins for every prestige. [Details](#xp-and-levels) |
| **Casino** | `casino coinflip`, `slots`, `roulette`, `blackjack`, `cups` and `mines` (the last three with buttons). Bets go up to **1,000,000 coins**, and every finished game has a **Play again** button. The odds are public (`casino odds`) and the house has a small edge in most games, like a real one. [Details](#casino) |
| **Shop and gathering** | `/gather fish`, `/gather mine` and `/gather hunt` (once every 10 minutes each) find things you turn into coins with `/sell`. `/shop` sells better tools (rarer finds), double-XP boosts and any roles staff add with `/economy shopadmin`. `/inventory` shows what you own. [Details](#shop-gathering-and-quests) |
| **Daily quests** | Three new quests every day, the same for everyone in the server (send messages, work, fish, play the casino, answer trivia, spend time in voice …). Each pays coins and XP, finishing all three pays a bonus that grows with your streak. [Details](#shop-gathering-and-quests) |
| **Duels** | `/casino duel tictactoe`, `connect4` or `rps` against another member, for fun or for coins (up to **1,000,000** each). The winner takes both bets and a draw gives them back. Buttons do the playing. [Details](#duels) |
| **Daily word game** | `/wordle guess`: a secret five-letter word every day, six tries, coloured squares like the famous game. Solving it pays up to **1,000 coins** plus a streak bonus. [Details](#daily-word-game) |
| **Pets** | `/pet adopt` a goldfish … or a dragon. Feed it and play with it and it adds a few percent to everything you `/sell`. [Details](#pets) |
| **Market and auctions** | `/market sell` what you found at your own price, or `/market auction start` it and let people bid. The bot holds the goods and the coins so nobody can cheat. [Details](#market-and-auctions) |
| **Weekly boss and heists** | A boss shows up every Monday and the whole server hits it (`/boss attack`, once an hour) to share a prize pool. `/casino heist start` teams 3 to 10 members up for a risky job. [Details](#the-weekly-boss) |
| **Profile cards and weekly contest** | `/profile show` draws a picture card with your level, coins, rank and badges (33 badges to earn), in the colour and background you pick. `/weekly` is a contest for the most messages and most voice time, with coin prizes every Monday. [Details](#profile-cards-and-badges) |
| **Private reminders** | `/notifications`: a menu where each member switches on a private message for when daily coins, work, fishing, a robbery and so on are ready again. Nobody is messaged unless they asked. [Details](#private-reminders) |
| **Announcements, sticky notes, AFK** | Staff: `/post schedule add` posts a message every day, week or month by itself; `/post sticky set` keeps a note at the bottom of a channel. Everyone: `/afk` tells people who mention you that you are away. [Details](#community-tools) |
| **Community tools** | `/poll` (buttons, optional timer), `/suggest` (a suggestion box that staff approve or deny), a **starboard** (⭐ reactions put a message on the board and pay its author), **birthdays** (a wish, a gift and a 🎂 role for the day), `/remind`, **bookmarks** (right-click a message → *Save for later*), **looking for group** (`/lfg` with Join and Leave buttons and random teams) and **daily trivia**. [Details](#community-tools) |
| **Voice log** | A staff channel that records who joins, leaves and moves between voice channels, who gets muted or deafened (by a moderator or by themselves), and who goes live or turns a camera on. [Details](#the-voice-log) |
| **Custom roles** | `/config selfroles create name:… color:…` makes a brand-new role and puts it straight into the `🎭・get-roles` menu. [Details](#brackets-embeds-and-the-role-menu) |
| **Keeping it healthy** | The bot owner's `/botstatus` (uptime, Raspberry Pi temperature, memory, disk, restarts), **automatic nightly backups** of the database with `/backup`, an optional "is it up?" ping to a monitoring site, and on a Raspberry Pi a **watchdog** that restarts the bot (or the whole Pi) when it freezes or loses Discord. [Details](#keeping-the-bot-healthy) · [Staying online](#keeping-the-bot-online) |
| **Dashboard (a local website)** | A password-protected website that runs inside the bot, for **you** (not your members): how the bot is doing, the settings of every server (logs, welcome, AutoMod, raid protection, XP, casino, starboard, welcome picture, shared ban list, modmail, appeals), a **case browser** with search and a spreadsheet download, warnings, timeouts, mutes and notes from a member's page, a **message** writer (send now or later, edit the bot's posts), **giveaways and polls**, **tickets** with old transcripts, a **What's broken?** check, **copying settings** between servers, **charts of the Pi's temperature, memory, disk and load**, **music controls**, a **Backups** page (download or put one back), a **History** of everything done on the site, the live log, buttons to **restart the bot**, and an **Update** page where you drop in the next zip file and the bot updates itself. It can be added to a phone's home screen. [Details](#the-dashboard) |
| **Scam and phishing guard** | An AutoMod rule that catches look-alike links to Discord, Steam, Roblox and Epic (`discord-nitro-gift.com`, `steamcommunnity.com`), bare-address links, "free Nitro" style messages, and **hacked accounts** that post the same message in several channels (all copies are removed). [Details](#scam-guard-shared-ban-list-modmail-and-appeals) |
| **Shared ban list** | Servers that share this bot can put their bans on one list (their choice) and decide what happens when someone on the list joins: nothing, tell the staff, or ban. [Details](#scam-guard-shared-ban-list-modmail-and-appeals) |
| **Modmail and ban appeals** | Members write to the bot in a private message and the staff answer in a thread; a banned person writes "appeal" and the staff approve or deny with two buttons. A link to a small **appeals server** in the ban message makes this work even for people who share no server with the bot. [Details](#scam-guard-shared-ban-list-modmail-and-appeals) |
| **Welcome picture** | A picture with the new member's avatar, name and member number goes with the welcome message. [Details](#scam-guard-shared-ban-list-modmail-and-appeals) |
| **Free games** | Watches the Epic Games Store and Steam (Steam's own list of games that are 100% off) and posts every free game, pinging the **🎁 Free Games** role. Members pick that role in the role menu. [Details](#free-games) |
| **Counting** | `🔢・counting` in the Bot Zone: members count 1, 2, 3 … together, one number each, never twice in a row. A wrong number (or a second one in a row) breaks the count, the bot pins a note saying so, and it starts again at 1. [Details](#counting) |
| **Music** | `/music play` with a song name or a link (YouTube, SoundCloud, Spotify songs, albums and playlists…) in `🎶・music`. The bot joins the voice channel you are in, keeps a queue and has volume, skip (or vote to skip), shuffle, loop, saved playlists and an optional 24/7 mode. [Details](#music) |
| **Translate** | Right-click any message → Apps → **Translate**, or `/translate`: only you see the translation, in your language. It and `/remind` also work in private messages with the bot, and (switched on in the Developer Portal) [anywhere else](#translate-and-reminders-everywhere). [Details](#translate) |
| **Live alerts** | A channel and a 🔔 role that exist only when staff run `/config notify setup`: the bot announces when a followed creator goes live on YouTube, Twitch or Kick, or uploads a YouTube video. [Details](#live-alerts) |
| **Brackets, embeds, role menu** | `/bracket Sam, Alex, Jo, Max` draws a random knockout bracket (with a "Shuffle again" button). `/embed` lets staff post a nice embed as the bot without members seeing who wrote it. `🎭・get-roles` has a menu where members pick their own roles, and get them back if they leave and return. |

326 slash commands plus four right-click actions (Report message, Report user, Translate and Save for later); the full list is [at the bottom](#command-reference).

### Where some commands live

Discord allows a bot only 100 top-level slash commands, so many small commands are subcommands of a few bigger ones, and the list you see when you type `/` stays short. The everyday commands (`/balance`, `/daily`, `/work`, `/music`, `/help`, the moderation commands …) are top-level; the table shows where the others are.

| You might look for | Type this |
| --- | --- |
| `/rob place` · `/rob person` · `/rob odds` | `/casino rob place` · `/casino rob person` · `/casino rob odds` |
| `/duel tictactoe` · `connect4` · `rps` · `stats` | `/casino duel tictactoe` · `connect4` · `rps` · `stats` |
| `/heist start` · `/heist odds` | `/casino heist start` · `/casino heist odds` |
| `/fish` · `/mine` · `/hunt` | `/gather fish` · `/gather mine` · `/gather hunt` |
| `/logging` · `/voicelog` · `/membercount` · `/reports` · `/starboard` · `/counting` · `/welcome` · `/verification` · `/warnconfig` · `/selfroles` · `/notify` (staff) | the same words after `/config`: `/config logging`, `/config voicelog`, `/config membercount`, `/config reports`, `/config starboard`, `/config counting`, `/config welcome`, `/config verification`, `/config warnconfig`, `/config selfroles`, `/config notify` |
| `/shopadmin …` (staff) | `/economy shopadmin …` |

Typing `/config` (or `/casino`, `/gather`) in Discord and pressing Tab lists what is inside. If a member says a command is "missing", this table is usually the answer. Discord can take a little while (restart Discord with Ctrl+R) to show a new list of commands.

## Set it up

### 1. Create the bot

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) → **New Application**.
2. **Bot** tab → **Reset Token** and copy it. Treat it like a password.
3. On the same tab, under **Privileged Gateway Intents**, turn on both:
   - **Server Members Intent** (joins/leaves, anti-raid, role logging)
   - **Message Content Intent** (AutoMod has to read messages)
4. Invite it with this link (replace `YOUR_APP_ID` with the *Application ID* from the General Information tab):

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot%20applications.commands&permissions=8
   ```

   `permissions=8` is **Administrator**. With it the bot can create and move channels and roles, hand out permissions to the Owner and Admin roles, and deny permissions in the Muted role, so `/setup` never stops half way for a missing permission. Only invite it to servers you run, and keep your token private. You can see which permissions it has at any time with `/config show`.

   If you invited the bot with an older link (one that didn't give it Administrator), open the new link and authorize it again: re-inviting a bot that is already in your server updates its permissions, and then run `/setup` again.

### 2. Run it

**On Windows:** unzip the folder, then double-click **`start-bot.bat`**. The first time it sets itself up (needs [Python](https://www.python.org/downloads/) with "Add python.exe to PATH" ticked: **3.13 is the best choice**; 3.10 to 3.14 work, but 3.15 is too new for the music add-ons yet. If you have several, it picks the best one by itself); after that it just starts the bot. Keep the window open while the bot should be online, and close it to stop the bot.

**On a Raspberry Pi 5:** follow the step-by-step guide in **[RASPBERRY-PI.md](RASPBERRY-PI.md)**. The short version: put this folder on the Pi and run `./install-pi.sh`. It installs everything the bot needs, and from then on the bot starts by itself whenever the Pi turns on and starts again if it ever crashes. To update later, unpack the new version next to the old one and run `./install-pi.sh --from ../old-folder` in the new one: it brings your `data` and `.env` along.

**Anywhere else (or by hand):**

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Your settings live in the file named **`.env`** next to `main.py`. The copy of the bot you were given already has your bot token filled in. If you start from scratch, copy `.env.example` to `.env` and paste your token after `DISCORD_TOKEN=`. **Never share `.env` or the zip it's inside**: anyone with the token controls your bot (if it leaks, press *Reset Token* in the Developer Portal and paste the new one into `.env`).

**Optional keys** for live alerts (`YOUTUBE_API_KEY`, `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET`, `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`) can be added to the same file; see [Live alerts](#live-alerts). The bot works without them.

`DEV_GUILD_ID` is **blank**, which is what you want when the bot is in several servers: the commands are registered for every server it is in. Discord can take a little while to show new commands the first time (up to about an hour). If you used the bot before with a server ID in that line, the bot removes the old copy of its commands from your servers the first time it starts, so nothing shows twice. Fill in one server's ID only if you want the commands in that one server, appearing instantly.

**The bot's picture:** `assets/bot-avatar.png` is a picture for the bot. In the Developer Portal open your application, **General Information → App Icon** (and **Bot → Icon**), and upload it. The name is set on the same page: *The One and Only Bot*.

### 3. First five minutes in your server

1. **Drag the bot's role above the roles it should moderate** (Server Settings → Roles). When the bot joins it gets its own role, and Discord puts that role at the **bottom** of the list. Even with Administrator, a bot can't move or give out a role that sits above its own, so roles that were already in your server stay where they are until you drag the bot's role above them. Roles the bot creates itself always go under it.
2. Run **`/setup`** (you need the Administrator permission). It asks you to confirm, then builds everything below. Add `staff_role:@Mods` to use your own moderator role, or leave it empty and a **Staff** role is created.
3. Give your moderators the **Staff** role (or your own staff role), your senior people **Admin**, and yourself **Owner**. Those roles are what let them see the private channels. Nobody gets them automatically.
4. Add blocked words with `/automod words add`, and look over everything with `/config show`.

### What `/setup` creates

The categories are put in this order, top to bottom: **📌 Start Here**, **🎉 Hangout**, **🔊 Voice Rooms**, **🎫 Tickets**, **✨ Bot Zone**, **🔒 Staff**. They line up one after another starting from where Start Here already is. Categories you made yourself are never moved, so they keep their place.

| Created | Who can see it |
| --- | --- |
| `👥 Members: N` and `🟢 Online: N` voice channels at the very top of the channel list | Everyone can see them; nobody can join |
| **📌 Start Here** category with `✅・verify`, `👋・welcome`, `📢・announcements` and `🎭・get-roles` | Everyone can read; nobody can type, except in `📢・announcements`, where only Staff, Admin and Owner can post (everyone can react). `✅・verify` holds the server rules and the Verify button, `👋・welcome` greets new members, `📢・announcements` is for news and updates, `🎭・get-roles` has the role menu. |
| **🎉 Hangout** category with `💬・general`, `📸・pictures`, `😂・memes` | Same as every normal channel: everyone can chat, and with the [verification gate](#the-verification-gate) on, members only see them after verifying. |
| **🔊 Voice Rooms** category with `➕ Create your room` | Everyone |
| **🎫 Tickets** category with `🎫・open-a-ticket` | The category is private (Staff, Admin, Owner and the bot). `🎫・open-a-ticket` is the one channel in it that everyone can read, and it holds the ticket button. Each ticket opens in this category and is also private to the member who opened it. |
| **✨ Bot Zone** category with `💰・economy`, `📈・xp-levels`, `🎁・free-games`, `🔢・counting`, `🎶・music`, `💡・suggestions`, `⭐・starboard`, `🎂・birthdays` and `🧠・trivia` | Same as every normal channel: with the [verification gate](#the-verification-gate) on, members only see them after verifying. In `📈・xp-levels`, `🎁・free-games` and `🎶・music` members can type, but [only their own commands work](#commands-only-channels); `💰・economy` is for talking and the only place the money commands work (see [which channel each command works in](#which-channel-each-command-works-in)). `🔢・counting` is where the [counting game](#counting) runs. In `💡・suggestions`, `⭐・starboard`, `🎂・birthdays` and `🧠・trivia` only the bot posts (members use the commands and buttons); see [Community tools](#community-tools). |
| **🔒 Staff** category with `#mod-log`, `#event-log`, `#reports`, `#voice-log` | Only Staff, Admin, Owner and the bot. They can read but not type, so the logs stay clean. |
| **Owner**, **Admin** and **Staff** roles, plus **AutoMod Bypass** and **No Embeds/GIFs** | See [Ranks and special roles](#ranks-and-special-roles). |
| 13 **level roles** (🌱 Newcomer … 🏆 The One and Only), **🎁 Free Games**, **📢 Announcements**, **🎉 Giveaways** and **🎮 Gamers** roles | No permissions at all: they are only colours and pings. |
| **Member** role (given by the Verify button) | Shown separately in the member list; has the normal member permissions |
| **Muted** role, blocked from talking in every channel | — |

It also switches on AutoMod, **anti-raid** (8 joins within 10 seconds starts raid mode), **anti-nuke**, automatic punishments (3 warnings → 1 hour timeout, 5 → 3 day ban) and 30-day warning expiry. Skip the voice parts with `voice:False` or `member_count:False`, the welcome channel with `welcome:False`, and everything in the Bot Zone (economy, XP, free games, counting, music, suggestions, starboard, birthdays, trivia, role menu) with `bot_zone:False`. The [live-alerts channel](#live-alerts) is **not** part of `/setup`: it appears only when staff run `/config notify setup`. The [verification gate](#the-verification-gate) is switched on last, once everything it needs exists; add `gate:False` to skip it. (It hides your channels from new members until they press the Verify button, and everybody already in the server gets Member first.)

- **It checks first, so it doesn't make copies.** Before creating anything, `/setup` looks at every category, text channel and voice channel and works out which ones it made earlier. It recognises them by the ID it remembered; if the database is new (for example you unzipped the bot into a fresh folder) it recognises them by their names instead. The question it asks you says how many it found, how many it will rename or move, and how many are new. A button message that is already posted (verify, tickets, role menu, economy guide) is reused, not posted again. Plain names like `reports` or `mod-log` only count **inside the bot's own categories**, so your own channels with those names are never taken over.
- **If it finds extra copies it tells you and leaves them alone.** It never deletes channels. Delete the copies you don't want yourself, once; the bot keeps using the one it remembers (the oldest, if it has to choose).
- **It is slow on purpose.** It waits about a second after every channel, role or permission change, so Discord doesn't rate-limit the bot. A first run takes a few minutes; a re-run with nothing to change is quick.
- **A server set up by an older version is tidied up, not rebuilt.** `verify`, `welcome` and `open-a-ticket` are renamed (`✅・verify` …), `📌 Start here` becomes `📌 Start Here`, the ticket button moves into `🎫 Tickets`, and the **Verified** role is **renamed to Member** (same role, so everyone who had it keeps it; if you had already renamed it yourself, or there is already a different role called Member, it is left alone and the summary tells you). If you still have a `🤖・ai-chat` channel from before, delete it yourself: the AI chat was removed.
- **The verification gate starts last, and only when it is safe.** `/setup` gives **Member** to everyone already in the server first (about one person per second), then hides the channels from newcomers until they press the Verify button. It refuses to start if your server already hides channels from @everyone (you already use roles) and tells you why; your existing channels are never edited one by one. Use `gate:False` to leave it off, and `/gate off` to switch it off later. Running `/setup` again after `/gate off` switches the gate on again unless you add `gate:False`.
- **The rules are basic on purpose** (be respectful, no spam or ads, keep it appropriate, protect privacy, use the right channels, follow Discord's terms). To use your own, post a new button message with `/config verification setup title:… description:…`. If your server already had the button from an earlier `/setup`, the rules are added to that message once.
- **The welcome message** is `Welcome to {server}, {user}! …` and points new members at `✅・verify`. Change the channel or the text with `/config welcome set`, or switch it off with `/config welcome off` (a re-run leaves it off). If a welcome channel is already set, `/setup` keeps it and doesn't make a new one.
- **It's safe to run again.** It reuses what it made earlier, recreates anything you deleted, and puts the private permissions back. The moderation defaults (AutoMod, punishments), anti-raid and anti-nuke are switched on only the first time, so a re-run never undoes your changes (for example, if you turned anti-raid off with `/raid config auto_detect:False`, it stays off). If a step fails (for example a missing permission) the summary says which one, and everything else still gets done.
- To use different channels, set them afterwards with `/config modlog`, `/config eventlog`, `/config reports channel`. `/setup` leaves a setting alone if its channel still exists.

Run `/config show` any time to see every setting and a ✅/❌ checklist of the permissions the bot has.

## Ranks and special roles

`/setup` creates these roles, or uses ones you already have with the same name. For **Owner, Admin, Staff and Member** it also puts the permissions below on the role and turns on *Display role members separately from online members* (so they show as their own groups in the member list). It does this every time it runs, and it only ever **adds**: anything you gave those roles by hand stays. A role you renamed, or the one you gave as `staff_role`, is never touched. **Nobody gets Owner, Admin or Staff automatically**: you hand them out in Server Settings → Members. Member is given by the Verify button.

| Role | What it is for |
| --- | --- |
| **Owner** | The top rank, just under the bot's own role. Has the **Administrator** permission, so it can do everything. |
| **Admin** | Second rank, under Owner. Has **every permission except Administrator**. |
| **Staff** (or the role you give as `staff_role`) | Third rank, under Admin: your moderators. Has the **basic moderation tools**: View Audit Log, Manage Messages, Manage Threads, Manage Nicknames, Kick Members, Timeout Members, and Mute / Deafen / Move Members in voice. It can't ban or manage the server or roles; give it those by hand if you want. |
| **Member** | What the Verify button gives. Has the **normal member permissions**: see channels, read history, chat, react, embed links and attach files, use commands, join and speak in voice, change nickname. |
| **AutoMod Bypass** | AutoMod ignores the member completely. **Only staff can give it**, with `/bypass give @member` (`/bypass remove`, `/bypass list`). |
| **No Embeds/GIFs** | You give it **by hand**. The member can still talk, but can't post embeds, link previews, GIFs or uploads. |

- **Owner, Admin and Staff** all see the private channels and tickets, can close any ticket, can use `/bypass`, can type in the commands-only channels, and are **never muted or timed out by AutoMod**. (People with Manage Messages or Administrator were already exempt from AutoMod.)
- **Discord only lets a bot hand out permissions it holds itself.** The invite link above gives the bot Administrator, so **Owner** gets Administrator and **Admin** gets everything else. If the bot was invited without it, the summary says so, and Owner and Admin get only the permissions the bot does hold (tick Administrator on the bot's role in Server Settings → Roles, then run `/setup` again).
- **Member can see the channels that `/setup` makes** (and chat, react and join voice) even if your server's @everyone role can't see any channel, because the Member role carries those permissions itself. Private channels (Staff, Tickets) still hide from Member, and the Muted and No Embeds/GIFs roles still win over it.
- **`/setup` puts the roles in a fixed order**, top to bottom, with one request to Discord:
  1. **Owner**, **Admin**, **Staff** (just under the bot's own role)
  2. your own roles and the special ones (AutoMod Bypass, No Embeds/GIFs, Muted), staying in the order they already had
  3. **Member**
  4. the 13 **level roles**, best first: 🏆 The One and Only … 🌱 Newcomer
  5. the roles from `🎭・get-roles` (📢 Announcements, 🎉 Giveaways, 🎮 Gamers, 🎁 Free Games and any you add with `/config selfroles add`) at the very bottom

  Run `/setup` again after adding a role to the menu and it goes to the bottom group. The bot asks Discord for the current positions before it moves anything (what it remembers can be out of date just after it made roles), sends the move in one request, then checks afterwards that the order really changed. If it didn't, the bot numbers the roles afresh and tries once more before it reports a problem. Only roles the bot is allowed to move are touched: other bots' roles and roles above the bot's own keep their place (the summary names any it couldn't move, with their positions). If Discord refuses the whole move (Manage Roles missing, say), the summary tells you the order to drag them into yourself. Re-running `/setup` doesn't move anything when the roles are already in order.
- **AutoMod Bypass** is for someone you trust but whom AutoMod keeps catching (a bot-like friend who pastes links, a streamer). `/bypass` is open in the command menu but checks every time that you are staff. It refuses bots and roles above the bot's.
- **No Embeds/GIFs** denies *Embed Links* and *Attach Files* for the role in every channel and category, and in every channel created later. Pasting a GIF link or using Discord's GIF picker then shows no preview, and uploads are refused. Tickets are left out on purpose, so the member can still show staff a screenshot. **Limit:** if a channel explicitly *allows* Embed Links to the member themselves, or to another role they hold, Discord lets that allow win.
- **The role menu never hands out any of these roles**, and members can't remove their own No Embeds/GIFs through it.

## The Bot Zone

`/setup` builds all of this for you (or run the small setup command of each part: `/economy setup`, `/xp setup`, `/freegames setup`, `/config counting setup`, `/music setup`, `/config selfroles setup`, each of which creates its own channel in the **✨ Bot Zone** category if it isn't there yet). Everything is stored in the same database file as the rest of the bot.

### Economy

Coins are earned by chatting (every level-up pays coins), and with these commands. Everything is a slash command, and the member commands **only work in `💰・economy`** (see [which channel each command works in](#which-channel-each-command-works-in)). `/deposit`, `/withdraw` and the staff commands reply privately; the rest are shown in the channel, so everyone can watch the robberies.

| Command | What it does |
| --- | --- |
| `/daily` | 200 coins, +25 for every day in a row (up to 30 days). Come back within 48 hours to keep the streak. Once every 20 hours. |
| `/work [job]` | Pay is random each time (10% of shifts are "lucky" and pay +50%). Once every 30 minutes. Better jobs unlock with your level: Pizza Delivery and Janitor (level 0), Fisherman (5), Taxi Driver (10), Chef (20), Programmer (30), Streamer (40), Astronaut (55), Scientist (70), CEO (85). The best job pays 2,200 to 5,000. |
| `/casino rob place` | Pick a place. Success pays loot; getting caught costs a fine. You need enough coins in your wallet to cover the fine. One attempt per hour (places and people share that timer). |
| `/casino rob person @member` | 45% chance to steal 10-30% of their **wallet** (at most 25,000). If you are caught you pay 15-30% of your own wallet to them. Coins in the **bank** can't be robbed. A robbed member is protected for 30 minutes. They need at least 200 coins and you at least 300. |
| `/crime` | Once an hour. It works 6 times in 10 and usually pays more than a shift at your level; otherwise you pay a fine (from your wallet first, then your bank). |
| `/lottery buy [tickets]`, `/lottery info` | The weekly lottery, see below. |
| `/pay @member amount`, `/deposit`, `/withdraw`, `/balance`, `/richest` | Amounts can be written `250`, `1.5k`, `2m`, `50%`, `half` or `all`. |

The places, with their real odds (also shown by `/casino rob odds`):

| Place | Chance to succeed | Loot | Fine if caught |
| --- | --- | --- | --- |
| 🏪 Corner Store | 65% | 150-450 | 100-250 |
| 🏧 ATM | 55% | 300-900 | 200-500 |
| 💎 Jewelry Shop | 40% | 800-2,500 | 500-1,200 |
| 🏦 Bank | 30% | 4,000-10,000 | 1,500-3,000 |
| 🎰 Casino Vault | 20% | 20,000-45,000 | 6,000-10,000 |

**Staff:** `/economy give @member amount`, `/economy take` (wallet first, then bank), `/economy set wallet [bank]`, `/economy reset` (also clears their cooldowns), `/economy status`. Every change is written to the mod-log with who did it. Needs Manage Server.

**Weekly lottery.** A ticket costs 100 coins and one member can hold up to 50. Every Sunday at 8 pm (the clock of the computer the bot runs on) one ticket wins the whole pot, and the winner is announced in `💰・economy`. With only one player, the tickets carry over to the next week. Staff: `/economy lottery` switches it on or off and sets the price (switching it off refunds every ticket).

**Bank interest.** Once a day the coins in the bank earn 1% (at most 1,000 coins per member per day). Staff: `/economy interest percent:0` switches it off, or set up to 10% and a different daily limit.

Both the lottery and the interest are **on from the start**. They can also be set in the dashboard's **Lottery and bank interest** box.

Two commands can never spend the same coins twice: every change is a single database step that refuses to go below zero.

### XP and levels

- Every message earns **25-35 XP**, at most once every 45 seconds. Messages shorter than 4 characters, repeating your last message, and anything in `📈・xp-levels` or in a channel staff switched off (`/xp ignore`) don't count.
- The XP needed for each level grows: level 1 needs 50 XP in total (a couple of messages), level 10 about 1,745 (under an hour of steady chatting), level 50 about 101,700 and **level 100 about 736,000**. At the maximum rate that is roughly 300 hours of chatting (about 24,500 messages), so the top is still a long-term goal.
- **Level roles** replace each other as you climb (you only ever wear the best one):

| Level | Role | Level | Role |
| --- | --- | --- | --- |
| 1 | 🌱 Newcomer | 50 | 💎 Diamond |
| 5 | ⚡ Rookie | 60 | 👑 Elite |
| 10 | 🔥 Regular | 70 | 🌟 Legend |
| 15 | 🛡️ Guardian | 80 | 🐉 Mythic |
| 20 | ⚔️ Warrior | 90 | ☄️ Immortal |
| 30 | 🏹 Ranger | 100 | 🏆 The One and Only |
| 40 | 🔮 Mystic | | |

- **XP pays coins.** Reaching a level pays `150 + 25 × level + level²` coins (level 1: 176, level 10: 500, level 50: 3,900, level 100: 12,650; about 480,000 coins over the whole climb), and each level is paid **once**, ever. On top of that, `/daily` and `/work` pay **+1% per level** (double at level 100), so levelling and the economy feed each other.
- **Time in voice counts too:** 10 XP a minute (times the server's XP speed) while you are in a voice channel with at least one other person, not deafened, and not in the AFK channel or a channel switched off with `/xp ignore`. It is on from the start; `/xp voice enabled:False` switches it off.
- **Level-up messages** go to `📈・xp-levels` as before, or choose with `/xp announce`: where the member was chatting or talking, one channel you pick, or off. `/xp message` sets your own words (`{user}`, `{username}`, `{level}`, `{server}`, `{coins}`); leave it empty for the standard message. Both are also on the dashboard under **XP and levels**.
- Level-ups are announced in `📈・xp-levels` unless you chose otherwise (or where the member was chatting if that channel is gone). `/rank` shows your level, progress bar and position, `/leaderboard` the top members, `/levels` the roles and rewards. They **only work in `📈・xp-levels`**, and that channel allows nothing else (see [which channel each command works in](#which-channel-each-command-works-in)).
- **Staff:** `/xp give` (works like earning it, so level coins are paid), `/xp take`, `/xp setlevel` (pays **no** coins, so staff can't hand out money by accident), `/xp reset`, `/xp multiplier 2` for a double-XP weekend, `/xp ignore #channel`, `/xp off|on`, `/xp status`.
- <a id="prestige"></a>**Prestige.** Level 100 is not the end. After it, **21,550 more XP** (the size of a "level 101", shown in `/rank` as the bar to *prestige*) and you **prestige**: your level and level role start again from the bottom, the bot announces it, and your **prestige count goes up by one**. **Every prestige gives +10% XP and +10% coins**, added together (prestige 3 = +30%). The coin boost applies to what the bot pays you for things you do: `/work`, `/daily`, `/sell`, daily quests (and their bonus), trivia, `/wordle`, the weekly contest, the weekly boss's prizes and the profit of a heist. It does **not** apply to gambling winnings, robbing, duels, the market or coins other members pay you, and the coins for reaching a level are still paid only once ever, so climbing again earns no second payout. You keep level 100's perks: the jobs you could do, the `/daily` and `/work` level bonus, boss damage and the level badges. `/rank` and `/profile show` show your prestige, and `/leaderboard` ranks by prestige first, then XP. The XP boost stacks with the shop's double-XP. `/xp reset` and `/xp take` never remove prestige. A lap is about 757,500 XP in all.
- Level roles must sit **below the bot's role** to be handed out (Server Settings → Roles). If one doesn't, levels and coins still work and the log says why.
- Existing members start at zero; nothing is gained retroactively.

### Casino

`/casino coinflip|slots|roulette|blackjack|cups|mines bet:…` (`mines` also asks how many mines you want). Bets are 10 to 1,000,000 coins (`1m` works too) and are taken from your wallet **before** the game, so you can't bet coins you don't have. One casino command every 2.5 seconds.

| Game | How it pays | Return to player |
| --- | --- | --- |
| Coin flip | Win and you get double your bet. The coin lands your way 48% of the time. | 96% |
| Slots | Three the same pays 8x (🍒), 10x (🍋), 15x (🍊), 23x (🍇), 50x (🔔), 100x (⭐) or 300x (💎). Two the same gives your bet back. | about 93% |
| Roulette (European, 0-36) | Red/black, odd/even, low/high pay 2x; dozens 3x; a single number or green (0) 36x. | about 97% |
| Blackjack | Win 2x, natural blackjack 3:2, dealer stands on 17, you can hit, stand or double down (no splitting or insurance). | depends on how you play |
| Cups | Three cups, one ball. Pick the right cup (a 1 in 3 chance) and your bet comes back **3x**. | 100%: a fair game, the house keeps nothing |
| Mines | A 5x5 board with the number of mines **you** choose (1 to 24). Open tiles one at a time: every safe tile raises your payout, a mine loses the bet. Cash out whenever you like. | about 97% |

`/casino odds` shows this in the bot (a game that staff switched off is marked there).

**Switching games off (staff).** `/casino games` (Manage Server) opens a private panel with one button per game: coin flip, slots, roulette, blackjack, cups, mines, duels, robberies and heists. A green button means the game is on, a red one means it is off; press it to switch. **Switch all on** and **Switch all off** do what they say. It takes effect at once, for everyone in the server, staff included: someone who tries a game that is off gets a private message saying so. Games already being played finish normally. The choice is kept per server (and survives restarts), so another server the bot is in is not affected. `/casino odds` and `/casino games` itself always work.

**Cups.** `/casino cups bet:500` puts three cups on the table; press the one you think hides the ball. If you never press one, the bet is returned after two minutes.

**Mines.** `/casino mines bet:500 mines:5` shows a 5x5 board of buttons (25 tiles) with 5 mines hidden among them. Press a tile to open it: a 💎 raises your payout, a 💣 ends the game and the bet is lost. The payout is always shown (*Cash out now* and what the *Next tile* would pay), and the **Cash out** button, which sits in its own message right under the board (a 5x5 grid uses all 25 buttons Discord allows on one message), pays it out. The more mines, the faster the payout grows, and the riskier each tile is:

| Mines | 1 safe tile | 3 safe tiles | 5 safe tiles | 8 safe tiles |
| --- | --- | --- | --- | --- |
| 1 | 1.01x | 1.10x | 1.21x | 1.42x |
| 3 | 1.10x | 1.44x | 1.95x | 3.28x |
| 5 | 1.21x | 1.95x | 3.32x | 8.32x |
| 10 | 1.61x | 4.90x | 17.16x | 163.03x |
| 24 | 24.25x | | | |

- The payout is the *fair* payout for the chance of surviving that many tiles, minus about 3% for the house, rounded down to whole coins. So a very small bet on the first tile with 1 mine gets only the bet back.
- A game stops by itself, and pays, when you have opened every safe tile or reached **300x** your bet (the same as the biggest slots win).
- The mines are placed when the game starts. Cashing out before opening anything returns the bet. If you stop clicking for 3 minutes you are cashed out automatically.
- Only the player can press the buttons, and each member can have one blackjack, cups or mines game open at a time.
- **If the bot is stopped normally (Ctrl+C in its window, or a restart from the bot), the games still open are ended fairly**: blackjack hands stand, cups bets are returned, mines games are cashed out. **If the window is closed abruptly or the computer loses power, the bets on the table are lost**, so finish your game before you stop the bot.

### Shop, gathering and quests

Everything here works in `💰・economy`, like the rest of the money commands.

**Gathering.** `/gather fish`, `/gather mine` and `/gather hunt` can each be used once every 10 minutes. Each try finds something (or nothing): a boot or a carp, a stone or a diamond, a rabbit or a royal stag. What you find goes into your inventory; `/sell` turns it into coins (`/sell` alone sells everything, or pick one item and an amount). Everyone starts with a basic tool. At the starting tools a try is worth about as much as one `/work` shift per hour, so gathering is a good side income, not a replacement for working.

| Tool | Price | What it changes |
| --- | --- | --- |
| Tier 1 (Sturdy Rod, Iron Pickaxe, Hunter's Bow) | 2,500 | Rarer finds and a better chance of finding anything |
| Tier 2 (Pro Rod, Diamond Pickaxe, Longbow) | 20,000 | Much better odds for the valuable finds |
| Tier 3 (Legendary Rod, Mythril Pickaxe, Legendary Bow) | 100,000 | The best odds; the only way to find the rarest items regularly |

Tools are bought one step at a time (`/buy item:rod1`, then `rod2`, then `rod3`; the same for `pickaxe` and `bow`). The shop also sells **Double XP** for 1 hour (4,000) or 24 hours (50,000), which doubles the XP you earn from chatting (buying more time adds to what you have).

**Roles in the shop.** Staff (Manage Server) can sell roles with `/economy shopadmin add name:"VIP" role:@VIP price:5000 hours:24` (`hours` left out or `0` = for good; up to 20 items). Bought roles are given at once; a timed role is taken away again when it runs out, even after a restart. A role is refused if it has powerful permissions (Administrator, Manage Server …), is one of the staff or restriction roles (Owner, Admin, Staff, Muted …), or sits above the bot's role. `/economy shopadmin remove` and `/economy shopadmin list` do the rest. Staff can also give a member a **timed role** directly, without the shop: `/economy shopadmin grant member:@Sam role:@VIP days:7 hours:0` (taken back by itself, even after a restart), `/economy shopadmin revoke` takes it back early and `/economy shopadmin timed` lists everyone who has a role that runs out.

**Daily quests.** `/quests` shows today's three quests, how far along you are and your streak. New quests start at **midnight UTC** and are the same for everybody in the server. Finishing one pays its coins and XP immediately (announced in the economy channel); finishing all three pays a bonus of 300 coins on the first day and 50 more for each day in a row, up to day 14 (950 coins). Skipping a whole day resets the streak. Things that count: chatting (real messages, at most one every 15 seconds), `/work`, `/gather fish`, `/gather mine`, `/gather hunt`, casino games, `/daily`, `/sell`, a right answer in trivia, 15 minutes in a voice channel **with someone else** (not deafened, not in the AFK channel) and a vote in a poll or suggestion.

### Duels

`/casino duel tictactoe`, `/casino duel connect4` or `/casino duel rps` with `opponent:@Sam` (and, if you like, `bet:500`; `1k`, `2.5k` and `half` work too). Everything is played with buttons in the channel.

- **The other player has 2 minutes to accept.** A bet is only taken when they say yes, from both wallets at once, and is held by the bot while you play. The winner gets both bets. A draw gives each player their own bet back. A refused challenge or one nobody answers costs nothing, because no coins were taken yet. A bet is between 1 and 1,000,000 coins, and both of you need that much in your wallets when you challenge and again when the other player accepts.
- **Think for up to 90 seconds per move**, or you forfeit. In Rock-Paper-Scissors each player picks in secret and the bot shows both choices together.
- One duel at a time per member. You can't duel yourself or a bot.
- `/casino duel stats` shows wins, losses, draws and the coins won. Winning duels earns the ⚔️ First Blood and 🤺 Duelist badges.
- If the bot restarts in the middle of a game, the game is called off and every bet that was held is paid back when it comes up again.

### Daily word game

`/wordle guess word:crane` starts or continues today's game. The secret word has five letters and you have six tries. After each try you see 🟩 (right letter, right place), 🟨 (the letter is in the word, somewhere else) and ⬜ (not in the word). Only you see your board.

- **Everyone in the server gets the same word**, and a new one starts at midnight by the bot computer's clock. Every word comes up once before any repeats, in an order that is different in every server.
- **Prize** for solving it: 1,000 coins on the first try, then 800, 600, 450, 350 and 250 on the sixth. Solving it on consecutive days adds **25 coins for every day in a row**, up to 10 days' worth. A missed day or a failed game starts the streak over.
- When you finish, a **Share** button posts your coloured squares in the channel without giving away the letters.
- `/wordle status` shows today's game and your record, `/wordle top` the best streaks in the server.
- The bot does **not** check that a guess is a real word: any five letters are accepted (it only keeps you from trying the same one twice).

### Pets

You can have one pet. `/pet adopt species:Cat name:Whiskers` costs coins once:

| Pet | Price | Adds to what you `/sell` (at level 20) |
| --- | --- | --- |
| 🐟 Goldfish | 500 | up to 3% |
| 🐹 Hamster | 1,000 | up to 4% |
| 🐰 Rabbit | 1,500 | up to 5% |
| 🐱 Cat | 2,500 | up to 6% |
| 🐶 Dog | 2,500 | up to 6% |
| 🦜 Parrot | 4,000 | up to 8% |
| 🦊 Fox | 6,000 | up to 9% |
| 🐉 Dragon | 25,000 | up to 10% |

- **Looking after it.** Food drops from full to empty in 2 days, fun in 1 day. `/pet feed` costs 50 coins (+20 XP) and works once the food bar is under 90%; `/pet play` is free (+15 XP) and works once the fun bar is under 90%. A pet that is starving or lonely adds nothing until you look after it again.
- **Levels.** A pet levels up with XP, up to level 20. A new pet already adds about a fifth of its top bonus, the rest comes with levels.
- `/pet show` (yours or someone else's), `/pet rename`, `/pet top` and `/pet release` (asks you to confirm; the adoption price is not paid back).

### Market and auctions

Sell the things you found with `/gather fish`, `/gather mine` and `/gather hunt` to other members instead of to the shop.

- **Fixed price:** `/market sell item:Diamond quantity:3 price:1.5k` puts them up at your price (the price is for all of them). Anyone can `/market buy`, `/market browse` shows what is for sale, `/market mine` your own listings and `/market cancel` takes one back. **The bot keeps 5% of every sale.** You can have 10 listings; one nobody buys within 7 days comes back to you.
- **Auctions:** `/market auction start item:Diamond start_price:1k hours:24` (1 to 72 hours, 3 running at once). `/market auction bid` must beat the last bid by at least 5% (and 1 coin). The best bidder's coins are held and the one who was outbid gets theirs back immediately. A bid in the last 2 minutes adds 2 more minutes, so nobody can win by sniping. When it ends the bot pays the seller (minus the 5%) and hands over the goods; with no bids the goods go back. `/market auction list` shows what is running, `/market auction cancel` calls yours off while nobody has bid.
- The goods leave your inventory the moment you list them, so they can't be sold twice. If the bot restarts, whatever was held is returned.

### The weekly boss

Every Monday a boss appears in the economy channel (a Slime King, a Frost Dragon, a Giant Crab …). Everyone in the server fights it together.

- **`/boss attack`** once an hour: about 100 damage for a new member, more at higher levels (up to 3.5 times as much at level 50). `/boss status` shows its health and who has hurt it most.
- **Its health** is 200 per member of the server (at least 5,000 and at most 200,000), and it stays until it is beaten or runs away at the end of the week (a boss that shows up late in the week stays at least 2 days).
- **Beat it** and half of its health is paid out in coins, shared by the damage each member did. Whoever lands the last hit also gets 10% of that prize on top. **If it gets away**, those who fought it still share a quarter of the prize.
- Staff (Manage Server): `/boss spawn` brings in a boss now (if none is being fought), `/boss auto enabled:False` stops the Monday bosses. They appear by default in every server that has an economy channel.
- Hitting the boss earns the 🗡️ Boss Fighter and 🐉 Boss Slayer badges.

### Heists

`/casino heist start fee:1k` asks the channel to join a bank job. Everyone who presses **Join** puts in the same fee (10 to 1,000,000 coins); the organizer presses **Go** when the crew is big enough, or **Cancel**. Otherwise it starts by itself after 60 seconds.

- A crew is **3 to 10 members**. With fewer than three, or if it is cancelled, every fee is paid back.
- The job either works or it doesn't. A bigger crew succeeds more often but each member's share is smaller: 3 people win 40% of the time and get **220%** of their fee; 10 people win 62% of the time and get **150%**. On failure the fees are lost. `/casino heist odds` shows the whole table. As in the casino, the odds are slightly against you.
- A heist counts as a casino game for quests and badges (🔓 Safecracker, 🥷 Master Thief).

### Profile cards and badges

`/profile show` (or `member:@Sam`) draws a picture card with the avatar, level, XP bar, server rank, coins, messages, daily streak, the badges earned and a short bio. `/profile bio text:…` sets the line on the card (up to 100 characters, no links); an empty `text` removes it. `/profile style` changes how your card looks: `color:` takes a name (Blue, Pink, Gold …) or a code like `#ff8800`, `background:` is one of Slate, Black, Ocean, Forest, Sunset, Grape, Crimson or Light, and `reset:True` goes back to the usual look. Staff with Manage Messages can wipe someone's with `/profile clearbio`.

- **33 badges** in groups (chatting, levels, money, streaks, activities, games, pets, bosses and heists). `/profile badges` shows the ones you have and how to get the rest. A badge is awarded when you open your profile, and a new one is announced there.
- The picture needs the **Pillow** library. The start file installs it for you; if that can't be done on your computer, `/profile` shows the same information as a normal message and everything else works. Names are drawn with the font that comes with Pillow, so emoji and non-Latin letters in a name are left out of the *picture* (the text version shows them).

### Private reminders

`/notifications` opens a menu that only you can see. Tick what you want a private message about: daily coins, work, fishing, mining, hunting, crime, robbing, the boss attack and the lottery result. The results of `/daily`, `/work`, `/crime`, `/gather` and `/lottery buy` also have a **Remind me** button.

- Nobody gets a message they didn't ask for. Each thing is announced **once** when it becomes ready, and not again until you have used that command again.
- Every reminder has a **Stop these reminders** button. The choice is per server.
- Your privacy settings have to allow private messages from server members. The bot says so right away if it can't reach you.
- If the bot was off for more than 6 hours, the old reminders are dropped instead of arriving all at once.

### The weekly contest

Staff (Manage Server) switch it on with `/weekly setup channel:#announcements`. From then on the bot counts messages and time spent in voice channels, and every Monday it announces the winners and pays them: **5,000 coins for first place, 3,000 for second and 1,500 for third**, in each of the two categories (most messages, most voice time).

- To win a prize you need at least **20 messages** or **30 minutes** in voice that week, so one message can't win.
- Voice time counts only in a channel **with at least one other person**, not deafened and not in the AFK channel. Messages in the counting channel and in the commands-only channels (XP, free games, music) don't count, tiny messages don't count, and at most one message every 15 seconds counts.
- `/weekly top` shows this week's standings, `/weekly last` the last winners. `/weekly off` stops it (a week that is cut short pays no prizes); `/weekly status` shows the settings. Winning the weekly contest earns the 🏆 Weekly Champion badge.
- Weeks start on Monday at midnight by the bot computer's clock. The counts are saved about once a minute, so a crash can lose the last minute.

### Which channel each command works in

The member commands of the Bot Zone only work in their own channel. Used anywhere else, the command is refused with a private message that names the right channel, for example *"🚫 `/daily` only works in #💰・economy. Head over there to use it!"*

| Channel | Commands that work there |
| --- | --- |
| `💰・economy` | `/balance`, `/daily`, `/work`, `/pay`, `/deposit`, `/withdraw`, `/richest`, `/casino` (all its subcommands: the games, `rob`, `duel` and `heist`), `/shop`, `/buy`, `/inventory`, `/sell`, `/gather` (fish, mine, hunt), `/quests`, `/wordle`, `/pet`, `/market` (with its auctions), `/boss status` and `/boss attack` |
| `📈・xp-levels` | `/rank`, `/leaderboard`, `/levels` |
| `🎁・free-games` | `/freegames now` |
| `🎶・music` | `/music play`, `playnext`, `pause`, `resume`, `skip`, `stop`, `volume`, `shuffle`, `loop`, `remove`, `move`, `jump`, `clear`, `queue` and `nowplaying` |

- **It applies to everyone, staff included.** The staff commands (`/economy …`, `/xp …`, `/boss spawn|auto`, `/freegames check`, `/music setup|off|check`) work in any channel. `/profile`, `/weekly` and `/afk` are not tied to a channel either. Threads inside the economy or XP channel count as that channel.
- **To use another channel**, point the feature at it: `/economy setup channel:#bank` or `/xp setup channel:#levels`. The rule follows the channel you pick. (The music channel is always the one `/music setup` makes.)
- **If the channel was deleted** (or the feature was never set up), its commands simply work everywhere until you run `/setup` or the matching `setup` command again.

### Commands-only channels

`📈・xp-levels`, `🎁・free-games` and `🎶・music` are made so that **everyone can type there, but only the commands that belong to the channel work**:

| Channel | Works for members |
| --- | --- |
| `📈・xp-levels` | `/rank`, `/leaderboard`, `/levels` |
| `🎁・free-games` | `/freegames now` |
| `🎶・music` | the `/music` playback commands (`/music play` …) |

- Anything a member writes there is **deleted** (with a short reminder that disappears after a few seconds, at most one every 30 seconds per person; in `🎶・music` the explanation is sent to them **privately** instead, and the short reminder in the channel is only used when their private messages are closed), and any other command is refused with a private message saying where to use it. Reactions and threads are off there too.
- **Staff, Admin, Owner and anyone with Manage Server or Administrator are exempt**, so they can talk and run any command in those channels.
- It only applies to the channels `/setup` made. If you point XP or free games at a channel of your own (`/xp setup channel:#general`, `/freegames setup channel:…`), that channel is left alone and works as normal.
- The bot needs *Manage Messages* to delete the messages. Without it, the commands are still limited but the typing isn't.

### Free games

- The bot looks at the Epic Games Store and Steam every 30 minutes and posts each free game once in `🎁・free-games` (a [commands-only channel](#commands-only-channels)): title, normal price and end time when they are known, a link and the store's picture. The first post of a batch pings the **🎁 Free Games** role (the other posts of the same batch don't, so nobody is pinged five times).
- Members choose whether to get the ping in `🎭・get-roles`. If the bot doesn't have *Mention Everyone*, it makes the role pingable for the moment of the post and switches it back right away.
- `/freegames now` shows what's free at the moment (anyone, only in `🎁・free-games`), `/freegames check` forces a look (staff, any channel), `/freegames setup` picks another channel or role, `/freegames off` stops it.
- **Epic** lists its free games in a public feed, so that part is reliable. The December **holiday mystery games** are included: once Epic reveals a game, the bot posts it (without a "normal price", because Epic doesn't give one for those). A mystery game that hasn't been revealed yet is not posted, since there is no name to show.
- **Steam** comes from Steam's own store list: the games that are on special for nothing (100% off, which you keep for good). Free-to-play games and "Play for free" weekends are not discounts, so they normally don't show up; if one ever does, it is posted like any other free game. Only games are listed, not add-ons (DLC).
- **Steam's list doesn't say when an offer ends**, so Steam posts have no "free until" line (Epic's do). Each Steam game is announced once.
- If Steam's list can't be read (the console shows why, for example `HTTP 429`), Epic's games are still posted, and the bot tries again in 30 minutes. `/freegames check` tells staff which list could not be read.

### Counting

`🔢・counting` (made by `/setup`, or by `/config counting setup`) is a game the whole server plays together. It only works in that channel; the bot ignores numbers everywhere else.

- **Count up by 1:** 1, 2, 3 … Write only the number.
- **One person can't count twice in a row.** Somebody else has to say the next number.
- **A wrong number, or a second number by the same person, breaks the count.** The bot reacts ❌, posts a **pinned note** that says who broke it, why, how far you got, the high score and how many times the count has been broken, and **the count starts again at 1**. The note also repeats the rule about not counting twice. Every new note replaces the last pinned one, so the channel always shows only the latest failure. The rules are pinned at the top too.
- A correct number gets ✅.
- **Chatting is fine.** Only a message that is *just a number* counts. Anything else in the channel is treated as normal talk.
- A wrong number before the very first `1` costs nothing (there is nothing to lose yet): it just gets a ❌.
- If somebody **deletes or edits** the last number, the bot says what the count really is, so the next person isn't confused.
- **Staff** (Manage Server): `/config counting status` shows the current number and the high score, `/config counting reset` starts again at 1, `/config counting set number:` changes the current number (the next number is one more).
- The bot needs *Manage Messages*/*Pin Messages* to pin. Without them it still works, only the notes aren't pinned.

### Music

`🎶・music` (made by `/setup`, or by `/music setup`) is the one place the music commands work.

1. **Join a voice channel.**
2. In `🎶・music`, use **`/music play`** and type a song name, or paste a link. The bot joins the voice channel **you** are in and starts playing.
3. **Every song request is public**: the answer to `/music play` is posted in the channel for everybody to read, and so are pause, skip, stop, shuffle and volume changes (with the name of who did it). Only `/music queue`, `/music nowplaying` and looking up the volume are shown just to the person who asked.

What you can ask for:

- A **song name** (`/music play song:daft punk around the world`), which is searched on YouTube.
- A **link** from YouTube, SoundCloud and many other sites, or a direct link to an audio file (playlists work, up to 50 songs at a time).
- A **Spotify** song, album or playlist link: paste it into the `song` box of `/music play` (copy it from Spotify with *Share → Copy link*). Spotify's own audio can't be played by a bot, so the bot reads the song's name, artist and length from Spotify's public page (no account or key needed) and plays the best matching video from YouTube. From the first few results it picks the one whose title has the song's name and the artist, prefers the studio version and the right length, and skips covers, karaoke, sped-up and slowed-down copies. If it still plays the wrong one, type `artist - song` instead, or paste the YouTube link; the song's name in the bot's reply is a link to the video it chose, so you can click it to check. A playlist or album is read the same way and each song is matched when its turn comes. Spotify changes its pages now and then; if a link can't be read, type the name instead.
- Apple Music, Deezer, Tidal, Amazon Music and Pandora links **can't be played** (their music is protected). The bot says so and asks for the song's name instead.

| Command | What it does |
| --- | --- |
| `/music play` · `/music playnext` | Add a song to the end of the queue, or play it right after the current one |
| `/music pause` · `resume` · `skip` · `stop` | `stop` clears the queue and leaves the voice channel |
| `/music volume` | Shows the volume, or sets it from 1 to 100% |
| `/music queue` · `nowplaying` | What is playing and what is waiting (10 songs a page) |
| `/music remove` · `move` · `jump` · `clear` | Take a waiting song out, move it, play it next, or empty the queue (use the numbers from `/music queue`) |
| `/music shuffle` · `loop` | Shuffle the waiting songs; repeat nothing, the song or the whole queue |
| `/music playlist` | Saved playlists: **save** the songs in the queue now under a name, **play** one, **list** them or **delete** one (see below) |
| `/music setup` · `off` · `check` · `test` | Staff (Manage Server): create the channel, turn the music bot off, check what is installed, or play a short beep to check that sound reaches you |
| `/music options` | Staff (Manage Server): switch **vote to skip** on or off, and **24/7 mode** (the bot waits in the voice channel you are in) |

The "now playing" message also has **buttons** (pause/resume, skip, stop, loop, shuffle, quieter, louder).

Rules of the channel:

- **The music commands only work in `🎶・music`.** Anywhere else the command is refused with a private message that names the channel.
- **Anything else typed in `🎶・music` is deleted**, and the member gets a **private message** explaining that only the music commands work there.
- **Staff, Admin, Owner and anyone with Manage Server or Administrator can type in `🎶・music`** (their messages aren't deleted). The commands themselves still only work in that channel, for everybody.
- To control the music (pause, skip …) you have to be **in the same voice channel as the bot** (staff can always). While the bot is busy for people in one voice channel, someone in another voice channel gets a message saying so instead of taking over.
- The queue holds 100 songs and one member can have up to 50 of them waiting. The bot leaves after 3 minutes with nothing to play, and after 1 minute if everybody has left the voice channel.
- The volume you set is remembered for the server.

**Saved playlists**. While music is playing, `/music playlist` with *Save the songs that are in the queue now* and a name keeps the song that is playing and the ones waiting (up to 50) under that name; *Play a saved playlist* adds them to the queue for whoever asked (so the usual limits of the queue apply, and what doesn't fit is said); *Show the saved playlists* lists them; *Delete a saved playlist* removes one. A server keeps up to 25. They belong to the server, so anybody can play them; only the person who saved one, or staff, can replace or delete it. A playlist remembers each song's page (not a temporary audio address), so it is looked up afresh every time it is played, and a song that has vanished from its site is skipped with a short notice like any other. With `MUSIC_YOUTUBE=false`, songs that came from YouTube are left out when a playlist is played. The names suggest themselves as you type.

**Vote to skip** (off until you switch it on). With it on, `/music skip` and the Skip button only **count a vote** ("🗳️ … voted to skip (1 of 3 votes needed)"); the song is skipped when more than half of the people in the voice channel have voted (the bot itself and other bots don't count, and somebody who voted and left no longer counts). **The person who asked for the song, staff, and a lone listener skip at once.** Each song starts a fresh count. Switch it on with `/music options vote_skip:True` or in the **Music** box on the server's page of the dashboard.

**24/7 mode** (off until you switch it on). `/music options stay:True` while you are in a voice channel (or the **Music** box on the dashboard, where you pick the channel) makes the bot **wait in that channel day and night**: it doesn't leave when the queue ends or when everybody has gone, and it plays whatever is asked. If somebody asks for music from a different voice channel it goes there, and when that is over (or after `/music stop`) it **goes back** to its channel. If it is disconnected or dragged away it rejoins by itself after a few seconds, and a check every 5 minutes catches a connection that was lost silently, after a restart too. To stop it from hammering Discord it tries at most 5 times in 10 minutes (a channel it may not enter, or a person who keeps disconnecting it, never makes a loop); the log says what happened. `stay:False`, or *none* on the dashboard, lets it leave again. Not tested on a real Raspberry Pi or a real voice connection: try it once and look at `sudo journalctl -u discord-bot -e` if the bot doesn't come back.

**What the music bot needs on your computer.** `start-bot.bat` installs it all for you on the first start (a few minutes), from the file `requirements-music.txt`: voice support (PyNaCl and `davey`, which Discord now requires for voice), `yt-dlp` (finds the songs, and `start-bot.bat` updates it every time it starts because YouTube changes often), `deno` (lets yt-dlp work with YouTube) and a copy of `ffmpeg` (turns songs into sound; you don't need to install ffmpeg yourself). It is **optional**: if something can't be installed the rest of the bot still works. In Discord, **`/music check`** shows a ✅/❌ for each part. Run `start-bot.bat` again to retry. **On a Raspberry Pi** `./install-pi.sh` does the same (and also installs `ffmpeg` and the sound library `libopus0` with `apt`; on Linux `/music check` lists Opus as one more part). On other systems install with `pip install -r requirements-music.txt`.

**If the bot shows as speaking but you hear nothing, or songs end with "stopped unexpectedly, so I moved on".** Work down this list; each step tells you something different:

1. **`/music check`** (staff). Every line should be ✅. A ❌ on `ffmpeg`, the voice libraries or Opus is the likely cause: run `./install-pi.sh` again (or `start-bot.bat` on Windows) and restart the bot.
2. **`/music test`** (staff): join a voice channel first, then run it. The bot joins you and plays a short beep that ffmpeg makes by itself (no website involved). If you **hear the beep**, sound reaches Discord fine and the problem is the song's source: try another song, or update `yt-dlp` (restarting the bot does it). If you **don't hear it**, the report shows what the voice connection looks like, which is what to send when asking for help. Things to check on your side: you didn't right-click the bot and tick *Mute* (that is local to you), the voice channel's **Region override** (Edit channel → Overview) is Automatic, and the bot's role has **Connect** and **Speak** there.
3. **The bot's own report.** If a song fails, the message now says why in plain words, taken from ffmpeg (for example the site refused the download, the link expired, or the file is damaged), and the bot retries once before it skips to the next song. Details are in the log (`sudo journalctl -u discord-bot -n 100 --no-pager` on a Pi).

**The most common cause of "the bot shows as speaking but nobody hears anything": voice encryption that never switches on.** Discord requires end-to-end encryption for voice, which the `davey` library provides. The small grey line at the bottom of the `/music test` report says **end-to-end encryption active** or **NOT active**; with *NOT active* every listener drops the bot's sound, and nothing is written in the log. In November 2026 `davey` version 0.2 changed how its keys are switched on, and `discord.py` 2.7 doesn't do that yet, so a computer that installed the newest `davey` ends up silent. The bot keeps `davey` at 0.1.x (`requirements-music.txt`), `/music check` shows a ❌ on the *Voice encryption (davey)* line with the fix if the wrong one is installed, and `/music play` says so instead of playing into silence. To fix a computer by hand, in the bot's folder run `.venv/bin/pip install "davey<0.2"` (on Windows `.venv\Scripts\pip install "davey<0.2"`) and restart the bot. When a newer `discord.py` supports `davey` 0.2 the bot notices by itself and the warning goes away.

Besides that, voice needs a UDP connection, so a router, firewall or VPN that blocks UDP also shows up as "connects but silent".

**Please know:** this works by reading songs from YouTube and other sites with `yt-dlp`. That is **against YouTube's terms of service** (and SoundCloud's terms also limit how other programs may use its audio), and sites sometimes block or change things, so now and then a song won't play or `yt-dlp` needs an update (restarting with `start-bot.bat`, or running `./install-pi.sh` on a Pi, updates it). Use it at your own risk, and keep it to a server you run. It also uses your home internet connection for every listener's audio, which is fine for one server and a bit much for a big one.

**To keep YouTube out of the music bot**, add the line `MUSIC_YOUTUBE=false` to the `.env` file and restart the bot (the line is already there, set to `true`). Then names are searched on **SoundCloud** instead, YouTube links are refused with a private message, nothing from YouTube is ever searched, queued or played, and `deno` is no longer needed. Spotify songs are then matched on SoundCloud, so the version that plays can be a different upload, and many big-label songs aren't on SoundCloud at all (or only as a 30-second preview). After changing it, run `/music setup` once so the pinned how-to message is updated.

**If YouTube says "prove you're not a robot" (the cookies option).** YouTube sometimes blocks computers it thinks are bots, and the bot can't tell in advance whether yours will be one of them. The songs then fail with *"That site is asking me to prove I'm not a robot"*. The usual cure is to let the bot present a logged-in YouTube session. It is **optional and it has real risks**, so read them first:

- A cookies file **is a login to that Google account**. Anyone who gets the file can use the account. Never share it, post it or send it in a bug report.
- Use a **separate Google account made for this**, never your own. Sites may flag accounts that behave like a program, so that account can end up limited or banned. This is still against YouTube's terms, like the rest of the YouTube support.
- YouTube changes the cookies of accounts that stay signed in to a browser, which breaks an exported file. The advice is to sign in inside a **private/incognito window**, export the cookies for `youtube.com` from there, and close that window straight away. Even so the file stops working after some weeks and has to be exported again.
- Be careful with browser add-ons that export cookies: they can read every site you visit. A once-popular "Get cookies.txt" add-on turned out to be malware. Use one you trust, ideally open source and working locally, and remove it afterwards. The yt-dlp project's FAQ ("How do I pass cookies to yt-dlp?") describes the current recommended way.

Then: save the cookies as a Netscape-format text file, put it in the bot's folder next to `.env` (on a Raspberry Pi copy it over like the bot's other files), add `MUSIC_COOKIES_FILE=cookies.txt` to `.env` and restart the bot. `/music check` then lists **YouTube cookies — found**, or says why the file can't be used (not found, empty, wrong format). The bot never changes your file: every lookup uses a short-lived private copy that is deleted again, nothing from it is written to the log, and backups never include it. It is only used for YouTube, and not at all when `MUSIC_YOUTUBE=false`.

### Translate

Slash commands can't be sent *as a reply* to a message in Discord, so the bot offers the closest thing:

- **Right-click (or long-press) a message → Apps → Translate.** Only **you** see the translation (a private message that nobody else can see). It shows the translation, which language it came from, and a link back to the original.
- **`/translate`** does the same from the chat box. With nothing filled in it translates the **latest message from someone else** in the channel. You can also give it `text:` to translate, or `message:` with a message link (right-click a message → Copy Message Link), and `to:` to choose the language (start typing and pick from the list).
- **Which language?** The one you pick in `to:`; otherwise the one you saved; otherwise your **Discord language**. Add `remember:True` with a language to keep it for the right-click Translate too. `to:default` goes back to your Discord language.
- It reads message text, the text of embeds and forwarded messages. Links, emoji and pictures are left alone. Very long messages are cut (the answer says when only the first part was translated).
- One translation every 3 seconds per person.
- **How it works:** it uses Google Translate's free web address (no key, no account) and falls back to MyMemory if that fails. Both are free services that can slow down or refuse; if neither answers, you get "try again in a minute". Messages are sent to those services to be translated.

### Translate and reminders everywhere

`/translate` and `/remind` work in **private messages with the bot**. You can also let people add the bot to **their own account**, which makes those two (and right-click → Apps → Translate) usable in any server or group chat:

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), pick your bot, then **Installation**.
2. Under **Installation Contexts** switch on **User Install** (keep **Guild Install** on).
3. Under the default install settings for **User Install**, make sure the scope `applications.commands` is there. Save.
4. Restart the bot (on the Pi: `sudo systemctl restart discord-bot`).

Then people use the install link on that page and choose *Add to My Apps*. Every other command still needs the bot to be in the server. Outside your servers the bot can't read the channel, so give `/translate` the words in `text:` or use the right-click menu. Without this step nothing changes.

In `/remind me` (and the note of `/lfg post`) type `\n` to start a new line.

### Live alerts

A channel for "X is live!" and "X uploaded a video!". It is **not** part of `/setup` and nothing exists until staff ask for it:

1. **`/config notify setup`** (Manage Server) creates `📡・live-alerts` in the ✨ Bot Zone (nobody can type there) and the **🔔 Live Alerts** role. The role is added to the **`🎭・get-roles`** menu, so members pick it to get pinged (and pick it again to stop).
2. **`/config notify add`** follows a creator: choose the platform (YouTube, Twitch or Kick) and type their name or link, for example `@mkbhd`, `twitch.tv/shroud` or `kick.com/xqc`. `/config notify remove` stops following, `/config notify list` shows who is followed (up to 25 creators).
3. The bot looks about **every 4 minutes**, so an alert can arrive a few minutes after the stream starts. It posts a card with the title, game, picture and link and pings **🔔 Live Alerts**. For YouTube it also announces **new uploads**.
4. **`/config notify off`** (it asks you to confirm) deletes the channel, the role and the follow list. If somebody deletes the **channel** themselves, the bot also removes the role and the follow list by itself, and the role disappears from the role menu. `/config notify setup` makes everything again.

- **No surprise pings:** when you add a creator, whatever they already have (a stream that is live right now, old videos) is remembered, and only **new** things are announced.
- **Members add or remove creators?** Following creators is a staff action (`/config notify add|remove` need Manage Server), so the list stays tidy. Everybody can choose whether to get the ping with the role.
- `/config notify check` shows what works and what is missing.

**Keys (all optional).** The bot checks YouTube without a key. For better results, add free keys to the `.env` file next to `start-bot.bat`, then restart the bot:

| Line in `.env` | What it improves | Where to get it |
| --- | --- | --- |
| `YOUTUBE_API_KEY=` | Makes YouTube **live** detection reliable. Without it the bot reads the channel's web page, which works but can break. Uploads work without it. | [Google Cloud console](https://console.cloud.google.com/apis/library/youtube.googleapis.com): create a project, enable *YouTube Data API v3*, then *Credentials → Create credentials → API key* |
| `TWITCH_CLIENT_ID=` and `TWITCH_CLIENT_SECRET=` | Twitch titles, games and pictures. Without them there is only a basic live/offline backup check. | [dev.twitch.tv/console](https://dev.twitch.tv/console): *Register Your Application* (any name, OAuth redirect `http://localhost`, category *Application Integration*), then copy the Client ID and *New Secret* (Twitch asks you to turn on two-factor login first) |
| `KICK_CLIENT_ID=` and `KICK_CLIENT_SECRET=` | Reliable Kick checks. Without them the bot uses Kick's website, which Kick often blocks. | Kick: *Settings → Developer* on kick.com (you may have to turn on 2-step login first). Create an app and copy its Client ID and Secret |

Keep the secrets private, like the bot token. The Twitch and Kick pages change their layout now and then; if you can't find a button, search for "Twitch developer console" or "Kick developer app".

### Brackets, embeds and the role menu

- **`/bracket names:Sam, Alex, Jo, Max title:Friday Cup`** (anyone) draws a random knockout bracket from 2 to 64 names (separated by commas, semicolons or new lines). With a number of names that isn't a power of two, some players get a bye into round 2. The "Shuffle again" button redraws it (only for whoever made it, or a moderator).
- **`/embed`** (Manage Messages) opens a form (title, message, colour, image link, footer) and posts it as the bot. The reply to the staff member is private and nothing in the post shows who made it. **Moderators can still see who did it:** every embed is logged with the sender in the private mod-log, so the command can't be abused anonymously. You can only post in channels where you could post an embed yourself. Mentions inside the text never ping anyone.
- **`🎭・get-roles`** has a menu where members tick roles to get them and tick them again to remove them. Starter roles: 📢 Announcements, 🎉 Giveaways, 🎮 Gamers and 🎁 Free Games. Staff add more with `/config selfroles add @role` (with an optional label, emoji and description), or **make a brand-new role and put it in the menu in one step** with `/config selfroles create name:"Night Owls" color:purple emoji:🦉 description:"For the late crowd" separate:False` (Manage Server; the bot needs Manage Roles). The colour can be a name (`blue`, `pink`, `gold` …) or a hex code like `#ff8800`; `separate:True` shows the people who have it in their own group in the member list. The new role has **no permissions at all**: it is only a colour and a ping. A name that is already a role is refused (use `/config selfroles add` for that), and the menu holds up to 25 roles (Discord's limit). The menu **refuses roles with powerful permissions** (Administrator, Manage Server/Roles/Channels/Messages, Kick, Ban, Timeout, Mention Everyone and similar) so nobody can give themselves power through it, and roles above the bot's.

## Goodbye messages and returning members

- **Goodbye:** `/config welcome goodbye channel:#somewhere` posts a line when somebody leaves; add `message:` for your own words (`{username}`, `{server}`, `{count}`, `{user}`). `/config welcome goodbye-off` stops it. Also on the dashboard under **Logs, welcome and warnings**.
- **Roles come back:** someone who leaves and rejoins gets the roles they had picked in the role menu or bought in the shop. Staff roles and roles with real permissions are never given back this way. On from the start; `/config selfroles rejoin enabled:False` switches it off. It can only remember people who leave after the bot was updated to version 1.1.

## Community tools

Every one of these is made so a member can use it without asking staff; the staff-only parts are named. Everything is per server: each server has its own polls, suggestions, birthdays and settings.

`/setup` makes the four channels these use (`💡・suggestions`, `⭐・starboard`, `🎂・birthdays`, `🧠・trivia`); each also has its own `setup` command if you want to point it at a channel you already have.

| Feature | What it does |
| --- | --- |
| **Polls** | `/poll create question:"Pizza or tacos?" choices:"Pizza | Tacos | Sushi" duration:2h` posts a poll with one button per choice (2 to 10 choices). Press a button to vote, press another to change your mind, press yours again to take the vote back. The bars update as people vote. `duration` is optional (1 minute to 30 days); without it the poll stays open until `/poll close`. You can have 3 open polls, a server 25. Votes are counted by person, not by click. `/poll list` shows what is open. Only the author or a moderator can close it. |
| **Suggestions** | `/suggest new idea:…` posts your idea in `💡・suggestions` with 👍 Support and 👎 Oppose buttons (one suggestion a minute per member). Staff (Manage Messages) answer with `/suggest approve|deny|consider number reason:…`: the post changes colour and shows who decided and why. `/suggest setup` and `/suggest off` start and stop the box. |
| **Starboard** | A message that gets enough ⭐ reactions (3 by default) is copied into `⭐・starboard` and its count keeps updating. Its author gets a reward once (100 coins by default). The author's own ⭐ and stars from bots don't count, and messages from bots are never put on the board. Messages in channels `@everyone` can't read, and in NSFW channels, are **never** copied. `/config starboard setup channel:… stars:… reward:…`, `/config starboard status`, `/config starboard off`. |
| **Birthdays** | `/birthday set month:… day:…` (only the day and month are kept). On the day the bot posts a wish in `🎂・birthdays`, pays a gift (500 coins by default, once a year per person) and gives a **🎂 Birthday** role until the day ends. `/birthday show`, `/birthday upcoming` (next 30 days), `/birthday remove`. Staff (Manage Server): `/birthday setup channel:… gift:… utc_offset:…` (the time zone for "midnight", e.g. `-6`), `/birthday off`, and `/birthday clear member:…` for someone who asked to be removed. |
| **Bookmarks** | Right-click any message → Apps → **Save for later**: the bot keeps it for you (the text, who wrote it, where it was, a link back; only the names of attached files), sends you a copy in a private message, and tells you if it can't. `/bookmark list` shows them newest first (a list only you can see), `/bookmark remove number:…` forgets one, `/bookmark clear` forgets all. Up to 50 per person. A message from an age-restricted channel is saved as a link alone, and what was saved from a server is deleted when the bot leaves it. |
| **Reminders** | `/remind me when:"1h30m" what:"take the pizza out"` pings you in the same channel when it is time (30 seconds to a year; formats like `45m`, `2h`, `1d`, `1w`, `1h30m`). If the channel is gone or the bot can't write there, you get a private message. A reminder that comes late (because the bot was off) says so. 25 at a time per member; `/remind list`, `/remind cancel`. Only you are pinged, whatever you wrote. |
| **Looking for group** | `/lfg post game:"Valorant" players:5 note:"chill, mic on" hours:2` posts a card with **Join** and **Leave** buttons. The host counts as joined. When it is full everybody is pinged. The host closes it with `/lfg close` (moderators can too), or it closes by itself after `hours` (1 to 24). `/lfg teams teams:2` splits the people who joined into random, even teams. Two open groups per host. |
| **Trivia** | `🧠・trivia` gets a new question every day at a set hour (15:00 UTC unless you change it with `/trivia setup hour:…`): four buttons, one try each, a right answer pays 250 coins (changeable), and the next day's post closes the old question and shows the answer and how many got it. `/trivia play` is a quick private question for 60 coins, once every 15 minutes. Over 100 questions in 10 categories. `/trivia post` posts one now, `/trivia off` stops it (staff, Manage Server). Right answers on consecutive days build a **streak** that pays extra from day 6 (see below), and `/trivia streak` shows yours. |
| **AFK** | `/afk reason:"lunch"` (the reason is optional, up to 100 characters). Anyone who mentions you gets a short note that you are away, since when and why. The note disappears by itself after 30 seconds and is not repeated for the same person in the same channel within 30 seconds. The next time you write (more than 10 seconds after `/afk`) the mark is removed and you are welcomed back. It survives restarts and the notes never ping anybody. In the counting channel and the commands-only channels the bot stays quiet. |
| **Scheduled announcements** | Staff (Manage Server): `/post schedule add channel:#news text:"Game night!" time:18:30 repeat:Weekly weekday:Friday` posts the message by itself every day, week (`weekday`) or month (`day`, 1 to 31; short months use their last day). `time` is `18:30` or `9am`. `/post schedule list` shows the next time of each, `/post schedule remove number:…` stops one. Up to 15 per server. You can ping roles and people; `@everyone` and `@here` are never sent. The times follow the **bot computer's clock**, not your time zone. A post that is more than 2 hours late (the bot was off) waits for its next turn instead of coming at a strange time. |
| **Sticky notes** | Staff (Manage Server): `/post sticky set channel:#rules text:"Be kind!"` keeps a note at the bottom of the channel. When people have written, the bot (after about 4 seconds of quiet, or at most 30 seconds after the first new message) deletes its old copy and posts the note again below. `/post sticky remove` and `/post sticky list`. Up to 10 per server; the bot needs Send Messages and Embed Links there. |

**Trivia streaks.** Your streak is the number of **days in a row** you answered the question of the day correctly. A wrong answer, or a day you skip, ends it (`/trivia streak` tells you, and what your next right answer would pay). Days 1 to 5 pay only the normal prize (250 coins). From **day 6** every right answer pays **more than the day before**, on top of the prize, in coins and XP:

| Streak day | Extra coins | Extra XP |
| --- | --- | --- |
| 1 to 5 | none | none |
| 6 | +50 | +25 |
| 7 | +100 | +50 |
| 8 | +150 | +75 |
| 10 | +250 | +125 |
| 15 | +500 | +250 |
| 20 | +750 | +375 |
| 25 and every day after | +1,000 (the most) | +500 (the most) |

Only the **first question of each day** counts for the streak: an extra question that staff post with `/trivia post`, and the private `/trivia play` questions, don't. The XP is given like XP from chatting (so a level-up pays its level coins as usual); if XP isn't set up or is switched off in the server, only the coins are paid. The streak is kept per server. (The bonus is paid in the bot's coins.)

**Good to know**

- The buttons on polls, suggestions, looking-for-group posts and the daily question **keep working after the bot restarts**. The private `/trivia play` question does not: if the bot restarts while one is open, ask for another.
- The bot needs to be able to see and post in the channel for each feature; the `setup` commands tell you if it can't.

## The voice log

`#voice-log` (in the 🔒 Staff category, made by `/setup`) records what happens in your voice channels, one line each:

| Kind | What is written |
| --- | --- |
| `movement` | Someone **joins**, **leaves** or **moves** between voice channels |
| `moderator` | A moderator **server-mutes**, **server-deafens**, **moves** or **disconnects** someone (and undoes it) |
| `self` | People muting or deafening **themselves** |
| `streams` | Going live (screen share) and turning the camera on or off |

- `/config voicelog setup channel:…` starts it in a channel (or let `/setup` do it), `/config voicelog status` shows where it logs and what is on, `/config voicelog toggle category:… enabled:…` switches one kind off or on, `/config voicelog off` stops it. All four need Manage Server.
- With a voice log running, the [event log](#the-event-log) no longer writes voice events, so nothing appears twice. Turn the voice log off and the event log's voice categories work as before.
- Who moved, muted or disconnected someone comes from Discord's **audit log** (the bot needs *View Audit Log*), and it is **best-effort**: Discord doesn't say who was moved or disconnected, only where to. The bot matches the audit entry with the voice changes it saw in the last 10 seconds; if it can't be sure it says the mover is unknown instead of guessing.

## Keeping the bot healthy

These are for the person who runs the bot. `/botstatus` and `/backup` can only be used by **the owner of the bot application** (or a member of its team), nobody else, whatever their server permissions; they are also hidden from everyone but administrators.

**`/botstatus`** (private) shows how long the bot has been up and its ping, the computer's model and **temperature** (🟢 under 60 °C, 🟡 under 75, 🔴 above; a Raspberry Pi 5 slows itself down at about 80), the load, how much **memory** is used (the computer's and the bot's own), the free **disk** space and the database size, the backup status, the ping status, a **Staying online** part (whether the watchdog is on, how many times the bot started in the last 24 hours and how the run before this one ended: stopped properly, the whole Pi had stopped, or the bot alone crashed), whether music has YouTube on, and the Python, discord.py and yt-dlp versions. On a Raspberry Pi with `vcgencmd` installed it also warns when the **power supply** was too weak (under-voltage), which is the most common cause of a Pi acting strangely. Anything the computer doesn't offer (a Windows PC has no temperature sensor) is simply left out.

**Backups.** The bot copies its database (`data/modbot.db`, which holds every server's settings, XP, coins, cases and so on) to `data/backups/` **every night at 04:00** (the computer's own clock; see `BACKUP_HOUR`). It keeps the newest 7 (`BACKUP_KEEP`) and deletes older ones, and only ever deletes files named `modbot-YYYY-MM-DD_HHMMSS.db`. If the computer was off at 04:00 it makes the backup when it is next switched on. Each copy is made with SQLite's own backup method, so it is safe while the bot is running, and it is **opened and checked** before it is kept; a copy that fails the check is thrown away and the status page says so. It refuses to run when the disk is nearly full instead of filling it.

- `/backup now` makes one immediately; add `send_me:True` to get it as a zip in a private message. `/backup list` shows what is saved.
- **A backup on the same memory card doesn't protect you from the card dying.** Set `BACKUP_COPY_TO` to a folder on a USB stick (it must already exist; if the stick isn't plugged in, the copy is skipped and `/backup now` says so, rather than quietly filling the card), and/or let the bot **send it to you**: every night's backup goes to you as a zip in a private message (skipped if it is over about 9 MB). It is **on by itself**, and it is **one message that the bot edits every night** with the newest backup, so you don't get a new message (or a new notification) each day; if you delete the message, the next night sends a fresh one. The switch is on the dashboard's **Backups** page. Remember that a backup holds **all the members' data of every server**: keep it private.
- Backups never contain the bot token: that lives only in `.env`, which is never copied. The files are readable only by the user that runs the bot.
- **To restore:** stop the bot, then replace `data/modbot.db` with the backup you want (copy it over, keeping the name `modbot.db`) and delete `data/modbot.db-wal` and `data/modbot.db-shm` if they exist; start the bot again. Everything after the backup is gone, so use the newest good one.

**"Is it up?" ping.** Set `HEARTBEAT_URL` in `.env` to the address a monitoring site gives you (for example a free [Healthchecks.io](https://healthchecks.io) or [Uptime Kuma](https://github.com/louislam/uptime-kuma) "push" address) and the bot fetches it every `HEARTBEAT_SECONDS` (default 300, at least 60) **while it is connected to Discord**. If the bot stops, loses its connection or the Pi loses power, the pings stop and the site tells you (by email, phone or Discord, depending on the site). The address usually contains a secret, so the bot never writes it in the log or shows more than the site's name. Leave the line empty to turn it off.

## Keeping the bot online

A bot that goes completely offline and stays offline until somebody switches the Raspberry Pi off and on has usually met one of the following. The Pi service (made by `./install-pi.sh`, see [RASPBERRY-PI.md](RASPBERRY-PI.md)) now guards against each of them:

| What went wrong | What happens now |
| --- | --- |
| The bot **froze**: the program is there but does nothing | The bot tells systemd "still alive" every 15 seconds. When 90 seconds pass without it, systemd ends the bot (which also prints what it was doing into the log) and starts it again, so it is back in about two minutes. |
| The bot is running but **lost its connection to Discord** and doesn't get it back | After `OFFLINE_RESTART_MINUTES` without a connection (default **15**; 0 = never; 5 to 240) the bot ends itself on purpose and the service starts it fresh. This only happens under the service: started by hand, nothing would start it again, so it stays and waits. |
| The program **ended** (a crash, a hiccup while the network was still starting) | The service starts it again 15 seconds later, and never gives up trying. |
| The bot used **far too much memory** and the whole Pi slowed to a halt | The service caps the bot at 1.2 GB; past that only the bot is ended (and started again), not the Pi. |
| The **whole Pi froze** (not only the bot) | `./install-pi.sh` switches on the Pi's hardware watchdog chip, so the Pi restarts itself within about 15 seconds of a total freeze. |
| **Wi-Fi power saving** let the Pi drop off the network now and then | Switched off by the installer (a cable is still better). It applies after the Pi's next restart. |
| After a **power cut** the log was gone, so nobody could say why | The installer keeps the Pi's log across restarts. |

`./install-pi.sh --no-system-tweaks` skips the last three (the changes to the Pi itself); `./install-pi.sh --remove-service` takes them away again. Run `./install-pi.sh` again after updating the bot: it also installs the new service file, and without it the watchdog is not on (`/botstatus` says so).

**Finding out what happened.** `/botstatus` → **Staying online** shows the restarts of the last 24 hours and how the run before this one ended. On the Pi, `sudo journalctl -u discord-bot -b -1 -e` shows the end of the log from **before the last restart of the Pi**: a log that just stops, with no "shutting down" lines, means a power cut or a total freeze (check the power supply; `/botstatus` shows "under-voltage" when the supply was too weak). `sudo journalctl -u discord-bot -e` shows the current one.

**What this can't do.** It can't help when the power is cut or when the router or the internet is down: the bot comes back by itself once they do. For being told when that happens, use the [“Is it up?” ping](#keeping-the-bot-healthy) with a monitoring site. The watchdog and the hardware watchdog were written against the documented behaviour of systemd and the Pi and tested with pretend parts, **not on a real Raspberry Pi**.

## Scam guard, shared ban list, modmail and appeals

**Scam and phishing guard.** It is a rule of AutoMod (so it follows the same on/off switch, exempt channels and staff exemptions, and is in the dashboard's AutoMod table as *Scams and phishing*). It catches three things:

- **Look-alike links.** A link whose address imitates Discord, Steam, Roblox or Epic Games (`discorcl.com`, `steamcommunnity.com`, `discord-nitro-free.xyz`) is treated as a scam, and so is a link made of nothing but a bare address (`http://1.2.3.4/...`) or a link wearing a real brand's name in front of another site (`discord.com.gift-claim.ru`). The real sites (and their subdomains) are never touched, and a site that is wrongly reported goes into the **allowed websites** list of AutoMod.
- **Scam sentences.** "Free Nitro", "you have been selected, claim your gift" and similar bait that comes with a link.
- **A hacked account.** The same message (or the same link) sent to more than the allowed number of channels within the time window (by default 2 channels in 60 seconds) is the sign of a hacked account. Every copy is deleted, not just the last one, and the account is punished as the rule says (by default: timed out).

It can't know every scam: new tricks appear all the time. Treat it as a net, not a wall, and keep your staff alert.

**Shared ban list** (`/config netban status|setup|add|remove|check|list|import`, Manage Server; `add` and `remove` need Ban Members). Both halves are opt-in, per server: **share** (this server's bans are put on the list, with the reason but without the moderator's name; temporary bans and softbans never are) and **what happens when somebody on the list joins**: nothing, an alert in the mod-log channel (or a channel you choose), or an automatic ban. Only the server that put someone on the list (or the bot's owner) can take them off. `import` puts everyone your server has banned on the list (after asking). It only works between servers that have this same bot, and everything a server shares is visible to the other servers: share only what you would say to them out loud.

**Modmail** (`/config modmail setup|off|status|block|unblock|close`, Manage Server). A member sends the bot a private message; the bot asks which server (if several share it) and opens a **thread** in your staff channel. Staff write in the thread and the member gets the answer from the bot; a message that starts with `//` stays in the thread as a private staff note. A **Close** button ends the conversation. Make the staff channel one only staff can see: the bot warns you when everybody can.

**Ban appeals** (`/config appeals setup|invite|prepare|off|status`, Manage Server, and `/appeal` for everyone). When a person is banned (by hand with `/ban` or with `/tempban`) the message they get says how to appeal. They write **appeal** to the bot, choose the server, and fill in a short form; the staff channel gets the appeal with **Approve and unban** and **Deny** buttons (a denial asks for a reason that is sent to the person), and the person is told the answer. After a refused appeal they must wait the number of days you chose (default 7, `0` = no wait).

**The catch, and the easy fix.** Discord only lets a person write to a bot when they share a server with it (or still have an earlier message from it open). A banned person has left your server, so they often get *"Your message could not be delivered"*. The fix is a **small appeals server** that has the bot in it, where nobody can type:

1. **Make a small extra server** (in Discord: **+**, *Create My Own*, *For me and my friends*) and add the bot to it with the same invite link you used for your real server. Giving it Administrator there is fine: it is your own tiny server.
2. **In that small server run `/config appeals prepare`.** The bot makes a read-only channel called `#how-to-appeal` that explains what to do, hides every other channel from newcomers (so nobody can read or write anything else), and shows you a link that never expires.
3. **In your real server run `/config appeals invite link:<that link>`** (or give it when you turn appeals on: `/config appeals setup channel:#appeals invite:<link>`, or paste it into the **Ban appeals** box on the dashboard). The bot asks Discord whether the link is real, tells you if it expires or if it is not in that server yet, and `/config appeals status` shows it.

From then on every ban message has a **How to appeal** part with the link: the person joins the small server (they can't type there), writes **appeal** to the bot in a private message, fills in the form, and the staff decide in your real server as before. They should stay in the small server until they get an answer. One small server can serve all your servers, and it does not need appeals switched on itself.

Safety: `prepare` refuses in a server where appeals are on (that is where bans are decided), and it won't hide channels in a server with more than 50 members (it doesn't look like an appeals server; run it with `lock_others` set to False to only make the channel and the link). The link must be a Discord invite (`discord.gg/…`) to a *different* server; nothing else is ever put in a ban message. Bans made by hand in Discord's own menu send no message at all, so send the link yourself in that case. A person's own Discord privacy settings can still stop a message, and that is out of the bot's hands. `/config appeals invite` with no link removes it.

**Ban-evasion alert** (on by itself; the **Ban-evasion alert** box on the dashboard sets the channel or switches it off). When somebody joins, the bot compares them with the people **banned in this server** (and, when the shared ban list isn't switched off, the people on it): does their **profile picture** match a banned person's? Is their **name like a banned person's** (same name with a number added, different capitals, a look-alike letter such as `0` for `o`)? Or is it a **brand-new account** (under 7 days old) that joined **within half an hour of a ban** here? If so, the staff get **one alert** in the mod-log channel (or the channel you pick) saying what matched and who they look like (with when and where that person was banned). **It never bans, kicks or mutes anybody**: names and pictures are only a hint, so a person looks and decides. To compare, the bot writes down a banned person's names and picture **at the moment they are banned**, so it can only compare with bans it saw (older bans are filled in once, with the names they have now, and without the time of the ban, so the "right after a ban" rule doesn't use them). A common name will sometimes match by chance.

**Invite tracking** (on by itself; needs the **Manage Server** permission, which is what Discord asks for before a bot may read invites). The bot writes down which invite each new member used and who made it, for the **📨 Invites** page and the member page on the dashboard. Discord doesn't say which invite was used: the bot compares how often each invite had been used before and after the join, so it is **a good guess, not a proof**. Two people joining in the same second, an invite that was used up and disappeared, the server's custom link and members who joined while the bot was off show as "couldn't tell". The notes are kept for a year.

**Welcome picture** (`/config welcome picture enabled:true color:#5865F2`, Manage Server). A 900×300 picture with the new member's avatar, their name, the server name and their member number is attached to the welcome message. `/config welcome preview` shows it. It needs the Pillow library (the same one the `/profile` cards use); without it the welcome message is sent without a picture.

**Weekly error report.** Slash commands that stop with an unexpected error are noted (the newest 500 are kept; the dashboard's **Health** page shows them). Once a week the bot sends **you, the owner of the bot**, a private message listing which commands failed and how often. A week without failures sends nothing. Switch it off with `ERROR_REPORT=false` in the `.env` file.

## The dashboard

A small website that runs inside the bot, on the same computer. It is for the person who runs the bot (you), not for members. It is **off until you switch it on**, and it only works on your own network.

**Switch it on.** In the `.env` file set `WEB_ENABLED=true` and a long password after `WEB_PASSWORD=` (at least 8 characters, not a famous password; don't use `#` or quote marks in it), then restart the bot (on the Pi: `sudo systemctl restart discord-bot`). The log says *The dashboard is running* with the address. Open `http://<the computer's name>.local:8080` from a computer or phone on the same network, for example `http://botpi.local:8080`. If the name doesn't work, use the number the Pi shows with `hostname -I`, like `http://192.168.1.20:8080`. On the computer itself it is `http://localhost:8080`.

| Setting in `.env` | What it does |
| --- | --- |
| `WEB_ENABLED` | `true` switches the dashboard on (default `false`). |
| `WEB_PASSWORD` | The password. Without a good one the dashboard does **not** start (and the log says why); the bot keeps running either way. |
| `WEB_HOST` | `0.0.0.0` (default) = reachable from your home network. `127.0.0.1` = only from the computer itself; reach it from your PC through an SSH tunnel: `ssh -L 8080:localhost:8080 yourusername@botpi.local`, then open `http://localhost:8080`. |
| `WEB_PORT` | The port (default `8080`; 1024 to 65535). |
| `WEB_UPDATES` | `true` (default) = the Update page accepts a new bot zip. `false` = the page only explains that it is switched off. See the warning below. |
| `UPDATE_CHECK_REPO` | Optional, blank by default. The GitHub repository where you publish releases, written `yourname/yourrepo`. When it is set, the Update page looks there (at most every 6 hours, and with no password) for the newest release and tells you when it is newer than the running version. See [Newer versions](#the-dashboard). |
| `WEB_LOGIN_ALERTS` | `true` (default) = the bot sends **you** (the owner) a private message when somebody signs in from an address it hasn't seen before, or when an address is locked out for wrong passwords (at most once per address per half hour, and 6 an hour in all). `false` = no messages. |

**What is in it**

- **Overview**: uptime, ping, servers and members, the same status cards as `/botstatus` (it refreshes itself every 15 seconds), **Restart the bot** (asks first), **Back up now** and **Download the newest backup**.
- **Servers**: every server the bot is in. For each one you can change the **logs, welcome and warnings** settings (mod-log, event-log and welcome channels, welcome message, role for new members, whether people are messaged when punished, when warnings expire), **AutoMod** (on or off, every rule with its action and limits, blocked words, allowed websites), **raid protection**, the **XP speed** (when `/xp setup` has been run), which **casino games** are on, the **starboard** (stars needed and reward, once set up), the **welcome picture**, the **shared ban list**, **modmail** and **ban appeals** (with the link to your appeals server), and, **tickets** (the staff role, the category and the *Open a ticket* message, see below), the **ban-evasion alert**, **invite tracking** and the **music** options. It also shows what is switched on in that server and the last cases. Every change goes through the same code as the slash commands, so it takes effect at once.
- **More pages for a server** (buttons on the server's page): **🔎 Find a member** (type a name or an ID, then see that member's cases, notes, XP, coins, appeals, modmail, which invite they came with, and whether they are on the shared ban list or look like a banned person; it only reads, nothing is changed from it), **📨 Invites** (who brought how many new members in the last 30 days and all time, and the latest joins), **🎭 Self-assign roles** (the role menu: add and remove roles, redraw the menu), **📡 Live alerts** (add and remove the YouTube, Twitch and Kick creators the bot announces) and **📁 Cases**.
- **Tickets on the website**: in the server's **Tickets** box choose the staff role, the category for new tickets and the channel, write the heading and text of the message, and press **Save and send the ticket message**: the bot posts the *Open a ticket* button message in that channel. Pressing it again **edits the same message** instead of posting a second one (if somebody deleted it, a new one is posted); a new channel moves the message there. *Save* alone keeps the settings without posting, and *Switch tickets off* turns tickets off (open tickets stay until they are closed). It does the same thing as `/ticket setup`, so each can be used after the other.
- **Activity, temporary roles and the status text**: the server's page has two more buttons, **📈 Activity** (charts of messages, joins and leaves, voice time and the busiest channels; [details](#server-activity)) and **⏳ Temporary roles** (who has a temporary role and when it ends, with a **Remove** button; [details](#temporary-roles)). The top menu has a **Status text** page for the rotating "Watching ..." text ([details](#rotating-status-text)). Saving the status text and ending a role early are written to **History**.
- **Take action** (on a member's page): **warn**, **time out**, **mute**, undo either, or add a staff note. It does what the slash commands do: a case, the mod-log line and the private message. The bot is recorded as the moderator, and the reason ends with *(from the dashboard)*.
- **✉️ Messages**: write a message, a box, or both; **Preview**, **Send now**, or **Schedule** it for a date and time (the Pi's clock; up to 25 waiting). Messages sent from here, or any other plain message the bot posted (paste its link), can be **edited**. `@everyone` and `@here` never ping. A scheduled message is skipped if the bot was off for more than 2 hours past its time.
- **🎉 Giveaways and polls**: start them, end or cancel a giveaway, draw another winner, close a poll.
- **🎫 Tickets**: which tickets are open, and every closed ticket's transcript to read or download. Transcripts are now kept in the bot's database (the newest 500 per server), so they are also in your backups; tickets closed before version 1.1 are only where they were posted then.
- **🩺 What's broken?**: deleted channels and roles that a feature still points to, channels the bot can't post in, roles above its own, and missing permissions, each with how to fix it. It only looks.
- **📋 Copy settings**: copy chosen settings boxes, and the warning punishments, to another server. Channels and roles are matched by name; where there is no match the other server keeps its own. Members' data is never copied.
- **Cases** (from a server's page: *Browse, search and download all cases*): every case of that server, 25 to a page, filtered by member, moderator, action or a word in the reason (click a name to see that member's whole history, with their totals), and **Download as a spreadsheet** (CSV, up to 5,000 cases, with the filters you set). Text that a spreadsheet would run as a formula (a reason starting with `=`, `+`, `-` or `@`) is saved with a `'` in front so it stays plain text.
- **Music**: what is playing in each server, the next songs, and buttons for pause, resume, skip, quieter, louder and stop.
- **Health**: charts of the Raspberry Pi's temperature, memory, disk and load for the last 24 hours or 7 days (a measurement a minute, kept for 7 days; hover a chart for the exact value, or open *Show the numbers*), a warning when the Pi reported a weak power supply or heat trouble, the **slowest commands** (the 15 slowest on average over the last 7 days, with how many times each was used, the average and the worst time, and how many ended in an error; one whose worst time gets close to Discord's 3-second limit is marked; the numbers are kept for 30 days), and the **commands that failed** lately with their error details. A command's time runs from the moment it starts until the bot has finished answering, so for commands that say "thinking…" first (music lookups, for example) it includes that waiting; and a command that never gets an answer is given up on after 15 minutes.
- **Backups**: the backups on the computer, with **Download** for each and **Restore…**. Restoring replaces everything the bot knows with that backup (so it asks you to type RESTORE); it first makes a backup of the data as it is now, keeps the database it replaces (the last 3 are kept as `before-restore-….db` in the data folder), and restarts the bot, which puts the backup in place before it opens its database. It needs the bot to run as the Raspberry Pi service.
- **History**: everything done on the website: sign-ins (with the address), lock-outs, every settings change with *before → after*, restarts, backups, downloads, updates, restores and music buttons. The newest 2,000 entries are kept. Passwords are never written down.
- **Log**: the newest lines of the bot's log (the last 600 are kept in memory), with a level filter and a search. Tokens, passwords and keys are never shown.
- **Update**: see below.

**What it doesn't do.** It is not a copy of all the slash commands: kicks and bans, giving coins, playing a new song, XP level roles and so on are still done in Discord. It can't restart or switch off the Raspberry Pi itself (that needs a system permission the bot deliberately doesn't have). **Restart** and **Update** only work when the bot runs as the Raspberry Pi service, because the service is what starts it again; for a bot started by hand the buttons are greyed out and say so.

**Newer versions.** With `UPDATE_CHECK_REPO=yourname/yourrepo` in `.env`, the Update page has a **Newest version on GitHub** card, and the Overview shows a green line when a newer release is out. It only **looks**: it asks GitHub for the repository's newest published release (never more than once every 6 hours, plus **Check again**), shows its name, date and notes, and links to the release page and its zip file. You download the zip in your browser and drop it on the Update page like any other update, so nothing is installed by itself. The check compares numbers: name your releases with the same kind of numbers as the bot's own version (for example `v14`, or `v1.1` for a bot at 1.0), otherwise it says the running bot is newer.

**Updating from the dashboard.** Open **Update** and drop the new `DiscordBot-v….zip` onto the box (don't unzip it first). The page shows what is in the zip and whether it is newer than the running version. Press **Install** and this happens, one visible step at a time:

1. the zip was already unpacked on the side and checked: it must really be the bot, hold no files that would land outside its folder, no links, no password and nothing absurdly large;
2. your data is **backed up**;
3. new libraries are installed if the new version needs them;
4. the new version is **started once on its own** with an empty throw-away database and no Discord login, to see that it loads. If it doesn't, nothing is changed and the page says what it said;
5. the files are swapped (the old ones are kept in `data/updates/previous`) and the bot restarts. You have to log in again afterwards.

Your `.env`, your `data` folder and the installed libraries are **never** replaced, and a `.env` inside the zip is ignored. If the new version still fails to start three times in a row, `update-guard.sh` (run by `start-bot.sh` before every start) puts the old files back by itself and the Update page tells you so; a version that has run well for a minute marks the update as good. **An update does not reinstall the bot**: the libraries are kept when they didn't change, and only the bot's own files are swapped (the bot is offline only while it restarts). The **Go back** button on the Update page puts the earlier version back by hand (and the version you leave is kept, so you can go forward again). Because it works in place, the bot's folder keeps its old name (for example `discord-mod-bot-v9`) even when newer files are in it; **Overview** and **Update** show the real version. The first move to a version that has the dashboard still has to be done with `./install-pi.sh --from` (see [RASPBERRY-PI.md](RASPBERRY-PI.md)). A data backup is made before every update, but a new version may change the database's layout, so going back after a long time on a newer version can lose what the newer version added: keep the old backups.

**Keeping it safe.**

- **Whoever knows the password can make the bot run any program** (an update is a program). Treat it like the Pi's own password: long, private, not used elsewhere. If you only want to look at things and change settings, set `WEB_UPDATES=false`.
- The page is plain **http**, so the password crosses your home network unencrypted. That is fine on a network you trust; don't use it over public Wi-Fi. For anything beyond that, set `WEB_HOST=127.0.0.1` and use the SSH tunnel above, which is encrypted.
- **Never forward the port on your router** and don't put the dashboard on the internet. To reach it from outside your home safely, use a private network like **Tailscale** (free for personal use): see [RASPBERRY-PI.md](RASPBERRY-PI.md#reaching-the-dashboard-from-away-from-home-tailscale). The dashboard accepts the `….ts.net` names Tailscale gives your devices.
- **On a phone:** open the dashboard in the phone's browser and use *Add to Home Screen*: it then opens like an app, with the bot's crown icon. (It still needs to be on your home network or on Tailscale.)
- Five wrong passwords in 10 minutes lock that address out for 10 minutes. Every form carries a secret number and the page checks where a request came from, so another website can't press the buttons for you; pages only load their own style and script, and everything that comes from Discord (server, channel and member names) is shown as plain text.
- The dashboard was tested with automatic tests and in a real browser against a pretend Discord server. Not tested: a real Discord server and a real Raspberry Pi.

## The verification gate

Without it, the Verify button only hands out the **Member** role. The gate makes that role mean something: **new members see only `✅・verify` until they press the button.**

- **`/setup` turns it on for you** as its last step (add `gate:False` to skip that). You can also use `/gate on` (Administrator) yourself; it needs the Verify button first, so run `/setup` once.
- **Nobody gets locked out.** First the bot gives Member to everyone already in the server (Discord allows about one person per second, so 600 members take roughly 10 minutes; `/gate status` shows progress and it carries on after a restart). Only when everyone has it does the bot take **View Channels** away from @everyone and give it to Member. Bots in the server get Member too, and so does any bot added later.
- **It doesn't edit your channels one by one.** It changes one permission on two roles and makes `✅・verify` readable. That means channels you create later are hidden from newcomers automatically, and channels that were already private stay private (Member is not added to them).
- **Channels that explicitly let @everyone see them stay visible**, such as `👋・welcome` and `🎫・open-a-ticket` from `/setup`. `/gate status` lists everything newcomers can still see. To show another channel (like `#rules`), use `/gate keep #rules`; add `visible:False` to hide it again. Keep in mind they can also *write* there unless that channel's permissions say otherwise.
- **`/gate off`** puts everything back as it was. It only restores settings nobody has changed since, so your own later edits survive. Members keep their Member role (it does nothing without the gate).
- **Safety nets:** it refuses to start if your server already hides channels from @everyone (you already use roles), if the Member role is above the bot, or if the Verify button message was deleted. If the bot can't hand out the role at all, it stops after a few tries and changes nothing. If the Member role is deleted while the gate is on, the gate **switches itself off** so nobody is locked out. `/config verification disable` and moving the button are refused while the gate is on. Anyone it couldn't give the role to can simply press the button.
- **Don't delete `✅・verify` or its button message while the gate is on**: newcomers would see nothing and couldn't verify. `/gate status` and the mod-log warn you if that happens.
- Only Administrators can use `/gate`.

## Anti-nuke

Protects against a hijacked admin account, a rogue admin, or a malicious bot wrecking the server. It counts what each person does inside a time window (60 seconds by default):

| Action | Default limit |
| --- | --- |
| Channels deleted | 4 |
| Roles deleted | 4 |
| Channels created | 8 |
| Roles created | 8 |
| Members banned | 6 |
| Members kicked | 6 |
| Webhooks created | 5 |
| Bots added | 2 |

Separately, giving **@everyone** a dangerous permission (Administrator, Manage Server, Manage Roles, Manage Channels, Kick, Ban, Manage Webhooks, Mention Everyone) counts as an attack straight away, and the bot takes that permission away again.

- **When someone goes over a limit** the bot removes all their roles (they stay in the server), records a case, posts an alert in the mod-log and **DMs the server owner**. Change that with `/antinuke punishment`: `alert` (only warn), `strip` (default), `kick` or `ban`. A bot that goes over a limit is kicked instead, because its power comes from a role that can't be taken away.
- **Only the server owner can change anti-nuke** (turn it off, change limits, trust people), so a hijacked admin account can't just switch it off. Any administrator can look at `/antinuke status`.
- **The owner is never stopped.** `/antinuke trust` exempts other people or bots, for example a ticket bot that legitimately makes and deletes lots of channels. The bot's own automatic actions (AutoMod, anti-raid) are not counted. Bans and kicks done through this bot's commands count against the moderator who ran them.
- **After an attack, what the attacker made is deleted too.** Besides taking the attacker's roles (or kicking them), the bot removes the **channels, roles and webhooks they created** (and, for a bot, the **integrations** it left behind). For a person that means what they made during the burst that tripped the limit (inside the time window); for a **bot** it means everything it made in the **last 24 hours**, found in the audit log, because a rogue bot is not a colleague. The alert in the mod-log lists what was deleted and what was left alone. `/antinuke cleanup mode:…` (owner) chooses whom this applies to: **all** (default: people and bots), **bots** (only bots) or **off** (never delete anything). `/antinuke status` shows the setting.
- **`/antinuke clean user:…`** (owner) does the same on demand for a bot or person, for example a rogue bot that was already handled before you updated, or one that came back. It asks for confirmation first, looks back one day and shows what it removed. **Messages inside a deleted channel can't come back.** It never touches what the server owner or this bot made, roles the bot can't manage (bot roles, roles above its own), channels Discord needs (rules, community updates, system messages) or a category that still holds other channels, and it deletes at most 50 of each kind at a time. The person or bot itself stays in the server: remove or ban it yourself.
- **Be careful with the clean-up and bots you trust.** A setup bot or ticket bot that legitimately makes many channels at once looks the same as an attacker. Trust it first with `/antinuke trust`, and if you'd rather decide yourself set `/antinuke cleanup mode:off`.
- **`/antinuke restore`** (owner) rebuilds the channels and roles deleted in the **latest** attack: names, topics, categories, slowmode, user limits and permission settings. It also points this bot's own settings (mod-log, tickets, verify channel…) at the rebuilt channels. After that, run `/setup` to post the button panels again. **What cannot come back:** messages, pins, threads, webhooks, who had which role, forum and stage channels, bot/integration roles; and rebuilt channels and roles get new IDs, so *other* bots' settings that pointed at the old ones will need fixing. Permission settings the bot doesn't hold itself are left off (Discord's rule).
- **It reacts after the limit is reached**, so a limit of 4 means up to 4 channels are already gone. Lower limits react sooner but can catch your own moderators doing a big clean-up: raise one with `/antinuke limit`, or call it off for a moment.
- **Keep the bot's role at the very top** (just under the owner's). If a person's role is above the bot's, it can't remove it. The alert says so when that happens.
- It needs **View Audit Log** to see what people do (`/antinuke status` shows a checklist).
- It is a safety net, not a replacement for care: only give Administrator to people you trust, and ask your admins to use two-factor login.

## The event log

`#event-log` (in the 🔒 Staff category, made by `/setup`) is where the bot writes what happens in the server. Pick the channel with `/config eventlog`.

| Category | What is written |
| --- | --- |
| `messages` | Messages edited and deleted |
| `members` | **Members joining** (with how old their account is), **members leaving**, **members kicked** (who kicked them and why), nickname changes |
| `roles` | Roles given or taken, roles created or deleted |
| `channels` | Channels created or deleted |
| `voice_mod` | **Moderators server-muting or deafening someone** (and undoing it), **moving** someone to another voice channel, or **disconnecting** them from voice, each with who did it and who it was done to |
| `voice` | Everybody's own voice joins, leaves and moves. **Off by default** (it is chatty) |

- `/config logging status` shows what is on, and `/config logging toggle` switches a category.
- Kicks, moderator mutes and moves are read from Discord's **audit log**, so the bot needs the *View Audit Log* permission. They appear a second or two after the event. A kick is written once, as a kick, and not also as someone leaving.
- Discord's audit log doesn't say *who* was moved or disconnected, only where to and how many. The bot matches that up with the voice changes it saw in the last few seconds; if it can't be sure, it writes the count instead of a name. This part is best-effort.
- Someone muting or deafening **themselves** isn't a moderator action and isn't logged.

## How a few things behave

- **Cases** are numbered per server (`#1`, `#2`, …). Edit a reason with `/case reason`; look one up with `/case view`.
- **Durations** are written `30m`, `2h`, `1d`, `1w`, or combined `1w2d`. A bare number means minutes. Timeouts max out at 28 days (a Discord limit).
- **Tempbans** are stored in the database and lifted by a check that runs every 30 seconds, so they survive restarts. Banning or unbanning someone by hand cancels a pending tempban.
- **AutoMod is off until you run `/automod enable`.** Members with *Manage Messages* or *Administrator*, and anyone with the Staff, Admin, Owner or AutoMod Bypass role, are always exempt, so moderators can't trip it. `/automod rule` changes a single rule's action and limit.
- **Raid mode** removes everyone who joins while it's active. `/setup` switches auto-detection on (default: 8 joins in 10 s → 15 minutes of raid mode; kicks, or bans with `/raid config action:Ban`). Without `/setup` it is off until you run `/raid config auto_detect:True`. `/raid status` shows where it stands.
- **Lockdown** remembers each channel's previous `@everyone` send-permission and restores exactly that on `/lockdown end`.
- **Audit-log sync** needs the *View Audit Log* permission. Actions this bot performs itself aren't double-counted.
- **Purge** scans the last N messages (max 500) and deletes those matching your filters. Messages older than 14 days can't be bulk-deleted, so those are removed one at a time and it takes longer.
- **Welcome placeholders:** `{user}` (mention), `{username}`, `{server}`, `{count}`.
- **Tickets:** members press the button in `🎫・open-a-ticket`, get a private channel (in the same 🎫 Tickets category) visible to them, your support role, Admin and Owner. Closing saves a `.txt` transcript to the mod-log channel (or event-log if there's no mod-log), then deletes the channel. `/ticket setup` can be re-run to change the support role or category; ticket numbers continue.
- **Reports** go to the channel set with `/config reports channel`, or to the mod-log if none is set. Members can file one every 30 seconds.
- **Mute** is a role, not Discord's timeout. `/mute @member 600` mutes for 600 seconds (max one year); muting someone again replaces the old time. The Muted role is blocked from sending messages, reacting, creating threads, using slash commands, speaking and streaming. A check runs every 5 seconds to lift expired mutes, it survives restarts, and leaving and rejoining doesn't clear a mute. New channels get the block automatically; ticket channels are skipped on purpose so a muted member can still reach staff. **Limit:** if a channel explicitly *allows* Send Messages to another role the person has, Discord lets that allow beat the Muted role's deny. For a mute that nothing can override, use `/timeout`.
- **Temporary roles**
  <a id="temporary-roles"></a>`/temprole give @member @Role 7d` (needs **Manage Roles**) gives the role and writes down when it ends; the time can be `30m`, `12h`, `7d`, `2w` or `1w2d` (at least a minute, at most a year). A check every 10 seconds takes the role away when the time is up, and the end time is saved in the database, so a restart in between changes nothing. Leaving and coming back doesn't end it early: the role is handed back for the time that was left. Giving the same role again only changes the end time. A role the member already has for good isn't turned into a temporary one (take it off with `/role remove` first). If somebody takes the role away by hand, or the role is deleted, the bot simply stops keeping track of it. If the role has ended up above the bot's own role, the bot can't take it away; it says so in the mod-log and stops trying. You can only hand out roles below your own highest role, the same rule as `/role add`. `/temprole list [member]` shows who has what and when it ends, `/temprole remove @member @Role` takes it away now, and the dashboard's **Temporary roles** page (a button on the server's page) lists them all with a **Remove** button. Starts and ends are posted to the mod-log channel, but they are not cases, so they don't count towards warnings or show in `/history`.
- **Server activity**
  <a id="server-activity"></a>(dashboard only: there is no slash command) The **📈 Activity** button on a server's page shows the last 7 days, 30 days or 13 weeks: **messages per day** (or per week), the **busiest hours of the day** (in the bot's own time zone), **people joining and leaving**, **time in voice channels**, and the **ten busiest channels** (threads count for the channel they are in). Every chart has a *Show the numbers* table under it, and hovering a bar shows its number. Bots and webhooks aren't counted, and the AFK voice channel isn't either. **Only counts are kept** (how many, and in which hour or day), never who said something or what was said; they are saved once a minute and forgotten after 100 days. Counting starts when the bot first runs with this, so the first days are empty. Time in voice only counts while the bot is running; a restart loses at most the last minute.
- **Rotating status text**
  <a id="rotating-status-text"></a>The dashboard's **Status text** page has a box for your messages, one per line (up to 20, 100 characters each), a choice of *Watching*, *Playing*, *Listening to* or *Competing in*, and how often to change. With the switch on, the bot goes through the messages in order and starts over, one every **10 seconds** by default. Discord only lets a bot change its status about 5 times every 20 seconds, so 10 seconds is the quickest the page accepts (you can go up to an hour). `{servers}`, `{members}` and `{time}` are filled in for you (`Watching {servers} servers` becomes *Watching 3 servers*); anything else in curly brackets is shown as typed. With the switch off, or no messages, the bot shows its usual *Watching the server · /help*. A message that stays the same isn't sent again, so one message (without `{time}`) causes no traffic at all. Saving shows the first message at once. The messages are the bot's, not each server's: every server sees the same text.
- **Voice rooms:** joining the create channel makes a room named "<your name>'s Room" in the same category and moves you into it. You get one room each (rejoining the create channel takes you back to it). **The control panel** is posted in the room's own chat (the 💬 icon next to the room): buttons for **Lock / Unlock** (who can join), **Hide / Show** (who can see the room), **Rename**, **Limit** (these two open a small form) and **Claim**, plus three pick-a-person menus: **Let someone in**, **Block someone** and **Give the room to…**. Only the owner (and staff with Manage Channels) can use them; anyone else gets a private message saying so. The panel's status line updates after each change. If it was deleted, `/vc panel` posts it again. The same things as commands: `/vc lock` stops new people joining, `/vc allow @x` lets one person in anyway, `/vc deny @x` blocks them and removes them if they're inside, `/vc limit`, `/vc rename` (Discord allows two renames per 10 minutes), and `/vc transfer`. If the owner leaves, anyone inside can `/vc claim` it (or press **Claim** on the panel). Staff with Manage Channels can control any room they're in. Moderators and bots can't be blocked from a room. Rooms that were empty or deleted while the bot was offline are tidied up when it starts.
- **Member counters:** `👥 Members` counts people, not bots (`/config membercount setup include_bots:True` to count bots too). `🟢 Online` is Discord's own count of members who are online right now (`online:False` skips that channel); it is approximate and may include bots that show as online. Both update every 10 minutes, because Discord only allows a channel to be renamed twice per 10 minutes.
- **Giveaways:** `/giveaway start prize:Nitro duration:1d winners:2`. Members press the button to enter and press again to leave. When time is up, winners are drawn at random from the people who are still in the server, the message is updated and winners are announced. Giveaways keep running through restarts; one that ended while the bot was offline is drawn when it comes back. `/giveaway reroll` draws again without repeating earlier winners.
- The buttons (verify, open ticket, close ticket, enter giveaway, the voice panel and the role menu) keep working after a restart.

Your data lives in `data/modbot.db` (change with `DATABASE_PATH`). Back that file up.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| The bot went offline by itself and stayed offline | See [Keeping the bot online](#keeping-the-bot-online). Run `./install-pi.sh` again (it adds the watchdog and keeps the log across power cuts), then look at `/botstatus` → Staying online and `sudo journalctl -u discord-bot -b -1 -e` the next time it happens. A weak power supply (`/botstatus` shows "under-voltage") and Wi-Fi are the usual causes. |
| Music: the bot is in the voice channel but there is no sound, or songs end with "stopped unexpectedly" | Run `/music check` (a ❌ on *Voice encryption (davey)* means the wrong `davey` version: the line says how to fix it), then `/music test` while you are in a voice channel (it plays a beep that needs no website; the grey line at the bottom says whether voice encryption is active). See [Music](#music) for what each result means. |
| The dashboard doesn't open | The log (`sudo journalctl -u discord-bot -n 40 --no-pager`) says *The dashboard is running* with its address, or why it didn't start: `WEB_ENABLED` is not `true`, the password is too weak, or another program uses the port (choose another `WEB_PORT`). If `botpi.local` doesn't work from that device, use the Pi's number. See [The dashboard](#the-dashboard). |
| The dashboard says *Too many wrong passwords* | Wait 10 minutes (the lock is per address), then type the password from `.env` exactly; it is case-sensitive. |
| The Update page says updating isn't available | The bot was started by hand instead of by the Raspberry Pi service. Update it the usual way (unzip, then `./install-pi.sh --from` the old folder), or run `./install-pi.sh` once so the service runs it. |
| A command I'm looking for isn't there | It may be inside a bigger command: see [Where some commands live](#where-some-commands-live). |
| Slash commands don't show up | With `DEV_GUILD_ID` blank the commands are registered for every server, and Discord can take a while (up to about an hour) to show new ones. Wait, restart Discord (Ctrl+R), and make sure the invite included `applications.commands`. To get them in one server instantly, put that server's ID in `DEV_GUILD_ID` and restart the bot. |
| I updated the bot but a new command or game isn't there | Commands are installed when the bot **starts**, not by `/setup` or `/economy setup`. Make sure the bot is running from the **newest folder** (the console prints `Logged in as …` when it starts; stop the old copy first), then restart Discord's window (Ctrl+R) and type `/casino` to see the list. `/economy setup` also brings the pinned economy guide up to date. |
| Every command appears twice in a server | An older run registered the commands in that server on its own. Start the bot once with `DEV_GUILD_ID` blank and `SYNC_COMMANDS=true`; it removes the extra copy. |
| *"Discord refused that action"* | The bot's role is below the target's, or the bot lacks that permission. Check `/config show`. |
| AutoMod does nothing | `/automod enable` hasn't been run, the Message Content intent is off, or the author is exempt (has Manage Messages). |
| Manual bans/kicks aren't recorded | The bot lacks *View Audit Log*. |
| Logs/cases not appearing | No channel set, or the bot can't send/embed there; `/config modlog` and `/config eventlog` tell you which. |
| Bot won't start: `PrivilegedIntentsRequired` | Enable both privileged intents in the Developer Portal (step 1.3). |
| `/setup` says a step failed with "I don't have permission" | The bot's role is missing Manage Channels / Manage Roles, or sits below a role it needs to use. Fix it and run `/setup` again; it continues where it stopped. |
| `/mute` says the Muted role is missing or above my role | Run `/setup` or `/muterole setup`, and drag the bot's role above **Muted** in Server Settings → Roles. |
| A muted member can still talk somewhere | That channel gives them an explicit *Send Messages* allow through another role (see the mute note above), or the channel was created while the bot was offline: run `/muterole setup` to re-apply. |
| Joining the create channel does nothing | The bot needs **Move Members** and **Manage Channels** (`/config show` shows both). |
| No control panel in my voice room | The bot needs **Send Messages** in that voice category (voice channels have a text chat). `/vc panel` posts it again, and the `/vc` commands work either way. Rooms made before the panel existed don't have one until you run `/vc panel`. |
| The bot is offline on the Raspberry Pi | `sudo systemctl status discord-bot` and `sudo journalctl -u discord-bot -n 50 --no-pager` show why; the list at the end of [RASPBERRY-PI.md](RASPBERRY-PI.md) covers the usual causes (wrong token, a Developer Portal switch, a music part that is missing). |
| `start-bot.bat` says Python wasn't found | Install Python 3.10 or newer from python.org and tick **Add python.exe to PATH** in the installer, then double-click the file again. |
| Member count or online number looks stale or slightly off | They refresh every 10 minutes by design, and the online number comes from Discord as an estimate (it can include bots). |
| `/gate on` says there's no Verify button | Run `/setup` first (or `/config verification setup`). If you used an older version, run `/setup` again once so the button's channel is remembered. |
| The gate is "starting" for a long time | It gives out the Member role at about one person per second. `/gate status` shows how many are left. |
| Someone says they can't see any channels | They don't have the Member role: tell them to press the button in `✅・verify`, or give them the role. `/gate status` shows how many members it couldn't give the role to. |
| `/setup` reports extra copies of a channel | An earlier run (or somebody) made more than one. The bot leaves them alone and keeps using the one it remembers. Delete the copies you don't want yourself; after that the message goes away. |
| `/setup` says it couldn't put the roles or categories in order | Discord refused the move (the bot's role is too low, or Manage Roles / Manage Channels is missing). Drag them yourself: roles Owner, Admin, Staff on top (just under the bot's role), then Member, then the level roles, and the `🎭・get-roles` roles at the bottom; categories Start Here, Hangout, Voice Rooms, Tickets, Bot Zone, Staff. If the summary says a role "can't be moved" or is "level with or above my highest role", it quotes the positions Discord reported: drag the bot's own role to the very top in Server Settings → Roles and run `/setup` again. |
| The Owner / Admin / Staff roles aren't at the top of my role list | Run `/setup` again. Only roles under the bot's own role can be moved, and Discord lists the bot's role at the bottom when it joins (Administrator doesn't change that), so drag the bot's role to the top of the list first. The summary names every role it couldn't move, with the positions Discord reported. |
| `/setup` is slow | On purpose: it waits about a second after each change so Discord doesn't rate-limit the bot. |
| A member's messages vanish in `📈・xp-levels` or `🎁・free-games` | Those are [commands-only channels](#commands-only-channels). Use `/rank`, `/leaderboard` or `/levels` there, `/freegames now` in the other, and everything else elsewhere. |
| *"🚫 `/daily` only works in …"* | The Bot Zone commands each have one channel ([which channel each command works in](#which-channel-each-command-works-in)). Use the channel it names, or move the feature with `/economy setup channel:` or `/xp setup channel:`. |
| No free Steam games show up | Nothing may be 100% off on Steam right now. Staff can run `/freegames check`: it says if Steam's list couldn't be read, and the console shows the error code. Epic's games are posted either way. |
| `/bypass` says there is no AutoMod Bypass role | Run `/setup` once; it creates the role. |
| Nobody gets level roles | Drag the bot's role above the level roles (Server Settings → Roles). `/xp status` shows the settings. XP also needs the *Message Content* intent. |
| The Free Games role isn't pinged | The role must be picked by members in `🎭・get-roles`, and the bot needs *Manage Roles* with its role above **🎁 Free Games** (or *Mention Everyone*). |
| The economy guide isn't pinned | Discord now has a separate *Pin Messages* permission. Re-invite the bot with the link above or give its role that permission; the guide works unpinned too. |
| The count didn't restart / the note isn't pinned | Counting only watches the channel `/setup` (or `/config counting setup`) made, and only messages that are *just a number*. For pinning the bot needs *Manage Messages* / *Pin Messages*; the note works unpinned. `/config counting status` shows the channel and the number. |
| `/music play` says voice isn't set up, or nothing plays | Run `/music check`. Close the bot window and double-click `start-bot.bat` again: it installs what is missing (PyNaCl, davey, yt-dlp, deno, ffmpeg). On a Raspberry Pi run `./install-pi.sh` again instead. Make sure the bot may **Connect** and **Speak** in your voice channel. |
| A song won't play, or a YouTube link fails | YouTube sometimes blocks or changes things. Restart with `start-bot.bat` (it updates `yt-dlp`; on a Pi run `./install-pi.sh`), try the song's name instead of the link, or try another song. Age-restricted and private videos can't be played. With `MUSIC_YOUTUBE=false` in `.env`, YouTube is never played (see [Music](#music)). |
| `start-bot.bat` says *"Some of the music add-ons could not be installed"* (the file `music-install.log` mentions `davey`, `brotli`, Rust, `link.exe` or Visual C++) | Your Python is too new: the music add-ons have ready-made files for Python 3.8 to 3.14, but not yet for 3.15. Install **Python 3.13** from [python.org](https://www.python.org/downloads/) (tick *Add python.exe to PATH*) and double-click `start-bot.bat` again. It notices the change, sets itself up again with 3.13 and installs the add-ons. Your data and settings stay. The rest of the bot works without the add-ons. |
| *"🚫 Music commands only work in …"* or my message in the music channel vanished | `🎶・music` is the only place the music commands work, and only commands work there ([commands-only channels](#commands-only-channels)). Join a voice channel and use `/music play`. |
| *"That site is asking me to prove I'm not a robot"* for every song | YouTube is blocking this computer. Restart the bot (it updates `yt-dlp`) and wait a while; if it keeps happening, see the cookies option under [Music](#music). It is optional and has risks. |
| A Spotify link says it can't be read | The bot reads Spotify's public page; private playlists and pages Spotify changed can't be read. Type the song's name instead. |
| A Spotify link plays the wrong song | The bot plays the best YouTube match for the song's name, artist and length. Cover versions or songs with a very common name can still fool it: type `artist - song` instead, or paste the YouTube link. |
| The event log doesn't show who kicked / moved / muted someone | The bot needs **View Audit Log**. Moves and disconnects only say how many people were affected, so the bot sometimes can't name them. Check `/config logging status`: `voice_mod` has to be on. |
| Right-click → Apps → Translate isn't there | Discord can take a while to show new commands (see the first row). The translation services are free web services: if they don't answer you get "try again in a minute". |
| No live alerts arrive | Run `/config notify check`. The bot looks every ~4 minutes, so alerts can be late; YouTube live detection without `YOUTUBE_API_KEY`, and Kick without its keys, are less reliable (see [Live alerts](#live-alerts)). Alerts only announce things that start **after** you added the creator. |
| The 🔔 Live Alerts role doesn't ping | Members must pick it in `🎭・get-roles`, and the bot needs *Manage Roles* with its role above **🔔 Live Alerts** (or *Mention Everyone*). |
| `/botstatus` or `/backup` says only the owner can use it | They are for the person who owns the bot application in the Discord Developer Portal (or a member of its team), not for server owners. |
| `/backup now` says there isn't enough free disk space | The disk (the memory card, on a Raspberry Pi) is nearly full. Free some space (`sudo apt clean`, delete old logs or big files) and try again; `/botstatus` shows the free space. |
| The backup status says the second folder wasn't found | `BACKUP_COPY_TO` points at a folder that doesn't exist, usually because the USB stick isn't plugged in or mounted. The bot never creates that folder (it would fill the memory card instead). |
| The "is it up?" site says the bot is down but it is running | The ping is only sent while the bot is connected to Discord, every `HEARTBEAT_SECONDS` (at least 60). Check the address in `.env` (`/botstatus` shows whether the site answers) and set the site's allowed gap to longer than that. |
| `/profile` shows text instead of a picture | The picture library (Pillow) isn't installed. Run the start file again (Raspberry Pi: `./install-pi.sh`); if it still can't be installed, `extras-install.log` says why. Everything else works without it. |
| No boss showed up on Monday | Bosses appear in the economy channel, so run `/economy setup` first. Check that `/boss auto enabled:True` hasn't been switched off. A boss that is still alive blocks the next one; `/boss spawn` brings one in by hand. |
| `/casino` (including `/casino duel`, `/casino rob` and `/casino heist`), `/gather`, `/wordle`, `/pet`, `/market` or `/boss attack` say "only works in #…" | The games that use coins work in the economy channel, like `/work` and `/casino`. Move them with `/economy setup channel:…` or run them there. |
| The weekly contest didn't announce anything | It needs `/weekly setup` and a channel the bot can post embeds in. A week where nobody reached the minimums (20 messages or 30 voice minutes) pays no prizes. |
| Anti-nuke never reacts | The bot lacks *View Audit Log*, the person is the server owner or trusted, or they didn't reach a limit within the time window. Check `/antinuke status`. |
| The anti-nuke alert says it couldn't remove their roles | The person's highest role is above the bot's. Drag the bot's role to the very top. |
| Anti-nuke stopped one of my own moderators | They went over a limit during a clean-up. Give their roles back, then raise the limit (`/antinuke limit`) or `/antinuke trust` them. |

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

The suite has two parts:

- **Logic tests** (durations, permission hierarchy, the AutoMod engine, every database query including mutes, giveaways and voice rooms, template/transcript helpers, winner drawing, the verification-gate rules, the anti-nuke counting and settings, the voice panel's layout against Discord's limits, the planning of the role order, and the XP curve, economy, casino (including the Cups and Mines payouts), bracket, embed and free-games rules, including the reading of Steam's and Epic's lists; the counting rules; the music queue, link reading and Spotify page parsing; the translation language table and the parsing of translation answers; and the live-alert rules, with canned answers from YouTube, Twitch and Kick) run anywhere.
- **`tests/test_pi_files.py`** checks the Raspberry Pi files (unix line endings, no shell syntax errors, the service file's restart rules, the guide covering the main steps); `tests/test_run_real.py` checks how the bot starts and stops with the real `discord.py` (a wrong token or a switched-off intent gives a plain message and exit code 78, and the stop signal that `systemctl stop` sends closes the bot properly).
- **`tests/test_smoke_load.py`** loads the real bot without logging in and checks the command tree: every cog loads, every command is described and within Discord's limits, no moderation command is ever public (only `/vc` room controls and the ticket commands decide for themselves), `/setup`, `/gate` and `/antinuke` need Administrator, `/mute` takes whole seconds, the Bot Zone commands exist with the right permissions (everyday commands open to all, `/xp`, `/economy`, `/config selfroles` and `/embed` staff-only, `/bypass` open in the menu but staff-checked when it runs), the commands-only channel check is installed on the command tree, every rank and economy command has a home channel, the clean-up of old per-server commands uses the real command tree's calls, there is no AI command left, the permission names the announcements channel uses are valid, the new counting, music, translate and notify commands exist with the right permissions, the right-click Translate menu is registered, and the persistent buttons (the voice room panel and the role menu) are registered. It needs the real `discord.py` and skips itself without it.

The flows were also exercised against a **simulated Discord** (a stand-in for the real server that records what the bot would have done): levelling up, coin payouts, robberies, casino hands (blackjack, Cups and Mines, including cashing out, timeouts and a closing bot), free-game posts, the anonymous embed, the role menu and a full `/setup` (including running it twice, running it after losing the database, old channel names, request pacing, category and role order, the Verified → Member rename, the announcements and Hangout channels, AutoMod exemptions, `/bypass`, the No Embeds/GIFs role, the commands-only channels, the home channel of each rank and economy command, roles that Discord reports in a stale order, and the gate switching itself on at the end of `/setup`; the counting channel, the music channel rules, translations and live alerts including creating and deleting the channel and role). That checks the bot's logic, but it is not real Discord, and the parts that talk to outside services (YouTube, SoundCloud and `yt-dlp`, Spotify, the translation services, Twitch and Kick) were only tested against canned answers, never the real services. These are tested the same way: the ticket message (posting it, editing it in place, a message somebody deleted), the website pages and boxes for tickets, roles, alerts, invites, members and music, the ban-evasion rules, invite attribution, command timing, the one-message backup DM, and vote-to-skip, saved playlists and 24/7 rejoining (with its rate limit) against pretend voice connections, never a real one. **Try each feature once in your server after installing.**

Layout: `modbot/actions.py` is the one place that performs a moderation action (command, AutoMod, anti-raid and warning thresholds all go through it). `modbot/automod_engine.py` is pure logic with no Discord objects. Each feature is a cog in `modbot/cogs/`; add a new one to `EXTENSIONS` in `modbot/bot.py`. `modbot/command_folds.py` says which small commands are folded into bigger ones at start-up (to stay under Discord's 100 top-level command limit), and `modbot/health.py` with `modbot/cogs/watchdog.py` keep the bot online (see [Keeping the bot online](#keeping-the-bot-online)). `modbot/web.py` is the dashboard server (with `web_engine.py`, `web_pages.py`, `web_pages_more.py`, `web_more.py`, `web_settings.py`, `web_cases.py`, `web_charts.py`, `web_alerts.py` and `web_style.py` beside it, and `cogs/dashboard.py` starting it; `restore.py` puts a backup back at start-up and `cogs/sampler.py` records the Health charts), `modbot/scam_engine.py` is the scam guard's pure logic, `cogs/netban.py`, `cogs/modmail.py` and `cogs/appeals.py` are the three features of the same names, `cogs/errorlog.py` sends the weekly error report, and `modbot/command_sync.py` skips the Discord command upload when the commands didn't change, and `modbot/update_engine.py` with `update-guard.sh` do the zip updates.

## Command reference

**Moderation**
`/warn` `/warnings` `/delwarn` `/clearwarnings` `/timeout` `/untimeout` `/kick` `/ban` `/banid` `/tempban` `/softban` `/unban` `/nick` `/role add|remove`

**Records**
`/history` `/modstats` `/case view|reason` `/note add|list|remove` `/config warnconfig add|remove|list`

**Channels**
`/purge` `/slowmode` `/lock` `/unlock`

**AutoMod** — `/automod status|enable|disable|rule|timeout|ignore_channel|ignore_role|allow_domain` and `/automod words add|remove|list`

**Raid protection** — `/raid status|enable|disable|config` and `/lockdown start|end`

**Settings and logging** — `/config show|modlog|eventlog|dm|warnexpiry` and `/config logging status|toggle`

**Setup** — `/setup [staff_role] [voice] [member_count] [gate] [welcome] [bot_zone]` (Administrator only)

**AutoMod Bypass** — `/bypass give|remove|list` (Staff, Admin, Owner, or anyone with Manage Server)

**Verification gate** — `/gate on|off|status|keep` (Administrator only)

**Anti-nuke** — `/antinuke status` (Administrator); `enable|disable|punishment|limit|window|trust|untrust|cleanup|clean|restore` (server owner only)

**Mute** — `/mute <member> <seconds> [reason]`, `/unmute <member> [reason]`, `/muterole setup`

**Temporary roles** — `/temprole give <member> <role> <duration> [reason]`, `/temprole list [member]`, `/temprole remove <member> <role>` (Manage Roles)

**Voice and counters** — `/vc lock|unlock|allow|deny|limit|rename|transfer|claim|panel` (anyone, for their own room), `/vc setup|disable`, `/config membercount setup [category] [include_bots] [online]|remove`

**Giveaways** — `/giveaway start|end|reroll|cancel|list` (Manage Server)

**Scams, shared bans, modmail, appeals** — scam guard: `/automod rule` (rule *scam*); `/config netban status|setup|add|remove|check|list|import`; `/config modmail setup|off|status|block|unblock|close`; `/config appeals setup|invite|prepare|off|status`; `/appeal` (everyone, for a ban they received)

**Community** — `/config welcome set|preview|picture|off|autorole|goodbye|goodbye-off`, `/config verification setup|disable`, `/ticket setup|disable|close|add|remove`, `/config reports channel`; right-click → Apps → *Report message* / *Report user* / *Translate*

**Voice log** — `/config voicelog setup|off|status|toggle` (Manage Server)

**Info** — `/help [search]` `/ping` `/userinfo` `/serverinfo` `/avatar`

**Economy** (everyone) — `/balance` `/daily` `/work` `/pay` `/deposit` `/withdraw` `/richest` `/crime` `/lottery buy|info` `/casino rob place|person|odds`; staff (Manage Server): `/economy setup|give|take|set|reset|status|lottery|interest`

**Casino** (everyone) — `/casino coinflip|slots|roulette|blackjack|cups|mines|odds`; staff (Manage Server): `/casino games` (switch games on or off)

**Shop, gathering and quests** (everyone, in the economy channel) — `/shop` `/buy` `/inventory` `/sell` `/gather fish` `/gather mine` `/gather hunt` `/quests`; staff (Manage Server): `/economy shopadmin add|remove|list|grant|revoke|timed`

**Games, pets and markets** (everyone, in the economy channel) — `/casino duel tictactoe|connect4|rps|stats` `/wordle guess|status|top` `/pet adopt|show|feed|play|rename|release|top` `/market sell|browse|buy|mine|cancel` `/market auction start|bid|list|cancel` `/casino heist start|odds` `/boss status|attack`; staff (Manage Server, any channel): `/boss spawn|auto`

**Profile and weekly contest** (everyone) — `/profile show|badges|bio|style` `/weekly top|last`; staff: `/profile clearbio` (Manage Messages), `/weekly setup|off|status` (Manage Server)

**AFK, announcements, sticky notes** — `/afk` (everyone); `/post schedule add|list|remove` and `/post sticky set|remove|list` (Manage Server)

**XP and levels** (everyone) — `/rank` `/leaderboard` `/levels`; staff (Manage Server): `/xp setup|status|on|off|multiplier|voice|announce|message|ignore|unignore|give|take|setlevel|reset`

**Free games** — `/freegames now` (everyone); staff (Manage Server): `/freegames setup|check|off`

**Brackets, embeds, roles** — `/bracket` (everyone), `/embed` (Manage Messages), `/config selfroles setup|create|add|remove|list|rejoin` (Manage Server)

**Counting** — `/config counting status|reset|set|setup` (Manage Server; the game itself is just typing numbers in `🔢・counting`)

**Music** (everyone, only in `🎶・music`) — `/music play|playnext|pause|resume|skip|stop|volume|shuffle|loop|remove|move|jump|clear|queue|nowplaying|playlist`; staff (Manage Server, any channel): `/music setup|off|check|test|options`

**Translate** (everyone) — `/translate [text] [message] [to] [remember]`, and right-click → Apps → *Translate*

**Live alerts** (Manage Server) — `/config notify setup|add|remove|list|check|off`

**Polls and suggestions** (everyone) — `/poll create|close|list` `/suggest new`; staff: `/suggest approve|deny|consider` (Manage Messages), `/suggest setup|off` (Manage Server)

**Starboard** (Manage Server) — `/config starboard setup|off|status`

**Birthdays** (everyone) — `/birthday set|remove|show|upcoming`; staff (Manage Server): `/birthday setup|off|clear`

**Reminders and groups** (everyone) — `/remind me|list|cancel` `/lfg post|close|teams`

**Private reminders** (everyone) — `/notifications`

**Bookmarks** (everyone) — right-click a message → Apps → *Save for later*; `/bookmark list|remove|clear`

**Trivia** (everyone) — `/trivia play|streak`; staff (Manage Server): `/trivia setup|post|off`

**Bot owner only** — `/botstatus` `/backup now|list`
