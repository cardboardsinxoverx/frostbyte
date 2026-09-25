"""Regression tests for the b-deck storm-state classifier (fbyt_verify._infer_state).

Decks built from NCEP_TCVITALS -- every WPac/IO system in the bank, plus some CPac --
carry 'XX' in ATCF col 11 for their whole life, typhoon fixes included. Because 'XX'
is not in TC_STATES, Dolphin's 75-kt fixes were bucketed with 20-kt invests: --tc-only
dropped the entire WPac, and `report`'s by-init-phase block silently became a basin
split (Atlantic + EPac on the tc-init row, all of WPac on "genesis", n=123 of 204),
which is how a long-lead WPac warm bias came to read as a bank-wide genesis balloon.

No network, no plotting.  Run: ./frostbyte/bin/python test_fbyt_verify_state.py"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
from fbyt_verify import TC_STATES, _infer_state, parse_best

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


def bline(basin, num, dtg, vmax, state, lat="279N", lon="1197E"):
    return (f"{basin}, {num}, {dtg},   , BEST,   0, {lat}, {lon}, {vmax:4d},  970, "
            f"{state},  34, NEQ,  255,  170,  170,  240, 997,  320,  20,   0,   0,   W,"
            f"   0,   X, 275,  10,    TESTER, D, , , , , , ,  , TEST, JTWC, SRC, ")


print("-- a deck that classifies its own fixes is left alone --")
for st in ('TD', 'TS', 'HU', 'TY', 'DB', 'LO', 'EX', 'WV'):
    check(f"{st} passes through untouched", _infer_state(st, 75.0, 'AL') == st)
check("EX at typhoon force is not promoted", _infer_state('EX', 90.0, 'WP') == 'EX')

print("-- XX resolves from vmax at the standard ATCF thresholds --")
check("XX @ 75 kt in WPac -> TY", _infer_state('XX', 75.0, 'WP') == 'TY')
check("XX @ 75 kt in Atlantic -> HU", _infer_state('XX', 75.0, 'AL') == 'HU')
check("XX @ 64 kt is typhoon force (inclusive)", _infer_state('XX', 64.0, 'WP') == 'TY')
check("XX @ 63 kt is still TS", _infer_state('XX', 63.0, 'WP') == 'TS')
check("XX @ 34 kt -> TS (inclusive floor)", _infer_state('XX', 34.0, 'WP') == 'TS')
check("XX @ 55 kt -> TS", _infer_state('XX', 55.0, 'IO') == 'TS')

print("-- below TS force an XX deck stays unclassified, never promoted to TD --")
for v in (33.0, 25.0, 20.0, 0.0):
    check(f"XX @ {v:.0f} kt stays XX", _infer_state('XX', v, 'WP') == 'XX')
    check(f"...and stays out of TC_STATES", _infer_state('XX', v, 'WP') not in TC_STATES)
check("XX with missing vmax stays XX", _infer_state('XX', float('nan'), 'WP') == 'XX')
check("empty col 11 with missing vmax stays empty",
      _infer_state('', float('nan'), 'WP') == '')
check("empty col 11 at typhoon force still resolves", _infer_state('', 80.0, 'WP') == 'TY')

print("-- basin routing --")
for b in ('WP', 'IO', 'SH'):
    check(f"{b} @ 90 kt -> TY", _infer_state('XX', 90.0, b) == 'TY')
for b in ('AL', 'EP', 'CP'):
    check(f"{b} @ 90 kt -> HU", _infer_state('XX', 90.0, b) == 'HU')

print("-- end-to-end through parse_best: Dolphin's own deck --")
# The real shape of bwp122026: every fix XX, intensity running up and back down.
deck = "\n".join([
    bline('WP', 12, '2026080500', 30, 'XX'),   # pre-classification
    bline('WP', 12, '2026080606', 45, 'XX'),   # TS force
    bline('WP', 12, '2026080818', 75, 'XX'),   # typhoon
    bline('WP', 12, '2026080918', 55, 'XX'),   # decaying
])
rows = parse_best(deck)
states = [rows[k][4] for k in sorted(rows)]
check("XX deck resolves to [XX, TS, TY, TS]", states == ['XX', 'TS', 'TY', 'TS'],
      f"got {states}")
check("the 75-kt fix now counts as a TC", states[2] in TC_STATES)
check("the 30-kt fix still does not", states[0] not in TC_STATES)
tc_fixes = sum(1 for s in states if s in TC_STATES)
check("3 of 4 fixes enter the --tc-only sample (was 0)", tc_fixes == 3, f"got {tc_fixes}")

print("-- a real JTWC/NHC deck is unaffected --")
real = "\n".join([
    bline('EP', 6, '2026072800', 25, 'DB'),
    bline('EP', 6, '2026072812', 35, 'TS'),
    bline('EP', 6, '2026072900', 90, 'HU'),
])
rows = parse_best(real)
check("DB/TS/HU preserved verbatim",
      [rows[k][4] for k in sorted(rows)] == ['DB', 'TS', 'HU'])

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
