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
      (fbyt.INTENSITY_CAL_A0, fbyt.INTENSITY_CAL_A1) == fbyt.INTENSITY_CAL_HISTORY[-1][1:])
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

print("-- calibrate un-does the calibration each banked row was emitted under --")
saved = fbyt.INTENSITY_CAL_HISTORY
fbyt.INTENSITY_CAL_HISTORY = (('2026091812', 0.35, 0.505), ('2027060100', 0.50, 0.40))
try:
    check("before the first entry: raw", fv._cal_gain_at('2026091806', 48) == 1.0)
    check("first entry in force", abs(fv._cal_gain_at('2026091812', 48) - (0.35 + 0.505 * 0.4)) < 1e-9)
    check("still the first entry a cycle before the second",
          abs(fv._cal_gain_at('2027053118', 48) - (0.35 + 0.505 * 0.4)) < 1e-9)
    check("second entry in force", abs(fv._cal_gain_at('2027060100', 48) - (0.50 + 0.40 * 0.4)) < 1e-9)
finally:
    fbyt.INTENSITY_CAL_HISTORY = saved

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
