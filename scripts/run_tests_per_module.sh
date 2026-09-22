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
# USAGE:  scripts/run_tests_per_module.sh [-j N] [module ...]
#         (default 2 at a time; with no modules named, the whole suite)
# ============================================================================
set -u
JOBS=2
if [ "${1:-}" = "-j" ]; then JOBS="${2:-2}"; shift 2; fi
LOGS="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/frostbyte-pytest.$$"
mkdir -p "$LOGS"

# conftest.py decides which test_*.py files are pytest modules; ask it.
if [ "$#" -gt 0 ]; then
    MODS=("$@")
else
    mapfile -t MODS < <(pytest -o addopts="" --collect-only -q 2>/dev/null \
                        | sed -n 's/::.*//p' | sort -u)
fi
if [ "${#MODS[@]}" -eq 0 ]; then
    echo "ERROR: collection found no test modules" >&2
    pytest --collect-only -q | tail -20 >&2
    exit 1
fi
echo "${#MODS[@]} modules, $JOBS at a time; logs in $LOGS"

# A module that hangs is a failure, not a wait. No module takes more than a
# few minutes alone; a stuck fork in test_warm_render held PR #22's retry for
# 77 minutes with nothing in the log until the run was cancelled. 124 is
# timeout's own exit code, so a hang shows up as "(exit 124)".
MOD_TIMEOUT="${MOD_TIMEOUT:-900}"
export MOD_TIMEOUT

# A module's log file: every module is "<folder>/test_*.py" now, so the slash
# always has to go. The space is handled too -- it is one rename away from
# coming back, and tr costs nothing.
logname() { printf '%s' "$1" | tr '/ ' '__'; }

run_one() {
    local m="$1" rc
    timeout -k 30 "$MOD_TIMEOUT" pytest "$m" > "$LOGS/$(logname "$m").log" 2>&1
    rc=$?
    # 5 = nothing collected (every test deselected or skipped at import).
    # The module rides after a TAB so a path with spaces parses back whole.
    if [ $rc -eq 0 ] || [ $rc -eq 5 ]; then printf 'ok\t%s\n' "$m"
    else printf 'FAIL\t%s\t(exit %s)\n' "$m" "$rc"; fi
}
export -f run_one logname
export LOGS

printf '%s\n' "${MODS[@]}" | xargs -d '\n' -P "$JOBS" -I{} bash -c 'run_one "$@"' _ {} \
    | tee "$LOGS/_summary.txt"

mapfile -t FAILED < <(awk -F'\t' '$1 == "FAIL" { print $2 }' "$LOGS/_summary.txt")
STILL=()
for m in "${FAILED[@]}"; do
    echo "--- re-running $m alone"
    if timeout -k 30 "$MOD_TIMEOUT" pytest "$m" \
            > "$LOGS/$(logname "$m").retry.log" 2>&1; then
        echo "ok on retry  $m  (failed under load; see $(logname "$m").log)"
    else
        STILL+=("$m")
    fi
done

if [ "${#STILL[@]}" -gt 0 ]; then
    for m in "${STILL[@]}"; do
        echo "=================== $m (failed twice)"
        tail -n 120 "$LOGS/$(logname "$m").retry.log"
    done
    echo "FAILED: ${STILL[*]}"
    exit 1
fi
echo "all ${#MODS[@]} modules passed (${#FAILED[@]} needed a retry)"
