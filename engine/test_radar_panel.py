"""The live-panel MRMS path: routing, colortable, pooling, and the fast reader.

Everything here is offline. The network parts (panel_frames' listing and
fetch) are exercised by actually running the GUI panel; what is pinned down
here is the arithmetic underneath, because that is where a radar picture goes
quietly wrong — a shifted grid or a smeared core still LOOKS like weather.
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

import radar_mrms as rm


# --- routing -------------------------------------------------------------
def test_every_mrms_region_routes_to_its_own_domain():
    """The catalog and the domain bounds are two hand-maintained tables of the
    same fact. Every region in REGIONS must land on the domain it declares, or
    the panel silently falls back to RainViewer over ground MRMS covers."""
    for region, (*extent, domain) in rm.REGIONS.items():
        assert rm.domain_for_extent(extent) == domain, region


def test_conus_wins_where_the_mosaics_overlap():
    """South Florida sits inside both the CONUS and the CARIB grid. CONUS is
    the one carrying its radars, so the ordering in MRMS_DOMAIN_BOUNDS has to
    put it first."""
    assert rm.domain_for_extent((-83.0, -80.0, 24.5, 26.5)) == ""


def test_partly_covered_frames_are_refused():
    """Whole-box containment, not overlap: half a frame of echoes reads as
    clear air over the other half."""
    assert rm.domain_for_extent((-140.0, -60.0, 20.0, 55.0)) is None   # west of CONUS
    assert rm.domain_for_extent((-130.0, -60.0, 20.0, 60.0)) is None   # north of it
    assert rm.domain_for_extent((-10.0, 40.0, 35.0, 60.0)) is None     # Europe
    assert rm.domain_for_extent((-180.0, 180.0, -70.0, 70.0)) is None  # the globe


def test_the_gui_s_own_default_view_is_an_mrms_frame():
    """The radar panel opens on the CONUS box padded 2 deg (sector_map's
    _frame_extent). If that padding ever pushes past the mosaic, the DEFAULT
    view of the tab quietly drops to the worldwide composite."""
    conus = rm.REGIONS["conus"][:4]
    padded = (conus[0] - 2, conus[1] + 2, conus[2] - 2, conus[3] + 2)
    assert rm.domain_for_extent(padded) == ""


def test_garbage_extents_route_nowhere_rather_than_raising():
    assert rm.domain_for_extent(None) is None
    assert rm.domain_for_extent(("x", 1, 2, 3)) is None
    assert rm.domain_for_extent((10.0, -10.0, 20.0, 30.0)) is None     # inverted


# --- colortable ----------------------------------------------------------
def test_no_coverage_sentinels_come_out_transparent():
    """MRMS fills unscanned ground with -999 / -99. Painted rather than
    dropped, they'd be a solid rectangle of the palette's first color across
    everywhere the radars can't see."""
    rgba = rm.colorize_field(np.array([[-999.0, -99.0, np.nan, 0.0, 4.9]],
                                      dtype='float32'))
    assert rgba.shape == (1, 5, 4)
    assert not rgba[..., 3].any()


def test_dbz_bins_match_the_rendered_colortable():
    """The panel and the PNG it previews must be ONE colortable. Each bin's
    midpoint has to land on that bin's color from _DBZ_COLORS."""
    mids = [(a + b) / 2.0 for a, b in zip(rm._DBZ_BOUNDS, rm._DBZ_BOUNDS[1:])]
    rgba = rm.colorize_field(np.array([mids], dtype='float32'))
    for i, hexc in enumerate(rm._DBZ_COLORS):
        want = tuple(int(hexc.lstrip('#')[j:j + 2], 16) for j in (0, 2, 4))
        assert tuple(rgba[0, i, :3]) == want, (i, mids[i])
        assert rgba[0, i, 3] == 255


def test_echoes_above_the_top_bound_saturate_instead_of_wrapping():
    """A 90 dBZ return is off the table's top. It must read as the over
    color -- black past 75 dBZ since 2026-09-21 (Evan: "anything thats over 75
    is black"), the colorbar's pointed end -- not fall off the end into
    transparent or wrap to the bottom."""
    top = rm.colorize_field(np.array([[74.0, 75.0, 80.0, 200.0]], dtype='float32'))
    purple = tuple(int(rm._DBZ_COLORS[-1].lstrip('#')[j:j + 2], 16) for j in (0, 2, 4))
    assert tuple(top[0, 0, :3]) == purple, "the top bin itself is still the top color"
    for i in (1, 2, 3):
        assert tuple(top[0, i]) == (0, 0, 0, 255), (i, top[0, i])


def test_qpe_is_converted_to_inches_before_the_lookup():
    """MRMS QPE is stored in mm and the colortable is in inches. 25.4 mm is
    exactly 1.00 in, which must land in the 1.0-1.5 in bin, not the top one."""
    prod = "MultiSensor_QPE_01H_Pass2"
    one_inch = rm.colorize_field(np.array([[25.4]], dtype='float32'), prod)
    bin_idx = rm._QPE_BOUNDS.index(1.0)
    want = rm._QPE_COLORS[bin_idx].lstrip('#')
    assert tuple(one_inch[0, 0, :3]) == tuple(int(want[j:j + 2], 16) for j in (0, 2, 4))
    # And a trace under the first bound is still nothing at all.
    assert rm.colorize_field(np.array([[0.2]], dtype='float32'), prod)[0, 0, 3] == 0


# --- pooling -------------------------------------------------------------
def test_pooling_keeps_the_core_instead_of_averaging_it_away():
    """The whole argument for block MAX. A single 60 dBZ core inside 20 dBZ
    rain has to survive the shrink — a mean would report 20-something and a
    stride would report whatever cell it happened to land on."""
    field = np.full((400, 400), 20.0, dtype='float32')
    field[137, 241] = 60.0
    lon = np.linspace(-100.0, -96.0, 400)
    lat = np.linspace(40.0, 36.0, 400)
    _lo, _la, pooled = rm._pool_to_budget(lon, lat, field, max_px=10_000)
    assert pooled.size <= 10_000
    assert pooled.max() == 60.0


def test_pooling_does_not_shift_the_field():
    """Pooled cells take the CENTRE of their block. Cornering them instead
    walks every echo half a block north-west — a couple of km on the CONUS
    grid, which is a county."""
    lon = np.linspace(-100.0, -90.0, 100)
    lat = np.linspace(45.0, 35.0, 100)
    field = np.zeros((100, 100), dtype='float32')
    lo, la, pooled = rm._pool_to_budget(lon, lat, field, max_px=625)
    # The coordinate vectors describe the pooled array, axis for axis.
    assert pooled.shape == (la.size, lo.size)
    # Centres, so the pooled grid stays inside the source and centred on it.
    assert lo[0] > lon[0] and lo[-1] < lon[-1]
    assert la[0] < lat[0] and la[-1] > lat[-1]
    span_in = (lon[0] + lon[-1]) / 2.0
    span_out = (lo[0] + lo[-1]) / 2.0
    assert abs(span_in - span_out) < 0.05


def test_small_fields_are_left_exactly_alone():
    lon = np.linspace(-100.0, -99.0, 40)
    lat = np.linspace(40.0, 39.0, 30)
    field = np.arange(1200, dtype='float32').reshape(30, 40)
    lo, la, out = rm._pool_to_budget(lon, lat, field, max_px=10_000)
    assert out is field and lo is lon and la is lat


def test_nan_never_wins_a_pool():
    """np.max propagates NaN. One missing cell must not blank the block it is
    in — the finite return next to it is the answer."""
    field = np.full((20, 20), 30.0, dtype='float32')
    field[0, 0] = np.nan
    lon = np.linspace(-100.0, -99.0, 20)
    lat = np.linspace(40.0, 39.0, 20)
    _lo, _la, pooled = rm._pool_to_budget(lon, lat, field, max_px=25)
    assert np.isfinite(pooled).all()
    assert pooled.max() == 30.0


# --- the fast reader -----------------------------------------------------
def test_the_fast_reader_declines_what_it_cannot_read():
    """_read_mrms_eccodes is deliberately narrow. Anything that isn't a plain
    regular_ll MRMS message must return None so read_mrms_field falls through
    to cfgrib, rather than raise and take the render with it."""
    assert rm._read_mrms_eccodes("/nonexistent/not-a.grib2") is None


def test_panel_frames_refuses_ground_it_cannot_cover():
    """Routing is the caller's job, but panel_frames must not silently fetch a
    CONUS mosaic for a European extent."""
    with pytest.raises(RuntimeError, match="not covered"):
        rm.panel_frames((-10.0, 40.0, 35.0, 60.0), n_frames=2)
