"""Synthetic-field harness for weather_maps.draw_shortwave_axes.

Analytic height fields with troughs/ridges at KNOWN meridians, so axis
placement is assertable. Runs against the current engine (baseline) or a
rewritten one unchanged: axis geometry is captured either from the module's
optional debug sink (wm._AXES_DEBUG_SINK, if the engine supports it) or by
intercepting ax.plot and inverse-projecting whatever transform was used.

Run: ./.venv-1/bin/python3 test_shortwave_axes.py [t1..t6]   (no args = all)
Exit 0 = all pass. Prints one PASS/FAIL line per assertion.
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
import os
import sys

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import cartopy.crs as ccrs

PROJ_DIR = _fb_sources.ROOT
sys.path.insert(0, PROJ_DIR)
os.chdir(PROJ_DIR)

import weather_maps as wm  # noqa: E402

PC = ccrs.PlateCarree()
FAILURES = []


# --------------------------------------------------------------------
# Capture: record every axis the engine draws, as lon/lat point arrays.
# --------------------------------------------------------------------
class AxisRecorder:
    """Intercepts ax.plot; classifies trough (lw 2.5) vs ridge (lw 2.0) by
    the engine's draw constants; ridges are zigzagged so their recorded
    points scatter ~±0.4° around the true axis — tolerances absorb that."""

    def __init__(self, ax):
        self.ax = ax
        self.troughs = []   # list of (N,2) lon/lat arrays
        self.ridges = []
        self._orig = ax.plot
        ax.plot = self._plot

    def _plot(self, *args, **kw):
        if len(args) >= 2 and np.ndim(args[0]) == 1 and np.size(args[0]) > 2:
            x = np.asarray(args[0], float)
            y = np.asarray(args[1], float)
            tr = kw.get('transform', None)
            if tr is not None and not isinstance(tr, ccrs.PlateCarree):
                pts = PC.transform_points(tr, x, y)
                x, y = pts[:, 0], pts[:, 1]
            lw = kw.get('linewidth', kw.get('lw', None))
            if lw is not None and abs(lw - 2.5) < 0.01:
                self.troughs.append(np.column_stack([x, y]))
            elif lw is not None and abs(lw - 2.0) < 0.01:
                self.ridges.append(np.column_stack([x, y]))
        return self._orig(*args, **kw)


def run_engine(ax, lon2, lat2, z, level=50000, **kw):
    sink = []
    rec = AxisRecorder(ax)
    had_sink = hasattr(wm, '_AXES_DEBUG_SINK')
    if had_sink:
        wm._AXES_DEBUG_SINK = sink
    try:
        u = np.zeros_like(z)
        v = np.zeros_like(z)
        counts = wm.draw_shortwave_axes(ax, lon2, lat2, u, v, z, level,
                                        'height', **kw)
    finally:
        if had_sink:
            wm._AXES_DEBUG_SINK = None
    if sink:                       # preferred: exact engine geometry
        troughs = [np.asarray(a['pts']) for a in sink if a['kind'] == 'TROUGH']
        ridges = [np.asarray(a['pts']) for a in sink if a['kind'] == 'RIDGE']
    else:
        troughs, ridges = rec.troughs, rec.ridges
    return counts, troughs, ridges


def check(name, cond, detail=''):
    tag = 'PASS' if cond else 'FAIL'
    print(f"  [{tag}] {name}" + (f" — {detail}" if detail else ''))
    if not cond:
        FAILURES.append(name)


def ang_diff(a, b):
    """Smallest absolute angular difference in degrees (handles wrap)."""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def nearest_axis_dist(axes_pts, lon0, lat_band):
    """Min over axes of the median angular distance (deg lon, wrap-safe) of
    the axis' points inside lat_band from meridian lon0. inf if none."""
    best = np.inf
    for P in axes_pts:
        m = (P[:, 1] >= lat_band[0]) & (P[:, 1] <= lat_band[1])
        if m.sum() < 3:
            continue
        d = np.median([ang_diff(lo, lon0) for lo in P[m, 0]])
        best = min(best, d)
    return best


def sector_axes(proj=None, extent=None):
    fig = plt.figure(figsize=(10, 7))
    ax = fig.add_subplot(1, 1, 1, projection=proj or PC)
    if extent:
        ax.set_extent(extent, crs=PC)
    return fig, ax


# --------------------------------------------------------------------
# T1: NH midlatitude wavetrain on a CONUS-like sector.
# --------------------------------------------------------------------
def t1_nh_wavetrain():
    print("\nT1: NH wavetrain, sector grid (troughs @ -120/-90/-60)")
    lon = np.arange(-140.0, -39.9, 0.25)
    lat = np.arange(20.0, 70.01, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    # heights fall poleward; wave-3-per-90deg pattern, troughs where cos=-1
    env = np.exp(-((lat2 - 45.0) / 16.0) ** 2)
    z = 5750.0 - 10.0 * (lat2 - 45.0) + 150.0 * env * np.cos(
        2 * np.pi * (lon2 + 120.0) / 60.0)
    trough_lons = [-150.0, -90.0, -30.0]      # cos = -1
    ridge_lons = [-120.0, -60.0]              # cos = +1 (inside domain)
    fig, ax = sector_axes(extent=[-140, -40, 20, 70])
    (nt, nr), T, R = run_engine(ax, lon2, lat2, z)
    check("detects >=1 trough", nt >= 1 and len(T) >= 1)
    check("detects >=1 ridge", nr >= 1 and len(R) >= 1)
    d90 = nearest_axis_dist(T, -90.0, (35, 55))
    check("trough axis near -90E", d90 < 5.0, f"median offset {d90:.1f} deg")
    dr = min(nearest_axis_dist(R, lo, (35, 55)) for lo in ridge_lons)
    check("ridge axis near a crest", dr < 5.0, f"median offset {dr:.1f} deg")
    # no trough where the ridge is
    dwrong = nearest_axis_dist(T, -120.0, (35, 55))
    check("no trough on the -120E crest", dwrong > 10.0,
          f"nearest trough {dwrong:.1f} deg from crest")
    plt.close(fig)


# --------------------------------------------------------------------
# T2: SH mirror of T1 (kappa sign convention is hemisphere-independent).
# --------------------------------------------------------------------
def t2_sh_wavetrain():
    print("\nT2: SH wavetrain (Australia-like sector)")
    lon = np.arange(90.0, 190.01, 0.25)
    lat = np.arange(-70.0, -19.9, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    env = np.exp(-((lat2 + 45.0) / 16.0) ** 2)
    z = 5750.0 - 10.0 * (-lat2 - 45.0) + 150.0 * env * np.cos(
        2 * np.pi * (lon2 - 110.0) / 60.0)
    # troughs (height minima) where cos=-1: lon = 140
    fig, ax = sector_axes(extent=[90, 190, -70, -20])
    (nt, nr), T, R = run_engine(ax, lon2, lat2, z)
    check("SH detects >=1 trough", nt >= 1 and len(T) >= 1)
    d = nearest_axis_dist(T, 140.0, (-55, -35))
    check("SH trough near 140E", d < 5.0, f"median offset {d:.1f} deg")
    plt.close(fig)


# --------------------------------------------------------------------
# T3: Polar cap, wave-3 vortex — the chart from Evan's screenshot.
# --------------------------------------------------------------------
def t3_polar_wave3():
    print("\nT3: polar cap wave-3 (troughs @ 60/180/-60, ridges @ 0/120/-120)")
    lon = np.arange(-180.0, 179.9, 0.25)
    lat = np.arange(50.0, 89.76, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    # deep vortex; wave envelope peaks ~68N, ZERO at the pole (single-valued)
    env = np.exp(-((lat2 - 68.0) / 11.0) ** 2)
    z = 5560.0 - 300.0 * np.sin(np.deg2rad(np.clip(lat2, 50, 90) - 50.0)
                                / np.deg2rad(40.0) * np.pi / 2.0) \
        + 160.0 * env * np.cos(np.deg2rad(3.0 * lon2))
    # realistic synoptic noise (~35 m, ~1000 km scale), fixed seed. The noise
    # field must be lon-PERIODIC (coarse grid wraps) so it can't manufacture
    # a dateline seam of its own.
    from scipy.ndimage import zoom
    rng = np.random.RandomState(7)
    coarse = rng.randn(14, 36) * 35.0
    coarse_wrapped = np.concatenate([coarse, coarse[:, :4]], axis=1)
    noise = zoom(coarse_wrapped, (lat2.shape[0] / 14.0,
                                  lon2.shape[1] / 40.0), order=3)
    z = z + noise[:lat2.shape[0], :lon2.shape[1]]
    trough_lons = [60.0, 180.0, -60.0]        # cos(3 lon) = -1
    ridge_lons = [0.0, 120.0, -120.0]
    proj = ccrs.NorthPolarStereo(central_longitude=0)
    fig, ax = sector_axes(proj=proj, extent=[-180, 180, 50, 90])
    # polar wrapper preps: ascending lat already; no 80N drop here on purpose
    (nt, nr), T, R = run_engine(ax, lon2, lat2, z, max_axes=9)
    check("polar: >=2 troughs found", nt >= 2, f"got {nt}")
    check("polar: >=2 ridges found", nr >= 2, f"got {nr}")
    for tl in trough_lons:
        d = nearest_axis_dist(T, tl, (58, 78))
        check(f"trough near {tl:.0f}E", d < 12.0, f"median offset {d:.1f} deg")
    for rl in ridge_lons:
        d = nearest_axis_dist(R, rl, (58, 78))
        check(f"ridge near {rl:.0f}E", d < 12.0, f"median offset {d:.1f} deg")
    # DEDUP GUARD: one drawn axis per real trough — the production polar bug
    # includes duplicate/parallel axes surviving the cos_mid-distance dedup.
    matched = 0
    for tl in trough_lons:
        n_here = sum(1 for P in T
                     if nearest_axis_dist([P], tl, (58, 78)) < 12.0)
        matched += n_here
    check("no duplicate trough axes", matched <= len(trough_lons) + 1,
          f"{matched} axes matched {len(trough_lons)} real troughs")
    # SPOKE GUARD: no kept axis may sit far in azimuth from every true axis
    # of its kind — a gradient-following spoke lands at arbitrary azimuth
    # (the v1 engine produced 50-120 deg errors here). 25 deg allows the
    # noise-tilted arms of a spliced through-axis; genuine spokes blow
    # far past it.
    for kind, axes_pts, true_lons in (('trough', T, trough_lons),
                                      ('ridge', R, ridge_lons)):
        worst = 0.0
        for P in axes_pts:
            m = (P[:, 1] >= 56) & (P[:, 1] <= 80)
            if m.sum() < 3:
                continue
            med_lon = float(np.median(P[m, 0]))
            worst = max(worst, min(ang_diff(med_lon, tl) for tl in true_lons))
        check(f"no stray {kind} spoke", worst <= 25.0,
              f"worst azimuth error {worst:.0f} deg")
    # DATELINE: the 180E trough must not be clipped into a stub by the seam
    d180 = nearest_axis_dist(T, 180.0, (58, 78))
    got = d180 < 12.0
    span = 0.0
    if got:
        for P in T:
            m = (P[:, 1] >= 52)
            if m.sum() >= 3 and nearest_axis_dist([P], 180.0, (58, 78)) < 12.0:
                span = max(span, float(P[m, 1].max() - P[m, 1].min()))
    check("dateline trough detected", got, f"offset {d180:.1f} deg")
    check("dateline trough spans >=12 deg lat", span >= 12.0,
          f"lat span {span:.1f} deg")
    plt.close(fig)


# --------------------------------------------------------------------
# T4: cutoff low anchoring on a sector.
# --------------------------------------------------------------------
def t4_cutoff_anchor():
    print("\nT4: cutoff low anchor (closed low @ -100E, 42N)")
    lon = np.arange(-140.0, -39.9, 0.25)
    lat = np.arange(20.0, 70.01, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    KM = 111.32
    dx = (lon2 + 100.0) * KM * np.cos(np.deg2rad(lat2))
    dy = (lat2 - 42.0) * KM
    r2 = dx ** 2 + dy ** 2
    z = 5800.0 - 6.0 * (lat2 - 45.0) - 240.0 * np.exp(-r2 / (700.0 ** 2)) \
        - 60.0 * np.exp(-((lat2 - 50.0) / 8.0) ** 2) \
        * np.exp(-((lon2 + 100.0) / 12.0) ** 2)   # weak trough arm to the N
    fig, ax = sector_axes(extent=[-140, -40, 20, 70])
    (nt, nr), T, R = run_engine(ax, lon2, lat2, z)
    check("cutoff: >=1 trough", nt >= 1)
    best = np.inf
    for P in T:
        dxk = (P[:, 0] + 100.0) * KM * np.cos(np.deg2rad(P[:, 1]))
        dyk = (P[:, 1] - 42.0) * KM
        best = min(best, float(np.hypot(dxk, dyk).min()))
    check("trough anchored into the cutoff (<300 km)", best < 300.0,
          f"closest approach {best:.0f} km")
    plt.close(fig)


# --------------------------------------------------------------------
# T5: kwargs compatibility — every kwarg used anywhere in the repo.
# --------------------------------------------------------------------
def t5_kwargs_compat():
    print("\nT5: kwarg compatibility (no exceptions allowed)")
    lon = np.arange(-100.0, -59.9, 0.5)
    lat = np.arange(25.0, 55.01, 0.5)
    lon2, lat2 = np.meshgrid(lon, lat)
    z = 5700.0 - 8.0 * (lat2 - 40.0) + 90.0 * np.cos(
        2 * np.pi * (lon2 + 80.0) / 30.0)
    ok = True
    for kw in ({'max_axes': 9}, {'min_seed_lat': 17.5},
               {'min_depth_m': 30.0}, {'debug_rejects': True},
               {'smooth_km': 200.0, 'trace_step_km': 30.0,
                'min_len_km': 400.0, 'min_area_km2': 120000.0,
                'kappa0': 1.0 / 2.0e6}):
        fig, ax = sector_axes(extent=[-100, -60, 25, 55])
        try:
            run_engine(ax, lon2, lat2, z, **kw)
        except Exception as e:
            ok = False
            print(f"    kwargs {kw} raised: {e}")
        plt.close(fig)
    check("all repo kwargs accepted", ok)


# --------------------------------------------------------------------
# T6: tc_suppress — a hurricane must not get a trough axis through it.
# --------------------------------------------------------------------
def t6_tc_suppress():
    print("\nT6: TC suppression (hurricane @ -75E, 27N, Vmax 55 m/s)")
    KM = 111.32
    lon = np.arange(-100.0, -39.9, 0.25)
    lat = np.arange(10.0, 50.01, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    dx = (lon2 + 75.0) * KM * np.cos(np.deg2rad(lat2))
    dy = (lat2 - 27.0) * KM
    r = np.hypot(dx, dy)
    # height depression meridionally elongated (real TCs ride in troughs —
    # a circular dimple's axis is a <400 km stub the length gate rightly
    # drops); the WIND vortex below stays circular
    r_z = np.hypot(dx, 0.55 * dy)
    z = 5880.0 - 8.0 * (lat2 - 30.0) - 280.0 * np.exp(-(r_z / 280.0) ** 2)
    # Rankine-ish cyclonic winds: azimuthal V peaks 55 m/s at 250 km
    Rm = 250.0
    V = 55.0 * (r / Rm) * np.exp(1.0 - r / Rm)
    with np.errstate(invalid='ignore', divide='ignore'):
        u = 15.0 - V * dy / np.maximum(r, 1.0)
        v = V * dx / np.maximum(r, 1.0)

    def _closest(axes_pts):
        best = np.inf
        for P in axes_pts:
            ddx = (P[:, 0] + 75.0) * KM * np.cos(np.deg2rad(P[:, 1]))
            ddy = (P[:, 1] - 27.0) * KM
            best = min(best, float(np.hypot(ddx, ddy).min()))
        return best

    def run_case(tc):
        fig, ax = sector_axes(extent=[-100, -40, 10, 50])
        sink = []
        wm._AXES_DEBUG_SINK = sink
        try:
            wm.draw_shortwave_axes(ax, lon2, lat2, u, v, z, 50000, 'height',
                                   tc_suppress=tc)
        finally:
            wm._AXES_DEBUG_SINK = None
        plt.close(fig)
        T = [np.asarray(a['pts']) for a in sink if a['kind'] == 'TROUGH']
        return T

    T_off = run_case(False)
    d_off = _closest(T_off)
    check("tc_suppress=False: axis anchors into the TC", d_off < 450.0,
          f"closest approach {d_off:.0f} km")
    T_on = run_case(True)
    d_on = _closest(T_on)
    check("tc_suppress=True: no axis within 600 km of the TC",
          d_on > 600.0, f"closest approach {d_on:.0f} km")


# --------------------------------------------------------------------
# T7: shortwave length — the longwave high-pass must keep a continental
# trough's axis to its SHORTWAVE core, not trace it end to end.
# --------------------------------------------------------------------
def _arc_km(P):
    if len(P) < 2:
        return 0.0
    cl = np.cos(np.deg2rad(0.5 * (P[1:, 1] + P[:-1, 1])))
    dxk = (P[1:, 0] - P[:-1, 0]) * 111.32 * cl
    dyk = (P[1:, 1] - P[:-1, 1]) * 111.32
    return float(np.sum(np.hypot(dxk, dyk)))


def _longest_near(axes_pts, lon0, tol=8.0):
    best = 0.0
    for P in axes_pts:
        if abs(np.median(P[:, 0]) - lon0) < tol:
            best = max(best, _arc_km(P))
    return best


def t7_shortwave_length():
    print("\nT7: shortwave length (broad longwave trough + embedded shortwave)")
    lon = np.arange(-112.0, -52.9, 0.25)
    lat = np.arange(22.0, 52.01, 0.25)
    lon2, lat2 = np.meshgrid(lon, lat)
    # A BROAD continental longwave trough at lon -83, uniform over the whole
    # latitude range (this is what the raw engine traces end to end), plus a
    # SHARP shortwave dig embedded in its base near lat 42. Isotropic high-pass
    # removes the broad trough (wide in the cross-axis direction) and keeps the
    # sharp shortwave — the drawn axis collapses onto the shortwave.
    z = 5850.0 - 9.0 * (lat2 - 38.0)
    z = z - 120.0 * np.exp(-((lon2 + 83.0) / 15.0) ** 2)          # broad longwave
    z = z - 70.0 * np.exp(-((lon2 + 83.0) / 4.0) ** 2) \
        * np.exp(-((lat2 - 42.0) / 6.0) ** 2)                     # sharp shortwave
    # OFF: raw synoptic axes (no longwave removal)
    fig, ax = sector_axes(extent=[-112, -53, 22, 52])
    (_, _), T_off, _ = run_engine(ax, lon2, lat2, z, longwave_km=None)
    plt.close(fig)
    # ON: shortwave high-pass (engine default)
    fig, ax = sector_axes(extent=[-112, -53, 22, 52])
    (_, _), T_on, _ = run_engine(ax, lon2, lat2, z)
    plt.close(fig)
    len_off = _longest_near(T_off, -83.0)
    len_on = _longest_near(T_on, -83.0)
    # center latitude of the on-domain trough (should collapse toward 42N)
    clat = np.nan
    for P in T_on:
        if abs(np.median(P[:, 0]) + 83.0) < 8.0:
            clat = float(np.median(P[:, 1]))
            break
    # NB 2026-07-26: the original ">2200 km raw" assertion was measuring an
    # artifact — the raw axis only reached the lat-22/52 domain edges via
    # smoothing-boundary κ spikes (gaussian reflect-mode curvature junk in
    # the outer ~120 km), the same artifact family that produced phantom rim
    # axes on real CONUS charts. The engine now trims drawn points inside
    # that boundary margin, so the checks assert the actual INTENT: the raw
    # engine keeps more of the continental trough than the default detrended
    # engine, and the default collapses onto the embedded shortwave at
    # shortwave scale.
    check("raw engine finds the continental trough", len_off > 1000.0,
          f"raw length {len_off:.0f} km")
    check("detrended keeps a shortwave trough", len_on > 400.0,
          f"length {len_on:.0f} km")
    check("detrended is shorter than raw (shortwave focus)",
          len_on < len_off, f"{len_on:.0f} vs {len_off:.0f} km")
    check("detrended stays shortwave-scale (<1600 km)", len_on < 1600.0,
          f"{len_on:.0f} km")
    check("shortwave collapses onto the dig (lat 42 ± 8)",
          np.isfinite(clat) and abs(clat - 42.0) < 8.0, f"center {clat:.0f}N")
    plt.close('all')


TESTS = {'t1': t1_nh_wavetrain, 't2': t2_sh_wavetrain,
         't3': t3_polar_wave3, 't4': t4_cutoff_anchor,
         't5': t5_kwargs_compat, 't6': t6_tc_suppress,
         't7': t7_shortwave_length}

if __name__ == '__main__':
    names = [a for a in sys.argv[1:] if a in TESTS] or list(TESTS)
    for n in names:
        TESTS[n]()
    print(f"\n{'=' * 40}\n{len(FAILURES)} failure(s)"
          + (': ' + ', '.join(FAILURES) if FAILURES else ' — all green.'))
    sys.exit(1 if FAILURES else 0)
