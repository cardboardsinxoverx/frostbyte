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

PROJ="/media/evan/Main/frostbyte/frostbyte_project"
PY="$PROJ/.venv-1/bin/python3"
OUT="$PROJ/output"              # where tropical_wpac.py drops <ID>_*.png plots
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

# Once-per-boot cache sweep (instant no-op on every later run this boot).
"$PY" fb_cache_prune.py >> "$LOG" 2>&1 || true

STAMP="$(date -u '+%Y-%m-%d %H:%MZ')"
# current synoptic cycle (floor to 6h) → dedup key: replot on fresh guidance, not every 30 min
H=$(date -u +%H); CYC=$(printf '%s%02d' "$(date -u +%Y%m%d)" $(( 10#$H / 6 * 6 )))

echo "==== $STAMP  cycle=$CYC  watch=[${WATCH[*]}] ====" >> "$LOG"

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
    MWNEW=$("$PY" sat_tcweb.py --grab --storm "$SID" --basin wpac \
                --products "$MW_PRODUCTS" --out-dir "$OUT/mw" \
                --state "$STATE/mw_${SID}.json" 2>>"$LOG" | tee -a "$LOG" \
            | sed -n 's/^MW: \([0-9][0-9]*\) new.*/\1/p')
    if [ "${MWNEW:-0}" -gt 0 ] 2>/dev/null; then
        notify "FrostByte: $SID microwave" "$MWNEW new NRL MW frame(s) in output/mw/"
    fi

    # preflight exits non-zero when there's no a-deck yet OR the a-deck has gone
    # stale (JTWC discontinued the system — see its STALE line logged just above).
    if ! "$PY" preflight_wpac.py "$SID" >> "$LOG" 2>&1; then
        echo "  $SID: not plottable — waiting or discontinued (see preflight above)" >> "$LOG"
        continue
    fi

    MARK="$STATE/${SID}_${CYC}.done"
    if [ -f "$MARK" ]; then
        echo "  $SID: already plotted for cycle $CYC — skipping" >> "$LOG"
        continue
    fi

    echo "  $SID: READY → generating spaghetti plot suite…" >> "$LOG"
    REF="$(mktemp)"     # timestamp reference; find -newer is reliable here, -newermt is not
    "${CAP[@]}" "$PY" tropical_wpac.py spaghetti_wpac "$SID" false true >> "$LOG" 2>&1
    # The plotter prints "Success." even on failure, so verify by the PNGs it actually
    # dropped into output/ (named <ID>_*.png) rather than trusting its exit text.
    mapfile -t NEWPNGS < <(find "$OUT" -maxdepth 1 -name "${SID}_*.png" -newer "$REF" \
                                -printf '%f\n' 2>/dev/null | sort)
    rm -f "$REF"

    if [ "${#NEWPNGS[@]}" -gt 0 ]; then
        touch "$MARK"
        MAIN=$(printf '%s\n' "${NEWPNGS[@]}" | grep -m1 'model_track_guidance' \
               || printf '%s' "${NEWPNGS[0]}")
        echo "  $SID: DONE → ${#NEWPNGS[@]} plots in output/ (map: $MAIN)" >> "$LOG"
        notify "FrostByte: $SID plotted" "${#NEWPNGS[@]} plots in output/ — $MAIN"
    else
        echo "  $SID: a-deck present but plot produced no PNG (parser found nothing usable)" >> "$LOG"
        notify "FrostByte: $SID has data" "a-deck posted but no plot yet — worth a manual look"
    fi
done
