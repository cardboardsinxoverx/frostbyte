#!/usr/bin/env bash
# watch_adeck.sh — cron-driven "new guidance is out" notifier.
#
# Polls each storm's a-deck and fires a desktop notification the moment a model
# group's MEMBERS actually land (not when the wall clock rolls to a new synoptic
# cycle — see adeck_watch.py's header for why those are very different things).
# Dedup lives in watch_state/adeck_<ID>.json, so a standing condition notifies once.
#
# Recommended crontab — every 20 min covers the ~5-8 h post-cycle arrival window
# without hammering the mirrors:
#     */20 * * * * /mnt/fast/frostbyte_project/watch_adeck.sh AL922026
# Safe to run by hand too:  ./watch_adeck.sh AL922026 AL932026
set -uo pipefail

# Self-locating, same idiom as watch_wpac.sh: resolve through any symlink to the
# real checkout so cron can't silently depend on a stale path.
PROJ="${FROSTBYTE_PROJ:-$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)}"
PY="$PROJ/.venv-1/bin/python3"
LOG="$PROJ/watch_adeck.log"

# Systems to watch. Override on the command line:  ./watch_adeck.sh AL922026
WATCH=("$@")
[ ${#WATCH[@]} -eq 0 ] && WATCH=("AL922026")

# --- desktop-notification plumbing (cron has none of this by default) ---
export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/1000/bus}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

cd "$PROJ" || exit 1

# Don't let a slow run overlap the next cron fire.
exec 9>"$PROJ/.watch_adeck.lock"
if ! flock -n 9; then
    echo "$(date -u '+%Y-%m-%d %H:%MZ') another a-deck watch in progress — skipping" >> "$LOG"
    exit 0
fi

"$PY" feeds/adeck_watch.py check "${WATCH[@]}" --notify >> "$LOG" 2>&1
