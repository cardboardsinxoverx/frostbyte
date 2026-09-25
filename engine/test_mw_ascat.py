"""ASCAT winds for FrostByte Microwave (mw_ascat.py), offline.

Both routes: the EUMETSAT Data Store's OSI SAF 12.5 km NetCDF (with the
key) and NOAA CoastWatch's keyless 4-hour HDF4 grids. The files are
synthetic, written in each source's own layout (checked against the live
files 2026-09-24): the OSI one with netCDF4, the CoastWatch one with pyhdf.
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
import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import mw_ascat as A
import mw_raw as M

UTC = timezone.utc
T0 = datetime(2026, 9, 24, 3, 52, tzinfo=UTC)


def _field(lat0=16.0, lon0=-102.5, n=60, step=0.12):
    """A cyclonic vortex on a small grid: 60 kt at 60 km, blowing
    counterclockwise (Northern Hemisphere)."""
    ys = lat0 + (np.arange(n) - n / 2) * step
    xs = lon0 + (np.arange(n) - n / 2) * step
    LON, LAT = np.meshgrid(xs, ys)
    dx = (LON - lon0) * 111.0 * math.cos(math.radians(lat0))
    dy = (LAT - lat0) * 111.0
    r = np.hypot(dx, dy) + 1e-6
    spd = 30.9 * (r / 60.0) * np.exp(1 - r / 60.0)          # m/s, 60 kt peak
    u = -spd * dy / r                                        # counterclockwise
    v = spd * dx / r
    return LAT, LON, spd, u, v


def _osi_file(path):
    import netCDF4
    LAT, LON, spd, u, v = _field()
    d_to = (np.degrees(np.arctan2(u, v)) + 360) % 360
    n = netCDF4.Dataset(path, "w")
    n.createDimension("row", LAT.shape[0])
    n.createDimension("cell", LAT.shape[1])

    def var(name, data, scale, dtype):
        x = n.createVariable(name, dtype, ("row", "cell"), fill_value=-32767)
        x.scale_factor = scale
        x.add_offset = 0.0
        x[:] = data
    var("lat", LAT, 1e-5, "i4")
    var("lon", LON % 360.0, 1e-5, "i4")
    var("wind_speed", spd, 0.01, "i2")
    var("wind_dir", d_to, 0.1, "i2")
    flag = np.zeros(LAT.shape, np.int32)
    flag[0, 0] = A.F_LAND                                    # one land cell
    flag[5, 5] = A.F_QC_FAIL & 0x20000                       # one KNMI-QC fail
    q = n.createVariable("wvc_quality_flag", "i4", ("row", "cell"))
    q[:] = flag
    secs = (T0 - datetime(1990, 1, 1, tzinfo=UTC)).total_seconds()
    tv = n.createVariable("time", "i4", ("row", "cell"))
    tv[:] = np.full(LAT.shape, int(secs))
    n.close()


def _cw_file(path, t=T0):
    """A CoastWatch 4-hour grid, laid out as the real one (pyhdf SD,
    int16 x0.01 winds, int32 day/second stamps, its own quality bits)."""
    from pyhdf.SD import SD, SDC
    LAT, LON, spd, u, v = _field()
    f = SD(path, SDC.WRITE | SDC.CREATE)

    def put(name, data, typ):
        s = f.create(name, typ, data.shape)
        s[:] = data
        s.endaccess()
    put("latitude", LAT.astype(np.float32), SDC.FLOAT32)
    put("longitude", LON.astype(np.float32), SDC.FLOAT32)
    put("windspeed", np.round(spd * 100).astype(np.int16), SDC.INT16)
    put("u_wind", np.round(u * 100).astype(np.int16), SDC.INT16)
    put("v_wind", np.round(v * 100).astype(np.int16), SDC.INT16)
    q = np.zeros(LAT.shape, np.int16)
    q[0, 0] = A.CW_LAND
    q[5, 5] = A.CW_KNMI_QC
    put("quality", q, SDC.INT16)
    day = (t - datetime(1970, 1, 1, tzinfo=UTC)).days
    put("cwdate", np.full(LAT.shape, day, np.uint16), SDC.UINT16)
    sec = t.hour * 3600 + t.minute * 60
    put("cwtime", np.full(LAT.shape, sec, np.int32), SDC.INT32)
    f.end()


def _cyclonic(w, lat0=16.0, lon0=-102.5):
    u, v = A.uv_knots(w["speed"], w["dir"])
    dx = (w["lon"] - lon0) * math.cos(math.radians(lat0))
    dy = w["lat"] - lat0
    tang = (-dy * u + dx * v)
    return (tang > 0).mean()


def test_the_osi_file_reads_as_cyclonic_winds(tmp_path):
    p = str(tmp_path / "osi.nc")
    _osi_file(p)
    w = A.read_box(p, 16.0, -102.5, 5.0)
    assert len(w["lat"]) == 60 * 60 - 1, "the land cell is out"
    assert w["bad"].sum() == 1
    assert 58 < float(w["speed"].max()) * 1.943844 < 62
    assert _cyclonic(w) > 0.95


def test_the_coastwatch_file_reads_the_same_winds(tmp_path):
    p = str(tmp_path / "AS202626700Bds_WW.hdf")
    _cw_file(p)
    w = A._cw_read(p, 16.0, -102.5, 5.0, T0)
    assert len(w["lat"]) == 60 * 60 - 1
    assert w["bad"].sum() == 1
    assert 58 < float(w["speed"].max()) * 1.943844 < 62
    assert _cyclonic(w) > 0.95, "u/v turned into a wind_TO direction"
    # A pass of the same bird in the same file hours away is not this one.
    assert A._cw_read(p, 16.0, -102.5, 5.0, T0 + timedelta(hours=2)) is None


def test_coastwatch_file_names_follow_the_bins():
    mid = datetime(2026, 9, 24, 2, 10, tzinfo=UTC)
    assert A._cw_names("ascat-b", mid) == ["AS202626700Bas_WW.hdf",
                                           "AS202626700Bds_WW.hdf"]
    # Within 20 minutes of a boundary the next bin can hold the pass too.
    assert len(A._cw_names("ascat-b", T0)) == 4
    edge = datetime(2026, 9, 24, 3, 55, tzinfo=UTC)
    assert "AS202626704Cds_WW.hdf" in A._cw_names("ascat-c", edge)


def test_the_data_store_falls_back_to_coastwatch(monkeypatch):
    monkeypatch.setattr(A, "keyed", lambda: True)

    def _boom(*a, **k):
        raise RuntimeError("Data Store down")
    monkeypatch.setattr(A, "_osisaf_pass", _boom)
    monkeypatch.setattr(A, "_cw_pass", lambda *a, **k: {"source": "coastwatch"})
    assert A.load_pass("ascat-b", T0, 16.0, -102.5)["source"] == "coastwatch"
    monkeypatch.setattr(A, "keyed", lambda: False)
    assert A.source() == "coastwatch" and A.not_yet_hours() == 18.0


def test_barbs_are_thinned_and_point_downwind():
    lat = np.repeat(np.arange(16.0, 17.0, 0.1), 10)
    lon = np.tile(np.arange(-103.0, -102.0, 0.1), 10)
    idx = A.thin(lat, lon, 40.0)
    assert 0 < len(idx) < len(lat) / 4
    u, v = A.uv_knots(np.array([10.0]), np.array([90.0]))   # blowing TO east
    assert u[0] > 19 and abs(v[0]) < 1e-6


def test_ascat_rides_the_metop_passes(monkeypatch):
    """ASCAT passes come off the predicted MetOp passes, with the ASCAT
    swath's own reach, and only ASCAT makes the wind product."""
    import sat_tcweb as T
    monkeypatch.setattr(M, "gpm_ready", lambda: False)
    monkeypatch.setattr(M, "ascat_ready", lambda: True)
    monkeypatch.setattr(M, "storm_track", lambda sid: [
        (T0 - timedelta(hours=6), 16.0, -102.5, 120.0), (T0, 16.0, -102.5, 120.0)])
    monkeypatch.setattr(M, "_pass_miss_km", lambda *a, **k: None)
    seen = {}

    def _predict(lat, lon, horizon_h, platforms, now, step_s, margin_km):
        seen["plats"] = platforms
        return [{"platform": "metop-b", "closest": T0, "min_dist_km": 500.0}]
    monkeypatch.setattr(T, "predict_overpasses", _predict)
    ps = M.find_passes("ep172026", hours=12, now=T0 + timedelta(hours=1))
    assert "metop-b" in seen["plats"] and "ascat-b" not in seen["plats"]
    assert [p["platform"] for p in ps] == ["ascat-b"]
    assert ps[0]["label"] == "MetOp-B" and M.sensor_of("ascat-b") == "ASCAT"
    assert M.can_make("ascat-b", "ascat") and not M.can_make("ascat-b", "89")
    assert not M.can_make("noaa-20", "ascat")


def test_nrl_drops_its_ascat_winds_but_not_the_uhr(monkeypatch):
    import sat_tcweb as T
    monkeypatch.setattr(A, "available", lambda: True)
    assert T.frostbyte_draws({"sensor": "ascat", "product": "windspeed"})
    assert not T.frostbyte_draws({"sensor": "ascatuhr", "product": "windspeed"})
    monkeypatch.setattr(A, "available", lambda: False)
    assert not T.frostbyte_draws({"sensor": "ascat", "product": "windspeed"})
