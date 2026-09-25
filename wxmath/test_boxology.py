"""fb_boxology: the advection identity, and the switch that gates it.

WHAT THESE PIN, and why each is worth a test.

The physics half is checkable in CLOSED FORM, which is unusual and worth
exploiting: on a patch with linear height and thickness fields the Jacobian in
fb_boxology.advection_field reduces to a product of two constants over f, so
the test can assert the module against arithmetic rather than against its own
previous output. A golden-image or self-consistency test would pass just as
happily with the sign flipped or the layer coefficient wrong, and BOTH of those
are silent errors on a finished chart -- red where blue belongs is worse than
no shading at all.

The plumbing half pins a bug that actually happened. run_thickness_pipeline
reads a module global, weather_maps.DRAW_BOXOLOGY, in four places. During
development the pipeline referenced it before the module-level default existed,
and every thickness chart in that window died with

    NameError: name 'DRAW_BOXOLOGY' is not defined

caught by the pipeline's own except, so the chart silently did not render. The
same failure returns if the name is ever dropped from _ENGINE_HOOKS in a way
that lands it in _ENGINE_ABSENT, because reset_engine() DELETES those names --
and the regional adapters call reset_engine() on every run. So the test asserts
the name survives a reset, not merely that it exists at import.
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

import fb_boxology as bx
import weather_maps as wm


# --------------------------------------------------------------------------
# The identity
# --------------------------------------------------------------------------

def _linear_patch(lat0=45.0, dz_dx=32.0 / 3e5, dh_dy=-60.0 / 3e5, n=41):
    """A patch with CONSTANT height and thickness gradients, crossing at 90 deg.

    Defaults are one house isobar interval (4 hPa == 32 gpm) per 300 km against
    one house thickness interval (6 dam == 60 m) per 300 km, thickness falling
    northward -- i.e. southerly geostrophic flow under a warm-south gradient,
    which is textbook warm advection and must come back positive.
    """
    span = 3.0                                   # degrees, small enough to stay planar
    lats = lat0 + np.linspace(-span, span, n)
    lons = np.linspace(-span, span, n) / np.cos(np.radians(lat0))
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(lat0))
    y = np.radians(LA - lat0) * bx.EARTH_R
    z0 = dz_dx * x                               # 1000 hPa height, m
    mslp = 1000.0 + z0 / bx.HPA_TO_GPM           # the module inverts this
    thk = (dh_dy * y) / 10.0                     # dam
    return LO, LA, mslp, thk


def _mid(a):
    """Centre cell -- away from the one-sided edge differences."""
    return float(np.asarray(a)[a.shape[0] // 2, a.shape[1] // 2])


def test_advection_matches_the_closed_form():
    """g^2/(f R ln2) * dZ0/dx * dh/dy, computed by hand, to float precision."""
    lat0, dz_dx, dh_dy = 45.0, 32.0 / 3e5, 60.0 / 3e5
    LO, LA, mslp, thk = _linear_patch(lat0, dz_dx, -dh_dy)
    got = _mid(bx.advection_field(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0))

    f = 2.0 * bx.OMEGA * np.sin(np.radians(lat0))
    expect = bx._K * dz_dx * dh_dy / f * 86400.0
    assert got == pytest.approx(expect, rel=1e-9)
    # ~8.6 K/day for a 300 km box at 45 deg -- a sanity anchor on the constant,
    # so a unit slip in _K cannot pass by changing both sides of the assert.
    assert 8.0 < got < 9.5


def test_southerly_flow_over_a_warm_south_gradient_is_WARM():
    """Sign convention. Backwards shading is the worst available failure: it is
    confident, legible, and exactly wrong."""
    LO, LA, mslp, thk = _linear_patch()
    assert _mid(bx.advection_field(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)) > 0


def test_reversing_the_thermal_gradient_reverses_the_sign_only():
    LO, LA, mslp, thk = _linear_patch()
    kw = dict(mslp_sigma=0, thk_sigma=0)
    warm = _mid(bx.advection_field(LO, LA, mslp, thk, **kw))
    cold = _mid(bx.advection_field(LO, LA, mslp, -thk, **kw))
    assert cold == pytest.approx(-warm, rel=1e-9)


def test_parallel_contours_advect_nothing():
    """The degenerate case the whole technique rests on: no crossing, no boxes,
    no advection, whatever the two gradients' magnitudes are."""
    lat0 = 45.0
    span = 3.0
    lats = lat0 + np.linspace(-span, span, 41)
    lons = np.linspace(-span, span, 41) / np.cos(np.radians(lat0))
    LO, LA = np.meshgrid(lons, lats)
    y = np.radians(LA - lat0) * bx.EARTH_R
    # BOTH fields vary along y alone -> gradients parallel -> J == 0.
    mslp = 1000.0 + (40.0 / 3e5) * y / bx.HPA_TO_GPM
    thk = ((-60.0 / 3e5) * y) / 10.0
    adv = bx.advection_field(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    assert abs(_mid(adv)) < 1e-9


def test_box_side_is_the_advection_read_back_through_the_intervals():
    """A_box = dZ0 dh / |J|, so the 300 km patch must measure 300 km. This is
    the reciprocity the shading ramp depends on -- if it breaks, 'darker means
    tighter' stops being true."""
    LO, LA, mslp, thk = _linear_patch()
    side = bx.box_side_km(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    assert _mid(side) == pytest.approx(300.0, rel=1e-6)


def test_the_equatorial_belt_is_masked_not_shaded():
    """1/f runs away at the equator; a tropical chart must not shade a band of
    nonsense across its middle."""
    lats = np.linspace(-30, 30, 61)
    lons = np.linspace(-5, 5, 41)
    LO, LA = np.meshgrid(lons, lats)
    mslp = 1000.0 + 0.4 * LO
    thk = 540.0 - 0.5 * LA
    adv = bx.advection_field(LO, LA, mslp, thk)
    assert np.all(np.ma.getmaskarray(adv)[np.abs(LA) < bx.LAT_FADE_LO])
    assert adv.count() > 0                       # but the mid-latitudes survive


# --------------------------------------------------------------------------
# The tapers (curvature and terrain -- the premise guards)
#
# The one property every test here leans on: a taper only REDUCES. The
# gradient-wind ratio applied as a "correction" would amplify ridge-side
# shading the geostrophic identity has no claim to, so the module fades to
# silence instead -- and a taper that ever amplifies is that bug reborn.
# --------------------------------------------------------------------------

def _bowl_patch(ro, lat0=45.0, dh_dy=60.0 / 3e5, n=41, span=3.0):
    """A paraboloid low, z0 = c r^2 / 2, crossed by a linear thickness field.

    Solid-body geostrophic rotation: |grad Z0| = c r and |kappa| = 1/r, so
    Ro = (g/f^2) c everywhere -- ONE curvature Rossby number for the whole
    patch (bar the f drift across it), dialled directly by ``ro``.
    """
    f = 2.0 * bx.OMEGA * np.sin(np.radians(lat0))
    c = ro * f * f / bx.G
    lats = lat0 + np.linspace(-span, span, n)
    lons = np.linspace(-span, span, n) / np.cos(np.radians(lat0))
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(lat0))
    y = np.radians(LA - lat0) * bx.EARTH_R
    z0 = 0.5 * c * (x * x + y * y)
    mslp = 1000.0 + z0 / bx.HPA_TO_GPM
    thk = (dh_dy * y) / 10.0
    return LO, LA, mslp, thk


_NO_SMOOTH = dict(mslp_sigma=0, thk_sigma=0)


def test_straight_flow_is_left_untouched_by_the_curvature_taper():
    """Linear fields have zero streamline curvature, so the default-on taper
    must be an exact no-op there -- the closed-form tests above depend on it."""
    LO, LA, mslp, thk = _linear_patch()
    on = bx.advection_field(LO, LA, mslp, thk, **_NO_SMOOTH)
    off = bx.advection_field(LO, LA, mslp, thk, curvature_taper=False,
                             **_NO_SMOOTH)
    assert np.ma.allclose(on, off, rtol=0, atol=0)


def test_a_vortex_past_the_ro_ceiling_fades_to_silence():
    """Ro ~ 9 is deep gradient-wind territory; the honest output is nothing."""
    LO, LA, mslp, thk = _bowl_patch(ro=9.0)
    on = bx.advection_field(LO, LA, mslp, thk, **_NO_SMOOTH)
    off = bx.advection_field(LO, LA, mslp, thk, curvature_taper=False,
                             **_NO_SMOOTH)
    assert float(np.abs(off).max()) > 1.0        # there WAS advection to hide
    assert float(np.abs(on).max()) < 1e-6 * float(np.abs(off).max())


def test_gentle_curvature_is_left_alone():
    """Ro ~ 0.5 sits under the fade floor: every synoptic wave has SOME
    curvature, and a taper that nibbled at all of them would dim the whole
    product, not guard its premise."""
    LO, LA, mslp, thk = _bowl_patch(ro=0.5)
    on = bx.advection_field(LO, LA, mslp, thk, **_NO_SMOOTH)
    off = bx.advection_field(LO, LA, mslp, thk, curvature_taper=False,
                             **_NO_SMOOTH)
    assert np.ma.allclose(on, off, rtol=0, atol=0)


def test_the_curvature_taper_never_amplifies():
    """|tapered| <= |untapered| pointwise, on a field wavy enough to visit
    troughs, ridges, cols and everything between."""
    lats = np.linspace(35.0, 55.0, 101)
    lons = np.linspace(-15.0, 15.0, 101)
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(45.0))
    y = np.radians(LA - 45.0) * bx.EARTH_R
    mslp = 1000.0 + 60.0 * np.sin(x / 8e5) * np.cos(y / 6e5) / bx.HPA_TO_GPM
    thk = 540.0 + 6.0 * np.cos(x / 7e5 + 1.0) * np.sin(y / 9e5)
    on = bx.advection_field(LO, LA, mslp, thk, **_NO_SMOOTH)
    off = bx.advection_field(LO, LA, mslp, thk, curvature_taper=False,
                             **_NO_SMOOTH)
    assert np.all(np.abs(on.filled(0.0)) <= np.abs(off.filled(0.0)) + 1e-9)


def test_terrain_above_the_band_is_silenced_and_the_fade_is_linear():
    LO, LA, mslp, thk = _linear_patch()
    base = bx.advection_field(LO, LA, mslp, thk, **_NO_SMOOTH)
    sea = bx.advection_field(LO, LA, mslp, thk,
                             elev_m=np.zeros_like(LO), **_NO_SMOOTH)
    mid = bx.advection_field(LO, LA, mslp, thk,
                             elev_m=np.full_like(LO, 1500.0), **_NO_SMOOTH)
    high = bx.advection_field(LO, LA, mslp, thk,
                              elev_m=np.full_like(LO, 3000.0), **_NO_SMOOTH)
    assert np.ma.allclose(sea, base, rtol=0, atol=0)   # sea level: no-op
    assert np.ma.allclose(mid, 0.5 * base, rtol=1e-12) # mid-band: half
    assert float(np.abs(high).max()) == 0.0            # plateau: silence


def test_the_box_rate_carries_the_tapers():
    """The boxes and the pointwise field must agree about where the premise
    holds -- and the taper kwargs must thread through box_shading without
    tripping label_boxes, which has no use for them."""
    LO, LA, mslp, thk = _linear_patch(n=161)
    plain = bx.box_shading(LO, LA, mslp, thk, **_NO_SMOOTH)
    sea = bx.box_shading(LO, LA, mslp, thk,
                         elev_m=np.zeros_like(LO), **_NO_SMOOTH)
    high = bx.box_shading(LO, LA, mslp, thk,
                          elev_m=np.full_like(LO, 3000.0), **_NO_SMOOTH)
    assert plain.any()
    assert np.array_equal(sea, plain)
    assert not high.any()


def test_sample_dem_reads_the_dem_in_the_right_orientation(monkeypatch):
    """Row 0 of an ETOPO export is the NORTH edge; a flipped read would fade
    the wrong hemisphere of every chart and no other test would notice."""
    import fb_topo
    dem = np.add.outer(np.arange(41) * 1000.0, np.arange(81) * 1.0)
    monkeypatch.setattr(fb_topo, "get_surface_elevation", lambda extent: dem)
    LO, LA = np.meshgrid(np.linspace(-10.0, 10.0, 81),
                         np.linspace(30.0, 50.0, 41))
    elev = bx.sample_dem(LO, LA)
    assert elev is not None and elev.shape == LO.shape
    assert elev[-1, 0] == dem[0, 0]      # northernmost mesh row = DEM row 0
    assert elev[0, 0] == dem[-1, 0]      # southernmost mesh row = last row
    assert np.all(np.diff(elev[:, 0]) < 0)   # climbs south in this DEM
    assert np.all(np.diff(elev[0, :]) > 0)   # and east


def test_sample_dem_fails_soft(monkeypatch):
    """No DEM, no taper, NO exception -- a chart is never held hostage."""
    import fb_topo
    monkeypatch.setattr(fb_topo, "get_surface_elevation", lambda extent: None)
    LO, LA = np.meshgrid(np.linspace(-5.0, 5.0, 11),
                         np.linspace(40.0, 50.0, 11))
    assert bx.sample_dem(LO, LA) is None

    def _boom(extent):
        raise RuntimeError("NCEI is having a day")
    monkeypatch.setattr(fb_topo, "get_surface_elevation", _boom)
    assert bx.sample_dem(LO, LA) is None


def test_the_taper_reads_the_ice_not_the_hillshades_rock(monkeypatch):
    """The hillshade's raster is BEDROCK under the Antarctic ice: DEM_all put
    Dome C at -247 m on 2026-09-16, under ~3,220 m of ice. A taper that reads
    it calls the whole plateau sea level and shades it -- the globe, with no
    taper at all, carried 593 top-rung knots on Antarctica that day.
    sample_dem must never ask that raster."""
    import fb_topo

    def _rock(extent):
        raise AssertionError("sample_dem read the hillshade's bedrock DEM")
    monkeypatch.setattr(fb_topo, "get_dem", _rock)
    ice = np.full((21, 41), 3220.0)
    monkeypatch.setattr(fb_topo, "get_surface_elevation", lambda extent: ice)
    LO, LA = np.meshgrid(np.linspace(110.0, 130.0, 41),
                         np.linspace(-80.0, -70.0, 21))
    elev = bx.sample_dem(LO, LA)
    assert elev is not None and np.all(elev == 3220.0)


def test_a_whole_world_mesh_wraps_into_one_raster(monkeypatch):
    """The globe's mesh pads its seam: -180.5..180.25, 1444 columns. Read as
    a dateline crossing, that box asks NCEI for ground west of -180, which no
    service covers. It must fold to ONE -180..180 raster, and the padded seam
    columns must read the same ground as the meridians they duplicate."""
    import fb_topo
    asked = []
    dem = np.tile(np.linspace(-180.0, 180.0, 1441), (361, 1))   # value = lon

    def _surface(extent):
        asked.append(fb_topo._norm_extent(extent))
        return dem
    monkeypatch.setattr(fb_topo, "get_surface_elevation", _surface)
    lons = np.arange(-180.5, 180.25 + 1e-9, 0.25)
    lats = np.arange(-90.0, 89.75 + 1e-9, 0.25)
    LO, LA = np.meshgrid(lons, lats)
    elev = bx.sample_dem(LO, LA)
    assert asked == [(-180.0, 180.0, -90.0, 89.75)]
    assert elev is not None and elev.shape == LO.shape

    def col(lon):
        return int(np.argmin(np.abs(lons - lon)))
    assert elev[0, col(-180.5)] == elev[0, col(179.5)]
    assert elev[0, col(180.25)] == elev[0, col(-179.75)]
    # and the read tracks longitude -- not a squeezed or shifted copy of it
    assert abs(elev[0, col(100.0)] - 100.0) <= 0.25


def _tiff_reply(level_for):
    """A stand-in for NCEI's exportImage: a small float32 GeoTIFF whose one
    elevation depends on which service the URL asked."""
    import io
    from PIL import Image

    def _urlopen(url, timeout=None):
        buf = io.BytesIO()
        Image.fromarray(np.full((8, 16), level_for(url), dtype=np.float32)
                        ).save(buf, format="TIFF")
        return io.BytesIO(buf.getvalue())
    return _urlopen


def test_the_ice_surface_fetch_never_falls_back_to_bedrock(monkeypatch,
                                                           tmp_path):
    """One service, no second: when ETOPO1's ice surface is down, the honest
    answer is no taper this run -- never the bedrock mosaic standing in for
    it -- and nothing lands in the forever-cache."""
    import fb_topo
    urls = []

    def _down(url, timeout=None):
        urls.append(url)
        raise OSError("NCEI is having a day")
    monkeypatch.setattr(fb_topo, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_topo, "_FAILED", set())
    monkeypatch.setattr(fb_topo.urllib.request, "urlopen", _down)
    assert fb_topo.get_surface_elevation([-80.0, -45.0, -73.0, -58.0]) is None
    assert urls and all("/ETOPO1_ice_surface/" in u for u in urls)
    assert not list(tmp_path.iterdir())


def test_ice_and_rock_never_share_a_cache_entry(monkeypatch, tmp_path):
    """Both rasters are cached forever, so a shared key would let whichever
    landed first answer for the other -- the taper reading rock again, or
    the hillshade drawing the ice."""
    import fb_topo
    monkeypatch.setattr(fb_topo, "_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fb_topo, "_FAILED", set())
    monkeypatch.setattr(fb_topo.urllib.request, "urlopen", _tiff_reply(
        lambda url: 3220.0 if "/ETOPO1_ice_surface/" in url else -247.0))
    box = [-80.0, -45.0, -73.0, -58.0]
    assert float(fb_topo.get_surface_elevation(box).max()) == 3220.0
    assert float(fb_topo.get_dem(box).max()) == -247.0

    # ...and each comes back as itself from the cache, network gone
    def _offline(url, timeout=None):
        raise AssertionError("served from the network, not the cache")
    monkeypatch.setattr(fb_topo.urllib.request, "urlopen", _offline)
    assert float(fb_topo.get_surface_elevation(box).max()) == 3220.0
    assert float(fb_topo.get_dem(box).max()) == -247.0


# --------------------------------------------------------------------------
# The ramp
# --------------------------------------------------------------------------

def test_the_ladder_is_monotone_and_geometric():
    """Bands must tile without gaps and darken upward, or 'deeper == tighter'
    is a lie the key still claims."""
    edges = [lo for lo, _hi, _a, _d in bx.BANDS]
    assert edges == sorted(edges)
    for (lo, hi, _a, _d), (nlo, _nhi, _na, _nd) in zip(bx.BANDS, bx.BANDS[1:]):
        assert hi == nlo                          # no gap, no overlap
        assert nlo == pytest.approx(2.0 * lo)     # doubling ladder
    alphas = [a for _lo, _hi, a, _d in bx.BANDS]
    dens = [d for _lo, _hi, _a, d in bx.BANDS]
    assert alphas == sorted(alphas) and alphas[-1] > alphas[0]
    assert dens == sorted(dens)
    assert len(bx.HATCH_ALPHA) == len(bx.BANDS)
    assert bx.HATCH_ALPHA == sorted(bx.HATCH_ALPHA)


def test_box_side_shrinks_as_the_ladder_climbs():
    sides = [bx.box_side_for_rate(lo) for lo, _hi, _a, _d in bx.BANDS]
    assert sides == sorted(sides, reverse=True)
    assert sides[0] > 400 and sides[-1] < 60      # ~490 km down to ~43 km


def test_the_two_signs_hatch_in_opposite_directions():
    """The sign has to survive a grayscale print, so it cannot ride on colour
    alone."""
    assert bx.WARM_HATCH != bx.COLD_HATCH
    assert bx.WARM_COLOR != bx.COLD_COLOR


def test_key_handles_fit_the_band_they_are_asked_for():
    for n in (2, 3):
        h = bx.key_handles(n=n)
        assert len(h) == 2 * n                    # n per sign
        assert all(x.get_label() for x in h)


# --------------------------------------------------------------------------
# The switch  (see this module's docstring -- this is the NameError that shipped)
# --------------------------------------------------------------------------

def test_the_pipeline_switch_exists_and_defaults_off():
    assert hasattr(wm, "DRAW_BOXOLOGY")
    assert wm.DRAW_BOXOLOGY is False


def test_the_switch_survives_reset_engine():
    """reset_engine() DELETES every name in _ENGINE_ABSENT, and the regional
    adapters call it on every run. A switch that lands in that list comes back
    as a NameError inside run_thickness_pipeline's except -- a chart that
    silently fails to render."""
    assert "DRAW_BOXOLOGY" in wm._ENGINE_DEFAULTS
    assert "DRAW_BOXOLOGY" not in wm._ENGINE_ABSENT
    try:
        wm.DRAW_BOXOLOGY = True
        wm.reset_engine()
        assert hasattr(wm, "DRAW_BOXOLOGY")
        assert wm.DRAW_BOXOLOGY is False          # restored to the default
    finally:
        wm.reset_engine()


def test_the_analysis_boxes_are_cut_at_the_isobars_own_sigma():
    """f608496 drew the thickness chart's isobars at sigma 1.5 while the
    shading went on cutting its boxes from MSLP at shade_boxes' default 3.0,
    so the color stopped short of or past the line it is meant to stop on.
    Both calls must read the one constant."""
    import ast
    tree = ast.parse(open(wm.__file__, encoding="utf-8").read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "run_thickness_pipeline")
    seen = {}
    for call in ast.walk(fn):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", None))
        want = {"draw_isobars": "sigma", "shade_boxes": "mslp_sigma"}.get(name)
        for kw in call.keywords if want else ():
            if kw.arg == want:
                seen[name] = ast.unparse(kw.value)
    assert seen == {"draw_isobars": "_THK_ISO_SIGMA",
                    "shade_boxes": "_THK_ISO_SIGMA"}


# --------------------------------------------------------------------------
# The boxes themselves (shade_boxes -- what the product actually draws)
# --------------------------------------------------------------------------

def test_the_boxes_measure_the_contour_intervals_they_are_cut_by():
    """The whole claim: a region of constant (isobar band, thickness band) IS
    the polygon the four lines bound. On a patch with 4 hPa every 300 km
    crossed by 6 dam every 300 km, the boxes must come out 300 km a side."""
    from scipy.ndimage import sum as lsum
    LO, LA, mslp, thk = _linear_patch(n=241)
    # _linear_patch spans 3 deg; widen it so several whole boxes fit inside.
    lat0 = 45.0
    lats = lat0 + np.linspace(-8, 8, 241)
    lons = np.linspace(-8, 8, 241) / np.cos(np.radians(lat0))
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(lat0))
    y = np.radians(LA - lat0) * bx.EARTH_R
    mslp = 1000.0 + ((32.0 / 3e5) * x) / bx.HPA_TO_GPM
    thk = 540.0 + ((-60.0 / 3e5) * y) / 10.0

    labels, n = bx.label_boxes(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    assert n > 4
    dx, dy = bx._metric(LO, LA)
    idx = np.arange(1, n + 1)
    area = np.asarray(lsum(np.nan_to_num(np.abs(dx * dy)), labels, idx))
    edge = set(np.unique(np.concatenate(
        [labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))) - {0}
    inner = np.sqrt([area[i] for i, l in enumerate(idx)
                     if l not in edge]) / 1000.0
    assert len(inner) >= 4
    assert inner.mean() == pytest.approx(300.0, abs=8.0)


def test_a_box_fills_as_one_flat_value():
    """A hand analyst shades a box one colour. If box_shading returned a
    gradient inside a box it would be the smooth field again wearing box
    edges."""
    LO, LA, mslp, thk = _linear_patch(n=161)
    labels, n = bx.label_boxes(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    band = bx.box_shading(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    for lab in range(1, n + 1):
        m = labels == lab
        if m.sum() and band[m].any():
            assert len(np.unique(band[m])) == 1, "a box came out two-toned"


def test_the_box_sign_agrees_with_the_pointwise_field():
    """Southerly flow over a warm-south gradient: warm, so every shaded box
    must be positive."""
    LO, LA, mslp, thk = _linear_patch(n=161)
    band = bx.box_shading(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    assert np.any(band > 0)
    assert not np.any(band < 0)
    flipped = bx.box_shading(LO, LA, mslp, -thk, mslp_sigma=0, thk_sigma=0)
    assert np.any(flipped < 0)
    assert not np.any(flipped > 0)


def test_frame_clipped_boxes_are_not_counted():
    """A box cut by the map edge has only the area that fit on the chart, so
    it would read as far tighter than it is."""
    LO, LA, mslp, thk = _linear_patch(n=161)
    labels, _n = bx.label_boxes(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    band = bx.box_shading(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    edge = set(np.unique(np.concatenate(
        [labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))) - {0}
    for lab in edge:
        assert not band[labels == lab].any(), "a clipped box was shaded"


def test_the_band_index_never_exceeds_the_ladder():
    """box_shading indexes FILL_ALPHA by |band| - 1, so a band off the end of
    the table is an IndexError at render time, not a colour glitch."""
    LO, LA, mslp, thk = _linear_patch(n=161)
    for scale in (1.0, 8.0, 40.0):
        band = bx.box_shading(LO, LA, mslp, thk * scale,
                              mslp_sigma=0, thk_sigma=0)
        assert np.abs(band).max() <= len(bx.BANDS)


def test_fill_alpha_covers_the_ladder_and_climbs():
    assert len(bx.FILL_ALPHA) == len(bx.BANDS)
    assert bx.FILL_ALPHA == sorted(bx.FILL_ALPHA)
    assert bx.FILL_ALPHA[-1] < 1.0, "an opaque box hides the chart under it"


# --------------------------------------------------------------------------
# Hours per box -- the globe readout's number
#
# A box is the stretch of an isobar channel between two thickness lines, and
# the channel carries a fixed geostrophic transport, so its area over that
# transport is how long the flow takes to carry one thickness interval past
# a point. The physics test times a PARCEL along the isobar instead, so it
# checks the claim rather than the formula restated.
# --------------------------------------------------------------------------

def _steep_patch(lat0=45.0, spacing_km=100.0, n=241, span=3.0):
    """Both contour families every ``spacing_km``, crossing at 90 degrees:
    N-S isobars (4 hPa) against E-W thickness lines (6 dam) falling north --
    southerly flow over a warm south, so every box is warm."""
    lats = lat0 + np.linspace(-span, span, n)
    lons = np.linspace(-span, span, n) / np.cos(np.radians(lat0))
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(lat0))
    y = np.radians(LA - lat0) * bx.EARTH_R
    gz = 32.0 / (spacing_km * 1e3)
    gh = 60.0 / (spacing_km * 1e3)
    return LO, LA, 1000.0 + gz * x / bx.HPA_TO_GPM, 540.0 - gh * y / 10.0


def test_box_fields_band_is_box_shading():
    """One labelling pass feeds both; the band must be box_shading's to the
    bit, tapers and all, or the globe's shade and the chart's disagree."""
    lats = np.linspace(35.0, 55.0, 121)
    lons = np.linspace(-15.0, 15.0, 121)
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(45.0))
    y = np.radians(LA - 45.0) * bx.EARTH_R
    mslp = 1000.0 + 60.0 * np.sin(x / 8e5) * np.cos(y / 6e5) / bx.HPA_TO_GPM
    thk = 540.0 + 30.0 * np.cos(x / 7e5 + 1.0) * np.sin(y / 9e5)
    elev = np.clip(4000.0 * np.sin(x / 5e5) ** 2, 0.0, None)
    fields = bx.box_fields(LO, LA, mslp, thk, elev_m=elev)
    band = bx.box_shading(LO, LA, mslp, thk, elev_m=elev)
    assert band.any(), "the fixture shades nothing"
    assert fields["band"].dtype == band.dtype
    assert np.array_equal(fields["band"], band)


def test_hours_per_box_is_a_parcels_trip_along_the_isobar():
    """The whole claim: the box's time is how long a parcel riding the
    surface geostrophic wind takes to cross it, from one thickness line to
    the next. 100 km boxes at 45N with a 4 hPa isobar interval: ~55 minutes.
    Within 6%, the cell-count error of a box's edges on this mesh."""
    from scipy.ndimage import mean as lmean
    LO, LA, mslp, thk = _steep_patch()
    fields = bx.box_fields(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    labels, n = bx.label_boxes(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    idx = np.arange(1, n + 1)
    hours = np.asarray(lmean(fields["hours"], labels, idx))
    timed = np.isfinite(hours)
    assert timed.sum() >= 16
    # the parcel: the gradient is fixed in the patch's own x, so the box's
    # isobar spacing runs with cos(lat0)/cos(lat); the thickness-line spacing
    # it rides across is 100 km
    phi = np.asarray(lmean(LA, labels, idx))
    f = np.asarray(lmean(np.abs(2.0 * bx.OMEGA * np.sin(np.radians(LA))),
                         labels, idx))
    stretch = np.cos(np.radians(45.0)) / np.cos(np.radians(phi))
    v0 = (bx.G / f) * (32.0 / 1e5) * stretch             # m/s along the isobar
    trip_h = 1e5 / v0 / 3600.0
    np.testing.assert_allclose(hours[timed], trip_h[timed], rtol=0.06)
    assert np.all(fields["why"][fields["band"] != 0] == bx.WHY_TIMED)
    # never a time where there is no shade
    assert not np.isfinite(fields["hours"][fields["band"] == 0]).any()


@pytest.mark.parametrize("fade,why", [
    ("terrain", bx.WHY_TERRAIN),
    ("latitude", bx.WHY_LATITUDE),
    ("curvature", bx.WHY_CURVATURE),
])
def test_a_faded_box_names_its_fade_and_carries_no_time(fade, why):
    """Evan, 2026-09-16: no number in fades. The shade dims where a premise
    fails, and a time stretched by that dimming is a corrected guess -- so a
    faded box says which premise is failing instead."""
    if fade == "terrain":
        LO, LA, mslp, thk = _steep_patch()
        fields = bx.box_fields(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0,
                               elev_m=np.full_like(LO, 1500.0))
    elif fade == "latitude":
        LO, LA, mslp, thk = _steep_patch(lat0=16.0, span=2.5)
        fields = bx.box_fields(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    else:
        LO, LA, mslp, thk = _bowl_patch(ro=2.0, n=241)
        fields = bx.box_fields(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
    shaded = fields["band"] != 0
    assert shaded.any(), "the fade silenced everything -- nothing to name"
    assert np.all(fields["why"][shaded] == why)
    assert not np.isfinite(fields["hours"][shaded]).any()


def test_a_box_the_grid_cannot_measure_is_below_grid_scale():
    """On the globe's 0.25-degree mesh a 60 km box covers ~10 cells, and its
    area -- so its time -- is set by where the grid points fell. Boxes under
    MIN_TIMED_CELLS say so; a 250 km box on the same mesh is timed."""
    lats = 45.0 + np.arange(-8.0, 8.0 + 1e-9, 0.25)
    lons = np.arange(-12.0, 12.0 + 1e-9, 0.25)
    LO, LA = np.meshgrid(lons, lats)
    x = np.radians(LO) * bx.EARTH_R * np.cos(np.radians(45.0))
    y = np.radians(LA - 45.0) * bx.EARTH_R
    theta = np.radians(50.0)
    for spacing_km, small in ((60.0, True), (250.0, False)):
        gz, gh = 32.0 / (spacing_km * 1e3), 60.0 / (spacing_km * 1e3)
        mslp = 1000.0 + gz * x / bx.HPA_TO_GPM
        thk = 540.0 + gh * (np.cos(theta) * x - np.sin(theta) * y) / 10.0
        fields = bx.box_fields(LO, LA, mslp, thk, mslp_sigma=0, thk_sigma=0)
        labels, n = bx.label_boxes(LO, LA, mslp, thk,
                                   mslp_sigma=0, thk_sigma=0)
        cells = np.bincount(labels.ravel(), minlength=n + 1)[labels]
        shaded = fields["band"] != 0
        assert shaded.any()
        assert np.all((cells[shaded] < bx.MIN_TIMED_CELLS) == small)
        if small:
            assert np.all(fields["why"][shaded] == bx.WHY_SUBGRID)
            assert not np.isfinite(fields["hours"][shaded]).any()
        else:
            assert np.isfinite(fields["hours"][shaded]).all()


def test_the_time_byte_carries_hours_and_every_reason():
    """The wire: log-quantized hours within half a step (1.6%), a code per
    held-back reason with its words in the meta, and 0 wherever the readout
    has nothing to say."""
    hours = np.array([13.0 / 60.0, 1.0, 5.2, 23.6, np.nan, np.nan, np.nan,
                      np.nan, np.nan])
    why = np.array([0, 0, 0, 0, bx.WHY_TIMED, bx.WHY_SUBGRID,
                    bx.WHY_LATITUDE, bx.WHY_CURVATURE, bx.WHY_TERRAIN])
    code = bx.box_time_bytes(hours, why)
    meta = bx.box_time_meta()
    assert code.dtype == np.uint8
    timed = code[:4].astype(float)
    assert np.all((timed >= 1) & (timed <= meta["steps"]))
    lo, hi = np.log(meta["lo_h"]), np.log(meta["hi_h"])
    step = (hi - lo) / (meta["steps"] - 1)
    back = np.exp(lo + (timed - 1) * step)
    assert np.all(np.abs(np.log(back / hours[:4])) <= step / 2 + 1e-9)
    assert np.exp(step) - 1 < 0.033, "the log step grew coarser than 3.3%"
    assert code[4] == 0, "an untimed, unexplained node must stay silent"
    assert [meta["why"][str(c)] for c in code[5:]] == [
        "below grid scale", "faded (low latitude)", "faded (curved flow)",
        "faded (high ground)"]


# --------------------------------------------------------------------------
# ...and the page: the hover says it, only while the bands are drawn
# --------------------------------------------------------------------------

def _readout_page(tmp_path):
    """A regional thickness-style tile with three boxes laid in by hand: a
    timed warm box west, a knot too small to time in the middle, a warm box
    faded over high ground east -- and an unshaded strip along the top."""
    import fb_meso_web
    lon = np.arange(-100.0, -59.0, 1.0)
    lat = np.arange(30.0, 51.0, 1.0)
    gx, gy = np.meshgrid(lon, lat)
    band = np.where(gx < -87, 3, np.where(gx < -73, -8, 2)).astype(np.int16)
    band[gy > 48] = 0
    hours = np.where(band == 3, 5.2, np.nan)
    why = np.where(band == -8, bx.WHY_SUBGRID,
                   np.where(band == 2, bx.WHY_TERRAIN, bx.WHY_TIMED))
    why[band == 0] = bx.WHY_TIMED
    code = bx.box_time_bytes(hours, why)
    t = fb_meso_web.tile(
        gx, gy, None, None, name="CONUS", source="fixture", step_deg=1.0,
        field=np.full(gx.shape, 546.0),
        fmeta={"label": "1000-500 mb Thickness (dam)", "lo": 474.0,
               "hi": 600.0, "ramp": [[0, 0, 255], [255, 0, 0]]},
        box=band, box_time=code,
        box_meta={"warm": bx.WARM_COLOR, "cold": bx.COLD_COLOR,
                  "alpha": [float(a) for a in bx.FILL_ALPHA],
                  "time": bx.box_time_meta()})
    page = fb_meso_web.emit(str(tmp_path), "boxology_readout", [t],
                            meta={"title": "Thickness", "source": "fixture",
                                  "valid": "16 Sep 2026 23Z"})
    return page, int(code[band == 3][0])


def _node_run(page, script):
    import json
    import os
    import shutil
    import subprocess
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    headless = os.path.join(_fb_sources.ROOT,
                            "gui_web", "fb_headless.js")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      this.onload = null; this.onerror = null;
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: 1280, height: 800});
    %s
    """ % (json.dumps(headless), json.dumps(str(page)), script)
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _hours_text(code):
    """The viewer's decode and rounding, restated -- so the page is held to
    exactly what the byte carries."""
    meta = bx.box_time_meta()
    if code == meta["steps"]:
        return "≥ 48 h"
    if code == 1:
        return "≤ 1 min"
    lo, hi = np.log(meta["lo_h"]), np.log(meta["hi_h"])
    h = float(np.exp(lo + (code - 1) / (meta["steps"] - 1) * (hi - lo)))
    m = round(h * 60)
    if m < 60:
        return f"{max(1, m)} min"
    t = round(h * 10) / 10
    return f"{t:.1f} h" if t < 10 else f"{round(h)} h"


def test_the_hover_times_the_box_only_while_boxology_is_drawn(tmp_path):
    page, code = _readout_page(tmp_path)
    got = _node_run(page, """
      const at = () => ({west: r.window.FB_BOX_AT(-95, 40),
                         mid: r.window.FB_BOX_AT(-80, 40),
                         east: r.window.FB_BOX_AT(-65, 40),
                         clear: r.window.FB_BOX_AT(-95, 49.6)});
      function sweep() {
        const cv = r.el('cv'), seen = {};
        for (var y = 20; y < 780; y += 20)
          for (var x = 20; x < 1260; x += 20) {
            cv.dispatch('mousemove', {clientX: x, clientY: y});
            seen[r.el('hud').textContent] = 1;
          }
        return Object.keys(seen);
      }
      const off = {at: at(), hud: sweep()};
      r.window.FB_BOX(true);
      const on = {at: at(), hud: sweep()};
      r.window.FB_BOX(false);
      const again = {at: at(), hud: sweep()};
      console.log(JSON.stringify({off: off, on: on, again: again}));
    """)
    timed = "warm box · " + _hours_text(code) + " per box"
    assert got["on"]["at"] == {"west": timed,
                               "mid": "cold box · below grid scale",
                               "east": "warm box · faded (high ground)",
                               "clear": None}
    # the hover carries the same words, after the thickness it sits in
    for words in (timed, "cold box · below grid scale",
                  "warm box · faded (high ground)"):
        hits = [h for h in got["on"]["hud"] if words in h]
        assert hits, f"the hover never said {words!r}"
        assert all(h.index("Thickness") < h.index(words) for h in hits)
    # switched off -- before, and after -- the readout says nothing of boxes
    for state in ("off", "again"):
        assert set(got[state]["at"].values()) == {None}
        assert not [h for h in got[state]["hud"] if " box" in h]


def test_the_ends_of_the_hours_scale_read_as_bounds(tmp_path):
    """box_time_bytes clips every time to 1 min..48 h before it quantizes,
    so the top code means "48 h or longer" -- a loose box whose rate gives
    200 hours carries it -- and the bottom one "a minute or less". Printed
    bare they read as measurements ("warm box · 48 h per box")."""
    import fb_meso_web
    lon = np.arange(-100.0, -59.0, 1.0)
    lat = np.arange(30.0, 51.0, 1.0)
    gx, gy = np.meshgrid(lon, lat)
    band = np.where(gx < -87, 3, np.where(gx < -73, 4, 2)).astype(np.int16)
    hours = np.where(band == 3, 200.0,
                     np.where(band == 4, 20.0 / 3600.0, 47.0))
    code = bx.box_time_bytes(hours, np.full(gx.shape, bx.WHY_TIMED))
    meta = bx.box_time_meta()
    assert int(code[0, 0]) == meta["steps"] and int(code[0, 20]) == 1
    t = fb_meso_web.tile(
        gx, gy, None, None, name="CONUS", source="fixture", step_deg=1.0,
        field=np.full(gx.shape, 546.0),
        fmeta={"label": "1000-500 mb Thickness (dam)", "lo": 474.0,
               "hi": 600.0, "ramp": [[0, 0, 255], [255, 0, 0]]},
        box=band, box_time=code,
        box_meta={"warm": bx.WARM_COLOR, "cold": bx.COLD_COLOR,
                  "alpha": [float(a) for a in bx.FILL_ALPHA],
                  "time": meta})
    page = fb_meso_web.emit(str(tmp_path), "boxology_ends", [t],
                            meta={"title": "Thickness", "source": "fixture",
                                  "valid": "16 Sep 2026 23Z"})
    got = _node_run(page, """
      r.window.FB_BOX(true);
      console.log(JSON.stringify({slow: r.window.FB_BOX_AT(-95, 40),
                                  fast: r.window.FB_BOX_AT(-80, 40),
                                  inside: r.window.FB_BOX_AT(-65, 40)}));
    """)
    assert got["slow"] == "warm box · ≥ 48 h per box", got
    assert got["fast"] == "warm box · ≤ 1 min per box", got
    # a reading inside the scale is still a reading
    assert int(code[0, 40]) < meta["steps"]
    assert got["inside"] == ("warm box · " + _hours_text(int(code[0, 40]))
                             + " per box"), got
    assert "≥" not in got["inside"], got


def test_a_ring_is_not_a_box_and_is_not_given_a_quantum():
    """Concentric isobars around a warm-core low cut RINGS, which integrate to
    zero advection (Green's theorem), not boxes. whole_boxes=True must rate
    them at their pointwise mean -- here nothing -- while a field of crossed
    straight contours, all whole boxes, is rated exactly as before."""
    lon, lat = np.meshgrid(np.arange(-20.0, 20.25, 0.25),
                           np.arange(30.0, 60.25, 0.25))
    r2 = (lon * np.cos(np.radians(45.0))) ** 2 + (lat - 45.0) ** 2
    mslp = 1012.0 - 24.0 * np.exp(-r2 / 40.0)
    thk = 552.0 + 14.0 * np.exp(-r2 / 40.0)          # concentric: J == 0
    kw = dict(mslp_sigma=0.0, curvature_taper=False)
    assert np.any(bx.box_shading(lon, lat, mslp, thk, whole_boxes=False, **kw))
    assert not np.any(bx.box_shading(lon, lat, mslp, thk, **kw))   # the default

    mslp2 = 1000.0 + 0.9 * (lon + 20.0)               # isobars north-south
    thk2 = 600.0 - 2.0 * (lat - 30.0)                 # thickness lines east-west
    a = bx.box_shading(lon, lat, mslp2, thk2, whole_boxes=False, **kw)
    b = bx.box_shading(lon, lat, mslp2, thk2, **kw)
    assert np.any(a) and np.array_equal(a, b)
