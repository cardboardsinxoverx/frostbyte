#!/usr/bin/env bash
# collect_severe_verify.sh — cron-driven GEFS severe-outlook verification collector.
#
# Banks, for later calibration of the 14-day severe product:
#   • the day-1..14 hazard probabilities for the newest cached GEFS cycle
#     (the thing under test — gefs_severe prunes its ~400 MB/cycle member cache
#     to 2 cycles, so a cycle not banked now cannot be re-derived without
#     re-downloading the whole GEFS run)
#   • SPC storm reports for recent convective days (the truth)
#
# THE TWO HALVES ARE NOT EQUALLY URGENT, and it matters for how you schedule this:
#   FORECAST  perishable. Only cycles whose member cache is on disk can be
#             banked, and that cache only exists because severe_outlook.py ran.
#             If you want a COMPLETE forecast record you need either
#             severe_outlook.py on a schedule, or --fetch below.
#   TRUTH     not perishable. SPC keeps /climo/reports back years (verified to
#             2020), so missed observation days can always be backfilled later:
#               ./collect_severe_verify.sh --obs-only --days 365
#
# BANDWIDTH WARNING: passing --fetch makes this pull a full 31-member GEFS cycle
# (~4.5 GB) when none is cached. On a link already carrying the GOES prefetch
# that will hurt. It is deliberately NOT the default.
#
# Recommended crontab — hourly is fine and cheap; it banks a cycle the first
# time it sees one and is a no-op afterwards:
#   25 * * * *  /media/evan/Main/frostbyte/frostbyte_project/collect_severe_verify.sh >> /media/evan/Main/frostbyte/frostbyte_project/severe_verify.log 2>&1
#
# By hand:
#   ./collect_severe_verify.sh                  # newest cached cycle + 10 days of truth
#   ./collect_severe_verify.sh --fetch          # pull the GEFS run if nothing cached
#   ./collect_severe_verify.sh --obs-only --days 60
set -uo pipefail

PROJ="/media/evan/Main/frostbyte/frostbyte_project"
PY="$PROJ/.venv-1/bin/python3"
LOG="$PROJ/severe_verify.log"

OBS_ONLY=0
ARGS=()
for a in "$@"; do
    case "$a" in
        --obs-only) OBS_ONLY=1 ;;
        *) ARGS+=("$a") ;;
    esac
done

export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/1000/bus}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
notify() {  # best-effort, never fails the script
    command -v notify-send >/dev/null 2>&1 && notify-send -u normal "$1" "$2" 2>/dev/null || true
}

cd "$PROJ" || exit 1

# A --fetch run can take an hour on a slow link; never let two overlap.
exec 9>"$PROJ/.collect_severe_verify.lock"
if ! flock -n 9; then
    echo "$(date -u '+%Y-%m-%d %H:%MZ') another severe collect in progress — skipping" >> "$LOG"
    exit 0
fi

STAMP="$(date -u '+%Y-%m-%d %H:%MZ')"
echo "==== $STAMP  severe collect args=[${ARGS[*]:-default}] ====" >> "$LOG"

# Kernel-enforced ceiling, same idiom as collect_fbyt_verify.sh. Reading 31
# member caches is numpy-heavy; cap it so an unattended run cannot swap-thrash
# the desktop. Falls back to running bare when cron has no user systemd bus.
MEM_MAX="${FROSTBYTE_MEM_MAX:-8G}"
CPU_QUOTA="${FROSTBYTE_CPU_QUOTA:-600%}"
CAP=()
if [ -z "${FROSTBYTE_NO_CGROUP:-}" ] && command -v systemd-run >/dev/null 2>&1 \
   && systemd-run --user --scope --quiet --collect /bin/true >/dev/null 2>&1; then
    CAP=(systemd-run --user --scope --quiet --collect
         -p "MemoryMax=$MEM_MAX" -p MemorySwapMax=0 -p "CPUQuota=$CPU_QUOTA" --)
else
    echo "  resource cap unavailable (no user systemd bus) — running uncapped" >> "$LOG"
fi

if [ "$OBS_ONLY" -eq 1 ]; then
    "${CAP[@]}" "$PY" products/severe_verify.py obs "${ARGS[@]}" >> "$LOG" 2>&1
    RC=$?
else
    "${CAP[@]}" "$PY" products/severe_verify.py collect "${ARGS[@]}" >> "$LOG" 2>&1
    RC=$?
fi

if [ "$RC" -eq 0 ]; then
    echo "  collect OK" >> "$LOG"
else
    # rc=1 is the ordinary "this cycle was already banked and no new report day
    # closed" case, not a failure worth a desktop popup.
    echo "  nothing new banked (rc=$RC)" >> "$LOG"
fi
exit 0
