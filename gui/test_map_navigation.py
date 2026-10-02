"""Mouse gestures on a live chart, and the lighter theme it wears in the app.

THE RULES THESE PIN.

1. A CLICK AND A DRAG SHARE THE LEFT BUTTON. A press that travels no further
   than CLICK_SLOP_PX is a click; anything further is a pan. Without that one
   rule, click-for-data and drag-to-pan cannot coexist on the same button and
   the map needs a modal toolbar toggle, which is exactly the thing that makes
   the matplotlib toolbar wrong for reading a map.

2. THE WHEEL ZOOMS ABOUT THE CURSOR, AND STOPS AT THE DRAWN FRAMING. Zooming
   about the CENTRE is what makes a map feel like it is fighting you when you
   chase a feature into a corner -- the thing you are pointing at has to stay
   under the pointer. And out has a floor: the product framed this extent and
   there is no more chart outside it, so past the framing the wheel only ever
   bought a smaller map adrift in a bigger pane.

3. SHIFT+DRAG MEASURES AND MUST NOT PAN. The two gestures are one button apart,
   so a measuring drag that also dragged the map would be unusable.

4. THE WHEEL HAS TO REACH THE CANVAS. It sits inside a QScrollArea, whose
   default behaviour is to scroll the viewport and swallow the event -- the
   zoom gesture would silently scroll instead.

5. LITE MODE IS FOR THE SCREEN ONLY, AND MUST NOT LEAK. A saved PNG is a
   deliverable and carries its banner, emblem, byline and watermark. If LITE
   survived a capture, the next chart SAVED from that process would come out
   stripped of its identity -- and nothing would report it.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import cartopy.crs as ccrs                               # noqa: E402
import matplotlib.pyplot as plt                          # noqa: E402
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402
from matplotlib.backend_bases import MouseEvent          # noqa: E402
from PyQt6.QtWidgets import QApplication                 # noqa: E402

import fb_banner                                         # noqa: E402
import fb_figcapture                                     # noqa: E402
import fb_watermark                                      # noqa: E402
import interactive_viewer as IV                          # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

EXTENT = [-125, -66, 23, 50]


@pytest.fixture
def page():
    """A PageView over a real cartopy map carrying a sampleable field."""
    fig = plt.figure(figsize=(8, 5))
    ax = fig.add_subplot(projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    lons = np.linspace(EXTENT[0], EXTENT[1], 60)
    lats = np.linspace(EXTENT[2], EXTENT[3], 30)
    # Field == latitude, so a readout can be checked against the position.
    ax.pcolormesh(lons, lats, np.outer(lats, np.ones_like(lons)),
                  transform=ccrs.PlateCarree())
    picked, reads = [], []
    pv = IV.PageView(IV.Page(fig, title="t"),
                     on_pick=lambda lo, la: picked.append((lo, la)),
                     on_readout=reads.append)
    pv.resize(800, 500)
    pv.show()
    app.processEvents()
    yield pv, ax, picked, reads
    plt.close(fig)


def fire(ax, canvas, name, xd, yd, key=None, scroll="up", button=1):
    x, y = ax.transData.transform((xd, yd))
    e = MouseEvent(name, canvas, x, y, button=button)
    e.inaxes, e.xdata, e.ydata, e.key = ax, xd, yd, key
    if name == "scroll_event":
        e.button = scroll
    canvas.callbacks.process(name, e)
    return e


# ---------------------------------------------------------------------------
# Rule 2 -- the wheel
# ---------------------------------------------------------------------------
def test_the_wheel_zooms(page):
    _pv, ax, _p, _r = page
    w0 = ax.get_xlim()[1] - ax.get_xlim()[0]
    fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="up")
    w1 = ax.get_xlim()[1] - ax.get_xlim()[0]
    assert w1 < w0
    assert w1 == pytest.approx(w0 / IV.ZOOM_STEP, rel=1e-6)
    fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="down")
    assert ax.get_xlim()[1] - ax.get_xlim()[0] == pytest.approx(w0, rel=1e-6)


def test_the_wheel_zooms_about_the_cursor_not_the_centre(page):
    """Rule 2. The point under the pointer stays under the pointer."""
    _pv, ax, _p, _r = page
    cx, cy = -80.0, 30.0                    # deliberately off-centre
    fire(ax, ax.figure.canvas, "scroll_event", cx, cy, scroll="up")
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    assert x0 < cx < x1 and y0 < cy < y1
    # The cursor's FRACTIONAL position in the view is what must be preserved.
    before_frac = (cx - EXTENT[0]) / (EXTENT[1] - EXTENT[0])
    after_frac = (cx - x0) / (x1 - x0)
    assert after_frac == pytest.approx(before_frac, abs=1e-6)


def test_the_wheel_will_not_zoom_out_past_the_drawn_framing(page):
    """Rule 2, the floor. There is nothing outside the product's extent."""
    _pv, ax, _p, _r = page
    home = ax.get_xlim()[1] - ax.get_xlim()[0]
    for _ in range(6):
        fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="down")
    assert ax.get_xlim()[1] - ax.get_xlim()[0] == pytest.approx(home, rel=1e-6)


def test_zooming_back_out_lands_ON_the_framing(page):
    """Not a hair inside it — is_fitted() has to agree, or the Fit button sits
    lit with nothing left to undo."""
    _pv, ax, _p, _r = page
    for _ in range(3):
        fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="up")
    assert not IV.is_fitted(ax)
    for _ in range(10):
        fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="down")
    assert IV.is_fitted(ax)


def test_zooming_in_is_still_unbounded(page):
    """The floor is one-sided: in is where the detail is."""
    _pv, ax, _p, _r = page
    w0 = ax.get_xlim()[1] - ax.get_xlim()[0]
    for _ in range(12):
        fire(ax, ax.figure.canvas, "scroll_event", -95, 38, scroll="up")
    assert (ax.get_xlim()[1] - ax.get_xlim()[0]) < w0 / 5


def test_the_scroll_area_stops_eating_the_wheel(page):
    """Rule 4."""
    pv, _ax, _p, _r = page
    assert pv._box._fb_navigable is True


# ---------------------------------------------------------------------------
# Rule 1 -- click and drag on one button
# ---------------------------------------------------------------------------
def test_a_drag_pans_and_is_not_a_click(page):
    _pv, ax, picked, _r = page
    canvas = ax.figure.canvas
    x0 = ax.get_xlim()[0]
    fire(ax, canvas, "button_press_event", -95, 38)
    fire(ax, canvas, "motion_notify_event", -90, 40)
    fire(ax, canvas, "button_release_event", -90, 40)
    assert ax.get_xlim()[0] != x0, "the drag did not pan"
    assert picked == [], "a pan fired a click"


def test_a_press_that_does_not_travel_is_a_click(page):
    """Rule 1."""
    _pv, ax, picked, _r = page
    canvas = ax.figure.canvas
    x0 = ax.get_xlim()[0]
    fire(ax, canvas, "button_press_event", -95, 38)
    fire(ax, canvas, "button_release_event", -95, 38)
    assert len(picked) == 1
    lon, lat = picked[0]
    assert lon == pytest.approx(-95, abs=0.01)
    assert lat == pytest.approx(38, abs=0.01)
    assert ax.get_xlim()[0] == x0, "a click moved the map"


# ---------------------------------------------------------------------------
# Rule 3 -- measuring
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("a,b,km", [
    ((-87.63, 41.88), (-74.01, 40.71), 1145),      # Chicago -> New York
    ((-118.24, 34.05), (-73.94, 40.67), 3940),     # LA -> New York
    ((-157.86, 21.31), (-149.90, 61.22), 4500),    # Honolulu -> Anchorage
])
def test_the_measurement_is_a_real_great_circle(a, b, km):
    got, brg = IV._great_circle(a[0], a[1], b[0], b[1])
    assert got == pytest.approx(km, rel=0.01)
    assert 0.0 <= brg < 360.0


def test_shift_drag_measures_without_panning(page):
    """Rule 3."""
    _pv, ax, _p, _r = page
    canvas = ax.figure.canvas
    x0 = ax.get_xlim()[0]
    fire(ax, canvas, "button_press_event", -87.63, 41.88, key="shift")
    fire(ax, canvas, "motion_notify_event", -74.01, 40.71, key="shift")
    _cids, state = ax._fb_nav
    assert state["line"] is not None, "no measuring leg was drawn"
    label = state["label"].get_text()
    assert "km" in label and "nm" in label and "°" in label
    assert ax.get_xlim()[0] == x0, "measuring panned the map"


def test_a_measuring_drag_is_not_a_click(page):
    _pv, ax, picked, _r = page
    canvas = ax.figure.canvas
    fire(ax, canvas, "button_press_event", -95, 38, key="shift")
    fire(ax, canvas, "button_release_event", -95, 38, key="shift")
    assert picked == []


# ---------------------------------------------------------------------------
# The readout
# ---------------------------------------------------------------------------
def test_the_readout_gives_position_and_value(page):
    _pv, ax, _p, reads = page
    fire(ax, ax.figure.canvas, "motion_notify_event", -95, 38)
    text = reads[-1]
    assert "38.00°N" in text and "95.00°W" in text
    # The field IS the latitude, so the sampled value has to agree with it.
    assert "37." in text or "38." in text


def test_the_readout_degrades_to_position_where_no_artist_can_answer():
    """Filled contours cannot report a value -- matplotlib has no way to invert
    a contour set. The readout must say position rather than invent a number."""
    fig = plt.figure(figsize=(6, 4))
    ax = fig.add_subplot(projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=ccrs.PlateCarree())
    lons = np.linspace(EXTENT[0], EXTENT[1], 40)
    lats = np.linspace(EXTENT[2], EXTENT[3], 20)
    ax.contourf(lons, lats, np.outer(lats, np.ones_like(lons)),
                transform=ccrs.PlateCarree())
    reads = []
    IV.enable_map_navigation(ax, on_readout=reads.append)
    fire(ax, fig.canvas, "motion_notify_event", -95, 38)
    assert reads[-1] is not None and "38.00°N" in reads[-1]
    assert "·" not in reads[-1], "a value was reported for a contour set"
    plt.close(fig)


def test_leaving_the_axes_clears_the_readout(page):
    _pv, ax, _p, reads = page
    fire(ax, ax.figure.canvas, "motion_notify_event", -95, 38)
    assert reads[-1]
    ax.figure.canvas.callbacks.process(
        "axes_leave_event", MouseEvent("axes_leave_event", ax.figure.canvas, 0, 0))
    assert reads[-1] is None


# ---------------------------------------------------------------------------
# Rule 5 -- the lighter in-app theme
# ---------------------------------------------------------------------------
def test_lite_is_off_by_default():
    """The saved PNG is the default product and keeps all its furniture."""
    assert fb_banner.LITE is False
    assert fb_watermark.LITE is False


def test_capture_turns_lite_on_and_puts_it_back():
    seen = {}

    def fake_main(_argv):
        seen["banner"] = fb_banner.LITE
        seen["watermark"] = fb_watermark.LITE

    fb_figcapture.run(fake_main, [])
    assert seen == {"banner": True, "watermark": True}
    assert fb_banner.LITE is False and fb_watermark.LITE is False


def test_lite_does_not_leak_when_a_render_blows_up():
    """Rule 5. A failed interactive render must not strip the next SAVED chart
    of its banner -- a deliverable quietly missing its identity, reported by
    nothing."""
    def boom(_argv):
        raise RuntimeError("render exploded")

    with pytest.raises(RuntimeError):
        fb_figcapture.run(boom, [])
    assert fb_banner.LITE is False and fb_watermark.LITE is False


def test_the_wheel_zooms_the_MAP_not_the_whole_picture():
    """The gesture must change the geography under the frame, never the size of
    the picture. If it scaled the figure instead, the colorbar and legend would
    grow with it and the chart would just become a bigger version of itself --
    which is what the scroll area used to do with a wheel notch."""
    import cartopy.crs as _ccrs
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75], projection=_ccrs.PlateCarree())
    ax.set_extent(EXTENT, crs=_ccrs.PlateCarree())
    cb = fig.add_axes([0.10, 0.06, 0.80, 0.03])
    IV.enable_map_navigation(ax)
    before = dict(size=tuple(fig.get_size_inches()), dpi=fig.get_dpi(),
                  map_box=ax.get_position().bounds,
                  cbar_box=cb.get_position().bounds,
                  cbar_xlim=cb.get_xlim())
    span0 = ax.get_xlim()[1] - ax.get_xlim()[0]
    for _ in range(3):
        fire(ax, fig.canvas, "scroll_event", -95, 38, scroll="up")
    assert ax.get_xlim()[1] - ax.get_xlim()[0] < span0 / 1.5, "the map did not zoom"
    assert tuple(fig.get_size_inches()) == before["size"], "the FIGURE resized"
    assert fig.get_dpi() == before["dpi"], "the figure was rescaled"
    # approx, not equality: cartopy re-runs apply_aspect on every draw, so the
    # box comes back differing in the last bit. A last-bit wobble is not the
    # figure being rescaled; a real rescale moves it by percent.
    assert ax.get_position().bounds == pytest.approx(before["map_box"], abs=1e-9), \
        "the map box moved"
    assert cb.get_position().bounds == pytest.approx(before["cbar_box"], abs=1e-9), \
        "the colorbar moved"
    assert cb.get_xlim() == before["cbar_xlim"], "the colorbar rescaled"
    plt.close(fig)


def test_lite_mode_still_titles_the_chart():
    """No plate, but a title. A chart with no title cannot be screenshotted,
    described, or told apart from the one you looked at thirty seconds ago."""
    fig = plt.figure(figsize=(18, 11))
    fig.add_axes([0.085, 0.16, 0.855, 0.75])
    fb_banner.LITE = True
    try:
        fb_banner.draw_banner(fig, "500-hPa Vorticity", "22 Aug 2026 12Z",
                              0.0, 1.0, stamp="RAP RUN 12Z")
        texts = [t.get_text() for t in fig.texts]
        assert any("500-hPa Vorticity" in t for t in texts)
        # the minimal row says a run short: "RAP 12Z" (fb_banner.compact_stamp)
        assert any(fb_banner.compact_stamp("RAP RUN 12Z") in t for t in texts)
        # ...and none of the print furniture came with it.
        assert not any("created by" in t for t in texts)
        assert len(fig.texts) <= 3, f"lite header drew extra furniture: {texts}"
    finally:
        fb_banner.LITE = False
        plt.close(fig)


def test_the_lite_title_lines_up_with_the_map():
    """Aligned to the map's edges, not the figure's. A title flush to the
    figure edge while the map is inset reads as a mistake."""
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
    fb_banner.LITE = True
    try:
        fb_banner.draw_banner(fig, "Title", "sub", 0.0, 1.0)
        left = [t for t in fig.texts if t.get_text() == "Title"][0]
        assert left.get_position()[0] == pytest.approx(ax.get_position().x0)
    finally:
        fb_banner.LITE = False
        plt.close(fig)


def test_the_reclaim_leaves_room_for_the_lite_title():
    """The two numbers have to agree or the title lands on the data."""
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
    fig.add_axes([0.10, 0.06, 0.80, 0.03])
    fb_figcapture._reclaim_header_space(fig)
    assert ax.get_position().y1 <= 1.0 - fb_banner.LITE_BAND
    plt.close(fig)


def test_the_print_furniture_actually_stops_drawing_in_lite_mode():
    """The tamper-evident background and the ghost watermark are for a saved
    deliverable. Lite mode is the screen, so they draw nothing at all.

    THE HEADER IS NO LONGER IN THAT COMPANY. Until 2026-09-19 the minimal look
    drew no header either, and a whole-figure product saved in it came out with
    no title, no valid time and no mark of whose it was. draw_top_banner now
    draws the slim row instead, and mark() marks, so the product's own legacy
    plate can be lifted off from under it -- test_chart_furniture.py holds that
    contract. What stays pinned here is that the PRINT furniture did not come
    along with it.
    """
    fig = plt.figure(figsize=(6, 4))
    fb_banner.LITE = fb_watermark.LITE = True
    try:
        before = len(fig.axes) + len(fig.artists) + len(fig.texts)
        assert fb_watermark.draw_dynamic_background(fig) is None
        after = len(fig.axes) + len(fig.artists) + len(fig.texts)
        assert after == before, "lite mode still drew print furniture"
        # ...and the slim row IS drawn, with the brand and without the byline.
        assert fb_banner.draw_top_banner(fig, "title") is not None
        said = [t.get_text() for t in fig.texts]
        assert fb_banner.LITE_BRAND in said, said
        assert not any("created by" in s for s in said), said
    finally:
        fb_banner.LITE = fb_watermark.LITE = False
        plt.close(fig)


# ---------------------------------------------------------------------------
# Reclaiming the strip the banner used to occupy
# ---------------------------------------------------------------------------
def test_the_map_grows_into_the_vacated_header_strip():
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])     # the products' own rect
    cb = fig.add_axes([0.10, 0.06, 0.80, 0.03])       # colorbar beneath it
    fb_figcapture._reclaim_header_space(fig)
    # Grows, but stops short of the top: the slim title needs that band.
    assert ax.get_position().y1 > 0.93
    assert ax.get_position().y1 <= 1.0 - fb_banner.LITE_BAND
    assert cb.get_position().y1 == pytest.approx(0.09), "the colorbar moved"
    # Only UP: an equal-aspect map must keep its horizontal framing.
    assert ax.get_position().x0 == pytest.approx(0.085)
    assert ax.get_position().width == pytest.approx(0.855)
    plt.close(fig)


def test_a_product_with_something_up_there_is_left_alone():
    """The guard that protects a hand-tuned layout from this optimization."""
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.70])
    fig.add_axes([0.10, 0.90, 0.80, 0.06])            # a panel in the strip
    before = ax.get_position().y1
    fb_figcapture._reclaim_header_space(fig)
    assert ax.get_position().y1 == pytest.approx(before)
    plt.close(fig)


def test_a_full_frame_product_is_left_alone():
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.05, 0.05, 0.90, 0.94])
    before = ax.get_position().y1
    fb_figcapture._reclaim_header_space(fig)
    assert ax.get_position().y1 == pytest.approx(before)
    plt.close(fig)


def test_a_side_colorbar_stays_lined_up_with_the_map():
    """Growing an aspect-locked map's box re-centers its frame higher; the
    bar beside it has to come along. The tropical ensembles' left MSLP bar
    hung ~0.3" below the map in the minimal look until 2026-09-24."""
    import cartopy.crs as ccrs
    fw, fh = 13.29, 9.51
    fig = plt.figure(figsize=(fw, fh))
    ax = fig.add_axes([1.55 / fw, 1.55 / fh, 11.29 / fw, 6.74 / fh],
                      projection=ccrs.PlateCarree())
    ax.set_extent([-130, -130 + 25 * 11.29 / 6.74, 12, 37],
                  crs=ccrs.PlateCarree())
    bar = fig.add_axes([0.80 / fw, 1.55 / fh, 0.15 / fw, 6.74 / fh])
    under = fig.add_axes([0.30, 0.02, 0.40, 0.08])    # legend strip below
    fb_figcapture._reclaim_header_space(fig)
    fig.canvas.draw()
    frame = ax.get_position(original=False)
    got = bar.get_position(original=True)
    assert got.y0 == pytest.approx(frame.y0, abs=1e-3)
    assert got.y1 == pytest.approx(frame.y1, abs=1e-3)
    assert got.x0 == pytest.approx(0.80 / fw), "the bar moved sideways"
    assert under.get_position().y1 == pytest.approx(0.10), "the legend moved"
    plt.close(fig)


def test_a_twin_axis_is_not_carried_twice():
    """twinx shares the plot's box and matplotlib moves the pair together.
    Carrying the twin as a companion stretched it again and pulled the plot
    up into the header (the TC shear chart, 2026-09-24)."""
    fig = plt.figure(figsize=(13, 8.5))
    ax = fig.add_axes([0.07, 0.12, 0.86, 0.78])
    twin = ax.twinx()
    fb_figcapture._reclaim_header_space(fig)
    top = 1.0 - fb_banner.LITE_BAND - 0.008
    assert ax.get_position().y1 == pytest.approx(top)
    assert twin.get_position().y1 == pytest.approx(top)
    plt.close(fig)


def test_reclaim_never_raises():
    """A bald strip is cosmetic; a crash in the capture path is not."""
    fb_figcapture._reclaim_header_space(plt.figure())
    fb_figcapture._reclaim_header_space(None)


# ---------------------------------------------------------------------------
# Jet streak line shading, and the hatched jet max
# ---------------------------------------------------------------------------
def _streak_field(peak_kt=160.0):
    y, x = np.mgrid[20:55:0.25, -125:-66:0.25]
    amp = peak_kt - 40.0
    return x, y, 40 + amp * np.exp(-(((x + 95) / 9.0) ** 2 + ((y - 42) / 3.0) ** 2))


def test_the_streak_lines_start_mid_gray_and_darken():
    """Shade carries speed, so how fast a ring is reads without finding its
    label. Starts at 0.5 because anything lighter disappears into the bright
    wind fill the rings sit on."""
    import weather_maps as wm
    grays = [c[0] for c in wm.streak_line_grays([80, 100, 120, 140, 160])]
    # Starts just under mid-gray: lighter than that and the ring disappears
    # into the bright wind fill it sits on.
    assert 0.40 <= grays[0] <= 0.50
    assert all(grays[i] > grays[i + 1] for i in range(len(grays) - 1)), \
        "the ramp does not darken with speed"
    assert grays[-1] >= 0.04, "the innermost ring went black and lost its casing"


@pytest.mark.parametrize("levels", [[], [80], [80, 100], [60, 80, 100, 120, 140]])
def test_the_gray_ramp_survives_any_ladder_length(levels):
    """The ladder is trimmed per class and per regime, so its length varies
    run to run -- a ramp that assumed 4 rings would divide by zero on 1."""
    import weather_maps as wm
    grays = wm.streak_line_grays(levels)
    assert len(grays) == len(levels)
    assert all(0.0 <= c[0] <= 0.5 for c in grays)


def test_the_jet_max_is_hatched_when_it_stands_above_its_isotach():
    import weather_maps as wm
    x, y, field = _streak_field(peak_kt=160.0)
    fig, ax = plt.subplots(figsize=(9, 5))
    cs = wm.hatch_jet_max(ax, x, y, field, -95.0, 42.0,
                          [80, 100, 120, 140], "#00BFFF")
    assert cs is not None
    fc = cs.get_facecolor()
    assert fc.size == 0 or float(np.atleast_2d(fc)[0][3]) == 0.0, \
        "the hatch became a fill and hid the chart underneath"
    assert float(np.atleast_1d(cs.get_linewidth())[0]) == 0.0
    plt.close(fig)


def test_the_hatch_fills_the_innermost_ring():
    """The innermost closing ring IS the jet max line. Pinned as a number
    because it is the whole selection rule. levels goes in as an ndarray
    here because that is what the call site passes (the fill's levels
    array) -- a list-only code path shipped a `levels or []` crash once."""
    import weather_maps as wm
    x, y, field = _streak_field(peak_kt=160.0)
    fig, ax = plt.subplots(figsize=(9, 5))
    cs = wm.hatch_jet_max(ax, x, y, field, -95.0, 42.0,
                          np.array([80, 100, 120, 140]), "#00BFFF")
    assert cs is not None
    assert float(min(cs.levels)) == pytest.approx(140.0)
    plt.close(fig)


def test_no_star_no_oval():
    """v2 of Evan's complaint: hatching closed FIELD maxima grew green ovals
    on every 30 kt terrain bump. The hatch is keyed to the seeder's stars
    now -- and a starless flat corner draws nothing even when asked."""
    import weather_maps as wm
    x, y, field = _streak_field(peak_kt=160.0)
    fig, ax = plt.subplots(figsize=(9, 5))
    # far from the jet, the 40 kt background cannot close a ring of its own
    assert wm.hatch_jet_max(ax, x, y, field, -70.0, 25.0,
                            [80, 100, 120, 140], "#00BFFF") is None
    plt.close(fig)


def test_every_starred_maximum_gets_its_own_oval():
    """Round one of the complaint: bounding at the ladder's one TOP rung
    hatched only the strongest max, so secondary stars sat bare. One call
    per star, one oval per call."""
    import weather_maps as wm
    y, x = np.mgrid[20:55:0.25, -125:-66:0.25]
    field = 40.0
    for cx in (-110.0, -95.0, -80.0):
        field = field + 110 * np.exp(-(((x - cx) / 5.0) ** 2 + ((y - 42) / 2.5) ** 2))
    rung = np.full(field.shape, np.nan)
    fig, ax = plt.subplots(figsize=(9, 5))
    for cx in (-110.0, -95.0, -80.0):
        cs = wm.hatch_jet_max(ax, x, y, field, cx, 42.0,
                              [80, 100, 120, 140], "#00BFFF", rung_out=rung)
        assert cs is not None, f"star at {cx} stayed bare"
        i = np.argmin(np.abs(y[:, 0] - 42)), np.argmin(np.abs(x[0, :] - cx))
        assert np.isfinite(rung[i])
    plt.close(fig)


def test_a_weaker_core_closes_at_its_own_lower_rung():
    """A 105 kt core downstream of a 150 kt core bounds at 100, not at the
    ladder's top rung -- its oval is its own innermost ring."""
    import weather_maps as wm
    y, x = np.mgrid[20:55:0.25, -125:-66:0.25]
    strong = 40 + 110 * np.exp(-(((x + 110) / 5.0) ** 2 + ((y - 42) / 2.5) ** 2))
    weak = 40 + 65 * np.exp(-(((x + 80) / 5.0) ** 2 + ((y - 42) / 2.5) ** 2))
    field = np.maximum(strong, weak)          # peaks 150 and 105, far apart
    rung = np.full(field.shape, np.nan)
    fig, ax = plt.subplots(figsize=(9, 5))
    for cx in (-110.0, -80.0):
        assert wm.hatch_jet_max(ax, x, y, field, cx, 42.0,
                                [80, 100, 120, 140], "#00BFFF",
                                rung_out=rung) is not None
    ws = np.argmin(np.abs(y[:, 0] - 42)), np.argmin(np.abs(x[0, :] + 110))
    ww = np.argmin(np.abs(y[:, 0] - 42)), np.argmin(np.abs(x[0, :] + 80))
    assert rung[ws] == pytest.approx(140.0)
    assert rung[ww] == pytest.approx(100.0)
    plt.close(fig)


def test_a_shoulder_core_grows_its_ring_off_the_ladder():
    """A shoulder max whose saddle sits above every rung under its peak
    closes at no ladder rung -- the bound climbs in 2 kt steps until the
    ring pinches off above the saddle and is this core's alone."""
    import weather_maps as wm
    y, x = np.mgrid[20:55:0.25, -125:-66:0.25]
    strong = 40 + 110 * np.exp(-(((x + 100) / 9.0) ** 2 + ((y - 42) / 3.0) ** 2))
    weak = 40 + 56 * np.exp(-(((x + 90) / 4.0) ** 2 + ((y - 42) / 3.0) ** 2))
    field = np.maximum(strong, weak)   # peaks 150 and 96, saddle ~87 kt
    levels = [80, 100, 120, 140]
    rung = np.full(field.shape, np.nan)
    fig, ax = plt.subplots(figsize=(9, 5))
    assert wm.hatch_jet_max(ax, x, y, field, -100.0, 42.0, levels,
                            "#00BFFF", rung_out=rung) is not None
    cs = wm.hatch_jet_max(ax, x, y, field, -90.0, 42.0, levels,
                          "#00BFFF", rung_out=rung)
    assert cs is not None
    wi = np.argmin(np.abs(y[:, 0] - 42)), np.argmin(np.abs(x[0, :] + 90))
    assert 80.0 < rung[wi] < 96.0      # off-ladder, above the saddle
    # A star already inside an oval draws nothing more.
    assert wm.hatch_jet_max(ax, x, y, field, -100.0, 42.0, levels,
                            "#00BFFF", rung_out=rung) is None
    plt.close(fig)


def test_a_grazing_peak_bounds_one_rung_down():
    """A 140.5 kt max over a 140 rung closes a two-cell sliver there -- a
    green speck that reads as a bare star at chart scale (seen live on a
    100.1 kt Maine max over its 100 rung). Grazing cases take the next rung
    down, where the oval has body."""
    import weather_maps as wm
    x, y, field = _streak_field(peak_kt=140.5)
    fig, ax = plt.subplots(figsize=(9, 5))
    cs = wm.hatch_jet_max(ax, x, y, field, -95.0, 42.0,
                          [80, 100, 120, 140], "#00BFFF")
    assert cs is not None
    assert float(min(cs.levels)) == pytest.approx(120.0)
    plt.close(fig)


def test_an_arc_cut_by_a_mask_draws_no_oval():
    """A region cut by a masked (NaN) zone has no closed isotach, only an
    open ARC -- drawing those scattered green fragments along every class
    and vortex boundary. Closure is required or nothing lands."""
    import weather_maps as wm
    x, y, field = _streak_field(peak_kt=160.0)
    field[:, np.abs(x[0, :] + 95.0) < 0.3] = np.nan   # slice through the max
    fig, ax = plt.subplots(figsize=(9, 5))
    assert wm.hatch_jet_max(ax, x, y, field, -96.5, 42.0,
                            [80, 100, 120, 140], "#00BFFF") is None
    plt.close(fig)


def test_a_core_on_the_grid_edge_still_gets_its_oval():
    """The grid edge is NOT a mask cut: a Pacific jet entering from BC has
    maxima whose isotachs run off the domain, and demanding full closure
    there left every near-edge star bare (seen live: three PNW cores with
    nothing). The oval draws clipped at the frame, like any real chart."""
    import weather_maps as wm
    y, x = np.mgrid[20:55:0.25, -125:-66:0.25]
    field = 40 + 120 * np.exp(-(((x + 125) / 9.0) ** 2 + ((y - 42) / 3.0) ** 2))
    fig, ax = plt.subplots(figsize=(9, 5))
    assert wm.hatch_jet_max(ax, x, y, field, -125.0, 42.0,
                            [80, 100, 120, 140], "#00BFFF") is not None
    plt.close(fig)


@pytest.mark.parametrize("levels", [[], [80, 100]])
def test_jet_max_hatching_declines_rather_than_raising(levels):
    """On an all-NaN field this legitimately draws nothing at all."""
    import weather_maps as wm
    x, y, field = _streak_field()
    field = np.full_like(field, np.nan)
    fig, ax = plt.subplots(figsize=(9, 5))
    assert wm.hatch_jet_max(ax, x, y, field, -95.0, 42.0,
                            levels, "#00BFFF") is None
    plt.close(fig)


# ---------------------------------------------------------------------------
# Rule 4 -- a gesture is ONE draw
# ---------------------------------------------------------------------------
def test_a_swipe_is_one_redraw_not_thirty(page):
    """These figures take seconds to render -- a GOES raster re-warped by
    cartopy, 10m vectors, zone-resolved WWA fills -- and navigation used to
    schedule that render on EVERY mouse move, so a swipe was a slideshow.
    During the gesture the frame is a slid pixmap (_NavPreview); the real
    draw happens once, on release. The limits still track every move."""
    _pv, ax, _p, _r = page
    canvas = ax.figure.canvas
    calls = []
    orig = canvas.draw_idle
    canvas.draw_idle = lambda *a, **k: calls.append(1)
    try:
        x0 = ax.get_xlim()
        fire(ax, canvas, "button_press_event", -95, 38)
        for i in range(30):
            fire(ax, canvas, "motion_notify_event",
                 -95 - 0.2 * (i + 1), 38 + 0.1 * (i + 1))
        assert not calls, "the drag itself scheduled full redraws"
        assert ax.get_xlim() != x0, "the limits stopped tracking the drag"
        fire(ax, canvas, "button_release_event", -101, 41)
        assert len(calls) == 1, "release should schedule exactly one draw"
    finally:
        canvas.draw_idle = orig


def test_the_wheel_defers_its_draw_to_the_settle_timer(page):
    """Five notches used to be five full renders. Now the limits move five
    times, the pixmap scales five times, and the expensive draw waits on
    the settle timer instead of riding every notch."""
    _pv, ax, _p, _r = page
    canvas = ax.figure.canvas
    calls = []
    orig = canvas.draw_idle
    canvas.draw_idle = lambda *a, **k: calls.append(1)
    try:
        w0 = ax.get_xlim()[1] - ax.get_xlim()[0]
        for _ in range(5):
            fire(ax, canvas, "scroll_event", -95, 38, scroll="up")
        assert not calls, "the wheel notches scheduled full redraws"
        assert (ax.get_xlim()[1] - ax.get_xlim()[0]) < w0
    finally:
        canvas.draw_idle = orig


# --- the minimal header's second row, and the forecast hour (2026-09-19) ---

def test_the_lite_header_carries_the_brand_on_its_own_row_when_asked():
    """Evan: "i want FROSTBYTE written in the light blue text at the top right
    ... on a new row below the existing blue text. same text size, no bold",
    and then "align FROSTBYTE text to the right side of the image"."""
    for size in ((18, 12.3), (18, 6.0), (7, 5)):          # tall, short, small
        fig = plt.figure(figsize=size)
        ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
        rule = fb_banner.draw_lite_banner(
            fig, "GFS F030 Forecast", "Sun 20 Sep 2026 0600Z", 0.0, 1.0,
            stamp="GFS RUN 00Z", brand="FROSTBYTE")
        fig.canvas.draw()
        brand = [t for t in fig.texts if t.get_text() == fb_banner.LITE_BRAND]
        when = [t for t in fig.texts
                if fb_banner.compact_stamp("GFS RUN 00Z") in t.get_text()]
        assert len(brand) == 1 and len(when) == 1
        brand, when = brand[0], when[0]
        assert brand.get_fontsize() == pytest.approx(when.get_fontsize()), "same size"
        assert brand.get_fontweight() in ("normal", 400), "no bold"
        assert brand.get_color() == when.get_color(), "the same light blue"
        assert brand.get_ha() == "right"
        assert brand.get_position()[0] == pytest.approx(ax.get_position().x1), \
            "flush with the right side of the image"
        r = fig.canvas.get_renderer()
        b, w = brand.get_window_extent(r), when.get_window_extent(r)
        rule_y = fig.transFigure.transform((0, rule.get_ydata()[0]))[1]
        assert b.y1 <= w.y0 + 1.0, f"{size}: not a row of its own below the first"
        assert b.y0 >= rule_y, f"{size}: the second row runs into the rule"
        assert w.y1 <= fig.bbox.height, f"{size}: the first row was pushed off the top"
        plt.close(fig)


def test_no_brand_is_asked_for_means_no_second_row():
    fig = plt.figure(figsize=(18, 11))
    fig.add_axes([0.085, 0.16, 0.855, 0.75])
    fb_banner.draw_lite_banner(fig, "Title", "sub", 0.0, 1.0, stamp="RAP RUN 12Z")
    assert len(fig.texts) == 2
    plt.close(fig)


def _lite_header_stamp(monkeypatch, hour, f000=False):
    import weather_maps as wm
    seen = {}
    monkeypatch.setattr(fb_banner, "LITE", True)
    monkeypatch.setattr(wm, "FORECAST_HOUR", hour)
    monkeypatch.setattr(wm, "FORECAST_F000", f000)
    monkeypatch.setattr(fb_banner, "take_stamp", lambda: "GFS RUN 00Z")
    monkeypatch.setattr(fb_banner, "draw_banner",
                        lambda fig, title, sub, *a, **kw: seen.update(kw, title=title))
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
    try:
        wm.draw_glass_map_header(fig, "T", "20 September 2026 06:00Z",
                                 x0=0.085, width=0.855, ax=ax)
    finally:
        plt.close(fig)
    return seen


def test_a_forecast_frame_says_its_hour_in_the_blue_row(monkeypatch):
    """"include the hour number of the model in the blue text up top too" --
    "FHxxx", three digits: GFS and ECMWF run past F099."""
    seen = _lite_header_stamp(monkeypatch, 30)
    assert seen["stamp"] == "GFS RUN 00Z · FH030"
    assert seen["lite_brand"] == fb_banner.LITE_BRAND
    assert _lite_header_stamp(monkeypatch, 120)["stamp"].endswith("FH120")


def test_the_hour_leaves_the_white_title_for_the_blue_row(monkeypatch):
    """Evan, 2026-09-19: "i decided to put the forecast hour in the blue text
    part, can you remove it from the white text part of the title". One row,
    two kinds of type, and the same fact was in both."""
    seen = {}
    import weather_maps as wm
    monkeypatch.setattr(fb_banner, "LITE", True)
    monkeypatch.setattr(wm, "FORECAST_HOUR", 108)
    monkeypatch.setattr(fb_banner, "take_stamp", lambda: "GFS RUN 06Z")
    monkeypatch.setattr(fb_banner, "draw_banner",
                        lambda fig, title, sub, *a, **kw: seen.update(kw, title=title))
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
    try:
        wm.draw_glass_map_header(
            fig, "CONUS Surface F108 Forecast \u2014 MSLP, Temperature & Winds "
                 "(GFS 0.25\u00b0)", "20 September 2026 06:00Z",
            x0=0.085, width=0.855, ax=ax)
    finally:
        plt.close(fig)
    assert seen["title"] == ("CONUS Surface Forecast \u2014 MSLP, Temperature & "
                             "Winds (GFS 0.25\u00b0)")
    assert seen["stamp"].endswith("FH108"), "said once, in the blue row"


def test_the_title_keeps_its_hour_on_the_broadcast_plate(monkeypatch):
    """The plate has no blue row and nowhere else that carries the hour, so a
    saved product's title is left alone."""
    seen = {}
    import weather_maps as wm
    monkeypatch.setattr(fb_banner, "LITE", False)
    monkeypatch.setattr(wm, "FORECAST_HOUR", 108)
    monkeypatch.setattr(fb_banner, "draw_banner",
                        lambda fig, title, sub, *a, **kw: seen.update(kw, title=title))
    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_axes([0.085, 0.16, 0.855, 0.75])
    try:
        wm.draw_glass_map_header(fig, "CONUS Surface F108 Forecast \u2014 MSLP",
                                 "20 September 2026 06:00Z",
                                 x0=0.085, width=0.855, ax=ax)
    finally:
        plt.close(fig)
    assert seen["title"] == "CONUS Surface F108 Forecast \u2014 MSLP", \
        "the saved look lost the only place it says the hour"


def test_a_title_with_no_hour_in_it_is_left_alone():
    assert fb_banner.strip_forecast_hour(
        "United States Overview Surface Analysis \u2014 MSLP") == \
        "United States Overview Surface Analysis \u2014 MSLP"
    assert fb_banner.strip_forecast_hour("GFS 500mb F006 Forecast \u2014 Heights") == \
        "GFS 500mb Forecast \u2014 Heights"
    assert fb_banner.strip_forecast_hour("HAFS-A \u00b7 10 m wind (F048)") == \
        "HAFS-A \u00b7 10 m wind"


def test_an_analysis_carries_no_forecast_hour(monkeypatch):
    """"does the analysis need that FH stamp?" It does not. The one hour zero
    that does is forecast_maps' F000, a frame of a fan like any other."""
    assert _lite_header_stamp(monkeypatch, 0)["stamp"] == "GFS RUN 00Z"
    assert _lite_header_stamp(monkeypatch, 0, f000=True)["stamp"].endswith("FH000")
    import inspect

    import forecast_maps as fm
    import weather_maps as wm
    assert "wm.FORECAST_F000 = True" in inspect.getsource(fm.main)
    assert "FORECAST_F000" in wm._ENGINE_HOOKS and wm._ENGINE_DEFAULTS["FORECAST_F000"] is False
