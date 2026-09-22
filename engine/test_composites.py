"""Validate the supercell/sig-tornado composite engine in weather_maps.py
(compute_composites + Bunkers/SRH helpers) against MetPy on synthetic
profiles. No network, no plotting. Run: ./.venv-1/bin/python3 test_composites.py"""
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
for c in ['G', 'EARTH_RADIUS']:
    m = re.search(rf'^{c}\s*=.*$', src, re.M)
    exec(m.group(0), ns)
exec(re.search(r'^_RD, _CP_D, _EPS_W = .*$', src, re.M).group(0), ns)
for f in ['_svp_pa', '_mix_ratio', '_dewpoint_K', '_dewpoint_from_r_K',
          '_tlcl_K', '_theta_e_K', '_theta_e_sat_K', '_pseudo_T',
          '_parcel_areas', '_lift_parcel', '_ascent_profile',
          '_eff_layer_scan', '_sorted_stack', '_interp_uv_at_z',
          '_layer_mean_wind', '_srh_layer', 'compute_composites']:
    m = re.search(rf'^def {f}\(.*?(?=^def |^# -|^# =|\Z)', src, re.M | re.S)
    exec(m.group(0), ns)
compute_composites = ns['compute_composites']

fails = 0
def check(name, ok, detail=''):
    global fails
    print(f"{'PASS' if ok else 'FAIL'}  {name:58s} {detail}")
    if not ok:
        fails += 1

# --- Profiles: same construction as test_shear.py -------------------------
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
    return t, rh, z

def make_hodo(z, u0, v0, du_km, dv_km, curve=0.0, cap_km=12.0):
    """Linear shear + optional low-level quarter-circle curvature (real
    SRH needs a curved hodograph)."""
    zk = np.minimum((z - z[0]) / 1000.0, cap_km)
    u = u0 + du_km * zk
    v = v0 + dv_km * zk
    if curve > 0:
        ang = np.clip(zk / 2.0, 0, 1) * (np.pi / 2)      # veer over 0-2 km
        u += curve * np.sin(ang)
        v += curve * (np.cos(ang) - 1.0)
    return u, v

cases = [
    # name, T, Td, lapse, (u0, v0, du/km, dv/km, curve)
    ("classic supercell", 32.0, 23.0, 7.6, (0.0, 6.0, 4.0, 0.5, 8.0)),
    ("straight hodo",     33.0, 22.0, 7.4, (2.0, 2.0, 4.5, 0.0, 0.0)),
    ("weak shear summer", 31.0, 22.0, 6.6, (1.0, 2.0, 1.0, 0.3, 1.0)),
    ("stable cool",       20.0, 12.0, 6.0, (-2.0, 5.0, 4.0, -1.0, 5.0)),
]

ny, nx = 1, len(cases)
nlev = len(plev)
T3 = np.zeros((nlev, ny, nx)); RH3 = np.zeros_like(T3); Z3 = np.zeros_like(T3)
U3 = np.zeros_like(T3); V3 = np.zeros_like(T3)
PS = np.full((ny, nx), 100000.0)
LAT = np.full((ny, nx), 35.0)
for j, (_nm, t_c, td_c, lr, wind) in enumerate(cases):
    t, rh, z = make_profile(t_c, td_c, lr)
    u, v = make_hodo(z, *wind)
    T3[:, 0, j] = t; RH3[:, 0, j] = rh; Z3[:, 0, j] = z
    U3[:, 0, j] = u; V3[:, 0, j] = v

out = compute_composites(plev, T3, RH3, Z3, PS, U3, V3, lat=LAT)

for j, (nm, *_x) in enumerate(cases):
    p_q = plev * units.Pa
    u_q = U3[:, 0, j] * units('m/s')
    v_q = V3[:, 0, j] * units('m/s')
    hagl = (Z3[:, 0, j] - Z3[0, 0, j]) * units.m

    # Bunkers storm motion. Tolerance note: we take the non-pressure-
    # weighted (depth-weighted trapezoid) 0-6 km mean per Bunkers 2000;
    # MetPy simple-means its pressure-spaced samples, which over-weights
    # low levels — a real ~1-2 m/s methodological difference.
    rm, lm, _mean = mpcalc.bunkers_storm_motion(p_q, u_q, v_q, hagl)
    err_rm = np.hypot(out['rm_u'][0, j] - rm[0].m, out['rm_v'][0, j] - rm[1].m)
    err_lm = np.hypot(out['lm_u'][0, j] - lm[0].m, out['lm_v'][0, j] - lm[1].m)
    check(f"bunkers RM  {nm}", err_rm <= 2.0,
          f"got ({out['rm_u'][0, j]:5.1f},{out['rm_v'][0, j]:5.1f}) "
          f"metpy ({rm[0].m:5.1f},{rm[1].m:5.1f})")
    check(f"bunkers LM  {nm}", err_lm <= 2.0, f"err {err_lm:.2f} m/s")

    # 0-1 km SRH with OUR storm motion (formula-level check)
    ref_srh = mpcalc.storm_relative_helicity(
        hagl, u_q, v_q, depth=1000 * units.m,
        storm_u=out['rm_u'][0, j] * units('m/s'),
        storm_v=out['rm_v'][0, j] * units('m/s'))[2].m
    got_srh = out['srh1'][0, j]
    check(f"SRH 0-1km   {nm}", abs(got_srh - ref_srh) <= max(0.05 * abs(ref_srh), 3.0),
          f"got {got_srh:7.1f}  metpy {ref_srh:7.1f}")

    # Fixed-layer STP vs MetPy's own significant_tornado on MetPy ingredients
    Td_q = ns['_dewpoint_K'](T3[:, 0, j], RH3[:, 0, j]) * units.K
    prof = mpcalc.parcel_profile(p_q, T_q := T3[:, 0, j][0] * units.K,
                                 Td_q[0])
    sbcape, _ = mpcalc.cape_cin(p_q, T3[:, 0, j] * units.K, Td_q, prof)
    lclp, _ = mpcalc.lcl(p_q[0], T3[0, 0, j] * units.K, Td_q[0])
    lcl_agl = float(np.interp(np.log(lclp.m_as('Pa')),
                              np.log(plev[::-1]), Z3[::-1, 0, j])) - Z3[0, 0, j]
    shr6 = mpcalc.bulk_shear(p_q, u_q, v_q, height=Z3[:, 0, j] * units.m,
                             depth=6000 * units.m)
    shr6_mag = float(np.hypot(shr6[0].m, shr6[1].m))
    ref_stp = float(mpcalc.significant_tornado(
        sbcape, lcl_agl * units.m, ref_srh * units('m^2/s^2'),
        shr6_mag * units('m/s'))[0].m)
    got_stp = out['sigtorf'][0, j]
    check(f"STP fixed   {nm}", abs(got_stp - ref_stp) <= max(0.35 * ref_stp, 0.3),
          f"got {got_stp:6.2f}  metpy {ref_stp:6.2f}")

    # SCP: MetPy's clipping on OUR ingredients, times our CIN weight
    cin_w = 1.0 if out['mucin'][0, j] >= -40.0 else -40.0 / out['mucin'][0, j]
    ref_scp = float(mpcalc.supercell_composite(
        out['mucape'][0, j] * units('J/kg'),
        out['esrh'][0, j] * units('m^2/s^2'),
        out['ebwd'][0, j] * units('m/s'))[0].m) * cin_w
    got_scp = out['scp'][0, j]
    if not np.isfinite(ref_scp):
        # no effective layer -> MetPy gets NaN ESRH; ours must be 0
        check(f"SCP (no eff layer) {nm}", got_scp == 0.0, f"got {got_scp}")
    else:
        check(f"SCP         {nm}", abs(got_scp - ref_scp) <= max(0.05 * ref_scp, 0.05),
              f"got {got_scp:6.2f}  ref {ref_scp:6.2f}")

# --- Southern-hemisphere mirror invariance --------------------------------
# Mirror the hodograph about the u-axis and move to 35S: every composite
# must come out identical (RM<->cyclonic analog handled by the hemi sign).
out_sh = compute_composites(plev, T3, RH3, Z3, PS, U3, -V3,
                            lat=np.full((ny, nx), -35.0))
for k in ('scp', 'scplm', 'sigtor', 'sigtorf'):
    d = float(np.nanmax(np.abs(out_sh[k] - out[k])))
    check(f"SH mirror invariance {k}", d <= 1e-6, f"max diff {d:.2e}")

# sanity: supercell case produces meaningful values, stable case ~0
check("supercell SCP > 1", out['scp'][0, 0] > 1.0, f"{out['scp'][0, 0]:.2f}")
check("supercell STPF > 0.5", out['sigtorf'][0, 0] > 0.5, f"{out['sigtorf'][0, 0]:.2f}")
check("stable cool SCP ~ 0", out['scp'][0, 3] < 0.1, f"{out['scp'][0, 3]:.3f}")

print()
print("ALL PASS" if fails == 0 else f"{fails} FAILURES")
raise SystemExit(1 if fails else 0)
