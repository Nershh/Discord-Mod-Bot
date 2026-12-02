#!/usr/bin/env bash
# Starts The One and Only Bot on Linux (made for the Raspberry Pi). The Windows version of this file is start-bot.bat.
#
#   ./start-bot.sh                 set things up if they are not set up yet, then run the bot
#   ./start-bot.sh --setup-only    only set things up and stop (install-pi.sh uses this)
#
# Extra options, used by install-pi.sh:  --retry-music  try the music add-ons (and the picture library) again even if they failed last time
#                                         --force-update  update yt-dlp now (otherwise at most once every 6 hours)
#                                         --reuse-venv=FOLDER  take the libraries from the .venv folder of an older bot folder instead of
#                                                         installing them all again (seconds instead of minutes)
#
# Exit codes: 78 = a setting is missing or wrong (the service does not restart the bot for this), 1 = something else went wrong.
# If this file will not run ("Permission denied"), start it with:  bash start-bot.sh

set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 1
export PYTHONUNBUFFERED=1

SETUP_ONLY=0
RETRY_MUSIC=0
FORCE_UPDATE=0
REUSE_VENV=""
for argument in "$@"; do
    case "$argument" in
        --setup-only) SETUP_ONLY=1 ;;
        --retry-music) RETRY_MUSIC=1 ;;
        --force-update) FORCE_UPDATE=1 ;;
        --reuse-venv=*) REUSE_VENV="${argument#--reuse-venv=}" ;;
        *) echo "Unknown option: $argument"; exit 1 ;;
    esac
done

# ---- 0. Was the bot just updated from the dashboard, and does the new version keep failing to start? Then the old one is put back.
if [ "$SETUP_ONLY" = 0 ] && [ -f update-guard.sh ]; then
    bash update-guard.sh
    if [ $? -eq 10 ]; then
        exec bash "$(readlink -f "$0")" "$@"
    fi
fi

echo "================================================"
echo "   The One and Only Bot"
echo "================================================"
echo

fail() {
    echo
    echo "Something went wrong while setting up. Read the messages above, fix the problem, then run this again."
    exit 1
}

# ---- 1. Find Python 3.10 or newer. Python 3.13 is preferred: the very newest versions often have no ready-made music add-ons yet.
PY=""
for candidate in python3.13 python3.12 python3.14 python3.11 python3.10 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "Python 3.10 or newer was not found on this computer."
    echo
    echo "  Install it with:   sudo apt install python3 python3-venv"
    echo "  Then run this file again."
    exit 1
fi
NEWPY=0
if "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 15) else 1)' >/dev/null 2>&1; then
    NEWPY=1
fi

# ---- 2. The settings file with the bot token
if [ ! -f .env ]; then
    echo "The settings file named .env is missing."
    echo
    echo "  Make it with:   cp .env.example .env"
    echo "  Then open it with:   nano .env   and paste your bot token after DISCORD_TOKEN="
    echo "  (nano: Ctrl+O then Enter saves, Ctrl+X leaves)"
    exit 78
fi

# ---- 3. A private Python environment. It is made again when the Python version changes.
PYVER="$("$PY" --version 2>&1)"
if [ -d .venv ] && [ ! -x .venv/bin/python ]; then
    echo "Removing an old .venv folder that was made on another kind of computer..."
    rm -rf .venv
fi

# A new bot folder (an update that comes as a new folder) does not need every library downloaded and installed again: the ones in the old
# folder's .venv are reused. The big part (the libraries themselves) is only linked, so it takes a second and no extra space. Only the small
# files that name the folder are copied for real, and fixed to say the new folder. If anything about this looks wrong, the copy is thrown
# away and the normal setup below does it the long way.
reuse_venv() {
    local old item name
    old="$(readlink -f "$1" 2>/dev/null)" || return 1
    [ -x "$old/bin/python" ] && [ "$old" != "$(pwd)/.venv" ] || return 1
    [ "$(cat "$old/made-with.txt" 2>/dev/null)" = "$PYVER" ] || return 1
    echo "Taking the libraries from the old folder instead of installing them again..."
    mkdir .venv || return 1
    for item in "$old"/* "$old"/.[!.]*; do
        [ -e "$item" ] || [ -L "$item" ] || continue
        name="$(basename "$item")"
        case "$name" in
            lib | lib64)
                if [ -L "$item" ]; then
                    cp -a "$item" ".venv/$name" || return 1
                else
                    cp -al "$item" ".venv/$name" 2>/dev/null || cp -a "$item" ".venv/$name" || return 1
                fi
                ;;
            *) cp -a "$item" ".venv/$name" || return 1 ;;
        esac
    done
    # The programs in .venv/bin start with a line naming the .venv they belong to: make it the new one. (Each is written to a new file and
    # swapped in, so a file that is shared with the old folder is never changed.)
    "$PY" - "$old" "$(pwd)/.venv" <<'FIXPATHS' || return 1
import os
import sys

old, new = sys.argv[1].encode(), sys.argv[2].encode()
bin_dir = os.path.join(sys.argv[2], "bin")
for name in os.listdir(bin_dir):
    path = os.path.join(bin_dir, name)
    if os.path.islink(path) or not os.path.isfile(path):
        continue
    with open(path, "rb") as handle:
        data = handle.read()
    if old not in data:
        continue
    if name.startswith("activate"):
        data = data.replace(old, new)
    elif data.startswith(b"#!"):
        first, separator, rest = data.partition(b"\n")
        data = first.replace(old, new) + separator + rest
    else:
        continue
    temporary = path + ".new"
    with open(temporary, "wb") as handle:
        handle.write(data)
    os.chmod(temporary, os.stat(path).st_mode)
    os.replace(temporary, path)
FIXPATHS
    .venv/bin/python -c "import pip, sys" >/dev/null 2>&1 || return 1
    echo "Done."
    return 0
}
if [ -n "$REUSE_VENV" ] && [ ! -x .venv/bin/python ]; then
    if ! reuse_venv "$REUSE_VENV"; then
        rm -rf .venv
        echo "The old libraries could not be reused, so they are installed from scratch."
    fi
fi
if [ -x .venv/bin/python ] && [ "$(cat .venv/made-with.txt 2>/dev/null)" != "$PYVER" ]; then
    echo "Setting things up again with the best Python found. This takes a few minutes..."
    rm -rf .venv
fi
if [ ! -x .venv/bin/python ]; then
    echo "First run: setting things up. On a Raspberry Pi this takes a few minutes..."
    if ! "$PY" -m venv .venv; then
        rm -rf .venv
        echo
        echo "Python could not make its private environment. On Raspberry Pi OS this usually fixes it:"
        echo "  sudo apt install python3-venv"
        fail
    fi
    printf '%s\n' "$PYVER" > .venv/made-with.txt
fi
VPY=".venv/bin/python"

# ---- 4. Install the libraries (again only if requirements.txt changed)
if ! cmp -s requirements.txt .venv/requirements.installed; then
    echo "Installing the libraries the bot needs..."
    "$VPY" -m pip install --disable-pip-version-check -r requirements.txt || fail
    cp requirements.txt .venv/requirements.installed
fi

# ---- 4b. The picture library (Pillow) that draws the /profile cards. Optional: without it /profile shows a text card instead.
if [ -f requirements-extras.txt ]; then
    if [ "$RETRY_MUSIC" = 1 ]; then
        rm -f .venv/extras.failed
    fi
    if ! "$VPY" -c "import PIL" >/dev/null 2>&1 && [ ! -f .venv/extras.failed ]; then
        echo "Installing the picture library for the profile cards..."
        rm -f extras-install.log
        if ! "$VPY" -m pip install --disable-pip-version-check -q -r requirements-extras.txt >> extras-install.log 2>&1; then
            touch .venv/extras.failed
            echo
            echo "The picture library could not be installed, so /profile shows a text card instead. The rest of the bot works fine."
            echo "The details are saved in the file extras-install.log."
            echo
        fi
    fi
fi

# ---- 5. The music add-ons. These are optional: if one can't be installed the bot still starts, only /music is affected.
MUSIC_STATE="ready"
if [ -f requirements-music.txt ]; then
    if [ "$RETRY_MUSIC" = 1 ]; then
        rm -f .venv/requirements-music.failed
    fi
    if cmp -s requirements-music.txt .venv/requirements-music.installed; then
        MUSIC_STATE="ready"
    elif cmp -s requirements-music.txt .venv/requirements-music.failed; then
        MUSIC_STATE="skipped"
        echo "The music add-ons did not install last time, so they are skipped."
        echo "To try again, run:  ./install-pi.sh"
        echo
    else
        echo "Installing the music add-ons. The first time this can take a few minutes..."
        rm -f music-install.log
        MUSICOK=1
        while IFS= read -r line || [ -n "$line" ]; do
            line="${line%$'\r'}"
            case "$line" in
                "" | "#"*) continue ;;
            esac
            echo "  - $line"
            if ! "$VPY" -m pip install --disable-pip-version-check -q "$line" >> music-install.log 2>&1; then
                MUSICOK=0
            fi
        done < requirements-music.txt
        if [ "$MUSICOK" = 1 ]; then
            cp requirements-music.txt .venv/requirements-music.installed
            MUSIC_STATE="ready"
        else
            cp requirements-music.txt .venv/requirements-music.failed
            MUSIC_STATE="failed"
            echo
            echo "Some of the music add-ons could not be installed, so the music commands will not work yet."
            echo "The rest of the bot works fine. The details are saved in the file music-install.log."
            if [ "$NEWPY" = 1 ]; then
                echo "Most likely your Python is too new for the music add-ons: install Python 3.13 and run ./install-pi.sh again."
            else
                echo "Type /music check in Discord to see what is missing."
            fi
            echo
        fi
    fi
fi

# ---- 6. Websites change often, so keep yt-dlp up to date. If this fails, for example because there is no internet, that is fine.
if [ "$MUSIC_STATE" = "ready" ] && [ -f .venv/requirements-music.installed ]; then
    if [ "$FORCE_UPDATE" = 1 ] || [ -z "$(find .venv/ytdlp-updated -mmin -360 2>/dev/null)" ]; then
        if "$VPY" -m pip install -U --disable-pip-version-check -q --retries 1 --timeout 15 "yt-dlp[default]" >/dev/null 2>&1; then
            touch .venv/ytdlp-updated
        fi
    fi
fi

if [ "$SETUP_ONLY" = 1 ]; then
    echo "Setup is done."
    exit 0
fi

# ---- 7. A bot that stops again and again right after it starts must not be started in a tight loop (Discord limits how often a bot may log
# in). The service starts the bot again 3 seconds after any stop, which is quick for a restart from the website or an update, so this is
# what slows a real crash loop down: from the third start within two minutes on, each start waits 20 seconds first.
mkdir -p data 2>/dev/null
NOW="$(date +%s)"
RECENT=""
COUNT=0
if [ -f data/.recent-starts ]; then
    while IFS= read -r when || [ -n "$when" ]; do
        case "$when" in "" | *[!0-9]*) continue ;; esac
        if [ $((NOW - when)) -ge 0 ] && [ $((NOW - when)) -lt 120 ]; then
            RECENT="$RECENT$when"$'\n'
            COUNT=$((COUNT + 1))
        fi
    done < data/.recent-starts
fi
printf '%s%s\n' "$RECENT" "$NOW" > data/.recent-starts 2>/dev/null
if [ "$COUNT" -ge 2 ] && [ "${SKIP_START_DELAY:-0}" != 1 ]; then
    echo "The bot has started $((COUNT + 1)) times in the last 2 minutes. Waiting 20 seconds first, so it does not keep trying in a tight loop."
    sleep 20
fi

echo
echo "Starting the bot. Press Ctrl+C to stop it (when it runs as a service, systemctl stops it)."
echo
exec "$VPY" main.py
