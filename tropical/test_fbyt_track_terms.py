"""Regression tests for the 2026-09-18 track round.

Two things broke silently before and must not again:

  * fbyt_replay scored every cron-banked run against the init's OWN GFS cycle, while the
    collector's log shows 96% of them integrated the cycle six hours earlier. Nine tuning
    rounds were judged against a model the live aid almost never runs. _live_env_cycles now
    reads the log; these tests pin that, including the fallback for an unlogged row.
  * a track switch that is "off" must be byte-identical to the model without it, or the
    next A/B quietly compares two different controls.

No network, no plotting.  Run: ./.venv-1/bin/python3 test_fbyt_track_terms.py"""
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
import os
import tempfile

import numpy as np

import fbyt
from fbyt import Environment, run_model, STEER_LEVELS

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


def _env(u_ms=-4.0, v_ms=0.5):
    """Uniform easterlies over a warm ocean."""
    lat = np.arange(0.0, 45.25, 1.0)
    lon = np.arange(-110.0, -29.75, 1.0)
    times = np.arange(0.0, 121.0, 12.0)
    shape = (len(times), len(lat), len(lon))
    u = {l: np.full(shape, u_ms) for l in STEER_LEVELS}
    v = {l: np.full(shape, v_ms) for l in STEER_LEVELS}
    return Environment(times, lat, lon, u, v, np.full(shape, 65.0),
                       np.full(shape[1:], 28.5), np.zeros(shape[1:], bool))


def _with(overrides, init):
    saved = {k: getattr(fbyt, k) for k in overrides}
    try:
        for k, v in overrides.items():
            setattr(fbyt, k, v)
        return run_model(_env(), init, verbose=False)
    finally:
        for k, v in saved.items():
            setattr(fbyt, k, v)


INIT = {'lat': 15.0, 'lon': -60.0, 'vmax': 70.0}

print("-- beta drift: less drift = less poleward and less westward --")
hi = _with({'BETA_DRIFT_KT': 4.3}, INIT)
lo = _with({'BETA_DRIFT_KT': 3.0}, INIT)
k48 = hi['fhr'].index(48)
check("3.0 kt ends south of 4.3 kt at f048", lo['lat'][k48] < hi['lat'][k48],
      f"{lo['lat'][k48]:.2f} vs {hi['lat'][k48]:.2f}N")
check("...and east of it", lo['lon'][k48] > hi['lon'][k48])
dn = (hi['lat'][k48] - lo['lat'][k48]) * 60.0
check("the f048 gap is the drift difference (1.3 kt toward 315 for 48 h)",
      35.0 < dn < 55.0, f"{dn:.0f} nm north")

print("-- the off switches are byte-identical --")
base = _with({}, INIT)
m = dict(INIT, motion_kt=(-20.0, 8.0))
off = _with({'MOTION_BLEND_W0': 0.0}, m)
check("motion in init + W0 = 0 changes nothing", off['lat'] == base['lat'] and off['lon'] == base['lon'])
nomot = _with({'MOTION_BLEND_W0': 0.5}, INIT)
check("W0 > 0 + no motion in init changes nothing",
      nomot['lat'] == base['lat'] and nomot['lon'] == base['lon'])
for bad in ((float('nan'), 1.0), (90.0, 0.0), 'fast', (1.0,)):
    r = _with({'MOTION_BLEND_W0': 0.5}, dict(INIT, motion_kt=bad))
    check(f"garbage motion {bad!r} is ignored", r['lat'] == base['lat'] and r['lon'] == base['lon'])
calv = _with({'TRACK_V_CALIBRATED': False}, INIT)
check("TRACK_V_CALIBRATED False is the raw-V track", calv['lat'] == base['lat'])

print("-- motion blend: starts on the observed motion, ends on the model's --")
obs = (-16.0, 6.0)                                   # a fast WNW mover; the model wants ~ -10, +3
on = _with({'MOTION_BLEND_W0': 1.0, 'MOTION_BLEND_EFOLD_H': 12.0}, dict(INIT, motion_kt=obs))
k6 = on['fhr'].index(6)
cl = np.cos(np.radians(15.0))
u6 = (on['lon'][k6] - on['lon'][0]) * 60.0 * cl / 6.0
ub = (base['lon'][k6] - base['lon'][0]) * 60.0 * cl / 6.0
check("first 6 h move toward the observed motion", obs[0] < u6 < ub, f"{u6:.1f} kt between {obs[0]} and {ub:.1f}")
k120, k96 = on['fhr'].index(120), on['fhr'].index(96)
du_on = on['lon'][k120] - on['lon'][k96]
du_b = base['lon'][k120] - base['lon'][k96]
check("last 24 h move at the model's own speed", abs(du_on - du_b) < 0.02, f"{du_on:.3f} vs {du_b:.3f} deg")

print("-- motion_from_fixes: the b-deck a caller already holds -> init['motion_kt'] --")
from datetime import datetime, timedelta, timezone
t0 = datetime(2026, 9, 18, 0, tzinfo=timezone.utc)
T = [t0 + timedelta(hours=6 * k) for k in range(4)]
mv = fbyt.motion_from_fixes(T, [10, 10.5, 11, 11.5], [-40, -41, -42, -43])
check("12-h pair: ~9.8 kt W, 5 kt N", mv is not None and abs(mv[0] + 9.8) < 0.1 and abs(mv[1] - 5.0) < 1e-6, str(mv))
mv = fbyt.motion_from_fixes(T[-2:], [11, 11.5], [-42, -43])
check("falls back to a 6-h pair", mv is not None and abs(mv[1] - 5.0) < 1e-6)
mv = fbyt.motion_from_fixes(T[-3:], [15, 15, 15], [179.0, -179.5, -178.0])
check("dateline crossing is eastward, not 30x too fast", mv is not None and 14.0 < mv[0] < 15.0, str(mv))
check("one fix -> None", fbyt.motion_from_fixes(T[:1], [10], [-40]) is None)
check("a relocation jump -> None", fbyt.motion_from_fixes(T[-3:], [10, 10, 19], [-40, -40, -40]) is None)
check("a 30-h gap -> None", fbyt.motion_from_fixes([t0, t0 + timedelta(hours=30)], [10, 12], [-40, -44]) is None)
check("garbage -> None, never raises", fbyt.motion_from_fixes(None, None, None) is None)
mv = fbyt.motion_from_fixes(np.array(['2026-09-18T00', '2026-09-18T12'], dtype='datetime64[h]'), [10, 11], [-40, -42])
check("numpy datetime64 fixes work too", mv is not None and abs(mv[1] - 5.0) < 1e-6)

print("-- replay reads the GFS cycle the collector logged --")
import fbyt_replay as fr
import fbyt_verify as fv

with tempfile.TemporaryDirectory() as tmp:
    log = os.path.join(tmp, 'fbyt_verify.log')
    with open(log, 'w') as fh:
        fh.write("  [EP992026] FBYT    -> running model (init 2026080112 15.0,-110.0 40kt)…\n"
                 "[DEBUG] HAFS-moisture: something in between\n"
                 "[DEBUG] FBYT: emitted 42 ATCF lines (cycle 2026-08-01 06:00:00+00:00, 70.4s).\n"
                 "  [EP992026] FBYT    -> running model (init 2026080118 15.2,-111.0 40kt)…\n"
                 "[DEBUG] FBYT: emitted 42 ATCF lines (cycle 2026-08-01 18:00:00+00:00, 61.0s).\n"
                 "  [EP992026] FBYT    -> running model (init 2026080200 15.4,-112.0 45kt)…\n"
                 "  [EP992026] FBYT    -> model produced no output (GFS fetch failed?)\n")
    os.makedirs(os.path.join(tmp, 'fbyt', 'EP992026'))
    rows = []
    for dtg in ('2026080112', '2026080118', '2026080200', '2026080206'):
        rows.append(f"EP, 99, {dtg}, 03, FBYT,   0, 150N, 1100W,  40, 1002, XX")
    with open(os.path.join(tmp, 'fbyt', 'EP992026', 'fbyt.dat'), 'w') as fh:
        fh.write("\n".join(rows) + "\n")
    saved_dir, saved_env = fv.VERIFY_DIR, os.environ.get('FBYT_VERIFY_LOG')
    fv.VERIFY_DIR, fr._LOG_CYCLES = tmp, None
    os.environ['FBYT_VERIFY_LOG'] = log
    try:
        cyc = fr._live_env_cycles('EP992026')
    finally:
        fv.VERIFY_DIR, fr._LOG_CYCLES = saved_dir, None
        if saved_env is None:
            os.environ.pop('FBYT_VERIFY_LOG', None)
        else:
            os.environ['FBYT_VERIFY_LOG'] = saved_env
    check("a logged 6-h lag is honored", cyc.get('2026080112') == ('2026080106', 'log'), str(cyc.get('2026080112')))
    check("a logged same-cycle run stays same-cycle", cyc.get('2026080118') == ('2026080118', 'log'))
    check("a failed run's init does not steal the next cycle line",
          cyc.get('2026080200') == ('2026080118', 'cron'), str(cyc.get('2026080200')))
    check("an unlogged cron row assumes init - 6 h", cyc.get('2026080206') == ('2026080200', 'cron'))

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
