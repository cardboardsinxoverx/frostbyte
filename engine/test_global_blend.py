"""The global frame's tier ladder: GFS base, local models blended in where
they actually reach.

THE RULES THESE PIN.

1. A world chart is not "the coarsest model that covers everything". The base
   is global GFS, but ICON still lays down over the frame and the NAM 3 km
   nest still lays down over CONUS -- so the places FrostByte has a local
   model are analyzed with it, inside one global picture.

2. Finest model wins, but ONLY where it has data. A tier that drew its full
   rectangle would put a box of sharper contours in the middle of the ocean;
   a tier that never drew would make the global frame pointlessly coarse.

3. The seam is feathered, not cut. A hard tier edge is a discontinuity in the
   field, and discontinuities in a height field are what the eye reads as
   weather that is not there.

4. The ladder must not LEAK. weather_maps is process state and one session
   renders many regions through it (see reset_engine); a global chart leaving
   its NAM tier behind would silently re-blend the next regional chart.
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
import logging

import numpy as np
import pytest

import weather_maps as wm

logging.disable(logging.CRITICAL)

GLOBAL_EXTENT = [-180.0, 180.0, -85.0, 85.0]
NAM_BOX = [-120.0, -70.0, 28.0, 48.0]     # stands in for the CONUS nest
ICON_BOX = [-170.0, 170.0, -60.0, 70.0]   # stands in for ICON's reach


def _flat(val, box, step=0.5):
    """A model that returns one constant over `box`, in the dict shape
    fetch_upper_air_model yields. Constant on purpose: after blending, the
    VALUE at a point names which model won there."""
    lon = np.arange(box[0], box[1], step)
    lat = np.arange(box[2], box[3], step)
    LON, LAT = np.meshgrid(lon, lat)
    f = np.full(LON.shape, float(val))
    return {'lat': LAT, 'lon': LON, 'hgt': f, 'u': f, 'v': f,
            'temp': f, 'rh': f}


@pytest.fixture(scope="module")
def world():
    """A global frame with a synthetic ladder: GFS 0, ICON 1, NAM 2.

    Blended ONCE for the module: the blend is about nine seconds, and the
    five tests that read it only sample the finished field. The patches are
    undone as soon as the blend returns, inside this fixture, so a
    module-scoped fixture leaks no engine state into the tests that run
    between its users."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(wm.__dict__, 'EXTENT', list(GLOBAL_EXTENT))
        mp.setattr(wm, 'fetch_upper_air_model',
                   lambda level: _flat(0, GLOBAL_EXTENT))
        mp.setattr(wm, 'fetch_icon_upper',
                   lambda level, extent: _flat(1, ICON_BOX))
        mp.setattr(wm, 'UA_EXTRA_TIERS',
                   ((lambda level, extent: _flat(2, NAM_BOX), 'NAM'),))
        mp.setattr(wm, '_ICON_BLEND', True)
        mp.setattr(wm, 'FORECAST_HOUR', 0)
        gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000,
                                                                GLOBAL_EXTENT)
    assert hgt is not None, "the base fetch itself failed"

    def at(lon, lat):
        j = int(np.abs(gx[0, :] - lon).argmin())
        i = int(np.abs(gy[:, 0] - lat).argmin())
        return float(hgt[i, j])

    return at


# ---------------------------------------------------------------------------
# Rules 1 and 2 -- the finest model that reaches a point is the one that drew it
# ---------------------------------------------------------------------------
def test_the_nest_wins_over_conus(world):
    assert world(-95, 38) == pytest.approx(2.0, abs=0.05)


def test_europe_gets_icon_not_the_conus_nest(world):
    """The nest's rectangle must not follow the frame around the world."""
    assert world(8, 50) == pytest.approx(1.0, abs=0.05)


def test_the_open_south_pacific_gets_icon(world):
    assert world(-140, -40) == pytest.approx(1.0, abs=0.05)


def test_outside_every_tier_the_base_survives(world):
    """Below ICON's reach there is nothing but GFS, and that is the honest
    answer -- not the nearest tier smeared south."""
    assert world(0, -80) == pytest.approx(0.0, abs=0.05)


# ---------------------------------------------------------------------------
# Rule 3 -- the seam
# ---------------------------------------------------------------------------
def test_the_tier_seam_is_feathered_not_cut(world):
    """Sampled across the nest's east edge: the values must descend through
    intermediate ones. A step between neighbouring cells is a discontinuity
    in the height field.

    The descent here is 2 -> 1, NOT 2 -> 0: this is the real ladder, so
    leaving the nest hands off to ICON underneath rather than to bare GFS.
    That is the whole point of stacking the tiers instead of choosing one."""
    band = [world(lon, 38) for lon in np.arange(-72.5, -69.0, 0.25)]
    assert band[0] > 1.9, f"did not start inside the nest: {band[0]}"
    assert band[-1] == pytest.approx(1.0, abs=0.05), \
        f"leaving the nest must land on ICON, not the base: {band[-1]}"
    partial = [v for v in band if 1.05 < v < 1.95]
    assert len(partial) >= 3, f"seam is a step, not a gradient: {band}"
    assert band == sorted(band, reverse=True), "seam is not monotonic"


# ---------------------------------------------------------------------------
# Rule 4 -- no leaks, and the regional paths are untouched
# ---------------------------------------------------------------------------
def test_reset_engine_clears_the_extra_tiers():
    wm.UA_EXTRA_TIERS = ((lambda level, extent: None, 'X'),)
    wm.reset_engine()
    assert wm.UA_EXTRA_TIERS == ()


def test_the_resolution_ladder():
    """0.25 deg global, 0.1 deg CONUS-scale, 0.05 deg mesoscale. The coarse
    step is a floor set by the data (GFS is 0.25), not a corner cut."""
    for extent, want in (([-97.25, -76.5, 24.25, 38.5], 0.05),
                         ([-125, -66.5, 20, 50], 0.1),
                         ([-170, -52, 7, 75], 0.1),
                         (GLOBAL_EXTENT, 0.25)):
        wm.EXTENT[:] = extent
        assert wm.blend_grid_res() == want, extent
    wm.reset_extent()


def test_the_nest_request_is_clamped_to_the_nest():
    """A global frame asks this tier for the world; NOMADS must still be asked
    only for the box the nest actually covers."""
    d = wm._NAM3K_DOMAIN
    w = max(d[0], GLOBAL_EXTENT[0] - 1.0)
    e = min(d[1], GLOBAL_EXTENT[1] + 1.0)
    assert (w, e) == (d[0], d[1])
    # ...and a CONUS ask is unchanged on the lon edges it already used.
    conus = [-125, -66.5, 20, 50]
    assert max(d[0], conus[0] - 1.0) == conus[0] - 1.0
    assert min(d[1], conus[1] + 1.0) == conus[1] + 1.0


# ---------------------------------------------------------------------------
# The regular-grid fast path -- what makes a global frame renderable at all
# ---------------------------------------------------------------------------
def _regular(box, step=0.25):
    lon_ax = np.arange(box[0], box[1], step)
    lat_ax = np.arange(box[2], box[3], step)
    LON, LAT = np.meshgrid(lon_ax, lat_ax)
    f = 9000 + 300 * np.sin(np.radians(LAT * 2)) + 120 * np.cos(np.radians(LON * 3))
    return {'lat': LAT, 'lon': LON, 'hgt': f, 'u': f * 0 + 10,
            'v': f * 0 - 5, 'temp': f * 0 + 250, 'rh': f * 0 + 50}


def test_a_global_source_is_recognized_as_a_regular_grid():
    m = _regular([-180, 180.25, -90, 90.25])
    axes = wm._regular_axes(m)
    assert axes is not None
    assert m['hgt'].size >= wm._REGULAR_GRID_MIN_PTS


def test_a_lambert_nest_is_not_mistaken_for_a_regular_grid():
    """The NAM 3 km nest is Lambert-Conformal: its lat/lon mesh is curved, so
    it must keep the scattered path however big it gets. Detected, never
    declared -- a fetcher must not be able to mislabel itself."""
    lon_ax = np.arange(-134, -60, 0.25)
    lat_ax = np.arange(20, 53, 0.25)
    LON, LAT = np.meshgrid(lon_ax, lat_ax)
    LON = LON + 0.4 * np.sin(np.radians(LAT))      # curve the columns
    m = {'lat': LAT, 'lon': LON, 'hgt': LAT * 0 + 9000}
    assert wm._regular_axes(m) is None


def test_the_global_grid_interpolates_in_seconds_and_accurately():
    """1.04M source points. The triangulation this replaces did not finish
    inside a fifteen-minute budget, which is why a world chart needs it."""
    import time
    m = _regular([-180, 180.25, -90, 90.25])
    assert m['hgt'].size > 1_000_000
    wm.EXTENT[:] = GLOBAL_EXTENT
    res = wm.blend_grid_res()
    gx, gy = np.meshgrid(np.arange(-180.5, 180.5, res),
                         np.arange(-85.5, 85.5, res))
    t0 = time.time()
    out = wm._interp_upper_to_grid(m, gx, gy)
    elapsed = time.time() - t0
    wm.reset_extent()
    assert out is not None
    assert elapsed < 60, f"global interpolation took {elapsed:.1f}s"
    hgt = out[0]
    truth = (9000 + 300 * np.sin(np.radians(gy * 2))
             + 120 * np.cos(np.radians(gx * 3)))
    inner = np.abs(gy) < 70
    assert np.max(np.abs(hgt[inner] - truth[inner])) < 5.0


def test_regional_sources_stay_on_the_scattered_path():
    """The threshold sits ABOVE every regional fetch this suite makes, so no
    existing chart changes its numbers because a performance fix landed."""
    for box in ([-131, -60, 14, 56],      # a CONUS GFS fetch
                [-176, -46, 1, 81],       # the US overview
                [-98, -76, 24, 39]):      # an SPC sector
        m = _regular(box)
        assert m['hgt'].size < wm._REGULAR_GRID_MIN_PTS, box


# ---------------------------------------------------------------------------
# Rule 1, the sharp edge: a tier that would DEGRADE the base must decline
# ---------------------------------------------------------------------------
def test_icon_declines_a_global_frame(monkeypatch):
    """ICON global is a 2.9M-cell mesh that gets thinned to ~220k. Over one
    region that is still a refinement; spread over the planet it is ~0.5 deg
    -- coarser than the 0.25 deg GFS base it exists to sharpen. And because
    ICON covers everything, the blend weight is ~1 nearly everywhere, so
    taking it would hand back a SMOOTHER map than plain GFS.

    Measured before this guard: a real global 300 mb run logged
    'Blended ICON/GFS (95% of frame at full tier)'.
    """
    monkeypatch.setattr(wm, '_ICON_BLEND', True)
    monkeypatch.setattr(wm, 'FORECAST_HOUR', 0)
    assert wm.fetch_icon_upper(30000, GLOBAL_EXTENT) is None


def test_icon_declines_before_paying_for_the_mesh(monkeypatch):
    """The refusal must come BEFORE the download, not after subsetting it."""
    called = []
    monkeypatch.setattr(wm, '_ICON_BLEND', True)
    monkeypatch.setattr(wm, 'FORECAST_HOUR', 0)
    monkeypatch.setattr(wm, '_icon_resolve',
                        lambda *a, **k: called.append('resolve'))
    monkeypatch.setattr(wm, '_icon_global_coords',
                        lambda *a, **k: called.append('coords'))
    assert wm.fetch_icon_upper(30000, GLOBAL_EXTENT) is None
    assert not called, f"paid for {called} before declining"


def test_a_regional_frame_still_gets_its_icon_tier(monkeypatch):
    """The guard must not cost the regional adapters their tier -- it is keyed
    on a global span, and every regional box is far below it."""
    monkeypatch.setattr(wm, '_ICON_BLEND', True)
    monkeypatch.setattr(wm, 'FORECAST_HOUR', 0)
    monkeypatch.setattr(wm, '_icon_resolve', lambda *a, **k: None)  # stop here
    for box in (list(wm._ICON_EU_BOX),        # Europe
                [-98, -15, 0, 45],            # Atlantic
                [100, 180, 0, 42]):           # West Pacific
        assert (box[1] - box[0]) <= 150, box
        # reaching _icon_resolve (and getting None from the stub) proves the
        # global guard did not fire for this extent
        assert wm.fetch_icon_upper(30000, box) is None


def test_the_eu_box_is_what_the_global_adapter_asks_icon_for():
    """Asked for its OWN box, ICON-EU stays 6.5 km; asked for the frame it
    would be declined by the guard above and the world chart would lose
    Europe's local model entirely."""
    assert wm._extent_in_icon_eu(list(wm._ICON_EU_BOX))
    assert (wm._ICON_EU_BOX[1] - wm._ICON_EU_BOX[0]) <= 150


# ---------------------------------------------------------------------------
# The global time budget: cap the traced axes, decimate the trace mesh
# ---------------------------------------------------------------------------
def _cap(cores, span):
    """Run the REAL budget, driven by EXTENT. This used to be a copy of the
    budget's logic living here in the test, which is why the test went on
    passing while the shipped rule starved a whole hemisphere: a mirror
    only ever tests itself."""
    wm.EXTENT[:] = [-180.0, -180.0 + span, -85.0, 85.0]
    try:
        wm.apply_jet_axis_budget(cores)
        return cores
    finally:
        wm.reset_extent()


def _cores(n):
    return [{'kt': 60 + i, 'seed': True, 'lon': 0.0, 'lat': 0.0}
            for i in range(n)]


def _two_hemispheres(n_south=40, n_north=16):
    """A late-August world: the southern hemisphere in winter carrying every
    fast core on the planet, the northern in summer with a real but slower
    jet. Measured on 30 Aug 2026 the fastest northern core was 124 kt and
    the twenty fastest cores on Earth ran 171 down to 142 kt, all southern."""
    south = [{'kt': 142.0 + i, 'seed': True, 'lon': float(i),
              'lat': -45.0, 'cls': 'PFJ'} for i in range(n_south)]
    north = [{'kt': 108.0 + i, 'seed': True, 'lon': float(i),
              'lat': 55.0, 'cls': 'PFJ'} for i in range(n_north)]
    return south + north


def test_a_global_frame_caps_the_traced_axes():
    """Each seeded core is a separate streamline integration across a
    360-degree field. A measured world 300 mb run seeded 56 and spent ~17 min
    tracing them, against ~2.5 min for all of its data."""
    cores = _cap(_cores(56), 360)
    assert sum(1 for c in cores if c['seed']) == wm.JET_GLOBAL_MAX_AXES


def test_the_cap_keeps_the_STRONGEST_axes():
    cores = _cap(_cores(56), 360)
    traced = sorted((c['kt'] for c in cores if c['seed']), reverse=True)
    everything = sorted((c['kt'] for c in _cores(56)), reverse=True)
    assert traced == everything[:wm.JET_GLOBAL_MAX_AXES]


def test_capped_cores_are_demoted_to_stars_never_dropped():
    """Rule 6's spirit: the wind maximum is still marked exactly where it is,
    it just does not get its own traced axis. A core that VANISHED would be
    the chart quietly under-reporting the pattern."""
    cores = _cap(_cores(56), 360)
    assert len(cores) == 56, "a core disappeared instead of being demoted"
    assert sum(1 for c in cores if not c['seed']) == 56 - wm.JET_GLOBAL_MAX_AXES


def test_the_budget_reaches_both_hemispheres():
    """Evan: the jet never shows on the northern hemisphere.

    Ranked by knots alone the budget hands every slot to whichever
    hemisphere is in WINTER -- on 30 Aug 2026 the planet's twenty
    strongest cores were all southern and the strongest northern core
    ranked thirty-third, so the world chart traced no northern axis at
    all, and in February the south would vanish instead. The cap is a
    TIME budget and still holds exactly; it just has to be SPENT across
    both hemispheres, which is what its own comment always claimed it was
    sized for."""
    cores = _cap(_two_hemispheres(), 360)
    kept = [c for c in cores if c['seed']]
    assert len(kept) == wm.JET_GLOBAL_MAX_AXES, "the time budget moved"
    north = [c for c in kept if c['lat'] > 0]
    south = [c for c in kept if c['lat'] < 0]
    assert north, "the northern hemisphere got no axis at all"
    assert south, "the southern hemisphere got no axis at all"
    # and within a hemisphere it is still strongest-first
    assert min(c['kt'] for c in north) == max(
        c['kt'] for c in cores if c['lat'] > 0 and not c['seed']) + 1


def test_the_budget_spreads_across_jet_families_too():
    """The same starvation one level down: a hemisphere whose subtropical
    jet is slower than its polar jet would lose the STJ entirely. The
    budget covers 'both hemispheres' polar and subtropical jets' -- so the
    round-robin runs over hemisphere x class, not hemisphere alone."""
    cores = ([{'kt': 150.0 + i, 'seed': True, 'lon': float(i),
               'lat': -45.0, 'cls': 'PFJ'} for i in range(30)]
             + [{'kt': 90.0 + i, 'seed': True, 'lon': float(i),
                 'lat': -28.0, 'cls': 'STJ'} for i in range(30)])
    kept = [c for c in _cap(cores, 360) if c['seed']]
    assert {c['cls'] for c in kept} == {'PFJ', 'STJ'}


def test_a_regional_frame_never_reaches_the_cap():
    """A CONUS chart seeds a handful, so this is global-only in practice as
    well as in intent."""
    cores = _cap(_cores(9), 58.5)
    assert all(c['seed'] for c in cores)


def test_an_under_budget_global_frame_is_untouched():
    cores = _cap(_cores(12), 360)
    assert all(c['seed'] for c in cores)


def test_the_decimated_trace_mesh_keeps_streamplots_shape_contract():
    """streamplot wants u of shape (len(y), len(x)). Decimating the MESH (not
    the data) must keep that true, or the traces raise instead of drawing."""
    res = 0.25
    gx, gy = np.meshgrid(np.arange(-180.5, 180.5, res),
                         np.arange(-85.5, 85.5, res))
    u = np.zeros_like(gx)
    for tr in (1, 2):
        x_1d, y_1d = gx[0, ::tr], gy[::tr, 0]
        assert u[::tr, ::tr].shape == (y_1d.size, x_1d.size), tr


def test_decimation_does_not_alter_the_values_it_keeps():
    """The mesh is thinned; no field is resampled, averaged or smoothed, so
    every value the tracer reads is exactly the value that was computed."""
    a = np.arange(24.0).reshape(4, 6)
    assert np.array_equal(a[::2, ::2], np.array([[0., 2., 4.],
                                                 [12., 14., 16.]]))


# ---------------------------------------------------------------------------
# NaN containment: one missing wind must not blank a hemisphere
# ---------------------------------------------------------------------------
def _eu_tier_with_one_bad_wind():
    """A Europe-sized tier whose HEIGHT is everywhere good and which is
    missing exactly one wind value."""
    lon = np.arange(-23, 63, 1.0)
    lat = np.arange(29, 71, 1.0)
    LON, LAT = np.meshgrid(lon, lat)
    u = np.full(LON.shape, 30.0)
    u[0, 0] = np.nan
    return {'lat': LAT, 'lon': LON,
            'hgt': np.full(LON.shape, 9300.0),
            'temp': np.full(LON.shape, 233.0),
            'u': u, 'v': np.full(LON.shape, 5.0),
            'rh': np.full(LON.shape, 50.0)}


def _world_grid():
    wm.EXTENT[:] = GLOBAL_EXTENT
    res = wm.blend_grid_res()
    g = np.meshgrid(np.arange(-180.5, 180.5, res),
                    np.arange(-85.5, 85.5, res))
    wm.reset_extent()
    return g


def test_one_missing_wind_does_not_blank_the_southern_hemisphere():
    """The point-validity mask admits a point on hgt and temp alone, so a
    good height with a missing WIND is kept and carries its NaN into the
    values array. LinearND spreads it to the touching triangles and -- far
    worse -- NearestND hands it to every cell whose nearest native point is
    that one.

    Regional charts hide this: the backfill reaches a few tenths of a degree.
    On a world grid with a Europe-sized tier, the nearest tier point to the
    Southern Ocean is a box edge, and one NaN there blanked a third of the
    hemisphere. Measured on a real 300 mb world analysis: hgt 0.0% NaN
    against u/v 34.4%.
    """
    gx, gy = _world_grid()
    hgt, u, v, temp, rh, _cov = wm._interp_upper_to_grid(
        _eu_tier_with_one_bad_wind(), gx, gy)
    assert not np.isnan(hgt).any(), "height was never the problem"
    assert not np.isnan(u).any(), "NaN wind leaked across the grid"
    assert not np.isnan(v).any()


def test_the_repair_uses_a_real_neighbour_not_a_fill_value():
    """Filling from the nearest finite NATIVE point, so the repaired cell
    carries the field's own value rather than a zero that would read as calm
    air in the middle of a jet."""
    gx, gy = _world_grid()
    out = wm._interp_upper_to_grid(_eu_tier_with_one_bad_wind(), gx, gy)
    u = out[1]
    j = int(np.abs(gx[0, :] - 10.0).argmin())
    i = int(np.abs(gy[:, 0] - 50.0).argmin())
    assert u[i, j] == pytest.approx(30.0, abs=0.5)


def test_a_field_that_is_entirely_missing_does_not_kill_the_chart():
    """rh is routinely absent. It must come back as zeros, not as None
    unpacked into five variables."""
    m = _eu_tier_with_one_bad_wind()
    m['rh'] = np.full(m['hgt'].shape, np.nan)
    gx, gy = _world_grid()
    out = wm._interp_upper_to_grid(m, gx, gy)
    assert out is not None
    assert not np.isnan(out[4]).any()


def test_a_clean_regional_field_is_untouched_by_the_repair():
    """The repair costs nothing and changes nothing when the field is clean,
    which is the usual case."""
    lon = np.arange(-131, -60, 0.25)
    lat = np.arange(14, 56, 0.25)
    LON, LAT = np.meshgrid(lon, lat)
    f = 9000 + 300 * np.sin(np.radians(LAT * 2))
    m = {'lat': LAT, 'lon': LON, 'hgt': f, 'temp': f * 0 + 250,
         'u': f * 0 + 10, 'v': f * 0 - 5, 'rh': f * 0 + 50}
    gx, gy = np.meshgrid(np.arange(-130, -61, 0.1), np.arange(15, 55, 0.1))
    out = wm._interp_upper_to_grid(m, gx, gy)
    assert out is not None
    assert np.allclose(out[1], 10.0, atol=0.01)
    assert np.allclose(out[2], -5.0, atol=0.01)


# ---------------------------------------------------------------------------
# Rule 5 -- a tier is placed where its COORDINATES say, so the coordinates
#           have to be coordinates
#
# The bug this section exists for shipped and drew a picture nobody could
# argue with. NCSS returns the requested fields FIRST and the lat/lon arrays
# it appends LAST, and the fetchers picked their latitude with a scan for the
# first variable whose name CONTAINS "lat" -- which is
# "Re-LAT-ive_humidity_height_above_ground". RAP's latitude therefore came
# back as relative humidity: 5..100 "degrees", 28% of it past the pole.
#
# Nothing downstream could catch it. RH arrives shaped (1, 1, ny, nx) and
# flattens to exactly as many points as the (ny, nx) longitudes beside it, so
# the shapes agreed; the values were finite; the field was real weather. The
# only symptom was that RAP -- the HIGHER tier -- claimed a wedge of Arctic
# Canada it cannot see, and won it from GFS, painting 2.3 in of precipitable
# water over 85N ice in September at roughly seven times the real value.
# ---------------------------------------------------------------------------
class _FakeVar:
    def __init__(self, arr):
        self._a = np.asarray(arr)
        self.shape = self._a.shape
        self.ndim = self._a.ndim

    def __getitem__(self, k):
        return self._a[k]


class _FakeNC:
    """An NCSS response in the order NCSS actually returns one: the data
    variables, then the coordinates add_lonlat(True) appends."""
    def __init__(self, pairs):
        self.variables = dict(pairs)


def _rap_shaped_response():
    lon, lat = np.meshgrid(np.linspace(-139.9, -57.4, 40),
                           np.linspace(16.3, 58.4, 30))
    rh = np.random.default_rng(0).uniform(5.0, 100.0, (1, 1, 30, 40))
    return _FakeNC([
        ('Relative_humidity_height_above_ground', _FakeVar(rh)),
        ('Precipitable_water_entire_atmosphere_single_layer',
         _FakeVar(np.full((1, 30, 40), 20.0))),
        ('lat', _FakeVar(lat)),
        ('lon', _FakeVar(lon)),
    ])


def test_latitude_is_not_relative_humidity():
    """The whole bug in one assertion: 'lat' is a substring of "relative"."""
    assert 'lat' in 'Relative_humidity_height_above_ground'.lower()
    data = _rap_shaped_response()
    lat, lon = wm._latlon_arrays(
        data, ('Relative_humidity_height_above_ground',
               'Precipitable_water_entire_atmosphere_single_layer'))
    assert lat.shape == (30, 40), "picked a (1, 1, ny, nx) field, not the grid"
    assert np.abs(lat).max() <= 90.0
    assert lat.min() == pytest.approx(16.3, abs=0.1)
    assert lat.max() == pytest.approx(58.4, abs=0.1)


def test_a_requested_field_is_never_mistaken_for_a_coordinate():
    """Belt and braces for a feed that ships no plain 'lat': the fallback
    scan still may not hand back something we asked for."""
    data = _rap_shaped_response()
    del data.variables['lat']
    with pytest.raises(ValueError):
        wm._latlon_arrays(data, ('Relative_humidity_height_above_ground',
                                 'Precipitable_water_entire_atmosphere_'
                                 'single_layer'))


def test_a_latitude_off_the_planet_is_an_error_not_a_relocation():
    """A tier that goes MISSING is visible in the log and on the chart. A
    tier drawn in the wrong hemisphere is neither, so this raises."""
    lon, lat = np.meshgrid(np.linspace(-140, -57, 20), np.linspace(5, 100, 15))
    data = _FakeNC([('lat', _FakeVar(lat)), ('lon', _FakeVar(lon))])
    with pytest.raises(ValueError, match="past the 90"):
        wm._latlon_arrays(data)


def _box_source(box, val, step=0.5):
    """A PWAT source over `box` only, in the fetcher dict shape."""
    lon, lat = np.meshgrid(np.arange(box[0], box[1], step),
                           np.arange(box[2], box[3], step))
    return {'lat': lat, 'lon': lon, 'pwat': np.full(lon.shape, float(val))}


def test_the_conus_tier_cannot_claim_the_arctic():
    """The end-to-end property. RAP over CONUS at 60 mm, GFS everywhere at
    5 mm: north of RAP's domain the answer is GFS's, whatever longitude you
    stand at. Sampled inside the CONUS longitude band, which is exactly where
    the mis-read latitude used to smear RAP to the pole."""
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, _box_source([-140, -57, 16, 58], 60.0),
        _box_source([-180, 180, -89, 89], 5.0, step=1.0), ext)
    assert pw is not None

    def at(lon, lat):
        j = int(np.abs(gx[0, :] - lon).argmin())
        i = int(np.abs(gy[:, 0] - lat).argmin())
        return float(pw[i, j])

    assert at(-100, 40) == pytest.approx(60.0, abs=1.0), "RAP must win CONUS"
    for lat in (70, 80, 88):
        assert at(-100, lat) == pytest.approx(5.0, abs=1.0), \
            f"RAP leaked to {lat}N"


def test_a_tier_whose_coordinates_do_not_fit_its_field_is_dropped():
    """The structural guard, independent of where the coordinates came from:
    the shapes agreed only by accident before (a (1, 1, ny, nx) array flattens
    to the same count as (ny, nx)), so the blend checks them itself."""
    bad = _box_source([-140, -57, 16, 58], 60.0)
    bad['lat'] = bad['lat'][None, None, ...][:, :, :-1, :]     # wrong shape
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, bad, _box_source([-180, 180, -89, 89], 5.0, step=1.0), ext)
    assert pw is not None, "the GFS tier must still draw"
    assert np.nanmax(pw) == pytest.approx(5.0, abs=1.0), \
        "the mis-shaped tier was blended in anyway"


def test_a_humidity_field_wearing_the_latitudes_name_is_dropped():
    """The bug itself, end to end, with the mis-read array left in place: the
    shape check cannot see it — (1, 1, ny, nx) squeezes to the grid's own
    shape — so the blend checks that the latitudes MARCH. Random humidity
    does not, and the tier is dropped instead of scattered up the globe."""
    rap = _box_source([-140, -57, 16, 58], 60.0)
    rap['lat'] = np.random.default_rng(0).uniform(
        5.0, 100.0, (1, 1) + rap['lat'].shape)          # RH, as it arrived
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, rap, _box_source([-180, 180, -89, 89], 5.0, step=1.0), ext)
    j = int(np.abs(gx[0, :] + 100).argmin())
    i = int(np.abs(gy[:, 0] - 80).argmin())
    assert float(pw[i, j]) == pytest.approx(5.0, abs=1.0), \
        "relative humidity was accepted as latitude and RAP reached 80N"


def test_a_north_first_grid_is_not_mistaken_for_a_broken_one():
    """Half the feeds arrive north-first (see _axis_index). Descending
    latitudes march just as honestly as ascending ones."""
    rap = _box_source([-140, -57, 16, 58], 60.0)
    rap = {k: v[::-1] for k, v in rap.items()}
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, rap, _box_source([-180, 180, -89, 89], 5.0, step=1.0), ext)
    j = int(np.abs(gx[0, :] + 100).argmin())
    i = int(np.abs(gy[:, 0] - 40).argmin())
    assert float(pw[i, j]) == pytest.approx(60.0, abs=2.0), \
        "a north-first RAP tier was wrongly dropped"


# ---------------------------------------------------------------------------
# Rule 6 -- a tier may only be weighted where it HAS data
#
# griddata() interpolates inside the source's hull and returns NaN outside it;
# blend_pwat_tiered then nearest-fills those cells so the array stays defined.
# That fill is fabricated, and it is piecewise CONSTANT -- a Voronoi plateau,
# whose cells have straight edges.
#
# The weight used to be a feather on distance to the nearest native POINT,
# which cannot tell the two apart: a cell just past the domain edge is still
# only half a grid step from the outermost native point, so it scored FULL
# weight while holding a fabricated value. The result was a thin ring of
# straight-edged fill at full strength around each limited-area model, which
# drew that model's domain boundary across the map -- HRRR's western edge and
# RAP's, two faint straight lines down the eastern Pacific on the global PWAT
# field, in a place neither model can see.
# ---------------------------------------------------------------------------
def _pwat_box(box, val, step=0.5):
    lon, lat = np.meshgrid(np.arange(box[0], box[1], step),
                           np.arange(box[2], box[3], step))
    return {'lat': lat, 'lon': lon, 'pwat': np.full(lon.shape, float(val))}


def test_a_tier_is_not_weighted_outside_its_own_data():
    """A cell one grid step beyond the regional model belongs to the global
    one. Sampled just past a CONUS-shaped box, on a constant-valued pair so
    the VALUE names which tier won there."""
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, _pwat_box([-130, -65, 25, 50], 60.0),
        _pwat_box([-180, 180, -89, 89], 5.0, step=1.0), ext)

    def at(lon, lat):
        j = int(np.abs(gx[0, :] - lon).argmin())
        i = int(np.abs(gy[:, 0] - lat).argmin())
        return float(pw[i, j])

    assert at(-100, 38) == pytest.approx(60.0, abs=1.0), "the regional tier must win inside"
    # Sampled a QUARTER DEGREE outside the box, which is the whole point: that
    # is where the old distance-to-nearest-point feather still scored 0.93 and
    # handed the fabricated fill almost full strength. Three degrees out, both
    # the old rule and the new one say GFS, and the test would prove nothing.
    for lon, lat in ((-130.25, 38.0), (-64.75, 38.0), (-100.0, 50.25), (-100.0, 24.75)):
        assert at(lon, lat) == pytest.approx(5.0, abs=1.5), \
            f"the regional tier leaked to {lat}N {lon}E, a quarter degree " \
            f"outside its own data"


def test_the_seam_is_made_of_real_data_on_both_sides():
    """Across the handoff the field must move monotonically from one tier's
    value to the other's. A plateau of nearest-fill riding at full weight
    puts a flat step in the middle of that ramp -- the straight line."""
    ext = [-180.0, 180.0, -89.5, 89.5]
    gy, gx, pw = wm.blend_pwat_tiered(
        None, _pwat_box([-130, -65, 25, 50], 60.0),
        _pwat_box([-180, 180, -89, 89], 5.0, step=1.0), ext)
    i = int(np.abs(gy[:, 0] - 38).argmin())
    j0 = int(np.abs(gx[0, :] + 136).argmin())
    j1 = int(np.abs(gx[0, :] + 126).argmin())
    prof = pw[i, j0:j1]
    d = np.diff(prof)
    assert (d >= -1e-6).all(), "the handoff reverses direction partway across"
    assert prof[0] == pytest.approx(5.0, abs=1.0)
    assert prof[-1] == pytest.approx(60.0, abs=1.5)


def test_longitude_is_a_circle_at_the_wrap_seam():
    """The blend grid is padded half a degree past +/-180, so a global source
    has to be handed its seam columns a full turn round -- otherwise the
    padding falls outside the triangulation's hull, carries no weight, and
    the globe gets a discontinuity exactly where it wraps."""
    ext = [-180.0, 180.0, -89.5, 89.5]
    lon, lat = np.meshgrid(np.arange(-180, 180, 1.0), np.arange(-89, 89, 1.0))
    # a smooth zonal wave -- continuous ACROSS the seam, so any step there
    # is the blend's own doing and not the field's
    src = {'lat': lat, 'lon': lon, 'pwat': 25.0 + 10.0 * np.cos(np.radians(lon))}
    gy, gx, pw = wm.blend_pwat_tiered(None, None, src, ext)
    assert pw is not None
    jp = int(np.abs(gx[0, :] - 180.0).argmin())
    jm = int(np.abs(gx[0, :] + 180.0).argmin())
    step = np.abs(pw[:, jp] - pw[:, jm])
    assert np.nanmax(step) < 1.0, \
        f"+180 and -180 are the same meridian but differ by {np.nanmax(step):.2f} mm"


def test_a_tier_does_not_bridge_the_gap_in_its_own_footprint():
    """griddata fills the CONVEX hull, so anything concave in a source's
    footprint gets spanned by long thin triangles and filled with pure
    interpolation across the gap. A Lambert domain is exactly that shape --
    its lat/lon edges are curved, and HRRR's hull reached 3.1 deg past its own
    data into the eastern Pacific and over the Caribbean, drawing straight
    lines through water it cannot see. Two lobes make the same defect big
    enough to assert on: the gap between them belongs to the global tier.
    """
    ext = [-180.0, 180.0, -89.5, 89.5]
    west = _pwat_box([-130, -115, 25, 50], 60.0)
    east = _pwat_box([-85, -70, 25, 50], 60.0)
    two_lobed = {k: np.concatenate([west[k], east[k]], axis=1) for k in west}
    gy, gx, pw = wm.blend_pwat_tiered(
        None, two_lobed, _pwat_box([-180, 180, -89, 89], 5.0, step=1.0), ext)

    def at(lon, lat):
        j = int(np.abs(gx[0, :] - lon).argmin())
        i = int(np.abs(gy[:, 0] - lat).argmin())
        return float(pw[i, j])

    assert at(-122, 38) == pytest.approx(60.0, abs=1.5), "the western lobe"
    assert at(-77, 38) == pytest.approx(60.0, abs=1.5), "the eastern lobe"
    for lon in (-108, -100, -92):
        assert at(lon, 38) == pytest.approx(5.0, abs=1.5), \
            f"the tier bridged its own gap at {lon}E — convex hull, not coverage"
