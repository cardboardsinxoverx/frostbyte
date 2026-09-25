"""fb_tc_vortex: a storm's own circulation out of a shear map."""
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
import math
import os
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import fb_tc_vortex as V


def _storm(lon, lat, clat, clon, env=(6.0, 0.0), vmax=40.0, rmw_km=60.0):
    """A synthetic hurricane in uniform shear: a cyclone at 850 and an
    anticyclone at 200 (Rankine), so the raw 200-850 difference is a big
    ring of rotating 'shear' around (clat, clon) on top of `env` (m/s)."""
    LON, LAT = np.meshgrid(lon, lat)
    dlon = ((LON - clon + 180.0) % 360.0) - 180.0
    x = dlon * V.KM_PER_DEG * math.cos(math.radians(clat))
    y = (LAT - clat) * V.KM_PER_DEG
    r = np.hypot(x, y) + 1e-6
    vt = np.where(r < rmw_km, vmax * r / rmw_km, vmax * (rmw_km / r) ** 0.6)
    ut, vtan = -vt * y / r, vt * x / r          # counter-clockwise (NH cyclone)
    u850, v850 = ut, vtan
    u200, v200 = -0.6 * ut + env[0], -0.6 * vtan + env[1]
    return u200 - u850, v200 - v850, u850, v850


def _at(lon, lat, f, la, lo):
    j = int(np.argmin(np.abs(((lon - lo + 180) % 360) - 180)))
    i = int(np.argmin(np.abs(lat - la)))
    return f[i, j]


def test_the_environment_comes_back_where_the_storm_was():
    lon = np.arange(-130.0, -80.0, 0.25)
    lat = np.arange(0.0, 35.0, 0.25)
    du, dv, u8, v8 = _storm(lon, lat, 16.7, -104.1, env=(6.0, 0.0))
    raw = math.hypot(_at(lon, lat, du, 17.5, -104.1), _at(lon, lat, dv, 17.5, -104.1))
    assert raw > 30, "the synthetic storm should read as strong 'shear' raw"
    du2, dv2, found = V.remove(lon, lat, du, dv, [(16.7, -104.1)], u8, v8)
    assert len(found) == 1
    la, lo, mag, hdg = found[0]
    # the ring mean is the environment, not the vortex (it cancels)
    assert mag == pytest.approx(6.0, abs=1.2)
    assert hdg == pytest.approx(90.0, abs=12.0)          # pointing east
    for (a, o) in ((16.7, -104.1), (19.0, -104.1), (16.7, -101.0)):
        assert math.hypot(_at(lon, lat, du2, a, o), _at(lon, lat, dv2, a, o)) \
            == pytest.approx(mag, abs=0.5)
    # beyond R_OUT the field is untouched
    far = (16.7, -95.0)
    assert _at(lon, lat, du2, *far) == _at(lon, lat, du, *far)


def test_the_model_vortex_is_found_off_the_official_fix():
    lon = np.arange(-130.0, -80.0, 0.25)
    lat = np.arange(0.0, 35.0, 0.25)
    du, dv, u8, v8 = _storm(lon, lat, 17.0, -105.0)
    # official fix 1.2 deg east of where the model has it
    _du, _dv, found = V.remove(lon, lat, du, dv, [(17.0, -103.8)], u8, v8)
    la, lo, _m, _h = found[0]
    assert abs(la - 17.0) <= 0.5 and abs(lo + 105.0) <= 0.5


def test_it_works_across_the_date_line_and_in_the_south():
    lon = np.concatenate([np.arange(160.0, 180.0, 0.25),
                          np.arange(-180.0, -160.0, 0.25)])
    lat = np.arange(-35.0, 0.0, 0.25)[::-1]               # north-to-south rows
    # a southern cyclone turns clockwise: negative vmax
    du, dv, u8, v8 = _storm(lon, lat, -15.0, 179.5, env=(0.0, 5.0), vmax=-40.0)
    _du, _dv, found = V.remove(lon, lat, du, dv, [(-15.0, 179.5)], u8, v8)
    assert found, "a storm on the date line was skipped"
    la, lo, mag, hdg = found[0]
    assert mag == pytest.approx(5.0, abs=1.2)
    assert hdg == pytest.approx(0.0, abs=12.0) or hdg == pytest.approx(360.0, abs=12.0)


def test_no_storms_is_the_raw_field():
    du = np.random.default_rng(1).normal(size=(10, 12))
    dv = np.random.default_rng(2).normal(size=(10, 12))
    a, b, found = V.remove(np.arange(12.0), np.arange(10.0), du, dv, [])
    assert found == [] and np.array_equal(a, du) and np.array_equal(b, dv)


def test_centers_follow_the_official_track_to_the_valid_time(tmp_path, monkeypatch):
    path = tmp_path / "tc_vortex_tracks.json"
    monkeypatch.setattr(V, "_tracks_path", lambda: str(path))
    init = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
    path.write_text(json.dumps({"made": __import__("time").time(), "tracks": [
        {"id": "EP172026", "init": init.isoformat(), "tau": [0, 12, 24],
         "lat": [16.0, 17.0, 18.0], "lon": [-104.0, -106.0, -108.0]},
        {"id": "WP252026", "init": init.isoformat(), "tau": [0, 12],
         "lat": [19.0, 20.0], "lon": [179.0, -179.0]}]}))
    got = V.storm_centers(init + timedelta(hours=6))
    assert (round(got[0][0], 2), round(got[0][1], 2)) == (16.5, -105.0)
    # across the date line the interpolation goes the short way
    assert round(got[1][1], 2) == 180.0 or round(got[1][1], 2) == -180.0
    assert got[0][2] == pytest.approx(250 + 6 * V.SEARCH_KM_PER_H)
    # past the last forecast point: no position we can stand behind
    assert V.storm_centers(init + timedelta(hours=30)) == []
