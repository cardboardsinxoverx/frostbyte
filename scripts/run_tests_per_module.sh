#!/usr/bin/env bash
# ============================================================================
# Run FrostByte's suite ONE MODULE PER PROCESS.
#
# A bare `pytest` runs all ~170 modules in one interpreter. Several of them
# build a real WeatherLauncherApp (a few GB each, with QtWebEngine views), and
# two of those in one process abort the interpreter: on PR #20 the run died
# with "Fatal Python error: Aborted" a third of the way through, inside
# test_meso_products_layout, taking the failure summary with it -- and
# test_mapwin + test_memwatch in one process reproduces exit 134 on the dev
# box, in test_mapwin's teardown, while each passes alone. The same one
# process also made test_memwatch fail on its own RSS thresholds, because the
# launchers before it had already grown the process.
#
# A module that fails is run once more, alone: GUI timing tests flake under
# load, and a lone re-run is how that is told from a real failure. It has to
# fail twice to fail the build.
#
# USAGE:  scripts/run_tests_per_module.sh [-j N]      (default 2 at a time)
# ============================================================================
set -u
JOBS=2
[ "${1:-}" = "-j" ] && JOBS="${2:-2}"
LOGS="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/frostbyte-pytest.$$"
mkdir -p "$LOGS"

# conftest.py decides which test_*.py files are pytest modules; ask it.
mapfile -t MODS < <(pytest -o addopts="" --collect-only -q 2>/dev/null \
                    | sed -n 's/::.*//p' | sort -u)
if [ "${#MODS[@]}" -eq 0 ]; then
    echo "ERROR: collection found no test modules" >&2
    pytest --collect-only -q | tail -20 >&2
    exit 1
fi
echo "${#MODS[@]} modules, $JOBS at a time; logs in $LOGS"

run_one() {
    local m="$1" rc
    pytest "$m" > "$LOGS/$m.log" 2>&1
    rc=$?
    # 5 = nothing collected (every test deselected or skipped at import)
    if [ $rc -eq 0 ] || [ $rc -eq 5 ]; then echo "ok    $m"; else echo "FAIL  $m (exit $rc)"; fi
}
export -f run_one
export LOGS

printf '%s\n' "${MODS[@]}" | xargs -P "$JOBS" -I{} bash -c 'run_one "$@"' _ {} \
    | tee "$LOGS/_summary.txt"

mapfile -t FAILED < <(sed -n 's/^FAIL  \(\S*\).*/\1/p' "$LOGS/_summary.txt")
STILL=()
for m in "${FAILED[@]}"; do
    echo "--- re-running $m alone"
    if pytest "$m" > "$LOGS/$m.retry.log" 2>&1; then
        echo "ok on retry  $m  (failed under load; see $m.log)"
    else
        STILL+=("$m")
    fi
done

if [ "${#STILL[@]}" -gt 0 ]; then
    for m in "${STILL[@]}"; do
        echo "=================== $m (failed twice)"
        tail -n 120 "$LOGS/$m.retry.log"
    done
    echo "FAILED: ${STILL[*]}"
    exit 1
fi
echo "all ${#MODS[@]} modules passed (${#FAILED[@]} needed a retry)"
