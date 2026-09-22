#!/usr/bin/env bash
# watch_locations.sh — cron-driven checker for saved FrostByte location watches.
#
# Runs `location_watch.py check --notify` for every saved watch, firing a desktop
# notification the moment a threshold rule crosses (dedup + cooldown live in the
# watch store, so a standing condition notifies once, not every run).
#
# Recommended crontab (hourly is plenty for NWS point forecasts):
#     0 * * * * /media/evan/Main/frostbyte/frostbyte_project/watch_locations.sh
# Safe to run by hand too:  ./watch_locations.sh
set -uo pipefail

PROJ="/media/evan/Main/frostbyte/frostbyte_project"
PY="$PROJ/.venv-1/bin/python3"
LOG="$PROJ/watch_locations.log"

# --- desktop-notification plumbing (cron has none of this by default) ---
export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/1000/bus}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

cd "$PROJ" || exit 1

# Don't let a slow run overlap the next cron fire.
exec 9>"$PROJ/.watch_locations.lock"
if ! flock -n 9; then
    echo "$(date -u '+%Y-%m-%d %H:%MZ') another watch-locations run in progress — skipping" >> "$LOG"
    exit 0
fi

STAMP="$(date -u '+%Y-%m-%d %H:%MZ')"
echo "==== $STAMP  location watch check ====" >> "$LOG"
"$PY" feeds/location_watch.py check --notify >> "$LOG" 2>&1
echo "  done" >> "$LOG"
