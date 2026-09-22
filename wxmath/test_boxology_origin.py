"""boxology_origin: the window table, and the fetch box that has to feed it.

WHAT THESE PIN. The chart itself needs a GFS fetch and a cartopy render, so the
render is not tested here -- what IS tested is the geometry it depends on,
because every failure mode of that geometry is silent. A window whose data box
is too small, or clipped by the fetcher, still produces a beautiful chart: the
parcels in the starved region are simply withheld as "air came from off the
chart", which is a legitimate status that looks exactly like honest silence and
is in fact a plumbing bug.

The antimeridian case is not hypothetical -- it was the first version of this
file. The west Pacific window asked fb_gfsbox for 110..240 E, fb_gfsbox clamps
its subset to +/-180 (`min(180.0, lon1 + pad)`), and the product would have
drawn a frame out to 208 with nothing behind its eastern half.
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
import numpy as np
import pytest

import boxology_origin as bo
import fb_gfsbox as gb


def _clamped(fetch, pad=0.0):
    """What fb_gfsbox.fetch actually asks NOMADS for, given this box."""
    lon0, lon1, lat0, lat1 = fetch
    return (max(-180.0, lon0 - pad), min(180.0, lon1 + pad),
            max(-85.0, lat0 - pad), min(85.0, lat1 + pad))


@pytest.mark.parametrize("name", sorted(bo.WINDOWS))
def test_no_window_is_clipped_by_the_fetcher(name):
    """The box the product asks for must be the box it receives."""
    fetch = bo.WINDOWS[name]['fetch']
    assert _clamped(fetch) == tuple(float(v) for v in fetch), (
        f"{name}'s fetch box is clipped by fb_gfsbox; the chart would draw "
        "ground it has no data for")
    lon0, lon1, lat0, lat1 = fetch
    assert -180.0 <= lon0 < lon1 <= 180.0, f"{name} crosses the antimeridian"
    assert lat0 < lat1


@pytest.mark.parametrize("name", sorted(bo.WINDOWS))
def test_every_window_leaves_room_to_trace_upwind(name):
    """The drawn frame must sit inside the data box with a real margin.

    This is the whole reason the two boxes are separate -- see the WINDOWS
    comment -- so it is worth an assertion rather than a convention.
    """
    f = bo.WINDOWS[name]['fetch']
    d = bo.WINDOWS[name]['draw']
    assert f[0] <= d[0] and d[1] <= f[1], f"{name}'s frame escapes its data"
    assert f[2] <= d[2] and d[3] <= f[3], f"{name}'s frame escapes its data"
    # The upwind side is whichever way the westerlies come from, so require the
    # margin on BOTH flanks rather than guessing the flow.
    assert (d[0] - f[0]) >= bo.MIN_UPWIND_DEG, (
        f"{name} leaves only {d[0] - f[0]:.0f} deg of upwind margin; a 24-hour "
        f"trajectory needs {bo.MIN_UPWIND_DEG:.0f}")
    assert (f[1] - d[1]) >= 5.0, f"{name} has no downwind margin at all"
    assert d[1] - d[0] > 20.0 and d[3] - d[2] > 15.0, f"{name}'s frame is a sliver"


def test_the_fields_are_the_house_thickness_chart_recipe():
    """dam and hPa, off the same reduction every other chart here uses.

    A silent unit slip is the other invisible failure: thickness in metres
    instead of dam still contours, still shades, and reads as a chart of a
    planet with no weather on it.
    """
    lon = np.arange(-130.0, -60.0, 0.25)
    lat = np.arange(20.0, 55.0, 0.25)
    z1000 = np.tile(np.linspace(0.0, 160.0, lon.size), (lat.size, 1))
    z500 = z1000 + np.tile(np.linspace(5300.0, 5800.0, lat.size),
                           (lon.size, 1)).T
    box = {'lon': lon, 'lat': lat, 'z500': z500, 'z1000': z1000}
    lon2d, lat2d, mslp, thk = bo._fields(box)
    assert lon2d.shape == lat2d.shape == (lat.size, lon.size)
    assert 520.0 < float(np.mean(thk)) < 590.0, "thickness is not in dam"
    assert 995.0 < float(np.mean(mslp)) < 1025.0, "MSLP is not in hPa"
    # The MSLP reduction has to be the suite's own, or the boxes here are cut
    # from a different field than the isobars drawn on top of them.
    assert np.allclose(mslp, 1000.0 + z1000 / 8.0)


def test_inside_handles_a_window_that_starts_east_of_the_prime_meridian():
    """_inside does mod-360 arithmetic, so it has to work off a 0..360 grid."""
    lon = np.arange(60.0, 180.0, 1.0)
    lat = np.arange(10.0, 70.0, 1.0)
    lon2d, lat2d = np.meshgrid(lon, lat)
    m = bo._inside(lon2d, lat2d, bo.WINDOWS['wpac']['draw'])
    assert m.any() and not m.all()
    # Every selected node really is in the box, read the plain way.
    d = bo.WINDOWS['wpac']['draw']
    assert (lon2d[m] >= d[0] - 1e-9).all() and (lon2d[m] <= d[1] + 1e-9).all()
    assert (lat2d[m] >= d[2] - 1e-9).all() and (lat2d[m] <= d[3] + 1e-9).all()


def test_the_trail_ramp_runs_cold_to_warm_in_the_suites_own_colors():
    """One color language: fb_boxology's red and blue, not a stock diverging map."""
    import fb_boxology as bx
    import matplotlib.colors as mcolors
    cm = bo._trail_cmap()
    assert mcolors.to_hex(cm(0.0)).lower() == bx.COLD_COLOR.lower()
    assert mcolors.to_hex(cm(1.0)).lower() == bx.WARM_COLOR.lower()
    # ...through white, so a trail is never the color of the fill it crosses.
    assert mcolors.to_hex(cm(0.5)).lower() == '#ffffff'
    assert bo.BOX_SPAN > 0


def test_the_product_asks_for_the_two_fields_it_derives_everything_from():
    """A cheap guard on the fetch spec: 500 and 1000 mb heights, by name.

    Read off _fetch_fields, which is where the STANDALONE path's fetch lives
    now that the engine path reaches the same renderer through fields=.
    """
    import inspect
    src = inspect.getsource(bo._fetch_fields)
    assert "isobaric('z500', 'HGT', 'gh', 500)" in src
    assert "isobaric('z1000', 'HGT', 'gh', 1000)" in src
    # The cache tag must carry the window: fb_gfsbox keys on (tag, cycle, fhr)
    # and NOT on the extent, so a shared tag hands one window another's grid.
    assert "f'boxorigin_{window}'" in src
    assert callable(gb.isobaric)
    # ...and render() must not have kept a second copy of it.
    assert "isobaric('z500'" not in inspect.getsource(bo.render)


def test_the_chart_says_it_is_not_a_forecast():
    """The caveat is the load-bearing text on this chart.

    boxology_verify measured the kinematic reading of this field as three times
    too strong, and this is precisely the chart somebody would read that way.
    It belongs in the key band title, where it cannot be cropped off or hidden
    behind the legend -- which is where it was on the first render.
    """
    import inspect
    src = inspect.getsource(bo.render)
    assert "TRANSPORT, NOT A FORECAST" in src
    assert "two thirds" in src
    assert "draw_key_band" in src
    # And the module has to warn the next reader before they extend it.
    assert "not a forecast" in bo.__doc__.lower()


# --------------------------------------------------------------------------
# The longitude convention, and the stamps that depend on it
# --------------------------------------------------------------------------
# THE BUG THIS PINS. fb_gfsbox hands back a monotonic longitude axis but not
# one convention: the CONUS window arrives as 190..320 and the west Pacific one
# as 78..180. fb_pressure_centers frames its candidates with a plain
# `extent[0] <= lon <= extent[1]`, so with a 0..360 grid every candidate fell
# outside a signed frame and the H/L stamps silently vanished -- over CONUS
# only. No exception, no warning, and the Pacific chart looked perfect.

def test_signed_lon_normalizes_and_stays_monotonic():
    out = bo._signed_lon(np.arange(190.0, 320.01, 0.25))
    assert out.min() == pytest.approx(-170.0)
    assert out.max() == pytest.approx(-40.0)
    assert np.all(np.diff(out) > 0)
    # An axis already signed must come back untouched.
    already = np.arange(78.0, 180.0, 0.25)
    assert np.allclose(bo._signed_lon(already), already)


def test_signed_lon_refuses_an_axis_it_cannot_serve():
    """A seam-crossing axis raises instead of rendering something plausible."""
    with pytest.raises(ValueError, match="antimeridian"):
        bo._signed_lon(np.arange(170.0, 200.0, 0.25))


@pytest.mark.parametrize("name", sorted(bo.WINDOWS))
def test_fields_hands_back_longitudes_a_plain_comparison_can_frame(name):
    """Every consumer that compares longitude numerically has to agree.

    This is the H/L bug in its general form: the product mixes helpers that
    normalize (its own _inside/_crop) with a house helper that does not
    (fb_pressure_centers), so the grid itself has to be in signed degrees
    before anything downstream sees it.
    """
    draw = bo.WINDOWS[name]['draw']
    fetch = bo.WINDOWS[name]['fetch']
    # The axis fb_gfsbox would hand over for this window, in its 0..360 form.
    raw = np.mod(np.arange(fetch[0], fetch[1] + 0.001, 0.25), 360.0)
    lat = np.arange(fetch[2], fetch[3] + 0.001, 0.25)
    lon = bo._signed_lon(raw if np.all(np.diff(raw) > 0)
                         else np.arange(fetch[0], fetch[1] + 0.001, 0.25))
    assert (lon >= -180.0).all() and (lon <= 180.0).all()
    # ...and the drawn frame really is inside it, by plain arithmetic.
    assert (lon <= draw[0]).any() and (lon >= draw[1]).any(), (
        f"{name}'s frame is not bracketed by its own axis")
    assert ((lon >= draw[0]) & (lon <= draw[1])).sum() > 10
    assert ((lat >= draw[2]) & (lat <= draw[3])).sum() > 10


@pytest.mark.parametrize("name", sorted(bo.WINDOWS))
def test_crop_covers_the_drawn_frame_and_nothing_silly(name):
    """The H/L hunt is handed the frame, not the whole ocean.

    mark_pressure_centers scales its prominence threshold off the RANGE of the
    field it is given, so handing it the 130-degree fetch box pinned the
    threshold at its 2 hPa cap and stamped nothing on a chart that plainly had
    centers on it.
    """
    draw = bo.WINDOWS[name]['draw']
    fetch = bo.WINDOWS[name]['fetch']
    lon = bo._signed_lon(np.mod(np.arange(fetch[0], fetch[1] + 0.001, 0.25),
                                360.0))
    lat = np.arange(fetch[2], fetch[3] + 0.001, 0.25)
    lon2d, lat2d = np.meshgrid(lon, lat)
    rs, cs = bo._crop(lon2d, lat2d, draw, pad=bo.HL_CROP_PAD)
    sub_lon, sub_lat = lon2d[rs, cs], lat2d[rs, cs]
    assert sub_lon.ndim == 2 and sub_lon.size > 100, "crop must stay 2-D"
    assert sub_lon.min() <= draw[0] and sub_lon.max() >= draw[1]
    assert sub_lat.min() <= draw[2] and sub_lat.max() >= draw[3]
    # It has to be a real crop, not the whole grid handed back.
    assert sub_lon.size < lon2d.size, f"{name}'s crop saved nothing"


def test_pressure_stamps_do_not_spend_the_box_label_budget():
    """H/L seed the keep-out list; they must not count against LABEL_TOP.

    Counting them let nine pressure stamps starve the chart down to three box
    numbers -- the one quantity the product exists to show.
    """
    import inspect
    src = inspect.getsource(bo.draw_layers)
    assert "placed = list(hl_at)" in src, "stamps must seed the keep-out list"
    assert "drawn >= LABEL_TOP" in src, (
        "the budget must count labels drawn, not entries in the keep-out list")
    assert "len(placed) >= LABEL_TOP" not in src


# --------------------------------------------------------------------------
# AIR-MASS ORIGIN on the globe
# --------------------------------------------------------------------------
# The globe is data, not pictures: Python computes and the browser draws. So
# the things worth pinning are the WIRE and the REGISTRATION, because both fail
# silently. A product missing from supports() greys its own button out with no
# error; a channel the viewer never reads ships megabytes of JSON that draws
# nothing.

def test_it_is_layers_on_the_thickness_globe_not_a_product():
    """MERGED, and the reversal is the point.

    It was its own globe product for one afternoon, which bought two nearly
    identical 26 MB pages -- each paying its own multi-minute blend -- to show
    one field with and without an overlay (Evan, 2026-09-18: "the air mass
    flow and thickness charts can be merged in the globe"). The thickness
    page carries both readings now and the viewer switches them.
    """
    import fb_meso_global as g
    assert not hasattr(g, 'ORIGIN_PRODUCT'), \
        "the separate globe product is supposed to be gone"
    assert not hasattr(g, 'build_origin_tile')
    assert not g.supports('boxorigin'), \
        "a globe product it no longer is; the rail would grey the button out"
    assert callable(g._origin_layers)
    # The thickness tile is where they ride.
    import inspect
    src = inspect.getsource(g.build_thickness_tile)
    assert '_origin_layers(' in src
    assert 'trails=trails, amlabels=amlabels' in src


def test_no_second_page_is_emitted_for_it():
    """One page, not two. A separate emit branch is what merging removed."""
    import inspect

    import fb_meso_global as g
    src = inspect.getsource(g.emit_for)
    assert 'global_boxorigin' not in src
    assert 'ORIGIN_PRODUCT' not in src


def test_the_gui_offers_ONE_chart_and_thickness_carries_the_layers():
    """MERGED on the Charts page too (Evan, 2026-09-18: "merge the thickness
    and air mass origin products here"). The row is gone -- it was also being
    offered on every region and the forecast side, where no engine parsed
    `boxorigin` -- and the thickness chart draws the layers itself.
    """
    import inspect

    import frostbyte_gui as G
    import weather_maps as wm

    assert "Air-Mass Origin" not in G.WeatherLauncherApp._ANALYSIS_CMD
    assert '"Air-Mass Origin",' not in inspect.getsource(G), \
        "the separate row is back in a catalog list"
    assert G.WeatherLauncherApp._ANALYSIS_CMD["1000-500 mb Thickness"] \
        == "thickness"
    # The CLI study chart keeps its subcommand; only the GUI row merged.
    assert callable(wm.run_boxology_origin)


def test_the_thickness_chart_draws_the_origin_layers_through_one_renderer():
    """Same rule as the engine path: no second copy of the drawing."""
    import inspect

    import weather_maps as wm
    src = inspect.getsource(wm.run_thickness_pipeline)
    assert '_bo.draw_layers(' in src and '_bo.layer_key_handles(' in src
    for drawn in ('LineCollection(', 'trajectories(', 'basin_airmasses('):
        assert drawn not in src, f"the thickness chart re-implements {drawn}"
    # Its own blend on its own frame -- which never moves -- and the margin
    # past it from wide_fields, for EVERY caller (see the tests at the end).
    assert 'blend_upper_air_models(50000, EXTENT)' in src
    assert '_bo.wide_fields(' in src and 'pad=ORIGIN_PAD_DEG' in src
    assert 'EXTENT =' not in src
    # The layers bring the boxes with them ("the colored boxes are gone") --
    # ASKED FOR, not drawn, so one failed margin costs a fan's frame its
    # trails and not its boxes as well.
    assert '_boxes = bool(DRAW_BOXOLOGY) or bool(DRAW_ORIGIN)' in src
    # The caveat rides every render, and a forecast hour says whose transport.
    assert 'TRANSPORT, NOT A FORECAST' in src
    assert "THE MODEL'S OWN TRANSPORT AT" in src and 'NOT A SECOND FORECAST' in src


def test_origin_is_off_by_default_and_on_for_the_conus_analysis():
    """The module default is what a bare import draws. main() is CONUS; the
    other engines' mains are pinned further down."""
    import inspect

    import weather_maps as wm
    assert wm._ENGINE_DEFAULTS['DRAW_ORIGIN'] is False
    assert 'DRAW_ORIGIN' in wm._ENGINE_HOOKS, \
        "an adapter run after a CONUS one in-process would inherit it"
    src = inspect.getsource(wm.main) if hasattr(wm, 'main') else inspect.getsource(wm)
    assert "DRAW_ORIGIN = not getattr(args, 'no_origin', False)" in src
    assert "'--no-origin'" in inspect.getsource(wm)


def test_render_and_the_thickness_chart_share_the_layer_code():
    import inspect

    import boxology_origin as bo
    src = inspect.getsource(bo.render)
    assert 'draw_layers(' in src and 'layer_key_handles(' in src
    for drawn in ('LineCollection(', 'bf.trajectories(', 'basin_airmasses('):
        assert drawn not in src, f"render() grew its own copy of {drawn}"
    sig = inspect.signature(bo.draw_layers)
    for name in ('hours', 'elev_m', 'hl_at', 'centers', 'box', 'air_masses'):
        assert name in sig.parameters


def test_a_code_rides_its_highs_hip_and_an_offchart_high_is_H_over_u():
    """Evan, 2026-09-18: "the airmass labels should be linked to the high
    pressure stamp at the hip. if the high pressure center is off the chart
    and the MSLP is unknown, just put a H stamp with a italicized u under
    it" -- and then: "there may be too many H stamps, just go off of
    isobars". So: no stamp is ever added for an in-frame high the finder
    declined, membership comes from the pressure field (the basin), and an
    off-chart high gets ONE stamp however many patches it owns."""
    import inspect

    import boxology_origin as bo
    src = inspect.getsource(bo.draw_layers)
    assert "HIP_DX_PT" in src and "textcoords='offset points'" in src
    # EVERY stamped H carries one ("not all highs are marked with an
    # airmass"): read off the classified grid where the H stands, not handed
    # out one per patch.
    assert 'str(codes_a[hj, hi])' in src, \
        "the code beside an H must be the code AT the H"
    assert 'id(reg) not in hip and' not in src, "one-H-per-patch is back"
    assert 'HIP_REACH_DEG' in src
    assert "np.unravel_index(int(reg['basin'])" in src
    assert "fontstyle='italic'" in src and "'u'" in src
    assert 'GHOST_MERGE_DEG' in src and 'ghosts.append(' in src
    assert bo.HIP_DX_PT > 13, "inside the 26 pt H glyph"
    # Strongest first, so a patch's tie line runs from its dominant high.
    assert 'sorted(highs)' in src and '-float(mslp[hj, hi])' in src
    # A clipped Annotation measures as a unit box before the first draw, and
    # the city pass then sees nothing to avoid.
    assert 'annotation_clip=True' not in src


def test_the_wire_carries_trails_and_air_mass_labels():
    """Both channels, quantized, with the junk dropped rather than shipped."""
    import numpy as np

    import fb_meso_web as w
    gx, gy = np.meshgrid(np.linspace(-10.0, 10.0, 9),
                         np.linspace(30.0, 50.0, 9))
    t = w.tile(gx, gy, None, None,
               trails=[{'color': '#FF4536', 'boluses': 1.234,
                        'pts': [[-5.0, 40.0], [-4.0, 41.0], [-3.0, 42.0]]},
                       {'color': '#2E7DFF', 'boluses': -2.0,
                        'pts': [[0.0, 35.0]]}],          # too short to draw
               amlabels=[{'lon': -5.0, 'lat': 40.0, 'txt': 'cPk',
                          'mod': True, 'tie': [[-2.0, 38.0]]},
                         {'lon': 1.0, 'lat': 41.0, 'txt': ''}])  # no code
    assert len(t['trails']) == 1, "a 1-point trail is not drawable"
    tr = t['trails'][0]
    assert tr['c'] == '#FF4536' and tr['b'] == 1.23
    assert tr['pts'] == [[-5.0, 40.0], [-4.0, 41.0], [-3.0, 42.0]]
    assert len(t['amlabels']) == 1, "an empty code must not be shipped"
    al = t['amlabels'][0]
    assert al['txt'] == 'cPk' and al['mod'] is True
    assert al['tie'] == [[-2.0, 38.0]]
    # And a tile that ships neither still carries the keys, so the viewer's
    # `t.trails || []` has something to find.
    plain = w.tile(gx, gy, None, None)
    assert plain['trails'] == [] and plain['amlabels'] == []


def test_the_viewer_reads_both_channels_and_draws_them():
    """A channel the viewer never reads is megabytes of JSON drawing nothing.

    Asserted against the TEMPLATE, which is what emit bakes into every page --
    and a baked page inlines the viewer, so 'fixed in the template' only
    reaches the screen after a rebuild.
    """
    import os
    html = open(os.path.join(_fb_sources.ROOT,
                             'gui_web', 'meso_globe.html')).read()
    assert 'trl: t.trails' in html, "the trails channel is never unpacked"
    assert 'aml: t.amlabels' in html, "the labels channel is never unpacked"
    # ...and each is actually drawn, not merely carried.
    assert '.trl || []' in html and '.aml || []' in html
    # The trails are SOLID: the dashed families are the thickness contours,
    # and a trajectory drawn dashed reads as a contour.
    i = html.index("AIR-MASS ORIGIN's trails")
    j = html.index('jet streak rings', i)
    block = html[i:j]
    assert 'setLineDash' not in block.split('Bergeron codes')[0], \
        "the trails must not be dashed"
    assert 'closePath' in block, "the arrowhead is what shows the direction"
    assert '#FFE9A8' in block, "the modifying tie keeps the chart's gold"


# --------------------------------------------------------------------------
# The regional chart subcommand
# --------------------------------------------------------------------------
# weather_maps' `boxorigin` and the standalone product are the SAME renderer,
# reached through render(fields=...). The alternative was a second copy of four
# hundred lines of drawing, which would have drifted apart by the week after
# next -- so what these pin is that the two paths stay one, and the one thing
# the engine path has to do for itself: fetch a box WIDER than it draws.

def test_the_engine_subcommand_is_registered_and_dispatched():
    """A subcommand parsed but not dispatched exits with a KeyError; one
    dispatched but not parsed is unreachable. Both halves, or neither."""
    import inspect

    import weather_maps as wm
    assert callable(wm.run_boxology_origin)
    assert callable(wm.run_boxology_origin_pipeline)
    main_src = inspect.getsource(wm.main) if hasattr(wm, 'main') else ''
    src = main_src or inspect.getsource(wm)
    assert "add_parser('boxorigin'" in src, "the subcommand is not parsed"
    assert "'boxorigin': run_boxology_origin" in src, "it is not dispatched"


def test_the_engine_path_fetches_wider_than_it_draws():
    """THE thing the engine path must do for itself.

    A 12-hour trajectory reaches back ~1,300 km and the prefix's look-back
    four times that, so a chart blended on its own extent withholds its whole
    upwind margin as "air came from off the chart" -- true of the data, false
    of the atmosphere, and invisible on the finished chart because a withheld
    parcel looks exactly like honest silence.
    """
    import inspect

    import weather_maps as wm
    src = inspect.getsource(wm.run_boxology_origin_pipeline)
    assert 'PAD' in src and 'wide' in src
    # Blended on the WIDE box...
    assert 'blend_upper_air_models(50000, wide)' in src
    assert 'blend_upper_air_models(100000, wide)' in src
    # ...and drawn on the region's own, untouched.
    assert 'draw=list(EXTENT)' in src
    assert 'EXTENT =' not in src, \
        "the drawn frame is the region's; widening it would move the chart"


def test_both_paths_go_through_one_renderer():
    """The refactor's whole point: no second copy of the drawing."""
    import inspect

    import boxology_origin as bo
    import weather_maps as wm
    eng = inspect.getsource(wm.run_boxology_origin_pipeline)
    assert 'bo.render(' in eng, "the engine path must call the shared renderer"
    # The engine path must not be drawing anything itself.
    # Matched as CODE, not prose: the pipeline's own docstring explains why
    # the trajectories need an upwind margin, and a bare substring test on
    # 'trajectories' fails on the explanation rather than on a reimplementation.
    for drawn in ('pcolormesh(', 'LineCollection(', 'draw_key_band(',
                  'shade_boxes(', 'trajectories(', 'basin_airmasses('):
        assert drawn not in eng, f"the engine path re-implements {drawn}"
    # render() has to accept the handoff, and refuse a half-given one.
    sig = inspect.signature(bo.render)
    for name in ('fields', 'draw', 'valid', 'title', 'file_tag'):
        assert name in sig.parameters, f"render() lost its {name} parameter"


def test_fields_without_a_frame_is_refused():
    """fields= says what to draw WITH, draw= says where. Guessing an extent
    from the data box would silently draw the upwind margin the caller
    widened specifically so it would not be drawn."""
    import numpy as np
    import pytest as _pt

    import boxology_origin as bo
    lon, lat = np.meshgrid(np.linspace(-40.0, 0.0, 40),
                           np.linspace(30.0, 60.0, 30))
    with _pt.raises(ValueError, match="draw="):
        bo.render(fields=(lon, lat, np.full(lon.shape, 1013.0),
                          np.full(lon.shape, 546.0)))


def test_the_classification_smoothing_is_a_distance_not_a_cell_count():
    """THE bug the regional grid exposed.

    "Synoptic" is a distance, and this renderer serves two meshes: the globe's
    0.25 degrees and the regional engine's ~0.1-degree RAP/NAM blend. A sigma
    fixed at 8 CELLS was 2.0 degrees on one and 0.79 on the other -- a quarter
    of the intended scale, which fragments air masses exactly the way the
    unsmoothed field did, and does it only on the finer grid.
    """
    import numpy as np
    assert bo.CLASS_SIGMA_DEG == 2.0
    for step in (0.25, 0.0989, 0.5):
        lat2d = np.meshgrid(np.arange(-120.0, -60.0, step),
                            np.arange(25.0, 55.0, step))[1]
        cells = bo.sigma_cells(lat2d, bo.CLASS_SIGMA_DEG)
        assert cells * step == pytest.approx(bo.CLASS_SIGMA_DEG, rel=1e-6), \
            f"{step} deg grid smooths {cells * step:.2f} deg, not 2.0"
    # A degenerate one-row mesh must not divide by zero.
    assert bo.sigma_cells(np.zeros((1, 4)), 2.0) >= 1.0


def test_mslp_smoothing_stays_in_cells_on_purpose():
    """The other sigma must NOT be converted, and the reason is in the file.

    fb_boxology's contract is to shade what is DRAWN, and draw_isobars smooths
    at 3.0 cells before it draws whatever the grid. Converting this one to
    degrees would shade a differently smoothed field than the isobars on top
    of it -- which fb_boxology's own docstring calls a broken chart.
    """
    import inspect
    assert bo.MSLP_SIGMA == 3.0
    src = inspect.getsource(bo)
    assert 'sigma_cells(lat2d, MSLP_SIGMA' not in src
    assert 'draw_isobars smooths' in src, \
        "the reason MSLP_SIGMA stays in cells has to be written down"


def test_the_globe_does_not_name_its_own_synoptic_scale():
    """Hardcoding 8 cells was right for 0.25 degrees and a trap the moment the
    globe's mesh changed.

    It no longer names a scale at ALL, which is stronger than naming the right
    one: classify_grid owns the sigma and hands it back, so there is one place
    the number lives.
    """
    import inspect

    import fb_meso_global as g
    src = inspect.getsource(g._origin_layers)
    assert 'sigma=8.0' not in src
    assert 'CLASS_SIGMA_DEG' not in src, \
        "the globe is computing a scale it should be handed"
    assert 'bo.classify_grid(' in src
    # ...and it uses the sigma it was handed for the segmentation.
    assert 'sigma=csig' in src


def test_browse_does_not_offer_it_as_a_globe_product():
    """INVERTED by the merge, and the inversion is the correct end state.

    Browse is globe-first, and it is no longer a globe product -- so a row
    here would grey out the instant fb_meso_global.supports() was asked, and a
    dead button is what CATEGORIES exists not to have. Its two readings reach
    Browse as switchable layers on the thickness page instead.

    Kept as a test rather than deleted because the row WAS there for a
    commit, and re-adding it would be a natural-looking mistake.
    """
    import fb_mapwin
    import fb_meso_global as g
    subs = {sub for _c, items in fb_mapwin.CATEGORIES
            for _l, sub, _e in items}
    assert 'boxorigin' not in subs, \
        "Browse offers a product the globe cannot build"
    assert not g.supports('boxorigin')


def test_every_browse_surface_product_can_ride_the_globe():
    """The rail greys out what supports() denies, so a Surface entry the globe
    cannot build is a dead button rather than an error."""
    import fb_mapwin
    import fb_meso_global as g
    for label, sub, _eng in dict(fb_mapwin.CATEGORIES)["Surface"]:
        assert g.supports(sub), f"Browse offers {label!r} ({sub}) but the " \
                                "globe cannot build it"


# --------------------------------------------------------------------------
# Cost: which pass may be coarsened, and which may not
# --------------------------------------------------------------------------
# The product runs TWO trajectory passes on top of a blend every other globe
# product stops after, and on a global 0.25-degree mesh the 48-hour one was
# 44.5 s of the ~54. Clicked from the Browse rail that is minutes of a log
# that says only "blending the global field" (Evan, 2026-09-18).

def test_the_classification_pass_runs_on_a_coarsened_grid():
    """Free, because the answer is smoothed to 2 degrees afterwards anyway.

    0.5 degrees still leaves four cells per sigma. 1.0 would be faster again
    and is NOT used: two cells per sigma cannot resolve the smoothing the
    whole classification then depends on.
    """
    import inspect
    assert bo.CLASS_GRID_DEG == 0.5
    assert bo.CLASS_GRID_DEG / bo.CLASS_SIGMA_DEG <= 0.25, \
        "fewer than four cells per smoothing sigma"
    src = inspect.getsource(bo.classify_grid)
    assert 'CLASS_GRID_DEG' in src and 'slice(None, None, k)' in src


def test_the_drawn_trails_keep_the_full_grid():
    """Their bolus counts are the numbers printed on the chart. A coarsened
    trajectory would coarsen them, which is not a free saving."""
    import inspect
    src = inspect.getsource(bo.draw_layers)
    i = src.index('bf.trajectories(')
    call = src[i:i + 400]
    assert 'CLASS_GRID_DEG' not in call
    for bad in ('[::', 'slice(None, None'):
        assert bad not in call, "the drawn trails are being subsampled"


def test_both_surfaces_share_one_classifier():
    """A second copy of the m/c derivation is the last thing this product
    needs, given how many attempts it took to get right."""
    import inspect

    import fb_meso_global as g
    globe = inspect.getsource(g._origin_layers)
    assert 'bo.classify_grid(' in globe
    for owned in ('classify_history', 'along=', 'CLASS_MIN_TRACED'):
        assert owned not in globe, \
            f"the globe builder still derives {owned} itself"


def test_the_expensive_stages_say_what_they_are_doing():
    """A product four times slower than its neighbours with a silent log looks
    hung. Every other globe product logs once and finishes."""
    import inspect

    import fb_meso_global as g
    globe = inspect.getsource(g._origin_layers)
    assert 'tracing 12 h trails' in globe
    assert 'segmenting air masses' in globe
    # ...and the classifier narrates its own look-back and grid.
    assert 'air-mass prefix' in inspect.getsource(bo.classify_grid)
    assert 'log_to' in inspect.signature(bo.classify_grid).parameters


def test_the_globe_isobars_are_cut_at_the_interval_the_boxes_are():
    """fb_boxology's premise is to shade what is DRAWN.

    A page contouring 2 mb while shading a 4 mb box grid shades boxes that are
    not on it. The rate survives the swap -- the quantum halves and the box
    area halves with it -- so the same airmass is cut into more, smaller boxes
    at the same K/day; what must not survive is a mismatch.
    """
    import inspect

    import fb_meso_global as g
    assert g.DP_HPA_GLOBE == 2.0
    src = inspect.getsource(g.build_thickness_tile)
    assert 'range(940, 1081, int(DP_HPA_GLOBE))' in src
    assert 'dp_hpa=DP_HPA_GLOBE' in src
    assert 'range(940, 1081, 4)' not in src, "a hardcoded interval survived"


def test_the_viewer_thins_isobars_by_zoom_rather_than_the_builder():
    """Which is why 4 mb shipped LOOKED like 8.

    `rstride = vspan > 200 ? 3 : vspan > 90 ? 2 : 1` is the viewer's own
    ladder, shared with every product's height lines -- so the builder ships
    the finest interval worth having and the page decides how much of it to
    draw. Pinned because someone reading a crowded globe would otherwise be
    tempted to coarsen the BUILDER, which would take the detail away at the
    zoom where it is legible.
    """
    import os
    html = open(os.path.join(_fb_sources.ROOT,
                             'gui_web', 'meso_globe.html')).read()
    assert 'var rstride = vspan > 200 ? 3 : vspan > 90 ? 2 : 1;' in html
    assert 'if (rank[HL[hi].dam] % rstride) continue;' in html


def test_a_city_name_swings_clear_of_a_code_and_hides_if_it_cannot():
    """Evan, 2026-09-18, at "cT" printed across "Atlanta": "make the city
    labels avoid the codes". The names are fixed and so is a hip code, so the
    name gives way: other flank of its dot first, hidden only if that fails."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    import sat
    fig, ax = plt.subplots(figsize=(10, 6), dpi=100)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 60)

    def city(x, y, name):
        t = ax.text(x + 1, y, name, ha='left', va='center', fontsize=10)
        t.set_gid(sat.CITY_LABEL_GID)
        t._fb_city_dot = (float(x), float(y))
        return t

    free = city(10, 50, 'Faraway')
    flips = city(50, 30, 'Atlanta')
    stuck = city(50, 10, 'Boxedin')
    untagged = ax.text(51, 30, 'not a city', ha='left', va='center')
    keep = [ax.text(55, 30, 'cT', fontsize=15.5, ha='center', va='center'),
            ax.text(55, 10, 'mT', fontsize=15.5, ha='center', va='center'),
            ax.text(45, 10, 'cP', fontsize=15.5, ha='center', va='center')]
    assert bo.clear_city_labels(ax, keep) == (1, 1)
    assert free.get_position() == (11, 50) and free.get_visible()
    assert flips.get_ha() == 'right' and flips.get_position() == (49, 30)
    assert flips.get_visible()
    assert not stuck.get_visible()
    assert untagged.get_visible() and untagged.get_position() == (51, 30)
    # A flip may not LAND on an H/L stamp: that would be this pass making a
    # collision of its own. The name hides instead.
    onto = city(80, 40, 'Tampico')
    k2 = ax.text(84, 40, 'cT', fontsize=15.5, ha='center', va='center')
    assert bo.clear_city_labels(ax, [k2], stamps=[(76.0, 40.0)]) == (0, 1)
    assert not onto.get_visible()
    onto.set_gid(None)
    # No tagged names (every standalone render): a clean no-op.
    for t in (free, flips, stuck):
        t.set_gid(None)
    assert bo.clear_city_labels(ax, keep) == (0, 0)
    plt.close(fig)


def test_the_house_city_names_carry_the_tag_the_codes_look_for():
    import inspect

    import sat
    src = inspect.getsource(sat.draw_city_labels)
    assert 't.set_gid(CITY_LABEL_GID)' in src and '_fb_city_dot' in src
    assert 'clear_city_labels(ax, mine, stamps=hl_at)' in inspect.getsource(bo.draw_layers)


def test_two_stamps_in_one_high_pressure_bubble_are_one_modifying_high():
    """Evan, 2026-09-18, at H 1023 cT over Mississippi and H 1021 mT over the
    Atlantic: "the same high and its cT modifying mT" -- and, on how to tell:
    "a range of pressure values starting from standard atmospheric pressure
    ... that way it captures the entire high pressure bubble". A summer
    bubble is most of a continent, so the pair must also differ in PREFIX
    only and stand within reach: the first cut tied Oregon's cP to New
    Mexico's cT to the Atlantic's mT in one web."""
    import inspect

    src = inspect.getsource(bo.draw_layers)
    assert bo.HIGH_BUBBLE_HPA[0] == 1013.25 and bo.HIGH_BUBBLE_HPA[1] > 1050
    assert '(p_s >= lo_p) & (p_s <= hi_p)' in src
    assert 'ka[1] != kb[1]' in src and 'ka[0] == kb[0]' in src
    assert 'SAME_HIGH_MAX_FRAC * fspan' in src
    assert "ha['gold'] = hb['gold'] = True" in src
    assert 'same_high.append((ha, hb))' in src


# --------------------------------------------------------------------------
# Every region, every forecast hour (2026-09-19)
# --------------------------------------------------------------------------
# Evan, at a GFS F030 Atlantic thickness frame with none of it on: "i want the
# boxology and air mass source logic to be included in the analysis and
# forecast tabs under the products section of mesoanalysis".

ENGINES = ("atl_weather_maps.py", "eu_weather_maps.py", "epac_weather_maps.py",
           "cpac_weather_maps.py", "au_weather_maps.py",
           "mideast_weather_maps.py", "antarctica_weather_maps.py",
           "arctic_weather_maps.py", "us_weather_maps.py",
           "weather_maps_wpac.py", "forecast_maps.py")


@pytest.mark.parametrize("script", ENGINES)
def test_every_engine_turns_the_layers_on_and_takes_no_origin(script):
    """The module default stays off, so each main() has to say so -- AFTER its
    region patch, whose reset_engine() puts the default back."""
    import os
    src = open(_fb_sources.source(script[:-3]),
               encoding="utf-8").read()
    assert "'--no-origin'" in src, f"{script} cannot turn the layers off"
    on = "wm.DRAW_ORIGIN = not getattr(args, 'no_origin', False)"
    assert src.count(on) == 1, script
    if script != "forecast_maps.py":
        # (the domain adapters hand their patch a domain code)
        assert src.index("    # AFTER the region patch, not before") < src.index(on), \
            f"{script} sets it before reset_engine() clears it"


def test_a_forecast_frame_is_not_refused_any_more():
    import inspect

    import weather_maps as wm
    src = inspect.getsource(wm.run_thickness_pipeline)
    assert '_origin = bool(DRAW_ORIGIN)\n' in src
    assert 'and not FORECAST_HOUR' not in src
    # the margin is asked for at the frame's own hour, off its own run
    assert 'fhr=int(FORECAST_HOUR or 0)' in src and 'valid=_valid' in src
    # and a layer asked for and lost is in the ledger, not just the log
    assert 'fb_softfail.note("air-mass origin layers"' in src


def test_the_margin_is_asked_for_at_the_hour_the_chart_is_drawn_at():
    from datetime import datetime, timezone
    utc = timezone.utc
    # An adapter's "analysis" is the newest run's step NEAREST THE CLOCK.
    near = bo._nearest_posted_valid
    assert near(datetime(2026, 9, 19, 6, 43, tzinfo=utc)) == datetime(2026, 9, 19, 6, tzinfo=utc)
    assert near(datetime(2026, 9, 19, 7, 31, tzinfo=utc)) == datetime(2026, 9, 19, 9, tzinfo=utc)
    assert near(datetime(2026, 9, 19, 23, 10, tzinfo=utc)) == datetime(2026, 9, 20, 0, tzinfo=utc)

    newest = datetime(2026, 9, 19, 0, tzinfo=utc)
    runs = bo._margin_runs
    # a forecast frame: its OWN run first, then the same VALID TIME off older
    # runs -- never the same hour of an older run
    v = datetime(2026, 9, 20, 6, tzinfo=utc)
    assert runs(v, 30, newest) == [
        (datetime(2026, 9, 19, 0, tzinfo=utc), 30),
        (datetime(2026, 9, 18, 18, tzinfo=utc), 36),
        (datetime(2026, 9, 18, 12, tzinfo=utc), 42)]
    # an analysis knows its valid time, not its run: never newer than posted
    assert runs(datetime(2026, 9, 19, 6, tzinfo=utc), 0, newest)[0] == (newest, 6)
    # a fan pinned to an older run keeps that run
    assert runs(datetime(2026, 9, 19, 18, tzinfo=utc), 30, newest)[0] == (
        datetime(2026, 9, 18, 12, tzinfo=utc), 30)
    # HRRR's 13Z folds down to the GFS cycle under it, on the hourly ladder
    assert runs(datetime(2026, 9, 18, 18, tzinfo=utc), 5, newest)[0] == (
        datetime(2026, 9, 18, 12, tzinfo=utc), 6)
    # past F120 the ladder is three-hourly: an off-rung hour is not asked for
    far = runs(datetime(2026, 9, 24, 1, tzinfo=utc), 121, newest)
    assert all(h <= bo.GFS_HOURLY_TO or h % 3 == 0 for _c, h in far)


def _margin_box(window, value_p=0.0, value_thk=0.0):
    lon = np.arange(window[0], window[1] + 1e-9, 0.25)
    lat = np.arange(window[2], window[3] + 1e-9, 0.25)
    shape = (lat.size, lon.size)
    return {'lon': lon, 'lat': lat, 'cycle': None,
            'z1000': np.full(shape, value_p), 'z500': np.full(shape, 5400.0 + value_thk)}


def test_the_charts_own_fields_rule_inside_the_frame_and_gfs_outside():
    """Inside its own grid the chart's fields rule WHOLE, so a trail rides the
    isobars that are DRAWN; far outside the margin is plain GFS."""
    from datetime import datetime, timezone
    draw = [-100.0, -16.0, 0.0, 50.0]
    asked = []

    def fake(window, flds, tag, **kw):
        asked.append((tuple(window), tag, kw))
        return _margin_box(window)               # mslp 1000 everywhere

    gx, gy = np.meshgrid(np.arange(-100.5, -15.49, 0.1), np.arange(-0.5, 50.51, 0.1))
    chart = (gx, gy, np.full(gx.shape, 1020.0), np.full(gx.shape, 570.0))
    lon2d, lat2d, mslp, thk = bo.wide_fields(
        draw, chart, valid=datetime(2026, 9, 20, 6, tzinfo=timezone.utc),
        fhr=30, now=datetime(2026, 9, 19, 7, tzinfo=timezone.utc), fetch=fake)
    assert asked[0][0] == (-130.0, 14.0, -30.0, 80.0), "30 degrees each way"
    assert asked[0][2]['fhr'] == 30 and asked[0][2]['cycles_back'] == 1
    assert '-130_14_-30_80' in asked[0][1], "the window is IN the cache tag"

    def at(lon, lat):
        return float(mslp[np.argmin(np.abs(lat2d[:, 0] - lat)),
                          np.argmin(np.abs(lon2d[0, :] - lon))])
    assert at(-60.0, 25.0) == pytest.approx(1020.0), "the chart's, deep inside"
    assert at(-100.0, 25.0) == pytest.approx(1020.0), "and right up to its own edge"
    far = bo.MARGIN_RELAX_DEG + 2.0
    assert at(-100.5 - far, 25.0) == pytest.approx(1000.0), "the margin's, far outside"
    assert np.isfinite(mslp).all() and np.isfinite(thk).all()


def test_a_disagreement_at_the_seam_is_never_a_cliff():
    """THE EDGE LINES. Evan, 2026-09-19, at an ECMWF F288 frame: "there are
    erroneous advection lines that appear at the edges of the map". ECMWF and
    GFS differed by 27 hPa along the Canadian border, the two were ramped
    together over two degrees, and a 22 hPa cliff is a 63 m/s geostrophic jet
    along the seam: parcels near the edge rode it two thousand kilometres.
    The margin is ANCHORED to the chart now, and the disagreement spent over
    MARGIN_RELAX_DEG."""
    from datetime import datetime, timezone

    import fb_boxfcst as bf
    gx, gy = np.meshgrid(np.arange(-125.5, -65.99, 0.1), np.arange(19.5, 50.51, 0.1))
    chart = (gx, gy, np.full(gx.shape, 1025.0), np.full(gx.shape, 560.0))
    lon2d, lat2d, mslp, thk = bo.wide_fields(
        [-125.0, -66.5, 20.0, 50.0], chart,
        valid=datetime(2026, 10, 1, 0, tzinfo=timezone.utc), fhr=288,
        now=datetime(2026, 9, 19, 7, tzinfo=timezone.utc),
        fetch=lambda window, flds, tag, **kw: _margin_box(window))   # GFS says 1000
    # 25 hPa of disagreement, and no two neighbors more than half a millibar apart
    assert float(np.abs(np.diff(mslp, axis=0)).max()) < 0.6
    assert float(np.abs(np.diff(mslp, axis=1)).max()) < 0.6
    # (the old ramp put all 20 dam across eight cells: 2.5 a cell)
    assert float(np.abs(np.diff(thk, axis=0)).max()) < 0.6, \
        "nor a cliff in the thickness to count boluses off"
    # continuous AT the seam, and half spent half way out
    j = int(np.argmin(np.abs(lat2d[:, 0] - 35.0)))
    i_in = int(np.argmin(np.abs(lon2d[0] - (-125.0))))
    assert mslp[j, i_in] == pytest.approx(1025.0)
    assert mslp[j, i_in - 4] == pytest.approx(1025.0, abs=0.3), "one degree outside"
    i_half = int(np.argmin(np.abs(lon2d[0] - (-125.5 - 0.5 * bo.MARGIN_RELAX_DEG))))
    assert mslp[j, i_half] == pytest.approx(1012.5, abs=1.0)
    # the wind the trails ride: nowhere near the seam is it a jet
    u, v = bf.geostrophic_flow(lon2d, lat2d, mslp, bo.MSLP_SIGMA)
    spd = np.hypot(np.ma.filled(u, 0.0), np.ma.filled(v, 0.0))
    near = (lat2d > 45.0) & (lat2d < 56.0) & (lon2d > -125.0) & (lon2d < -66.5)
    assert float(np.nanmax(spd[near])) < 15.0, \
        "25 hPa over 20 degrees is a breeze; over two it was 60 m/s"


def test_a_hole_in_the_chart_is_not_a_hole_in_the_wind():
    from datetime import datetime, timezone
    gx, gy = np.meshgrid(np.arange(-100.5, -15.49, 0.1), np.arange(-0.5, 50.51, 0.1))
    p = np.full(gx.shape, 1020.0)
    p[(np.abs(gx + 60) < 3) & (np.abs(gy - 25) < 3)] = np.nan
    _x, _y, mslp, _t = bo.wide_fields(
        [-100.0, -16.0, 0.0, 50.0], (gx, gy, p, np.full(gx.shape, 570.0)),
        valid=datetime(2026, 9, 20, 6, tzinfo=timezone.utc), fhr=30,
        now=datetime(2026, 9, 19, 7, tzinfo=timezone.utc),
        fetch=lambda window, flds, tag, **kw: _margin_box(window))
    assert np.isfinite(mslp).all()


def test_the_margin_walks_back_by_valid_time_and_gives_up_out_loud():
    from datetime import datetime, timezone
    tried = []

    def first_two_missing(window, flds, tag, **kw):
        tried.append((kw['cycle'].strftime('%d%H'), kw['fhr']))
        return None if len(tried) < 3 else _margin_box(window)

    bo.wide_fields([-100.0, -16.0, 0.0, 50.0], None,
                   valid=datetime(2026, 9, 20, 6, tzinfo=timezone.utc), fhr=30,
                   now=datetime(2026, 9, 19, 7, tzinfo=timezone.utc),
                   fetch=first_two_missing)
    assert tried == [('1900', 30), ('1818', 36), ('1812', 42)]
    with pytest.raises(RuntimeError, match="upwind margin"):
        bo.wide_fields([-100.0, -16.0, 0.0, 50.0], None,
                       valid=datetime(2026, 9, 20, 6, tzinfo=timezone.utc),
                       fhr=30, now=datetime(2026, 9, 19, 7, tzinfo=timezone.utc),
                       fetch=lambda *a, **k: None)


def test_a_walk_the_caller_runs_itself_is_not_an_error_per_step():
    import inspect
    src = inspect.getsource(gb.fetch)
    assert 'quiet=False' in src and 'if quiet:' in src
    assert 'quiet=True' in inspect.getsource(bo.wide_fields)


# --------------------------------------------------------------------------
# What he marked up on the first frames (2026-09-19)
# --------------------------------------------------------------------------

def _codes_and_stamps(centers, draw, mslp_fn, thk_fn, water_fn):
    """Run draw_layers on a synthetic wide mesh; hand back what it labeled."""
    import re

    import cartopy.crs as ccrs
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    lon = np.arange(draw[0] - 30.0, draw[1] + 30.0 + 1e-9, 0.5)
    lat = np.arange(max(5.0, draw[2] - 20.0), min(80.0, draw[3] + 25.0) + 1e-9, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    fig = plt.figure(figsize=(9, 6))
    ax = fig.add_axes([0.05, 0.05, 0.9, 0.9], projection=ccrs.PlateCarree())
    ax.set_extent(draw, crs=ccrs.PlateCarree())
    try:
        bo.draw_layers(ax, gx, gy, mslp_fn(gx, gy), thk_fn(gx, gy), draw,
                       hours=12.0, elev_m=np.where(water_fn(gx, gy), -50.0, 200.0),
                       hl_at=[(c['lon'], c['lat']) for c in centers],
                       centers=centers)
        code = re.compile(r'^[cm][APTE][kw]?$')
        codes = [t for t in ax.texts if code.match(t.get_text() or '')]
        ghosts = [t for t in ax.texts if t.get_text() == 'H']
        return ([(t.get_text(), tuple(getattr(t, 'xy', t.get_position())),
                  hasattr(t, 'xy')) for t in codes],
                [tuple(t.get_position()) for t in ghosts])
    finally:
        plt.close(fig)


def _two_high_pattern():
    draw = [-100.0, -60.0, 25.0, 50.0]

    def g(gx, gy, x0, y0, amp, r):
        return amp * np.exp(-(((gx - x0) ** 2 + (gy - y0) ** 2) / (2.0 * r * r)))

    def mslp(gx, gy):                     # one high ON the chart, one off it
        return 1012.0 + g(gx, gy, -88.0, 38.0, 16.0, 7.0) + g(gx, gy, -40.0, 45.0, 22.0, 9.0)

    def thk(gx, gy):
        return 585.0 - 1.3 * (gy - 25.0) + 0.08 * (gx + 80.0)

    def water(gx, gy):
        return gx > -76.0
    return draw, mslp, thk, water


def test_a_code_never_stands_without_a_high():
    """"a cT stamp with no high stamp", crossed out off Mauritania, and again
    over Texas where a gold tie ran from it to Colorado's H. Every code drawn
    is an annotation hung on a stamped H or on its own H-over-u."""
    draw, mslp, thk, water = _two_high_pattern()
    stamped = [{'kind': 'H', 'lon': -88.0, 'lat': 38.0}]
    codes, ghosts = _codes_and_stamps(stamped, draw, mslp, thk, water)
    assert codes, "the pattern drew no code at all; the test would pass empty"
    anchors = [(-88.0, 38.0)] + ghosts
    for text, xy, hung in codes:
        assert hung, f"{text} is a bare label in the body of the air"
        assert any(abs(xy[0] - ax_) < 1e-6 and abs(xy[1] - ay) < 1e-6
                   for ax_, ay in anchors), f"{text} hangs on no H"


def test_an_H_over_u_never_stands_beside_a_stamped_H():
    """"i circled two that cant co exist next to each other like that": an
    H 1025 mP and the H-over-u of the cP air streaming round its east side."""
    draw, mslp, thk, water = _two_high_pattern()
    fspan = max(draw[1] - draw[0], draw[3] - draw[2])
    for lon in np.arange(-98.0, -61.0, 4.0):          # walk a real H across
        stamped = [{'kind': 'H', 'lon': float(lon), 'lat': 38.0}]
        _codes, ghosts = _codes_and_stamps(stamped, draw, mslp, thk, water)
        for gx_, gy_ in ghosts:
            d = np.hypot(gx_ - lon, gy_ - 38.0)
            assert d >= bo.GHOST_CLEAR_FRAC * fspan - 1e-6, (lon, gx_, gy_)
    for a in range(len(ghosts)):
        for b in range(a + 1, len(ghosts)):
            assert np.hypot(ghosts[a][0] - ghosts[b][0],
                            ghosts[a][1] - ghosts[b][1]) \
                >= bo.GHOST_CLEAR_FRAC * fspan - 1e-6


def test_the_ties_cannot_web_a_basin_chart():
    """The first Atlantic render tied five highs with six gold lines: the
    reach was a fraction of an 84-degree frame, and every cT within it of
    every mT is a complete graph."""
    import inspect
    src = inspect.getsource(bo.draw_layers)
    # in degrees on a frame wider than CONUS, the fraction inside it
    assert 'min(SAME_HIGH_MAX_FRAC * fspan, SAME_HIGH_MAX_DEG)' in src
    assert 'min(TIE_MAX_FRAC * fspan, TIE_MAX_DEG)' in src
    conus = 58.5
    assert bo.SAME_HIGH_MAX_DEG >= bo.SAME_HIGH_MAX_FRAC * conus, \
        "the CONUS chart must read exactly as it did"
    assert bo.TIE_MAX_DEG >= bo.TIE_MAX_FRAC * conus
    assert bo.SAME_HIGH_MAX_DEG < bo.SAME_HIGH_MAX_FRAC * 84.0
    # and a stamp is the same high as at most ONE other: mutual nearest
    assert 'nearest.get(b, (0.0, None))[1] == a' in src


def test_the_thickness_chart_draws_shades_and_keys_on_two_millibars():
    """"the interval for the isobars needs to be lowered to every 2 mb as
    well" -- and fb_boxology shades what is DRAWN, so the boxes and the key
    that sizes them move with the lines."""
    import inspect

    import fb_boxology as bx
    import weather_maps as wm
    assert wm.THICKNESS_ISOBAR_HPA == 2.0
    src = inspect.getsource(wm.run_thickness_pipeline)
    assert '_iso_hpa = thickness_isobar_hpa(EXTENT)' in src
    assert 'np.arange(940, 1081, _iso_hpa)' in src
    assert src.count('dp_hpa=_iso_hpa') == 2, "the shading AND its key"
    # every regional and basin frame; the whole planet keeps the house 4, where
    # 2 mb drew each Southern Ocean low as a solid black disc
    assert wm.thickness_isobar_hpa([-100.0, -16.0, 0.0, 50.0]) == 2.0
    assert wm.thickness_isobar_hpa([-170.0, -52.0, 7.0, 75.0]) == 2.0
    assert wm.thickness_isobar_hpa([-180.0, 180.0, -85.0, 85.0]) == 4.0
    four = [h.get_label() for h in bx.key_handles(n=2)]
    two = [h.get_label() for h in bx.key_handles(n=2, dp_hpa=2.0)]
    assert four != two and '~489 km' in four[0] and '~346 km' in two[0]
    # the RATE a box delivers does not move: the quantum halves with the area
    assert [l.split(', ')[1] for l in four] == [l.split(', ')[1] for l in two]


def test_an_H_over_u_stands_where_the_isobars_wrap():
    """"with highs that have an unknown stamp due to the high pressure being
    cut off, try to put the high stamp in what appears to be the center
    isobar circle anyways". The off-chart high here is due east, so the stamp
    belongs against the east edge at the latitude the isobars close around --
    not at the middle of its air mass -- with its code on the LEFT hip."""
    draw, mslp, thk, water = _two_high_pattern()          # high at 40 W, 45 N
    stamped = [{'kind': 'H', 'lon': -88.0, 'lat': 38.0}]
    codes, ghosts = _codes_and_stamps(stamped, draw, mslp, thk, water)
    assert len(ghosts) == 1
    gx_, gy_ = ghosts[0]
    fspan = max(draw[1] - draw[0], draw[3] - draw[2])
    assert gx_ >= draw[1] - bo.AM_EDGE_FRAC * fspan - 1.0, \
        f"the H stands at {gx_:.1f}, the middle of the air, not the edge the high is past"
    assert abs(gy_ - 45.0) <= 4.0, "at the latitude the arcs center on"
    # the highest pressure that air mass reaches on the chart
    lon = np.arange(draw[0], draw[1] + 1e-9, 0.5)
    lat = np.arange(draw[2], draw[3] + 1e-9, 0.5)
    here = float(mslp(np.array([[gx_]]), np.array([[gy_]]))[0, 0])
    mid = float(mslp(np.array([[-68.5]]), np.array([[43.0]]))[0, 0])
    assert here > mid
    import inspect
    assert "ha='right' if east else 'left'" in inspect.getsource(bo.draw_layers)
