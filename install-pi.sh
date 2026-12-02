#!/usr/bin/env bash
# Installs The One and Only Bot on a Raspberry Pi (64-bit Raspberry Pi OS) and makes it start by itself when the Pi turns on.
#
#   ./install-pi.sh                    install (or repair, or update the music parts) and start the bot
#   ./install-pi.sh --from OLDFOLDER   the same, and first copy the data and settings from an older bot folder
#   ./install-pi.sh --no-service       install, but don't make the service (you run ./start-bot.sh yourself)
#   ./install-pi.sh --no-apt           don't install system packages with apt (python3, python3-venv, ffmpeg, libopus0)
#   ./install-pi.sh --no-system-tweaks don't change the Pi's own settings (logs kept after a power cut, the hardware watchdog, Wi-Fi power saving)
#   ./install-pi.sh --fresh            start with no data on purpose, even though the service now runs from an older folder
#   ./install-pi.sh --remove-service   stop the bot and remove the service (your files stay)
#
# It is safe to run again at any time. If this file will not run ("Permission denied"), start it with:  bash install-pi.sh

set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 1
FOLDER="$PWD"
SERVICE="discord-bot"
UNIT="${INSTALL_PI_UNIT_DIR:-/etc/systemd/system}/$SERVICE.service"  # (the folder can be changed for testing)

FROM=""
FRESH=0
USE_SERVICE=1
USE_APT=1
USE_TWEAKS=1
REMOVE=0

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die() {
    printf '\nStopped: %s\n' "$*" >&2
    exit 1
}

# >>> system tweaks (the tests run this part on its own, against pretend folders)
ETC_DIR="${INSTALL_PI_ETC_DIR:-/etc}"
JOURNAL_DIR="${INSTALL_PI_JOURNAL_DIR:-/var/log/journal}"
WATCHDOG_DEVICE="${INSTALL_PI_WATCHDOG_DEVICE:-/dev/watchdog}"
TWEAK_FILES="systemd/journald.conf.d/99-discord-bot.conf systemd/system.conf.d/99-discord-bot-watchdog.conf NetworkManager/conf.d/99-discord-bot-wifi.conf"

put_file() { # put_file PATH   (the text for the file comes in on standard input)
    sudo mkdir -p "$(dirname "$1")" && sudo tee "$1" >/dev/null
}

apply_system_tweaks() {
    # 1. A Raspberry Pi keeps its log in memory by default, so a power cut wipes the very thing that says why the bot went offline.
    if put_file "$ETC_DIR/systemd/journald.conf.d/99-discord-bot.conf" <<'CONF'; then
[Journal]
Storage=persistent
SystemMaxUse=100M
CONF
        sudo mkdir -p "$JOURNAL_DIR"
        sudo systemd-tmpfiles --create --prefix /var/log/journal >/dev/null 2>&1 || true
        sudo systemctl restart systemd-journald >/dev/null 2>&1 || true
        say "Log kept across restarts and power cuts (look at it with: sudo journalctl -u $SERVICE -b -1  for the run before the last start)."
    else
        say "I could not change the log settings. The bot works anyway, but its log is lost when the Pi loses power."
    fi

    # 2. The Pi's own watchdog chip: if the whole Pi freezes (not just the bot), it restarts itself within seconds.
    if [ -e "$WATCHDOG_DEVICE" ]; then
        if put_file "$ETC_DIR/systemd/system.conf.d/99-discord-bot-watchdog.conf" <<'CONF'; then
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
CONF
            sudo systemctl daemon-reexec >/dev/null 2>&1 || true
            say "Hardware watchdog on: a Pi that freezes completely restarts itself."
        else
            say "I could not switch the hardware watchdog on. The rest works."
        fi
    else
        say "No hardware watchdog found here ($WATCHDOG_DEVICE), so I left that out."
    fi

    # 3. Wi-Fi power saving makes a Pi drop off the network now and then. (Does nothing on a cable.)
    if [ -d "$ETC_DIR/NetworkManager" ]; then
        if put_file "$ETC_DIR/NetworkManager/conf.d/99-discord-bot-wifi.conf" <<'CONF'; then
[connection]
wifi.powersave = 2
CONF
            say "Wi-Fi power saving switched off (it takes effect after the Pi's next restart)."
        else
            say "I could not change the Wi-Fi setting. The rest works."
        fi
    fi
}

remove_system_tweaks() {
    for file in $TWEAK_FILES; do
        sudo rm -f "$ETC_DIR/$file"
    done
}
# <<< system tweaks

while [ $# -gt 0 ]; do
    case "$1" in
        --from)
            [ $# -ge 2 ] || die "--from needs the old bot folder after it, for example:  ./install-pi.sh --from ~/discord-mod-bot-v2"
            FROM="$2"
            shift 2
            ;;
        --from=*)
            FROM="${1#--from=}"
            shift
            ;;
        --no-service) USE_SERVICE=0; shift ;;
        --no-apt) USE_APT=0; shift ;;
        --no-system-tweaks) USE_TWEAKS=0; shift ;;
        --fresh) FRESH=1; shift ;;
        --remove-service) REMOVE=1; shift ;;
        -h | --help)
            sed -n '2,12p' "$0"
            exit 0
            ;;
        *) die "I don't know the option $1 (see ./install-pi.sh --help)" ;;
    esac
done

# ---- 0. Is this a good place to install?
if [ "$(id -u)" -eq 0 ]; then
    die "Don't run this as root or with sudo. Run it as your normal user: ./install-pi.sh (it asks for your password when it needs it)."
fi
command -v sudo >/dev/null 2>&1 || die "sudo was not found. This installer needs it to install packages and the service."
case "$FOLDER" in
    *[[:space:]]*) die "The folder name has a space in it ($FOLDER). Move the bot to a folder without spaces, for example ~/discord-mod-bot, and run this again." ;;
esac
USER_NAME="$(id -un)"

if [ -n "$FROM" ]; then
    FROM="$(readlink -f "$FROM")"
    [ -d "$FROM" ] || die "The folder $FROM does not exist."
    [ "$FROM" != "$FOLDER" ] || die "--from points at this same folder. Give the OLD bot folder."
    [ -d "$FROM/data" ] || [ -f "$FROM/.env" ] || die "$FROM has no data folder and no .env file, so it does not look like a bot folder."
elif [ "$FRESH" = 0 ] && [ "$REMOVE" = 0 ] && [ -f "$UNIT" ]; then
    # The service already runs the bot from another folder that has data, and this folder has none: that is almost
    # certainly an update done without --from, and the bot would start with no coins or XP.
    CURRENT="$(sed -n 's/^WorkingDirectory=//p' "$UNIT" | head -n 1)"
    if [ -n "$CURRENT" ] && [ -n "$(ls -A "$CURRENT/data" 2>/dev/null)" ] && [ -z "$(ls -A data 2>/dev/null)" ]; then
        die "The bot is running from $CURRENT and that folder has your data, but this folder has none, so the bot would start empty. To bring your data and settings along run:  ./install-pi.sh --from $CURRENT   (To start empty on purpose run:  ./install-pi.sh --fresh)"
    fi
fi

if [ "$REMOVE" = 1 ]; then
    step "Removing the service"
    sudo systemctl disable --now "$SERVICE" 2>/dev/null || true
    sudo rm -f "$UNIT"
    remove_system_tweaks
    sudo systemctl daemon-reload
    say "Done. The bot no longer starts by itself, and the Pi settings this installer added (log kept after a power cut, hardware watchdog, Wi-Fi power saving) are removed; they stop applying at the Pi's next restart."
    say "Your files and data in $FOLDER are untouched."
    exit 0
fi

step "Checking this computer"
MACHINE="$(uname -m)"
case "$MACHINE" in
    aarch64 | arm64) say "64-bit ARM ($MACHINE): right for a Raspberry Pi 5." ;;
    x86_64) say "This is a normal 64-bit PC ($MACHINE), not a Raspberry Pi. That is fine, it should work the same." ;;
    armv7l | armv6l | armhf)
        die "This is a 32-bit system ($MACHINE). The music add-ons need a 64-bit one. Write the card again with Raspberry Pi Imager and choose \"Raspberry Pi OS (64-bit)\"."
        ;;
    *) say "Unusual computer type ($MACHINE). I'll try anyway." ;;
esac
PAGE_SIZE="$(getconf PAGESIZE 2>/dev/null || echo unknown)"
say "Memory page size: $PAGE_SIZE (16384 is normal for a Raspberry Pi 5)."
sudo -v || die "I need your password for sudo to go on."

# ---- 1. System packages
if [ "$USE_APT" = 1 ] && command -v dpkg >/dev/null 2>&1 && dpkg -s python3 python3-venv ffmpeg libopus0 ca-certificates >/dev/null 2>&1; then
    # Everything is already there (the case on every update): skip the slow "apt update" and the download check.
    step "System packages (python3, python3-venv, ffmpeg, libopus0)"
    say "Already installed."
elif [ "$USE_APT" = 1 ]; then
    step "Installing system packages (python3, python3-venv, ffmpeg, libopus0)"
    command -v apt-get >/dev/null 2>&1 || die "apt-get was not found, so this is not Raspberry Pi OS or Debian/Ubuntu. Install python3 (with venv), ffmpeg and libopus by hand and run this again with --no-apt."
    sudo apt-get update || die "apt could not update its list. Is the Pi connected to the internet?"
    sudo apt-get install -y python3 python3-venv ffmpeg libopus0 ca-certificates || die "apt could not install the packages (read the messages above)."
else
    step "Skipping system packages (--no-apt)"
fi
command -v python3 >/dev/null 2>&1 || die "python3 was not found."

# ---- 2. Copy the settings from an older folder. (The data comes later, in step 4, so the old bot keeps running while the slow parts are done.)
if [ -n "$FROM" ]; then
    step "Copying your settings from $FROM (the old bot keeps running for now)"
    if [ -f "$FROM/.env" ]; then
        if [ -f .env ]; then
            cp .env .env.before-copy
        fi
        cp "$FROM/.env" .env
        say "Copied your .env settings (the one that came with this folder is saved as .env.before-copy)."
    fi
fi

# ---- 3. The settings file with the bot token
step "Checking the settings file (.env)"
if [ ! -f .env ]; then
    cp .env.example .env || die "There is no .env.example to copy."
fi
chmod 600 .env
HAVE_TOKEN=0
if ! grep -Eq '^DISCORD_TOKEN=[^[:space:]]+' .env; then
    if [ -t 0 ]; then
        say "The bot token is not in the .env file yet."
        say "Paste your bot token and press Enter. (Nothing shows while you paste. That is normal.)"
        read -r -s -p "Token: " TOKEN
        echo
        TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]"'"'")"
        if [ -n "$TOKEN" ]; then
            BOT_TOKEN="$TOKEN" python3 - <<'PY'
import os
import pathlib
import re

path = pathlib.Path(".env")
text = path.read_text()
token = os.environ["BOT_TOKEN"]
if re.search(r"(?m)^DISCORD_TOKEN=.*$", text):
    text = re.sub(r"(?m)^DISCORD_TOKEN=.*$", lambda found: "DISCORD_TOKEN=" + token, text, count=1)
else:
    text = "DISCORD_TOKEN=" + token + "\n" + text
path.write_text(text)
PY
        fi
        unset TOKEN
    fi
fi
if grep -Eq '^DISCORD_TOKEN=[^[:space:]]+' .env; then
    HAVE_TOKEN=1
    say "The token is in place."
else
    say "The token is still missing. After this finishes, put it in with:  nano .env   (after DISCORD_TOKEN=), then start the bot."
fi

# ---- 4. Python environment, libraries and music add-ons (the same code the start file runs)
step "Setting up Python and the bot's libraries"
SETUP_ARGS=(--setup-only)
if [ -n "$FROM" ] && [ -x "$FROM/.venv/bin/python" ] && [ ! -x .venv/bin/python ]; then
    # An update: the old folder already has everything installed, so take it from there instead of downloading it all again. The music
    # add-ons are only tried again when they were not working before, and yt-dlp is not updated now (start-bot.sh does it every 6 hours).
    SETUP_ARGS+=("--reuse-venv=$FROM/.venv")
    if [ ! -f "$FROM/.venv/requirements-music.installed" ]; then
        SETUP_ARGS+=(--retry-music)
    fi
else
    say "(The first time this takes several minutes.)"
    SETUP_ARGS+=(--retry-music --force-update)
fi
bash ./start-bot.sh "${SETUP_ARGS[@]}" || die "The setup failed. Read the messages above. If a download failed, check the internet connection and run ./install-pi.sh again. (The old bot was not touched.)"

# ---- 4b. Switch over: now the old bot is stopped and its data copied. (This is the only time the bot is off.)
if [ -n "$FROM" ]; then
    step "Copying your data from $FROM (stopping the old bot first)"
    # The old bot must not be running while its data is copied.
    sudo systemctl stop "$SERVICE" >/dev/null 2>&1 || true
    if [ -d "$FROM/data" ]; then
        if [ -n "$(ls -A data 2>/dev/null)" ]; then
            say "This folder already has a data folder with files in it, so I left it alone and did NOT copy yours."
            say "(To copy anyway, move this folder's data away first: mv data data-old)"
        else
            mkdir -p data
            cp -a "$FROM/data/." data/ || die "Copying the data folder failed."
            rm -rf data/updates  # leftovers of updates done from the dashboard in the old folder: they belong to that folder's files
            say "Copied the data folder (coins, XP, settings)."
        fi
    fi
fi

# ---- 5. What the music part has
step "Checking the music parts"
MISSING=0
if [ -x .venv/bin/python ]; then
    CHECK="$(.venv/bin/python - <<'PY'
import sys

sys.path.insert(0, ".")
from modbot import music_sources

for part in music_sources.check_parts():
    print(("OK       " if part.ok else "MISSING  ") + part.name + " - " + part.detail)
PY
)"
    printf '%s\n' "$CHECK" | sed 's/^/  /'
    case "$CHECK" in
        *MISSING*) MISSING=1 ;;
    esac
    case "$CHECK" in
        *"MISSING  deno"*)
            say
            say "  deno is how yt-dlp opens YouTube. If it is installed but will not start, a Raspberry Pi 5 may need its other kernel."
            say "  Try: sudo nano /boot/firmware/config.txt, add the line   kernel=kernel8.img   at the end, save, run: sudo reboot"
            say "  then run ./install-pi.sh again. (Songs from SoundCloud and Spotify names work without deno.)"
            ;;
    esac
fi
if [ "$MISSING" = 1 ]; then
    say
    say "  Some music parts are missing. The rest of the bot works. See music-install.log, and the README section \"Running on a Raspberry Pi\"."
fi

# ---- 6. The service that starts the bot with the Pi
if [ "$USE_SERVICE" = 1 ]; then
    step "Making the bot start by itself when the Pi turns on"
    [ -f discord-bot.service ] || die "discord-bot.service is missing from this folder."
    USER_NAME="$USER_NAME" FOLDER="$FOLDER" python3 - <<'PY' | sudo tee "$UNIT" >/dev/null || die "I could not write $UNIT."
import os
import pathlib

text = pathlib.Path("discord-bot.service").read_text()
text = text.replace("__USER__", os.environ["USER_NAME"]).replace("__FOLDER__", os.environ["FOLDER"])
print(text, end="")
PY
    sudo systemctl daemon-reload || die "systemd did not accept the service file."
    sudo systemctl enable "$SERVICE" >/dev/null 2>&1 || die "I could not switch the service on."
    if [ "$USE_TWEAKS" = 1 ]; then
        step "Making the Pi itself harder to knock offline"
        apply_system_tweaks
    fi
    if [ "$HAVE_TOKEN" = 1 ]; then
        # (--no-block: this service says "I have started" itself once it is logged in, which can take a little while)
        sudo systemctl restart --no-block "$SERVICE" || die "The service would not start. Look at: sudo journalctl -u $SERVICE -n 50 --no-pager"
        say "Started. Waiting for the bot to come up (up to a minute), then showing what it says..."
        STATE=""
        for _ in $(seq 1 30); do
            sleep 2
            STATE="$(systemctl is-active "$SERVICE" 2>/dev/null)"
            case "$STATE" in active | failed) break ;; esac
        done
        case "$STATE" in
            active) say "The service is running." ;;
            activating) say "The service is still starting. Give it a minute, then check with: sudo systemctl status $SERVICE" ;;
            *) say "The service is NOT running. The messages below say why." ;;
        esac
        sudo journalctl -u "$SERVICE" -n 15 --no-pager 2>/dev/null | sed 's/^/  /'
    else
        say "The service is installed but not started, because there is no token yet."
        say "Put the token in with  nano .env  and then run:  sudo systemctl start $SERVICE"
    fi
fi

step "Finished"
if [ "$USE_SERVICE" = 1 ]; then
    say "The bot runs in the background and starts by itself every time the Pi turns on."
    say
    say "  See how it is doing:      sudo systemctl status $SERVICE"
    say "  Watch its messages live:  sudo journalctl -u $SERVICE -f      (Ctrl+C leaves the view, the bot keeps running)"
    say "  Restart it:               sudo systemctl restart $SERVICE"
    say "  Stop it:                  sudo systemctl stop $SERVICE"
else
    say "Start the bot with:  ./start-bot.sh      (Ctrl+C stops it)"
fi
say
say "Bot folder: $FOLDER"
