"""The world surface blend is not triangulated whole.

On a 360-degree frame the CONUS models cover a few percent of the cells and
the GFS fringe is a regular 0.25 deg grid landing on a 0.25 deg display
grid. Triangulating a million regular points to interpolate them onto
themselves was ~100 s of a four-minute globe build (2026-10-01, "this page
can take forever to load"). The cloud path now runs on the CONUS-model box
alone and every cell outside takes the fringe grid bilinearly; the answer
has to be the same field, a hundred times cheaper.
No network: synthetic clouds, the 3 km rung off, the blend cache off.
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
from datetime import datetime, timezone

import numpy as np
import pytest

import fb_fcst_cache
import weather_maps as wm

WORLD = [-180.0, 180.0, -89.5, 89.5]


def _rap():
    lat, lon = np.meshgrid(np.arange(25.0, 50.01, 0.5),
                           np.arange(-125.0, -66.0, 0.5), indexing="ij")
    return {"lat": lat, "lon": lon,
            "temp": 60.0 + 25.0 * np.cos(np.radians(lat)) + 5.0 * np.sin(np.radians(lon)) + 2.0,
            "dewpoint": 45.0 + 25.0 * np.cos(np.radians(lat)) + 5.0 * np.sin(np.radians(lon)),
            "u": 5.0 * np.cos(np.radians(lat)), "v": np.full_like(lat, 2.0),
            "pressure": 1013.0 + 10.0 * np.cos(2.0 * np.radians(lat))}


def _gfs(step=2.0):
    """A regular global mesh in 0..360 longitude, the way UCAR serves it."""
    lat1 = np.arange(90.0, -90.01, -step)              # north first, as posted
    lon1 = np.arange(0.0, 360.0, step)
    lon, lat = np.meshgrid(lon1, lat1)
    lonw = np.where(lon > 180.0, lon - 360.0, lon)
    return {"lat": lat, "lon": lon,
            "temp": 60.0 + 25.0 * np.cos(np.radians(lat)) + 5.0 * np.sin(np.radians(lonw)),
            "dewpoint": 45.0 + 25.0 * np.cos(np.radians(lat)) + 5.0 * np.sin(np.radians(lonw)),
            "u": 5.0 * np.cos(np.radians(lat)), "v": np.full_like(lat, 2.0),
            "pressure": 1013.0 + 10.0 * np.cos(2.0 * np.radians(lat))}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(fb_fcst_cache, "DISABLED", True)
    monkeypatch.setattr(wm, "EXTENT", list(WORLD))
    monkeypatch.setattr(wm, "ANALYSIS_DT", datetime(2026, 10, 1, 18, tzinfo=timezone.utc))
    monkeypatch.setattr(wm, "_RRFS_BLEND", False)
    import scipy.spatial
    sizes = []
    real = scipy.spatial.Delaunay

    def wrap(pts, *a, **k):
        sizes.append(len(pts))
        return real(pts, *a, **k)
    monkeypatch.setattr(scipy.spatial, "Delaunay", wrap)
    return sizes


def test_the_split_world_blend_is_the_whole_one_at_a_fraction_of_the_cloud(world, monkeypatch):
    # 0.4 deg: close enough that the whole-cloud path's 0.3 deg reach covers
    # every cell (as the real 0.25 deg GFS does), coarse enough to triangulate
    # in a test.
    rap, gfs = _rap(), _gfs(step=0.4)
    split = wm.blend_surface_models(rap, None, None, WORLD, gfs_data=gfs, hires=False)
    n_split = max(world) if world else 0
    world.clear()
    monkeypatch.setattr(wm, "SFC_WORLD_SPLIT", False)
    whole = wm.blend_surface_models(rap, None, None, WORLD, gfs_data=gfs, hires=False)
    n_whole = max(world)
    assert split[0] is not None and whole[0] is not None
    assert n_split < 0.3 * n_whole, (n_split, n_whole)
    names = ("temp", "dewpoint", "u", "v", "pressure")
    tol = {"temp": 1.5, "dewpoint": 1.5, "u": 1.0, "v": 1.0, "pressure": 1.0}
    for name, a, b in zip(names, split[2:], whole[2:]):
        a, b = np.asarray(a, dtype="float64"), np.asarray(b, dtype="float64")
        assert a.shape == b.shape
        both = np.isfinite(a) & np.isfinite(b)
        assert both.mean() > 0.97, f"{name}: the two answers disagree on where there is data"
        d = np.abs(a[both] - b[both])
        assert float(np.nanmedian(d)) < 0.2, (name, float(np.nanmedian(d)))
        assert float(np.percentile(d, 99.5)) < tol[name], (name, float(np.percentile(d, 99.5)))
    # the fringe really is there: a cell in the Indian Ocean has a temperature
    gy, gx, t = split[0], split[1], np.asarray(split[2])
    j = int(np.argmin(np.abs(gy[:, 0] + 10.0)))
    i = int(np.argmin(np.abs(gx[0, :] - 75.0)))
    assert np.isfinite(t[j, i])


def test_a_world_frame_with_no_conus_models_is_the_fringe_alone(world):
    out = wm.blend_surface_models(None, None, None, WORLD, gfs_data=_gfs(), hires=False)
    assert out[0] is not None
    assert world == [], "a frame with no cloud still built a triangulation"
    t = np.asarray(out[2])
    assert np.isfinite(t).mean() > 0.99
    assert abs(float(np.nanmean(t)) - float(np.nanmean(_gfs()["temp"]))) < 3.0


def test_a_conus_frame_is_triangulated_whole():
    ext = [-125.0, -66.0, 24.0, 50.0]
    grid_lon = np.arange(ext[0] - 0.5, ext[1] + 0.5, 0.1)
    grid_lat = np.arange(ext[2] - 0.5, ext[3] + 0.5, 0.1)
    assert wm._sfc_world_split(_gfs(), [-120.0, -70.0, 25.0, 49.0],
                               grid_lon, grid_lat) is None
    # ...and so is a world frame whose fringe is not a regular mesh
    g = _gfs()
    g["lon"] = g["lon"] + 0.01 * g["lat"]
    world_lon = np.arange(-180.5, 180.5, 0.25)
    world_lat = np.arange(-90.0, 90.0, 0.25)
    assert wm._sfc_world_split(g, [-120.0, -70.0, 25.0, 49.0], world_lon, world_lat) is None
    assert wm._sfc_world_split(_gfs(), [-120.0, -70.0, 25.0, 49.0], world_lon, world_lat) is not None
