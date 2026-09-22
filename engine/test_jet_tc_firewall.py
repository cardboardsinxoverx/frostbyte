"""The jet firewall is for TROPICAL CYCLONES, not for every closed low.

THE BUG THIS PINS.

weather_maps.detect_closed_low_zone finds closed lows (a closed height
minimum with a strongly cyclonic vorticity core) and used to cast a 6-degree
no-jet disc around every one of them. At 300 hPa almost all of those are
cold-core synoptic lows. On the 18 Sep 2026 world frame it returned 24
centres: one tropical cyclone (Dujuan) and 23 ordinary lows from 29N to 84N.
The Aleutian low at 54.5N 176.2W sat 6 degrees north of the strongest jet in
the hemisphere, and the 148-kt North Pacific core lost its axis, its streaks
and its hatched jet max for a stretch south of the low -- the core itself was
REJECTED as "TC / closed vortex".

The firewall exists to keep the jet analysis off a tropical cyclone's OWN
circulation. A cold-core low beside a jet is where the jet is strongest. So
the detector now keeps a low only when its 500-hPa core is WARM and it sits
equatorward of TC_ZONE_LAT_MAX_DEG. These tests hold both halves: the
hurricane is still walled off, and the Aleutian low is not.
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

import matplotlib

matplotlib.use("Agg")

import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402

import weather_maps as wm                                     # noqa: E402

KT = 1.943844
G = 9.80665
OMEGA = 7.2921e-5


@pytest.fixture
def frame():
    """detect_closed_low_zone reads the module-global EXTENT for its edge
    margin; point it at the test's grid and put it back."""
    old = list(wm.EXTENT)

    def _set(gx, gy):
        wm.EXTENT[:] = [float(gx.min()), float(gx.max()),
                        float(gy.min()), float(gy.max())]
    yield _set
    wm.EXTENT[:] = old


def _mesh(lon0, lon1, lat0, lat1, d=0.25):
    lon = np.arange(lon0, lon1 + d / 2, d)
    lat = np.arange(lat0, lat1 + d / 2, d)
    return np.meshgrid(lon, lat)


def _dist(gx, gy, clon, clat):
    return np.hypot((gx - clon + 180.0) % 360.0 - 180.0, gy - clat)


def _vortex(gx, gy, clon, clat, vmax_kt, rmw_deg, depth_m, width_deg):
    """A cyclone: tangential wind peaking `vmax_kt` at `rmw_deg`, turning the
    CYCLONIC way for its hemisphere, over a gaussian height depression.
    Returns (u, v) in m/s and the height perturbation in m."""
    dx = ((gx - clon + 180.0) % 360.0 - 180.0) * np.cos(np.deg2rad(clat))
    dy = gy - clat
    r = np.hypot(dx, dy)
    s = r / rmw_deg
    vt = (vmax_kt / KT) * s * np.exp(0.5 * (1.0 - s ** 2))
    rr = np.maximum(r, 1e-9)
    sgn = 1.0 if clat >= 0 else -1.0          # CCW north, CW south
    u = -sgn * vt * dy / rr
    v = sgn * vt * dx / rr
    dz = -depth_m * np.exp(-((_dist(gx, gy, clon, clat) / width_deg) ** 2))
    return u, v, dz


def _blob(gx, gy, clon, clat, amp_k, width_deg):
    return amp_k * np.exp(-((_dist(gx, gy, clon, clat) / width_deg) ** 2))


def _zonal_jet(gy, lat0, peak_kt, half_deg, z0=9400.0):
    """A westerly jet and the height field that balances it geostrophically
    (so gradient_wind_speed_factor sees a sane pair)."""
    lat = gy[:, 0]
    u1 = (peak_kt / KT) * np.exp(-(((lat - lat0) / half_deg) ** 2))
    f = 2.0 * OMEGA * np.sin(np.deg2rad(lat))
    dzdy = -f * u1 / G                                    # m per m
    dy_m = np.gradient(lat) * 111320.0
    z1 = z0 + np.cumsum(dzdy * dy_m)
    return (np.repeat(u1[:, None], gy.shape[1], axis=1),
            np.repeat(z1[:, None], gy.shape[1], axis=1))


def _hurricane(clon=-60.0, clat=20.0, box=(-85.0, -35.0, 5.0, 40.0),
               core_k=5.0):
    gx, gy = _mesh(*box)
    u, v, dz = _vortex(gx, gy, clon, clat, 80.0, 1.0, 70.0, 1.5)
    t500 = 273.15 - 6.0 - 0.15 * (np.abs(gy) - 20.0) \
        + _blob(gx, gy, clon, clat, core_k, 1.5)
    return gx, gy, 9660.0 + dz, u, v, t500


def _aleutian(low=(-150.0, 53.5), jet_lat=48.5, box=(-178.0, -115.0, 30.0, 70.0)):
    """The 18 Sep case in miniature: a deep COLD-core low five degrees north
    of a 140-kt jet, its own circulation adding to the westerlies on its
    south side -- which is why the jet max is where it is. (Slid east of the
    real one so the frame stays clear of the dateline: the crest walk wants
    signed longitudes on a bounded grid, and no adapter hands it others.)"""
    gx, gy = _mesh(*box)
    clon = low[0]
    uj, zj = _zonal_jet(gy, jet_lat, 125.0, 3.5)
    # a streak on the jet, due south of the low
    uj = uj * (1.0 + 0.12 * np.exp(-(((gx - clon) / 12.0) ** 2)))
    ul, vl, dz = _vortex(gx, gy, clon, low[1], 45.0, 2.5, 220.0, 2.5)
    t500 = 273.15 - 24.0 - 0.5 * (gy - 45.0) + _blob(gx, gy, clon, low[1], -7.0, 3.0)
    return gx, gy, zj + dz, uj + ul, vl, t500, clon


# --------------------------------------------------------------------------
# the detector
# --------------------------------------------------------------------------

def test_a_warm_core_tropical_cyclone_is_still_firewalled(frame):
    gx, gy, hgt, u, v, t500 = _hurricane()
    frame(gx, gy)
    lows = []
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v,
                                              temp_500=t500, census=lows)
    assert len(centres) == 1, centres
    clon, clat = centres[0]
    assert abs(clon + 60.0) <= 0.5 and abs(clat - 20.0) <= 0.5
    assert lows[0]["firewalled"] and lows[0]["why"] == "warm core"
    assert lows[0]["warm_core_k"] > 2.0
    # the zone is the 6-degree disc it has always been
    d = _dist(gx, gy, clon, clat)
    assert zone[d <= 5.9].all() and not zone[d >= 6.1].any()


def test_a_cold_core_low_casts_no_zone_at_all(frame):
    """Same kinematics test passed, same latitude band -- only the core
    differs, and the core is what makes it a synoptic low."""
    gx, gy, hgt, u, v, _ = _hurricane(clat=35.0, box=(-85.0, -35.0, 15.0, 55.0))
    t500 = 273.15 - 18.0 + _blob(gx, gy, -60.0, 35.0, -6.0, 3.0)
    frame(gx, gy)
    lows = []
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v,
                                              temp_500=t500, census=lows)
    assert len(lows) == 1, "the closed-low test itself must still find it"
    assert not lows[0]["firewalled"] and lows[0]["why"] == "cold core"
    assert lows[0]["warm_core_k"] < -2.0
    assert centres == [] and not zone.any()


def test_the_bar_is_on_the_warm_side_of_zero(frame):
    """A neutral core is not a hurricane. The measured gap runs from -1.1 K
    (the warmest low that had a jet beside it) to +2.7 K (Dujuan)."""
    assert 0.0 < wm.TC_WARM_CORE_MIN_K <= 1.5
    gx, gy, hgt, u, v, t500 = _hurricane(core_k=0.0)
    frame(gx, gy)
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v, temp_500=t500)
    assert centres == [] and not zone.any()


def test_a_warm_wrinkle_poleward_of_the_band_is_not_a_hurricane(frame):
    assert 40.0 <= wm.TC_ZONE_LAT_MAX_DEG <= 55.0
    gx, gy, hgt, u, v, t500 = _hurricane(clat=62.0,
                                         box=(-85.0, -35.0, 45.0, 80.0))
    frame(gx, gy)
    lows = []
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v,
                                              temp_500=t500, census=lows)
    assert lows and lows[0]["warm_core_k"] > 2.0, "the fixture lost its core"
    assert not lows[0]["firewalled"] and "poleward" in lows[0]["why"]
    assert centres == [] and not zone.any()


def test_without_a_temperature_the_latitude_band_decides(frame):
    """The legacy no-classification branch has no T500. Inside the band a
    closed low keeps the benefit of the doubt it always had; poleward of it
    nothing is a tropical cyclone, temperature or no temperature."""
    gx, gy, hgt, u, v, _ = _hurricane(clat=28.0, box=(-85.0, -35.0, 10.0, 48.0))
    frame(gx, gy)
    lows = []
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v, census=lows)
    assert len(centres) == 1 and zone.any()
    assert lows[0]["warm_core_k"] is None and lows[0]["firewalled"]

    gx, gy, hgt, u, v, _ = _hurricane(clat=62.0, box=(-85.0, -35.0, 45.0, 80.0))
    frame(gx, gy)
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v)
    assert centres == [] and not zone.any()


def test_a_mis_shaped_temperature_is_no_temperature(frame):
    gx, gy, hgt, u, v, t500 = _hurricane()
    frame(gx, gy)
    lows = []
    wm.detect_closed_low_zone(gx, gy, hgt, u, v, temp_500=t500[::2, ::2],
                              census=lows)
    assert lows[0]["warm_core_k"] is None and lows[0]["firewalled"]


def test_a_southern_hemisphere_cyclone_is_seen_on_a_frame_with_raw_vorticity(frame):
    """Raw zeta is NEGATIVE in an SH cyclone. A world frame runs the engine's
    unpatched compute_vorticity, so before this it could not see one."""
    assert wm.compute_vorticity is wm._RAW_COMPUTE_VORTICITY, \
        "another test left compute_vorticity patched"
    gx, gy, hgt, u, v, t500 = _hurricane(clon=60.0, clat=-18.0,
                                         box=(35.0, 85.0, -40.0, 10.0))
    frame(gx, gy)
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v, temp_500=t500)
    assert len(centres) == 1 and abs(centres[0][1] + 18.0) <= 0.5
    assert zone.any()


def test_an_adapters_cyclonic_positive_patch_is_not_flipped_twice(frame, monkeypatch):
    """The SH adapters (and the Antarctic disc, around this very call)
    re-point compute_vorticity at a cyclonic-positive wrapper. The detector
    must leave THAT sign alone."""
    raw = wm._RAW_COMPUTE_VORTICITY
    monkeypatch.setattr(wm, "compute_vorticity",
                        lambda uu, vv, la, lo: -raw(uu, vv, la, lo))
    gx, gy, hgt, u, v, t500 = _hurricane(clon=60.0, clat=-18.0,
                                         box=(35.0, 85.0, -40.0, -2.0))
    frame(gx, gy)
    zone, centres = wm.detect_closed_low_zone(gx, gy, hgt, u, v, temp_500=t500)
    assert len(centres) == 1 and zone.any()


def test_the_zone_crosses_the_dateline(frame):
    """The old zone was an index-space distance transform and stopped at the
    grid's seam: a typhoon at 178E lost the half of its disc east of 180."""
    gx, gy = _mesh(-180.0, 179.75, 0.0, 40.0)
    u, v, dz = _vortex(gx, gy, 178.0, 18.0, 80.0, 1.0, 70.0, 1.5)
    t500 = 273.15 - 6.0 + _blob(gx, gy, 178.0, 18.0, 5.0, 1.5)
    frame(gx, gy)
    zone, centres = wm.detect_closed_low_zone(gx, gy, 9660.0 + dz, u, v,
                                              temp_500=t500)
    assert len(centres) == 1
    j_west = int(np.argmin(np.abs(gx[0] - (-178.5))))       # 3.5 deg east of it
    i = int(np.argmin(np.abs(gy[:, 0] - 18.0)))
    assert zone[i, j_west], "the zone stopped at the dateline"


# --------------------------------------------------------------------------
# through the seam: the jet beside a cold low, and the ring of a hurricane
# --------------------------------------------------------------------------

def _analyse(gx, gy, hgt, u, v, t500, level=30000):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        jca = wm.jet_core_analysis(gx, gy, hgt, u, v, t500, level)
    return jca, buf.getvalue()


def test_the_jet_south_of_a_cold_low_keeps_its_core_streaks_and_axis(frame):
    gx, gy, hgt, u, v, t500, clon = _aleutian()
    frame(gx, gy)
    jca, log = _analyse(gx, gy, hgt, u, v, t500)

    lows = jca["closed_lows"]
    assert len(lows) == 1 and not lows[0]["firewalled"], lows
    assert jca["tc_centres"] == [] and not jca["tc_zone"].any()
    assert "a synoptic low" in log and "tropical cyclone" not in log

    # the fixture is the bug: the jet max sits INSIDE the disc the old
    # detector cast, so under the old logic it was masked and rejected
    wk = jca["wind_kts"]
    i, j = np.unravel_index(int(np.argmax(wk)), wk.shape)
    assert wk[i, j] >= 130.0
    assert _dist(gx, gy, lows[0]["lon"], lows[0]["lat"])[i, j] < 6.0

    # ...and now it is a core,
    near = [c for c in jca["cores"]
            if np.hypot(c["lon"] - gx[i, j], c["lat"] - gy[i, j]) <= 1.0]
    assert near, "the jet max beside the low seeded no core"
    assert "[TC / closed vortex]" not in log
    assert "[TC outflow channel]" not in log

    # its streak field is whole (the ovals are cut from the same field),
    jet = wk >= 100.0
    assert np.isfinite(jca["streak_base"][jet]).all()
    assert not jca["vortex_cell"][jet].any()

    # and the axis runs the length of the jet, past the low, in one piece
    keep = (wk >= 0.85 * 60.0) & ~jca["vortex_cell"]
    lines = wm.trace_jet_ridges(gx, gy, wk, u, v, keep, near[:1])
    assert len(lines) == 1
    pts = lines[0]["pts"]
    assert pts[:, 0].min() < clon - 15.0 and pts[:, 0].max() > clon + 15.0, \
        "the axis was cut beside the low"


def test_a_hurricanes_own_ring_is_still_not_a_jet(frame):
    """100 kt of wind at 300 hPa, and none of it is a jet."""
    gx, gy, hgt, u, v, t500 = _hurricane()
    u, v, _ = _vortex(gx, gy, -60.0, 20.0, 100.0, 1.0, 0.0, 1.0)
    frame(gx, gy)
    jca, log = _analyse(gx, gy, hgt, u, v, t500)
    assert len(jca["tc_centres"]) == 1
    assert "tropical cyclone" in log and "suppressed within 6" in log
    d = _dist(gx, gy, *jca["tc_centres"][0])
    assert jca["vortex_cell"][d <= 5.9].all()
    assert not np.isfinite(jca["streak_base"][d <= 5.9]).any()
    assert not [c for c in jca["cores"]
                if np.hypot(c["lon"] + 60.0, c["lat"] - 20.0) <= 6.0]


def test_the_turning_radius_term_still_flags_a_vortex_ring_of_either_kind():
    """The geometric half of the firewall is blind to warm core or cold, on
    purpose, and it must not touch a straight jet."""
    gx, gy = _mesh(-75.0, -45.0, 8.0, 32.0, d=0.1)
    u, v, _ = _vortex(gx, gy, -60.0, 20.0, 100.0, 0.5, 0.0, 1.0)
    wk = np.hypot(u, v) * KT
    cyc = wm.compute_cyclonic_curvature(u, v, gy, gx)
    none = np.zeros(gx.shape, dtype=bool)
    cell = wm.jet_vortex_cell(none, cyc, wk)
    r = _dist(gx, gy, -60.0, 20.0)
    ring = (r >= 0.5) & (r <= 2.0) & (wk >= wm.TC_CURV_MIN_KT)
    assert ring.any() and cell[ring].all()

    gx, gy = _mesh(-130.0, -60.0, 25.0, 65.0)
    uj, _z = _zonal_jet(gy, 45.0, 140.0, 4.0)
    cyc = wm.compute_cyclonic_curvature(uj, np.zeros_like(uj), gy, gx)
    assert not wm.jet_vortex_cell(np.zeros(gx.shape, bool), cyc, uj * KT).any()

    zone = np.zeros(gx.shape, dtype=bool)
    zone[10:20, 10:20] = True
    assert wm.jet_vortex_cell(zone, cyc, uj * KT)[10:20, 10:20].all()


# --------------------------------------------------------------------------
# the polar discs build the same firewall, from the same body
# --------------------------------------------------------------------------

@pytest.mark.parametrize("modname", ["arctic_polar", "antarctica_polar"])
def test_the_polar_discs_share_the_engines_firewall(modname):
    """They call the detector directly. A private copy of the vortex mask, or
    a call that forgets the temperature, is the old bug back on the disc --
    where EVERY closed low is a polar one."""
    import importlib
    import inspect
    src = inspect.getsource(importlib.import_module(modname).render_jet300)
    assert "jet_vortex_cell(" in src
    assert "TC_CURV_RADIUS_M" not in src, "a private copy of the vortex mask"
    call = src[src.index("detect_closed_low_zone("):]
    call = call[:call.index(")") + 1]
    assert "temp_500=" in call, "the disc's detector is blind to the core"
    assert src.index("t500_c = np.asarray") < src.index("detect_closed_low_zone("), \
        "the temperature has to be read before the detector runs"
