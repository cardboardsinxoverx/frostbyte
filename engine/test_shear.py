"""Validate the vectorized bulk-shear engine in weather_maps.py
(compute_bulk_shear / compute_effective_layer / compute_effective_shear)
against MetPy on synthetic-but-realistic profiles. No network, no plotting.
Run: ./.venv-1/bin/python3 test_shear.py"""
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

# --- Grab just the engine code from weather_maps.py -----------------------
src = open(_fb_sources.source("weather_maps")).read()
ns = {'np': np, 'logging': logging}
for c in ['G', 'EARTH_RADIUS', 'MS_TO_KT']:
    m = re.search(rf'^{c}\s*=.*$', src, re.M)
    exec(m.group(0), ns)
exec(re.search(r'^_RD, _CP_D, _EPS_W = .*$', src, re.M).group(0), ns)
for f in ['_svp_pa', '_mix_ratio', '_dewpoint_K', '_dewpoint_from_r_K',
          '_tlcl_K', '_theta_e_K', '_theta_e_sat_K', '_pseudo_T',
          '_parcel_areas', '_lift_parcel', '_ascent_profile',
          '_eff_layer_scan', '_sorted_stack', '_interp_uv_at_z',
          'compute_bulk_shear',
          'compute_effective_layer', 'compute_effective_shear']:
    m = re.search(rf'^def {f}\(.*?(?=^def |^# -|^# =|\Z)', src, re.M | re.S)
    exec(m.group(0), ns)
compute_bulk_shear = ns['compute_bulk_shear']
compute_effective_layer = ns['compute_effective_layer']
compute_effective_shear = ns['compute_effective_shear']

fails = 0
def check(name, ok, detail=''):
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {name:58s} {detail}")
    if not ok:
        fails += 1

# --- Build test profiles on standard isobaric levels ----------------------
plev = np.array([1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 725,
                 700, 650, 600, 550, 500, 450, 400, 350, 300, 250, 200, 150,
                 100], dtype='float64') * 100.0     # Pa

def make_profile(t_sfc_c, td_sfc_c, lapse_c_km=6.8):
    """Analytic sounding matching test_cape.py's construction."""
    z = 44330.0 * (1.0 - (plev / 101325.0) ** 0.1903)      # std-atm heights
    t = (t_sfc_c + 273.15) - lapse_c_km / 1000.0 * (z - z[0])
    t = np.maximum(t, 200.0)
    e_sfc = ns['_svp_pa'](np.array([td_sfc_c + 273.15]))[0]
    rh = np.full_like(t, 45.0)
    for i in range(len(plev)):
        w = np.exp(-max(z[i] - z[0], 0.0) / 2500.0)
        rh[i] = np.clip(100.0 * (e_sfc * w + 100.0)
                        / ns['_svp_pa'](np.array([t[i]]))[0], 5.0, 100.0)
    return t, rh, z

def make_hodograph(z, u_sfc, v_sfc, du_km, dv_km, cap_km=12.0):
    """Linear shear up to cap_km, constant above (m/s)."""
    zk = np.minimum((z - z[0]) / 1000.0, cap_km)
    return u_sfc + du_km * zk, v_sfc + dv_km * zk

# name, T, Td, lapse, (u0, v0, du/km, dv/km)
cases = [
    ("juicy Plains supercell", 33.0, 23.0, 7.6, (2.0,  8.0, 3.5, 1.0)),
    ("modest summer SE",       30.0, 21.0, 6.6, (1.0,  3.0, 1.5, 0.5)),
    ("marginal cool sector",   22.0, 14.0, 6.2, (-3.0, 6.0, 4.0, -1.0)),
    ("inverted-V desert",      38.0,  2.0, 9.0, (0.0,  5.0, 2.0, 2.0)),
]

ny, nx = 1, len(cases)
nlev = len(plev)
T3 = np.zeros((nlev, ny, nx)); RH3 = np.zeros_like(T3); Z3 = np.zeros_like(T3)
U3 = np.zeros_like(T3); V3 = np.zeros_like(T3)
PS = np.full((ny, nx), 100000.0)
for j, (_nm, t_c, td_c, lr, wind) in enumerate(cases):
    t, rh, z = make_profile(t_c, td_c, lr)
    u, v = make_hodograph(z, *wind)
    T3[:, 0, j] = t; RH3[:, 0, j] = rh; Z3[:, 0, j] = z
    U3[:, 0, j] = u; V3[:, 0, j] = v

# --- Fixed-layer bulk shear vs MetPy ---------------------------------------
depths = [1000.0, 3000.0, 6000.0, 8000.0]
shear = compute_bulk_shear(plev, U3, V3, Z3, PS, depths)
for j, (nm, *_x) in enumerate(cases):
    p_q = plev * units.Pa
    u_q = U3[:, 0, j] * units('m/s')
    v_q = V3[:, 0, j] * units('m/s')
    h_q = Z3[:, 0, j] * units.m
    for d in depths:
        ru, rv = mpcalc.bulk_shear(p_q, u_q, v_q, height=h_q,
                                   depth=d * units.m)
        gu, gv = shear[d][0][0, j], shear[d][1][0, j]
        err = np.hypot(gu - ru.m, gv - rv.m)
        # MetPy interpolates the layer top linearly in log-p, we do it in z;
        # on 25-50 hPa spacing that difference stays well under 0.5 m/s.
        check(f"shear {int(d/1000)}km  {nm}", err <= 0.5,
              f"got ({gu:5.1f},{gv:5.1f})  metpy ({ru.m:5.1f},{rv.m:5.1f}) m/s")

# --- Below-ground masking: high-terrain column -----------------------------
PS_hi = np.full((ny, nx), 80000.0)          # surface at 800 hPa
Z_hi = Z3.copy()
shear_hi = compute_bulk_shear(plev, U3, V3, Z_hi, PS_hi, [6000.0])
for j, (nm, *_x) in enumerate(cases):
    k0 = int(np.argmax(plev <= 80000.0 + 100.0))    # lowest above-ground level
    z0 = Z3[k0, 0, j]
    ut = np.interp(z0 + 6000.0, Z3[:, 0, j], U3[:, 0, j])
    vt = np.interp(z0 + 6000.0, Z3[:, 0, j], V3[:, 0, j])
    gu, gv = shear_hi[6000.0][0][0, j], shear_hi[6000.0][1][0, j]
    err = np.hypot(gu - (ut - U3[k0, 0, j]), gv - (vt - V3[k0, 0, j]))
    check(f"terrain 800hPa 6km  {nm}", err <= 1e-6,
          f"got ({gu:5.1f},{gv:5.1f})  ref ({ut - U3[k0, 0, j]:5.1f},"
          f"{vt - V3[k0, 0, j]:5.1f}) m/s")

# --- Effective inflow layer vs a per-level MetPy scan ----------------------
eff = compute_effective_layer(plev, T3, RH3, Z3, PS)
for j, (nm, *_x) in enumerate(cases):
    p_q = plev * units.Pa
    T_q = T3[:, 0, j] * units.K
    Td_q = ns['_dewpoint_K'](T3[:, 0, j], RH3[:, 0, j]) * units.K
    base_k = top_k = -1
    ended = False
    for k in range(len(plev)):
        if plev[k] < 100000.0 - 30000.0:
            break
        try:
            prof = mpcalc.parcel_profile(p_q[k:], T_q[k], Td_q[k])
            cape, cin = mpcalc.cape_cin(p_q[k:], T_q[k:], Td_q[k:], prof)
            ok = (cape.m >= 100.0) and (cin.m >= -250.0)
        except Exception:
            ok = False
        if ok and base_k < 0:
            base_k, top_k = k, k
        elif ok and base_k >= 0 and not ended and top_k == k - 1:
            top_k = k
        elif base_k >= 0 and not ok:
            ended = True
    got_base = eff['eff_base_z'][0, j]
    got_top = eff['eff_top_z'][0, j]
    if base_k < 0:
        check(f"eff layer (none)  {nm}", not np.isfinite(got_base),
              f"got base {got_base}")
    else:
        # allow one level of slack: engine CAPE/CIN vs MetPy differ by the
        # virtual-T correction, so a borderline level can flip membership
        lev_ok = abs(got_base - Z3[base_k, 0, j]) <= 260.0
        check(f"eff base  {nm}", np.isfinite(got_base) and lev_ok,
              f"got {got_base:6.0f} m  metpy {Z3[base_k, 0, j]:6.0f} m")
        lev_ok = abs(got_top - Z3[top_k, 0, j]) <= 700.0
        check(f"eff top   {nm}", np.isfinite(got_top) and lev_ok,
              f"got {got_top:6.0f} m  metpy {Z3[top_k, 0, j]:6.0f} m")

# --- Effective shear: endpoints must match a direct interpolation ----------
du, dv, eff2 = compute_effective_shear(plev, T3, RH3, Z3, PS, U3, V3)
for j, (nm, *_x) in enumerate(cases):
    zb = eff2['eff_base_z'][0, j]
    ze = eff2['mu_el_z'][0, j]
    if not (np.isfinite(zb) and np.isfinite(ze) and ze > zb + 500.0):
        check(f"eff shear (masked)  {nm}",
              not np.isfinite(du[0, j]), f"du {du[0, j]}")
        continue
    zt = zb + 0.5 * (ze - zb)
    ru = np.interp(zt, Z3[:, 0, j], U3[:, 0, j]) - np.interp(zb, Z3[:, 0, j], U3[:, 0, j])
    rv = np.interp(zt, Z3[:, 0, j], V3[:, 0, j]) - np.interp(zb, Z3[:, 0, j], V3[:, 0, j])
    err = np.hypot(du[0, j] - ru, dv[0, j] - rv)
    check(f"eff shear  {nm}", err <= 1e-6,
          f"got ({du[0, j]:5.1f},{dv[0, j]:5.1f})  ref ({ru:5.1f},{rv:5.1f}) m/s")

# sanity: the supercell case must actually have an effective layer
check("supercell has eff layer", np.isfinite(eff['eff_base_z'][0, 0]),
      f"base {eff['eff_base_z'][0, 0]}")

print()
print("ALL PASS" if fails == 0 else f"{fails} FAILURES")
raise SystemExit(1 if fails else 0)
