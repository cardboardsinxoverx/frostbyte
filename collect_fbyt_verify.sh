#!/usr/bin/env bash
# collect_fbyt_verify.sh — cron-driven FBYT model-verification collector.
#
# Every synoptic cycle, discover the active storms in every basin and bank, for each:
#   • the official a-deck snapshot (OFCL + all guidance — the peer benchmark)
#   • the b-deck / best track (the truth we score FBYT against)
#   • FBYT's own forecast, run live and written to disk (nothing else saves it)
# so that later `fbyt_verify.py report` can score FBYT's track/intensity error and
# tell us where to improve it. All data is derived from public NHC/JTWC decks + GFS,
# so running this on ONE machine captures the complete verification record.
#
# Recommended crontab (10 min after each 6-hourly synoptic cycle posts):
#   10 1,7,13,19 * * *  /mnt/fast/frostbyte_project/collect_fbyt_verify.sh >> /mnt/fast/frostbyte_project/fbyt_verify.log 2>&1
# Safe to run by hand too:  ./collect_fbyt_verify.sh          (auto-discover)
#                           ./collect_fbyt_verify.sh AL092026 (explicit ids)
set -uo pipefail

# Self-locating, same idiom as the .deb launcher: resolve through any symlink to
# the real checkout. Hardcoding a path meant cron silently depended on whatever
# that path happened to point at. Override with FROSTBYTE_PROJ if you ever want
# to drive a different checkout.
PROJ="${FROSTBYTE_PROJ:-$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)}"
PY="$PROJ/.venv-1/bin/python3"
LOG="$PROJ/fbyt_verify.log"

# Explicit ids override auto-discovery:  ./collect_fbyt_verify.sh AL092026 EP062026
ARGS=("$@")

# --- desktop-notification plumbing (cron has none of this by default) ---
export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/1000/bus}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
notify() {  # notify "title" "body" — best-effort, never fails the script
    command -v notify-send >/dev/null 2>&1 && notify-send -u normal "$1" "$2" 2>/dev/null || true
}

cd "$PROJ" || exit 1

# Don't let a slow FBYT run (GFS fetch) overlap the next cron fire.
exec 9>"$PROJ/.collect_fbyt_verify.lock"
if ! flock -n 9; then
    echo "$(date -u '+%Y-%m-%d %H:%MZ') another collect run in progress — skipping" >> "$LOG"
    exit 0
fi

# Keep the log from growing without end -- this runs from cron and has appended
# to the same file since the day it was written. A no-op until the cap is hit.
# Only the lock holder rotates: before the flock, an overlapping cron fire
# copy-truncated the log under the run still writing it, then found the lock
# held and left, losing that run's lines between the copy and the truncate.
"$PY" "$PROJ/core/fb_logrotate.py" "$LOG" --max-mb 20 --keep 3 --quiet 2>/dev/null || true

STAMP="$(date -u '+%Y-%m-%d %H:%MZ')"
echo "==== $STAMP  collect args=[${ARGS[*]:-auto}] ====" >> "$LOG"

# --- kernel-enforced resource ceiling (cgroup v2 scope), same idiom as watch_wpac.sh ---
# The FBYT step loads a GFS environment (numpy-heavy); cap it so an unattended runaway
# can't OOM or swap-thrash the desktop. Falls back to running bare if the user systemd
# bus isn't reachable from this (cron) shell.
MEM_MAX="${FROSTBYTE_MEM_MAX:-12G}"
CPU_QUOTA="${FROSTBYTE_CPU_QUOTA:-800%}"
CAP=()
if [ -z "${FROSTBYTE_NO_CGROUP:-}" ] && command -v systemd-run >/dev/null 2>&1 \
   && systemd-run --user --scope --quiet --collect /bin/true >/dev/null 2>&1; then
    CAP=(systemd-run --user --scope --quiet --collect
         -p "MemoryMax=$MEM_MAX" -p MemorySwapMax=0 -p "CPUQuota=$CPU_QUOTA" --)
    echo "  resource cap: MemoryMax=$MEM_MAX MemorySwapMax=0 CPUQuota=$CPU_QUOTA" >> "$LOG"
else
    echo "  resource cap unavailable (no user systemd bus) — running uncapped" >> "$LOG"
fi

"${CAP[@]}" "$PY" tropical/fbyt_verify.py collect "${ARGS[@]}" >> "$LOG" 2>&1
RC=$?
if [ "$RC" -eq 0 ]; then
    echo "  collect OK" >> "$LOG"
    notify "FrostByte verify" "Banked a-deck/b-deck/FBYT for active storm(s)."
else
    echo "  collect: no active storms / nothing banked (rc=$RC)" >> "$LOG"
fi

# --- best-track refresh: the piece `collect` structurally cannot do -------------
# collect only walks discover_active(), so a storm's truth stops being re-pulled the
# moment its a-deck goes stale -- yet that is exactly when NHC/JTWC begin revising the
# best track, and the post-season final track is what we actually want to score
# against. refresh walks the BANK instead, so finished storms keep their truth current.
# One b-deck GET per banked storm, no model run, so it is cheap enough to ride along
# on every cycle. Runs regardless of whether collect found anything.
"$PY" tropical/fbyt_verify.py refresh >> "$LOG" 2>&1 || echo "  refresh: failed (non-fatal)" >> "$LOG"
exit 0
