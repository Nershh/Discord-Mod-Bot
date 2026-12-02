#!/usr/bin/env bash
# Run by start-bot.sh before every start. When the bot was just updated from the dashboard's Update page and the new version keeps
# failing to start, this puts the files from before the update back, so the bot is never left broken.
#
#   exit code 0   carry on starting
#   exit code 10  the old version was put back: start again from the top
#
# How it knows: the update leaves a note, data/updates/pending, holding the number of starts so far. A version that runs well for a
# minute removes the note itself. A note that is older than an hour is thrown away (the bot was stopped on purpose, say).

set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 0

UPDATES="data/updates"
PENDING="$UPDATES/pending"

[ -f "$PENDING" ] || exit 0

if [ -n "$(find "$PENDING" -mmin +60 2>/dev/null)" ]; then
    rm -f "$PENDING"
    exit 0
fi

TRIES="$(cat "$PENDING" 2>/dev/null)"
case "$TRIES" in
    '' | *[!0-9]*) TRIES=0 ;;
esac

if [ "$TRIES" -lt 3 ] || [ ! -d "$UPDATES/previous" ]; then
    echo $((TRIES + 1)) > "$PENDING"
    exit 0
fi

echo
echo "The update did not start properly 3 times in a row. Putting back the version from before it..."
for item in "$UPDATES/previous"/* "$UPDATES/previous"/.[!.]*; do
    [ -e "$item" ] || continue
    name="$(basename "$item")"
    case "$name" in
        "" | .env | data | .venv | venv | .git) continue ;;
    esac
    rm -rf -- "./$name"
    mv -- "$item" "./$name"
done
rm -f "$PENDING"
echo "The update did not start properly 3 times in a row, so the version from before it was put back." > "$UPDATES/rolled-back.txt"
echo "Done. Starting the earlier version."
echo
exit 10
