#!/usr/bin/env bash
# Build a state's split-suite siblings: SPC outlook, WWA alerts, NDFD forecast.
#
# Usage: build_siblings.sh <AB> "<State Name>"
#   e.g. build_siblings.sh KS Kansas
#
# Run build_state.sh FIRST -- all three siblings import the state's surface
# module (<ab>_wx.py) for its base map, so it has to exist and be correct.
set -euo pipefail

AB="$1"; NAME="$2"
LO=$(echo "$AB" | tr '[:upper:]' '[:lower:]')

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
MAPS="$REPO/state maps"
PY="${PY:-$REPO/.venv-1/bin/python3}"
[ -x "$PY" ] || PY=python3
CFG="$HERE/configs/$LO.json"

[ -f "$CFG" ] || { echo "SKIP $AB: no config at $CFG"; exit 2; }
[ -f "$MAPS/${LO}_wx.py" ] || { echo "FAIL $AB: ${LO}_wx.py missing -- run build_state.sh first"; exit 1; }

cd "$MAPS"
export PYTHONPATH="$HERE:${PYTHONPATH:-}"

for kind in spc wwa wx_fcst; do
    out="${LO}_${kind}.py"
    "$PY" "$HERE/derive_state.py" "sc_${kind}.py" "$out" "South Carolina" SC "$NAME" "$AB" > /dev/null
    # Only the forecast module carries its own cartography; spc and wwa borrow
    # the surface module's base map wholesale, so a rename is all they need.
    if [ "$kind" = "wx_fcst" ]; then
        "$PY" "$HERE/inject_fcst.py" "$out" "$CFG"
    fi
    "$PY" -m py_compile "$out"

    LEAK="carolina|south_carolina|_SC_POLYGON_CACHE|build_sc_base_map|add_non_sc_veil|US-SC|import sc_wx|Congaree|Wateree|Orangeburg|Spartanburg|Myrtle Beach|get_nws_alerts\\('SC'|SC-clipped|over SC\\."
    if grep -qE "$LEAK" "$out"; then
        echo "FAIL $AB/$kind: South Carolina content survived:"
        grep -nE "$LEAK" "$out" | head -5
        exit 1
    fi
    echo "  built $out"
done

echo "BUILT $AB siblings -> ${LO}_spc.py ${LO}_wwa.py ${LO}_wx_fcst.py"
