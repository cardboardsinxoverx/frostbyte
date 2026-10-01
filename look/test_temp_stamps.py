"""fb_temp_stamps: the lattice, and the switch that gates it.

WHAT THESE PIN, and why each is worth a test.

THE LATTICE IS SNAPPED, not offset from the frame edge. That is the difference
between columns of numbers that sit under the graticule and columns that drift
against it by a different fraction on every sector, which reads as a bug even
though every number on it is right. It is also the property a rewrite would
most plausibly drop, because "start at the west edge and step" is the obvious
implementation and looks identical on a frame that happens to start on a whole
degree -- CONUS does. Hence a test on a deliberately RAGGED extent.

THE VALUE IS A READING OF THE GRID, not an interpolation and not a smoothing.
A stamp that disagrees with the fill under it is worse than no stamp: the whole
point of the number is to say what the colour is worth.

THE STAMPS YIELD. There are dozens of them and one city label, so a collision
is resolved by dropping the number, not by moving either. The wm wrapper is
what feeds the registry in, and it is the half most likely to rot -- the module
would go on working perfectly with `avoid` never populated, and the only symptom
would be numbers printed through city names on a finished chart.

THE SWITCH has to survive reset_engine(), for the reason test_boxology spells
out at length: the regional adapters call it on every run, and a name that
lands in _ENGINE_ABSENT comes back as a NameError inside a product's own except
-- a chart that silently does not render.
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

import fb_temp_stamps as ts                                   # noqa: E402
import weather_maps as wm                                     # noqa: E402


EXTENT = [-130.0, -60.0, 25.0, 55.0]          # CONUS: 70 deg -> a 5-deg lattice


def temp_field(extent=EXTENT, step=0.25, f=None):
    """A temperature grid. `f(gx, gy)` if given, else a plain N-S gradient."""
    lon = np.arange(extent[0], extent[1] + step, step)
    lat = np.arange(extent[2], extent[3] + step, step)
    gx, gy = np.meshgrid(lon, lat)
    return gx, gy, (f(gx, gy) if f else 100.0 - gy)


@pytest.fixture
def plate():
    """An axes on the suite's real plate. The density rules are measured in
    POINTS against the paper, so a 6.4-inch default figure is the one size
    where they cannot be told apart -- the type's own footprint floors every
    reserve and the column target never gets to lead."""
    fig = plt.figure(figsize=(18.0, 11.0))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, ccrs.PlateCarree())
    yield ax
    plt.close(fig)


@pytest.fixture
def axes():
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, ccrs.PlateCarree())
    yield ax
    plt.close(fig)


def placed(ax):
    """[(lon, lat, text), ...] actually stamped."""
    return [(t.get_position()[0], t.get_position()[1], t.get_text())
            for t in ax.texts]


# --------------------------------------------------------------------------
# The lattice
# --------------------------------------------------------------------------

def test_the_lattice_is_snapped_to_round_degrees_not_to_the_frame():
    """A ragged extent must still stamp on multiples of the step. Written
    against a frame whose edges are nowhere near whole degrees precisely
    because CONUS's are, and would hide an off-the-edge implementation."""
    ext = [-117.3, -72.8, 26.4, 48.9]
    gx, gy, t = temp_field(ext)
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent(ext, ccrs.PlateCarree())
    try:
        n = ts.stamp_temperatures(ax, gx, gy, t, extent=ext, step_deg=5.0)
        assert n
        for lon, lat, _ in placed(ax):
            assert abs(lon / 5.0 - round(lon / 5.0)) < 1e-6
            assert abs(lat / 5.0 - round(lat / 5.0)) < 1e-6
    finally:
        plt.close(fig)


def test_the_step_scales_to_the_domain_span():
    """One function has to behave at 70 degrees and at 4. The count is what
    holds roughly still, not the step."""
    conus = ts._step_for(70.0)
    georgia = ts._step_for(4.0)
    assert georgia < conus
    for span in (2.0, 4.0, 12.0, 70.0, 140.0):
        assert 6 <= span / ts._step_for(span) <= ts.TARGET_COLS


def test_no_stamp_lands_on_the_frame(axes):
    """The frame carries the graticule labels; the last half-degree is theirs."""
    gx, gy, t = temp_field()
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    for lon, lat, _ in placed(axes):
        assert EXTENT[0] < lon < EXTENT[1]
        assert EXTENT[2] < lat < EXTENT[3]
        assert min(lon - EXTENT[0], EXTENT[1] - lon,
                   lat - EXTENT[2], EXTENT[3] - lat) >= 3.0 - 1e-9


# --------------------------------------------------------------------------
# The numbers
# --------------------------------------------------------------------------

def test_the_number_is_the_field_under_it(axes):
    """100 - lat, so every stamp is checkable against its own position."""
    gx, gy, t = temp_field()
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    for _, lat, txt in placed(axes):
        assert int(txt.removesuffix('\u00b0F')) == round(100.0 - lat)


def test_a_field_of_holes_stamps_only_where_it_has_values(axes):
    """Masked water, a model's terrain cutout: a NaN cell gets no number rather
    than a nan printed on the map."""
    gx, gy, t = temp_field()
    t = np.where(gx < -95.0, np.nan, t)
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    assert all(lon >= -95.0 for lon, _, _ in placed(axes))
    assert all(txt.removesuffix('\u00b0F').lstrip('-').isdigit()
               for _, _, txt in placed(axes))


def test_the_units_are_the_callers(axes):
    """Surface is Fahrenheit and upper air is Celsius; the module converts
    neither -- it stamps the number it is handed and labels it with whatever
    unit the caller's fmt carries. A -40 handed in is a -40 stamped, and the
    one product that is in Celsius says so."""
    gx, gy, _ = temp_field()
    t = np.full(gx.shape, -40.0)
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    assert {txt for _, _, txt in placed(axes)} == {"-40\u00b0F"}
    _wipe(axes)
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT,
                                 fmt='{:.0f}\u00b0C')
    assert {txt for _, _, txt in placed(axes)} == {"-40\u00b0C"}


# --------------------------------------------------------------------------
# Yielding
# --------------------------------------------------------------------------

def test_a_stamp_on_a_city_drops_itself(axes):
    """Not nudged, dropped -- see the module docstring."""
    gx, gy, t = temp_field()
    free = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    taken = [(lon, lat) for lon, lat, _ in placed(axes)][:3]
    _wipe(axes)
    kept = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT, avoid=taken)
    assert kept == free - 3
    for lon, lat, _ in placed(axes):
        assert (lon, lat) not in taken


def _wipe(ax):
    for t in list(ax.texts):
        t.remove()


def test_the_text_test_measures_the_label_instead_of_guessing_a_radius(axes):
    """The bug this is here for: a radial keep-out cannot be right for both
    "DC" and "Oklahoma City", and the first cut printed "Oklah89a City" on a
    CONUS chart. Same anchor, same font -- the longer name must cost more
    stamps, which is only true if the box is measured."""
    gx, gy, t = temp_field()
    # The step is PINNED: this test is about the collision rule, and reading it
    # off TARGET_COLS made it fail the day that constant was tuned for density
    # -- on a coarse enough lattice one label removes nothing and the test says
    # the measuring is broken when only the spacing changed.
    step = dict(step_deg=2.0)
    free = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT, **step)
    assert free

    def with_label(text):
        _wipe(axes)
        axes.text(-100.0, 40.0, text, ha='center', va='center', fontsize=12,
                  transform=ccrs.PlateCarree())
        n = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT, **step)
        _wipe(axes)
        return n

    short = with_label("DC")
    long_name = with_label("Oklahoma City, Oklahoma")
    assert long_name < short < free


def test_the_engine_wrapper_feeds_the_label_registry(axes):
    """The half that rots silently: fb_temp_stamps works fine with `avoid`
    never populated, and the only symptom is numbers through city names."""
    gx, gy, t = temp_field()
    # The registry is module state and another product's test may have left
    # anchors in it -- clear it before measuring the free count.
    wm.reset_label_anchors()
    free = wm.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    town = [(lon, lat) for lon, lat, _ in placed(axes)][0]
    _wipe(axes)
    wm.reset_label_anchors()
    wm.register_label_anchors([town])
    try:
        assert wm.stamp_temperatures(axes, gx, gy, t, extent=EXTENT) == free - 1
        assert town not in [(lon, lat) for lon, lat, _ in placed(axes)]
    finally:
        wm.reset_label_anchors()


# --------------------------------------------------------------------------
# The ink: colour off the ramp, casing off the colour
# --------------------------------------------------------------------------

def _colors(ax):
    return [t.get_color() for t in ax.texts]


def test_each_number_takes_its_colour_from_its_own_value(axes):
    """The point of colouring them at all: a stamp matches its own place on
    the colorbar, the way draw_labeled_isotherms colours its inline labels."""
    import matplotlib.colors as mcolors
    cmap = plt.get_cmap('RdYlBu_r')
    norm = mcolors.Normalize(vmin=0.0, vmax=100.0)
    gx, gy, t = temp_field()
    assert ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT,
                                 cmap=cmap, norm=norm)
    for _, lat, txt in placed(axes):
        want = cmap(norm(100.0 - lat))[:3]
        got = [c for c in _colors(axes)][placed(axes).index(
            next(p for p in placed(axes) if p[1] == lat))]
        assert np.allclose(got, want, atol=1e-6)


def test_the_casing_is_always_black(axes):
    """A 91 coloured as 91 sits on fill that is also 91, so the casing carries
    all the contrast. It briefly flipped with the number's luminance -- better
    for contrast, worse for the map, which then looked like it carried two
    label families. One casing, every stamp, every value."""
    import matplotlib.colors as mcolors
    light = mcolors.ListedColormap(['#FFFF80'])       # pale yellow
    dark = mcolors.ListedColormap(['#101880'])        # deep blue
    norm = mcolors.Normalize(vmin=0.0, vmax=1.0)
    assert ts._ink(0.5, light, norm, 'white')[1] == 'black'
    assert ts._ink(0.5, dark, norm, 'white')[1] == 'black'
    # No ramp to hand -> the flat pair, unchanged.
    assert ts._ink(0.5, None, None, 'white') == ('white', ts.STAMP_STROKE)


def test_a_station_plot_is_text_the_stamps_can_see(axes):
    """metpy draws each corner of every station model as ONE TextCollection
    whose own get_text() is empty -- to the plain text test, no station plots
    at all, and the lattice stamped numbers straight onto them. Measured per
    station now, so a model's temperature keeps its ground."""
    from metpy.plots import StationPlot
    wm._shim_metpy_textcollection()
    gx, gy, t = temp_field()
    bare = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    spots = [(lon, lat) for lon, lat, _ in placed(axes)]
    for a in list(axes.texts):
        a.remove()
    axes.figure.canvas.draw()
    sp = StationPlot(axes, [s[0] for s in spots], [s[1] for s in spots],
                     transform=ccrs.PlateCarree(), fontsize=12)
    sp.plot_text('C', ['8888'] * len(spots))
    assert ts._text_boxes(axes), "the station plot's text went unmeasured"
    stamped = ts.stamp_temperatures(axes, gx, gy, t, extent=EXTENT)
    assert stamped < bare


# --------------------------------------------------------------------------
# Observed stamps (the METAR layer)
# --------------------------------------------------------------------------

def test_two_stations_too_close_cannot_both_have_a_slot(axes):
    """A packing test, not a lattice one: stations are where they are, so the
    only thing keeping the numbers legible is that a candidate overlapping a
    reserved box is skipped."""
    pts = [(-100.0 + 0.02 * i, 40.0, 70 + i) for i in range(40)]
    n = ts.stamp_point_temperatures(axes, pts, extent=EXTENT)
    assert 0 < n < len(pts)
    xs = sorted(x for x, _, _ in placed(axes))
    assert all(b - a > 0.05 for a, b in zip(xs, xs[1:]))


def test_a_tighter_domain_asks_for_more_stations(axes):
    """The point of zooming into a sector: the network under it is far denser
    than the sixteen readings a CONUS frame has room for, and a fixed target
    showed none of that -- the same sixteen numbers over less ground."""
    conus = ts._obs_cols(70.0)
    sector = ts._obs_cols(17.5)
    state = ts._obs_cols(4.0)
    assert conus == ts.OBS_TARGET_COLS
    assert sector == pytest.approx(2 * conus)      # a quarter the width, twice
    assert state == ts.OBS_COLS_MAX                # capped
    assert ts._obs_cols(70.0, cols=9) == 9         # a pinned target is obeyed


def test_the_type_floors_the_reserve_however_many_columns_are_asked_for(axes):
    """The cap that matters is not a taste judgement, it is the glyphs: a
    reserve smaller than the numbers it keeps apart is not a reserve. This is
    what makes the target safe to scale hard."""
    wide = ts._obs_footprint(axes, 11.0, cols=4)
    packed = ts._obs_footprint(axes, 11.0, cols=10_000)
    assert wide[0] > packed[0]                     # the target still leads...
    dpi_px = axes.get_figure().dpi / 72.0
    assert packed[0] >= (ts.STAMP_EM_W * 11.0) * dpi_px    # ...but never below
    assert packed[1] >= ts.OBS_GAP_EM_H * 11.0 * dpi_px


def test_more_of_a_dense_network_survives_a_tighter_frame(plate):
    """End to end, on the packing rather than the arithmetic: the same station
    list, offered to a CONUS frame and to a sector-sized one, must not place
    the same number of readings."""
    pts = [(-100.0 + 0.35 * i, 40.0 + 0.11 * j, 70 + i)
           for i in range(60) for j in range(6)]
    wide = ts.stamp_point_temperatures(plate, pts, extent=EXTENT)
    _wipe(plate)
    for ln in list(plate.lines):
        ln.remove()
    tight = ts.stamp_point_temperatures(plate, pts,
                                        extent=[-104.0, -86.0, 36.0, 44.0])
    assert tight > wide


def test_the_caller_decides_which_station_wins_a_slot(axes):
    """Ordering is the caller's -- only it knows what its network's freshness
    field means -- so the first point offered must always get its slot."""
    pts = [(-100.0, 40.0, 71.0), (-99.98, 40.0, 99.0)]
    assert ts.stamp_point_temperatures(axes, pts, extent=EXTENT) == 1
    assert placed(axes)[0][2] == "71\u00b0F"


def _network(n=110, m=26):
    """A dense synthetic station network across the frame -- denser than the
    packing can ever draw, at any zoom, which is what makes it a test OF the
    packing rather than of the fixture."""
    return [(-124.0 + 0.55 * i, 26.0 + 1.0 * j, 60 + (i + j) % 40)
            for i in range(n) for j in range(m)]


def _layer(ax, which='obs'):
    """One registered live layer ('obs' or 'grid'), or None."""
    st = getattr(ax, ts.LIVE_ATTR, None)
    return st.get(which) if st else None


def _reg(ax):
    """The whole live registry -- callbacks and the view it last drew."""
    return getattr(ax, ts.LIVE_ATTR, None)


def test_zooming_the_view_pulls_more_stations_out(plate):
    """The magnifier, not the sector picker: the chart is already drawn and
    nothing is re-fetched or re-rendered, but narrowing the view has to bring
    more of the same report list through the packing."""
    wide = ts.stamp_point_temperatures(plate, _network(), extent=EXTENT)
    assert wide and _layer(plate)
    before_pts = [a.get_position() for a in _layer(plate)['artists']
                  if hasattr(a, 'get_text')]
    plate.set_extent([-112.0, -95.0, 33.0, 45.0], ccrs.PlateCarree())
    # Count the NUMBERS, not the artists -- each station draws a dot as well,
    # so an artist count would clear the bar at half the stations and prove
    # nothing.
    zoomed = [a.get_position() for a in _layer(plate)['artists']
              if hasattr(a, 'get_text')]

    # NOT "more numbers than before" -- the paper did not get bigger and the
    # type did not shrink, so the screen holds what it holds. The win is WHICH
    # stations: re-placing fills the window with the network under it, where
    # magnifying a static layer would just enlarge the handful of CONUS-scale
    # readings that happened to fall inside.
    def _inside(pts):
        return sum(1 for x, y in pts
                   if -112.0 <= x <= -95.0 and 33.0 <= y <= 45.0)

    assert _inside(zoomed) > _inside(before_pts)


def test_the_layer_takes_its_own_numbers_off_before_re_placing(axes):
    """Twice over: a layer that left its old artists up would double-stamp,
    and one that measured before removing them would dodge itself and thin out
    a little more on every zoom."""
    ts.stamp_point_temperatures(axes, _network(), extent=EXTENT)
    axes.set_extent([-112.0, -95.0, 33.0, 45.0], ccrs.PlateCarree())
    first = len(_layer(axes)['artists'])
    axes.set_extent(EXTENT, ccrs.PlateCarree())
    axes.set_extent([-112.0, -95.0, 33.0, 45.0], ccrs.PlateCarree())
    assert len(_layer(axes)['artists']) == first    # no drift, no doubling
    # every artist still on the axes belongs to the layer or to nothing else
    assert len(axes.texts) + len(axes.lines) == first


def test_the_type_does_not_shrink_when_you_zoom_in(axes):
    """The paper did not get bigger. Numbers that got smaller as you zoomed IN
    would be exactly backwards -- and it is the reserve coming down against a
    FIXED glyph size that lets more of the network through."""
    ts.stamp_point_temperatures(axes, _network(), extent=EXTENT)
    before = _layer(axes)['fontsize']
    axes.set_extent([-108.0, -100.0, 36.0, 42.0], ccrs.PlateCarree())
    assert _layer(axes)['fontsize'] == before
    sizes = {a.get_fontsize() for a in _layer(axes)['artists']
             if hasattr(a, 'get_fontsize')}
    assert sizes == {before}


def test_the_lattice_refines_as_the_view_narrows(plate):
    """Without this the lattice keeps the step the WHOLE domain chose -- five
    degrees, picked for CONUS -- so a tight view is left with two or three
    numbers stranded in it while the observations around them fill in."""
    gx, gy, t = temp_field()
    wide = ts.stamp_temperatures(plate, gx, gy, t, extent=EXTENT)
    assert wide and _layer(plate, 'grid')
    conus_step = _layer(plate, 'grid')['step']
    assert conus_step >= 5.0
    plate.set_extent([-104.0, -94.0, 34.0, 42.0], ccrs.PlateCarree())
    assert _layer(plate, 'grid')['step'] < conus_step
    inside = [a.get_position() for a in _layer(plate, 'grid')['artists']]
    assert len(inside) > 6
    for x, y in inside:
        assert -104.0 <= x <= -94.0 and 34.0 <= y <= 42.0


def test_the_lattice_never_takes_a_slot_from_a_station(plate):
    """Measured first, model second -- on every zoom, not just the first draw.
    Two independent callbacks would have depended on the order they happened
    to be connected in, which is why there is one registry."""
    gx, gy, t = temp_field()
    view = [-112.0, -95.0, 33.0, 45.0]

    # Observations alone, at the zoomed view.
    ts.stamp_point_temperatures(plate, _network(), extent=EXTENT)
    plate.set_extent(view, ccrs.PlateCarree())
    alone = sum(1 for a in _layer(plate, 'obs')['artists']
                if hasattr(a, 'get_text'))

    # Now with the lattice registered as well, re-placed by the same zoom.
    plate.set_extent(EXTENT, ccrs.PlateCarree())
    ts.stamp_temperatures(plate, gx, gy, t, extent=EXTENT)
    plate.set_extent(view, ccrs.PlateCarree())
    with_grid = sum(1 for a in _layer(plate, 'obs')['artists']
                    if hasattr(a, 'get_text'))
    assert with_grid == alone

    # ...and no gridded number landed on top of a measured one.
    obs_xy = {a.get_position() for a in _layer(plate, 'obs')['artists']
              if hasattr(a, 'get_text')}          # the dots are Line2D
    grid_xy = {a.get_position() for a in _layer(plate, 'grid')['artists']}
    assert not (obs_xy & grid_xy)


def test_the_field_is_kept_lean_for_the_life_of_the_figure(plate):
    """It rides on the figure for as long as the panel caches it, so: 1-D axes
    rather than the caller's three 2-D meshes, and float32."""
    gx, gy, t = temp_field()
    ts.stamp_temperatures(plate, gx, gy, t, extent=EXTENT)
    k = _layer(plate, 'grid')
    assert k['vals'].dtype == np.float32
    assert k['lon'].ndim == 1 and k['lat'].ndim == 1
    assert k['vals'].nbytes < gx.nbytes           # one float32 field vs one f8
    assert k['lon'].nbytes + k['lat'].nbytes < gx.nbytes / 20


def test_a_chart_can_decline_the_live_layer(axes):
    """Nothing is attached, and a view change is then simply a magnification of
    what was drawn -- which is all a saved PNG ever needs."""
    assert ts.stamp_point_temperatures(axes, _network(), extent=EXTENT,
                                       live=False)
    assert _layer(axes) is None
    n = len(axes.texts)
    axes.set_extent([-112.0, -95.0, 33.0, 45.0], ccrs.PlateCarree())
    assert len(axes.texts) == n


def test_drawing_twice_into_one_axes_keeps_one_live_layer(axes):
    """A second draw replaces the state and keeps ONE pair of callbacks; a
    stacked copy would fight the first over the same artists."""
    ts.stamp_point_temperatures(axes, _network(), extent=EXTENT)
    cids = list(_reg(axes)['cids'])
    ts.stamp_point_temperatures(axes, _network(), extent=EXTENT)
    assert _reg(axes)['cids'] == cids


def test_a_station_off_the_projection_is_skipped_not_fatal(axes):
    gx = [(-100.0, 40.0, 70.0), (999.0, 999.0, 70.0), (-90.0, 35.0, None)]
    assert ts.stamp_point_temperatures(axes, gx, extent=EXTENT) == 1


def test_the_dot_says_which_numbers_were_measured(axes):
    """On a chart carrying BOTH layers it is the only thing distinguishing an
    ob from a value read off a model field."""
    pts = [(-100.0, 40.0, 71.0)]
    assert ts.stamp_point_temperatures(axes, pts, extent=EXTENT, dot=True) == 1
    assert len(axes.lines) == 1
    assert ts.stamp_point_temperatures(axes, [(-90.0, 30.0, 71.0)],
                                       extent=EXTENT, dot=False) == 1
    assert len(axes.lines) == 1                       # no second dot


# --------------------------------------------------------------------------
# Never raises
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["none", "wrong_shape", "all_nan", "1d"])
def test_a_bad_field_costs_the_chart_nothing(axes, bad):
    """This runs inside the draw path of every temperature product. No numbers
    is a far better outcome than no chart."""
    gx, gy, t = temp_field()
    field = {"none": None,
             "wrong_shape": t[:5, :5],
             "all_nan": np.full(t.shape, np.nan),
             "1d": t[0]}[bad]
    assert ts.stamp_temperatures(axes, gx, gy, field, extent=EXTENT) == 0
    assert not ax_texts(axes)


def ax_texts(ax):
    return list(ax.texts)


# --------------------------------------------------------------------------
# The METAR layer's engine-side wiring
# --------------------------------------------------------------------------

def _ob(lon, lat, t, age=0.5):
    return {'lon': lon, 'lat': lat, 'atmp_f': t, 'age_h': age}


def test_the_metar_wrapper_skips_a_station_with_no_temperature(axes, monkeypatch):
    """QC nulls a bad sensor's temperature in place (ingest_metar_obs), and
    these numbers must come from the same data the fill did -- a station
    contradicting the analysis it was folded into is a bug on the chart."""
    obs = [_ob(-100.0, 40.0, 71.0), _ob(-95.0, 40.0, None),
           _ob(-90.0, 40.0, 68.0)]
    monkeypatch.setattr(wm, 'fetch_metar_obs', lambda *a, **k: obs)
    wm.reset_label_anchors()
    assert wm.stamp_metar_temperatures(axes, extent=EXTENT) == 2


def test_the_freshest_report_wins_a_contested_slot(axes, monkeypatch):
    """Two stations too close for both: the wrapper sorts by age, so the
    recent ob keeps the slot and the stale one is the one that goes."""
    obs = [_ob(-100.0, 40.0, 50.0, age=1.9), _ob(-99.98, 40.0, 99.0, age=0.1)]
    monkeypatch.setattr(wm, 'fetch_metar_obs', lambda *a, **k: obs)
    wm.reset_label_anchors()
    assert wm.stamp_metar_temperatures(axes, extent=EXTENT) == 1
    assert placed(axes)[0][2] == "99\u00b0F"


def test_the_stamps_read_the_list_they_were_handed(monkeypatch):
    """The ~10 MB global AWC cache is pulled ONCE per chart, by the
    assimilation pass, and everything that draws obs reads that list. A first
    cut memoized fetch_metar_obs instead, which quietly turned a function
    named "fetch" into one that could serve an hour-old answer -- caught by
    test_vis, whose parser tests each expect their own synthetic row back."""
    fetched = []
    monkeypatch.setattr(wm, 'fetch_metar_obs',
                        lambda *a, **k: fetched.append(1) or [])
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, ccrs.PlateCarree())
    try:
        wm.reset_label_anchors()
        wm.stamp_metar_temperatures(ax, extent=EXTENT,
                                    obs=[_ob(-100.0, 40.0, 71.0)])
        assert not fetched                    # handed a list -> no fetch
        wm.stamp_metar_temperatures(ax, extent=EXTENT)
        assert len(fetched) == 1              # no list -> the fallback fetch
    finally:
        plt.close(fig)


def test_the_assimilation_pass_hands_back_both_networks(monkeypatch):
    """ingest_surface_obs used to return the buoys and DISCARD the METARs it
    had just QC'd, which is what forced the stamps to re-fetch. One caller
    reads this return; the other fifty ignore it."""
    monkeypatch.setattr(wm, '_water_weight', lambda gy, gx: None)
    monkeypatch.setattr(wm, 'ingest_buoy_obs',
                        lambda *a, **k: ['buoy'])
    monkeypatch.setattr(wm, 'ingest_metar_obs',
                        lambda *a, **k: ['metar'])
    gx, gy, t = temp_field()
    assert wm.ingest_surface_obs(gy, gx, t, t, t) == (['buoy'], ['metar'])


# --------------------------------------------------------------------------
# The switch
# --------------------------------------------------------------------------

def test_the_switch_exists_and_defaults_off():
    assert hasattr(wm, "DRAW_TEMP_STAMPS")
    assert wm.DRAW_TEMP_STAMPS is False


def test_the_switch_survives_reset_engine():
    assert "DRAW_TEMP_STAMPS" in wm._ENGINE_DEFAULTS
    assert "DRAW_TEMP_STAMPS" not in wm._ENGINE_ABSENT
    try:
        wm.DRAW_TEMP_STAMPS = True
        wm.reset_engine()
        assert wm.DRAW_TEMP_STAMPS is False
    finally:
        wm.reset_engine()
