#!/bin/bash
# Sets the bot up on this computer for the folder this script is in and the user who runs it: the libraries in
# venv/, the systemd service, the weekly rotation of its log; then (re)starts the service and shows its first check.
# Run it again after an update of the bot or a move of its folder: it changes only what has changed.
#   ./install.sh           as the user the bot is to run as, not root: it asks for sudo where it needs it
#   ./install.sh --print   only shows the two files it would put into /etc; nothing changes
set -euo pipefail
cd "$(dirname "$0")"

NAME=deye_tapo_watch_bot
DIR=$(pwd -P)
SERVICE=/etc/systemd/system/$NAME.service
ROTATION=/etc/logrotate.d/$NAME
LOG=$NAME.log

say() { printf '%s\n' "$*"; }
fail() { printf '!! %s\n' "$*" >&2; exit 1; }

# A template next to this script, for this folder and user; its own comments at the top give way to where it came from.
render() {
    say "# Put here by $DIR/install.sh from $DIR/$1: change that file and run install.sh again."
    sed -e '/^#/d' -e "s|@DIR@|$DIR|g" -e "s|@USER@|$(id -un)|g" -e "s|@GROUP@|$(id -gn)|g" "$1"
}

# Writes the text into the file with sudo, owned by root and writable by root only (logrotate ignores a file others
# may write, and a umask may allow that); false if the file already has that text.
put() {
    if [ -f "$1" ] && [ "$(cat "$1")" = "$2" ]; then
        return 1
    fi
    printf '%s\n' "$2" | sudo tee "$1" >/dev/null && sudo chown root:root "$1" && sudo chmod 644 "$1" \
        || fail "can't write $1"
    say "Written: $1"
}

[ "$(id -u)" != 0 ] || fail "run it as the user the bot is to run as, not as root: it asks for sudo itself"
case $DIR in
    *[!A-Za-z0-9._/-]*) fail "the folder's path may have only Latin letters, digits and . _ - / (no spaces): $DIR" ;;
esac
for file in deye_tapo_watch_bot.py deye_tapo_watch_bot.service logrotate.conf requirements.txt .env.example; do
    [ -f "$file" ] || fail "no $file next to install.sh"
done
case "${1:-}" in
    "") ;;
    --print)
        say "=== $SERVICE"; render deye_tapo_watch_bot.service
        say "=== $ROTATION"; render logrotate.conf
        exit 0 ;;
    *) say "usage: ./install.sh [--print]" >&2; exit 2 ;;
esac
command -v systemctl >/dev/null || fail "the bot runs as a systemd service, and this computer has no systemd"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null \
    || fail "it needs Python 3.11 or newer as python3 (python-kasa does)"

# The settings first: without them the service would only fail every minute.
if [ ! -e .env ]; then
    (umask 077 && cp .env.example .env)
    say "Made .env from .env.example (readable by you only). Fill it in, and for the plugs make config.toml"
    say "(see SETUP.md); then run ./install.sh again."
    exit 0
fi

say "sudo is needed to put the service into /etc and start it."
sudo -v

if [ ! -e venv ]; then
    say "Making venv/ …"
    python3 -m venv venv || { rm -rf venv; fail "python3 can't make a venv; on Debian and Raspberry Pi OS: sudo apt install python3-venv"; }
fi
venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null \
    || fail "venv/ doesn't work or has a Python older than 3.11 (Python updated?): rm -r venv and run ./install.sh again"
say "Installing the libraries of requirements.txt into venv/ (on a Pi Zero the first time takes minutes) …"
venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt || fail "pip couldn't install requirements.txt"

touch "$LOG"  # by this user, before systemd opens it for the service
if put "$SERVICE" "$(render deye_tapo_watch_bot.service)"; then
    sudo systemctl daemon-reload
fi
sudo systemctl enable --quiet "$NAME"

logrotate=$(PATH=$PATH:/usr/sbin:/sbin command -v logrotate || true)
if [ -n "$logrotate" ] && [ -d /etc/logrotate.d ]; then
    put "$ROTATION" "$(render logrotate.conf)" || true
    sudo "$logrotate" --debug "$ROTATION" >/dev/null 2>&1 \
        || fail "logrotate doesn't take $ROTATION; sudo $logrotate --debug $ROTATION shows why"
else
    say "No logrotate here: the log won't be rotated (it grows by ~10 MB a year). Install it and run ./install.sh again."
fi

before=$(wc -l < "$LOG")
say "Restarting the service $NAME; its first check:"
sudo systemctl restart "$NAME"
# The first check: from its first line on, until the log has been quiet for 5 s; at most 2 min.
seen=0 quiet=0 new=""
for _ in $(seq 120); do
    sleep 1
    new=$(tail -n +$((before + 1)) "$LOG" | tr -d '\000')
    count=$(printf '%s' "$new" | grep -c '' || true)
    if [ "$count" != "$seen" ]; then
        seen=$count quiet=0
    else
        quiet=$((quiet + 1))
    fi
    if [ "$quiet" -ge 5 ] && grep -qE ' INFO deye: | ERROR |check failed|waiting for the clock' <<< "$new"; then
        break
    fi
done
[ -z "$new" ] || printf '%s\n' "$new" | sed 's/^/    /'
systemctl is-active --quiet "$NAME" || fail "the service doesn't run: sudo systemctl status $NAME"
if grep -qE ' ERROR |check failed|Traceback' <<< "$new"; then
    fail "the service runs, but its first check found a problem above; after a fix: sudo systemctl restart $NAME"
elif ! grep -q ' INFO deye: ' <<< "$new"; then
    if grep -q 'waiting for the clock' <<< "$new"; then
        say "The bot waits for the clock to be set from the internet (at most 10 min, see README.md), then checks."
    else
        fail "no check in the log after 2 min: sudo systemctl status $NAME"
    fi
fi
say "Done: the bot runs as the service $NAME and starts with the computer. Its log: $DIR/$LOG"
