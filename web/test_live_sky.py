"""The Live Sky panel: the astro dome on a clock.

THE BUGS THESE PIN.

1. The glyph memo. The Sun and Moon discs cost ~120 ms a pair to build, and the
   first cut quantized its cache key to one degree of altitude — which the sky
   crosses in four minutes, so the key turned over on every single frame and the
   memo never hit once. It cost 73 ms of every frame to look like a cache. The
   key is quantized to what the eye actually resolves now, and `frame()` is
   sub-millisecond because of it.

2. The dome's aspect. `make_polar_sky_panel` draws an ellipse squashed to
   DOME_TILT, so an axes of any other shape leaves it floating in dead canvas —
   a square one wastes a third of the panel. The poster's own standalone dome is
   a 0.64-aspect rect for exactly this reason.

3. Resolution. The panel follows its window up to 1080p, and it does that by
   moving the DPI rather than the figure size: points are points, so growing the
   figure at fixed dpi would shrink the type against the sky and the panel would
   not be the same picture at two sizes.

4. Changing speed must not move the sky. The clock re-anchors on the current
   instant when the rate changes; without that, switching from real time to a
   day-per-ten-seconds jumps the sky by however long the window had been open
   multiplied by the new rate.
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
import time
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                              # noqa: E402
matplotlib.use("Agg")

import ephem                                                   # noqa: E402
import numpy as np                                             # noqa: E402
import pytest                                                  # noqa: E402
import pytz                                                    # noqa: E402

import astro                                                   # noqa: E402
import fb_live_sky as L                                        # noqa: E402


@pytest.fixture(scope="module")
def model():
    return L.SkyModel("KATL")


# ---------------------------------------------------------------------------
# The clock
# ---------------------------------------------------------------------------
def test_real_time_tracks_the_wall_clock():
    c = L.SkyClock(1.0)
    a = c.now()
    time.sleep(0.30)
    assert 0.2 < (c.now() - a).total_seconds() < 0.8


def test_a_compressed_rate_runs_fast():
    c = L.SkyClock(3600.0)
    a = c.now()
    time.sleep(0.30)
    walked = (c.now() - a).total_seconds()
    assert 700 < walked < 2200          # ~0.3 s * 3600, loose for a busy box


def test_changing_speed_does_not_move_the_sky():
    """Bug 4: re-anchor, don't recompute from the original anchor."""
    c = L.SkyClock(1.0)
    time.sleep(0.20)
    before = c.now()
    c.set_rate(8640.0)
    assert abs((c.now() - before).total_seconds()) < 5.0


def test_pause_holds_and_resumes_where_it_stopped():
    c = L.SkyClock(3600.0)
    c.set_paused(True)
    a = c.now()
    time.sleep(0.25)
    assert c.now() == a
    c.set_paused(False)
    time.sleep(0.20)
    assert c.now() > a


def test_scrub_pins_to_an_offset_from_the_real_now():
    c = L.SkyClock(1.0)
    c.scrub(-12 * 3600)
    assert -12.02 < c.seconds_from_now() / 3600.0 < -11.98
    c.release()
    assert c.offset is None


def test_now_comes_back_to_now():
    c = L.SkyClock(8640.0)
    c.scrub(6 * 3600)
    c.reset_to_now()
    assert abs(c.seconds_from_now()) < 1.0
    assert not c.paused


# ---------------------------------------------------------------------------
# The frame
# ---------------------------------------------------------------------------
def test_a_frame_agrees_with_ephem(model):
    """The panel is only worth animating if it is right."""
    when = L.SkyClock().now()
    f = model.frame(when)

    obs = ephem.Observer()
    obs.lat, obs.lon = str(model.lat), str(model.lon)
    obs.elevation, obs.pressure = 0, 0
    obs.date = ephem.Date(when)
    sun = ephem.Sun()
    sun.compute(obs)

    assert f['sun_alt'] == pytest.approx(np.degrees(float(sun.alt)), abs=1e-6)
    assert f['sun_az'] == pytest.approx(np.degrees(float(sun.az)) % 360, abs=1e-6)


def test_the_southern_sky_reads_mirrored():
    south = L.SkyModel("-33.9/151.2")
    assert south.is_southern
    assert south.plot_az(90.0) == pytest.approx(90.0)      # E stays E
    assert south.plot_az(0.0) == pytest.approx(180.0)      # N and S swap


def test_identical_inputs_reuse_the_same_glyphs(model):
    """Bug 1, at its root: the memo has to return the object, not rebuild it."""
    args = (20.0, -30.0, 42.0, False, 15.0, None, None)
    model._glyph_cache.clear()
    first = model._glyphs(*args)
    assert model._glyphs(*args) is first


def test_the_glyph_memo_actually_hits(model):
    """Bug 1: the regression that made a cache cost 73 ms a frame.

    Counted as buckets-per-frame rather than an exact total on purpose. The key
    quantizes altitude, so a walk that happens to straddle a bucket edge
    legitimately builds a second entry — what must never come back is the old
    behavior of a fresh entry for EVERY frame, whatever the clock says.
    """
    when = L.SkyClock().now()
    model._glyph_cache.clear()
    frames = 12
    for i in range(frames):
        model.frame(when + timedelta(minutes=i))
    # Twelve minutes is ~3 deg of altitude, so at a 2.5 deg bucket the Sun and
    # the Moon can each legitimately cross one — four keys is a fair worst case.
    # What must never come back is one key per frame.
    assert len(model._glyph_cache) <= frames // 2, "the memo is turning over per frame"


def test_a_frame_is_cheap_once_warm(model):
    """The whole design rests on this: the astronomy is free, the drawing is
    what costs. If frame() creeps back into the tens of milliseconds, the memo
    has broken again.

    CPU time, not wall clock: see the note on the star-field budget below."""
    when = L.SkyClock().now()
    model.frame(when)                                  # warm the day + glyphs
    t = time.process_time()
    for i in range(20):
        model.frame(when + timedelta(seconds=3 * i))
    per_frame = (time.process_time() - t) / 20
    assert per_frame < 0.020, f"{per_frame*1000:.1f} ms of CPU per frame"


def test_the_day_cache_is_per_day_not_per_frame(model):
    """Anchored at local midday, not at "now": the cache is keyed on the local
    DATE, so a run that happens to start near midnight would step over into the
    next one and see two entries where it asked for one."""
    now_local = L.SkyClock().now().astimezone(model.tz)
    midday = now_local.replace(hour=12, minute=0, second=0, microsecond=0)
    when = midday.astimezone(pytz.utc)

    model._day_cache.clear()
    model.frame(when)
    model.frame(when + timedelta(minutes=30))
    assert len(model._day_cache) == 1                  # same local day, one entry
    model.frame(when + timedelta(days=1))
    assert len(model._day_cache) == 2


def test_tracks_and_chips_come_through(model):
    f = model.frame(L.SkyClock().now())
    assert f['sun_segments'] and f['moon_segments']
    assert len(f['labels']) == 8 and len(f['moon_labels']) == 8
    assert len(f['highs']) == 2                        # Sun high, Moon high
    assert all(len(h) == 4 for h in f['highs'])


def test_the_readout_names_the_twilight_stage(model):
    f = model.frame(L.SkyClock().now())
    r = L._readout(model, f)
    assert r['stage'] in ("Day", "Civil twilight", "Nautical twilight",
                          "Astronomical twilight", "Night")
    assert r['tzname'] == model.tzname


# ---------------------------------------------------------------------------
# Layout and resolution
# ---------------------------------------------------------------------------
def test_the_panel_fills_its_box():
    w, h, dpi = L.render_size(1280, 860)
    assert (w, h) == (1280, 860)
    assert dpi == pytest.approx(min(1280 / L.NOMINAL_W_IN, 860 / L.NOMINAL_H_IN))


def test_resolution_is_capped_at_1080p():
    """Bug 3: a 4K window must not ask for a 4K frame."""
    w, h, _dpi = L.render_size(3840, 2160)
    assert (w, h) == L.MAX_RENDER_PX == (1920, 1080)


def test_type_scales_with_the_panel_not_against_it():
    """Bug 3: dpi rises with the box, so a point stays the same fraction of the
    sky and the big panel is the small one, sharper — not the same sky with
    smaller labels."""
    _w1, _h1, dpi_small = L.render_size(760, 620)
    _w2, _h2, dpi_big = L.render_size(1900, 1010)
    assert dpi_big > dpi_small * 1.5


def _fig(px_w, px_h):
    from matplotlib.figure import Figure
    _w, _h, dpi = L.render_size(px_w, px_h)
    return Figure(figsize=(_w / dpi, _h / dpi), dpi=dpi)


def test_the_axes_fills_the_frame():
    """The dome's shape is held by the axes ASPECT, so the box no longer has to
    be shaped like the dome — which is what used to leave grey bars down the
    sides of a wide window."""
    for box in ((760, 620), (900, 1000), (1900, 1010), (3840, 2160)):
        assert L.dome_rect(_fig(*box)) == [0.0, 0.0, 1.0, 1.0], box


def test_the_view_range_carries_the_domes_shape_instead():
    """display h/w = tilt * y_range / x_range, so a range solving that for the
    frame's shape fills it without distorting the dome."""
    for box in ((760, 620), (900, 1000), (1900, 1010)):
        fig = _fig(*box)
        vx, vy = L.dome_view(fig, 0.7)
        fw, fh = fig.get_size_inches()
        assert (astro.DOME_TILT * vy / vx) == pytest.approx(fh / fw, rel=1e-6), box


def test_the_short_side_gets_the_crop_and_the_long_side_gets_more():
    """Whichever way the window is shaped, the sky is never cropped tighter than
    asked for — the roomier direction just sees further into the night."""
    for box in ((1900, 1010), (900, 1100)):
        vx, vy = L.dome_view(_fig(*box), 0.7)
        assert min(vx, vy) == pytest.approx(0.7, rel=1e-6), box
        assert max(vx, vy) >= 0.7


def test_the_live_view_runs_far_tighter_than_the_posters():
    """The poster shows the whole bowl to r=1.13. Half of that is ground: the
    live panel crops past the horizon so the sky is the picture."""
    assert L.LIVE_DOME_VIEW < L.LIVE_DOME_VIEW_MAX < astro.DOME_VIEW
    assert L.LIVE_DOME_VIEW > 0.5              # the horizon ring itself is 0.5


def test_the_view_never_collapses_on_an_extreme_frame():
    """A very tall or very wide panel must still get a usable range on both
    axes rather than a degenerate one."""
    for box in ((400, 900), (1900, 300), (240, 240)):
        vx, vy = L.dome_view(_fig(*box), 0.7)
        assert vx > 0 and vy > 0, box
        assert min(vx, vy) == pytest.approx(0.7, rel=1e-6), box


# ---------------------------------------------------------------------------
# The twilight sky
# ---------------------------------------------------------------------------
# astro.make_sky_image, checked here because the live panel is where a sky that
# is the wrong colour gets noticed — you can look out of the window and compare.
#
# THE BUG THESE PIN. The twilight ramp ran from -15 to +2, which put the sky at
# its night floor by -15 — three degrees before astronomical twilight ends — and
# left the zenith in the middle of NAUTICAL twilight at 0.023/0.029/0.086:
# black with a hint of blue, when the real sky overhead at -10 is plainly blue.

def _zenith(sun_alt):
    """Zenith colour with the Sun 90 deg away in azimuth, so neither the solar
    glow nor the sunset band is in the sample."""
    img = astro.make_sky_image(sun_alt, 270.0, width=181, height=91)
    return img[-1, 0, :3]


def test_the_zenith_is_still_blue_through_nautical_twilight():
    """The thing you can check by looking up. At -10 the sky overhead has not
    gone out yet."""
    for sun_alt in (-6.0, -9.0, -10.3, -12.0):
        r, _g, b = _zenith(sun_alt)
        assert b - r > 0.12, f"{sun_alt}°: blueness only {b - r:.3f}"
        assert b > 0.15, f"{sun_alt}°: blue channel only {b:.3f}"


def test_the_sky_goes_dark_at_eighteen_and_not_before():
    """Astronomical twilight ends at -18 because that is where the sky stops
    changing — so that is where this should reach night, not -15."""
    night = _zenith(-25.0)
    assert np.allclose(_zenith(-18.0), night, atol=0.005)
    # -15 is inside astronomical twilight: still distinguishable from night.
    assert _zenith(-15.0).mean() > night.mean() * 1.3


def test_the_sky_only_ever_darkens_as_the_sun_sets():
    lum = [_zenith(a).mean() for a in (10, 5, 0, -3, -6, -9, -12, -15, -18)]
    assert lum == sorted(lum, reverse=True), lum


def test_the_stars_come_out_on_the_same_schedule_the_sky_darkens_on():
    """night_factor used to run +6 to -12, so the star field was at full
    strength in the middle of NAUTICAL twilight — a whole night's worth of stars
    over a sky that is still blue. It shares the -18 anchor now."""
    assert astro.night_factor(0.0) == pytest.approx(0.0, abs=1e-9)
    assert astro.night_factor(-18.0) == pytest.approx(1.0, abs=1e-9)
    assert astro.night_factor(-25.0) == pytest.approx(1.0, abs=1e-9)
    mid_nautical = astro.night_factor(-10.3)
    assert 0.4 < mid_nautical < 0.8, mid_nautical      # was 0.975


def test_the_star_field_and_the_sky_agree_about_when_night_is():
    """Both anchored on -18. If one moves without the other the chart draws a
    full star field on a blue sky, or a black sky with no stars in it."""
    for alt in (-25.0, -18.0):
        assert astro.night_factor(alt) == pytest.approx(1.0, abs=1e-9)
        assert np.allclose(_zenith(alt), _zenith(-25.0), atol=0.005)


def test_full_daylight_is_untouched():
    """The ramp was only ever wrong below the horizon. With the Sun well up the
    sky is pinned to the day palette, which is why a noon poster renders
    byte-identical across this change."""
    high = _zenith(60.0)
    assert np.allclose(high, np.array([0.16, 0.40, 0.76]), atol=0.01)
# ---------------------------------------------------------------------------
# Earthshine
# ---------------------------------------------------------------------------
# astro.make_moon_image again rather than this module, but the live panel is
# where a moving Moon makes it worth having, so the pins live here.

def _night_side(illum, earthshine):
    """Mean brightness of the Moon's unlit hemisphere, and its variation.

    waning=False with no limb angle puts the lit limb on the RIGHT, so the left
    of the disc is the night side. Sampled inside R<0.85 to stay clear of the
    anti-aliased rim.
    """
    img = astro.make_moon_image(illum, False, px=220, with_glow=False,
                                earthshine=earthshine)
    n = img.shape[0]
    lin = np.linspace(-astro.GLYPH_SPAN, astro.GLYPH_SPAN, n)
    X, Y = np.meshgrid(lin, -lin)
    dark = (X < -0.30) & (np.sqrt(X * X + Y * Y) < 0.85)
    px = img[..., :3][dark]
    return px.mean(), px.std()


def test_a_thin_crescent_lights_its_night_side():
    """The Earth's phase seen from the Moon is the complement of the Moon's seen
    from here, so a 2% crescent for us is a nearly full Earth lighting the rest
    of that disc."""
    with_es, _ = _night_side(0.02, True)
    without, _ = _night_side(0.02, False)
    assert with_es > without * 1.5


def test_a_gibbous_moon_gets_none():
    """Past a fat crescent the Earth lighting the night side is itself only a
    crescent, and the sunlit limb drowns what is left."""
    for illum in (0.50, 0.75, 0.95):
        assert _night_side(illum, True) == _night_side(illum, False)


def test_earthshine_fades_as_the_crescent_fattens():
    """Monotone in illumination — it is a ramp off the phase, not a flourish."""
    lit = [_night_side(f, True)[0] for f in (0.02, 0.10, 0.20, 0.32, 0.45)]
    assert lit == sorted(lit, reverse=True), lit


def test_earthshine_never_rivals_the_sunlit_limb():
    """It is roughly a ten-thousandth of the crescent in life. Symbolic here,
    but it still has to read as night rather than as a second lit face."""
    night, _ = _night_side(0.02, True)
    img = astro.make_moon_image(0.02, False, px=220, with_glow=False,
                                earthshine=True)
    assert night < 0.55 * img[..., :3].max()


def test_the_maria_still_read_through_the_earthlight():
    """Applied before the albedo map multiplies in, so the surface shows — which
    is how the real thing photographs. A flat wash would mean it went on after.
    """
    _mean, spread = _night_side(0.06, True)
    assert spread > 0.01


# ---------------------------------------------------------------------------
# The star field, batched
# ---------------------------------------------------------------------------
# These cover astro.draw_constellations / draw_ecliptic rather than this module,
# but the live panel is why they are batched and the live panel is what breaks
# if they stop being — so the pins live next to the thing that depends on them.

def _star_axes(model):
    from matplotlib.figure import Figure
    fig = Figure(figsize=(10, 6.4), dpi=140)
    ax = fig.add_axes([0.01, 0.01, 0.98, 0.98])
    model.obs.date = ephem.Date(L.SkyClock().now())
    return ax


def test_the_asterisms_go_down_as_one_artist(model):
    """98 segments used to be 98 Line2Ds; the whole field was ~220 artists and
    79 ms a frame to build, of which 0.2 ms was the astronomy."""
    from matplotlib.collections import LineCollection, PathCollection
    ax = _star_axes(model)
    astro.draw_constellations(ax, model.obs, model.plot_az, enable_glow=False,
                              project=astro._dome_xy, night_factor=0.9)
    assert len([c for c in ax.collections if isinstance(c, LineCollection)]) == 1
    assert len([c for c in ax.collections if isinstance(c, PathCollection)]) == 1
    assert len(ax.lines) == 0                # no per-segment Line2D survives


def test_the_asterism_collection_keeps_line2ds_cap(model):
    """THE detail that made the batch pixel-identical instead of merely fast.

    Line2D takes its solid caps from rcParams, which is 'projecting'; a
    Collection defaults to 'butt'. Left at the default the field renders 388
    pixels different on one dome — every segment stub a shade short.
    """
    from matplotlib.collections import LineCollection
    ax = _star_axes(model)
    astro.draw_constellations(ax, model.obs, model.plot_az, enable_glow=False,
                              project=astro._dome_xy, night_factor=0.9)
    lc = next(c for c in ax.collections if isinstance(c, LineCollection))
    assert lc.get_capstyle() == "projecting"
    assert len(lc.get_segments()) > 50        # really is the whole field


def test_the_ecliptic_is_one_artist_of_many_dashes(model):
    """180 two-point plots, batched — but still 180 separate paths, because one
    polyline would run a single dash pattern along the curve instead of
    restarting it per segment, which is a different picture."""
    from matplotlib.collections import LineCollection
    ax = _star_axes(model)
    astro.draw_ecliptic(ax, model.obs, model.plot_az, project=astro._dome_xy)
    lcs = [c for c in ax.collections if isinstance(c, LineCollection)]
    assert len(lcs) == 1
    assert len(lcs[0].get_segments()) > 100
    assert len(ax.lines) == 0


def test_the_star_field_is_cheap_to_build(model):
    """The whole point. If this creeps back toward 80 ms, something has gone
    back to drawing the field one artist at a time.

    Counted in CPU time, because the question is how much WORK the build does,
    not how long the box took to get around to it. On wall clock this failed at
    90 and 112 ms while the suite shared the machine with a chart-render
    subprocess — the field itself was unchanged. Pinned against a busy core,
    wall clock reads 30-50 ms for a build that costs 8-13 ms of CPU; the CPU
    figure is the one that holds still. The build is single-threaded, so this
    counts the same work wall clock would on an idle box.

    The budget stays at 40 ms: ~8 ms is the real cost on a quiet machine and
    ~13 ms is the worst seen under contention (cache and clock pressure slow
    the work itself, which CPU time correctly still sees), against the 80 ms
    regression this exists to catch."""
    ax = _star_axes(model)
    astro.draw_constellations(ax, model.obs, model.plot_az, enable_glow=False,
                              project=astro._dome_xy, night_factor=0.9)
    t = time.process_time()
    for _ in range(5):
        ax.clear()
        astro.draw_constellations(ax, model.obs, model.plot_az, enable_glow=False,
                                  project=astro._dome_xy, night_factor=0.9)
        astro.draw_ecliptic(ax, model.obs, model.plot_az, project=astro._dome_xy)
    per = (time.process_time() - t) / 5
    assert per < 0.040, f"{per*1000:.1f} ms of CPU to build the star field"


def test_the_rectangle_panel_still_splits_at_the_azimuth_seam():
    """The poster's non-dome panel wraps at 0/360, and the seam split moved into
    _az_segments when the plotting was batched."""
    both = astro._az_segments(350.0, 10.0, 10.0, 20.0)
    assert len(both) == 2                     # one segment each side of the seam
    assert astro._az_segments(10.0, 5.0, 40.0, 6.0) == [((10.0, 5.0), (40.0, 6.0))]


# ---------------------------------------------------------------------------
# The two-layer render
# ---------------------------------------------------------------------------
def _figure(px_w, px_h, dpi, overlay=True):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    rect = L.dome_rect(fig)
    ax_bg = fig.add_axes(rect)
    ax_fg = None
    if overlay:
        ax_fg = fig.add_axes(rect)
        L._match_dome_axes(ax_fg)
    return fig, canvas, ax_bg, ax_fg


def test_a_blitted_frame_is_the_same_picture(model):
    """THE test for the whole two-layer scheme, and the one that earned its
    keep: it caught the Starlink cone, which draw_sky_bodies puts at zorder 1.2
    -- BELOW the wireframe grid and the diurnal tracks. Everything else it draws
    sits at 5 and above, so layering the whole of it as an overlay lifted the
    cone over the grid. 549 pixels, and invisible unless you difference them.

    Evening on purpose: the Moon up, the twilight bands open, the stars out.
    """
    import numpy as np
    when = L.SkyClock().now().replace(hour=1, minute=30)      # ~21:30 local
    frame = model.frame(when)
    px_w, px_h, dpi = L.render_size(900, 640)

    fig, canvas, ax_bg, ax_fg = _figure(px_w, px_h, dpi)
    fig.set_facecolor(astro.twilight_figure_bg(frame['sun_alt']))
    L.draw_background(ax_bg, model, frame, "full")
    canvas.draw()
    cached = canvas.copy_from_bbox(fig.bbox)
    canvas.restore_region(cached)
    L.draw_foreground(ax_fg, frame)
    fig.draw_artist(ax_fg)
    two_layer = np.asarray(canvas.buffer_rgba()).copy()

    # The same sky drawn the way the poster draws it: one axes, one pass.
    fig2, canvas2, ax2, _ = _figure(px_w, px_h, dpi, overlay=False)
    fig2.set_facecolor(astro.twilight_figure_bg(frame['sun_alt']))

    def _stars(a):
        astro.draw_constellations(a, model.obs, model.plot_az, enable_glow=True,
                                  project=astro._dome_xy, night_factor=frame['night'])
        astro.draw_ecliptic(a, model.obs, model.plot_az, project=astro._dome_xy)
        astro.draw_deep_sky(a, model.obs, model.plot_az, project=astro._dome_xy,
                            night_factor=frame['night'], enable_glow=True)

    astro.make_polar_sky_panel(
        ax2, sun_segments=frame['sun_segments'], moon_segments=frame['moon_segments'],
        sun_alt=frame['sun_alt'], sun_az=frame['sun_az'],
        moon_alt=frame['moon_alt'], moon_az=frame['moon_az'],
        sun_zoom=frame['sun_zoom'], moon_zoom=frame['moon_zoom'],
        sun_img=frame['sun_img'], moon_img=frame['moon_img'],
        sun_ghost_img=frame['sun_ghost_img'], moon_ghost_img=frame['moon_ghost_img'],
        draw_stars=_stars, satellites=frame['satellites'], planets=frame['planets'],
        starlink_zone=frame['starlink'], labels=frame['labels'],
        moon_labels=frame['moon_labels'], highs=frame['highs'],
        moon_alpha=frame['moon_alpha'],
        # Same legend settings the live path uses, from the same constant — a
        # copy here would silently make this test compare two different pictures.
        legend_bbox=L.LEGEND_ANCHOR,
        legend_bbox_transform=fig2.transFigure, **L.LEGEND_KW,
        sky_kwargs=dict(alpha=astro.SKY_TINT_ALPHA, size=L.DOME_PX,
                        eclipse_frac=frame['eclipse_frac'],
                        eclipse_total=frame['eclipse_total']))
    # The panel leaves the poster's roomier view box; the live path takes it
    # back in afterwards. Match it here — what is being compared is the
    # LAYERING, not how far the sky is zoomed.
    L._match_dome_axes(ax2, frame['view'])
    # For the same reason, the two "high" chips go where the overlay put them.
    # They are placed by measuring them against the axes' scale at the moment
    # they are drawn: the overlay measures in the live crop, the panel on its
    # dome image's [-1, 1] box, before it sets a view of its own. On the days
    # the pair would collide -- at KATL, the week around 1 Oct 2026 and again
    # late that month -- the two pictures push the Moon's chip different
    # distances, which is zoom, not layering.
    def _high_chips(a):
        return [t for t in a.texts
                if t.get_text().startswith(("Sun high", "Moon high"))]
    ours, live = _high_chips(ax2), _high_chips(ax_fg)
    assert len(ours) == len(live) == 4          # a chip and its two-tone words, twice
    for t, placed in zip(ours, live):
        t.set_position(placed.get_position())
    ax2.patch.set_visible(True)
    canvas2.draw()
    one_pass = np.asarray(canvas2.buffer_rgba()).copy()

    delta = np.abs(two_layer.astype(int) - one_pass.astype(int)).max()
    assert delta == 0, f"two-layer render differs by up to {delta} levels"


def test_measuring_text_leaves_the_canvas_buffer_alone():
    """The chip measuring in draw_sky_bodies runs between the blit and the
    buffer read. It used to ask the canvas for a renderer at the poster's save
    dpi, and FigureCanvasAgg keys its one renderer on size and dpi -- so it
    built a blank one, then another at the panel's dpi, and the restored
    background went out with the first. Every frame was bodies over nothing."""
    from matplotlib.backends.backend_agg import RendererAgg
    px_w, px_h, dpi = L.render_size(900, 640)
    fig, canvas, ax_bg, _ = _figure(px_w, px_h, dpi, overlay=False)
    ax_bg.set_facecolor("#1B2A4A")
    chip = ax_bg.text(0.0, 0.0, "Sun high 13:28", fontsize=7, weight="bold")
    canvas.draw()
    painted = np.asarray(canvas.buffer_rgba()).copy()
    renderer = canvas.get_renderer()

    with astro._measuring(fig) as rend:
        assert fig.get_dpi() == astro.POSTER_DPI       # still pinned to the save dpi
        measured = chip.get_window_extent(renderer=rend)
        # A measuring renderer carries no pixels, and needs none: the extent is
        # the one a full buffer at the same dpi gives.
        w, h = fig.bbox.size
        full = chip.get_window_extent(renderer=RendererAgg(w, h, astro.POSTER_DPI))
        assert measured.bounds == full.bounds

    assert fig.get_dpi() == dpi
    assert canvas.get_renderer() is renderer, "measuring swapped the canvas's buffer"
    delta = np.abs(np.asarray(canvas.buffer_rgba()).astype(int)
                   - painted.astype(int)).max()
    assert delta == 0, f"measuring changed the painted frame by up to {delta} levels"


def test_the_high_chips_clear_each_other_on_a_blitted_frame(model):
    """What the measuring is for, on the day it was written for: at KATL on
    30 Sep 2026 the Sun culminates at 53 degrees and the Moon at 81 on nearly
    the same bearing, and the Moon's chip, hung below its marker, lands on the
    Sun's. The measured push has to clear them on the live panel too -- and it
    has to do it without costing the frame its background, which is what it
    did: 97% of the blitted buffer came back fully transparent."""
    when = datetime(2026, 10, 1, 1, 30, tzinfo=pytz.utc)   # 21:30 EDT, 30 Sep
    frame = model.frame(when)
    px_w, px_h, dpi = L.render_size(900, 640)
    fig, canvas, ax_bg, ax_fg = _figure(px_w, px_h, dpi)
    fig.set_facecolor(astro.twilight_figure_bg(frame['sun_alt']))
    L.draw_background(ax_bg, model, frame, "full")
    canvas.draw()
    canvas.restore_region(canvas.copy_from_bbox(fig.bbox))
    L.draw_foreground(ax_fg, frame)
    fig.draw_artist(ax_fg)

    rend = canvas.get_renderer()
    chips = {t.get_text().split()[0]: t for t in ax_fg.texts
             if t.get_bbox_patch() is not None and " high " in t.get_text()}
    assert set(chips) == {"Sun", "Moon"}
    sun_box, moon_box = (chips[k].get_bbox_patch().get_window_extent(rend)
                         for k in ("Sun", "Moon"))
    assert not sun_box.overlaps(moon_box), "the two high chips sit on each other"
    # Cleared by the push, not by luck: the Moon's chip is further out than
    # the fixed stagger would have hung it.
    m_az, m_alt = next((az, alt) for az, alt, txt, _c in frame['highs']
                       if txt.startswith("Moon"))
    assert chips["Moon"].get_position()[1] < astro._dome_xy(m_az, m_alt)[1] - 0.065

    clear = float((np.asarray(canvas.buffer_rgba())[..., 3] == 0).mean())
    assert clear == 0.0, \
        f"the blitted frame lost its background ({clear:.1%} transparent)"


def test_the_overlay_sits_in_the_domes_own_frame(model):
    """Half a percent out of register would put every body slightly off the
    track drawn underneath it -- which reads as an ephemeris bug, not a layout
    one. Both axes take their limits from the same constant."""
    px_w, px_h, dpi = L.render_size(760, 620)
    fig, canvas, ax_bg, ax_fg = _figure(px_w, px_h, dpi)
    frame = model.frame(L.SkyClock().now())
    L._match_dome_axes(ax_fg, frame['view'])
    L.draw_background(ax_bg, model, frame, "fast")
    assert ax_fg.get_xlim() == ax_bg.get_xlim()
    assert ax_fg.get_ylim() == ax_bg.get_ylim()
    assert ax_fg.get_aspect() == ax_bg.get_aspect() == astro.DOME_TILT
    assert ax_fg.get_position().bounds == ax_bg.get_position().bounds
    assert not ax_fg.patch.get_visible()          # or it would hide the sky


def _fake_frame(**over):
    """A frame with just the fields background_key reads.

    Synthetic on purpose. The key quantizes, so asserting "this step did not
    turn it over" against real ephemeris is a coin flip on where the bucket
    edges happen to fall today — the contract is about the function, so the
    function is what gets tested. Values sit mid-bucket at a tolerance of 1.0.
    """
    import datetime as _dt
    base = dict(sun_alt=30.2, sun_az=120.2, sidereal=45.2,
                when_local=_dt.datetime(2026, 8, 18, 9, 0),
                eclipse_frac=0.0, eclipse_total=False, view=0.7)
    base.update(over)
    return base


def test_the_legend_stays_put_across_rebuilds(model):
    """THE bug behind a legend with only its third column on screen.

    An anchor is a pair of numbers until a transform resolves it, and a legend's
    anchor defaults to the AXES' transform. Anchored that way it landed
    correctly on the FIRST background and then 295 px to the left on every
    rebuild after — so the panel looked right when it opened and lost its legend
    the moment the sky turned far enough to redraw. Anchoring to the figure
    takes the axes box out of it.
    """
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    px_w, px_h, dpi = L.render_size(1888, 912)
    fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes(L.dome_rect(fig))

    seen = []
    when = L.SkyClock().now()
    for i in range(4):
        L.draw_background(ax, model, model.frame(when + timedelta(minutes=25 * i)),
                          "fast")
        canvas.draw()
        box = ax.get_legend().get_window_extent(canvas.get_renderer())
        seen.append((round(box.x0), round(box.y0)))

    assert len(set(seen)) == 1, f"legend moved between rebuilds: {seen}"
    assert seen[0][0] > 0, f"legend starts off the left edge at {seen[0]}"


def test_the_legend_is_whole_and_on_screen(model):
    """The symptom, checked directly: all sixteen entries, inside the frame."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    px_w, px_h, dpi = L.render_size(1888, 912)
    fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes(L.dome_rect(fig))
    L.draw_background(ax, model, model.frame(L.SkyClock().now()), "full")
    canvas.draw()

    leg = ax.get_legend()
    assert len(leg.get_texts()) == 16
    box = leg.get_window_extent(canvas.get_renderer())
    assert box.x0 >= 0 and box.y0 >= 0
    assert box.x1 <= px_w and box.y1 <= px_h


def test_the_legend_rows_clear_the_house_markers(model):
    """A legend row is sized off the FONT, not off what is drawn in it.

    At matplotlib's default handleheight of 0.7 this legend's 6 pt type gave
    every row 4.2 pt to hold markers the suite draws at 9 to 12 — so the Moon,
    Apophis, planet and satellite icons stacked into each other down the middle
    column. The pitch has to clear the largest marker.
    """
    import math
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    biggest_marker_pt = 12.0            # Apophis; see make_polar_sky_panel
    px_w, px_h, dpi = L.render_size(1900, 950)
    fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes(L.dome_rect(fig))
    L.draw_background(ax, model, model.frame(L.SkyClock().now()), "full")
    canvas.draw()

    leg = ax.get_legend()
    rows = math.ceil(len(leg.get_texts()) / L.LEGEND_KW["legend_ncol"])
    pitch_pt = (leg.get_window_extent(canvas.get_renderer()).height / dpi * 72) / rows
    assert pitch_pt >= biggest_marker_pt, f"{pitch_pt:.1f} pt per row"


def test_the_legend_asks_for_rows_tall_enough_to_hold_them():
    """The same claim as arithmetic, where the fix actually lives — handleheight
    is in units of the font size, so it has to be at least marker/font."""
    kw = L.LEGEND_KW
    assert kw["legend_handleheight"] * kw["legend_fontsize"] >= 12.0


def test_the_crop_holds_the_days_tracks_when_it_can(model):
    """Fitted to what is actually drawn: r = (90 - alt) / 180, so the deepest
    point of a track sets the crop."""
    f = model.frame(L.SkyClock().now())
    low = min(alt for segs in (f['sun_segments'], f['moon_segments'])
              for seg, _ls in segs for _az, alt in seg)
    want = (90.0 - low) / 180.0 + L.LIVE_DOME_MARGIN
    assert f['view'] == pytest.approx(
        min(max(want, L.LIVE_DOME_VIEW), L.LIVE_DOME_VIEW_MAX))


def test_the_crop_never_shrinks_the_sky_to_keep_empty_bowl():
    """A Moon near its declination limit bottoms out around r=0.93, and fitting
    that would leave the sky smaller than it was worth cropping for."""
    deep = [([(0.0, 5.0), (180.0, -85.0)], '-')]
    assert L.day_view(deep, deep) == L.LIVE_DOME_VIEW_MAX


def test_the_crop_never_cuts_the_horizon_or_its_labels():
    shallow = [([(0.0, 80.0), (180.0, 60.0)], '-')]     # never sets
    assert L.day_view(shallow, shallow) == L.LIVE_DOME_VIEW
    assert L.LIVE_DOME_VIEW > 0.54                      # cardinal labels sit here


def test_the_crop_turns_the_background_over():
    """It changes what is drawn, so a cached background from the old crop is
    wrong, not merely stale."""
    a = L.background_key(_fake_frame(view=0.62), 1.0)
    assert L.background_key(_fake_frame(view=0.70), 1.0) != a


def test_the_background_key_ignores_movement_under_the_tolerance():
    a = L.background_key(_fake_frame(), 1.0)
    assert L.background_key(_fake_frame(), 1.0) == a
    assert L.background_key(_fake_frame(sun_alt=30.4), 1.0) == a
    assert L.background_key(_fake_frame(sidereal=45.4), 1.0) == a


def test_the_background_key_turns_over_past_the_tolerance():
    a = L.background_key(_fake_frame(), 1.0)
    assert L.background_key(_fake_frame(sun_alt=32.2), 1.0) != a
    assert L.background_key(_fake_frame(sun_az=122.2), 1.0) != a
    assert L.background_key(_fake_frame(sidereal=47.2), 1.0) != a


def test_an_eclipse_always_turns_the_background_over():
    """The sky tint is driven by it, and during one the bite is the picture."""
    a = L.background_key(_fake_frame(), 1.0)
    assert L.background_key(_fake_frame(eclipse_frac=0.15), 1.0) != a
    assert L.background_key(_fake_frame(eclipse_total=True), 1.0) != a


def test_the_background_key_turns_over_as_the_real_sky_turns(model):
    """The safe direction against live ephemeris: ten minutes is 2.5 deg of
    sidereal rotation, past any 0.75 deg bucket wherever its edges lie."""
    when = L.SkyClock().now()
    a = L.background_key(model.frame(when), 0.75)
    assert L.background_key(model.frame(when + timedelta(minutes=10)), 0.75) != a


def test_a_looser_tolerance_holds_the_background_longer(model):
    """What the compressed rates trade for their frames.

    Counted over a walk rather than checked at one step: the key quantizes, so
    any single step can happen to straddle a bucket edge whatever the tolerance.
    What is actually true, and what the rates rely on, is that four times the
    tolerance turns the background over far fewer times across the same hour.
    """
    when = L.SkyClock().now()
    frames = [model.frame(when + timedelta(minutes=i)) for i in range(60)]
    tight = len({L.background_key(f, 0.75) for f in frames})
    loose = len({L.background_key(f, 3.0) for f in frames})
    assert loose < tight
    assert tight >= 8, "0.75 deg should turn over every few minutes"


def test_crossing_local_midnight_rebuilds_the_background(model):
    """The diurnal tracks are day-scale and live in the background."""
    when = L.SkyClock().now()
    local = when.astimezone(model.tz)
    before = when + timedelta(hours=-local.hour, minutes=-local.minute + 1)
    a = L.background_key(model.frame(before - timedelta(minutes=5)), 3.0)
    b = L.background_key(model.frame(before + timedelta(minutes=5)), 3.0)
    assert a != b


def test_every_rate_carries_a_budget_and_a_tolerance():
    for label, rate, fps, tol in L.RATES:
        assert rate > 0 and fps > 0 and tol > 0
        assert isinstance(label, str)
    # Faster playback may hold a background longer, never shorter.
    tols = [t for _l, _r, _f, t in L.RATES]
    assert tols == sorted(tols)


# ---------------------------------------------------------------------------
# Zoom and pan
# ---------------------------------------------------------------------------
def test_zoom_out_stops_at_the_whole_bowl():
    """All the way out is the framing the panel had before it cropped, and
    there is nothing further out to see: r=1.0 IS the nadir."""
    vs = L.ViewState()
    for _ in range(50):
        vs.zoom(1.5)
    assert vs.view == pytest.approx(L.ZOOM_OUT_LIMIT)
    assert vs.view >= 1.0


def test_zoom_in_is_effectively_unlimited():
    vs = L.ViewState()
    for _ in range(80):
        vs.zoom(0.7)
    assert vs.view == pytest.approx(L.ZOOM_IN_LIMIT)
    assert L.ZOOM_OUT_LIMIT / vs.view > 100          # past 100x magnification


def test_zoom_keeps_the_point_under_the_cursor():
    """Otherwise the picture jumps to the middle on every notch and you lose
    whatever you were zooming in on.

    "Stays put" means its offset from the center, measured in units of the view
    radius, does not change — that ratio is exactly where it lands on screen.
    """
    at = (0.31, -0.18)

    def _screen_pos(vs):
        return ((at[0] - vs.cx) / vs.view, (at[1] - vs.cy) / vs.view)

    vs = L.ViewState()
    vs.view, vs.cx, vs.cy = 0.7, 0.05, -0.02
    want = _screen_pos(vs)
    for factor in (0.5, 0.5, 2.0, 0.8):
        vs.zoom(factor, at)
        assert _screen_pos(vs) == pytest.approx(want, abs=1e-9)


def test_dragging_moves_the_sky_with_the_hand():
    """Drag right and the sky comes right, which means the CENTER goes left."""
    vs = L.ViewState()
    vs.pan(-0.20, 0.0)                # what a rightward drag asks for
    assert vs.cx < 0


def test_panning_cannot_throw_the_sky_away():
    vs = L.ViewState()
    for _ in range(200):
        vs.pan(0.3, -0.2)
    assert np.hypot(vs.cx, vs.cy) <= L.PAN_LIMIT + 1e-9


def test_fit_returns_to_the_days_framing(model):
    vs = L.ViewState()
    vs.view = L.ZOOM_IN_LIMIT
    vs.pan(1.0, 1.0)
    frame = model.frame(L.SkyClock().now())
    vs.fit(frame)
    assert vs.view == frame['view']
    assert (vs.cx, vs.cy) == (0.0, 0.0)


def test_the_view_is_part_of_the_background_key():
    """A pan or a zoom changes every pixel, so a cached background from the old
    one is wrong rather than stale."""
    f = _fake_frame()
    a = L.background_key(f, 1.0, (0.70, 0.0, 0.0))
    assert L.background_key(f, 1.0, (0.55, 0.0, 0.0)) != a
    assert L.background_key(f, 1.0, (0.70, 0.10, 0.0)) != a
    assert L.background_key(f, 1.0, (0.70, 0.0, 0.0)) == a


def test_the_axes_take_the_pan_as_an_offset_center(model):
    from matplotlib.figure import Figure
    _w, _h, dpi = L.render_size(1200, 800)
    fig = Figure(figsize=(_w / dpi, _h / dpi), dpi=dpi)
    ax = fig.add_axes(L.dome_rect(fig))
    L._match_dome_axes(ax, 0.7, (0.25, -0.10))
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    assert (x0 + x1) / 2 == pytest.approx(0.25)
    assert (y0 + y1) / 2 == pytest.approx(-0.10)


# ---------------------------------------------------------------------------
# The window and the button
# ---------------------------------------------------------------------------
from PyQt6.QtCore import QTimer, QEventLoop                    # noqa: E402
from PyQt6.QtWidgets import QApplication                       # noqa: E402

_app = QApplication.instance() or QApplication(["frostbyte-tests"])


def _settle(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@pytest.fixture(scope="module")
def live():
    """One window, opened once — it starts a render thread."""
    win = L.LiveSkyWindow()
    win.start("KATL")
    _settle(3000)
    yield win
    win.close()
    _settle(400)


def test_the_thread_produces_frames(live):
    assert live._renderer.isRunning()
    pm = live._view.pixmap()
    assert pm is not None and pm.width() > 200


def test_the_clock_ticks_off_the_ui_timer_not_off_frames(live):
    """At real time the sky is redrawn every two seconds; the seconds display
    must not stutter along with it."""
    first = live._clocklab.text()
    _settle(1200)
    assert live._clocklab.text() != first
    assert live.model.tzname in live._clocklab.text()


def test_the_readout_names_the_bodies(live):
    txt = live._readlab.text()
    assert "Sun" in txt and "Moon" in txt and "Planets up:" in txt


def test_the_speed_control_sets_both_rate_and_frame_budget(live):
    live._rate.setCurrentIndex(4)                      # 1 day / 10 s
    _settle(150)
    assert live.clock.rate == L.RATES[4][1]
    assert live._renderer.target_fps == L.RATES[4][2]
    assert live._renderer.bg_tolerance == L.RATES[4][3]
    live._rate.setCurrentIndex(0)
    _settle(150)
    assert live._renderer.target_fps == L.RATES[0][2]
    assert live._renderer.bg_tolerance == L.RATES[0][3]


def test_pause_and_now_drive_the_clock(live):
    live._toggle_play()
    assert live.clock.paused and "Play" in live._play.text()
    live._toggle_play()
    assert not live.clock.paused
    live._scrub_start(); live._on_scrub(-600); live._scrub_end()
    assert live.clock.seconds_from_now() < -3000
    live._on_now()
    assert abs(live.clock.seconds_from_now()) < 5


def test_the_window_carries_the_usual_three_buttons(live):
    """A QDialog is decorated with a close button and nothing else. This is a
    window you leave open and resize, so it asks for the full set."""
    from PyQt6.QtCore import Qt
    flags = live.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint
    assert flags & Qt.WindowType.WindowMaximizeButtonHint
    assert flags & Qt.WindowType.WindowCloseButtonHint
    # The hints are only honored on a real top-level window.
    assert (flags & Qt.WindowType.WindowType_Mask) == Qt.WindowType.Window


def test_maximizing_hands_the_panel_the_bigger_box(live):
    before = live._renderer._size
    live.showMaximized()
    _settle(900)
    assert live.isMaximized()
    assert live._renderer._size != before or live._view.width() >= before[0]
    live.showNormal()
    _settle(400)


def test_minimized_stops_drawing_but_keeps_the_thread():
    """The render thread cannot see the window. Without this a minimized panel
    sits there spending a core on a picture nobody is looking at."""
    win = L.LiveSkyWindow()
    win.start("KATL")
    _settle(1500)
    try:
        win.showMinimized()
        _settle(1200)          # let the frame that was already in flight land
        assert win.isMinimized()
        assert win._renderer._suspended
        # The claim is that no NEW frames appear, not that zero do: the renderer
        # finishes the frame it is mid-way through and idles at the top of the
        # next loop, which is the right behaviour — abandoning a half-drawn
        # frame would only waste the work already done on it.
        settled = win._renderer._frames
        _settle(1200)
        assert win._renderer._frames == settled, "still drawing while minimized"
        assert win._renderer.isRunning(), "suspended, not torn down"

        # Restoring resumes, and does not pay for a cold rebuild: the figure,
        # the background cache and the glyph memo all survived.
        win.showNormal()
        _settle(1500)
        assert not win._renderer._suspended
        assert win._renderer._frames > 0
    finally:
        win.close()
        _settle(400)


def test_the_clock_keeps_real_time_across_a_minimize():
    """Suspending the RENDERER must not pause the sky: the clock is read off the
    wall, so a restored window shows now, not where it was hidden."""
    win = L.LiveSkyWindow()
    win.start("KATL")
    _settle(800)
    try:
        win.showMinimized()
        _settle(1200)
        win.showNormal()
        _settle(300)
        assert abs(win.clock.seconds_from_now()) < 5
    finally:
        win.close()
        _settle(400)


def test_a_drag_slides_the_frame_instead_of_re_rendering(live):
    """A background rebuild is ~300 ms and a pan changes every pixel of it, so
    re-rendering per mouse-move dragged at three frames a second. The picture in
    hand is the right picture at the wrong offset, so it is blitted at the new
    offset immediately — 0.15 ms a step — and the renderer catches up behind."""
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    view = live._view
    _settle(600)
    assert view._pixmap is not None, "no frame to slide"

    def _ev(kind, x, y, buttons):
        return QMouseEvent(kind, QPointF(x, y), Qt.MouseButton.LeftButton,
                           buttons, Qt.KeyboardModifier.NoModifier)

    live.on_reset_view()
    _settle(900)
    view.mousePressEvent(_ev(QMouseEvent.Type.MouseButtonPress, 200, 200,
                             Qt.MouseButton.LeftButton))
    for i in range(1, 21):
        view.mouseMoveEvent(_ev(QMouseEvent.Type.MouseMove, 200 + i * 5, 200,
                                Qt.MouseButton.LeftButton))
    view.mouseReleaseEvent(_ev(QMouseEvent.Type.MouseButtonRelease, 300, 200,
                               Qt.MouseButton.NoButton))

    assert live.viewstate.cx < 0                    # sky came right with the hand
    assert abs(view._offset_px()[0]) > 1            # showing a slid frame
    _settle(2500)
    assert abs(view._offset_px()[0]) < 1.5          # renderer caught up, offset gone


def test_the_wheel_reaches_the_panel(live):
    """Dispatched through Qt rather than by calling the handler, because the
    thing that would break this is the event never arriving — a parent widget
    swallowing it, or the label declining it — and calling wheelEvent() by hand
    tests everything except that.
    """
    from PyQt6.QtCore import Qt, QPoint, QPointF
    from PyQt6.QtGui import QWheelEvent

    def _notch(up, x=300, y=250):
        ev = QWheelEvent(QPointF(x, y), live.mapToGlobal(QPointF(x, y)),
                         QPoint(0, 0), QPoint(0, 120 if up else -120),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                         Qt.ScrollPhase.NoScrollPhase, False)
        return QApplication.sendEvent(live._view, ev), ev.isAccepted()

    live.on_reset_view()
    _settle(700)
    before = live.viewstate.view

    delivered, accepted = _notch(up=True)
    assert delivered and accepted, "the wheel never reached the panel"
    assert live.viewstate.view < before, "wheel up should zoom in"
    assert live.viewstate.view == pytest.approx(before / L.ZOOM_STEP)

    for _ in range(30):                       # and out to the stop
        _notch(up=False)
    assert live.viewstate.view == pytest.approx(L.ZOOM_OUT_LIMIT)
    live.on_reset_view()
    _settle(300)


def test_clicking_a_body_says_what_it_is(live):
    """The readouts come from astro.sky_body_readouts — the same function the
    poster's hover tooltips use, so a click here says what a hover there does.
    """
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    view = live._view
    live.on_reset_view()
    _settle(900)

    def _click(x, y):
        for kind, buttons in ((QMouseEvent.Type.MouseButtonPress,
                               Qt.MouseButton.LeftButton),
                              (QMouseEvent.Type.MouseButtonRelease,
                               Qt.MouseButton.NoButton)):
            ev = QMouseEvent(kind, QPointF(x, y), Qt.MouseButton.LeftButton,
                             buttons, Qt.KeyboardModifier.NoModifier)
            (view.mousePressEvent if kind == QMouseEvent.Type.MouseButtonPress
             else view.mouseReleaseEvent)(ev)

    bodies = live.bodies_now()
    assert len(bodies) > 100, "no sky to click on"
    moon = next(b for b in bodies if b["title"] == "Moon")
    at = view._to_px((moon["x"], moon["y"]))
    _click(*at)

    assert not live._card.isHidden()
    assert "Moon" in live._card.text()
    assert "Phase" in live._card.text()


def test_clicking_empty_sky_puts_the_card_away(live):
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    view = live._view
    for kind, buttons in ((QMouseEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                          (QMouseEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
        ev = QMouseEvent(kind, QPointF(6, 6), Qt.MouseButton.LeftButton, buttons,
                         Qt.KeyboardModifier.NoModifier)
        (view.mousePressEvent if kind == QMouseEvent.Type.MouseButtonPress
         else view.mouseReleaseEvent)(ev)
    assert live._card.isHidden()


def test_a_drag_is_not_a_click(live):
    """Panning must not fire the identify card every time you let go."""
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    view = live._view
    live.on_reset_view()
    _settle(700)
    bodies = live.bodies_now()
    moon = next(b for b in bodies if b["title"] == "Moon")
    x, y = view._to_px((moon["x"], moon["y"]))

    view.mousePressEvent(QMouseEvent(
        QMouseEvent.Type.MouseButtonPress, QPointF(x - 90, y),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    for i in range(1, 10):
        view.mouseMoveEvent(QMouseEvent(
            QMouseEvent.Type.MouseMove, QPointF(x - 90 + i * 10, y),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))
    # Released right on the Moon, but it travelled to get there.
    view.mouseReleaseEvent(QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease, QPointF(x, y),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier))
    assert live._card.isHidden(), "a pan opened the identify card"
    live.on_reset_view()
    _settle(400)


# The instant the hit-test below runs at, and why it is pinned rather than now.
#
# The probe lands 11 px off the Moon, and at the widest zoom the panel squeezes
# the whole dome into the 360 px its view declares as a minimum -- call it a
# degree to the pixel -- so 11 px reaches some five degrees into real sky. On
# the live sky that makes the answer a question about conjunctions: on
# 2026-09-04 the Moon was in Taurus beside Elnath, the probe landed on the star,
# and the test failed for astronomical reasons rather than code ones. It would
# have recurred on every close pass.
#
# So the sky is a fixture like any other. This instant has the Moon 34 degrees
# up over KATL with the nearest catalogued anything -- Sadalsuud, then the
# GOES-East bird on the geostationary arc -- two and a half times further from
# the probe than the Moon is. Everything `readouts` plots is either fixed
# (STAR_DATA, DEEP_SKY, GEOSTATIONARY_SATS) or comes out of ephem, so it is the
# same sky on every box and in every year.
PINNED_SKY = datetime(2026, 9, 22, 2, 30, tzinfo=pytz.UTC)


def _pin_sky(win, when):
    """Hold a window's sky at a fixed instant.

    SkyClock's public moves are all relative to the wall clock -- `scrub` is an
    offset from the real now -- so pinning is pausing it and planting the
    anchor, which is exactly what paused means: `now()` returns `_anchor` and
    nothing moves it. `win._on_now()` puts the window back on real time.
    """
    win.clock.reset_to_now()          # drop a scrub some earlier test left set
    win.clock.set_paused(True)
    win.clock._anchor = when


def test_the_target_is_a_target_at_any_zoom(live):
    """Hit-testing is in pixels, not dome units. The dome is squashed and then
    zoomed, so a fixed radius in its own coordinates would be a different-sized
    target depending on where you were and how far in you had scrolled.

    On the pinned sky, for the reason PINNED_SKY gives. Pausing also stops the
    Moon moving between the position read here and the one `_hit` recomputes
    from the clock a moment later, which at these scales is a fraction of a
    pixel -- but it is a fraction that need not be there.
    """
    from PyQt6.QtCore import QPointF

    _pin_sky(live, PINNED_SKY)
    try:
        live.on_reset_view()
        _settle(700)
        moon = next(b for b in live.bodies_now() if b["title"] == "Moon")
        for zoom in (1.0, 0.45, 0.15):
            live.viewstate.view = L.LIVE_DOME_VIEW_MAX * zoom
            live.viewstate.cx, live.viewstate.cy = moon["x"], moon["y"]
            _settle(120)
            at = live._view._to_px((moon["x"], moon["y"]))
            hit = live._view._hit(QPointF(at[0] + 8, at[1] + 8))
            assert hit is not None and hit["title"] == "Moon", (
                f"missed at zoom {zoom}: {hit and hit['title']}. PINNED_SKY is "
                f"chosen to leave the Moon alone under the probe -- if the "
                f"catalogue has grown a neighbour there, re-pin it rather than "
                f"widening what counts as a hit.")
    finally:
        live._on_now()
        live.on_reset_view()
        _settle(400)


def test_the_card_says_more_than_the_dot_does(live):
    """The point of clicking: coordinates, bearing, air mass, and when it rises
    and sets — not just a repeat of what the marker already shows."""
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    live.on_reset_view()
    _settle(800)
    moon = next(b for b in live.bodies_now() if b["title"] == "Moon")
    at = live._view._to_px((moon["x"], moon["y"]))
    for kind, buttons in ((QMouseEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                          (QMouseEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
        ev = QMouseEvent(kind, QPointF(*at), Qt.MouseButton.LeftButton, buttons,
                         Qt.KeyboardModifier.NoModifier)
        (live._view.mousePressEvent if kind == QMouseEvent.Type.MouseButtonPress
         else live._view.mouseReleaseEvent)(ev)
    _settle(300)

    text = live._card.text()
    assert "RA " in text and "Dec " in text          # where it is on the sphere
    assert "Bearing" in text                          # where to look
    assert "Sets" in text or "Rises" in text          # when it is worth looking


def test_the_card_says_what_kind_of_thing_it_is(model):
    """"What is that" is the first question, and a magnitude does not answer it.
    Every category names itself: a star by spectral type, a galaxy by whether it
    is a spiral, a planet by whether it is rock or gas."""
    when = L.SkyClock().now()
    bodies = {b["title"]: b for b in model.readouts(when, model.frame(when))}
    for title, want in (("Sun", "main-sequence"), ("Moon", "satellite"),
                        ("Jupiter", "gas giant"), ("Mars", "terrestrial"),
                        ("Neptune", "ice giant"),
                        ("Ring Nebula (M57)", "planetary nebula"),
                        ("Hercules Cluster (M13)", "globular"),
                        ("Andromeda Galaxy (M31)", "spiral")):
        body = bodies.get(title)
        assert body is not None, f"{title} missing from the sky"
        assert want in body["kind"].lower(), f"{title}: {body['kind']}"
        assert any(want in l.lower() for l in body["lines"]), title


def test_a_catalogued_star_gives_its_spectral_type():
    assert astro.star_kind("Sirius", -1.46).startswith("A1V")
    assert "supergiant" in astro.star_kind("Betelgeuse", 0.5)
    assert "giant" in astro.star_kind("Arcturus", -0.05)


def test_an_uncatalogued_star_still_says_what_colour_it_is():
    """Falls back to the colour the chart is DRAWING it with, so the words and
    the dot can never disagree — and every star says something."""
    for name, (_ra, _dec, mag) in astro.STAR_DATA.items():
        kind = astro.star_kind(name, mag)
        assert kind and kind[0].isalnum(), name
        if name not in astro.STAR_SPECTRAL:
            assert "star" in kind, f"{name}: {kind}"


def test_the_readouts_carry_numbers_not_just_sentences(model):
    """az/alt come across as floats. The card used to dig them back out of its
    own formatted text, which broke the moment a line was inserted above."""
    when = L.SkyClock().now()
    for body in model.readouts(when, model.frame(when)):
        assert isinstance(body["az"], float) and isinstance(body["alt"], float)
        assert -90.0 <= body["alt"] <= 90.0
        assert 0.0 <= body["az"] < 360.0


def _well_up(model, when, frame):
    """Every body the readouts put more than 20 deg above the horizon."""
    return [b for b in model.readouts(when, frame)
            if b.get("obj") is not None and " Alt " in b["lines"][0]
            and float(b["lines"][0].split("Alt")[1].split("\u00b0")[0]) > 20]


def test_the_almanac_names_the_rising_that_already_happened(model):
    """ephem's NEXT rising for a body already up is tomorrow's — true, and a
    strange thing to read about something you are looking at.

    Checked on every well-up body that actually RISES. This used to take
    whichever one sorted first and assert on that alone, which made the test a
    coin flip on the hour: from Atlanta anything north of about +56 dec is
    circumpolar, so on a night when Dubhe or Polaris came first the almanac
    correctly returned nothing but a transit and the test called it a bug.
    That case is a rule of its own now — see below.
    """
    when = L.SkyClock().now()
    frame = model.frame(when)
    up = _well_up(model, when, frame)
    assert up, "nothing well up to check"
    checked = []
    for b in up:
        alm = astro.body_almanac(model.obs, when, b["obj"])
        if alm["circumpolar"] or alm["never_up"]:
            continue                  # no rising to name; the next test owns it
        labels = [k for k, _v in alm["events"]]
        assert "Rose" in labels and "Rises" not in labels, (b["title"], labels)
        assert "Sets" in labels, (b["title"], labels)
        checked.append(b["title"])
    assert checked, ("everything up right now reads as circumpolar or never "
                     "up, which is not a sky — suspect the rise/set search")


def test_a_circumpolar_body_has_no_rising_to_name():
    """The case that used to break the test above. A body that never sets has
    no rise and no set, and the almanac must say so rather than inventing one
    — the events list simply carries the transit.

    Deterministic, unlike anything keyed to the sky overhead: Polaris from 70N
    is circumpolar on every date there is.
    """
    o = ephem.Observer()
    o.lat, o.lon, o.elevation = "70:00:00", "0:00:00", 0.0
    when = datetime(2026, 3, 21, 0, 0, tzinfo=pytz.UTC)
    alm = astro.body_almanac(o, when, ephem.star("Polaris"))
    assert alm["circumpolar"] is True
    assert alm["never_up"] is False
    labels = [k for k, _v in alm["events"]]
    assert "Rose" not in labels and "Rises" not in labels, labels
    assert "Sets" not in labels, labels


def test_a_body_that_never_clears_the_horizon_says_so():
    """The other end of the same rule: from 70N the far southern sky never
    comes up, and an almanac for it must flag that rather than invent a rise.

    It still reports a TRANSIT, and that is not a bug — a body crosses the
    meridian whether or not the crossing is above your horizon. never_up is
    the flag that tells a caller what the time means.
    """
    o = ephem.Observer()
    o.lat, o.lon, o.elevation = "70:00:00", "0:00:00", 0.0
    when = datetime(2026, 3, 21, 0, 0, tzinfo=pytz.UTC)
    south = ephem.FixedBody()
    south._ra, south._dec = ephem.hours("6:00:00"), ephem.degrees("-80:00:00")
    alm = astro.body_almanac(o, when, south)
    assert alm["never_up"] is True
    assert alm["circumpolar"] is False
    labels = [k for k, _v in alm["events"]]
    assert "Rises" not in labels and "Rose" not in labels, labels
    assert "Sets" not in labels, labels


def test_the_almanac_leaves_the_callers_observer_alone(model):
    """ephem's rise/set search walks the observer's date forward. On the shared
    observer that would leave every later body computed for some other time."""
    when = L.SkyClock().now()
    model.obs.date = ephem.Date(when)
    before = float(model.obs.date)
    astro.body_almanac(model.obs, when, ephem.Moon())
    assert float(model.obs.date) == before


def test_the_selection_marker_is_a_fixed_size_on_screen(model):
    """It is a piece of cursor, not a piece of sky. Drawn in dome units it would
    swell to swallow the frame by the time you had zoomed in on what it points
    at."""
    from matplotlib.figure import Figure
    px_w, px_h, dpi = L.render_size(1400, 800)
    sizes = []
    for view in (L.LIVE_DOME_VIEW_MAX, 0.35, 0.12, 0.04):
        fig = Figure(figsize=(px_w / dpi, px_h / dpi), dpi=dpi)
        ax = fig.add_axes(L.dome_rect(fig))
        L._match_dome_axes(ax, view, (0.1, 0.1))
        L.draw_selection(ax, (0.1, 0.1), view)
        r = ax.patches[0].get_radius()
        vx, _vy = L.dome_view(fig, view)
        sizes.append(r / vx * (px_w / 2))
    assert max(sizes) - min(sizes) < 0.5, sizes


def test_the_marker_follows_the_body_not_the_click(live):
    """Tracked by name, so it stays on what it is pointing at as the sky turns
    — a marker pinned to the clicked pixel would slide off."""
    from PyQt6.QtCore import Qt, QPointF
    from PyQt6.QtGui import QMouseEvent

    live.on_reset_view()
    _settle(700)
    moon = next(b for b in live.bodies_now() if b["title"] == "Moon")
    at = live._view._to_px((moon["x"], moon["y"]))
    for kind, buttons in ((QMouseEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
                          (QMouseEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
        ev = QMouseEvent(kind, QPointF(*at), Qt.MouseButton.LeftButton, buttons,
                         Qt.KeyboardModifier.NoModifier)
        (live._view.mousePressEvent if kind == QMouseEvent.Type.MouseButtonPress
         else live._view.mouseReleaseEvent)(ev)
    assert live._renderer.selected_title == "Moon"
    _settle(1200)
    assert live._renderer.selected_title == "Moon"
    live.show_body(None)
    assert live._renderer.selected_title is None


def test_closing_stops_the_thread():
    """A render thread outliving its window is a core burnt for nothing."""
    win = L.LiveSkyWindow()
    win.start("KATL")
    _settle(1200)
    renderer = win._renderer
    win.close()
    _settle(600)
    assert win._renderer is None
    assert not renderer.isRunning()


def test_the_gui_button_opens_and_reuses_one_window():
    import frostbyte_gui
    app_win = frostbyte_gui.WeatherLauncherApp()
    _settle(1500)
    try:
        app_win.astro_loc.setText("KATL")
        app_win.on_run_live_sky()
        _settle(1500)
        first = app_win._live_sky
        assert first.isVisible()
        assert first.model.slug == "KATL"

        # A second location re-points the SAME window: another would mean
        # another render thread behind it.
        app_win.astro_loc.setText("PHNL")
        app_win.on_run_live_sky()
        _settle(1500)
        assert app_win._live_sky is first
        assert app_win._live_sky.model.slug == "PHNL"
    finally:
        if getattr(app_win, "_live_sky", None) is not None:
            app_win._live_sky.close()
        _settle(400)


def test_a_comma_separated_lat_lon_is_accepted():
    """The Astro box takes "34.1, -84.8" as well as "34.1/-84.8"."""
    import frostbyte_gui
    app_win = frostbyte_gui.WeatherLauncherApp()
    _settle(1200)
    try:
        app_win.astro_loc.setText("-33.9, 151.2")
        app_win.on_run_live_sky()
        _settle(1500)
        assert app_win._live_sky.model.is_southern
        assert app_win._live_sky.model.lat == pytest.approx(-33.9)
    finally:
        if getattr(app_win, "_live_sky", None) is not None:
            app_win._live_sky.close()
        _settle(400)


# ---------------------------------------------------------------------------
# Closing the window while a frame is still being drawn
# ---------------------------------------------------------------------------
def test_a_renderer_still_drawing_at_close_is_kept_alive_not_destroyed(monkeypatch):
    """CI, 2026-09-18: all 94 tests passed and the process then died with
    "QThread: Destroyed while thread is still running" (exit 134), twice. The
    close path waited three seconds and dropped the thread either way; on a
    two-core runner a cold background outlasts that. A thread that has not
    returned is parked at module scope until it does."""
    import threading
    import types
    from PyQt6.QtCore import QThread, pyqtSignal

    release = threading.Event()

    class Slow(QThread):
        sig_frame = pyqtSignal()
        sig_selected = pyqtSignal()
        sig_error = pyqtSignal()

        def stop(self):
            pass

        def run(self):
            release.wait(10)

    monkeypatch.setattr(L, "STOP_WAIT_MS", 50)
    r = Slow()
    r.start()
    host = types.SimpleNamespace(_renderer=r)
    L.LiveSkyWindow._stop_renderer(host)
    assert host._renderer is None
    assert r in L._LINGERING and r.isRunning()
    release.set()
    L.drain_renderers(5000)
    assert not r.isRunning() and r not in L._LINGERING

    # and the ordinary close, a thread that stops in time, parks nothing
    quick = Slow()
    quick.start()
    host = types.SimpleNamespace(_renderer=quick)
    monkeypatch.setattr(L, "STOP_WAIT_MS", 5000)
    L.LiveSkyWindow._stop_renderer(host)
    assert L._LINGERING == []
