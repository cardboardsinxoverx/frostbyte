"""Furniture every chart carries: the H/L stamps, the header, the graticule.

THE BUGS THESE PIN.

1. H/L came from WPC's national ArcGIS feed, so they existed on North America,
   at analysis time, and nowhere else. Every OCONUS region, every forecast hour
   and every archived hour drew isobars with no centre marked on them at all.
   mark_pressure_centers derives them from the pressure field the isobars were
   drawn from, so they are available on every map the suite draws.

   Two ways that goes wrong if written naively, both pinned below:
     * prominence measured over the DETECTION window rejects the biggest
       systems, because the deeper the low the wider it is and the less it
       rises before the window ends;
     * maximum_filter pads at the array boundary, so every corner cell is
       trivially a local extremum and stamps an H on the map frame.

2. The header put the title at the left edge and the run stamp at the right
   with nothing measuring either, so a long title ran straight underneath the
   stamp — and the charts with the longest names and the most sources were
   exactly the ones that came out unreadable.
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

import fb_banner                                              # noqa: E402
import fb_pressure_centers as hl                              # noqa: E402
import weather_maps as wm                                     # noqa: E402


EXTENT = [-130.0, -60.0, 25.0, 55.0]


def pressure_field(systems, noise=0.3):
    """A pressure grid with Gaussian systems: (lon, lat, amplitude_hPa)."""
    lon = np.arange(EXTENT[0], EXTENT[1], 0.25)
    lat = np.arange(EXTENT[2], EXTENT[3], 0.25)
    gx, gy = np.meshgrid(lon, lat)
    p = np.full(gx.shape, 1013.0)
    for lon_c, lat_c, amp in systems:
        d2 = ((gx - lon_c) * np.cos(np.deg2rad(lat_c))) ** 2 + (gy - lat_c) ** 2
        p += amp * np.exp(-d2 / (2 * 6.0 ** 2))
    if noise:
        p += noise * np.random.default_rng(0).standard_normal(p.shape)
    return gx, gy, p


@pytest.fixture
def axes():
    fig = plt.figure()
    ax = plt.axes(projection=ccrs.PlateCarree())
    ax.set_extent(EXTENT, ccrs.PlateCarree())
    yield ax
    plt.close(fig)


def stamps(ax):
    """The H/L texts that ended up on the axes."""
    return [t.get_text() for t in ax.texts]


def test_every_system_gets_its_stamp(axes):
    gx, gy, p = pressure_field([(-105.0, 45.0, -28.0),    # deep low
                                (-75.0, 35.0, -14.0),     # weaker low
                                (-118.0, 32.0, +16.0)])   # high
    assert wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT) == 3
    kinds = sorted(t[0] for t in stamps(axes))
    assert kinds == ["H", "L", "L"]


def test_a_broad_low_is_not_rejected_by_its_own_width(axes):
    """Prominence measured over the DETECTION window threw away exactly the
    systems that matter: a wide low rises barely 1 hPa before a 5-deg window
    ends. The prominence radius has to be wider than the detection radius."""
    gx, gy, p = pressure_field([(-95.0, 40.0, -14.0)])
    assert wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT) == 1
    span = EXTENT[1] - EXTENT[0]
    assert hl._scaled(span, hl.PROM_FRAC, hl.PROM_MIN, hl.PROM_MAX) > \
        hl._scaled(span, hl.NEIGH_FRAC, hl.NEIGH_MIN, hl.NEIGH_MAX)


def test_nothing_is_stamped_on_the_frame(axes):
    """maximum_filter pads the array, so the corners are free local extrema."""
    gx, gy, p = pressure_field([(-105.0, 45.0, -28.0)])
    wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT)
    edge = hl._scaled(EXTENT[1] - EXTENT[0], hl.EDGE_FRAC,
                      hl.EDGE_MIN, hl.EDGE_MAX)
    for t in axes.texts:
        lon, lat = t.get_position()
        assert EXTENT[0] + edge <= lon <= EXTENT[1] - edge
        assert EXTENT[2] + edge <= lat <= EXTENT[3] - edge


def test_a_flat_field_stamps_nothing(axes):
    """Without a prominence bar, whichever cell holds the rounding error wins
    an H — a chart asserting a centre where there is no system."""
    gx, gy, p = pressure_field([], noise=0.05)
    assert wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT) == 0


def test_one_system_gets_one_stamp(axes):
    """A single low is one centre however lumpy its grid is."""
    gx, gy, p = pressure_field([(-100.0, 40.0, -30.0)], noise=1.0)
    assert wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT) == 1


def test_the_stamp_carries_the_central_value(axes):
    gx, gy, p = pressure_field([(-100.0, 40.0, -30.0)], noise=0.0)
    wm.mark_pressure_centers(axes, gx, gy, p, extent=EXTENT)
    kind, value = stamps(axes)[0].split("\n")
    assert kind == "L"
    assert abs(int(value) - 983) <= 2, "the value is not the centre's pressure"


def test_it_never_raises(axes):
    """It runs inside the draw path of every surface product. A chart with no
    H/L is a far better outcome than no chart."""
    gx, gy, p = pressure_field([(-100.0, 40.0, -30.0)])
    assert wm.mark_pressure_centers(axes, gx, gy, None, extent=EXTENT) == 0
    assert wm.mark_pressure_centers(axes, gx, gy, np.full(p.shape, np.nan),
                                    extent=EXTENT) == 0
    assert wm.mark_pressure_centers(axes, gx, gy, p[:3, :3], extent=EXTENT) == 0


def test_the_knobs_scale_to_the_domain():
    """A state is a few degrees across and 5 deg is bigger than Georgia. Every
    threshold has to come off the span, or one set of numbers is wrong for one
    of the two trees that call this."""
    conus = hl._scaled(70.0, hl.NEIGH_FRAC, hl.NEIGH_MIN, hl.NEIGH_MAX)
    state = hl._scaled(6.0, hl.NEIGH_FRAC, hl.NEIGH_MIN, hl.NEIGH_MAX)
    assert conus == pytest.approx(5.0), "the CONUS behaviour moved"
    assert state < 1.5, "a state-scale window is still synoptic-sized"
    # ...and the caps hold at absurd spans, both ways.
    assert hl._scaled(360.0, hl.SEP_FRAC, hl.SEP_MIN, hl.SEP_MAX) == hl.SEP_MAX
    assert hl._scaled(0.5, hl.SEP_FRAC, hl.SEP_MIN, hl.SEP_MAX) == hl.SEP_MIN


def test_a_state_scale_domain_gets_its_centre(axes):
    """The case the state maps hit: a small frame holding one system. With the
    synoptic knobs the edge keep-out alone (3 deg) eats most of the state."""
    lon = np.arange(-86.0, -80.0, 0.05)
    lat = np.arange(30.0, 35.5, 0.05)
    gx, gy = np.meshgrid(lon, lat)
    d2 = ((gx + 83.0) * np.cos(np.deg2rad(32.5))) ** 2 + (gy - 32.5) ** 2
    p = 1013.0 - 9.0 * np.exp(-d2 / (2 * 1.6 ** 2))
    ext = [-86.0, -80.0, 30.0, 35.5]
    axes.set_extent(ext, ccrs.PlateCarree())
    assert wm.mark_pressure_centers(axes, gx, gy, p, extent=ext) == 1
    assert axes.texts[0].get_text().startswith("L")


# ---------------------------------------------------------------------------
# The DataArray shape the state maps and the forecast suite hold MSLP in
# ---------------------------------------------------------------------------
def _da(vals, gx, gy, pascals=False, lon360=False, one_d=False):
    import xarray as xr
    v = vals * 100.0 if pascals else vals
    lons = gx % 360 if lon360 else gx
    if one_d:
        return xr.DataArray(v, dims=("latitude", "longitude"),
                            coords={"latitude": gy[:, 0],
                                    "longitude": lons[0, :]})
    return xr.DataArray(v, dims=("y", "x"),
                        coords={"latitude": (("y", "x"), gy),
                                "longitude": (("y", "x"), lons)})


@pytest.mark.parametrize("kw", [
    {}, {"pascals": True}, {"lon360": True}, {"one_d": True},
    {"pascals": True, "lon360": True, "one_d": True},
])
def test_the_dataarray_wrapper_finds_the_same_centre(axes, kw):
    """Herbie grids arrive in pascals, on 0-360 longitudes, with 1-D or 2-D
    coordinate axes depending on the model. All four combinations have to land
    on the same low — a 101325 plotted as a millibar reading is a chart nobody
    can use."""
    gx, gy, p = pressure_field([(-100.0, 40.0, -30.0)], noise=0.0)
    n = hl.mark_pressure_centers_from_da(axes, _da(p, gx, gy, **kw),
                                         extent=EXTENT)
    assert n == 1
    kind, value = axes.texts[0].get_text().split("\n")
    assert kind == "L" and abs(int(value) - 983) <= 2


def test_the_dataarray_wrapper_survives_junk(axes):
    """It runs in the draw path of forty-nine state maps."""
    import xarray as xr
    assert hl.mark_pressure_centers_from_da(axes, None, extent=EXTENT) == 0
    assert hl.mark_pressure_centers_from_da(axes, xr.DataArray([1, 2, 3]),
                                            extent=EXTENT) == 0


# ---------------------------------------------------------------------------
# "Did the WPC fetch put a centre ON this map?"
# ---------------------------------------------------------------------------
GA = [-86.8, -80.7, 30.2, 35.8]           # a state-scale frame, from ga_wx_old.py


def edge_stamp(ax, lon, lat, extent=GA):
    """What the WPC stampers do with an off-map centre: clamp it to the frame.

        plot_lon = max(xmin, min(lon_sys, xmax))
    """
    ax.text(max(extent[0], min(lon, extent[1])),
            max(extent[2], min(lat, extent[3])), "L\n1004",
            transform=ccrs.PlateCarree())


def test_an_edge_clamped_centre_does_not_count_as_coverage(axes):
    """The bug this replaced: WPC nearly always has SOMETHING within 15 deg of
    a state, so a plain did-it-draw test made the derived fallback dead code on
    exactly the charts that needed it."""
    axes.set_extent(GA, ccrs.PlateCarree())
    before = hl.artist_snapshot(axes)
    edge_stamp(axes, -83.0, 41.0)          # a low in Ohio, pinned to the border
    edge_stamp(axes, -95.0, 33.0)          # one in Texas, pinned to the side
    assert len(axes.texts) == 2, "the fetch did draw something"
    assert hl.added_in_frame(axes, before, GA) == 0, "clamped stamps counted"


def test_a_real_in_frame_centre_does_count(axes):
    axes.set_extent(GA, ccrs.PlateCarree())
    before = hl.artist_snapshot(axes)
    edge_stamp(axes, -83.0, 41.0)
    edge_stamp(axes, -83.5, 32.8)          # inside Georgia: not clamped
    assert hl.added_in_frame(axes, before, GA) == 1


def test_the_icon_shape_is_measured_too(axes):
    """WPC's preferred path is an AnnotationBbox (icon over label), not a Text,
    and its position is on .xy rather than get_position()."""
    from matplotlib.offsetbox import AnnotationBbox, TextArea
    axes.set_extent(GA, ccrs.PlateCarree())
    before = hl.artist_snapshot(axes)
    axes.add_artist(AnnotationBbox(TextArea("L"), (-83.5, 32.8), frameon=False))
    assert hl.added_in_frame(axes, before, GA) == 1


def test_what_was_already_on_the_axes_is_not_counted(axes):
    """City names and road shields are Texts too. Only what the FETCH added
    can answer the question."""
    axes.set_extent(GA, ccrs.PlateCarree())
    axes.text(-83.5, 32.8, "Atlanta", transform=ccrs.PlateCarree())
    before = hl.artist_snapshot(axes)
    assert hl.added_in_frame(axes, before, GA) == 0


def test_the_frame_test_never_raises(axes):
    axes.set_extent(GA, ccrs.PlateCarree())
    assert hl.added_in_frame(axes, hl.artist_snapshot(axes), GA) == 0
    assert hl.added_in_frame(None, set(), GA) == 0
    assert hl.artist_snapshot(None) == set()


# ---------------------------------------------------------------------------
# The header row
# ---------------------------------------------------------------------------
LONG_TITLE = ("United States Overview Surface Analysis — MSLP, Temperature "
              "& Winds (GFS/ICON Blend)")
BUSY_STAMP = "RAP RUN 07Z · ICON RUN 06Z · NDBC BUOY · METAR"


def header(figwidth, title=LONG_TITLE, stamp=BUSY_STAMP):
    """Draw the header and return (title_box, stamp_box) in figure fractions."""
    fig = plt.figure(figsize=(figwidth, 6))
    ax = fig.add_axes([0.06, 0.16, 0.88, 0.75])
    ax.set_visible(True)
    fb_banner.draw_lite_banner(fig, title, "22 August 2026 10:45Z",
                               0.06, 0.94, stamp=stamp)
    r = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    out = []
    for t in fig.texts:
        bb = t.get_window_extent(renderer=r)
        out.append((inv.transform((bb.x0, 0))[0],
                    inv.transform((bb.x1, 0))[0], t))
    plt.close(fig)
    return out


@pytest.mark.parametrize("figwidth", [18, 14, 12, 9])
def test_the_title_never_runs_under_the_stamp(figwidth):
    (t0, t1, _title), (s0, _s1, _stamp) = header(figwidth)
    assert t1 <= s0, f"title overruns the run stamp at {figwidth} in"


def test_a_short_title_is_left_alone(axes):
    """The fit is a rescue, not a policy: a title that already fits keeps the
    size every other chart uses."""
    (_t0, _t1, title), _stamp = header(18, title="500 mb Wind Speed")
    assert title.get_fontsize() == pytest.approx(min(13.0, 0.72 * 18))
    assert "…" not in title.get_text()


def test_an_impossible_title_is_trimmed_not_overlapped():
    """Past the font floor the honest move is to admit the row is full."""
    (_t0, t1, title), (s0, _s1, _stamp) = header(9, title="Analysis " * 40)
    assert t1 <= s0
    assert title.get_text().endswith("…")


# ---------------------------------------------------------------------------
# The graticule: meridians on a dateline-recentred storm frame
# ---------------------------------------------------------------------------
# Cartopy's default LongitudeLocator reads a window whose projection was
# recentred for the antimeridian as nearly the whole globe, and hands back a
# meridian every 20-30 deg: Lowell's (CP, Sep 2026) cone drew ONE labelled
# line -- 180 -- across a 39-deg frame whose parallels ran every 5.
# marine_common.graticule_lon_locator works from the RAW window instead.
import marine_common as mc                                    # noqa: E402


def test_a_dateline_window_gets_its_meridians():
    locs = mc.graticule_lon_locator(-198.6, -159.8).locs
    assert len(locs) == 8
    assert -180.0 in locs and 165.0 in locs and -160.0 in locs


def test_the_wpac_window_wraps_the_same_way():
    """96..183.5E is the recentring comment's own example window."""
    locs = mc.graticule_lon_locator(96.0, 183.5).locs
    assert -180.0 in locs and 100.0 in locs and 170.0 in locs
    assert all(-180.0 <= v <= 180.0 for v in locs)


def test_a_tight_window_steps_down_the_ladder():
    """A compact storm frame gets a finer step, not four lonely lines."""
    locs = mc.graticule_lon_locator(-84.0, -70.0).locs      # 14 deg span
    assert 6 <= len(locs) <= 9


def test_the_meridians_survive_the_recentred_projection():
    """Render-level: the fixed ticks draw AND label on an axes recentred for
    the antimeridian, which is exactly where the default locator collapsed."""
    e0, e1 = -198.6, -159.8
    clon = ((0.5 * (e0 + e1)) + 180.0) % 360.0 - 180.0
    proj = ccrs.PlateCarree(central_longitude=clon)
    half = 0.5 * (e1 - e0)
    fig = plt.figure(figsize=(8, 5))
    try:
        ax = fig.add_axes([0.05, 0.05, 0.9, 0.9], projection=proj)
        ax.set_extent([-half, half, 10.0, 33.5], crs=proj)
        gl = ax.gridlines(draw_labels=True)
        gl.top_labels = gl.right_labels = False
        gl.xlocator = mc.graticule_lon_locator(e0, e1)
        fig.canvas.draw()
        texts = [t.get_text() for t in gl.bottom_label_artists
                 if t.get_visible()]
        assert len(texts) == 8, texts
        assert "180°" in texts and "165°E" in texts and "160°W" in texts
    finally:
        plt.close(fig)


def test_a_wide_storm_frame_keeps_the_five_degree_rhythm():
    """Lowell's advisory-41 refit framed 45.1 deg of longitude and a
    9-meridian budget dropped it to the 10-deg rung: four meridians under
    five parallels. The frames run ~2:1, so the budget is ~2x the parallel
    count and the 5-deg step holds."""
    locs = mc.graticule_lon_locator(-189.0, -143.9).locs
    assert len(locs) == 9
    assert 175.0 in locs and -180.0 in locs and -145.0 in locs


def test_a_key_bands_title_is_fitted_to_the_band():
    """The labels were always fitted; the title never was, so a long one ran
    out past both ends of the frame it names. Found on the Mideast thickness
    key at a forecast hour (2026-09-19), a quarter wider than its band."""
    import cartopy.crs as ccrs
    import matplotlib.lines as mlines
    import matplotlib.pyplot as plt

    import weather_maps as wm
    long_title = ("Thickness Reference Lines + Boxology (Thermal Advection) + "
                  "Air-Mass Origin — THE MODEL'S OWN TRANSPORT AT F024, NOT A "
                  "SECOND FORECAST · 1 bolus = 6 dam")
    for rect in ((0.20, 0.30, 0.60, 0.60), (0.085, 0.30, 0.855, 0.60)):
        fig = plt.figure(figsize=(18, 12))
        ax = fig.add_axes(rect, projection=ccrs.PlateCarree())
        ax.set_extent([22, 68, 8, 44] if rect[2] < 0.7 else [-125, -66.5, 20, 50],
                      crs=ccrs.PlateCarree())
        handles = [mlines.Line2D([], [], color='w', label=f"entry {n}")
                   for n in range(6)]
        leg = wm.draw_key_band(fig, ax, handles, long_title, rows=2)
        fig.canvas.draw()
        r = fig.canvas.get_renderer()
        ax.apply_aspect()
        band = ax.get_position().width * fig.bbox.width
        assert leg.get_title().get_window_extent(r).width <= band + 1.0, rect
        assert leg.get_title().get_fontsize() >= 6.0
        plt.close(fig)
    # a title that fits is left exactly as it was set
    fig = plt.figure(figsize=(18, 12))
    ax = fig.add_axes((0.085, 0.30, 0.855, 0.60), projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66.5, 20, 50], crs=ccrs.PlateCarree())
    short = wm.draw_key_band(fig, ax, handles, "Thickness Reference Lines", rows=1)
    other = wm.draw_key_band(fig, ax, handles, "Key", rows=1)
    assert short.get_title().get_fontsize() == other.get_title().get_fontsize()
    plt.close(fig)


# ---------------------------------------------------------------------------
# The minimal header on a WHOLE-FIGURE product
#
# The map family has had one since the Saved-look dropdown (draw_glass_map_
# header). The specialty family -- tropical tracks, intensity guidance,
# landfall boards, meteograms, wind roses -- had nothing: their legacy headers
# hand off to draw_top_banner as soon as the banner is enabled, and under
# FB_LITE that returned None, so a chart saved in the minimal look came out
# with no title, no valid time and no mark of whose it was.
# ---------------------------------------------------------------------------
def _whole_figure(reaches_top=False):
    """A specialty-plot shape: one big panel, a strip under it. With
    reaches_top the panel runs to the canvas edge, which is the case the
    header has to make room for rather than print over."""
    fig = plt.figure(figsize=(12, 9))
    top = 0.995 if reaches_top else 0.88
    ax = fig.add_axes([0.06, 0.16, 0.88, top - 0.16])
    ax.plot(np.linspace(0, 120, 50), np.linspace(40, 75, 50))
    strip = fig.add_axes([0.2, 0.06, 0.6, 0.03])
    strip.set_xticks([])
    strip.set_yticks([])
    return fig, ax


@pytest.fixture
def lite(monkeypatch):
    monkeypatch.setattr(fb_banner, "LITE", True)
    return True


def test_a_whole_figure_product_gets_the_slim_header(lite):
    """Title, run and valid time, FROSTBYTE, a hairline. The same row the
    maps wear, on the family that used to get nothing at all."""
    fig, _ax = _whole_figure()
    fb_banner.draw_top_banner(fig, "Typhoon Dujuan (WP242026) Intensity "
                              "Guidance", "valid Sat 19 Sep 2026 · 0600Z",
                              stamp="JTWC WARN 06Z")
    said = [t.get_text() for t in fig.texts]
    assert any("Dujuan" in s for s in said), said
    assert any("JTWC WARN 06Z" in s and "0600Z" in s for s in said), said
    assert fb_banner.LITE_BRAND in said, said
    assert not any("created by" in s for s in said), "the plate's byline came too"
    plt.close(fig)


def test_the_slim_header_does_not_print_over_the_data(lite):
    """A panel already at the canvas edge has no band to put a title in, so
    the FIGURE grows -- the same answer the broadcast path gives, and the one
    that leaves a hand-tuned layout intact."""
    fig, ax = _whole_figure(reaches_top=True)
    h0 = fig.get_figheight()
    y1_before = ax.get_position().y1
    fb_banner.draw_top_banner(fig, "Landfall Wind Impacts", "valid 0600Z")
    assert fig.get_figheight() > h0, "the header had nowhere to go and took it"
    assert ax.get_position().y1 < y1_before, "the panel did not slide clear"
    plt.close(fig)


def test_the_reserved_band_is_spent_on_the_chart(lite):
    """The product reserved the top for a plate that is not being drawn. That
    strip belongs to the data, which is the whole point of the minimal look."""
    fig, ax = _whole_figure()
    y1_before = ax.get_position().y1
    fb_banner.draw_top_banner(fig, "Model Intensity Guidance", "valid 0600Z")
    assert ax.get_position().y1 > y1_before, "the bald strip was left bald"
    plt.close(fig)


def test_the_legacy_plate_is_lifted_in_the_minimal_look_too(lite):
    """mark() used to decline under lite, which left the product's own plate
    on the figure. Harmless while the slim row drew nothing; a DOUBLE header
    the moment it does. tc_shear_closeup is the caller that found this."""
    fig, _ax = _whole_figure()
    marker = fb_banner.mark(fig)
    assert marker is not None, "the minimal look stopped marking"
    legacy = [fig.text(0.1, 0.93, "LEGACY PLATE TITLE"),
              fig.text(0.9, 0.93, "created by: Evan J. Lane")]
    fb_banner.replace_legacy_header(fig, "Deep-Layer Shear Close-up",
                                    "valid 0600Z", marker=marker, byline=None)
    said = [t.get_text() for t in fig.texts]
    assert "LEGACY PLATE TITLE" not in said, said
    assert not any("created by" in s for s in said), said
    assert any("Deep-Layer Shear" in s for s in said), said
    for art in legacy:
        assert art not in fig.texts
    plt.close(fig)


def test_the_broadcast_plate_is_still_the_default():
    """Minimal is a choice, not a migration. With FB_LITE off the specialty
    family gets the plate, emblem and byline it always had."""
    fig, _ax = _whole_figure()
    assert not fb_banner.lite()
    fb_banner.draw_top_banner(fig, "Model Intensity Guidance", "valid 0600Z")
    said = " ".join(t.get_text() for t in fig.texts)
    assert "created by" in said, said
    assert fb_banner.LITE_BRAND not in [t.get_text() for t in fig.texts]
    plt.close(fig)


def test_the_legacy_header_is_kept_when_the_banner_is_off(monkeypatch):
    """FB_BANNER_THEME=0 asks for the old flat header on purpose. It is the
    one caller that must still get a no-op marker, minimal or not."""
    monkeypatch.setattr(fb_banner, "LITE", True)
    monkeypatch.setenv("FB_BANNER_THEME", "0")
    fig, _ax = _whole_figure()
    assert fb_banner.mark(fig) is None
    plt.close(fig)


def test_a_tight_save_keeps_the_header_off_the_border(lite, tmp_path):
    """This family saves itself with bbox_inches='tight' and pad_inches=0, so
    whatever sits furthest out BECOMES the image edge. The row is placed with
    clear air around it and the tight box trimmed every pixel of it, printing
    the title and FROSTBYTE hard against the border with their ink shaved --
    which is what the real Dujuan intensity chart came out looking like.

    The broadcast plate never showed it: its bars run to the figure edges, so
    the crop lands on them. The minimal look gets the same anchor in the
    figure's own color."""
    fig, _ax = _whole_figure()
    fb_banner.draw_top_banner(fig, "Typhoon DUJUAN Model Intensity Guidance",
                              "19 September 2026 16:18Z")
    r = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    tops = [inv.transform((0, t.get_window_extent(renderer=r).y1))[1]
            for t in fig.texts]
    rights = [inv.transform((t.get_window_extent(renderer=r).x1, 0))[0]
              for t in fig.texts]
    assert max(tops) < 1.0 and max(rights) < 1.0, "the row is already at the edge"
    out = tmp_path / "tight.png"
    fig.savefig(out, dpi=80, bbox_inches="tight", pad_inches=0,
                facecolor=fig.get_facecolor())
    # The anchor has to reach FURTHER than the text in both directions, or the
    # crop trims back to the text and the margin is gone again.
    band = [a for a in fig.artists
            if getattr(a, "get_width", None) and a.get_width() == 1.0]
    assert band, "nothing anchors the crop"
    bb = band[0].get_window_extent(renderer=r)
    assert inv.transform((0, bb.y1))[1] >= max(tops)
    assert inv.transform((bb.x1, 0))[0] >= max(rights)
    assert out.stat().st_size > 0
    plt.close(fig)


def test_the_chart_keeps_background_under_its_foot(lite):
    """Evan, 2026-09-19: "the legend's bottom boundary is flush with the edge
    of the product, give it a little bit of extra background space below the
    legend". Same tight trim as the header's, at the other end -- the
    intensity chart pulls its legend up until an eighth of an inch of figure
    is left below it, and pad_inches=0 took every pixel of that.

    Measured off what is DRAWN rather than off y=0: a footer hanging below the
    figure would otherwise take the gutter back down with it."""
    fig = plt.figure(figsize=(12, 9))
    ax = fig.add_axes([0.06, 0.16, 0.88, 0.72])
    ax.plot([0, 1], [0, 1], label="MODEL 65/70/75")
    # a footer BELOW the figure floor, which is the case y=0 gets wrong
    foot = fig.text(0.5, -0.03, "created by: Evan J. Lane", ha="center")
    r = fig.canvas.get_renderer()
    low_before = fig.get_tightbbox(r).y0 / fig.get_figheight()
    fb_banner.draw_top_banner(fig, "Model Intensity Guidance", "valid 0600Z")
    low_after = fig.get_tightbbox(r).y0 / fig.get_figheight()
    assert low_after < low_before, "nothing was added under the foot"
    assert low_after == pytest.approx(low_before - fb_banner.LITE_FOOT,
                                      abs=1e-3), (low_before, low_after)
    assert foot in fig.texts
    plt.close(fig)


def test_the_crop_anchor_stays_behind_the_chart(lite):
    """It is the figure's own color across the whole frame. Drawn at the wrong
    zorder it is not an anchor, it is a lid."""
    fig, _ax = _whole_figure()
    fb_banner.draw_top_banner(fig, "Model Intensity Guidance", "valid 0600Z")
    band = [a for a in fig.artists
            if getattr(a, "get_width", None) and a.get_width() == 1.0]
    assert band, "nothing anchors the crop"
    assert band[0].get_zorder() < 0, "the anchor would paint over the chart"
    assert min(a.get_zorder() for a in fig.axes) >= band[0].get_zorder()
    plt.close(fig)
