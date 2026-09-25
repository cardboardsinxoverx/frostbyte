"""Validate the SPC parameter family added to weather_maps.py
(compute_kinematics / compute_lapse_rates and the mixed-parcel ingredients
compute_parcel_fields now hands back) against MetPy on synthetic-but-
realistic profiles. No network, no plotting.
Run: ./.venv-1/bin/python3 test_spc_params.py

Same shape as test_shear.py, and the same reason: these are the fields
the Wind Shear and Thermodynamics pages fill with, and a helicity that is
quietly a factor of two off looks exactly like a helicity that is not.
"""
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
    exec(re.search(rf'^{c}\s*=.*$', src, re.M).group(0), ns)
exec(re.search(r'^_RD, _CP_D, _EPS_W = .*$', src, re.M).group(0), ns)
for f in ['_svp_pa', '_mix_ratio', '_dewpoint_K', '_dewpoint_from_r_K',
          '_tlcl_K', '_theta_e_K', '_theta_e_sat_K', '_pseudo_T',
          '_moist_lapse_dTdp', '_moist_step',
          '_parcel_areas', '_cape_below', '_lift_parcel', '_ascent_profile',
          '_eff_layer_scan', '_sorted_stack', '_interp_uv_at_z',
          '_layer_mean_wind', '_srh_layer', 'crossover_angle',
          'compute_parcel_fields', 'compute_kinematics',
          'compute_lapse_rates']:
    m = re.search(rf'^def {f}\(.*?(?=^def |^# -|^# =|\Z)', src, re.M | re.S)
    exec(m.group(0), ns)
compute_kinematics = ns['compute_kinematics']
compute_lapse_rates = ns['compute_lapse_rates']
compute_parcel_fields = ns['compute_parcel_fields']
MS_TO_KT = ns['MS_TO_KT']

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
    """Analytic sounding matching test_shear.py's construction."""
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


def make_hodograph(z, u_sfc, v_sfc, du_km, dv_km, cap_km=12.0):
    """Linear shear up to cap_km, constant above (m/s)."""
    zk = np.minimum((z - z[0]) / 1000.0, cap_km)
    return u_sfc + du_km * zk, v_sfc + dv_km * zk


def curved(z, u_sfc, v_sfc, mag_km, turn_deg_km):
    """A TURNING hodograph — the one that actually has helicity. Straight
    shear gives SRH near zero whatever the storm motion, so a straight-only
    test would pass on a broken sign convention."""
    zk = np.minimum((z - z[0]) / 1000.0, 12.0)
    # NEGATIVE turning: clockwise with height is a VEERING profile, which
    # is the one with cyclonic (positive) helicity in the NH. Built the
    # other way the 'supercell' case tests a left-mover's mirror.
    # The turn stops at 3 km: a hodograph that keeps rotating all the way
    # to 12 km spirals past a full circle, and the deep-layer mean wind it
    # produces is a near-cancellation no real sounding has.
    ang = np.radians(-turn_deg_km * np.minimum(zk, 3.0))
    return (u_sfc + mag_km * zk * np.cos(ang),
            v_sfc + mag_km * zk * np.sin(ang))


# name, T, Td, lapse, hodograph builder
cases = [
    ("juicy Plains supercell", 33.0, 23.0, 7.6,
     lambda z: curved(z, 2.0, 2.0, 4.0, 35.0)),
    ("modest summer SE", 30.0, 21.0, 6.6,
     lambda z: curved(z, 1.0, 3.0, 2.0, 20.0)),
    ("marginal cool sector", 22.0, 14.0, 6.2,
     lambda z: make_hodograph(z, -3.0, 6.0, 4.0, -1.0)),
    ("inverted-V desert", 38.0, 2.0, 9.0,
     lambda z: make_hodograph(z, 0.0, 5.0, 2.0, 2.0)),
]

ny, nx = 1, len(cases)
nlev = len(plev)
T3 = np.zeros((nlev, ny, nx)); RH3 = np.zeros_like(T3); Z3 = np.zeros_like(T3)
U3 = np.zeros_like(T3); V3 = np.zeros_like(T3)
PS = np.full((ny, nx), 100000.0)
LAT = np.full((ny, nx), 35.0)
for j, (_nm, t_c, td_c, lr, hodo) in enumerate(cases):
    t, rh, z = make_profile(t_c, td_c, lr)
    u, v = hodo(z)
    T3[:, 0, j] = t; RH3[:, 0, j] = rh; Z3[:, 0, j] = z
    U3[:, 0, j] = u; V3[:, 0, j] = v

kine = compute_kinematics(plev, U3, V3, Z3, PS, lat=LAT, T_in=T3, RH_in=RH3)

# --- Bunkers storm motion vs MetPy ----------------------------------------
for j, (nm, *_x) in enumerate(cases):
    p_q = plev * units.Pa
    u_q = U3[:, 0, j] * units('m/s')
    v_q = V3[:, 0, j] * units('m/s')
    h_q = Z3[:, 0, j] * units.m
    rm, lm, _mean = mpcalc.bunkers_storm_motion(p_q, u_q, v_q, h_q)
    err_rm = np.hypot(kine['rm_u'][0, j] - rm[0].m,
                      kine['rm_v'][0, j] - rm[1].m)
    err_lm = np.hypot(kine['lm_u'][0, j] - lm[0].m,
                      kine['lm_v'][0, j] - lm[1].m)
    # MetPy's (and SHARPpy's) 0-6 km mean wind is pressure-weighted; ours
    # is depth-weighted, because that is what compute_composites has always
    # used for the SCP/STP motion and a chart of the storm motion must not
    # show a motion the composite did not use. On a turning hodograph the
    # two land about 2 m/s apart, which is smaller than the spread between
    # any two storm-motion estimates a forecaster would accept.
    check(f"bunkers RM  {nm}", err_rm <= 2.0,
          f"got ({kine['rm_u'][0, j]:5.1f},{kine['rm_v'][0, j]:5.1f})  "
          f"metpy ({rm[0].m:5.1f},{rm[1].m:5.1f}) m/s")
    check(f"bunkers LM  {nm}", err_lm <= 2.0,
          f"got ({kine['lm_u'][0, j]:5.1f},{kine['lm_v'][0, j]:5.1f})  "
          f"metpy ({lm[0].m:5.1f},{lm[1].m:5.1f}) m/s")

# --- SRH vs MetPy, about OUR storm motion so only the integral is tested ---
for j, (nm, *_x) in enumerate(cases):
    u_q = U3[:, 0, j] * units('m/s')
    v_q = V3[:, 0, j] * units('m/s')
    h_q = Z3[:, 0, j] * units.m
    for depth, key in ((1000.0, 'srh1'), (3000.0, 'srh3')):
        _pos, _neg, tot = mpcalc.storm_relative_helicity(
            h_q, u_q, v_q, depth=depth * units.m,
            bottom=Z3[0, 0, j] * units.m,
            storm_u=kine['rm_u'][0, j] * units('m/s'),
            storm_v=kine['rm_v'][0, j] * units('m/s'))
        got = kine[key][0, j]
        err = abs(got - tot.m)
        check(f"{key}  {nm}", err <= max(6.0, 0.04 * abs(tot.m)),
              f"got {got:7.1f}  metpy {tot.m:7.1f} m2/s2")

# --- Critical angle vs MetPy ----------------------------------------------
for j, (nm, *_x) in enumerate(cases):
    ca = mpcalc.critical_angle(plev * units.Pa, U3[:, 0, j] * units('m/s'),
                               V3[:, 0, j] * units('m/s'),
                               Z3[:, 0, j] * units.m,
                               kine['rm_u'][0, j] * units('m/s'),
                               kine['rm_v'][0, j] * units('m/s'))
    got = kine['critang'][0, j]
    check(f"critical angle  {nm}", abs(got - ca.m) <= 2.0,
          f"got {got:6.1f}  metpy {ca.m:6.1f} deg")

# --- Storm-relative winds vs a direct integration -------------------------
for j, (nm, *_x) in enumerate(cases):
    z = Z3[:, 0, j]
    for key, z0, z1 in (('srw02', 0.0, 2000.0), ('srw46', 4000.0, 6000.0),
                        ('srw911', 9000.0, 11000.0)):
        zz = np.linspace(z[0] + z0, z[0] + z1, 400)
        um = np.trapezoid(np.interp(zz, z, U3[:, 0, j]), zz) / (z1 - z0)
        vm = np.trapezoid(np.interp(zz, z, V3[:, 0, j]), zz) / (z1 - z0)
        ref = np.hypot(um - kine['rm_u'][0, j],
                       vm - kine['rm_v'][0, j]) * MS_TO_KT
        got = kine[key][0, j]
        check(f"{key}  {nm}", abs(got - ref) <= 0.5,
              f"got {got:6.1f}  ref {ref:6.1f} kt")

# --- 850-300 mb mean wind vs MetPy's pressure-weighted mean ---------------
for j, (nm, *_x) in enumerate(cases):
    lo = int(np.argmin(np.abs(plev - 85000.0)))
    hi = int(np.argmin(np.abs(plev - 30000.0)))
    sl = slice(lo, hi + 1)
    # SHARPpy's winds.mean_wind IS the definition this product claims:
    # the layer's winds averaged with pressure as the weight, on a
    # uniform dp ladder. Built here from the same interpolation so the
    # check tests the layer, the masking and the units rather than the
    # arithmetic alone.
    pp = np.arange(85000.0, 30000.0 - 1.0, -100.0)
    ui = np.interp(pp[::-1], plev[::-1], U3[::-1, 0, j])[::-1]
    vi = np.interp(pp[::-1], plev[::-1], V3[::-1, 0, j])[::-1]
    ref = np.hypot(np.average(ui, weights=pp),
                   np.average(vi, weights=pp)) * MS_TO_KT
    got = kine['mnwind'][0, j]
    check(f"850-300 mean wind  {nm}", abs(got - ref) <= 1.0,
          f"got {got:6.1f}  metpy {ref:6.1f} kt")

# --- Lapse rates ----------------------------------------------------------
# Constructed constant-lapse soundings: the answer is the construction.
lr = compute_lapse_rates(plev, T3, Z3, PS)
for j, (nm, _t, _td, rate, _h) in enumerate(cases):
    for key in ('lr75', 'lr85', 'lr3'):
        got = lr[key][0, j]
        check(f"{key}  {nm}", abs(got - rate) <= 0.05,
              f"got {got:5.2f}  built {rate:5.2f} C/km")

# ...and a two-layer sounding, where the three layers MUST disagree: steep
# below 700 mb, near-moist-adiabatic above. A single averaged rate passes the
# constant test above and fails this one.
z2 = 44330.0 * (1.0 - (plev / 101325.0) ** 0.1903)
t2 = np.where(z2 <= 3000.0,
              303.15 - 9.0e-3 * z2,
              303.15 - 9.0e-3 * 3000.0 - 5.0e-3 * (z2 - 3000.0))
T2 = t2[:, None, None]
Z2 = z2[:, None, None]
lr2 = compute_lapse_rates(plev, T2, Z2, np.full((1, 1), 100000.0))
z700 = float(np.interp(70000.0, plev[::-1], z2[::-1]))
z500 = float(np.interp(50000.0, plev[::-1], z2[::-1]))
z850 = float(np.interp(85000.0, plev[::-1], z2[::-1]))


def _t_at(z):
    return 303.15 - 9.0e-3 * min(z, 3000.0) - 5.0e-3 * max(z - 3000.0, 0.0)


ref75 = -(_t_at(z500) - _t_at(z700)) / (z500 - z700) * 1000.0
ref85 = -(_t_at(z500) - _t_at(z850)) / (z500 - z850) * 1000.0
check("two-layer lr75", abs(lr2['lr75'][0, 0] - ref75) <= 0.1,
      f"got {lr2['lr75'][0, 0]:5.2f}  ref {ref75:5.2f} C/km")
check("two-layer lr85", abs(lr2['lr85'][0, 0] - ref85) <= 0.1,
      f"got {lr2['lr85'][0, 0]:5.2f}  ref {ref85:5.2f} C/km")
# 0-3 km is AGL, and the 1000 mb level is ~110 m up, so this layer reaches
# that far into the 5 C/km air above the kink -- the reference says so too.
ref3 = -(_t_at(z2[0] + 3000.0) - _t_at(z2[0])) / 3000.0 * 1000.0
check("two-layer lr3 is the steep one", abs(lr2['lr3'][0, 0] - ref3) <= 0.05,
      f"got {lr2['lr3'][0, 0]:5.2f}  ref {ref3:5.2f} C/km")

# --- High terrain: an 850 mb layer under the ground is NOT a number -------
lr_hi = compute_lapse_rates(plev, T3, Z3, np.full((ny, nx), 80000.0))
check("lr85 masked under 800 hPa terrain",
      bool(np.all(~np.isfinite(lr_hi['lr85']))),
      f"got {lr_hi['lr85'][0, 0]}")
check("lr75 survives an 800 hPa surface (700 mb is above it)",
      bool(np.all(np.isfinite(lr_hi['lr75']))),
      f"got {lr_hi['lr75'][0, 0]:5.2f} C/km")
check("lr3 still computed on high terrain",
      bool(np.all(np.isfinite(lr_hi['lr3']))),
      f"got {lr_hi['lr3'][0, 0]:5.2f} C/km")

# --- Mixed-layer ingredients vs MetPy -------------------------------------
pf = compute_parcel_fields(plev, T3, RH3, Z3, PS)
for j, (nm, *_x) in enumerate(cases):
    p_q = plev * units.Pa
    T_q = T3[:, 0, j] * units.K
    Td_q = ns['_dewpoint_K'](T3[:, 0, j], RH3[:, 0, j]) * units.K
    mp, mt, mtd = mpcalc.mixed_parcel(p_q, T_q, Td_q,
                                      depth=100.0 * units.hPa)
    r_ref = mpcalc.mixing_ratio_from_specific_humidity(
        mpcalc.specific_humidity_from_dewpoint(mp, mtd)).m * 1000.0
    got_r = pf['mixr_ml'][0, j]
    check(f"100 mb mean mixing ratio  {nm}", abs(got_r - r_ref) <= 0.6,
          f"got {got_r:5.2f}  metpy {r_ref:5.2f} g/kg")
    lcl_p, _lcl_t = mpcalc.lcl(mp, mt, mtd)
    z_ref = float(np.interp(lcl_p.to('Pa').m, plev[::-1],
                            Z3[::-1, 0, j])) - Z3[0, 0, j]
    got_z = pf['mllcl_agl'][0, j]
    # Bolton's Tlcl against MetPy's iterated lift: a few percent, which is
    # metres on a moist parcel and a couple hundred on a 4 km desert LCL.
    check(f"ML LCL height  {nm}", abs(got_z - z_ref) <= max(120.0,
                                                            0.07 * z_ref),
          f"got {got_z:6.0f}  metpy {z_ref:6.0f} m AGL")
    the_ref = mpcalc.equivalent_potential_temperature(
        p_q[0], T_q[0], Td_q[0]).m
    got_the = pf['thetae_sfc'][0, j]
    check(f"surface theta-e  {nm}", abs(got_the - the_ref) <= 1.0,
          f"got {got_the:6.1f}  metpy {the_ref:6.1f} K")

# --- Hemisphere: the same storm mirrored reads the same ------------------
kine_sh = compute_kinematics(plev, U3, -V3, Z3, PS,
                             lat=np.full((ny, nx), -35.0),
                             T_in=T3, RH_in=RH3)
for j, (nm, *_x) in enumerate(cases):
    check(f"SH mirror srh1  {nm}",
          abs(kine_sh['srh1'][0, j] - kine['srh1'][0, j]) <= 1.0,
          f"NH {kine['srh1'][0, j]:7.1f}  SH {kine_sh['srh1'][0, j]:7.1f}")

print()
print("ALL PASS" if fails == 0 else f"{fails} FAILURES")
raise SystemExit(1 if fails else 0)
