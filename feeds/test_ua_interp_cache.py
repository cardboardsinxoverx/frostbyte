"""The upper-air interpolation, kept for the hour.

After the downloads and the base map were kept, a Delaunay triangulation of
the RAP's ~150,000 points (and again of the RRFS tier's) was 2.4 s of a 6.2 s
500 mb chart, redone by every chart of the level: seven charts share 500 mb,
eleven share 850. wm._interp_upper_to_grid is pure, so its result is kept by
a hash of exactly what it reads.

No network; the cache root is a scratch folder (off under pytest otherwise).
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

import fb_fcst_cache
import fb_ncss_cache as nc
import weather_maps as wm


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    monkeypatch.setattr(wm, "FORECAST_HOUR", 0)
    monkeypatch.delenv("FB_UA_INTERP_CACHE", raising=False)
    return tmp_path


def _model(seed=0):
    lat, lon = np.meshgrid(np.linspace(22.0, 41.0, 40),
                           np.linspace(-100.0, -74.0, 55), indexing="ij")
    rng = np.random.default_rng(seed)
    wob = rng.normal(0.0, 0.5, lat.shape)
    return {"lat": lat, "lon": lon,
            "hgt": 5700.0 - 8.0 * (lat - 30.0) + wob,
            "temp": 258.0 - 0.6 * (lat - 30.0) + 0.1 * wob,
            "u": 20.0 + 0.5 * (lat - 30.0), "v": -3.0 + 0.2 * (lon + 90.0),
            "rh": 40.0 + wob}


def _mesh():
    return np.meshgrid(np.arange(-97.0, -77.0, 0.25),
                       np.arange(25.0, 38.0, 0.25))


@pytest.fixture
def work(monkeypatch):
    """Counts the real gridder's runs."""
    calls = []
    real = wm._interp_upper_to_grid_work

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(wm, "_interp_upper_to_grid_work", counted)
    return calls


def test_the_next_chart_of_the_level_does_not_triangulate_again(scratch, work):
    gx, gy = _mesh()
    a = wm._interp_upper_to_grid(_model(), gx, gy)
    assert a is not None and len(work) == 1
    # a fresh dict of equal arrays, as the next chart's process would hold
    b = wm._interp_upper_to_grid(_model(), gx, gy)
    assert len(work) == 1, "the second chart ran the gridder again"
    assert len(b) == 6
    for x, y in zip(a, b):
        assert type(x) is type(y) and x.dtype == y.dtype
        np.testing.assert_array_equal(x, y)
    assert b[5].dtype == bool                   # coverage is still a mask


def test_the_key_is_what_the_gridder_reads(scratch, work):
    """One number different anywhere it reads is a different answer."""
    gx, gy = _mesh()
    wm._interp_upper_to_grid(_model(), gx, gy)
    for name in ("hgt", "temp", "u", "v", "rh", "lat", "lon"):
        m = _model()
        m[name] = m[name].copy()
        m[name][7, 9] += 0.01
        before = len(work)
        wm._interp_upper_to_grid(m, gx, gy)
        assert len(work) == before + 1, f"a changed {name} was served the old grid"
    before = len(work)
    wm._interp_upper_to_grid(_model(), gx + 0.25, gy)        # another mesh
    assert len(work) == before + 1
    m = _model()
    m["rh"] = None                                           # the omega call
    wm._interp_upper_to_grid(m, gx, gy)
    assert len(work) == before + 2
    # ...while the same VALUES in another dtype are the same answer: a level
    # comes off netCDF as float32 and out of the RRFS npz as float64.
    m32 = {k: v.astype("float32") for k, v in _model().items()}
    wm._interp_upper_to_grid(m32, gx, gy)                    # its own values
    before = len(work)
    same_values = {k: v.astype("float64") for k, v in m32.items()}
    wm._interp_upper_to_grid(same_values, gx, gy)
    assert len(work) == before, "a dtype alone made a new key"


def test_a_forecast_frame_is_not_kept(scratch, work, monkeypatch):
    """It is rendered once; its entry would be written and never read."""
    monkeypatch.setattr(wm, "FORECAST_HOUR", 12)
    gx, gy = _mesh()
    wm._interp_upper_to_grid(_model(), gx, gy)
    wm._interp_upper_to_grid(_model(), gx, gy)
    assert len(work) == 2
    assert not any(fs for _r, _d, fs in __import__("os").walk(scratch))


def test_a_planet_sized_mesh_is_not_kept(scratch, work, monkeypatch):
    monkeypatch.setattr(wm, "_UA_INTERP_MAX_CELLS", 100)
    gx, gy = _mesh()
    wm._interp_upper_to_grid(_model(), gx, gy)
    wm._interp_upper_to_grid(_model(), gx, gy)
    assert len(work) == 2


def test_switched_off_is_the_old_path(scratch, work, monkeypatch):
    monkeypatch.setenv("FB_UA_INTERP_CACHE", "0")
    gx, gy = _mesh()
    wm._interp_upper_to_grid(_model(), gx, gy)
    wm._interp_upper_to_grid(_model(), gx, gy)
    assert len(work) == 2


def test_a_failed_interpolation_is_never_kept(scratch, monkeypatch):
    calls = []

    def fails(*a, **k):
        calls.append(1)
        return None

    monkeypatch.setattr(wm, "_interp_upper_to_grid_work", fails)
    gx, gy = _mesh()
    assert wm._interp_upper_to_grid(_model(), gx, gy) is None
    assert wm._interp_upper_to_grid(_model(), gx, gy) is None
    assert len(calls) == 2, "a failure was remembered"


def test_a_damaged_entry_is_worked_again(scratch, work):
    gx, gy = _mesh()
    a = wm._interp_upper_to_grid(_model(), gx, gy)
    _nc, k = wm._ua_interp_key(_model(), gx, gy)
    fb_fcst_cache.store(k, nc.arrays_pack({"hgt": np.zeros((2, 2))}),
                        min_bytes=64)
    b = wm._interp_upper_to_grid(_model(), gx, gy)
    assert len(work) == 2
    for x, y in zip(a, b):
        np.testing.assert_array_equal(x, y)


def test_off_under_pytest_unless_a_test_opts_in(monkeypatch):
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", False)
    gx, gy = _mesh()
    assert wm._ua_interp_key(_model(), gx, gy) == (None, None)
