"""Regression tests for the verified intensity calibration (fbyt.INTENSITY_CAL).

Until 2026-09-18 FBYT's forecast intensity CHANGE was about twice the size of what
verified -- worse than forecasting no change at all through 48 h -- which is why it sat
outside an envelope every other aid agreed on. The fix shrinks the emitted change by a
lead-dependent gain fitted on the 56-storm bank. What these tests pin is the contract
around that gain, not its value:

  * the TRACK must not move (the ODE and steering still integrate raw V),
  * the raw trace must survive in rec['vmax_raw'] so the bank can always be refit,
  * `fbyt_verify.py calibrate` must recover the raw change from rows banked under ANY
    entry of INTENSITY_CAL_HISTORY, or the first refit after a change of constants would
    quietly fit a calibrated model as if it were raw.

No network, no plotting.  Run: ./.venv-1/bin/python3 test_fbyt_intensity_cal.py"""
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
import numpy as np

import fbyt
import fbyt_verify as fv
from fbyt import Environment, run_model, STEER_LEVELS

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


def _env(sst_c=29.5, shear_kt=4.0):
    """A uniform warm, moist, lightly-sheared ocean: the invest-balloon setup."""
    lat = np.arange(0.0, 40.25, 1.0)
    lon = np.arange(-100.0, -39.75, 1.0)
    times = np.arange(0.0, 121.0, 12.0)
    shape = (len(times), len(lat), len(lon))
    ms = shear_kt / 1.94384
    u = {l: np.full(shape, -3.0 + (ms if l <= 250 else 0.0)) for l in STEER_LEVELS}
    v = {l: np.full(shape, 1.0) for l in STEER_LEVELS}
    return Environment(times, lat, lon, u, v, np.full(shape, 70.0),
                       np.full(shape[1:], sst_c), np.zeros(shape[1:], bool))


print("-- the gain --")
check("gain is the live A0 at t=0", abs(fbyt.intensity_cal_gain(0.0) - fbyt.INTENSITY_CAL_A0) < 1e-12)
check("gain grows with lead", fbyt.intensity_cal_gain(120.0) > fbyt.intensity_cal_gain(24.0))
check("gain never amplifies the model", fbyt.intensity_cal_gain(10_000.0) == 1.0)
check("gain never flips the sign of a change", fbyt.intensity_cal_gain(0.0, a0=-5.0, a1=0.0) == 0.0)
check("live constants are the newest history entry",
      (fbyt.INTENSITY_CAL_A0, fbyt.INTENSITY_CAL_A1) == fbyt.INTENSITY_CAL_HISTORY[-1][1:3])
check("history is in time order",
      [h[0] for h in fbyt.INTENSITY_CAL_HISTORY] == sorted(h[0] for h in fbyt.INTENSITY_CAL_HISTORY))

print("-- run_model: intensity shrinks, track does not move --")
env = _env()
init = {'lat': 14.0, 'lon': -60.0, 'vmax': 20.0}
cal = run_model(env, init, verbose=False, mpi_coeffs=fbyt.mpi_coeffs_for_basin('AL982026'))
fbyt.INTENSITY_CAL = False
try:
    raw = run_model(env, init, verbose=False, mpi_coeffs=fbyt.mpi_coeffs_for_basin('AL982026'))
finally:
    fbyt.INTENSITY_CAL = True
check("the raw invest balloons (the setup is a real test)", raw['vmax'][-1] >= 45,
      f"raw f120 = {raw['vmax'][-1]} kt from 20")
check("track is byte-identical", cal['lat'] == raw['lat'] and cal['lon'] == raw['lon'])
check("raw trace rides along", cal['vmax_raw'] == raw['vmax'])
check("switching the calibration off emits the raw trace", raw['vmax'] == raw['vmax_raw'])
check("tau 0 is untouched", cal['vmax'][0] == 20 and cal['mslp'][0] == raw['mslp'][0])
k48 = cal['fhr'].index(48)
want = 20 + fbyt.intensity_cal_gain(48.0) * (raw['vmax'][k48] - 20)
check("f048 is V0 + gain * raw change", abs(cal['vmax'][k48] - want) <= 1.0,
      f"{cal['vmax'][k48]} vs {want:.1f} (raw {raw['vmax'][k48]})")
check("calibrated never leaves [V0, raw]",
      all(min(20, r) <= c <= max(20, r) for c, r in zip(cal['vmax'], raw['vmax'])))
check("MSLP follows the emitted wind, not the raw one",   # +-1: it is taken before rounding V
      abs(cal['mslp'][k48] - fbyt._ah_mslp(cal['vmax'][k48])) <= 1.0
      and cal['mslp'][k48] > raw['mslp'][k48],
      f"{cal['mslp'][k48]} hPa at {cal['vmax'][k48]} kt; raw {raw['mslp'][k48]} at {raw['vmax'][k48]}")

print("-- a decaying storm: shrinks toward V0 from below, floored --")
cold = _env(sst_c=22.0, shear_kt=45.0)
dcal = run_model(cold, {'lat': 25.0, 'lon': -60.0, 'vmax': 90.0}, verbose=False)
check("raw decays", dcal['vmax_raw'][-1] < 40, f"raw f120 = {dcal['vmax_raw'][-1]}")
check("calibrated decays more slowly",
      all(c >= r for c, r in zip(dcal['vmax'], dcal['vmax_raw'])) and dcal['vmax'][-1] < 90)
check("floor holds", min(dcal['vmax']) >= fbyt.V_FLOOR_KT)

print("-- the weak-system factor: NHC basins, weak inits, and nobody else --")
WK = {'v_lo': 30.0, 'v_hi': 40.0, 'k': {'AL': 0.31, 'EP': 0.31, 'CP': 0.31}}
f = lambda v, b: fbyt.intensity_cal_weak_factor(v, b, weak=WK)
check("full strength at and below v_lo", f(20, 'AL') == f(30, 'AL') and abs(f(20, 'AL') - 0.31) < 1e-12)
check("half way up the ramp", abs(f(35, 'EP') - 0.655) < 1e-9)
check("gone at v_hi and above", f(40, 'CP') == 1.0 and f(95, 'AL') == 1.0)
check("monotonic across the ramp: a 30- and a 35-kt analysis are neighbours, not two models",
      f(30, 'AL') < f(32.5, 'AL') < f(35, 'AL') < f(37.5, 'AL') < f(40, 'AL'))
check("the WPac is left alone", f(20, 'WP') == 1.0 and f(20, 'IO') == 1.0 and f(20, 'SH') == 1.0)
check("unknown / missing basin or intensity -> no factor",
      f(20, None) == 1.0 and f(20, '') == 1.0 and f(None, 'AL') == 1.0)
check("a full storm id works as the basin", abs(f(25, 'al982026') - 0.31) < 1e-12)
check("weak=None switches it off", fbyt.intensity_cal_weak_factor(20, 'AL', weak=None) == 1.0)
check("the live table is the newest history entry's",
      fbyt.INTENSITY_CAL_WEAK == (fbyt.INTENSITY_CAL_HISTORY[-1][3] if len(fbyt.INTENSITY_CAL_HISTORY[-1]) > 3 else None))
check("gain without v0/basin is the plain line (old callers unchanged)",
      fbyt.intensity_cal_gain(48.0) == fbyt.intensity_cal_gain(48.0, v0_kt=90, basin='AL'))

print("-- run_model: the basin reaches the output, and only the output --")
winit = {'lat': 14.0, 'lon': -60.0, 'vmax': 25.0}
saved_w = fbyt.INTENSITY_CAL_WEAK
fbyt.INTENSITY_CAL_WEAK = WK
try:
    r_al = run_model(env, winit, verbose=False, basin='AL')
    r_wp = run_model(env, winit, verbose=False, basin='WP')
    r_no = run_model(env, winit, verbose=False)
    r_ts = run_model(env, dict(winit, vmax=45.0), verbose=False, basin='AL')
    r_ts0 = run_model(env, dict(winit, vmax=45.0), verbose=False)
finally:
    fbyt.INTENSITY_CAL_WEAK = saved_w
k72 = r_al['fhr'].index(72)
check("same raw integration, same track, whatever the basin",
      r_al['vmax_raw'] == r_wp['vmax_raw'] == r_no['vmax_raw'] and r_al['lat'] == r_wp['lat'] == r_no['lat'])
check("WPac and no-basin output are identical", r_wp['vmax'] == r_no['vmax'])
want = 25 + fbyt.intensity_cal_gain(72.0) * 0.31 * (r_al['vmax_raw'][k72] - 25)
check("a 25-kt Atlantic init keeps 0.31 of the WPac one's change", abs(r_al['vmax'][k72] - want) <= 1.0,
      f"AL {r_al['vmax'][k72]} vs WP {r_wp['vmax'][k72]} kt at f072 (raw {r_al['vmax_raw'][k72]})")
check("...and is lower at every lead past 0", all(a <= w for a, w in zip(r_al['vmax'][1:], r_wp['vmax'][1:]))
      and r_al['vmax'][k72] < r_wp['vmax'][k72])
check("a 45-kt Atlantic init is untouched", r_ts['vmax'] == r_ts0['vmax'])

print("-- calibrate un-does the calibration each banked row was emitted under --")
saved = fbyt.INTENSITY_CAL_HISTORY
fbyt.INTENSITY_CAL_HISTORY = (('2026091812', 0.35, 0.505), ('2027060100', 0.50, 0.40))
try:
    check("before the first entry: raw", fv._cal_gain_at('2026091806', 48) == 1.0)
    check("first entry in force", abs(fv._cal_gain_at('2026091812', 48) - (0.35 + 0.505 * 0.4)) < 1e-9)
    check("still the first entry a cycle before the second",
          abs(fv._cal_gain_at('2027053118', 48) - (0.35 + 0.505 * 0.4)) < 1e-9)
    check("second entry in force", abs(fv._cal_gain_at('2027060100', 48) - (0.50 + 0.40 * 0.4)) < 1e-9)
    fbyt.INTENSITY_CAL_HISTORY = (('2026091812', 0.35, 0.505), ('2026091818', 0.35, 0.505, WK))
    g = 0.35 + 0.505 * 0.4
    check("an entry without a weak table un-does no weak factor",
          abs(fv._cal_gain_at('2026091812', 48, 25, 'AL') - g) < 1e-9)
    check("an entry with one un-does it for a weak NHC init",
          abs(fv._cal_gain_at('2026091818', 48, 25, 'AL') - g * 0.31) < 1e-9)
    check("...but not for the WPac, a strong init, or a row with no v0",
          abs(fv._cal_gain_at('2026091818', 48, 25, 'WP') - g) < 1e-9
          and abs(fv._cal_gain_at('2026091818', 48, 60, 'AL') - g) < 1e-9
          and abs(fv._cal_gain_at('2026091818', 48) - g) < 1e-9)
finally:
    fbyt.INTENSITY_CAL_HISTORY = saved

print("-- the refit prefers the banked raw twin (FBYR) to un-doing a rounded FBYT row --")
# The storm is AL89: ATCF keeps 80-89 for tests, so no live system can ever be
# it. This was AL99 until NHC opened a real AL99 (17 Sep 2026): _cal_cases
# also reads the archive snapshots for the id, which are NOT under VERIFY_DIR,
# so the real invest's forecasts joined the fake best track -- three cases
# where the check expects one, on any machine with a data bank and never in CI.
import os
import tempfile
with tempfile.TemporaryDirectory() as tmp:
    os.makedirs(os.path.join(tmp, 'bdeck', 'AL892026')); os.makedirs(os.path.join(tmp, 'fbyt', 'AL892026'))
    def _b(dtg, v): return f"AL, 89, {dtg},   , BEST,   0, 140N,  600W, {v:4d}, 1005, TD,"
    with open(os.path.join(tmp, 'bdeck', 'AL892026', 'bal892026.latest.dat'), 'w') as fh:
        fh.write("\n".join([_b('2026092000', 25), _b('2026092200', 30)]) + "\n")
    def _f(tech, tau, v): return f"AL, 89, 2026092000, 03, {tech:>4s}, {tau:3d}, 140N,  600W, {v:3d}, 1005, XX"
    with open(os.path.join(tmp, 'fbyt', 'AL892026', 'fbyt.dat'), 'w') as fh:
        fh.write("\n".join([_f('FBYT', 0, 25), _f('FBYT', 48, 30),        # +5 after 0.552 * 0.31 -> raw ~ +29
                            _f('FBYR', 0, 25), _f('FBYR', 48, 57)]) + "\n")   # the raw itself: +32
    saved_dir = fv.VERIFY_DIR
    fv.VERIFY_DIR = tmp
    try:
        with_raw = fv._cal_cases('FBYT', ['AL892026'])
        os.remove(os.path.join(tmp, 'fbyt', 'AL892026', 'fbyt.dat'))
        with open(os.path.join(tmp, 'fbyt', 'AL892026', 'fbyt.dat'), 'w') as fh:
            fh.write("\n".join([_f('FBYT', 0, 25), _f('FBYT', 48, 30)]) + "\n")
        without = fv._cal_cases('FBYT', ['AL892026'])
    finally:
        fv.VERIFY_DIR = saved_dir
check("with FBYR banked, the raw change is exactly FBYR's", len(with_raw) == 1 and with_raw[0][3] == 32.0,
      str(with_raw[0][3]) if with_raw else "no case")
g48 = fbyt.intensity_cal_gain(48.0, v0_kt=25, basin='AL')
check("without it, the FBYT row is un-calibrated (weak factor included)",
      len(without) == 1 and abs(without[0][3] - 5.0 / g48) < 1e-6, f"{without[0][3]:.1f} kt" if without else "no case")

print("-- the fit recovers a known gain --")
rng = np.random.default_rng(7)
tau = rng.choice(fv.CAL_TAUS, 4000).astype(float)
d = rng.normal(0.0, 25.0, 4000)
y = (0.30 + 0.60 * tau / 120.0) * d + rng.normal(0.0, 6.0, 4000)
a0, a1 = fv._cal_fit(d, tau, y)
check("two-number fit recovers a0, a1", abs(a0 - 0.30) < 0.03 and abs(a1 - 0.60) < 0.05,
      f"{a0:.3f}, {a1:.3f}")

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
