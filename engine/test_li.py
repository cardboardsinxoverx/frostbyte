"""Validate compute_mu_li in weather_maps.py against MetPy's
most_unstable_parcel + lifted_index on synthetic-but-realistic profiles.
No network, no plotting. Run: ./.venv-1/bin/python3 test_li.py"""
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
import re
import logging
import numpy as np
from scipy.ndimage import gaussian_filter  # noqa: F401 (grab dependency)

logging.disable(logging.CRITICAL)

import metpy.calc as mpcalc
from metpy.units import units

# --- Grab just the thermo code from weather_maps.py -----------------------
src = open(_fb_sources.source("weather_maps")).read()
ns = {'np': np, 'logging': logging}
for c in ['G', 'EARTH_RADIUS']:
    m = re.search(rf'^{c}\s*=.*$', src, re.M)
    exec(m.group(0), ns)
exec(re.search(r'^_RD, _CP_D, _EPS_W = .*$', src, re.M).group(0), ns)
for f in ['_svp_pa', '_mix_ratio', '_dewpoint_K', '_dewpoint_from_r_K',
          '_tlcl_K', '_theta_e_K', '_theta_e_sat_K', '_pseudo_T',
          'compute_mu_li']:
    m = re.search(rf'^def {f}\(.*?(?=^def |^# -|^# =|\Z)', src, re.M | re.S)
    exec(m.group(0), ns)
compute_mu_li = ns['compute_mu_li']

fails = 0
def check(name, ok, detail=''):
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {name:58s} {detail}")
    if not ok:
        fails += 1

# --- Same test profiles as test_cape.py -----------------------------------
plev = np.array([1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 725,
                 700, 650, 600, 550, 500, 450, 400, 350, 300, 250, 200, 150,
                 100], dtype='float64') * 100.0     # Pa

def make_profile(t_sfc_c, td_sfc_c, lapse_c_km=6.8):
    z = 44330.0 * (1.0 - (plev / 101325.0) ** 0.1903)
    t = (t_sfc_c + 273.15) - lapse_c_km / 1000.0 * (z - z[0])
    t = np.maximum(t, 200.0)
    e_sfc = ns['_svp_pa'](np.array([td_sfc_c + 273.15]))[0]
    rh = np.full_like(t, 45.0)
    for i in range(len(plev)):
        w = np.exp(-max(z[i] - z[0], 0.0) / 2500.0)
        rh[i] = np.clip(100.0 * (e_sfc * w + 100.0)
                        / ns['_svp_pa'](np.array([t[i]]))[0], 5.0, 100.0)
    return t, rh

profiles = [
    ("juicy Plains supercell", 33.0, 23.0, 7.6),
    ("modest summer SE",       30.0, 21.0, 6.6),
    ("dry-line high plains",   35.0, 10.0, 8.6),
    ("marginal cool sector",   22.0, 14.0, 6.2),
    ("inverted-V desert",      38.0,  2.0, 9.0),
    ("tropical maritime",      29.0, 24.5, 6.0),
]

ny, nx = 1, len(profiles)
nlev = len(plev)
T3 = np.zeros((nlev, ny, nx)); RH3 = np.zeros_like(T3)
PS = np.full((ny, nx), 100000.0)
for j, (_nm, t_c, td_c, lr) in enumerate(profiles):
    t, rh = make_profile(t_c, td_c, lr)
    T3[:, 0, j] = t; RH3[:, 0, j] = rh

li = compute_mu_li(plev, T3, RH3, PS)

for j, (nm, *_x) in enumerate(profiles):
    p_q = plev * units.Pa
    T_q = T3[:, 0, j] * units.K
    Td_q = ns['_dewpoint_K'](T3[:, 0, j], RH3[:, 0, j]) * units.K
    _p, _t, _td, idx = mpcalc.most_unstable_parcel(p_q, T_q, Td_q,
                                                   depth=300 * units.hPa)
    prof = mpcalc.parcel_profile(p_q[idx:], _t, _td)
    ref = float(mpcalc.lifted_index(p_q[idx:], T_q[idx:], prof)[0]
                .m_as('delta_degC'))
    got = float(li[0, j])
    # Bolton theta-e inversion vs MetPy's ODE moist adiabat drift ~<1 K at
    # 500 hPa; borderline MU-level picks can add a little more.
    check(f"MU LI  {nm}", abs(got - ref) <= 1.5,
          f"got {got:6.1f}  metpy {ref:6.1f}")

# high-terrain guard: source forced near/above 500 hPa must yield NaN
PS_hi = np.full((ny, nx), 52000.0)
li_hi = compute_mu_li(plev, T3, RH3, PS_hi)
check("terrain >= ~520 hPa masked", bool(np.all(~np.isfinite(li_hi))))

print()
print("ALL PASS" if fails == 0 else f"{fails} FAILURES")
raise SystemExit(1 if fails else 0)
