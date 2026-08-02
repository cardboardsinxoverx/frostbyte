#!/usr/bin/env bash
# Render ported state maps, a few at a time, and report what each one drew.
#
# Usage: render_all.sh <ab> [<ab> ...]
#   e.g. render_all.sh KS NE CO
#
# Deliberately NOT a wide fan-out: each render pulls RAP + HRRR + RTMA grids
# and the whole IEM mesonet, so running fourteen at once swamps both this box
# and the upstream services. Set CONCURRENCY to change the width.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
MAPS="$REPO/state maps"
PY="${PY:-$REPO/.venv-1/bin/python3}"
[ -x "$PY" ] || PY=python3
LOGS="${LOGS:-$HERE/renders}"
CONCURRENCY="${CONCURRENCY:-3}"

cd "$MAPS"
mkdir -p "$LOGS"

render_one() {
    local lo="$1"
    local log="$LOGS/${lo}.log"
    if timeout 2400 "$PY" "${lo}_wx.py" > "$log" 2>&1; then
        local cities saved
        cities=$(grep -oE "Fetched [0-9]+ cities" "$log" | tail -1)
        saved=$(grep -oE "Saved: .*\.png" "$log" | tail -1)
        if [ -n "$saved" ]; then
            echo "OK     ${lo}  ${cities:-cities=?}  ${saved}"
        else
            echo "NOSAVE ${lo}  (exit 0 but no image written) -- see $log"
        fi
    else
        echo "FAIL   ${lo}  -- see $log"
        grep -E "Traceback|Error" "$log" | tail -3 | sed 's/^/         /'
    fi
}

for ab in "$@"; do
    lo=$(echo "$ab" | tr '[:upper:]' '[:lower:]')
    render_one "$lo" &
    while [ "$(jobs -rp | wc -l)" -ge "$CONCURRENCY" ]; do sleep 5; done
done
wait
echo "--- all renders finished ---"
