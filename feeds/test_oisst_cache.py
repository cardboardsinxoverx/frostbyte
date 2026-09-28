"""The OISST slice cache (fb_oisst_cache).

fetch_oisst opened an OPeNDAP dataset on PSL's THREDDS server on EVERY call,
and OISST v2.1 is a daily analysis posted once a day. On the storm globe,
whose environment layers rebuild on a timer, that was 3.5 of the 3.8 seconds
the whole build took — against 0.2s for the GFS half, which is fifteen
megabytes and caches properly.

Nothing here touches the network: the store and the read are exercised
directly on a hand-built slice.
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
import json
import os
import time

import numpy as np
import pytest
import xarray as xr

import fb_oisst_cache as C
import fb_paths


EXT = [-100.0, -10.0, 0.0, 60.0]


@pytest.fixture
def slice_da():
    lat = np.linspace(0.0, 60.0, 7)
    lon = np.linspace(-100.0, -10.0, 9)
    val = np.arange(lat.size * lon.size, dtype="float32").reshape(
        lat.size, lon.size)
    val[0, 0] = np.nan                      # land shows up as NaN; keep one
    return xr.DataArray(val, coords={"lat": lat, "lon": lon},
                        dims=("lat", "lon"), name="sst")


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Never write into the real cache while testing."""
    monkeypatch.setattr(fb_paths, "CACHE_DIR", str(tmp_path))
    yield


def test_the_cache_lives_with_the_other_pulls():
    nc, side = C.paths("atl", EXT)
    assert nc.startswith(fb_paths.CACHE_DIR)
    assert nc.endswith(".nc") and side.endswith(".json")


def test_a_different_window_is_a_different_file():
    """The storm globe asks for very nearly the whole world; the basin
    products ask for their own box."""
    a, _ = C.paths("atl", [-175.0, 175.0, -75.0, 75.0])
    b, _ = C.paths("atl", EXT)
    assert a != b


def test_a_different_BASIN_is_a_different_file():
    """THE ONE THAT MATTERS. The three scripts slice OISST's 0..360 axis
    differently on purpose — Atlantic splices across Greenwich onto a
    negative axis, E. Pacific folds one run to -180..-75, W. Pacific stays
    in 0..360. Those are different arrays for the same window, and a key
    that ignored the basin would hand one of them another's convention:
    a map drawn across the wrong ocean, not an error anyone would see."""
    seen = {C.paths(v, EXT)[0] for v in ("atl", "epac", "wpac")}
    assert len(seen) == 3, seen


def test_a_stored_slice_comes_back_unchanged(slice_da):
    C.store("atl", EXT, slice_da, "2026-08-31")
    got = C.read("atl", EXT)
    assert got is not None
    da, when = got
    assert when == "2026-08-31"
    assert np.array_equal(da.lat.values, slice_da.lat.values)
    assert np.array_equal(da.lon.values, slice_da.lon.values)
    assert np.allclose(da.values, slice_da.values, equal_nan=True)


def test_one_basins_slice_is_not_served_to_another(slice_da):
    C.store("epac", EXT, slice_da, "2026-08-31")
    assert C.read("atl", EXT) is None
    assert C.read("wpac", EXT) is None
    assert C.read("epac", EXT) is not None


def test_nothing_cached_is_not_an_error():
    assert C.read("atl", EXT) is None


def test_a_stale_slice_is_refetched(slice_da):
    """Six hours is conservative for a daily product, but a cache that never
    expired would serve yesterday's ocean forever."""
    C.store("atl", EXT, slice_da, "2026-08-31")
    nc, _side = C.paths("atl", EXT)
    old = time.time() - C.TTL_S - 60
    os.utime(nc, (old, old))
    assert C.read("atl", EXT) is None


def _age(variant, seconds):
    nc, _side = C.paths(variant, EXT)
    old = time.time() - seconds
    os.utime(nc, (old, old))


def _psl_down(monkeypatch):
    import fb_oisst

    def _boom(*a, **k):
        raise OSError("[Errno -70] NetCDF: DAP server error")
    monkeypatch.setattr(fb_oisst.xr, "open_dataset", _boom)
    return fb_oisst


def test_a_slice_past_its_ttl_is_drawn_when_psl_is_down(slice_da, monkeypatch):
    """2026-09-28 10:51: PSL answered "DAP server error", the Atlantic slice
    was eight hours old, and all three anomaly charts died -- the 11:40 retry
    then drew them from that same cache. A daily analysis stamped with its
    own date is still that analysis."""
    fb_oisst = _psl_down(monkeypatch)
    C.store("atl_sst", EXT, slice_da, "2026-09-26")
    _age("atl_sst", 8 * 3600)
    da, when = fb_oisst.latest_analysis(EXT, "atl_sst")
    assert when == "2026-09-26" and da is not None
    # A dated slice the same way, but never another date's.
    C.store("atl_ltm_2026-09-26", EXT, slice_da, "2026-09-26")
    _age("atl_ltm_2026-09-26", 8 * 3600)
    assert fb_oisst.normals(EXT, "2026-09-26", "atl_ltm_2026-09-26") is not None
    assert fb_oisst.analysis_on(EXT, "2026-09-19", "atl_ltm_2026-09-26") \
        == (None, None)


def test_an_outage_past_three_days_is_still_a_failure(slice_da, monkeypatch):
    fb_oisst = _psl_down(monkeypatch)
    C.store("atl_sst", EXT, slice_da, "2026-09-20")
    _age("atl_sst", fb_oisst.STALE_OK_S + 60)
    assert fb_oisst.latest_analysis(EXT, "atl_sst") == (None, None)


def test_a_corrupt_cache_is_ignored_not_raised(slice_da):
    """It runs inside a render subprocess. A half-written file is a reason to
    refetch, not to lose the SST layer."""
    C.store("atl", EXT, slice_da, "2026-08-31")
    nc, _side = C.paths("atl", EXT)
    with open(nc, "wb") as fh:
        fh.write(b"not a netcdf")
    assert C.read("atl", EXT) is None


def test_a_missing_sidecar_is_ignored(slice_da):
    C.store("atl", EXT, slice_da, "2026-08-31")
    _nc, side = C.paths("atl", EXT)
    os.remove(side)
    assert C.read("atl", EXT) is None


def test_a_cache_that_cannot_be_written_is_survivable(slice_da, monkeypatch):
    """A fetch that already succeeded must not fail because the cache
    directory is read-only."""
    monkeypatch.setattr(C.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("ro")))
    C.store("atl", EXT, slice_da, "2026-08-31")      # must not raise
    assert C.read("atl", EXT) is None


def test_the_sidecar_carries_the_analysis_date(slice_da):
    """The date is what the caller captions the chart with."""
    C.store("atl", EXT, slice_da, "2026-08-31")
    _nc, side = C.paths("atl", EXT)
    with open(side, encoding="utf-8") as fh:
        assert json.load(fh)["analysis_date"] == "2026-08-31"


# --------------------------------------------------------------------------
# the three scripts that use it
# --------------------------------------------------------------------------
@pytest.mark.parametrize("mod,variant", [("atl_sst_currents", "atl"),
                                         ("epac_sst_currents", "epac"),
                                         ("wpac_sst_currents", "wpac")])
def test_every_basin_script_is_wired_up(mod, variant, slice_da, monkeypatch):
    """All three carry their own fetch_oisst — the Atlantic one was cached
    first and the other two still paid the fetch."""
    import importlib
    m = importlib.import_module(mod)
    assert m._OISST_VARIANT == variant
    C.store(variant, EXT, slice_da, "2026-08-31")

    def _boom(*a, **k):
        raise AssertionError(f"{mod} went to the network on a cache hit")
    monkeypatch.setattr(m.xr, "open_dataset", _boom)
    da, when = m.fetch_oisst(EXT)
    assert when == "2026-08-31"
    assert np.allclose(da.values, slice_da.values, equal_nan=True)


@pytest.mark.parametrize("mod", ["atl_sst_currents", "epac_sst_currents",
                                 "wpac_sst_currents"])
def test_a_broken_helper_costs_the_cache_and_nothing_else(mod, monkeypatch):
    """These are render subprocesses; a missing fb_oisst_cache must degrade
    to the old behaviour, not take the chart down."""
    import builtins
    import importlib
    m = importlib.import_module(mod)
    real = builtins.__import__

    def _no_cache(name, *a, **k):
        if name == "fb_oisst_cache":
            raise ImportError("gone")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", _no_cache)
    assert m._oisst_cache_read(EXT) is None
    m._oisst_cache_store(EXT, None, "2026-08-31")     # must not raise
