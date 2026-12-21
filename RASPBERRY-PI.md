# Running the bot on a Raspberry Pi 5

This is the step-by-step guide. You do not need a screen or keyboard for the Pi: you set it up from your Windows computer.
When you are done, the bot **starts by itself every time the Pi turns on**, **starts again if it ever crashes**, and **restarts itself if it freezes or loses Discord for too long** (see [If the bot goes offline by itself](#if-the-bot-goes-offline-by-itself)).

> **Heads-up:** the install scripts were tested on a simulated Pi (pretend `apt` and `systemctl`, and pretend downloads), not on real
> Raspberry Pi hardware. They should work, but if any step shows an error, copy the red or odd-looking messages and send them
> to whoever helps you with the bot. The troubleshooting list at the bottom covers the likely ones. The same goes for the watchdogs that keep the bot online:
> they follow the documented behaviour of systemd and the Pi, but have not been run on real hardware.

## What you need

- A **Raspberry Pi 5** and the **27 W USB-C power supply** (a weaker one can limit the power the Pi gets and cause odd problems). A case with a fan, or the
  Active Cooler, is a good idea for something that runs all day.
- A **microSD card, 32 GB or bigger** (or an NVMe drive if your Pi has one).
- A network: a cable to your router is the most reliable, Wi-Fi works too.
- Your Windows computer, to prepare the card and to talk to the Pi.
- This bot's zip file (`DiscordBot-v1.1.zip`).

## Part 1: Put the operating system on the card

1. On Windows install **Raspberry Pi Imager** from <https://www.raspberrypi.com/software/>, then open it.
2. **Device:** Raspberry Pi 5.
3. **Operating system:** *Raspberry Pi OS (other)* → **Raspberry Pi OS Lite (64-bit)**. It has to be the **64-bit** one: the music
   parts do not install on the 32-bit one. *Lite* has no desktop, which is what you want for a bot.
4. **Storage:** your card.
5. When the Imager asks about customising, choose **Edit Settings** and fill in:
   - a **hostname**, for example `botpi`
   - a **username and password** (write them down; you will type them a lot)
   - your **Wi-Fi name and password** (skip this if you use a cable) and your country
   - **Enable SSH** (use password login) and set your time zone
6. Click **Write** and wait until it finishes. Put the card in the Pi, plug in the cable (if you use one), then plug in the power.
   Wait two or three minutes: the first start takes a while.

## Part 2: Connect from Windows

7. On Windows open **PowerShell** (press the Windows key, type `powershell`, press Enter) and connect:

   ```
   ssh yourusername@botpi.local
   ```

   Type `yes` if it asks about a fingerprint, then your password. (Nothing shows while you type a password: that is normal.)
   If `botpi.local` is not found, look in your router's list of devices for the Pi's address (like `192.168.1.50`) and use that
   instead: `ssh yourusername@192.168.1.50`.

   Everything from here that starts with `$` is typed into this window, which is now the Pi.

8. *Optional, and you can skip it:* bring the Pi up to date, then restart it. The installer works without this. If you do it, let it
   finish and never pull the plug while it runs (this takes a few minutes; connect again with the same `ssh` line afterwards):

   ```
   sudo apt update && sudo apt full-upgrade -y
   sudo reboot
   ```

## Part 3: Put the bot on the Pi

9. Open a **second** PowerShell window on Windows (leave the first one alone). Go to the folder that has the zip and copy it over.
   If your browser called it `DiscordBot-v1.1 (1).zip`, keep the quotes:

   ```
   cd C:\Users\YourName\Downloads
   scp "DiscordBot-v1.1.zip" yourusername@botpi.local:DiscordBot-v1.1.zip
   ```

   The part after the colon is the name the file gets on the Pi, so it always arrives as `DiscordBot-v1.1.zip`, even if it was called
   `DiscordBot-v1.1 (1).zip` on Windows. Do not put a `~` after the colon: newer versions of `scp` take it literally and fail with
   `dest open "/~": Permission denied`.

10. Back in the **first** window (the Pi), unpack it:

    ```
    sudo apt install -y unzip
    unzip DiscordBot-v1.1.zip
    cd discord-mod-bot-v1.1
    ```

    (The folder name has the version number in it. Type `ls` to see its exact name. If the zip is called `DiscordBot-v1.1 (1).zip`,
    keep the quotes: `unzip "DiscordBot-v1.1 (1).zip"`.)

11. *Optional but wise:* delete the zip now. The bot token is inside it, so there is no reason to keep a spare copy lying around.

    ```
    rm ~/DiscordBot*.zip
    ```

## Part 4: Bring your coins and XP along (only if you used the bot on Windows before)

If this is your first ever bot, skip this part.

12. **Close the bot on Windows first** (close its window). Two copies of the bot with the same token fight each other: every
    command would be answered twice. Run the bot in only one place.
13. In the **second** PowerShell window copy the old `data` folder (that is where the coins, XP and settings live) to the Pi.
    Change the path to wherever your **old** bot folder is:

    ```
    scp -r "C:\path\to\old-bot-folder\data" yourusername@botpi.local:discord-mod-bot-v1.1/
    ```

    The `.env` file that came in the zip already has your bot token. If your old `.env` had extra keys you added (live alerts),
    copy it too:

    ```
    scp "C:\path\to\old-bot-folder\.env" yourusername@botpi.local:discord-mod-bot-v1.1/.env
    ```

## Part 5: Install

14. In the Pi window, inside the bot folder, run:

    ```
    ./install-pi.sh
    ```

    (If it says *Permission denied*, type `bash install-pi.sh` instead.)

    It asks for your Pi password when it needs it, then it does everything by itself. The first time it takes **5 to 15 minutes**, mostly
    downloading. It:
    - installs what the Pi needs (Python, ffmpeg and the sound library for voice),
    - sets up the bot's private Python and installs its libraries and the music parts,
    - makes the bot start by itself when the Pi turns on, and starts it now,
    - makes the Pi itself harder to knock offline: it keeps the Pi's log across power cuts, switches on the Pi's hardware watchdog (a chip that restarts the Pi if it freezes completely) and turns Wi-Fi power saving off. Skip this part with `./install-pi.sh --no-system-tweaks`.

    If the token is not in the `.env` file yet, it asks you to paste it (nothing shows while you paste) and press Enter.

15. At the end you should see **"The service is running."** and a few lines from the bot, including `Logged in as …`.
    The bot is now online in Discord.

## Part 6: Check it

16. In Discord the bot should show as online. Try `/help`.
17. Run **`/music check`** (you need the *Manage Server* permission). Every line should be ✅. If one is ❌, see the troubleshooting list.
18. If this is a fresh bot, run `/setup` as described in the main README. If you brought your data along, everything is as you left it.

## Everyday use

Type these on the Pi (connect with `ssh` first):

| What | Command |
| --- | --- |
| Is it running? | `sudo systemctl status discord-bot` (the *Status:* line says whether the bot is connected to Discord) |
| Watch what the bot says, live | `sudo journalctl -u discord-bot -f` (press Ctrl+C to leave; the bot keeps running) |
| The last 100 lines | `sudo journalctl -u discord-bot -n 100 --no-pager` |
| Restart the bot | `sudo systemctl restart discord-bot` |
| Stop it | `sudo systemctl stop discord-bot` |
| Start it | `sudo systemctl start discord-bot` |
| Switch the Pi off safely | `sudo shutdown now`, then wait until the green light stops blinking before you pull the plug |
| Why did it go offline last time? | `/botstatus` in Discord (the **Staying online** part), and on the Pi `sudo journalctl -u discord-bot -b -1 -e` (the end of the log from before the Pi's last restart) |
| Edit the settings | `nano .env` inside the bot folder (Ctrl+O then Enter saves, Ctrl+X leaves), then restart the bot |
| How hot is it? How full is the card? | Type **`/botstatus`** in Discord (only you, the bot's owner, can). It shows the uptime, the temperature, the memory, the free space and whether the power supply is strong enough. On the Pi itself: `vcgencmd measure_temp` |

Closing your PowerShell window does **not** stop the bot: it runs in the background.

## Updating to a new version of the bot

1. Copy the new zip over like in Part 3 (step 9) and unpack it **next to the old folder**:

   ```
   unzip DiscordBot-v1.1.zip
   ```

   Each version has its own folder name (`discord-mod-bot-v1.1`, and so on), so nothing is overwritten. (The version numbers in these update steps are only an example: use the names of your own new zip and old folder.)

2. Go into the new folder and tell the installer where the old one is. It stops the old bot, copies your `data` folder and your
   `.env` from the old folder, installs, and starts the new bot:

   ```
   cd ~/discord-mod-bot-v1.1
   ./install-pi.sh --from ~/discord-mod-bot-v1.0
   ```

   If you forget `--from`, the installer notices that the bot that is running has data and this new folder has none, and it stops
   with a message instead of starting an empty bot. (`./install-pi.sh --fresh` starts empty on purpose.)

   **This is much faster than it used to be.** The installer no longer starts from nothing: it keeps the old bot running while it
   gets the new folder ready, **reuses the libraries** that are already installed (it checks that the Python version is the same and
   that nothing broke; if anything is wrong it installs them from scratch as before), skips the `apt` step when the programs it
   needs are already there, and does not re-download `yt-dlp` or retry the music add-ons on every update. The old bot is stopped only for
   the last step, when your data is copied over and the new one starts, so the bot is offline for a short while instead of a few
   minutes. (Run `./install-pi.sh` again without `--from` whenever you want the full install, for example to refresh `yt-dlp`
   when songs stop being found.)

3. When you are happy with the new version you can delete the old folder (`rm -r ~/discord-mod-bot-v1.0`). Keep it for a few days
   if you want a way back.

### Updating from the dashboard

Once the dashboard is switched on (see [The dashboard](#the-dashboard)), you don't need PowerShell
for updates any more: open the dashboard's **Update** page in your browser and drop the new `DiscordBot-v….zip` file onto it (don't
unzip it). It checks the zip, shows you what it contains, and when you press **Install** it backs up your data, tries the new version
on the side, swaps the files and restarts the bot. If the new version won't start three times in a row, the old one is put back by
itself. Your `.env`, your data and the installed libraries are never replaced.

If you put `UPDATE_CHECK_REPO=yourname/yourrepo` (the GitHub page where you publish releases) in `.env`, the Update page also tells you when a newer
version is out and links to it. It only looks; you still download the zip yourself and drop it on the page.

After an update from the dashboard the folder keeps the name it already had, even though the files in it are
newer. The Overview and Update pages of the dashboard always show the real version.

Running the installer again is always safe. It is also the fix for a lot of music problems, because a plain re-run (without `--from`) updates
`yt-dlp` (the part that finds songs, which needs updating now and then when websites change).

## The dashboard

The bot can show a small website on the Pi: how it is doing, the main settings of each server, the log, buttons to restart the bot and
make a backup, and a page to update the bot by dropping in a zip. It is off until you switch it on:

1. Open the settings file: `nano ~/discord-mod-bot-v1.1/.env`
2. Set `WEB_ENABLED=true` and write a long password after `WEB_PASSWORD=` (at least 8 characters; avoid `#` and quote marks).
3. Save (Ctrl+O, Enter, Ctrl+X) and restart the bot: `sudo systemctl restart discord-bot`
4. On a computer or phone **on the same network** open `http://botpi.local:8080` (use your own hostname from Part 1; or the Pi's number,
   which `hostname -I` shows, like `http://192.168.1.20:8080`).

**On a phone**, open the address in the phone's browser and choose *Add to Home Screen*: it then opens like an app with the bot's crown icon.

Never forward port 8080 on your router: the page is meant for your home network only. To reach it from **away from home**, use Tailscale
(next section), not a forwarded port. The README's section
[The dashboard](README.md#the-dashboard) says what is in it and how to keep it safe.

## Reaching the dashboard from away from home (Tailscale)

Tailscale makes a small private network between your own devices (the Pi, your phone, your PC) that works from anywhere, is encrypted,
and is free for personal use. Nothing is opened on your router and nobody else can see the Pi.

1. Make a free account at [tailscale.com](https://tailscale.com) and install the Tailscale app on your phone and your PC. Sign in with the same account on both.
2. On the Pi (in the PowerShell window that is connected to it), install Tailscale with its official installer and sign the Pi in. The last command prints a
   link: open it on any device and approve the Pi.

   ```
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   ```

3. Find the Pi's private address: `tailscale ip -4` prints a number like `100.101.102.103`. On your phone or PC (with Tailscale switched on) open
   `http://100.101.102.103:8080`. If you left the dashboard's `WEB_HOST` at its standard `0.0.0.0` it already listens there.
   The names Tailscale gives your devices work too: `http://botpi:8080`, or the long one that ends in `.ts.net` (`tailscale status` shows it).
   If a name gives *Unknown host name*, use the number.
4. Never use Tailscale's **Funnel** for this (`tailscale funnel`): Funnel puts a service on the public internet, which is exactly what the
   dashboard must not be.

Everything between your devices is encrypted by Tailscale, so the plain `http://` address is fine inside it. It does not replace the
dashboard password: keep that long and private. This was not tested on a real Pi here; Tailscale's own documentation
([tailscale.com/kb](https://tailscale.com/kb)) is the place to look when a step differs on your system.

## Backups

**The bot backs itself up.** Every night at 04:00 (the Pi's own clock, so set your time zone: `sudo timedatectl set-timezone America/Chicago`
for example) it copies its database to the `data/backups` folder inside the bot folder and keeps the newest 7. Each copy is opened and
checked before it is kept. In Discord, `/backup now` makes one right away and `/backup list` shows them (only you, the owner, can use them).

**But a backup on the same memory card does not help if the card breaks**, and memory cards do break. Get a copy off the Pi too. The easy ways:

- **Have the bot send it to you.** This is **on by itself**: every night the database goes to you as a zip file in a private
  message from the bot. It is **one message that the bot edits** each night with the newest backup, so you don't get a new message every day.
  The switch is on the dashboard's *Backups* page. Keep it private: it holds all the members' data.
- **Copy the folder to Windows now and then.** In the *Windows* window (the Pi keeps running; a finished backup file is never changed afterwards):

  ```
  scp -r yourusername@botpi.local:discord-mod-bot-v1.1/data/backups C:\Users\YourName\bot-backups
  ```

- **A USB stick** also works (`BACKUP_COPY_TO=/path/to/folder` in `.env`), but it is for people who are comfortable mounting a drive on Linux: the stick has to be
  plugged in and mounted *before* the bot starts, and the folder has to exist. If it is missing, the bot skips the extra copy and says so instead of
  filling the card. Don't edit the Pi's start-up disk list (`/etc/fstab`) unless you know how: a mistake there is what makes a Pi stop booting.

**The `.env` file** (your token) is not in the backups on purpose. Keep a copy of it somewhere private; if you lose it you can make a new token in the
Developer Portal.

**To go back to a backup from the dashboard.** Open **Backups**, press **Restore…** next to the backup you want, type RESTORE and confirm. The bot makes a backup
of the data as it is now, restarts, and puts your chosen backup in place before it opens its database. The database it replaced is kept in the `data` folder as
`before-restore-….db` (the last 3 are kept). This needs the bot to run as the service, like the dashboard's Restart button.

**To go back to a backup by hand** (for example the card was replaced, or something was wiped by mistake). Everything that happened after that backup is gone:

```
sudo systemctl stop discord-bot
cd ~/discord-mod-bot-v1.1
cp data/modbot.db data/modbot.db.before-restore      # keep what is there, just in case
cp data/backups/modbot-2026-11-08_040000.db data/modbot.db      # use the file name you want (ls data/backups)
rm -f data/modbot.db-wal data/modbot.db-shm
sudo systemctl start discord-bot
```

On a brand new Pi, put the backup file in the new bot folder's `data` folder under the name `modbot.db` *before* you run the installer (or run
the installer with `--from` as in the update steps above).

**Know when it is down.** Make a free "push"/"heartbeat" monitor at a site like [Healthchecks.io](https://healthchecks.io) (or your own Uptime Kuma), copy the
address it gives you into `.env` as `HEARTBEAT_URL=…`, and restart the bot. The bot visits that address every 5 minutes **while it is connected to Discord**.
If the Pi loses power or the bot stops, the visits stop and the site emails you. The address is a secret; the bot never writes it in its log.

## If the bot goes offline by itself

A bot that is offline and stays offline until you switch the Pi off and on has met one of a few things. The service and the installer guard against each:

- **The bot froze** (the program is there but does nothing). It tells systemd "still alive" every 15 seconds; after 90 seconds of silence systemd ends it, writes what it was doing into the log, and starts it again.
- **The bot lost Discord and does not get it back.** After `OFFLINE_RESTART_MINUTES` (in `.env`, default 15, `0` = never) it ends itself on purpose and the service starts it fresh.
- **The program ended.** The service starts it again after 15 seconds, and never gives up.
- **It used far too much memory** and the Pi slowed to a halt. The service caps the bot at 1.2 GB, so only the bot is ended (and restarted).
- **The whole Pi froze.** The installer switches on the Pi's hardware watchdog: a total freeze ends in a restart of the Pi within about 15 seconds.
- **Wi-Fi power saving** dropped the connection now and then. The installer turns it off (it applies after the Pi's next restart). A network **cable** is still the most reliable.
- **The log was lost in a power cut**, so you could not tell what happened. The installer keeps the log across restarts.

These need the **new service file**, so after updating run `./install-pi.sh` again (the update steps above do). `/botstatus` says "Staying online ✅" when the watchdog is on, and warns when the service file is an old one. If you would rather not have the changes to the Pi itself, run `./install-pi.sh --no-system-tweaks`.

**Finding out what happened, the next time.** Type `/botstatus` in Discord: **Staying online** lists how many times the bot started in the last 24 hours and how the run before ended (stopped properly / the whole Pi had stopped / the bot alone crashed). On the Pi:

```
sudo journalctl -u discord-bot -b -1 -e     # the end of the log from before the Pi's last restart
sudo journalctl --list-boots                # the Pi's starts, newest last
```

A log that simply stops, with no "shutting down" lines, means the Pi lost power or froze completely. The usual cause is the **power supply** (use the official 27 W one; `/botstatus` shows *under-voltage* when it was too weak), then Wi-Fi.

**What none of this can fix:** a power cut, or a router or internet connection that is down. The bot comes back by itself when they do. To be told when it is offline, use the "Know when it is down" monitor in the Backups section.

## Removing it

`./install-pi.sh --remove-service` stops the bot and removes the service, and the Pi settings the installer added (the kept log, the hardware watchdog, Wi-Fi power saving; they stop applying at the Pi's next restart). Your files stay where they are.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| The Pi shows *"Cannot open access to the console, the root account is locked"* (emergency mode) and never starts | This is the Pi's own system failing to start, not the bot. The lines just above that message say why (for example `Failed to mount /boot/firmware`, or a file system check that failed). The usual causes are a damaged file system (the power was cut while it was writing, or while an update or the installer was running), a weak power supply, or a worn or slow SD card. The quickest fix on a new Pi is to write the card again with the Imager (Part 1) and start over; nothing is lost, your bot files are still on Windows. Use the official 27 W power supply, a good-quality card, and switch the Pi off with `sudo shutdown now` instead of pulling the plug. |
| `scp` says `dest open "/~": Permission denied` | Take the `~` out: write `yourusername@botpi.local:DiscordBot-v1.1.zip` (path after the colon with no `~`). Paths after the colon are relative to the Pi's home folder. If a command still fails, add `-O` right after `scp` (for example `scp -O "DiscordBot-v1.1.zip" yourusername@botpi.local:~`), which makes it use the older method that understands `~`. |
| After the installer: *"The service is still starting"* | The bot says it has started only when it is logged in to Discord, which takes a few seconds to a minute (longer on the very first start). Check again with `sudo systemctl status discord-bot` and read the lines from `journalctl`. If it keeps saying *activating (auto-restart)*, the log lines say why (often the token, or no internet yet). |
| The bot was offline again | See [If the bot goes offline by itself](#if-the-bot-goes-offline-by-itself): `/botstatus` and `sudo journalctl -u discord-bot -b -1 -e` say what happened. |
| `Permission denied` when you run `./install-pi.sh` | Run it with `bash install-pi.sh` instead. |
| The dashboard doesn't open | Is `WEB_ENABLED=true` and the password set? `sudo journalctl -u discord-bot -n 40 --no-pager` says either *The dashboard is running* with the address, or why it did not start (a weak password, or another program on the port). Use the Pi's number instead of the name if `botpi.local` doesn't work from that device. |
| `bad interpreter` or `^M` in an error | The file got Windows line endings on the way. Fix with `sed -i 's/\r$//' *.sh discord-bot.service` and run it again. |
| "This is a 32-bit system" | Write the card again with the Imager and choose **Raspberry Pi OS Lite (64-bit)** (Part 1, step 3). |
| "Don't run this as root" | Run it as your normal user, without `sudo` in front. It asks for the password itself when it needs it. |
| "The folder name has a space" | Move the bot to a folder without a space, for example `mv "my bot" discord-mod-bot`. |
| apt says it can't update | The Pi is not online. Check the cable or Wi-Fi (`ping -c 3 discord.com`) and run the installer again. |
| The installer stops at "The setup failed" | Read the lines above it. Most often a download failed: run `./install-pi.sh` again. If a line says `gcc`, `Failed building wheel` or `Python.h`, run `sudo apt install -y build-essential python3-dev libffi-dev` and then the installer again. |
| The bot is offline and the log says "Discord did not accept the bot token" | The token in `.env` is wrong or was reset. Paste a fresh one (`nano .env`, the line after `DISCORD_TOKEN=`, no spaces or quotes) and run `sudo systemctl restart discord-bot`. The service does **not** retry by itself for this, on purpose. |
| The log says two switches are off | In the Developer Portal: your app → Bot → turn on **Server Members Intent** and **Message Content Intent**, save, then `sudo systemctl restart discord-bot`. |
| `sudo systemctl status discord-bot` says `activating (auto-restart)` over and over | The bot keeps crashing. Run `sudo journalctl -u discord-bot -n 80 --no-pager` and send those lines. |
| Every command is answered twice | The bot is running in two places (Windows and the Pi, or two folders on the Pi). Stop one. On the Pi: `sudo systemctl status discord-bot` shows which folder the service uses. |
| `/music check` shows ❌ for **ffmpeg** or **Opus (libopus)** | Run `./install-pi.sh` again: it installs both (`sudo apt install ffmpeg libopus0`). |
| `/music check` shows ❌ for **deno**, saying it won't start | Reports say the Pi 5's default kernel (16 KB memory pages) can stop some programs from starting. Try the other kernel: `sudo nano /boot/firmware/config.txt`, add the line `kernel=kernel8.img` at the very end, save, `sudo reboot`, then run `./install-pi.sh` again. Songs by name from SoundCloud and Spotify links work without deno; it is for YouTube. If it still fails, send me what `/music check` shows. |
| `/music check` shows ❌ for the other parts | See `music-install.log` in the bot folder (`cat music-install.log`), then run `./install-pi.sh` again; it tries the music parts again each time. |
| Songs stopped playing but the check is all ✅ | Run `./install-pi.sh` again to update `yt-dlp`. If a particular song still fails, the site may be blocking it: try another. |
| The bot doesn't come back after the Pi restarts | `systemctl is-enabled discord-bot` should say `enabled`. If not, run `./install-pi.sh` again. Then `sudo systemctl status discord-bot` and the log show why it didn't start. |
| `/botstatus` says the power supply was too weak | The Pi got less power than it needs (under-voltage). That makes it slow and flaky, and can corrupt files on the card. Use the official 27 W Raspberry Pi USB-C power supply and a good cable. |
| `/botstatus` shows 🔴 for the temperature | Above 75 °C. Fit the Active Cooler or a fan and make sure air can get to the Pi; it slows itself down at about 80 °C. |
| `/backup now` says there isn't enough free disk space | The memory card is nearly full. `df -h /` shows how much is left; `sudo apt clean` and deleting old files in the bot folder (`music-install.log`, extra copies of old versions) frees space. |
| The bot lags or the Pi gets very hot | Check the fan or cooler. `vcgencmd measure_temp` shows the temperature (below 70 °C is comfortable). A Wi-Fi connection that comes and goes also looks like lag: a cable is better. |

## What the installer actually does

For the curious (everything is in `install-pi.sh`, `start-bot.sh` and `discord-bot.service`, which you can open with `nano`):

1. Checks that it is a 64-bit system and that you are not root, then `sudo apt install python3 python3-venv ffmpeg libopus0`.
2. Copies your data and `.env` from an old folder when you pass `--from`, and stops you from updating without it by accident.
3. Makes sure `.env` exists and holds a token, and makes it readable by you only.
4. Runs `start-bot.sh --setup-only`: makes the private Python environment (`.venv`), installs `requirements.txt`, then the music
   parts one by one (a failure of one never stops the bot), and updates `yt-dlp`. When you update with `--from`, it instead copies the old
   environment (`--reuse-venv`: hard links, so it takes seconds and almost no space), checks that it works, and only installs what is missing.
5. Shows which music parts are present (the same list as `/music check`).
6. Installs `/etc/systemd/system/discord-bot.service` with your user name and this folder in it, switches it on for every boot,
   and starts it.

The service waits for the network before it starts, restarts the bot 3 seconds after any stop (if the bot stops again and again, `start-bot.sh`
waits 20 seconds before the next start, so a broken version can't spin), and tells the bot to close
properly (settle open casino games, save the database) when you stop it or reboot. It is the one thing that does **not** restart the bot after a setting
problem (no token, wrong token, a switch in the Developer Portal that is off), because starting again cannot fix that.
