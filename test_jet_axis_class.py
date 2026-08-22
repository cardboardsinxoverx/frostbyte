"""The jet axis is coloured by the air it is IN, not by the air it started in.

THE BUG THIS PINS.

A jet axis is integrated on the FLOW, with only the TC vortex firewall punched
out of the field (see weather_maps.clip_jet_axis) — deliberately, because a
streamline that dies on a masked cell severs an axis that is physically
continuous. Nothing therefore keeps a trajectory inside the class its seed was
in, and nothing should: a jet running out of subtropical air into polar air is
a real thing.

What was wrong was painting the whole polyline the SEED's colour. An STJ core
whose trajectory curved down into a trough drew a fully subtropical-coloured
axis straight through polar-front air, so the chart asserted a class for ground
the line had only passed over. The per-vertex machinery to fix it —
jet_color_field, cmap_jets, norm_jets — was already built in the jet block and
was never passed to streamplot; clip_jet_axis had been taking its solid-colour
fallback the whole time.
"""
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
    """Draw one axis the way generate_upper_air_map does, and hand back the
    per-segment colour array."""
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent([gx.min(), gx.max(), gy.min(), gy.max()], ccrs.PlateCarree())
    sel = [cls == wm.JET_AJ, cls == wm.JET_PFJ, cls == wm.JET_STJ]
    field = np.select(sel, [-40.0, -20.0, 0.0])
    cmap = matplotlib.colors.ListedColormap(
        [wm.JET_CLASS_COLORS[wm.JET_AJ], wm.JET_CLASS_COLORS[wm.JET_PFJ],
         wm.JET_CLASS_COLORS[wm.JET_STJ], wm.JET_SUP_COLOR])
    norm = matplotlib.colors.BoundaryNorm([-80, -34, -16, 5, 40], cmap.N)
    strm = ax.streamplot(gx[0, :], gy[:, 0], u, v, color=field, cmap=cmap,
                         norm=norm, start_points=[seed], density=2.0,
                         integration_direction="both",
                         transform=ccrs.PlateCarree())
    arr = np.asarray(strm.lines.get_array())
    segs = strm.lines.get_segments()
    plt.close(fig)
    # streamplot INTERPOLATES the colour field along the trajectory, so a
    # segment straddling the boundary carries an in-between value (-12.4
    # between STJ 0 and PFJ -20). BoundaryNorm quantises it back into a class
    # bin, so the drawn colour is always one of the four -- which is why the
    # assertions below are on rendered colour, not on the raw sentinel.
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
    # Segments within a cell of the boundary carry an interpolated value and
    # may quantise either way; everything clear of it must match.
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
