"""The jet axis is coloured by the air it is IN, not by the air it started in.

THE BUG THIS PINS.

A jet axis follows its jet wherever the jet goes. Nothing keeps the line inside
the class its core was in, and nothing should: a jet running out of subtropical
air into polar air is a real thing.

What was wrong was painting the whole polyline the SEED's colour. An STJ core
whose axis curved down into a trough drew a fully subtropical-coloured axis
straight through polar-front air, so the chart asserted a class for ground the
line had only passed over. The per-vertex machinery to fix it — jet_color_field,
cmap_jets, norm_jets — was already built in the jet block and was never handed
to the line.

The axis was a streamplot trajectory when this was written; it is the crest of
maximum wind now (weather_maps.trace_jet_ridges, test_jet_axis_crest.py) and
is stroked by weather_maps.draw_jet_axis_line. The rule did not change, so
these tests now hold the new line to it — through the engine's own two
functions, not a copy of how the chart calls them.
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
import matplotlib.pyplot as plt                               # noqa: E402
import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402

import weather_maps as wm                                     # noqa: E402


@pytest.fixture
def grid():
    """A west-to-east jet on a plain lat/lon grid, and a class field that
    changes halfway across it."""
    lon = np.arange(-120.0, -70.0, 0.5)
    lat = np.arange(25.0, 55.0, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 60.0)          # straight zonal flow
    v = np.zeros(gx.shape)
    cls = np.where(gx < -95.0, wm.JET_STJ, wm.JET_PFJ).astype(np.uint8)
    return gx, gy, u, v, cls


def trace(gx, gy, u, v, cls, seed):
    """Trace and stroke one axis with the engine's own two functions -- the
    ones trace_jet_axes and the polar discs call -- and hand back the
    per-segment class sentinels."""
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent([gx.min(), gx.max(), gy.min(), gy.max()], ccrs.PlateCarree())
    sel = [cls == wm.JET_AJ, cls == wm.JET_PFJ, cls == wm.JET_STJ]
    field = np.select(sel, [-40.0, -20.0, 0.0])
    cmap = matplotlib.colors.ListedColormap(
        [wm.JET_CLASS_COLORS[wm.JET_AJ], wm.JET_CLASS_COLORS[wm.JET_PFJ],
         wm.JET_CLASS_COLORS[wm.JET_STJ], wm.JET_SUP_COLOR])
    norm = matplotlib.colors.BoundaryNorm([-80, -34, -16, 5, 40], cmap.N)
    spd = np.hypot(u, v)
    core = {"lon": seed[0], "lat": seed[1], "kt": 117.0, "cls": wm.JET_STJ,
            "superposed": False, "seed": True}
    line = wm.trace_jet_ridges(gx, gy, spd, u, v,
                               np.ones(gx.shape, dtype=bool), [core])[0]
    segs, arr = wm.draw_jet_axis_line(ax, line["pts"], gx, gy, field,
                                      spd / 30.0, cmap, norm)
    drawn = ax.collections[-1]
    assert len(drawn.get_segments()) == len(segs), "a segment went undrawn"
    plt.close(fig)
    # The sentinel is read at the NEAREST cell, never interpolated, so every
    # value is exactly one class's. The assertions below are still made on
    # the rendered colour: that is the thing a person sees.
    rgba = cmap(norm(arr))
    colours = [matplotlib.colors.to_hex(c).upper() for c in rgba]
    return arr, segs, colours


def test_an_axis_that_crosses_a_class_boundary_changes_colour(grid):
    """Seeded deep in the subtropical half, traced 'both' directions, the line
    runs on into the polar half — and says so."""
    gx, gy, u, v, cls = grid
    arr, segs, colours = trace(gx, gy, u, v, cls, seed=(-110.0, 40.0))
    assert len(arr) == len(segs), "colour array is not per-segment"
    assert set(colours) == {wm.JET_CLASS_COLORS[wm.JET_STJ].upper(),
                            wm.JET_CLASS_COLORS[wm.JET_PFJ].upper()}, \
        "the axis is one colour end to end — it did not re-classify"


def test_the_colour_follows_the_ground_not_the_seed(grid):
    """Each segment carries the sentinel of the cell it sits in."""
    gx, gy, u, v, cls = grid
    _arr, segs, colours = trace(gx, gy, u, v, cls, seed=(-110.0, 40.0))
    mid_lon = np.array([np.asarray(s)[:, 0].mean() for s in segs])
    stj = wm.JET_CLASS_COLORS[wm.JET_STJ].upper()
    pfj = wm.JET_CLASS_COLORS[wm.JET_PFJ].upper()
    want = np.where(mid_lon < -95.0, stj, pfj)        # STJ west, PFJ east
    # A segment straddling the boundary belongs to whichever cell its middle
    # rounds into; everything clear of it must match.
    clear = np.abs(mid_lon + 95.0) > 1.0
    got = np.array(colours)
    assert (got[clear] == want[clear]).all(), \
        "a segment is coloured for air it is not in"


def test_a_line_that_never_leaves_its_class_is_unchanged(grid):
    """The common case has to be untouched: one class in, one colour out."""
    gx, gy, u, v, cls = grid
    cls = np.full(cls.shape, wm.JET_STJ, dtype=np.uint8)
    _arr, _segs, colours = trace(gx, gy, u, v, cls, seed=(-110.0, 40.0))
    assert set(colours) == {wm.JET_CLASS_COLORS[wm.JET_STJ].upper()}


def test_the_end_arrow_takes_the_class_it_stands_on(grid):
    """The downstream end is the end most likely to have left the seed's
    class, so an arrowhead in the seed's colour would put the contradiction
    exactly where the eye goes first."""
    gx, gy, _u, _v, cls = grid
    east = [np.array([[-80.0, 40.0], [-79.5, 40.0]])]     # ends in PFJ air
    west = [np.array([[-115.0, 40.0], [-114.5, 40.0]])]   # ends in STJ air
    seed_colour = wm.JET_CLASS_COLORS[wm.JET_STJ]
    assert wm._class_color_at(east, gx, gy, cls, seed_colour) == \
        wm.JET_CLASS_COLORS[wm.JET_PFJ]
    assert wm._class_color_at(west, gx, gy, cls, seed_colour) == seed_colour


def test_the_sampler_never_raises(grid):
    """It runs inside the draw path; a bad point must fall back, not blow up
    a whole chart."""
    gx, gy, _u, _v, cls = grid
    fb = "#123456"
    assert wm._class_color_at([], gx, gy, cls, fb) == fb
    assert wm._class_color_at([np.array([[999.0, 999.0], [999.0, 999.0]])],
                              gx, gy, cls, fb) == fb
    assert wm._class_color_at([np.array([[-100.0, 40.0], [-99.5, 40.0]])],
                              gx, gy, None, fb) == fb


def test_the_arrow_wears_the_colour_of_the_line_it_caps(grid):
    """An axis traced from a SUPERPOSED core is magenta only where the
    superposition is. The arrow used to take the core's colour whole, so a
    line that ran a thousand km on into plain polar-front air ended in a
    magenta arrowhead on a PFJ-coloured tail."""
    cmap = matplotlib.colors.ListedColormap(
        [wm.JET_CLASS_COLORS[wm.JET_AJ], wm.JET_CLASS_COLORS[wm.JET_PFJ],
         wm.JET_CLASS_COLORS[wm.JET_STJ], wm.JET_SUP_COLOR])
    norm = matplotlib.colors.BoundaryNorm([-80, -34, -16, 5, 40], cmap.N)
    sup = wm.JET_SUP_COLOR
    # superposed at the core (+20), polar-front air (-20) at the end
    got = wm.jet_axis_end_color(np.array([20.0, 20.0, -20.0]), cmap, norm, sup)
    assert got.upper() == wm.JET_CLASS_COLORS[wm.JET_PFJ].upper()
    got = wm.jet_axis_end_color(np.array([-20.0, 20.0]), cmap, norm, "#123456")
    assert got.upper() == sup.upper()
    # nothing drawn, or a bad value: the caller's colour, never a raise
    assert wm.jet_axis_end_color(np.empty(0), cmap, norm, "#123456") == "#123456"
    assert wm.jet_axis_end_color(np.array([np.nan]), cmap, norm, "#123456") \
        == "#123456"
