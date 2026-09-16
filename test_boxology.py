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
