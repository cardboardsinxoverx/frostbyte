"""The jet classes read the dynamic tropopause (weather_maps.STJ_THETA_DT_MIN_K).

THE CASE. 2026-09-27 02Z, the world 300 mb page. Evan: "its the PERFECT
example of shared energy, when the bottom of a trough on the PFJ meets the top
of a ridge on the STJ ... both jet axes here are drawing and listing them as
the PFJ". The southern axis (46N 61W -> 40N 26W) passed every thermal gate and
was refused STJ by the 40-deg latitude cap alone; its 2 PVU theta ran
340-356 K, the PFJ's 5 deg north 320-332 K, with all three of Defant & Taba's
tropopause steps between them. Side by side is not stacked: Christenson,
Martin & Handlos' own test found no superposed column there, and the Labrador
core the thermal proxy painted magenta had no tropical step within 3 deg.

THE RULES THESE PIN.

1. Where the frame has a 2 PVU field, the tropopause names the STJ: theta at
   or above STJ_THETA_DT_MIN_K, whatever T500 and latitude say -- inside the
   season's cap (40 deg in a hemisphere's summer, 60 otherwise), and still
   only where the flow is not sharply cyclonic.
2. Where it has none (NaN, or no field at all), the thermal proxy decides
   exactly as it always did.
3. Superposed is ONE WALL: the polar step and the tropical step within
   SUP_THETA_DT_WALL_DEG of each other beside the core, and only where an STJ
   can be. Two jets a few degrees apart -- the side-by-side kind of shared
   energy -- stay two jets of two classes.
4. The fetch is the GFS's, cached per hour and box, and fails SOFT: None, and
   the proxy carries on.
5. THE FOLD. A core's tropopause is read over its neighborhood, reaching
   JET_DT_FOLD_REACH_DEG across the flow on its cyclonic side, not at its
   own cell. 26 Sep 2024 18Z (Helene, tools/fb_case.py): the 134-kt core
   wrapped round the cold low over Quebec read 363 K at its cell, the warm
   lip of a fold whose polar side (318 K) stood 1.75 deg across the flow. It
   was dropped as "subtropical air", and the chart drew no jet at all. A
   core with the polar step beside it is on the polar break: a PFJ, seeded,
   superposed if the wall is one wall, and never vetoed for sitting
   equatorward of an STJ. A warm cyclonic max with only the MIDDLE step
   beside it is still dropped.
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
import contextlib
import io
from datetime import datetime, timezone

import matplotlib

matplotlib.use("Agg")

import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402

import weather_maps as wm                                     # noqa: E402
from test_jet_tc_firewall import _blob, _vortex, _zonal_jet   # noqa: E402

LEVEL = 30000


def _mesh(lon0, lon1, lat0, lat1, d=0.25):
    lon = np.arange(lon0, lon1 + d / 2, d)
    lat = np.arange(lat0, lat1 + d / 2, d)
    return np.meshgrid(lon, lat)


def _classify(gy, t500, hgt, theta=None, month=9, cyc=None):
    cyc = np.zeros(gy.shape) if cyc is None else cyc
    return wm.classify_jet_airmass(np.full(gy.shape, t500) if np.isscalar(t500)
                                   else t500, cyc, gy,
                                   np.full(gy.shape, hgt) if np.isscalar(hgt)
                                   else hgt, LEVEL, theta_dt=theta,
                                   month=month)


def _cell(gx, gy, lon, lat):
    return (int(np.argmin(np.abs(gy[:, 0] - lat))),
            int(np.argmin(np.abs(gx[0, :] - lon))))


# ---- rule 1 and 2: who names the STJ ----------------------------------

def test_the_ridge_crest_stj_the_40_deg_cap_refused():
    """The reported case in one cell: 46N, T500 -13 C, z300 9460 m, straight
    flow. The proxy calls it PFJ on latitude alone; the tropopause (352 K,
    the subtropical layer) calls it what Evan did."""
    gx, gy = _mesh(-60.0, -30.0, 35.0, 60.0)
    theta = np.where(gy < 48.0, 352.0, 322.0)
    i, j = _cell(gx, gy, -45.0, 46.0)
    assert _classify(gy, -13.0, 9460.0)[i, j] == wm.JET_PFJ
    assert _classify(gy, -13.0, 9460.0, theta)[i, j] == wm.JET_STJ
    i2, j2 = _cell(gx, gy, -45.0, 52.0)
    assert _classify(gy, -20.0, 9150.0, theta)[i2, j2] == wm.JET_PFJ


def test_a_cold_trough_under_the_tropical_tropopause_is_still_the_stj():
    """The 166-181 kt South Pacific STJ at 28-34S sat over T500 -17..-23 C,
    so the -16 C gate filed it PFJ; its tropopause ran 350-365 K."""
    gx, gy = _mesh(-150.0, -120.0, -45.0, -15.0)
    i, j = _cell(gx, gy, -140.0, -31.0)
    assert _classify(gy, -20.0, 9300.0)[i, j] == wm.JET_PFJ
    assert _classify(gy, -20.0, 9300.0, np.full(gy.shape, 362.0))[i, j] \
        == wm.JET_STJ


def test_a_low_tropopause_is_the_pfj_however_warm_500_mb_is():
    gx, gy = _mesh(-100.0, -70.0, 20.0, 45.0)
    i, j = _cell(gx, gy, -85.0, 32.0)
    assert _classify(gy, -8.0, 9600.0)[i, j] == wm.JET_STJ
    assert _classify(gy, -8.0, 9600.0, np.full(gy.shape, 325.0))[i, j] \
        == wm.JET_PFJ


def test_the_warm_season_keeps_the_40_deg_cap_in_its_own_hemisphere():
    """15 Jul 2026: the whole NH extratropical tropopause warms, and the
    105-116 kt US-Canada border jet ran 346-361 K -- the PFJ in its summer
    place. The cap rides along in each hemisphere's own summer only."""
    gx, gy = _mesh(-100.0, -70.0, -60.0, 60.0)
    theta = np.full(gy.shape, 355.0)
    nh, sh = _cell(gx, gy, -85.0, 50.0), _cell(gx, gy, -85.0, -50.0)
    july, january, september = (_classify(gy, -12.0, 9500.0, theta, m)
                                for m in (7, 1, 9))
    assert july[nh] == wm.JET_PFJ and july[sh] == wm.JET_STJ
    assert january[nh] == wm.JET_STJ and january[sh] == wm.JET_PFJ
    assert september[nh] == wm.JET_STJ and september[sh] == wm.JET_STJ


def test_the_cold_season_cap_holds_at_60():
    gx, gy = _mesh(-20.0, 20.0, 50.0, 75.0)
    theta = np.full(gy.shape, 350.0)
    cls = _classify(gy, -12.0, 9500.0, theta, month=10)
    assert cls[_cell(gx, gy, 0.0, 65.0)] == wm.JET_PFJ
    assert cls[_cell(gx, gy, 0.0, 58.0)] == wm.JET_STJ


def test_a_missing_tropopause_hands_the_cell_back_to_the_proxy():
    gx, gy = _mesh(-100.0, -70.0, 20.0, 45.0)
    theta = np.where(gx < -85.0, np.nan, 325.0)
    cls = _classify(gy, -8.0, 9600.0, theta)
    assert cls[_cell(gx, gy, -95.0, 32.0)] == wm.JET_STJ     # proxy: warm
    assert cls[_cell(gx, gy, -75.0, 32.0)] == wm.JET_PFJ     # tropopause


def test_the_stj_still_flows_only_anticyclonically():
    """Evan's call stands under the new test: a sharply cyclonic cell is not
    the STJ, tropopause or no tropopause."""
    gx, gy = _mesh(-100.0, -70.0, 20.0, 45.0)
    cyc = np.full(gy.shape, 1.0 / 1000e3)
    cls = _classify(gy, -8.0, 9600.0, np.full(gy.shape, 360.0), cyc=cyc)
    assert cls[_cell(gx, gy, -85.0, 32.0)] == wm.JET_PFJ


# ---- rule 3: one wall ---------------------------------------------------

def _steps(gy, polar_edge, tropical_edge, polar=312.0, middle=328.0,
           tropical=358.0):
    """A meridional tropopause: polar poleward of `polar_edge`, tropical
    equatorward of `tropical_edge` (|lat|), the middle step between."""
    a = np.abs(gy)
    return np.where(a >= polar_edge, polar,
                    np.where(a <= tropical_edge, tropical, middle))


def test_superposition_is_one_wall():
    gx, gy = _mesh(-60.0, -30.0, 35.0, 60.0)
    i, j = _cell(gx, gy, -45.0, 48.0)
    one_wall = _steps(gy, 48.25, 48.0)                  # no middle step
    three = _steps(gy, 50.5, 47.0)                       # 3.5-deg plateau
    polar_only = np.where(gy >= 48.25, 312.0, 330.0)     # Labrador: no top
    w1, lo1, hi1 = wm.tropopause_wall_deg(one_wall, gx, gy, i, j)
    w3, _, _ = wm.tropopause_wall_deg(three, gx, gy, i, j)
    wp, lop, hip = wm.tropopause_wall_deg(polar_only, gx, gy, i, j)
    assert w1 <= wm.SUP_THETA_DT_WALL_DEG and lo1 == 312.0 and hi1 == 358.0
    assert w3 > wm.SUP_THETA_DT_WALL_DEG
    assert wp == float('inf') and hip < wm.SUP_THETA_DT_TROP_MIN_K


def test_the_wall_is_measured_across_the_dateline():
    """The 145-kt North Pacific core sat ON the seam (46.75N 180): a world
    grid is a ring, and the core keeps both halves of its neighborhood."""
    gx, gy = _mesh(-180.0, 179.75, 30.0, 60.0)
    theta = np.where(gx > 170.0, 312.0, np.where(gx < -178.5, 358.0, 330.0))
    i, j = _cell(gx, gy, -180.0, 46.75)
    wall, lo, hi = wm.tropopause_wall_deg(theta, gx, gy, i, j)
    assert lo == 312.0 and hi == 358.0 and wall <= 1.0


def _cores(gx, gy, maxes, theta, t500, month=9, cyc=None):
    """select_jet_cores over Gaussian westerly maxima at `maxes` (lon, lat,
    kt), classed by the tropopause -- the path jet_core_analysis takes."""
    wind = np.full(gx.shape, 20.0)
    for lon_c, lat_c, kt in maxes:
        d2 = (((gx - lon_c) * np.cos(np.deg2rad(lat_c))) ** 2
              + (gy - lat_c) ** 2)
        wind = np.maximum(wind, kt * np.exp(-d2 / (2 * 1.5 ** 2)))
    cyc = np.zeros(gx.shape) if cyc is None else cyc
    cls = wm.classify_jet_airmass(t500, cyc, gy, np.full(gx.shape, 9400.0),
                                  LEVEL, theta_dt=theta, month=month)
    return wm.select_jet_cores(gx, gy, wind, wind.copy(), np.zeros_like(wind),
                               cls, np.full(gx.shape, 60.0),
                               np.zeros(gx.shape, dtype=bool), [], t500, LEVEL,
                               extent=[gx.min(), gx.max(), gy.min(), gy.max()],
                               theta_dt=theta, month=month)


def test_shared_energy_side_by_side_stays_two_jets_of_two_classes():
    """The case: a PFJ trough base at 52N over an STJ ridge crest at 46N,
    the middle tropopause between them. Two cores, PFJ and STJ, neither
    magenta -- even with T500 spanning both air masses beside them, which
    is all the old proxy asked."""
    gx, gy = _mesh(-60.0, -30.0, 35.0, 62.0)
    theta = _steps(gy, 50.5, 47.5)
    t500 = np.where(gy >= 49.0, -27.0, -13.0)
    cores = _cores(gx, gy, [(-45.0, 52.0, 125.0), (-45.0, 46.0, 130.0)],
                   theta, t500)
    by_lat = sorted(cores, key=lambda c: c['lat'])
    assert [wm.JET_CLASS_NAMES[c['cls']] for c in by_lat] == ['STJ', 'PFJ']
    assert not any(c['superposed'] for c in cores)


def test_one_core_over_one_wall_is_superposed():
    """The 185-kt South Pacific core: one wall beside it (0.75 deg on the
    real frame), and the paper's own test agreed."""
    gx, gy = _mesh(-150.0, -125.0, -45.0, -20.0)
    theta = _steps(gy, 34.5, 34.0)
    t500 = np.where(np.abs(gy) >= 34.5, -30.0, -12.0)
    cores = _cores(gx, gy, [(-139.0, -34.0, 185.0)], theta, t500)
    assert len(cores) == 1 and cores[0]['superposed']


def test_no_superposition_where_no_stj_can_be():
    """A 'tropical step' at 68S is the 2 PVU search running off into the
    stratosphere over the Antarctic Peninsula (416 K beside a 133-kt core,
    27 Sep 2026) -- not the STJ."""
    gx, gy = _mesh(-80.0, -50.0, -75.0, -58.0)
    theta = _steps(gy, 68.25, 68.0)
    t500 = np.where(np.abs(gy) >= 68.25, -40.0, -12.0)
    cores = _cores(gx, gy, [(-66.0, -68.0, 133.0)], theta, t500)
    assert cores and not any(c['superposed'] for c in cores)


def test_the_seed_gate_reads_the_tropopause():
    """A PFJ-class max over the subtropical break inside the cap is PFJ only
    because the anticyclonic gate demoted it -- dropped, not reclassed (Evan,
    2026-09-21). A summer border jet at 50N, PFJ by the July cap, is a real
    PFJ max and keeps its star."""
    gx, gy = _mesh(-100.0, -60.0, 15.0, 60.0)
    cyc = np.full(gx.shape, 1.0 / 1000e3)
    # A real PFJ max rides along at 50N (polar tropopause): the gate only
    # stands down when it would empty the frame, and this one must not.
    theta = np.where(gy < 40.0, 360.0, 320.0)
    cores = _cores(gx, gy, [(-80.0, 25.0, 90.0), (-80.0, 50.0, 110.0)],
                   theta, np.where(gy < 40.0, -8.0, -24.0), cyc=cyc)
    assert [(wm.JET_CLASS_NAMES[c['cls']], round(c['lat'])) for c in cores] \
        == [('PFJ', 50)]
    summer = _cores(gx, gy, [(-80.0, 50.0, 110.0)], np.full(gx.shape, 355.0),
                    np.full(gx.shape, -11.0), month=7)
    assert [wm.JET_CLASS_NAMES[c['cls']] for c in summer] == ['PFJ']


# ---- rule 4: the fetch --------------------------------------------------

class _Var:
    def __init__(self, a):
        self._a = np.asarray(a)

    def __getitem__(self, k):
        return self._a[k]


class _Reply:
    def __init__(self, **v):
        self.variables = {k: _Var(a) for k, a in v.items()}


def test_each_hemisphere_reads_its_own_2pvu_surface():
    """PV changes sign with f: the NH's tropopause is the +2 PVU surface and
    the SH's the -2. The reply's longitudes come back 0..360 and fold."""
    lat = np.array([-40.0, -20.0, 20.0, 40.0])
    lon = np.array([0.0, 90.0, 180.0, 270.0])
    shape = (1, 2, lat.size, lon.size)
    p = np.empty(shape); t = np.empty(shape)
    p[:, 0], t[:, 0] = 20000.0, 220.0      # -2 PVU  -> theta ~ 340 K
    p[:, 1], t[:, 1] = 25000.0, 215.0      # +2 PVU  -> theta ~ 320 K
    rep = _Reply(latitude=lat, longitude=lon,
                 potential_vorticity_surface=np.array([-2e-6, 2e-6]),
                 Pressure_potential_vorticity_surface=p,
                 Temperature_potential_vorticity_surface=t)
    src = wm._theta_dt_from_reply(rep)
    th_sh = 220.0 * (100000.0 / 20000.0) ** 0.2854
    th_nh = 215.0 * (100000.0 / 25000.0) ** 0.2854
    assert list(src['lon']) == [-180.0, -90.0, 0.0, 90.0]
    assert np.allclose(src['theta'][src['lat'] < 0], th_sh)
    assert np.allclose(src['theta'][src['lat'] > 0], th_nh)


def test_the_fetch_is_cached_per_hour_and_box_and_fails_soft(monkeypatch):
    calls = []
    lat = np.arange(20.0, 61.0, 0.5)
    lon = np.arange(-80.0, -9.5, 0.5)
    src = {'lat': lat, 'lon': lon,
           'theta': np.broadcast_to(np.where(lat < 45.0, 350.0, 320.0)[:, None],
                                    (lat.size, lon.size)).copy()}

    def fake(*a):
        calls.append(a)
        return src
    monkeypatch.setattr(wm, "_THETA_DT_CACHE", {})
    monkeypatch.setattr(wm, "_theta_dt_ncss", fake)
    gx, gy = _mesh(-70.0, -20.0, 30.0, 55.0)
    when = datetime(2026, 9, 27, 2, 30, tzinfo=timezone.utc)
    a = wm.fetch_dynamic_tropopause_theta(gx, gy, valid_dt=when)
    b = wm.fetch_dynamic_tropopause_theta(gx, gy, valid_dt=when)
    assert len(calls) == 1 and calls[0][0] == when.replace(minute=0)
    assert a.shape == gy.shape and np.array_equal(a, b, equal_nan=True)
    assert a[_cell(gx, gy, -45.0, 40.0)] == 350.0
    assert a[_cell(gx, gy, -45.0, 50.0)] == 320.0

    def down(*a):
        raise OSError("UCAR is having a day")
    monkeypatch.setattr(wm, "_THETA_DT_CACHE", {})
    monkeypatch.setattr(wm, "_theta_dt_ncss", down)
    assert wm.fetch_dynamic_tropopause_theta(gx, gy, valid_dt=when) is None


def test_reset_engine_puts_the_tropopause_hook_back():
    """forecast_maps swaps the hook per model; the next region's chart must
    not inherit a fan's refusal."""
    old = wm.fetch_dynamic_tropopause
    try:
        wm.fetch_dynamic_tropopause = lambda *a, **k: None
        wm.reset_engine()
        assert wm.fetch_dynamic_tropopause is wm.fetch_dynamic_tropopause_theta
    finally:
        wm.fetch_dynamic_tropopause = old


def test_another_models_long_lead_does_not_borrow_the_gfs_tropopause(
        monkeypatch):
    import forecast_maps as fm
    seen = []
    monkeypatch.setattr(wm, "fetch_dynamic_tropopause_theta",
                        lambda gx, gy, valid_dt=None: seen.append(valid_dt)
                        or "field")
    vt = datetime(2026, 9, 30, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(fm, "VALID_DT", vt)
    monkeypatch.setattr(fm, "MODEL", "ecmwf")
    monkeypatch.setattr(fm, "FHR", wm.DT_BORROW_MAX_LEAD_H + 24)
    assert fm._fan_dynamic_tropopause(None, None) is None and seen == []
    monkeypatch.setattr(fm, "FHR", wm.DT_BORROW_MAX_LEAD_H)
    assert fm._fan_dynamic_tropopause(None, None) == "field"
    monkeypatch.setattr(fm, "MODEL", "gfs")
    monkeypatch.setattr(fm, "FHR", 240)
    assert fm._fan_dynamic_tropopause(None, None) == "field"
    assert seen == [vt, vt]


# ---- rule 5: the fold -----------------------------------------------------

def test_the_fold_is_read_on_the_cyclonic_side_and_no_further():
    """Polar air 2 deg poleward of a cell: past the plain disc, inside a
    westerly core's neighborhood. An easterly's cyclonic side is the other
    way, the SH mirrors both, and 3.25 deg out is past the reach."""
    gx, gy = _mesh(-60.0, -30.0, 35.0, 60.0)
    i, j = _cell(gx, gy, -45.0, 45.0)
    polar = np.where(gy >= 47.0, 315.0, 360.0)
    assert wm.tropopause_wall_deg(polar, gx, gy, i, j)[1] == 360.0
    wall, lo, _ = wm.tropopause_wall_deg(polar, gx, gy, i, j, flow=(50.0, 0.0))
    assert lo == 315.0 and wall <= wm.SUP_THETA_DT_WALL_DEG
    assert wm.tropopause_wall_deg(polar, gx, gy, i, j,
                                  flow=(-50.0, 0.0))[1] == 360.0
    far = np.where(gy >= 48.25, 315.0, 360.0)
    assert wm.tropopause_wall_deg(far, gx, gy, i, j,
                                  flow=(50.0, 0.0))[1] == 360.0

    gx, gy = _mesh(-60.0, -30.0, -60.0, -35.0)
    i, j = _cell(gx, gy, -45.0, -45.0)
    polar = np.where(gy <= -47.0, 315.0, 360.0)
    assert wm.tropopause_wall_deg(polar, gx, gy, i, j,
                                  flow=(50.0, 0.0))[1] == 315.0
    assert wm.tropopause_wall_deg(polar, gx, gy, i, j,
                                  flow=(-50.0, 0.0))[1] == 360.0


QUEBEC_LOW = (-74.25, 48.25)
HELENE = datetime(2024, 9, 26, 18, tzinfo=timezone.utc)


def _quebec(dome_k):
    """The 26 Sep 2024 case in miniature: a cold closed low over Quebec, a
    jet on its south flank curving round it (R ~1400 km, cyclonic -- so
    never the STJ), and the tropopause: `dome_k` over the low out to 2 deg,
    a 376-K warm lip, 363 K everywhere else. The jet max lands at 45N, so
    smoothed as the classifier reads it the polar step stands 1.95 deg
    north of the core (the real one: 2.0-2.25) and the plain 1.5-deg disc
    bottoms out at 337 K (329). A straight STJ streak at 32N 55W keeps the
    frame from ever being all rejects: the weak-regime fallback would hand
    a lone core back and hide the bug."""
    gx, gy = _mesh(-100.0, -45.0, 26.0, 62.0)
    clon, clat = QUEBEC_LOW
    uj, zj = _zonal_jet(gy, 44.6, 110.0, 3.0)
    uj = uj * (1.0 + 0.12 * np.exp(-(((gx - clon) / 10.0) ** 2)))
    us, zs = _zonal_jet(gy, 32.0, 85.0, 2.0, z0=0.0)
    us = us * np.exp(-(((gx + 55.0) / 6.0) ** 2))
    ul, vl, dz = _vortex(gx, gy, clon, clat, 50.0, 2.5, 250.0, 2.5)
    t500 = (273.15 - 14.0 - 0.6 * (gy - 44.0)
            + _blob(gx, gy, clon, clat, -8.0, 3.0))
    r = np.hypot((gx - clon) * np.cos(np.deg2rad(clat)), gy - clat)
    theta = np.where(r <= 2.0, dome_k, np.where(r <= 2.75, 376.0, 363.0))
    return gx, gy, zj + zs + dz, uj + us + ul, vl, t500, theta


def _analyse(monkeypatch, gx, gy, hgt, u, v, t500, theta):
    # detect_closed_low_zone and select_jet_cores frame on EXTENT
    monkeypatch.setattr(wm, "EXTENT", [float(gx.min()), float(gx.max()),
                                       float(gy.min()), float(gy.max())])
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        jca = wm.jet_core_analysis(gx, gy, hgt, u, v, t500, LEVEL,
                                   theta_dt=theta, valid_dt=HELENE)
    return jca, buf.getvalue()


def _core_at_max(jca, gx, gy):
    wk = jca["wind_kts"]
    i, j = np.unravel_index(int(np.argmax(wk)), wk.shape)
    near = [c for c in jca["cores"]
            if np.hypot(c["lon"] - gx[i, j], c["lat"] - gy[i, j]) <= 1.0]
    return near[0] if near else None


def test_a_polar_jet_on_the_fold_beside_a_cold_low_is_seeded(monkeypatch):
    gx, gy, hgt, u, v, t500, theta = _quebec(315.0)
    jca, log = _analyse(monkeypatch, gx, gy, hgt, u, v, t500, theta)
    lows = jca["closed_lows"]
    assert len(lows) == 1 and not lows[0]["firewalled"], lows
    wk = jca["wind_kts"]
    i, j = np.unravel_index(int(np.argmax(wk)), wk.shape)
    # the fixture IS the case: cyclonic, and warm at its own cell
    assert jca["cls_grid"][i, j] == wm.JET_PFJ
    assert jca["theta_dt"][i, j] >= wm.STJ_THETA_DT_MIN_K
    core = _core_at_max(jca, gx, gy)
    assert core is not None, "the jet max beside the low seeded no core"
    assert core["cls"] == wm.JET_PFJ and core["seed"]
    # 363 -> 315 K with no middle step between: one wall
    assert core["superposed"]
    assert "on the polar break" in log
    assert "PFJ seed in subtropical air" not in log
    # ...and the thermal proxy, which traced this jet before, still does
    jca0, _ = _analyse(monkeypatch, gx, gy, hgt, u, v, t500, None)
    assert _core_at_max(jca0, gx, gy)["cls"] == wm.JET_PFJ


def test_a_warm_cyclonic_max_beside_only_the_middle_step_is_still_dropped(
        monkeypatch):
    """The same low with a 330-K tropopause (the Virginia cutoff, 27 Sep
    2026 00Z): the break beside the core is the subtropical one, so this is
    a demoted STJ max -- dropped, not reclassed (Evan, 2026-09-21)."""
    gx, gy, hgt, u, v, t500, theta = _quebec(330.0)
    jca, log = _analyse(monkeypatch, gx, gy, hgt, u, v, t500, theta)
    assert _core_at_max(jca, gx, gy) is None
    assert "PFJ seed in subtropical air" in log and "no polar step" in log
    assert [wm.JET_CLASS_NAMES[c["cls"]] for c in jca["cores"]] == ["STJ"]


def test_a_cutoffs_polar_jet_is_not_vetoed_by_an_stj_poleward_of_it():
    """26 Sep 2024: the 111-kt max round the Ohio Valley cutoff (37.9N
    85.8W) against a 53-kt ridge "STJ" at 48.7N 100.5W, 14.7 deg of
    longitude away. The ordering rule is for a demoted STJ cell wearing the
    PFJ label; with the cutoff's polar dome beside the core it stands down,
    and without it the rule holds as before."""
    gx, gy = _mesh(-110.0, -70.0, 25.0, 56.0)
    r_core = np.hypot((gx + 88.0) * np.cos(np.deg2rad(38.0)), gy - 38.0)
    r_dome = np.hypot((gx + 88.0) * np.cos(np.deg2rad(41.5)), gy - 41.5)
    cyc = np.where(r_core <= 4.0, 1.0 / 1000e3, 0.0)
    middle = np.where(r_core <= 3.0, 330.0, 350.0)
    cutoff = np.where(r_dome <= 1.5, 315.0, middle)
    t500 = np.full(gx.shape, -12.0)
    maxes = [(-100.0, 48.5, 70.0), (-88.0, 38.0, 110.0)]
    kept = _cores(gx, gy, maxes, cutoff, t500, cyc=cyc)
    vetoed = _cores(gx, gy, maxes, middle, t500, cyc=cyc)
    assert sorted((wm.JET_CLASS_NAMES[c['cls']], round(c['lat']))
                  for c in kept) == [('PFJ', 38), ('STJ', 48)]
    assert [(wm.JET_CLASS_NAMES[c['cls']], round(c['lat']))
            for c in vetoed] == [('STJ', 48)]


# ---- the stroke: no one-degree round trips ------------------------------

def test_a_short_round_trip_into_another_class_is_smoothed_away():
    """The 27 Sep STJ read yellow for 1-2 deg where it bent cyclonically
    through the anticyclonic gate. A change that STAYS changed is kept, and
    so are the line's first and last runs."""
    lat = 45.0
    segs = [np.array([[x, lat], [x + 0.25, lat]])
            for x in np.arange(-60.0, -40.0, 0.25)]           # 80 x 0.25 deg
    stj, pfj = 0.0, -20.0
    vals = np.full(len(segs), stj)
    vals[20:24] = pfj                    # ~0.7 deg of PFJ inside the STJ
    vals[40:56] = pfj                    # ~2.8 deg: long enough to be real
    vals[:3] = pfj                       # the line STARTS in other air
    out = wm._absorb_short_class_runs(segs, vals)
    assert (out[20:24] == stj).all()
    assert (out[40:56] == pfj).all()
    assert (out[:3] == pfj).all()
