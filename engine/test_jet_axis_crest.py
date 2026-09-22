"""The jet axis is the CREST of maximum wind, through the jet maxima.

THE BUG THIS PINS.

An axis used to be a streamline seeded at a jet max. Air flows THROUGH a jet
streak -- in one flank, out the other -- so the trajectory through a maximum
peels off the core and spends most of its length on the jet's shoulder. On
the 18 Sep 2026 world frame the axis "of" the 125-kt Atlantic max ran
upstream along the south EDGE of the Canadian jet, 4-6 degrees off its
122-kt core, and the 122-kt max's own line stopped at its star.

Evan: "the jet axis line should always pass through the hatched jet max. it
should also be placed along the axis of the strongest winds.... not placed
randomly like it is here".

So weather_maps.trace_jet_ridges walks the crest of the isotach field and
pins every line exactly through its maxima. These tests hold it to both
halves of that sentence.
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
import matplotlib

matplotlib.use("Agg")

import cartopy.crs as ccrs                                    # noqa: E402
import numpy as np                                            # noqa: E402
from matplotlib.figure import Figure                          # noqa: E402

import weather_maps as wm                                     # noqa: E402


def _band(lon, lat, lat0=45.0, tilt_deg=0.0, peak=80.0, streak=None):
    """A zonal jet: a gaussian speed band on `lat0`, with the WIND turned
    `tilt_deg` off the band -- the flow crosses the isotachs, the way it
    does in every real entrance and exit region. `streak` = (lon, amp)
    adds a wind max along it."""
    gx, gy = np.meshgrid(lon, lat)
    spd = 40.0 + peak * np.exp(-(((gy - lat0) / 4.0) ** 2))
    if streak:
        spd = spd * (1.0 + streak[1] * np.exp(-(((gx - streak[0]) / 10.0) ** 2)))
    a = np.deg2rad(tilt_deg)
    return gx, gy, spd, spd * np.cos(a), spd * np.sin(a)


def _core(lon, lat, kt=120.0, cls=None, seed=True):
    return {"lon": float(lon), "lat": float(lat), "kt": float(kt),
            "cls": wm.JET_PFJ if cls is None else cls,
            "superposed": False, "seed": seed}


def _off(pts, c):
    """How far (deg) core `c` sits from the nearest VERTEX of a line."""
    pts = np.asarray(pts)
    dl = ((pts[:, 0] - c["lon"] + 180.0) % 360.0 - 180.0) \
        * np.cos(np.deg2rad(c["lat"]))
    return float(np.min(np.hypot(dl, pts[:, 1] - c["lat"])))


LON = np.arange(-130.0, -59.5, 0.5)
LAT = np.arange(25.0, 65.5, 0.5)


def test_the_axis_rides_the_crest_not_the_trajectory():
    """Wind 20 deg off the band. The streamline through the max climbs out
    of the jet within a dozen degrees of longitude; the AXIS is the line of
    maximum wind, and that stays on 45 N from one edge of the jet to the
    other."""
    gx, gy, spd, u, v = _band(LON, LAT, tilt_deg=20.0, streak=(-95.0, 0.15))
    lines = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0,
                                [_core(-95.0, 45.0)])
    assert len(lines) == 1
    pts = lines[0]["pts"]
    assert np.abs(pts[:, 1] - 45.0).max() < 0.6, \
        "the axis left the crest of the wind"
    assert pts[:, 0].max() - pts[:, 0].min() > 55.0, \
        "the axis stopped short of the jet it belongs to"


def test_points_run_upstream_to_downstream_and_the_arrow_is_downstream():
    gx, gy, spd, u, v = _band(LON, LAT, streak=(-95.0, 0.15))
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0,
                             [_core(-95.0, 45.0)])[0]
    assert ln["arrow"], "a jet that ends as itself lost its arrow"
    assert ln["pts"][0, 0] < ln["pts"][-1, 0], "westerlies run west to east"
    # ...and in easterlies the same line is walked the other way
    ln = wm.trace_jet_ridges(gx, gy, spd, -u, v, spd >= 60.0,
                             [_core(-95.0, 45.0)])[0]
    assert ln["pts"][0, 0] > ln["pts"][-1, 0]


def test_every_max_is_ON_the_line_exactly():
    """Cores are maxima of the RAW wind and the crest is walked on a smoothed
    field, so left alone the line passes a fraction of a degree off its own
    star -- and a secondary max may sit a degree off its jet's crest. The
    pin warps the line through each of them: a vertex lands ON the max."""
    gx, gy, spd, u, v = _band(LON, LAT)
    cores = [_core(-95.0, 45.4, 126.0),
             _core(-80.0, 44.2, 118.0, seed=False),
             _core(-112.0, 45.9, 110.0, seed=False)]
    lines = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0, cores)
    assert len(lines) == 1, "three maxima on one jet drew %d axes" % len(lines)
    for c in cores:
        assert _off(lines[0]["pts"], c) < 1e-6, \
            "the axis misses the %.0f-kt max by %.2f deg" % (
                c["kt"], _off(lines[0]["pts"], c))


def test_the_pin_bends_the_line_it_does_not_kink_it():
    gx, gy, spd, u, v = _band(LON, LAT)
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0,
                             [_core(-95.0, 46.0)])[0]
    d = np.diff(ln["pts"], axis=0)
    hdg = np.degrees(np.arctan2(d[:, 1], d[:, 0] * np.cos(np.deg2rad(45.0))))
    assert np.abs(np.diff(hdg)).max() < 12.0, "a pin put a corner in the axis"


def test_a_max_by_the_end_of_the_line_IS_the_end():
    """A line that runs a step past its star and hooks back reads as a
    mistake; the star becomes the end of the line."""
    gx, gy, spd, u, v = _band(LON, LAT)
    keep = (spd >= 60.0) & (gx <= -90.0)          # the jet ends at 90 W
    c = _core(-90.5, 45.3)
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, keep, [c])[0]
    assert np.allclose(ln["pts"][-1], [c["lon"], c["lat"]], atol=1e-6)
    assert ln["pts"][:, 0].max() <= -90.5 + 1e-6


def test_the_axis_ends_where_the_jet_does():
    gx, gy, spd, u, v = _band(LON, LAT)
    keep = (spd >= 60.0) & (gx >= -110.0) & (gx <= -80.0)
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, keep, [_core(-95.0, 45.0)])[0]
    assert ln["pts"][:, 0].min() >= -110.5 and ln["pts"][:, 0].max() <= -79.5


def test_a_stronger_jet_alongside_does_not_capture_the_axis():
    """The crest climbed is the NEAREST one. A 150-kt jet five degrees north
    must not pull the 100-kt jet's axis off its own maximum."""
    gx, gy = np.meshgrid(LON, LAT)
    spd = (30.0 + 70.0 * np.exp(-(((gy - 42.0) / 2.0) ** 2))
           + 120.0 * np.exp(-(((gy - 50.0) / 2.0) ** 2)))
    lines = wm.trace_jet_ridges(gx, gy, spd, spd, np.zeros_like(spd),
                                spd >= 60.0,
                                [_core(-95.0, 50.0, 150.0),
                                 _core(-95.0, 42.0, 100.0, wm.JET_STJ)])
    assert len(lines) == 2, "parallel jets must each keep an axis"
    lats = sorted(float(np.median(ln["pts"][:, 1])) for ln in lines)
    assert abs(lats[0] - 42.0) < 0.5 and abs(lats[1] - 50.0) < 0.5


def test_a_bump_is_not_a_jet():
    """A free-standing scrap of crest shorter than JET_AXIS_MIN_LEN_DEG draws
    nothing: the star stays, a two-degree tick through it says nothing."""
    gx, gy = np.meshgrid(LON, LAT)
    spd = 40.0 + 60.0 * np.exp(-(((gx + 95.0) / 0.8) ** 2
                                 + ((gy - 45.0) / 0.8) ** 2))
    lines = wm.trace_jet_ridges(gx, gy, spd, spd, np.zeros_like(spd),
                                spd >= 60.0, [_core(-95.0, 45.0, 100.0)])
    assert lines == []


def _ring_world():
    """The blend's world grid in miniature: seam columns carried twice."""
    lon = np.arange(-181.0, 181.0, 0.5)           # 724 columns, 360.5+ deg
    lat = np.arange(20.0, 70.5, 0.5)
    return _band(lon, lat, streak=(178.0, 0.2))


def test_a_jet_crosses_the_dateline_as_one_line():
    gx, gy, spd, u, v = _ring_world()
    keep = (spd >= 60.0) & ((gx >= 140.0) | (gx <= -140.0))
    lines = wm.trace_jet_ridges(gx, gy, spd, u, v, keep, [_core(178.0, 45.0)])
    assert len(lines) == 1
    lon = lines[0]["pts"][:, 0]
    assert (lon > 150.0).any() and (lon < -150.0).any(), \
        "the axis stopped at the seam of the grid"
    assert np.all((lon >= -180.0) & (lon <= 180.0))


def test_a_circumpolar_jet_closes_once_and_is_not_drawn_twice():
    gx, gy, spd, u, v = _ring_world()
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0,
                             [_core(178.0, 45.0)])[0]
    n = len(ln["pts"])
    full = 360.0 * np.cos(np.deg2rad(45.0)) / 0.5   # steps round the ring
    assert 0.9 * full < n < 1.1 * full, "%d vertices round a %d-step ring" % (
        n, full)


def test_the_dateline_split_ends_each_piece_on_the_seam():
    pieces = wm._split_at_dateline([[178.0, 45.0], [179.5, 45.5],
                                    [-179.5, 46.5], [-178.0, 47.0]])
    assert len(pieces) == 2
    assert np.allclose(pieces[0][-1], [180.0, 46.0])
    assert np.allclose(pieces[1][0], [-180.0, 46.0])
    assert len(wm._split_at_dateline([[10.0, 1.0], [11.0, 1.0]])) == 1


def test_a_flat_map_never_strokes_the_crossing_back_across_the_chart():
    gx, gy, spd, u, v = _ring_world()
    ln = wm.trace_jet_ridges(gx, gy, spd, u, v, spd >= 60.0,
                             [_core(178.0, 45.0)])[0]
    ax = Figure().add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent([-180, 180, 20, 70], ccrs.PlateCarree())
    cmap = matplotlib.colors.ListedColormap(["#000000", "#ffffff"])
    norm = matplotlib.colors.BoundaryNorm([-1, 0, 1], cmap.N)
    segs, vals = wm.draw_jet_axis_line(ax, ln["pts"], gx, gy,
                                       np.zeros_like(spd), spd / 30.0,
                                       cmap, norm)
    assert len(segs) == len(vals) > 0
    assert max(abs(s[1, 0] - s[0, 0]) for s in segs) < 2.0


def _jet_world(nx=361, ny=171):
    """test_meso_global's synthetic planet, with a wind max on its jet."""
    lon = np.linspace(-180.0, 180.0, nx)
    lat = np.linspace(-85.0, 85.0, ny)
    gx, gy = np.meshgrid(lon, lat)
    u = 60.0 * np.exp(-(((gy - 45.0) / 6.0) ** 2)) \
        * (1.0 + 0.2 * np.exp(-(((gx + 60.0) / 25.0) ** 2)))
    return gx, gy, 9600.0 - 8.0 * gy, u, np.zeros_like(gx), \
        np.full(gx.shape, 273.15 - 25.0)


def test_the_world_views_axes_pass_through_the_world_views_stars():
    """End to end through the seam both renderers share: every star the
    globe is handed lies on an axis the globe is handed."""
    import fb_meso_global as g
    gx, gy, hgt, u, v, t500 = _jet_world()
    jca = wm.jet_core_analysis(gx, gy, hgt, u, v, t500, 30000)
    assert jca["cores"], "the synthetic jet seeded no cores"
    old = list(wm.EXTENT)
    wm.EXTENT[:] = [-180.0, 180.0, -85.0, 85.0]
    try:
        runs = g._trace_axes(gx, gy, jca)
    finally:
        wm.EXTENT[:] = old
    assert runs and sum(1 for r in runs if r["arrow"]) >= 1
    allp = np.vstack([np.asarray(r["pts"]) for r in runs])
    for c in jca["cores"]:
        assert _off(allp, c) < 1e-6, "a star is off its axis by %.2f deg" % (
            _off(allp, c))
    for r in runs:
        assert np.abs(np.diff(np.asarray(r["pts"])[:, 0])).max() < 180.0, \
            "a run strokes across the dateline"


def test_the_chart_draws_axes_without_a_streamplot():
    """streamplot was the streamline tracer. Neither the shared body nor the
    polar discs may grow it back."""
    import inspect
    import arctic_polar
    import antarctica_polar
    assert "streamplot(" not in inspect.getsource(wm.trace_jet_axes)
    assert "trace_jet_ridges(" in inspect.getsource(wm.trace_jet_axes)
    for mod in (arctic_polar, antarctica_polar):
        src = inspect.getsource(mod.render_jet300)
        assert "streamplot(" not in src, mod.__name__
        assert "trace_jet_ridges(" in src, mod.__name__
