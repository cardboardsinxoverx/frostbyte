"""The case-study driver's pure parts: the PRE finder, its outline, the WPC
bulletin picker, the ridge finder and the live-data guard. No network, no
engine import (the schematic's drawing and the engines are proved by a real
render: `python tools/fb_case.py chart thickness_schematic --case helene`)."""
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
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fb_case                      # noqa: E402  (installs the source roots)
import fb_case_schematic as sch     # noqa: E402

TC = (-85.0, 26.0, 960.0)


def _mesh():
    lon = np.arange(-100.0, -60.0 + 1e-9, 0.25)
    lat = np.arange(15.0, 50.0 + 1e-9, 0.25)
    return np.meshgrid(lon, lat)


def _blob(gx, gy, lon, lat, peak, sx=1.2, sy=0.8):
    return peak * np.exp(-(((gx - lon) / sx) ** 2 + ((gy - lat) / sy) ** 2))


def test_pre_is_the_rain_ahead_of_the_storm_not_its_core():
    gx, gy = _mesh()
    rain = (_blob(gx, gy, TC[0], TC[1], 40.0, 2.0, 2.0)      # the storm's own
            + _blob(gx, gy, -82.0, 34.0, 10.0))               # ~900 km ahead
    pre = sch.pre_region(gx, gy, rain, TC)
    assert pre is not None
    assert abs(pre['lon'] + 82.0) < 0.5 and abs(pre['lat'] - 34.0) < 0.5
    assert 800.0 < float(sch._km(TC[0], TC[1], pre['lon'], pre['lat'])) < 1000.0


def test_no_pre_when_nothing_ahead_reaches_the_floor():
    gx, gy = _mesh()
    rain = (_blob(gx, gy, TC[0], TC[1], 40.0, 2.0, 2.0)
            + _blob(gx, gy, -82.0, 34.0, 0.5 * sch.PRE_FLOOR_MM_H))
    assert sch.pre_region(gx, gy, rain, TC) is None


def test_rain_behind_the_storm_is_not_a_pre():
    gx, gy = _mesh()
    rain = _blob(gx, gy, -85.0, 18.0, 12.0)       # equatorward: not "ahead"
    assert sch.pre_region(gx, gy, rain, TC) is None


def test_pre_outline_keeps_a_tilted_ellipse_true():
    pre = dict(lon=-82.0, lat=34.0, a=2.0, b=1.0, angle=35.0,
               kx=math.cos(math.radians(34.0)), peak=10.0)
    P = sch._pre_outline(pre, n=721)
    X = (P[:, 0] - pre['lon']) * pre['kx']
    Y = P[:, 1] - pre['lat']
    r = np.hypot(X, Y)
    assert r.max() == pytest.approx(2.0, abs=0.01)
    assert r.min() == pytest.approx(1.0, abs=0.01)
    k = int(np.argmax(r))
    ang = math.degrees(math.atan2(Y[k], X[k])) % 180.0
    assert ang == pytest.approx(35.0, abs=1.0)


def test_ridge_high_reports_the_pressure_beneath_it():
    gx, gy = _mesh()
    f = dict(gx=gx, gy=gy,
             z500=5800.0 + _blob(gx, gy, -70.0, 31.0, 120.0, 6.0, 5.0),
             mslp=1012.0 + _blob(gx, gy, -70.0, 31.0, 6.0, 8.0, 6.0))
    hi = sch.ridge_high(f, [-100.0, -62.0, 17.0, 49.0], plume_lon=-82.0)
    assert hi is not None
    assert abs(hi['lon'] + 70.0) <= 0.5 and abs(hi['lat'] - 31.0) <= 0.5
    assert hi['dam'] == pytest.approx(592.0, abs=0.5)
    assert 1016.0 < hi['mslp'] < 1018.5


_BULLETINS = """\x01
ASUS01 KWBC 262217
CODSUS
VALID 092621Z
STNRY WK 4278 4180 4081
\x03\x01
ASUS01 KWBC 261917
CODSUS
VALID 092618Z
COLD WK 4278 4180 4081
\x03\x01
ASUS02 KWBC 261900
CODSUS
VALID 092618Z
STNRY 4160777 4090798 4020815 3900835
\x03"""


def test_codsus_takes_the_high_res_bulletin_for_the_hour(monkeypatch):
    import requests

    class R:
        text = _BULLETINS
    monkeypatch.setattr(requests, 'get', lambda *a, **k: R())
    got = sch.codsus(datetime(2024, 9, 26, 18, tzinfo=timezone.utc))
    assert [f['kind'] for f in got['fronts']] == ['stnry']
    assert got['fronts'][0]['pts'][0] == [-77.7, 41.6]


def test_codsus_none_when_the_hour_is_missing(monkeypatch):
    import requests

    class R:
        text = _BULLETINS
    monkeypatch.setattr(requests, 'get', lambda *a, **k: R())
    assert sch.codsus(datetime(2024, 9, 26, 12, tzinfo=timezone.utc)) is None


def test_guard_refuses_live_hosts_and_passes_the_archive(monkeypatch):
    calls = []

    def stub(host, *a, **k):
        calls.append(host)
        return [('ok',)]
    monkeypatch.setattr(socket, 'getaddrinfo', stub)
    monkeypatch.setattr(fb_case, '_REFUSED', set())
    fb_case.install_guard('2024-09-26 18Z')
    assert socket.getaddrinfo(fb_case.ARCHIVE_HOST, 443) == [('ok',)]
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo('thredds.ucar.edu', 443)
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo('nomads.ncep.noaa.gov', 443)
    assert calls == [fb_case.ARCHIVE_HOST]
    assert fb_case._REFUSED == {'thredds.ucar.edu', 'nomads.ncep.noaa.gov'}
