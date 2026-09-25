"""Validate the vectorized parcel thermodynamics in weather_maps.py
(compute_parcel_fields) against MetPy on synthetic-but-realistic profiles.
No network, no plotting. Run: ./.venv-1/bin/python3 test_cape.py"""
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
          '_moist_lapse_dTdp', '_moist_step',
          '_parcel_areas', '_lift_parcel', '_ascent_profile', '_cape_below',
          'compute_parcel_fields']:
    m = re.search(rf'^def {f}\(.*?(?=^def |^# =|\Z)', src, re.M | re.S)
    exec(m.group(0), ns)
compute_parcel_fields = ns['compute_parcel_fields']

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

def make_profile(t_sfc_c, td_sfc_c, lapse_c_km=6.8, rh_mid=45.0, psfc=97000.0):
    """Analytic sounding: linear T lapse from a surface temperature, moisture
    tapering off with height. Returns (T, RH, Z) on plev + psfc."""
    z = 44330.0 * (1.0 - (plev / 101325.0) ** 0.1903)      # std-atm heights
    t = (t_sfc_c + 273.15) - lapse_c_km / 1000.0 * (z - z[0])
    t = np.maximum(t, 200.0)
    td_sfc = td_sfc_c + 273.15
    e_sfc = ns['_svp_pa'](np.array([td_sfc]))[0]
    rh = np.full_like(t, rh_mid)
    # moist boundary layer: RH from the surface dewpoint, decaying upward
    for i, p in enumerate(plev):
        w = np.exp(-max(z[i] - z[0], 0.0) / 2500.0)
        e_here = e_sfc * w + 100.0
        rh[i] = np.clip(100.0 * e_here / ns['_svp_pa'](np.array([t[i]]))[0],
                        5.0, 100.0)
    return t, rh, z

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
T3 = np.zeros((nlev, ny, nx)); RH3 = np.zeros_like(T3); Z3 = np.zeros_like(T3)
PS = np.full((ny, nx), 0.0)
for j, (_nm, t_c, td_c, lr) in enumerate(profiles):
    t, rh, z = make_profile(t_c, td_c, lr)
    T3[:, 0, j] = t; RH3[:, 0, j] = rh; Z3[:, 0, j] = z
    PS[0, j] = 100000.0

out = compute_parcel_fields(plev, T3, RH3, Z3, PS)

# --- MetPy references per profile -----------------------------------------
for j, (nm, *_x) in enumerate(profiles):
    p_q = plev * units.Pa
    T_q = T3[:, 0, j] * units.K
    Td_q = ns['_dewpoint_K'](T3[:, 0, j], RH3[:, 0, j]) * units.K

    # ML CAPE/CIN (100-hPa mixed layer). Tolerance note: our parcel code uses
    # the VIRTUAL-temperature correction (Doswell & Rasmussen 1994 — the SPC
    # convention); MetPy's cape_cin reference here does not, so ±18% / 120
    # J/kg absorbs a real, known physics difference, not sloppiness.
    ml_cape, ml_cin = mpcalc.mixed_layer_cape_cin(p_q, T_q, Td_q,
                                                  depth=100 * units.hPa)
    got_cape = float(out['mlcape'][0, j]); ref_cape = float(ml_cape.m)
    got_cin = float(out['mlcin'][0, j]); ref_cin = float(ml_cin.m)
    tol = max(0.18 * max(ref_cape, 1.0), 120.0)
    check(f"MLCAPE  {nm}", abs(got_cape - ref_cape) <= tol,
          f"got {got_cape:7.0f}  metpy {ref_cape:7.0f}")
    if ref_cape > 100:      # CIN comparison meaningless without a parcel path
        tolc = max(0.25 * abs(ref_cin), 40.0)
        check(f"MLCIN   {nm}", abs(got_cin - ref_cin) <= tolc,
              f"got {got_cin:7.0f}  metpy {ref_cin:7.0f}")

    # MU CAPE (validation of the ascent used for NCAPE)
    mu_cape, mu_cin = mpcalc.most_unstable_cape_cin(p_q, T_q, Td_q,
                                                    depth=300 * units.hPa)
    got_mu = float(out['mucape_calc'][0, j]); ref_mu = float(mu_cape.m)
    tol = max(0.18 * max(ref_mu, 1.0), 120.0)
    check(f"MUCAPE  {nm}", abs(got_mu - ref_mu) <= tol,
          f"got {got_mu:7.0f}  metpy {ref_mu:7.0f}")

    # MUCIN — same ascent, now surfaced for the NCAPE chart's CIN overlay.
    # Same virtual-T tolerance rationale as MLCIN above.
    if ref_mu > 100:
        got_mucin = float(out['mucin'][0, j]); ref_mucin = float(mu_cin.m)
        tolc = max(0.25 * abs(ref_mucin), 40.0)
        check(f"MUCIN   {nm}", abs(got_mucin - ref_mucin) <= tolc,
              f"got {got_mucin:7.0f}  metpy {ref_mucin:7.0f}")

    # NCAPE: CAPE / (EL - LFC) using MetPy's own pieces
    if ref_mu > 100:
        mu_p, mu_t, mu_td, _idx = mpcalc.most_unstable_parcel(p_q, T_q, Td_q,
                                                              depth=300 * units.hPa)
        prof = mpcalc.parcel_profile(p_q[_idx:], mu_t, mu_td)
        lfc_p, _ = mpcalc.lfc(p_q[_idx:], T_q[_idx:], Td_q[_idx:], prof)
        el_p, _ = mpcalc.el(p_q[_idx:], T_q[_idx:], Td_q[_idx:], prof)
        if np.isfinite(lfc_p.m) and np.isfinite(el_p.m):
            # lfc/el come back in the INPUT units (Pa here). np.interp needs
            # ascending x -> interpolate on log-p reversed (plev is descending).
            z_lfc = float(np.interp(np.log(float(lfc_p.m_as('Pa'))),
                                    np.log(plev[::-1]), Z3[::-1, 0, j]))
            z_el = float(np.interp(np.log(float(el_p.m_as('Pa'))),
                                   np.log(plev[::-1]), Z3[::-1, 0, j]))
            ref_n = ref_mu / max(z_lfc - z_el, 1.0) if z_lfc > z_el else \
                ref_mu / max(z_el - z_lfc, 1.0)
            got_n = float(out['ncape'][0, j])
            check(f"NCAPE   {nm}", abs(got_n - ref_n) <= max(0.30 * ref_n, 0.04),
                  f"got {got_n:6.3f}  ref {ref_n:6.3f}")

    # DCAPE
    ref_d = float(mpcalc.downdraft_cape(p_q, T_q, Td_q)[0].m)
    got_d = float(out['dcape'][0, j])
    check(f"DCAPE   {nm}", abs(got_d - ref_d) <= max(0.15 * max(ref_d, 1.0), 60.0),
          f"got {got_d:7.0f}  metpy {ref_d:7.0f}")

    # 0-3 km CAPE ("3CAPE"): must be a subset of the full ML positive area.
    got_3 = float(out['cape3'][0, j]); ml = float(out['mlcape'][0, j])
    check(f"3CAPE<=MLCAPE {nm}", -1e-6 <= got_3 <= ml + 1e-6,
          f"3cape {got_3:7.0f}  mlcape {ml:7.0f}")

# The compute_parcel_fields wiring must yield real, non-zero low-level CAPE on
# at least one profile (guards the out['cape3'] path against all-zeros/NaN).
# These idealized single-lapse-rate soundings have elevated LFCs, so their
# 0-3 km CAPE is modest (tops out ~40 J/kg); the truncation math itself is
# proven exact by the analytic _cape_below checks below.
check("3CAPE non-trivial somewhere", float(np.nanmax(out['cape3'])) > 20.0,
      f"max {float(np.nanmax(out['cape3'])):.0f} J/kg")

# --- Direct hand-check of the _cape_below truncation on analytic buoyancy ---
# Three columns of a piecewise-LINEAR buoyancy B(z) (so trapezoidal == exact),
# Tve fixed at 300 K and Tvp = Tve*(1 + B/G). LCL at the ground.
#   col 0: constant B = 0.08 m/s^2               (uniform buoyancy)
#   col 1: B rises -0.05 -> +0.10 by 2 km, then flat  (LFC ~667 m in a slab)
#   col 2: B = +0.10 to 1.5 km, down to -0.05 by 2.5 km (EL ~2167 m < 3 km)
Gv = ns['G']
zc = np.array([0, 250, 500, 750, 1000, 1500, 2000, 2500, 3000, 3500, 4000,
               5000], dtype='float64')
Z2 = np.repeat(zc[:, None], 3, axis=1)
Tve2 = np.full_like(Z2, 300.0)
Bc = np.zeros_like(Z2)
Bc[:, 0] = 0.08
Bc[:, 1] = -0.05 + (0.15 / 2000.0) * np.minimum(zc, 2000.0)
Bc[:, 2] = np.where(zc <= 1500, 0.10,
                    np.where(zc >= 2500, -0.05, 0.10 - (0.15 / 1000.0) * (zc - 1500)))
Tvp2 = Tve2 * (1.0 + Bc / Gv)
lcl2 = np.zeros(3)
cap_full = ns['_cape_below'](Z2, Tve2, Tvp2, lcl2, np.full(3, 1e9))
cap_pa = ns['_parcel_areas'](Z2, Tve2, Tvp2, lcl2)[0]
cap_3k = ns['_cape_below'](Z2, Tve2, Tvp2, lcl2, np.full(3, 3000.0))
analytic_full = np.array([0.08 * 5000, 366.6667, 183.3333])
analytic_3k = np.array([0.08 * 3000, 166.6667, 183.3333])
check("_cape_below(inf) == _parcel_areas CAPE", np.allclose(cap_full, cap_pa, atol=0.5),
      f"below {np.round(cap_full,1)}  areas {np.round(cap_pa,1)}")
check("_cape_below(inf) == analytic full", np.allclose(cap_full, analytic_full, atol=0.5),
      f"got {np.round(cap_full,1)}  ref {np.round(analytic_full,1)}")
check("_cape_below(3km) == analytic 3CAPE", np.allclose(cap_3k, analytic_3k, atol=0.5),
      f"got {np.round(cap_3k,1)}  ref {np.round(analytic_3k,1)}")

print()
print("ALL PASS" if fails == 0 else f"{fails} FAILURES")
raise SystemExit(1 if fails else 0)
