"""test_basin_env.py — the Tropical tab's basin environment set.

What this covers is the set added 2026-09-18: the three SST-anomaly charts,
ocean heat potential, mid-level dry air, Saharan dust and deep-layer steering,
plus the two modules underneath them (fb_oisst's slicing and normals, fb_gfsbox's
NOMADS fetch) and the wiring that makes the GUI row, the file on disk and the
rota's idea of that file the same thing.

The tests worth naming, because each one is a bug that was live in this tree:

  * test_the_longitude_axis_follows_scan_order -- eccodes' distinctLongitudes
    SORTS a wrapped subregion, so a dust plume drawn from it is pasted one
    column off and wrapped around the map.
  * test_cut_does_not_sort_an_already_sorted_axis -- a .sortby on a lazily
    opened OPeNDAP array pulls the WHOLE global field first. On the 1/12-degree
    ocean analysis that is two gigabytes and a render that never returns.
  * test_a_warm_layer_under_the_thermocline_is_not_fuel -- TCHP integrates to
    the FIRST 26 C crossing; counting a deep inversion would hand a cyclone
    heat it can never mix up.
  * test_every_environment_job_credits_its_own_key -- the rota judges a product
    by the file name the GUI writes. A stem typo in either place is a chart
    that rebuilds forever and never counts as done.

Nothing here reaches the network.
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
import sys
import types
from datetime import datetime, timezone

import numpy as np
import pytest
import xarray as xr

import fb_gfsbox
import fb_oisst
import fb_tropchart as FT
import fb_trop_auto as TA
import ocean_heat
import sst_anomaly
import tropical_env


# ======================================================================
# the basin table
# ======================================================================
@pytest.mark.parametrize("spelling,slug", [
    ("atl", "atl"), ("Atlantic", "atl"), ("AL", "atl"), ("north atlantic", "atl"),
    ("epac", "epac"), ("E. Pacific", "epac"), ("EP", "epac"), ("CP", "epac"),
    ("wpac", "wpac"), ("W. Pacific", "wpac"), ("WP", "wpac"),
])
def test_every_spelling_the_suite_uses_resolves(spelling, slug):
    """The GUI says "E. Pacific", the rota says "EP", a person says "epac".
    All three reach the same window, and CP shares EPac exactly as it shares
    the EPac scripts."""
    assert FT.basin_slug(spelling) == slug


def test_an_unknown_basin_is_refused_not_guessed():
    with pytest.raises(ValueError):
        FT.basin_slug("mediterranean")


@pytest.mark.parametrize("slug", sorted(FT.BASINS))
def test_the_reference_box_is_inside_the_map(slug):
    """A quoted areal mean has to come from a box the reader can see; a box
    off the edge of the map is a number nobody can check."""
    rec = FT.BASINS[slug]
    lon0, lon1, lat0, lat1 = rec["extent"]
    b0, b1, bl0, bl1 = rec["ref_box"]
    assert lon0 <= min(b0, b1) and max(b0, b1) <= lon1
    assert lat0 <= bl0 < bl1 <= lat1


def test_the_box_mean_is_area_weighted():
    """cos(lat) weighting, not a flat average: a 10-degree-tall box's poleward
    rows cover less ocean than its equatorial ones."""
    lat = np.array([0.0, 30.0, 60.0])
    lon = np.array([-40.0, -30.0])
    field = np.array([[3.0, 3.0], [0.0, 0.0], [0.0, 0.0]])
    got = FT.ref_box_mean(field, lon, lat, (-45.0, -25.0, -5.0, 65.0))
    w = np.cos(np.deg2rad(lat))
    assert got == pytest.approx(3.0 * w[0] / w.sum(), rel=1e-6)


def test_the_box_mean_ignores_land():
    lat = np.array([10.0, 15.0])
    lon = np.array([-40.0, -30.0])
    field = np.array([[2.0, np.nan], [2.0, 2.0]])
    assert FT.ref_box_mean(field, lon, lat, (-45.0, -25.0, 5.0, 20.0)) == \
        pytest.approx(2.0)


def test_the_box_mean_finds_a_signed_box_on_a_positive_axis():
    """The W. Pacific window stays on OISST's 0-360 axis while the box is
    written the way people say it. Same place, two conventions."""
    lat = np.array([10.0, 12.0])
    lon = np.array([340.0, 350.0])           # i.e. 20W and 10W
    field = np.ones((2, 2)) * 4.0
    assert FT.ref_box_mean(field, lon, lat, (-25.0, -5.0, 5.0, 15.0)) == \
        pytest.approx(4.0)


def test_smoothing_keeps_the_land_mask():
    arr = np.arange(36.0).reshape(6, 6)
    arr[2, 3] = np.nan
    out = FT.smooth(arr, 1.0)
    assert out.shape == arr.shape
    assert np.isnan(out[2, 3])
    assert np.isfinite(out[0, 0])


# ======================================================================
# fb_oisst: the window, the cut, the normals
# ======================================================================
def _global_field():
    """A synthetic OISST-shaped global field on the native 0-360 axis, whose
    value encodes its own longitude so a mis-spliced cut is visible."""
    lat = np.arange(-89.875, 90.0, 0.25)
    lon = np.arange(0.125, 360.0, 0.25)
    val = np.tile(lon, (lat.size, 1)).astype("float32")
    return xr.DataArray(val, coords={"lat": lat, "lon": lon},
                        dims=("lat", "lon"), name="sst")


@pytest.mark.parametrize("slug,expect", [
    ("atl", (-105.0, 10.0)), ("epac", (-180.0, -70.0)), ("wpac", (95.0, 180.0)),
])
def test_the_fetch_window_is_clamped_to_its_own_convention(slug, expect):
    lo, hi, _, _ = fb_oisst.window(FT.BASINS[slug]["extent"])
    assert (lo, hi) == expect


@pytest.mark.parametrize("slug", sorted(FT.BASINS))
def test_the_cut_covers_the_map_and_stays_monotonic(slug):
    cut = fb_oisst.cut(_global_field(), FT.BASINS[slug]["extent"])
    lon = cut.lon.values
    lon0, lon1, lat0, lat1 = FT.BASINS[slug]["extent"]
    assert np.all(np.diff(lon) > 0), "contourf needs a monotonic axis"
    # Within one grid cell of the frame: OISST's cells are centered on .125,
    # so a window clamped at the dateline reaches -179.875, not -180.
    assert lon.min() <= lon0 + 0.3 and lon.max() >= lon1 - 0.3, \
        "the fill must reach the frame"
    assert cut.lat.values.min() <= lat0 + 0.3
    assert cut.lat.values.max() >= lat1 - 0.3


def test_the_atlantic_cut_keeps_the_strip_east_of_greenwich():
    """The bug this rule exists for: one slice of a 0-360 axis cannot reach
    both sides of the meridian, and the Atlantic window's 0-5E strip (Alboran,
    the Gulf of Guinea) came back empty."""
    cut = fb_oisst.cut(_global_field(), FT.BASINS["atl"]["extent"])
    assert (cut.lon.values > 0).any() and (cut.lon.values < 0).any()
    # The value encodes the SOURCE longitude, so a mis-spliced column shows up
    # as a discontinuity rather than as a plausible map.
    east = cut.sel(lon=slice(0.0, 5.0)).isel(lat=0).values
    assert np.allclose(east, np.arange(east.size) * 0.25 + east[0])


def test_cut_does_not_sort_an_already_sorted_axis(monkeypatch):
    """A sortby on a lazily-opened remote array materializes the whole field
    before anything is sliced -- two gigabytes on the ocean analysis."""
    calls = []
    real = xr.DataArray.sortby

    def counting(self, *a, **k):
        calls.append(a[0] if a else None)
        return real(self, *a, **k)

    monkeypatch.setattr(xr.DataArray, "sortby", counting)
    fb_oisst.cut(_global_field(), FT.BASINS["atl"]["extent"])
    assert calls == [], f"cut() sorted an already-ascending axis: {calls}"


def test_a_descending_axis_is_still_sorted(monkeypatch):
    """...but a field that really does arrive upside down must be fixed."""
    da = _global_field().isel(lat=slice(None, None, -1))
    cut = fb_oisst.cut(da, FT.BASINS["atl"]["extent"])
    assert np.all(np.diff(cut.lat.values) > 0)


@pytest.mark.parametrize("day,idx", [
    ("2026-01-01", 0), ("2026-12-31", 364), ("2026-03-01", 59),
    ("2024-02-28", 58), ("2024-02-29", 58), ("2024-03-01", 59),
    ("2024-12-31", 364),
])
def test_the_normal_is_picked_by_calendar_day_not_day_of_year(day, idx):
    """The normals file has 365 days and no Feb 29, so day-of-year runs one
    ahead of it from March of a leap year -- ten months of comparing today
    against yesterday's normal, every fourth year."""
    assert fb_oisst.ltm_index(day) == idx


def test_the_anomaly_is_the_analysis_minus_that_days_normal(monkeypatch):
    lat, lon = np.array([10.0, 11.0]), np.array([-40.0, -39.0])
    sst = xr.DataArray(np.full((2, 2), 29.0), coords={"lat": lat, "lon": lon},
                       dims=("lat", "lon"))
    # The normals file is written by a different job, so its coordinates are
    # the same places with different float noise. Aligned naively, every cell
    # comes back NaN.
    ltm = xr.DataArray(np.full((2, 2), 27.5),
                       coords={"lat": lat + 1e-9, "lon": lon + 1e-9},
                       dims=("lat", "lon"))
    monkeypatch.setattr(fb_oisst, "latest_analysis",
                        lambda *a, **k: (sst, "2026-09-16"))
    monkeypatch.setattr(fb_oisst, "normals", lambda *a, **k: ltm)
    anom, got_sst, day = fb_oisst.anomaly((-50, -30, 5, 20), "atl")
    assert day == "2026-09-16"
    assert np.allclose(anom.values, 1.5)
    assert got_sst is sst


def test_no_normal_means_no_anomaly(monkeypatch):
    """A chart labeled "departure from normal" must not draw an absolute
    field when the normal is missing."""
    sst = xr.DataArray(np.full((2, 2), 29.0),
                       coords={"lat": [1.0, 2.0], "lon": [3.0, 4.0]},
                       dims=("lat", "lon"))
    monkeypatch.setattr(fb_oisst, "latest_analysis",
                        lambda *a, **k: (sst, "2026-09-16"))
    monkeypatch.setattr(fb_oisst, "normals", lambda *a, **k: None)
    anom, _sst, _day = fb_oisst.anomaly((-50, -30, 5, 20), "atl")
    assert anom is None


def test_the_week_ago_date_is_seven_days_back_across_new_year():
    assert fb_oisst.week_before("2026-01-03") == "2025-12-27"
    assert fb_oisst.week_before("2026-09-16") == "2026-09-09"


def test_a_stale_cache_hit_for_a_dated_slice_is_refused(monkeypatch):
    """For the week-ago field a stale hit is not a slow chart, it is the
    wrong week."""
    fake = types.SimpleNamespace(
        read=lambda variant, extent: ("array", "2026-09-01"),
        store=lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "fb_oisst_cache", fake)
    assert fb_oisst._cache_read("x", [0, 1, 2, 3], want_date="2026-09-09") is None
    assert fb_oisst._cache_read("x", [0, 1, 2, 3], want_date="2026-09-01") is not None
    assert fb_oisst._cache_read("x", [0, 1, 2, 3]) is not None


# ======================================================================
# ocean heat potential
# ======================================================================
def _column(depth, temp):
    return np.asarray(temp, dtype="float64")[:, None, None] * np.ones((1, 2, 2))


def test_the_heat_potential_matches_a_hand_integration():
    """28 C down to 60 m, then linear to 20 C at 150 m: the isotherm sits at
    82.5 m and the integral is 142.5 K m, i.e. 58.4 kJ/cm2."""
    depth = np.array([0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 125, 150.0])
    prof = np.where(depth <= 60, 28.0, 28.0 - (depth - 60) * (8.0 / 90.0))
    q, d26 = ocean_heat.tchp_from_profile(_column(depth, prof), depth)
    assert d26[0, 0] == pytest.approx(82.5, abs=0.01)
    assert q[0, 0] == pytest.approx(1026 * 3993 * 142.5 * 1e-7, rel=1e-6)


def test_cold_water_has_no_heat_potential_not_a_negative_one():
    depth = np.array([0, 50, 100.0])
    q, d26 = ocean_heat.tchp_from_profile(_column(depth, [20.0, 18.0, 15.0]),
                                          depth)
    assert q[0, 0] == 0.0 and d26[0, 0] == 0.0


def test_a_warm_layer_under_the_thermocline_is_not_fuel():
    """The integral stops at the FIRST crossing. A 27 C inversion under 200 m
    of cold water is heat no cyclone can reach."""
    depth = np.array([0, 25, 50, 75, 100, 150, 200.0])
    prof = [28.0, 27.0, 24.0, 22.0, 21.0, 27.0, 27.0]
    q, d26 = ocean_heat.tchp_from_profile(_column(depth, prof), depth)
    shallow = ocean_heat.tchp_from_profile(
        _column(depth, [28.0, 27.0, 24.0, 22.0, 21.0, 20.0, 19.0]), depth)[0]
    assert d26[0, 0] < 50.0
    assert q[0, 0] == pytest.approx(shallow[0, 0])


def test_land_stays_land():
    depth = np.array([0, 50, 100.0])
    temp = _column(depth, [28.0, 27.0, 20.0])
    temp[:, 0, 0] = np.nan
    q, d26 = ocean_heat.tchp_from_profile(temp, depth)
    assert np.isnan(q[0, 0]) and np.isnan(d26[0, 0])
    assert np.isfinite(q[1, 1])


@pytest.mark.parametrize("slug", sorted(FT.BASINS))
def test_the_ocean_window_uses_basic_slicing_only(slug, monkeypatch):
    """Everything in the ocean read is a plain slice on purpose: a sortby or a
    fancy index makes xarray pull the whole 1/12-degree global field first."""
    calls = []
    real = xr.DataArray.sortby
    monkeypatch.setattr(xr.DataArray, "sortby",
                        lambda self, *a, **k: (calls.append(a), real(self, *a, **k))[1])
    lat = np.arange(-80.0, 90.0, 0.5)
    lon = np.arange(0.0, 360.0, 0.5)
    da = xr.DataArray(np.zeros((3, lat.size, lon.size), dtype="float32"),
                      coords={"depth": [0.0, 10.0, 20.0], "lat": lat, "lon": lon},
                      dims=("depth", "lat", "lon"))
    out = ocean_heat._window_strided(da, FT.BASINS[slug]["extent"], 2)
    lon0, lon1, _, _ = FT.BASINS[slug]["extent"]
    assert calls == []
    assert np.all(np.diff(out.lon.values) > 0)
    assert out.lon.values.min() <= lon0 and out.lon.values.max() >= lon1


# ======================================================================
# fb_gfsbox: the NOMADS fetch
# ======================================================================
def test_the_gfs_cycle_walks_back_from_the_posting_lag():
    """f000 lands about 3.5 h after cycle time; the aerosol run trails it."""
    now = datetime(2026, 9, 18, 3, 20, tzinfo=timezone.utc)
    assert fb_gfsbox.GFS.newest_cycle(now).hour == 18
    assert fb_gfsbox.GFS.newest_cycle(now).day == 17
    chem = fb_gfsbox.GEFS_CHEM.newest_cycle(now)
    assert (chem.day, chem.hour) == (17, 18)


def test_the_query_quotes_the_whole_atmosphere_level():
    """The grib filter wants the parentheses percent-encoded and the spaces as
    underscores; unquoted, the request comes back as a holding page."""
    cyc = datetime(2026, 9, 17, 18, tzinfo=timezone.utc)
    q = fb_gfsbox._query(cyc, [fb_gfsbox.column("pwat", "PWAT", "pwat")],
                         (-104, 9, 1, 54))
    assert "lev_entire_atmosphere_%28considered_as_a_single_layer%29=on" in q
    assert "gfs.t18z.pgrb2.0p25.f000" in q
    assert "leftlon=-104.0" in q and "toplat=54.0" in q


def test_the_aerosol_query_points_at_the_chem_directory():
    cyc = datetime(2026, 9, 17, 18, tzinfo=timezone.utc)
    q = fb_gfsbox._query(cyc, [fb_gfsbox.aerosol("dust")], (-60, 0, 5, 30),
                         source=fb_gfsbox.GEFS_CHEM)
    assert "%2Fchem%2Fpgrb2ap25" in q and "gefs.chem.t18z.a2d_0p25.f000" in q
    assert "var_AOTK=on" in q


class _FakeEccodes:
    """Just enough eccodes to answer the keyed decoder: two messages on a
    subregion that wraps Greenwich, written in scan order 280 -> 360."""

    def __init__(self, records):
        self.records = list(records)
        self._i = 0

    def codes_grib_new_from_file(self, fh):
        if self._i >= len(self.records):
            return None
        self._i += 1
        return self._i

    def codes_get(self, gid, key):
        rec = self.records[gid - 1]
        if key in rec:
            return rec[key]
        raise KeyError(key)

    def codes_get_values(self, gid):
        return self.records[gid - 1]["values"]

    def codes_release(self, gid):
        pass


def _wrapped_records():
    ni, nj = 4, 2
    grid = {"Ni": ni, "Nj": nj, "longitudeOfFirstGridPointInDegrees": 358.0,
            "latitudeOfFirstGridPointInDegrees": 10.0,
            "iDirectionIncrementInDegrees": 1.0,
            "jDirectionIncrementInDegrees": 1.0,
            "iScansNegatively": 0, "jScansPositively": 1,
            "parameterNumber": 102, "scaledValueOfFirstWavelength": 545}
    dust = dict(grid, constituentType=62001,
                values=np.array([1.0, 2.0, 3.0, 4.0, 1.0, 2.0, 3.0, 4.0]))
    total = dict(grid, constituentType=62000,
                 values=np.array([9.0] * 8))
    return [dust, total]


def test_the_longitude_axis_follows_scan_order(monkeypatch, tmp_path):
    """eccodes' distinctLongitudes SORTS a wrapped subregion ([0, 358, 359])
    while the values stay in scan order, which pastes one column of the map at
    the wrong edge. The axis is built from the grid definition instead."""
    monkeypatch.setitem(sys.modules, "eccodes", _FakeEccodes(_wrapped_records()))
    path = tmp_path / "x.grib2"
    path.write_bytes(b"")
    lon, lat, got = fb_gfsbox._decode(str(path), [fb_gfsbox.aerosol("dust")])
    assert list(lon) == [-2.0, -1.0, 0.0, 1.0]
    assert list(lat) == [10.0, 11.0]
    assert got["dust"][0].tolist() == [1.0, 2.0, 3.0, 4.0]


def test_the_aerosol_is_picked_by_constituent(monkeypatch, tmp_path):
    """Every GEFS-Aerosols record decodes as shortName 'unknown'; the only
    thing telling dust from the total is the GRIB constituentType."""
    monkeypatch.setitem(sys.modules, "eccodes", _FakeEccodes(_wrapped_records()))
    path = tmp_path / "x.grib2"
    path.write_bytes(b"")
    _lon, _lat, got = fb_gfsbox._decode(
        str(path), [fb_gfsbox.aerosol("dust"),
                    fb_gfsbox.aerosol("total", fb_gfsbox.AEROSOL_TOTAL)])
    assert got["dust"].max() == 4.0
    assert got["total"].max() == 9.0


def test_a_column_on_the_dateline_is_dropped():
    """Cartopy projects a filled contour as a polygon, and a polygon whose
    edge lies exactly on +-180 comes back from shapely as a GeometryCollection
    that cartopy then subscripts and dies on. It is data-dependent: the same
    E. Pacific chart rendered off the 00Z GFS and died on the 18Z. The GFS
    grid puts a point ON the dateline for the two windows that reach it."""
    lon = np.array([-180.0, -179.75, -179.5])
    fields = {"rh": np.arange(6.0).reshape(2, 3)}
    out_lon, out = fb_gfsbox._trim_antimeridian(lon, fields)
    assert list(out_lon) == [-179.75, -179.5]
    assert out["rh"].shape == (2, 2)
    assert out["rh"][0].tolist() == [1.0, 2.0]

    east = np.array([179.5, 179.75, 180.0])
    out_lon, out = fb_gfsbox._trim_antimeridian(east, {"rh": np.zeros((2, 3))})
    assert list(out_lon) == [179.5, 179.75]

    inner = np.array([-100.0, -99.75])
    same_lon, same = fb_gfsbox._trim_antimeridian(inner, {"rh": np.zeros((2, 2))})
    assert list(same_lon) == list(inner) and same["rh"].shape == (2, 2)


def test_a_missing_field_is_an_error_not_a_blank_map(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "eccodes", _FakeEccodes(_wrapped_records()))
    path = tmp_path / "x.grib2"
    path.write_bytes(b"")
    with pytest.raises(KeyError):
        fb_gfsbox._decode(str(path), [fb_gfsbox.aerosol("smoke", 62009)])


# ======================================================================
# the steering mean
# ======================================================================
def test_the_steering_weights_are_layer_thicknesses():
    """Mass-weighted means what it says: the 700-500 slab carries more of the
    cyclone than the 250-225 one and must not count the same."""
    w = tropical_env.dlm_weights()
    assert w.sum() == pytest.approx(1.0)
    assert len(w) == len(tropical_env.DLM_LEVELS)
    edges = tropical_env.DLM_EDGES
    assert edges[0] - edges[-1] == 650                     # 850 hPa to 200 hPa
    assert w[1] == pytest.approx((775 - 600) / 650.0)      # the 700 hPa slab
    assert w.argmax() == 1


def test_a_uniform_wind_survives_the_weighting():
    w = tropical_env.dlm_weights()
    assert float(sum(wi * 12.0 for wi in w)) == pytest.approx(12.0)


# ======================================================================
# wiring: the GUI row, the file, and the rota's idea of the file
# ======================================================================
ENV_ROWS = ("sstanom", "sstachg", "sstarel", "ohc", "dryair", "dust", "steering")


def test_every_row_has_a_refresh_window():
    for row in TA.BASIN_ROWS:
        assert row in TA.ROW_REFRESH, f"{row} would fall back to a guess"


def test_the_ocean_rows_refresh_on_the_daily_clock():
    """OISST and the ocean analysis post once a day; rebuilding them hourly
    buys nothing and costs a lane."""
    for row in ("sstanom", "sstachg", "sstarel", "ohc"):
        assert TA.ROW_REFRESH[row] == TA.REFRESH_SLOW_S
    for row in ("dryair", "dust", "steering"):
        assert TA.ROW_REFRESH[row] == TA.REFRESH_BASIN_S


def _plan_env(tmp_root):
    here = _fb_sources.ROOT

    def script_for(key):
        path = {"sst_anomaly": "sst_anomaly.py", "tropical_env": "tropical_env.py",
                "ocean_heat": "ocean_heat.py"}.get(key)
        return _fb_sources.source(path[:-3]) if path else None

    jobs = TA.plan([], script_for, python=sys.executable, include_fresh=True,
                   root=str(tmp_root))
    return [j for j in jobs if j.row in ENV_ROWS]


def test_the_rota_covers_every_environment_row_in_every_standing_basin(tmp_path):
    jobs = _plan_env(tmp_path)
    got = {(j.row, j.key.split(":")[1]) for j in jobs}
    want = {(row, basin) for row in ENV_ROWS for basin in ("AL", "EP", "WP")}
    assert got == want


def test_every_environment_job_credits_its_own_key(tmp_path):
    """The rota crosses a product off when it sees the command that builds it
    -- from this schedule, from a watch script or from Evan's own click. A key
    that does not round-trip is a chart that rebuilds forever."""
    for job in _plan_env(tmp_path):
        assert TA.key_for_command(job.argv) == job.key, job.argv


def test_a_job_writes_the_file_its_own_glob_will_look_for(tmp_path):
    """The freshness rule reads the output tree, so the name the command
    writes and the name the planner watches for have to be the same string."""
    import fnmatch
    for job in _plan_env(tmp_path):
        out = [a for a in job.argv if str(a).endswith(".png")]
        assert len(out) == 1, job.argv
        name = os.path.basename(out[0])
        # The scripts append a _YYYY_MM_DD_HHMMZ stamp before the extension.
        stamped = name.replace(".png", "_2026_09_18_0000Z.png")
        assert any(fnmatch.fnmatch(os.path.join("d", "20260918", stamped),
                                   os.path.join("*", "*", os.path.basename(g)))
                   for g in job.globs), (name, job.globs)


def test_the_gui_and_the_rota_agree_on_the_file_names():
    """Both sides hold the same stems on purpose; this is the assertion that
    makes that a contract rather than a coincidence."""
    import frostbyte_gui as G
    assert set(G._BASIN_SLUGS.values()) == set(FT.basin_choices())
    for label, (mode, stem) in G._SSTA_MODES.items():
        assert mode in sst_anomaly.MODES
        assert sst_anomaly.MODES[mode]["stem"] == stem
    for key in ("sst_anomaly", "tropical_env", "ocean_heat"):
        assert os.path.exists(G.SCRIPT_FILES[key])


def test_the_gui_labels_resolve_to_basins():
    import frostbyte_gui as G
    for label, slug in G._BASIN_SLUGS.items():
        assert FT.basin_slug(label) == slug


def test_the_environment_products_are_in_the_palette():
    """A product nobody can find is a product nobody has. Each new chart has
    a plain-English line and a search entry."""
    import frostbyte_gui as G
    for title in ("SST Anomaly", "Ocean Heat Potential", "Mid-Level Dry Air",
                  "Saharan Air Layer (Dust)", "Deep-Layer Steering"):
        assert title in G.PLAIN_ENGLISH
        assert title in G.PRODUCT_SYNONYMS


def test_the_anomaly_modes_each_have_their_own_stem():
    """Three charts, three files. Sharing a stem would have the rota judge one
    chart by another's mtime."""
    stems = [m["stem"] for m in sst_anomaly.MODES.values()]
    assert len(set(stems)) == len(stems)


# ======================================================================
# the same fields on the globe
# ======================================================================
def _stub_tile(layer):
    return {"layer": layer, "fld": [[0]], "fmeta": {"label": layer,
                                                    "lo": 0.0, "hi": 1.0}}


def test_the_globe_offers_the_new_ocean_layers(monkeypatch):
    """The charts and the globe read the same modules on purpose, so a chip
    that switches to a blank planet means the chart is broken too."""
    import fb_storm_globe as G

    lat = np.linspace(-60.0, 60.0, 40)
    lon = np.linspace(-179.0, 179.0, 80)
    # A field that actually crosses every level each layer contours, or the
    # fixture proves nothing: a synthetic ocean that never reaches 0.3 dust
    # or 100 kJ/cm2 ships no lines for a reason that is not the code's.
    band = np.outer(np.cos(np.deg2rad(lat)), np.ones(lon.size))
    field = band * 6.0 - 3.0                      # -3 .. +3
    heat = band * 150.0                           # 0 .. 150 kJ/cm2
    dust = band * 1.2                             # 0 .. 1.2 optical depth

    anom = xr.DataArray(field, coords={"lat": lat, "lon": lon},
                        dims=("lat", "lon"))
    monkeypatch.setattr(G, "_mesh", G._mesh)          # keep the real mesh
    monkeypatch.setattr("fb_oisst.anomaly",
                        lambda *a, **k: (anom, anom, "2026-09-16"))
    monkeypatch.setattr("ocean_heat.fetch",
                        lambda *a, **k: {"lon": lon, "lat": lat,
                                         "tchp": heat,
                                         "d26": heat * 0.8,
                                         "sst": band * 4.0 + 26.0,
                                         "analysis": "2026-09-18 03:00:00"})
    monkeypatch.setattr("fb_gfsbox.fetch",
                        lambda *a, **k: {"lon": lon, "lat": lat,
                                         "dust": dust,
                                         "cycle": datetime(2026, 9, 17, 18,
                                                           tzinfo=timezone.utc)})
    for builder, layer, chip in ((G.ssta_tile, "ssta", "SST anom"),
                                 (G.ocean_heat_tile, "ohc", "Ocean heat"),
                                 (G.dust_tile, "dust", "Dust")):
        t = builder()
        assert t is not None, layer
        assert t["layer"] == layer and t["layer_label"] == chip
        fm = t["fmeta"]
        assert fm["label"] and fm["hi"] > fm["lo"] and len(fm["ramp"]) > 8
        assert t["source"], f"{layer} does not say where it came from"
        assert t["iso"], f"{layer} shipped no contours"


def test_every_globe_layer_gets_its_own_rank(monkeypatch):
    """The rack reads in a declared order -- ocean first, then what the air is
    doing to it. Two layers sharing a rank is a menu that reorders itself
    between builds."""
    import fb_storm_globe as G
    monkeypatch.setattr(G, "sst_tile", lambda: _stub_tile("sst"))
    monkeypatch.setattr(G, "ssta_tile", lambda: _stub_tile("ssta"))
    monkeypatch.setattr(G, "ocean_heat_tile", lambda: _stub_tile("ohc"))
    monkeypatch.setattr(G, "dust_tile", lambda: _stub_tile("dust"))
    monkeypatch.setattr(G, "_gfs_fields", lambda **k: {"lat": [], "lon": []})
    monkeypatch.setattr(G, "_gfs_env_tile",
                        lambda key, label, g, **k: _stub_tile(key))
    tiles = G.env_tiles()
    ranks = [t["layer_rank"] for t in tiles]
    assert len(set(ranks)) == len(ranks), ranks
    order = [t["layer"] for t in sorted(tiles, key=lambda t: t["layer_rank"])]
    assert order[:4] == ["sst", "ssta", "ohc", "dust"]
    assert order[4:] == [sp[0] for sp in G.ENV_SPECS]


def test_a_broken_ocean_layer_does_not_take_the_globe_with_it(monkeypatch):
    """The heat potential reads a 3-D ocean model over OPeNDAP -- the single
    most breakable fetch on the page. It has to cost its own chip and nothing
    else."""
    import fb_storm_globe as G
    monkeypatch.setattr(G, "sst_tile", lambda: _stub_tile("sst"))
    monkeypatch.setattr(G, "ssta_tile", lambda: _stub_tile("ssta"))
    monkeypatch.setattr(G, "dust_tile", lambda: _stub_tile("dust"))

    def boom():
        raise OSError("tds.hycom.org said no")

    monkeypatch.setattr(G, "ocean_heat_tile", boom)
    monkeypatch.setattr(G, "_gfs_fields", lambda **k: None)
    layers = [t["layer"] for t in G.env_tiles()]
    assert layers == ["sst", "ssta", "dust"]
