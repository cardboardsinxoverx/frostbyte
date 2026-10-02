"""tc_shear_fcst: the SHIPS reader, the annulus on any grid, the track."""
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
from datetime import datetime, timezone

import numpy as np
import pytest

import tc_shear_fcst as F

# Trimmed from the live 26092412AL0626_ships.txt (Fay), 2026-09-24.
SHIPS = """\
                                 *                  GFS version                   *
                                 * ATLANTIC     2026 SHIPS INTENSITY FORECAST     *
                                 *  FAY         AL062026  09/24/26  12 UTC        *

TIME (HR)          0     6    12    18    24    36    48    60    72    84
V (KT) NO LAND    45    50    53    56    57    58    58    58    56   N/A
V (KT) LAND       45    50    53    56    57    58    58    58    56   N/A
V (KT) LGEM       45    49    53    56    59    61    62    61    59   N/A

SHEAR (KT)         4     5     8    12    13    20    21    17    22   N/A
SHEAR ADJ (KT)    -2    -3    -3    -2    -3    -5    -6    -2    -7   N/A
SHEAR DIR        301   303   347    13    22    29    59    74   117   N/A
LAT (DEG N)     29.8  29.8  29.8  29.8  29.8  29.6  29.5  29.6  29.8   N/A
LONG(DEG W)     40.9  41.5  42.2  42.5  42.9  43.9  44.8  45.3  45.8   N/A
MODEL VTX (KT)     7     6     6     7     6     6     5     4     3  LOST
"""


def test_ships_rows_parse():
    s = F.parse_ships(SHIPS)
    assert s["cycle"] == datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
    assert s["name"] == "FAY"
    assert list(s["tau"][:3]) == [0, 6, 12]
    assert s["shear"][5] == 20 and np.isnan(s["shear"][-1])
    # "SHEAR ADJ" must not be read as "SHEAR (KT)" or vice versa
    assert s["shear"][0] == 4
    assert s["lon"][0] == pytest.approx(-40.9)       # degrees W -> negative
    assert s["vland"][8] == 56


def test_ships_heading_is_turned_from_meteorological():
    """SHIPS SHEAR DIR says where the shear comes FROM; the chart draws where
    it points. 301 must plot as ~121 (toward the southeast)."""
    s = F.parse_ships(SHIPS)
    track = {"init": s["cycle"]}
    mag, hdg = F.ships_on_leads(s, track)
    assert mag[0] == 4
    assert hdg[0] == pytest.approx(121.0, abs=0.5)
    assert np.isnan(mag[-1])                           # past SHIPS' 72 h: no value


def _uniform(lons, du=10.0, dv=0.0):
    lat = np.arange(-30.0, 30.01, 0.25)
    return lat, lons, np.full((lat.size, lons.size), du), np.full((lat.size, lons.size), dv)


@pytest.mark.parametrize("lons, lo", [
    (np.arange(-180.0, 180.0, 0.25), -60.0),          # -180..180 grid
    (np.arange(0.0, 360.0, 0.25), -60.0),             # 0..360 grid, W point
    (np.arange(170.0, 190.01, 0.25), 179.5),          # box across the date line
    (np.arange(-10.0, 10.01, 0.25), 0.5),             # box across the meridian
])
def test_annulus_reads_any_longitude_convention(lons, lo):
    # 10 m/s westerly shear (du>0): ~19.4 kt, pointing east (90)
    mag, hdg = F.shear_from_grid(*_uniform(lons), 15.0, lo)
    assert mag == pytest.approx(10.0 * 1.94384, rel=1e-6)
    assert hdg == pytest.approx(90.0, abs=1e-6)


def test_annulus_accepts_north_to_south_latitudes():
    lat, lon, du, dv = _uniform(np.arange(-80.0, -40.0, 0.25), du=0.0, dv=-5.0)
    mag, hdg = F.shear_from_grid(lat[::-1], lon, du, dv, 10.0, -60.0)
    assert mag == pytest.approx(5.0 * 1.94384, rel=1e-6)
    assert hdg == pytest.approx(180.0, abs=1e-6)


def test_track_is_interpolated_never_extrapolated():
    pts = [(0, 20.0, 179.0, 50), (24, 22.0, -179.0, 60), (48, 24.0, -177.0, 70)]
    la, lo, v = F.interp_track(pts)
    assert la[1] == pytest.approx(21.0)
    assert lo[1] == pytest.approx(180.0) or lo[1] == pytest.approx(-180.0)
    assert v[3] == pytest.approx(65.0)
    assert np.isnan(la[5]) and np.isnan(v[5])          # 60 h is past 48 h


def test_adeck_keeps_first_row_per_tau_and_skips_other_techs():
    text = "\n".join([
        "AL, 06, 2026092406, 03, OFCL,   0, 298N,  402W,  35,    0, TS,  34, NEQ,",
        "AL, 06, 2026092406, 03, OFCL,   0, 999N,  999W,  35,    0, TS,  50, NEQ,",
        "AL, 06, 2026092406, 03, OFCL,  12, 299N,  415W,  40,    0, TS,  34, NEQ,",
        "AL, 06, 2026092406, 03, XTRP,  12, 100N,  100W,  40,    0, TS,  34, NEQ,",
    ])
    t = F.parse_adeck_tracks(text)
    assert set(t) == {"OFCL"}
    pts = t["OFCL"][datetime(2026, 9, 24, 6, tzinfo=timezone.utc)]
    assert pts == [(0, 29.8, -40.2, 35.0), (12, 29.9, -41.5, 40.0)]
    assert math.isclose(pts[0][2], -40.2)


# An invest nobody has run a track for yet (93W on 2026-09-28) is a finished
# run with nothing to make; a NAMED storm with no track is still a failure.
@pytest.mark.parametrize("sid, code", [("WP932026", 10), ("WP252026", 1)])
def test_no_forecast_track_is_nothing_for_an_invest_only(
        sid, code, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(F, "fetch_ships", lambda ids: None)
    monkeypatch.setattr(F, "pick_track", lambda *a, **k: None)
    got = F._main([sid, "--out", str(tmp_path / "f.png")])
    out = capsys.readouterr().out
    assert got == code
    assert (f"NOTHING_TO_MAKE {F.NOTHING_SAID}" in out) == (code == 10)
    assert ("SCRIPT FAILED" in out) == (code == 1)
