"""Regression tests for the FBYT longitude-frame guard (fbyt.Environment._sp).

The 2026-07 ELIDA (EP052026) bug: EPac/ATL b-deck fixes parse to NEGATIVE deg-E,
but every GRIB axis FBYT samples (GFS/GEFS grib filter) is 0-360. Un-normalized,
searchsorted clipped each western-hemisphere query to grid column 0 -- the box's
west edge, 27.5 deg from the storm -- so FBYT, FBY2 and all 31 FBYT-ens members
rode the trade easterlies at ~149W due west toward Hawaii (holding ~50 kt over the
west edge's warm/low-shear water) while every real model recurved ELIDA north.
WPac never tripped it (positive lons) except the latent dateline-crosser case.

No network, no plotting.  Run: ./.venv-1/bin/python3 test_fbyt_lonframe.py"""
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

from fbyt import Environment, run_model, STEER_LEVELS

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


def make_env(lons, v_ms=None):
    """Environment on the ELIDA-style box; every level's u=0, v as given (or lon-valued
    fields for the sampler checks). SST 28C ocean everywhere, RH 70, no land."""
    lats = np.arange(-10.75, 44.51, 0.25)
    ny, nx = lats.size, lons.size
    lonval = np.broadcast_to(lons, (ny, nx)).astype(float)
    if v_ms is None:
        v2 = lonval
    else:
        v2 = np.asarray(v_ms, float)
    v3 = np.stack([v2, v2])
    z3 = np.zeros_like(v3)
    u = {l: z3 for l in STEER_LEVELS}
    v = {l: v3 for l in STEER_LEVELS}
    rh = np.full_like(v3, 70.0)
    sst = np.full((ny, nx), 28.0)
    land = np.zeros((ny, nx), bool)
    env = Environment([0.0, 120.0], lats, lons, u, v, rh, sst, land)
    return env, lonval


print("-- sampler frame equivalence (EPac 0-360 axis, negative-lon queries) --")
lons_ep = np.arange(210.9, 265.91, 0.25)
env, lonval = make_env(lons_ep)

q_neg = env._sp(lonval, 16.8, -121.6)            # ELIDA's fix, b-deck frame
q_pos = env._sp(lonval, 16.8, 238.4)             # same point, axis frame
check("query at -121.6 samples 238.4E, not the west edge",
      abs(q_neg - 238.4) < 1e-6, f"got {q_neg:.2f} (west edge would be {lons_ep[0]:.2f})")
check("negative-lon and 0-360 queries agree", abs(q_neg - q_pos) < 1e-9)

ann = env.annulus_mean(np.stack([lonval, lonval]), 0.0, 16.8, -121.6, 180.0, 420.0)
check("steering annulus centers on the storm (ring mean ~ center lon)",
      abs(ann - 238.4) < 0.05, f"ring mean {ann:.2f}; west-edge clamp gave {lons_ep[0]:.2f}")

print("-- dateline crosser (WPac 0-360 axis, W-hemisphere query) --")
lons_dl = np.arange(157.5, 212.51, 0.25)
env_dl, lonval_dl = make_env(lons_dl)
q_dl = env_dl._sp(lonval_dl, 20.0, -175.0)       # "1750W" b-deck fix
check("query at -175.0 samples 185.0E", abs(q_dl - 185.0) < 1e-6, f"got {q_dl:.2f}")

print("-- eastern hemisphere untouched (WPac classic) --")
lons_wp = np.arange(102.5, 157.51, 0.25)
env_wp, lonval_wp = make_env(lons_wp)
q_wp = env_wp._sp(lonval_wp, 18.0, 135.0)
check("query at 135.0 samples 135.0 exactly", abs(q_wp - 135.0) < 1e-9, f"got {q_wp:.2f}")

print("-- end-to-end: negative-lon init must feel the storm-side flow --")
# Southerly 8 m/s ONLY in the box's eastern half (lon >= 225); calm in the west half.
# Pre-fix, a -121.6 init sampled the calm west edge and only beta-drifted (~+6 deg lat
# in 120 h). Post-fix it feels the southerlies at the storm and drives far north.
lats = np.arange(-10.75, 44.51, 0.25)
v_field = np.where(np.broadcast_to(lons_ep, (lats.size, lons_ep.size)) >= 225.0, 8.0, 0.0)
env_rc, _ = make_env(lons_ep, v_ms=v_field)
init = {'lat': 16.8, 'lon': -121.6, 'vmax': 55.0}
rec = run_model(env_rc, init, verbose=False)
check("120-h track recurves north (lat gain from storm-side flow)",
      rec['lat'][-1] > 30.0, f"final {rec['lat'][-1]:.1f}N (west-edge clamp gave ~23N)")

rec_pos = run_model(env_rc, {'lat': 16.8, 'lon': 238.4, 'vmax': 55.0}, verbose=False)
lon_diff = max(abs((a % 360.0) - (b % 360.0))
               for a, b in zip(rec['lon'], rec_pos['lon']))
lat_diff = max(abs(a - b) for a, b in zip(rec['lat'], rec_pos['lat']))
check("full track identical whichever frame the init uses",
      lon_diff < 1e-6 and lat_diff < 1e-6, f"max dlat {lat_diff:.2e}, dlon {lon_diff:.2e}")

print(f"\n{'ALL PASS' if FAIL == 0 else f'{FAIL} FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
