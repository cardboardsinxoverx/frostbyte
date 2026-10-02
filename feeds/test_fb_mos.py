#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_fb_mos — station MOS guidance as data, with no network.

The IEM rows below are real rows for KDSM (2026-09-30), trimmed to the
columns under test. The corrections they pin were each checked against the
raw NWS bulletin for the same station and run: NBS T06/T12 and MEX/NBE T12
live in IEM's `_2` half, WDR comes back in degrees, MAV T06 is a real
"tstm/svr" pair.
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

import pytest

import fb_mos as M


def _row(model, runtime, ftime, **kw):
    r = {"model": model, "station": "KDSM", "runtime": runtime,
         "ftime": ftime, "runtime_utc": runtime.replace(" ", "T") + ":00.000",
         "ftime_utc": ftime.replace(" ", "T") + ":00.000"}
    r.update(kw)
    return r


# NBS 06Z: the T06 row is single-valued; IEM's t06_1 at the first column is
# a stray and t06_2 carries the bulletin's numbers (27, 11, 16 in the raw).
NBS = [
    _row("NBS", "2026-09-30 06:00", "2026-09-30 12:00", tmp=68, dpt=68,
         wdr=200, wsp=7, p06=59, q06=18, t06="0/27", t06_1=0.0, t06_2=27.0,
         cig=6, vis=20, tsd=1, dsd=1),
    _row("NBS", "2026-09-30 06:00", "2026-09-30 15:00", tmp=69, dpt=68,
         wdr=200, wsp=7, cig=6, vis=20, tsd=1, dsd=1),
    _row("NBS", "2026-09-30 06:00", "2026-09-30 18:00", tmp=70, dpt=68,
         wdr=210, wsp=7, p06=92, q06=11, t06_2=11.0, cig=7, vis=20),
    _row("NBS", "2026-09-30 06:00", "2026-10-01 00:00", tmp=68, dpt=68,
         wdr=170, wsp=5, p06=94, q06=49, t06_2=16.0, t12_2=19.0, txn=72.0,
         cig=-88, vis=100),
]

# MEX 00Z: the T12 row reads "4| 28 35| 7 ..." as IEM pairs it, and the
# `_2` half is the one T24 can bound (T24 01/12 = 40 >= 28, 35).
MEX = [
    _row("MEX", "2026-09-30 00:00", "2026-10-01 00:00", n_x=72, tmp=68,
         dpt=68, wsp=8, p12=100, q12=5.0, t12="4/28", t12_1=4, t12_2=28),
    _row("MEX", "2026-09-30 00:00", "2026-10-01 12:00", n_x=62, tmp=64,
         dpt=63, wsp=7, p12=98, q12=6.0, t12="28/35", t12_1=28, t12_2=35,
         t24=40.0),
    _row("MEX", "2026-09-30 00:00", "2026-10-02 00:00", n_x=66, tmp=57,
         dpt=48, wsp=13, p12=51, q12=1.0, t12="35/7", t12_1=35, t12_2=7),
]

MAV = [
    _row("GFS", "2026-09-30 06:00", "2026-09-30 12:00", tmp=66, dpt=66,
         cld="OV", wdr=180, wsp=6, cig=3, vis=4, obv="BR", typ="R ",
         t06_1=0.0),
    _row("GFS", "2026-09-30 06:00", "2026-09-30 18:00", tmp=69, dpt=69,
         cld="OV", wdr=200, wsp=7, p06=80.0, q06=3.0, t06="9/3",
         t06_1=9.0, t06_2=3.0, cig=3, vis=5, obv="BR", typ="R "),
    _row("GFS", "2026-09-30 06:00", "2026-10-01 00:00", n_x=72.0, tmp=69,
         dpt=69, cld="OV", wdr=10, wsp=5, p06=79.0, p12=100.0, q06=4.0,
         q12=5.0, t06="16/8", cig=8, vis=7, obv="N ", typ="R "),
]


# --------------------------------------------------------------------------
# the bulletin
# --------------------------------------------------------------------------
def test_station_ids_get_their_k():
    assert M.normalize_station("dsm") == "KDSM"
    assert M.normalize_station(" kdsm ") == "KDSM"
    assert M.normalize_station("PANC") == "PANC"
    assert M.normalize_station("06D") == "06D"      # not all letters: as is


def test_nbs_thunder_is_the_second_half():
    b = M.bulletin(NBS, "NBS")
    assert b["rows"]["T06"] == [27.0, None, 11.0, 16.0]
    assert b["rows"]["T12"] == [None, None, None, 19.0]


def test_mex_thunder_is_the_second_half_and_t24_bounds_it():
    b = M.bulletin(MEX, "MEX")
    t12 = b["rows"]["T12"]
    assert t12 == [28, 35, 7]
    t24 = b["rows"]["T24"][1]
    assert t24 >= max(t12[0], t12[1]), "a T24 below its own T12s"


def test_mav_t06_keeps_its_storm_and_severe_pair():
    b = M.bulletin(MAV, "MAV")
    assert b["rows"]["T06"] == [None, "9/3", "16/8"]
    assert "T12" not in b["rows"], "IEM keeps one MAV T12 in five"


def test_wind_direction_is_written_in_tens():
    assert M.bulletin(MAV, "MAV")["rows"]["WDR"] == [18, 20, 1]
    assert M.bulletin(NBS, "NBS")["rows"]["WDR"][:3] == [20, 20, 21]


def test_text_cells_are_trimmed():
    rows = M.bulletin(MAV, "MAV")["rows"]
    assert rows["TYP"][0] == "R" and rows["OBV"][2] == "N"


def test_times_and_runtime_are_aware_utc():
    b = M.bulletin(NBS, "NBS")
    assert b["runtime"] == datetime(2026, 9, 30, 6, tzinfo=timezone.utc)
    assert b["times"][0] == datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
    assert b["station"] == "KDSM" and b["name"] == "NBM short range"


def test_our_own_isoformat_round_trips():
    t = datetime(2026, 9, 30, 6, tzinfo=timezone.utc)
    assert M._utc(t.isoformat()) == t
    assert M._utc("2026-09-30 06:00") == t


def test_every_guidance_row_has_a_road():
    """A row code with no IEM field and no special case would read an
    IEM column of its own lowercase name that does not exist, silently
    empty forever."""
    special = {"T06", "T12", "WDR"}
    for g in M.GUIDANCE.values():
        for code in g.rows:
            assert code in M._FIELD or code in special, (g.code, code)


# --------------------------------------------------------------------------
# max / min
# --------------------------------------------------------------------------
def _t(d, h):
    return datetime(2026, 10, d, h, tzinfo=timezone.utc)


def test_max_min_by_the_station_clock():
    vals = [(_t(1, 0), 72), (_t(1, 12), 64)]
    times, v = zip(*vals)
    got = M.max_min(times, v, lon=-93.66)                    # Des Moines
    assert [k for _t_, _v, k in got] == ["max", "min"]
    got = M.max_min(times, v, lon=-157.9)                    # Honolulu
    assert [k for _t_, _v, k in got] == ["max", "min"]


def test_max_min_without_a_longitude_uses_the_conus_convention():
    got = M.max_min([_t(1, 0), _t(1, 12)], [72, 64])
    assert [k for _t_, _v, k in got] == ["max", "min"]


# --------------------------------------------------------------------------
# ceiling, visibility, flight category
# --------------------------------------------------------------------------
@pytest.mark.parametrize("cig, vis, want", [
    (1, 7, "LIFR"), (2, 7, "LIFR"), (3, 7, "IFR"), (4, 7, "MVFR"),
    (5, 7, "MVFR"), (6, 7, "VFR"), (8, 1, "LIFR"), (8, 3, "IFR"),
    (8, 4, "IFR"), (8, 5, "MVFR"), (8, 6, "VFR"),
])
def test_mos_categories_decode_to_flight_rules(cig, vis, want):
    got = M.flight_category(M.ceiling_ft("MAV", cig),
                            M.visibility_mi("MAV", vis))
    assert got == want


def test_nbm_values_decode_to_flight_rules():
    assert M.ceiling_ft("NBS", -88) == math.inf
    assert M.ceiling_ft("NBS", 6) == 600
    assert M.visibility_mi("NBS", 20) == 2.0
    assert M.flight_category(M.ceiling_ft("NBS", 6),
                             M.visibility_mi("NBS", 20)) == "IFR"
    assert M.flight_category(M.ceiling_ft("NBS", -88),
                             M.visibility_mi("NBS", 100)) == "VFR"


def test_flight_category_needs_something():
    assert M.flight_category(None, None) is None
    assert M.flight_category(None, 0.5) == "LIFR"


def test_guidance_without_cig_has_no_categories():
    assert M.guidance_flight_categories(M.bulletin(MEX, "MEX")) == []
    assert M.guidance_flight_categories(M.bulletin(MAV, "MAV")) == \
        ["IFR", "IFR", "VFR"]


# --------------------------------------------------------------------------
# the raw model
# --------------------------------------------------------------------------
# The shape of IEM's bufkit.txt: profiles first, then the surface section,
# its header wrapped across lines. Values are the KDSM GFS 06Z file's first
# two hours, with TD2M dropped from the second record's model on purpose in
# the NAM-shaped copy below.
BUFKIT_GFS = """
SNPARM = PRES;TMPC;TMWC;DWPC;THTE;DRCT;SKNT;OMEG;HGHT
STID = KDSM STNM = 725460 TIME = 260930/0600
SLAT = 41.53 SLON = -93.65 SELV = 294.0
PRES TMPC TMWC DWPC THTE DRCT SKNT OMEG
HGHT
976.40 19.44 19.09 18.87 335.53 196.19 6.27 0.00
294.00

STN YYMMDD/HHMM PMSL PRES SKTC STC1 EVAP P01M
C01M SWEM LCLD MCLD HCLD UWND
VWND T2MS Q2MS WXTS WXTP WXTZ
WXTR S01M TD2M
725460 260930/0600 1008.40 976.40 19.14 291.50 0.10 0.32
0.16 0.00 100.00 100.00 100.00 0.80
3.10 19.34 14.08 0.00 0.00 0.00
1.00 0.16 18.68
725460 260930/0700 1008.10 976.10 19.04 291.50 0.20 -9999.00
0.00 0.00 60.00 0.00 0.00 1.30
3.30 19.44 14.02 0.00 0.00 0.00
1.00 0.00 18.61
"""


def test_bufkit_surface_parses_across_wrapped_lines():
    p = M.parse_bufkit_surface(BUFKIT_GFS)
    assert p["site"] == "KDSM"
    assert p["run"] == datetime(2026, 9, 30, 6, tzinfo=timezone.utc)
    assert (p["lat"], p["lon"]) == (41.53, -93.65)
    assert len(p["rows"]) == 2
    r0, r1 = p["rows"]
    assert r0["T2MS"] == 19.34 and r0["TD2M"] == 18.68 and r0["P01M"] == 0.32
    assert r1["P01M"] is None, "-9999 is missing, not a number"


def test_raw_series_units():
    s = M.raw_series(M.parse_bufkit_surface(BUFKIT_GFS))
    assert s["tmpf"][0] == pytest.approx(66.8, abs=0.05)
    assert s["dwpf"][0] == pytest.approx(65.6, abs=0.05)
    # 0.8 / 3.1 m/s is 6.2 kt from about 194 degrees (the profile's own
    # lowest level says 196 at 6.3 kt)
    assert s["wspd_kt"][0] == pytest.approx(6.22, abs=0.02)
    assert s["wdir"][0] == pytest.approx(194.5, abs=0.5)
    assert s["p01_in"][0] == pytest.approx(0.32 / 25.4)
    assert s["sky_pct"][0] == pytest.approx(100.0)
    assert s["sky_pct"][1] == pytest.approx(60.0)


def test_dewpoint_from_humidity_when_the_file_has_none():
    text = BUFKIT_GFS.replace("S01M TD2M", "S01M").replace(
        " 18.68\n", "\n").replace(" 18.61\n", "\n")
    s = M.raw_series(M.parse_bufkit_surface(text))
    # 14.08 g/kg at 976 hPa is a dewpoint within a degree of the file's own
    assert s["dwpf"][0] == pytest.approx(65.6, abs=1.2)


def test_no_surface_section_is_none():
    assert M.parse_bufkit_surface("STID = KDSM TIME = 260930/0600") is None
    assert M.parse_bufkit_surface("") is None


def test_window_sums_need_every_hour():
    t0 = datetime(2026, 10, 1, 0, tzinfo=timezone.utc)
    hourly = [t0 + timedelta(hours=h) for h in range(7)]
    amounts = [0.1] * 7
    got = M.window_sums(hourly, amounts, [t0 + timedelta(hours=6)], 6)
    assert got[0] == pytest.approx(0.6)
    # a three-hourly stretch is not six hourly amounts
    sparse = [t0, t0 + timedelta(hours=3), t0 + timedelta(hours=6)]
    assert M.window_sums(sparse, [0.1] * 3, [t0 + timedelta(hours=6)], 6) \
        == [None]


def test_the_raw_parent_for_each_guidance():
    assert M.default_raw("MAV") == "gfs" and M.default_raw("MEX") == "gfs"
    assert M.default_raw("MET") == "nam" and M.default_raw("LAV") == "hrrr"
    assert M.default_raw("NBS") == "gfs"


# --------------------------------------------------------------------------
# fetching (network stubbed)
# --------------------------------------------------------------------------
class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "CACHE_DIR", str(tmp_path))
    calls = []

    def install(handler):
        def get(url, params=None, **kw):
            calls.append((url, dict(params or {})))
            return handler(url, params or {})
        monkeypatch.setattr(M.requests, "get", get)
        return calls
    return install


def test_an_unknown_station_says_what_covers_what(offline):
    offline(lambda url, p: _Resp(404, {"detail": "none"}))
    with pytest.raises(M.MOSError) as e:
        M.fetch_rows("KZZZ", "MAV")
    assert "KZZZ" in str(e.value) and "2,000" in str(e.value)


def test_rows_come_back_sorted_and_cached(offline):
    calls = offline(lambda url, p: _Resp(200, {"data": list(reversed(MAV))}))
    rows = M.fetch_rows("dsm", "MAV")
    assert [r["ftime"][-5:] for r in rows] == ["12:00", "18:00", "00:00"]
    assert calls[0][1] == {"station": "KDSM", "model": "GFS"}
    M.fetch_rows("KDSM", "MAV")
    assert len(calls) == 1, "the second ask should come off the disk"


def test_a_failed_fetch_falls_back_to_a_stale_copy(offline, monkeypatch):
    offline(lambda url, p: _Resp(200, {"data": MAV}))
    M.fetch_rows("KDSM", "MAV")
    monkeypatch.setattr(M, "LATEST_TTL_S", -1.0)          # everything is old

    def boom(url, p):
        raise ConnectionError("down")
    offline(boom)
    assert len(M.fetch_rows("KDSM", "MAV")) == 3


def test_raw_falls_back_to_the_latest_run_and_says_so(offline):
    def handler(url, p):
        if "runtime" in p:
            return _Resp(422, text='{"detail":"Could not find any profile."}')
        return _Resp(200, text=BUFKIT_GFS)
    calls = offline(handler)
    got = M.fetch_raw("gfs", "KDSM", runtime="2026-09-30T12:00")
    assert got["site"] == "KDSM" and got["pinned"] is False
    assert got["run"] == datetime(2026, 9, 30, 6, tzinfo=timezone.utc)
    assert calls[0][1]["runtime"] == "2026-09-30T12:00"
    assert "runtime" not in calls[1][1]


def test_raw_run_that_matches_is_pinned(offline):
    offline(lambda url, p: _Resp(200, text=BUFKIT_GFS))
    got = M.fetch_raw("gfs", "KDSM", runtime="2026-09-30T06:00")
    assert got["pinned"] is True and got["label"] == "GFS"
    assert got["series"]["times"][0] == datetime(2026, 9, 30, 6,
                                                 tzinfo=timezone.utc)


def test_raw_finds_the_nearest_site_for_a_station_with_none(offline):
    def handler(url, p):
        if "station" in p:
            return _Resp(422, text="")
        return _Resp(200, text=BUFKIT_GFS)
    offline(handler)
    got = M.fetch_raw("gfs", "KAMW", lat=42.0, lon=-93.62)
    assert got["site"] == "KDSM" and got["distance_km"] > 40


def test_a_missing_run_is_not_remembered_for_a_day(offline, monkeypatch):
    """A 422 for a run that is not in YET is the usual miss. Kept under the
    pinned TTL it would hide that run all day after it lands."""
    state = {"ok": False}

    def handler(url, p):
        return _Resp(200, text=BUFKIT_GFS) if state["ok"] else _Resp(422)
    offline(handler)
    assert M.fetch_raw("gfs", "KDSM", runtime="2026-09-30T06:00") is None
    state["ok"] = True
    monkeypatch.setattr(M, "LATEST_TTL_S", -1.0)
    assert M.fetch_raw("gfs", "KDSM", runtime="2026-09-30T06:00") is not None


def test_unknown_raw_model_is_none(offline):
    offline(lambda url, p: _Resp(500))
    assert M.fetch_raw("ecmwf", "KDSM") is None


AWC = [
    {"obsTime": 1790772840, "temp": 20, "dewp": 18.9, "wdir": 200,
     "wspd": 8, "visib": 8, "clouds": [{"cover": "FEW", "base": 700},
                                       {"cover": "BKN", "base": 1700}],
     "fltCat": "MVFR", "name": "Des Moines Intl, IA, US",
     "lat": 41.5339, "lon": -93.6531},
    {"obsTime": 1790769240, "temp": 19, "dewp": 19, "wdir": "VRB",
     "wspd": 3, "visib": "1/2", "clouds": [{"cover": "OVC", "base": 200}],
     "name": "Des Moines Intl, IA, US", "lat": 41.53, "lon": -93.65},
    {"obsTime": 1790700000, "temp": 25, "dewp": 10},        # before issue
]


def test_obs_since_issue(offline):
    offline(lambda url, p: _Resp(200, AWC))
    since = datetime(2026, 9, 30, 6, tzinfo=timezone.utc)
    obs = M.fetch_obs("KDSM", since)
    assert len(obs) == 2
    assert obs[0]["time"] < obs[1]["time"]
    first, last = obs
    assert first["wdir"] is None, "VRB is no direction"
    assert first["vis_mi"] == 0.5 and first["cig_ft"] == 200
    assert first["fltcat"] == "LIFR", "derived when AWC does not say"
    assert last["fltcat"] == "MVFR" and last["cig_ft"] == 1700
    assert last["tmpf"] == pytest.approx(68.0)


def test_obs_down_is_an_empty_list(offline):
    def boom(url, p):
        raise ConnectionError("down")
    offline(boom)
    assert M.fetch_obs("KDSM", datetime.now(timezone.utc)) == []


def test_bundle_takes_the_position_from_the_obs(offline):
    def handler(url, p):
        if url == M.IEM_MOS:
            return _Resp(200, {"data": MAV})
        if url == M.AWC_METAR:
            return _Resp(200, AWC)
        return _Resp(200, text=BUFKIT_GFS)
    offline(handler)
    got = M.guidance_bundle("DSM", "MAV")
    assert got["station"] == "KDSM"
    assert got["lat"] == pytest.approx(41.5339)
    assert got["raw"]["label"] == "GFS" and got["raw"]["pinned"]
    assert got["bulletin"]["maxmin"][0][2] == "max"


def test_bundle_rejects_an_unknown_guidance():
    with pytest.raises(M.MOSError):
        M.guidance_bundle("KDSM", "XYZ")
