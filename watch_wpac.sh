#!/usr/bin/env bash
# watch_wpac.sh — cron-driven watcher for WPac invests.
#
# For each system in WATCH, run the fast pre-flight (preflight_wpac.py). The moment
# an a-deck appears, auto-generate the spaghetti plot suite ONCE per synoptic cycle
# (00/06/12/18Z), pop a desktop notification, and log everything. Systems with no
# data yet are logged as "waiting" and cost only a few seconds — no failed full run.
#
# Installed via crontab (every 30 min). Safe to run by hand too:  ./watch_wpac.sh
set -uo pipefail

# Self-locating, same idiom as the .deb launcher: resolve through any symlink to
# the real checkout. Hardcoding a path meant cron silently depended on whatever
# that path happened to point at. Override with FROSTBYTE_PROJ if you ever want
# to drive a different checkout.
PROJ="${FROSTBYTE_PROJ:-$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)}"
PY="$PROJ/.venv-1/bin/python3"
OUT="$PROJ/output"              # NRL microwave frames go to $OUT/mw (sat_tcweb --out-dir)
LOG="$PROJ/watch_wpac.log"

STATE="$PROJ/watch_state"       # per-cycle "already plotted" markers live here
# NRL passive-microwave products to auto-grab per storm (override via env).
MW_PRODUCTS="${MW_PRODUCTS:-color89,color37,89pct,37V,windspeed}"

# Systems to watch. Override on the command line:  ./watch_wpac.sh WP972026 WP092026
WATCH=("$@")
[ ${#WATCH[@]} -eq 0 ] && WATCH=("WP972026")

# --- desktop-notification plumbing (cron has none of this by default) ---
export DISPLAY="${DISPLAY:-:0}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/1000/bus}"
# ...and the runtime dir the per-user systemd needs for `systemd-run --user`.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
notify() {  # notify "title" "body" — best-effort, never fails the script
    command -v notify-send >/dev/null 2>&1 && notify-send -u normal "$1" "$2" 2>/dev/null || true
}

mkdir -p "$STATE"
cd "$PROJ" || exit 1

# Don't let a slow run overlap the next cron fire.
exec 9>"$PROJ/.watch_wpac.lock"
if ! flock -n 9; then
    echo "$(date -u '+%Y-%m-%d %H:%MZ') another watch run in progress — skipping" >> "$LOG"
    exit 0
fi

# Keep the log from growing without end -- this runs from cron and has appended
# to the same file since the day it was written. A no-op until the cap is hit.
# Only the lock holder rotates: before the flock, an overlapping cron fire
# copy-truncated the log under the run still writing it, then found the lock
# held and left, losing that run's lines between the copy and the truncate.
"$PY" "$PROJ/core/fb_logrotate.py" "$LOG" --max-mb 20 --keep 3 --quiet 2>/dev/null || true

# Once-per-boot cache sweep (instant no-op on every later run this boot).
"$PY" core/fb_cache_prune.py >> "$LOG" 2>&1 || true

STAMP="$(date -u '+%Y-%m-%d %H:%MZ')"
# Wall-clock synoptic cycle. NO LONGER the dedup key -- see the per-storm CYC below --
# but still needed as the fallback for a warned storm whose guidance never touches the
# a-deck at all, and it's worth logging next to the real cycle to make a lag visible.
H=$(date -u +%H); WALLCYC=$(printf '%s%02d' "$(date -u +%Y%m%d)" $(( 10#$H / 6 * 6 )))

# --- where the plot suite actually lands -------------------------------------
# b26806a nested product output under <root>/<tool>/<YYYYMMDD>/, so tropical_wpac.py
# writes via fb_paths.output_dir() -- NOT the flat output/ this script used to scan.
# Ask fb_paths for the root rather than rebuilding the path here, so FROSTBYTE_OUTPUT
# and the installed-app layout are both honoured. Fall back to the old flat dir if
# the import fails (bad venv) -- worst case we're no worse off than before.
PLOTROOT="$("$PY" -c 'import fb_paths; print(fb_paths.OUTPUT_DIR)' 2>/dev/null)" || PLOTROOT=""
[ -n "$PLOTROOT" ] || PLOTROOT="$OUT"
PLOTDIR="$PLOTROOT/tropical_wpac"

echo "==== $STAMP  wall-clock cycle=$WALLCYC  watch=[${WATCH[*]}] ====" >> "$LOG"

# --- kernel-enforced resource ceiling for the heavy render (cgroup v2 scope) ---
# Cap the whole plot-suite job tree at a hard MemoryMax with swap disabled so an
# unattended runaway can't OOM or swap-thrash the desktop. Probe once; if the
# user systemd bus isn't reachable from this (cron) shell, CAP stays empty and
# the render just runs bare — never a hard dependency. Mirrors fb_limits.py.
MEM_MAX="${FROSTBYTE_MEM_MAX:-20G}"
CPU_QUOTA="${FROSTBYTE_CPU_QUOTA:-1000%}"
CAP=()
if [ -z "${FROSTBYTE_NO_CGROUP:-}" ] && command -v systemd-run >/dev/null 2>&1 \
   && systemd-run --user --scope --quiet --collect /bin/true >/dev/null 2>&1; then
    CAP=(systemd-run --user --scope --quiet --collect
         -p "MemoryMax=$MEM_MAX" -p MemorySwapMax=0 -p "CPUQuota=$CPU_QUOTA" --)
    echo "  resource cap: MemoryMax=$MEM_MAX MemorySwapMax=0 CPUQuota=$CPU_QUOTA" >> "$LOG"
else
    echo "  resource cap unavailable (no user systemd bus) — running uncapped" >> "$LOG"
fi

for SID in "${WATCH[@]}"; do
    # --- NRL passive-microwave: grab any new pass, INDEPENDENT of the a-deck ----
    # MW imagery posts on NRL tcweb for invests before/without an ATCF a-deck and
    # on its own polar-orbit cadence, so this runs every cycle regardless of the
    # preflight gate below. sat_tcweb dedups on frame timestamp (watch_state/mw_*.json),
    # so a 30-min cron only saves genuinely new passes. Best-effort; never fatal.
    MWNEW=$("$PY" engine/sat_tcweb.py --grab --storm "$SID" --basin wpac \
                --products "$MW_PRODUCTS" --out-dir "$OUT/mw" \
                --state "$STATE/mw_${SID}.json" 2>>"$LOG" | tee -a "$LOG" \
            | sed -n 's/^MW: \([0-9][0-9]*\) new.*/\1/p')
    if [ "${MWNEW:-0}" -gt 0 ] 2>/dev/null; then
        notify "FrostByte: $SID microwave" "$MWNEW new NRL MW frame(s) in output/mw/"
    fi

    # preflight exits non-zero when there's no a-deck yet OR the a-deck has gone
    # stale (JTWC discontinued the system — see its STALE line logged just above).
    if ! "$PY" tropical/preflight_wpac.py "$SID" >> "$LOG" 2>&1; then
        echo "  $SID: not plottable — waiting or discontinued (see preflight above)" >> "$LOG"
        continue
    fi

    # --- dedup key: the cycle whose GUIDANCE EXISTS, not the one on the clock --------
    # This used to be the wall-clock cycle, which meant the suite regenerated the instant
    # the clock rolled to 06z — against a deck that, for the first ~5-8 h after a cycle,
    # still holds the PREVIOUS run's ensemble members plus the interpolated aids (AVNI/
    # UKXI/CMCI/AEMI carry the prior cycle's data by construction). That produced a
    # 06z-stamped plot suite backed entirely by 00z members.
    #
    # adeck_watch.py answers the real question: the newest cycle at which an ensemble's
    # MEMBERS have actually landed. ANY watched group counts, deliberately — GEPS and
    # NAVGEM are 12-hourly (verified on WP122026: 21 members at 00z/12z, none at 06z/18z),
    # so requiring all of them would drop every off-cycle replot, and the WPac deck carries
    # no EPS/FGN/GenCast members at all (those are spliced from ECMWF open data and Weather
    # Lab), so requiring those would freeze the cycle permanently. GEFS is the heartbeat:
    # 31 members, every cycle.
    CYC="$("$PY" feeds/adeck_watch.py cycle "$SID" 2>>"$LOG")" || CYC=""
    if [ -z "$CYC" ]; then
        # No ensemble members in this storm's deck. NOT an error, and NOT a reason to skip:
        # preflight already cleared this storm, which for a warned system can mean the
        # b-deck/JTWC-warning route with a 0-row a-deck (TY DOLPHIN, 2026-08-04, rendered
        # the full suite that way). The spliced feeds that drive those products aren't
        # visible in the deck, so the clock is the only signal left — fall back to it and
        # say so, rather than silently never plotting.
        CYC="$WALLCYC"
        echo "  $SID: no ensemble members in a-deck — falling back to wall-clock cycle $CYC" >> "$LOG"
    else
        echo "  $SID: guidance cycle $CYC (wall clock reads $WALLCYC)" >> "$LOG"
    fi

    MARK="$STATE/${SID}_${CYC}.done"
    if [ -f "$MARK" ]; then
        echo "  $SID: already plotted for cycle $CYC — skipping" >> "$LOG"
        continue
    fi

    echo "  $SID: READY → generating spaghetti plot suite…" >> "$LOG"
    REF="$(mktemp)"     # timestamp reference; find -newer is reliable here, -newermt is not
    "${CAP[@]}" "$PY" tropical/tropical_wpac.py spaghetti_wpac "$SID" false true >> "$LOG" 2>&1
    # The plotter prints "Success." even on failure, so verify by the PNGs it actually
    # dropped (named <ID>_*.png) rather than trusting its exit text. Recurse instead of
    # -maxdepth 1: the files sit one level down in a <YYYYMMDD>/ dir, and recursing also
    # catches a render that crosses local midnight into the next day's folder. -newer
    # scopes this to the run we just made, so the pre-b26806a files can never match.
    mapfile -t NEWPNGS < <(find "$PLOTDIR" -type f -name "${SID}_*.png" -newer "$REF" \
                                -printf '%f\n' 2>/dev/null | sort)
    rm -f "$REF"

    if [ "${#NEWPNGS[@]}" -gt 0 ]; then
        touch "$MARK"
        MAIN=$(printf '%s\n' "${NEWPNGS[@]}" | grep -m1 'model_track_guidance' \
               || printf '%s' "${NEWPNGS[0]}")
        echo "  $SID: DONE → ${#NEWPNGS[@]} plots in ${PLOTDIR#"$PROJ/"}/ (map: $MAIN)" >> "$LOG"
        notify "FrostByte: $SID plotted" "${#NEWPNGS[@]} plots — $MAIN"
    else
        echo "  $SID: a-deck present but plot produced no PNG (parser found nothing usable)" >> "$LOG"
        notify "FrostByte: $SID has data" "a-deck posted but no plot yet — worth a manual look"
    fi
done
