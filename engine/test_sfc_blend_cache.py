"""The CONUS surface blend is ~7 s of CPU; every surface-family chart
used to redo it with identical inputs. The grids are kept on disk for
the hour, same tree as the analysis NCSS replies.

No network: RAP/RTMA clouds are synthetic, the 3 km rung is off, and
the cache root is a scratch folder.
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
from datetime import datetime, timezone

import numpy as np
import pytest

import fb_fcst_cache
import fb_ncss_cache as nc


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(fb_fcst_cache, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", False)
    monkeypatch.setattr(nc, "FORCE_IN_TESTS", True)
    monkeypatch.delenv("FB_SFC_BLEND_CACHE", raising=False)
    return tmp_path


def _cloud(n_lat, n_lon, value):
    lat, lon = np.meshgrid(np.linspace(24.0, 39.0, n_lat),
                           np.linspace(-98.0, -76.0, n_lon), indexing="ij")
    return {"lat": lat, "lon": lon,
            "temp": value + lat - 30.0 + 0.1 * (lon + 90.0),
            "dewpoint": value - 10.0 + 0.2 * (lat - 30.0),
            "u": np.full_like(lat, 5.0), "v": np.full_like(lat, -3.0),
            "pressure": np.full_like(lat, 1015.0)}


def test_a_second_surface_chart_does_not_reblend(scratch, monkeypatch):
    import scipy.spatial
    import weather_maps as wm

    ext = [-97.25, -76.5, 24.25, 38.5]
    monkeypatch.setattr(wm, "EXTENT", list(ext))
    monkeypatch.setattr(wm, "ANALYSIS_DT",
                        datetime(2026, 9, 20, 13, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", False)

    calls = {"n": 0}
    real = scipy.spatial.Delaunay

    def wrap(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(scipy.spatial, "Delaunay", wrap)
    rap = _cloud(20, 30, 70.0)
    rtma = _cloud(31, 41, 72.0)
    a = wm.blend_surface_models(rap, None, rtma, ext, hires=False)
    assert a[0] is not None
    assert calls["n"] >= 1
    first = calls["n"]
    b = wm.blend_surface_models(rap, None, rtma, ext, hires=False)
    assert calls["n"] == first, "the second chart rebuilt the triangulation"
    for x, y in zip(a, b):
        np.testing.assert_array_equal(np.asarray(x), np.asarray(y))
    assert wm._SFC_BLEND_TAG


def test_a_different_box_is_its_own_blend(scratch, monkeypatch):
    import weather_maps as wm

    monkeypatch.setattr(wm, "ANALYSIS_DT",
                        datetime(2026, 9, 20, 13, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", False)
    rap = _cloud(20, 30, 70.0)
    rtma = _cloud(31, 41, 72.0)
    se = [-97.25, -76.5, 24.25, 38.5]
    nw = [-129.00, -100.75, 36.75, 52.00]
    monkeypatch.setattr(wm, "EXTENT", list(se))
    a = wm.blend_surface_models(rap, None, rtma, se, hires=False)
    monkeypatch.setattr(wm, "EXTENT", list(nw))
    b = wm.blend_surface_models(rap, None, rtma, nw, hires=False)
    assert a[0].shape != b[0].shape


def test_switched_off_is_the_old_path(scratch, monkeypatch):
    import scipy.spatial
    import weather_maps as wm

    monkeypatch.setenv("FB_SFC_BLEND_CACHE", "0")
    ext = [-97.25, -76.5, 24.25, 38.5]
    monkeypatch.setattr(wm, "EXTENT", list(ext))
    monkeypatch.setattr(wm, "ANALYSIS_DT",
                        datetime(2026, 9, 20, 13, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", False)
    calls = {"n": 0}
    real = scipy.spatial.Delaunay

    def wrap(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(scipy.spatial, "Delaunay", wrap)
    rap = _cloud(20, 30, 70.0)
    rtma = _cloud(31, 41, 72.0)
    wm.blend_surface_models(rap, None, rtma, ext, hires=False)
    n1 = calls["n"]
    wm.blend_surface_models(rap, None, rtma, ext, hires=False)
    assert calls["n"] == 2 * n1


def test_a_kept_blend_still_signs_the_header(scratch, monkeypatch):
    """The blend fetches its own 3 km rung, and that fetch is what puts
    'RRFS RUN 12Z' on the chart's source line. The first version of this
    cache skipped the fetch on a hit and the header of a chart STILL DRAWN
    from the RRFS stopped saying so (caught live, 2026-09-20)."""
    import fb_banner
    import weather_maps as wm

    ext = [-97.25, -76.5, 24.25, 38.5]
    monkeypatch.setattr(wm, "EXTENT", list(ext))
    monkeypatch.setattr(wm, "ANALYSIS_DT",
                        datetime(2026, 9, 20, 13, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", True)
    fetched = []

    def rrfs(extent):
        fetched.append(1)
        fb_banner.note_source("RRFS RUN 12Z")
        return _cloud(40, 50, 71.0)

    monkeypatch.setattr(wm, "fetch_rrfs_conus_sfc", rrfs)
    rap = _cloud(20, 30, 70.0)
    rtma = _cloud(31, 41, 72.0)

    monkeypatch.setattr(fb_banner, "_SOURCES", ["RAP RUN 13Z"])
    monkeypatch.setattr(fb_banner, "_SOURCE_USES", {"RAP RUN 13Z": 1})
    a = wm.blend_surface_models(rap, None, rtma, ext)
    assert fetched == [1]
    assert fb_banner._SOURCES == ["RAP RUN 13Z", "RRFS RUN 12Z"]

    # the next chart's process: a clean header, and a kept blend
    monkeypatch.setattr(fb_banner, "_SOURCES", ["RAP RUN 13Z"])
    monkeypatch.setattr(fb_banner, "_SOURCE_USES", {"RAP RUN 13Z": 1})
    b = wm.blend_surface_models(rap, None, rtma, ext)
    assert fetched == [1], "the kept blend fetched the RRFS again"
    assert fb_banner._SOURCES == ["RAP RUN 13Z", "RRFS RUN 12Z"]
    for x, y in zip(a, b):
        np.testing.assert_array_equal(np.asarray(x), np.asarray(y))


def test_an_entry_without_its_sources_is_blended_again(scratch, monkeypatch):
    """An entry written before the labels were kept cannot sign a header, so
    it is never served: the chart is recomputed rather than shown unsigned."""
    import weather_maps as wm

    ext = [-97.25, -76.5, 24.25, 38.5]
    monkeypatch.setattr(wm, "EXTENT", list(ext))
    monkeypatch.setattr(wm, "ANALYSIS_DT",
                        datetime(2026, 9, 20, 13, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", False)
    rap = _cloud(20, 30, 70.0)
    rtma = _cloud(31, 41, 72.0)
    a = wm.blend_surface_models(rap, None, rtma, ext, hires=False)
    _nc, k = wm._sfc_blend_key(rap, None, rtma, ext, None, False)
    old = {n: np.asarray(v) for n, v in zip(wm._SFC_BLEND_FIELDS[:-2], a)}
    old["tag"] = np.asarray("RAP · RTMA")            # ...and no 'sources'
    fb_fcst_cache.store(k, nc.arrays_pack(old), min_bytes=64)
    assert wm._sfc_blend_load(rap, None, rtma, ext, None, False) is None
