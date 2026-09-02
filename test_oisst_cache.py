"""The OISST slice cache.

fetch_oisst opened an OPeNDAP dataset over the network on EVERY call, and
the answer changes once a day. The storm globe rebuilds its environment
layers on a timer and this was 3.5 of the 3.8 seconds that took — the GFS
half, fifteen megabytes of it, costs 0.2s off its own cache by comparison.

Nothing here touches the network: the store and the read are exercised
directly on a hand-built slice.
"""
import json
import os
import time

import numpy as np
import pytest
import xarray as xr

import atl_sst_currents as A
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
    nc, side = A._oisst_cache_paths(EXT)
    assert nc.startswith(fb_paths.CACHE_DIR)
    assert nc.endswith(".nc") and side.endswith(".json")


def test_a_different_window_is_a_different_file():
    """The storm globe asks for very nearly the whole world and the basin
    products ask for their own box. One key for both would serve the
    Atlantic a global grid, or worse, the other way round."""
    a, _ = A._oisst_cache_paths([-175.0, 175.0, -75.0, 75.0])
    b, _ = A._oisst_cache_paths(EXT)
    assert a != b


def test_a_stored_slice_comes_back_unchanged(slice_da):
    A._oisst_store(EXT, slice_da, "2026-08-31")
    got = A._oisst_cached(EXT)
    assert got is not None
    da, when = got
    assert when == "2026-08-31"
    assert np.array_equal(da.lat.values, slice_da.lat.values)
    assert np.array_equal(da.lon.values, slice_da.lon.values)
    assert np.allclose(da.values, slice_da.values, equal_nan=True)


def test_nothing_cached_is_not_an_error():
    assert A._oisst_cached(EXT) is None


def test_a_stale_slice_is_refetched(slice_da):
    """OISST is a daily analysis; six hours is conservative, but a cache
    that never expired would serve yesterday's ocean forever."""
    A._oisst_store(EXT, slice_da, "2026-08-31")
    nc, _side = A._oisst_cache_paths(EXT)
    old = time.time() - A._OISST_TTL_S - 60
    os.utime(nc, (old, old))
    assert A._oisst_cached(EXT) is None


def test_a_corrupt_cache_is_ignored_not_raised(slice_da):
    """It runs inside the globe's build subprocess. A half-written file is
    a reason to refetch, not to lose the SST layer."""
    A._oisst_store(EXT, slice_da, "2026-08-31")
    nc, _side = A._oisst_cache_paths(EXT)
    with open(nc, "wb") as fh:
        fh.write(b"not a netcdf")
    assert A._oisst_cached(EXT) is None


def test_a_missing_sidecar_is_ignored(slice_da):
    A._oisst_store(EXT, slice_da, "2026-08-31")
    _nc, side = A._oisst_cache_paths(EXT)
    os.remove(side)
    assert A._oisst_cached(EXT) is None


def test_a_cache_that_cannot_be_written_is_survivable(slice_da, monkeypatch):
    """Best effort: a fetch that already succeeded must not fail because the
    cache directory is read-only."""
    monkeypatch.setattr(A.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("ro")))
    A._oisst_store(EXT, slice_da, "2026-08-31")      # must not raise
    assert A._oisst_cached(EXT) is None


def test_the_sidecar_carries_the_analysis_date(slice_da):
    """The date is what the caller labels the chart with; losing it would
    caption today's map with nothing."""
    A._oisst_store(EXT, slice_da, "2026-08-31")
    _nc, side = A._oisst_cache_paths(EXT)
    with open(side, encoding="utf-8") as fh:
        assert json.load(fh)["analysis_date"] == "2026-08-31"


def test_a_hit_short_circuits_the_network(slice_da, monkeypatch):
    """The point of the whole thing: on a hit, xr.open_dataset is never
    called and PSL is never asked."""
    A._oisst_store(EXT, slice_da, "2026-08-31")
    def _boom(*a, **k):
        raise AssertionError("went to the network on a cache hit")
    monkeypatch.setattr(A.xr, "open_dataset", _boom)
    da, when = A.fetch_oisst(EXT)
    assert when == "2026-08-31"
    assert np.allclose(da.values, slice_da.values, equal_nan=True)
