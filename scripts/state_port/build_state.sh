#!/usr/bin/env bash
# Build one ported state map module end to end:
#   merge rivers/data_states -> validate against IEM -> derive from the
#   template -> inject the state's own cartography -> compile -> leak check
#
# Usage: build_state.sh <AB> "<State Name>"
#   e.g. build_state.sh KS Kansas
#
# Set PY to pick a different interpreter (defaults to the repo's .venv-1).
set -euo pipefail

AB="$1"; NAME="$2"
LO=$(echo "$AB" | tr '[:upper:]' '[:lower:]')

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
MAPS="$REPO/state maps"
PY="${PY:-$REPO/.venv-1/bin/python3}"
[ -x "$PY" ] || PY=python3
CFG="$HERE/configs/$LO.json"
TEMPLATE="${TEMPLATE:-sc_wx.py}"          # any already-ported state works

[ -f "$CFG" ] || { echo "SKIP $AB: no config at $CFG"; exit 2; }

# 1. Fold in the pieces the per-state configs do not carry.
"$PY" - "$CFG" "$HERE/state_meta.json" "$AB" <<'EOF'
import json, sys
cfg_p, meta_p, ab = sys.argv[1:4]
cfg = json.load(open(cfg_p)); meta = json.load(open(meta_p))[ab]
cfg["rivers"] = meta["rivers"]
cfg["data_states"] = meta["data_states"]
cfg["tz"] = meta["tz"]
json.dump(cfg, open(cfg_p, "w"), indent=2)
EOF

# 2. Ground-truth the stations before anything is written to a .py file. A bad
#    ICAO is not an error at render time -- it is a silent hole in the field.
NB=$("$PY" -c "import json;print(' '.join(json.load(open('$HERE/state_meta.json'))['$AB']['data_states']))")
"$PY" "$HERE/validate_state.py" "$CFG" $NB

# 3. Mechanical derivation from the ported template, then the state's own data.
cd "$MAPS"
"$PY" "$HERE/derive_state.py" "$TEMPLATE" "${LO}_wx.py" "South Carolina" SC "$NAME" "$AB" > /dev/null
"$PY" "$HERE/inject_state.py" "${LO}_wx.py" "$CFG"
"$PY" -m py_compile "${LO}_wx.py"

# 4. Nothing from the template's state may survive. Only tokens that are
#    unmistakably South Carolina's -- Charleston is West Virginia's capital and
#    Columbia is a real Missouri city, so bare city names cannot be the test.
LEAK="carolina|south_carolina|_SC_POLYGON_CACHE|build_sc_base_map|add_non_sc_veil|US-SC|Congaree|Wateree|Santee|Saluda|Edisto|Pee Dee|Orangeburg|Spartanburg|Myrtle Beach"
if grep -qE "$LEAK" "${LO}_wx.py"; then
    echo "FAIL $AB: South Carolina content survived the derivation:"
    grep -nE "$LEAK" "${LO}_wx.py" | head
    exit 1
fi

echo "BUILT $AB -> ${LO}_wx.py"
