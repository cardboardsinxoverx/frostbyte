"""Storm attributes on the NEXRAD pane (nexrad_storms), the TDWRs, and the
AWS second opinion on a listing.

The saved Level III samples (engine/testdata/level3) are real files off the
Unidata feed:

  KTLX 2022-05-03 00:52Z  NST, NMD, NHI, NTV, EET of one volume -- the
                          Seminole, OK storm (cell K2) with its TVS, from the
                          last month the feed still carried NHI and NTV
  KTLX 2026-09-20 23:28Z  NST and NMD as the feed sends them now
  TLAS 2026-09-24 01:49Z  a TDWR's TV0 (Las Vegas)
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
import math
import os
from datetime import datetime, timezone

import numpy as np
import pytest

import nexrad_sites
import nexrad_storms as ns
import radar_nexrad as rn

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata",
                    "level3")


def _l3(site, code, stamp):
    return os.path.join(DATA, f"Level3_{site}_{code}_{stamp}.nids")


@pytest.fixture(scope="module")
def tlx22():
    parts = {c: ns.decode(_l3("TLX", c, "20220503_0052"))
             for c in ("NST", "NMD", "NHI", "NTV")}
    eet = rn.read_level3(_l3("TLX", "EET", "20220503_0052"))
    return parts, eet


@pytest.fixture(scope="module")
def vol22(tlx22):
    parts, eet = tlx22
    return ns.volume(parts, parts["NST"]["lat"], parts["NST"]["lon"],
                     icao="KTLX", eet=eet)


def _cell(body, cid):
    return next(c for c in body["cells"] if c["id"] == cid)


# --------------------------------------------------------------------------
# Decode
# --------------------------------------------------------------------------
def test_nst_gives_each_cell_its_track_motion_and_max_dbz(tlx22):
    nst = tlx22[0]["NST"]
    assert nst["code"] == "NST"
    assert nst["valid"] == datetime(2022, 5, 3, 0, 52, 31, tzinfo=timezone.utc)
    cells = {c["id"]: c for c in nst["items"]}
    assert len(cells) == 22             # "NUMBER OF STORM CELLS 22"
    k2 = cells["K2"]
    # 104 deg / 27 nm in the table is (48.75, -12.25) km on the plane.
    assert (k2["x"], k2["y"]) == (48.75, -12.25)
    assert math.degrees(math.atan2(k2["x"], k2["y"])) % 360 == \
        pytest.approx(104, abs=1)
    assert math.hypot(k2["x"], k2["y"]) / 1.852 == pytest.approx(27, abs=0.6)
    assert (k2["dir_from"], k2["spd_kt"]) == (252.0, 23.0)
    assert (k2["dbz"], k2["dbz_hgt_kft"]) == (64, 18.9)
    assert len(k2["past"]) == 9 and len(k2["fcst"]) == 3
    assert k2["fcst"][0] == [59.0, -9.0]
    # The first forecast step is 15 minutes of the stated motion.
    step = math.hypot(k2["fcst"][0][0] - k2["x"], k2["fcst"][0][1] - k2["y"])
    assert step == pytest.approx(23 * ns.KT_TO_KMMIN * 15, rel=0.1)
    # A cell NST has only just found has no motion yet.
    assert cells["A6"]["new"] and "dir_from" not in cells["A6"]


def test_nmd_names_rank_low_level_storm_and_tvs(tlx22):
    mesos = {m["id"]: m for m in tlx22[0]["NMD"]["items"]}
    assert set(mesos) == {"924", "995", "58", "913", "795", "914", "717",
                          "833", "98"}
    m = mesos["924"]
    assert (m["rank"], m["low"], m["storm_id"], m["tvs"]) == (9, True, "K2",
                                                              True)
    assert m["radius_km"] == 1.25 and not m["elevated"]
    assert mesos["913"]["elevated"]
    assert (mesos["995"]["dir_from"], mesos["995"]["spd_kt"]) == (300.0, 60.0)
    assert "dir_from" not in mesos["924"]           # blank MOTION column
    assert mesos["58"]["tvs"] is False and mesos["58"]["msi"] == 4821
    assert len(mesos["995"]["past"]) == 5


def test_nhi_and_ntv_still_decode(tlx22):
    hail = tlx22[0]["NHI"]["items"]
    assert (hail["K2"]["posh"], hail["K2"]["poh"], hail["K2"]["hail_in"]) \
        == (90, 100, 2.0)
    assert hail["X4"]["hail_text"] == "<0.50" and hail["X4"]["hail_in"] == 0.5
    assert hail["B6"]["posh"] is None and hail["B6"]["hail_text"] == ""
    tvs = tlx22[0]["NTV"]["items"]
    assert len(tvs) == 7 and all(not t["etvs"] for t in tvs)
    assert [t["storm_id"] for t in tvs].count("N5") == 3
    assert tvs[0]["storm_id"] == "K2"


def test_the_live_feed_format_decodes_too():
    nst = ns.decode(_l3("TLX", "NST", "20260920_2328"))
    nmd = ns.decode(_l3("TLX", "NMD", "20260920_2328"))
    cells = {c["id"]: c for c in nst["items"]}
    assert len(cells) == 17
    assert (cells["I5"]["dir_from"], cells["I5"]["spd_kt"]) == (263.0, 36.0)
    assert cells["I5"]["dbz"] > 0 and cells["D6"]["new"]
    (m,) = nmd["items"]
    assert (m["id"], m["rank"], m["storm_id"], m["tvs"]) == ("334", 5, "U4",
                                                             False)


def test_a_scan_is_not_a_storm_product():
    with pytest.raises(ValueError):
        ns.decode(_l3("TLX", "EET", "20220503_0052"))


# --------------------------------------------------------------------------
# The volume
# --------------------------------------------------------------------------
def test_the_volume_merges_hail_meso_tvs_and_tops_onto_the_cells(vol22):
    assert vol22["have"] == ["NST", "NMD", "NHI", "NTV", "EET"]
    assert vol22["valid"].startswith("2022-05-03T00:52:31")
    k2 = _cell(vol22, "K2")
    assert (k2["posh"], k2["meso_rank"], k2["meso_low"], k2["tvs"]) == \
        (90, 9, True, True)
    assert 45 <= k2["top_kft"] <= 60
    assert k2["lat"] == pytest.approx(35.22, abs=0.02)
    assert k2["lon"] == pytest.approx(-96.74, abs=0.02)
    # A cell with no meso and no TVS says so.
    v5 = _cell(vol22, "V5")
    assert "meso_rank" not in v5 and v5["tvs"] is False
    json.dumps(vol22)                   # what the lane writes


def test_the_mdas_tvs_flag_marks_a_cell_without_ntv(tlx22):
    """NTV has been off the feed since 2022: the TVS column comes from NMD."""
    parts, _eet = tlx22
    body = ns.volume({"NST": parts["NST"], "NMD": parts["NMD"]},
                     35.333, -97.278, icao="KTLX")
    assert body["have"] == ["NST", "NMD"]
    assert _cell(body, "K2")["tvs"] and _cell(body, "R4")["tvs"]
    assert not _cell(body, "N5")["tvs"] or _cell(body, "N5").get("meso_rank")
    assert "posh" not in _cell(body, "K2") and "top_kft" not in _cell(body,
                                                                       "K2")


def test_table_rows_lead_with_the_worst_and_sort_as_numbers(vol22):
    rows = ns.table_rows(vol22)
    assert rows[0][:2] == ["K2", "64"] and rows[0][8] == "TVS"
    cols = dict(zip(ns.TABLE_COLUMNS, rows[0]))
    assert cols["Motion"] == "252° 23 kt" and cols["Az/Ran"] == "104°/27 nm"
    keys = dict(zip(ns.TABLE_COLUMNS,
                    (k for _t, k in ns.cell_row(_cell(vol22, "A6")))))
    assert keys["Motion"] is None and keys["dBZ max"] == 55.0


# --------------------------------------------------------------------------
# Geometry and arrivals
# --------------------------------------------------------------------------
def test_the_plane_round_trips():
    for x, y in ((0.0, 0.0), (48.75, -12.25), (-300.0, 250.0)):
        la, lo = ns.xy_to_latlon(35.333, -97.278, x, y)
        bx, by = ns.latlon_to_xy(35.333, -97.278, la, lo)
        assert (float(bx), float(by)) == pytest.approx((x, y), abs=1e-6)
    # 111.2 km north is a degree of latitude.
    la, lo = ns.xy_to_latlon(35.0, -97.0, 0.0, 111.195)
    assert (float(la), float(lo)) == pytest.approx((36.0, -97.0), abs=1e-3)


def test_arrivals_follow_the_cells_motion():
    """Due east at 30 kt from the radar: a town 20 km east is 21.6 minutes
    off, one 20 km east and 5 km north is reached too, one 20 km north is
    not in the path, and one behind the cell never is."""
    cell = {"id": "Z9", "x": 0.0, "y": 0.0, "dir_from": 270.0,
            "spd_kt": 30.0}
    lat0, lon0 = 35.0, -97.0
    pts = [(20.0, 0.0), (20.0, 5.0), (0.0, 20.0), (-20.0, 0.0), (200.0, 0.0)]
    lats, lons = ns.xy_to_latlon(lat0, lon0, [p[0] for p in pts],
                                 [p[1] for p in pts])
    names = ["east", "east-north", "north", "behind", "too far"]
    got = ns.arrivals(cell, lat0, lon0, names, lats, lons,
                      valid="2026-09-24T18:00:00+00:00")
    assert [e["name"] for e in got] == ["east", "east-north"]
    assert got[0]["eta_min"] == pytest.approx(20.0 / (30 * ns.KT_TO_KMMIN),
                                              abs=0.1)
    assert got[1]["miss_km"] == pytest.approx(5.0, abs=0.1)
    assert got[0]["at"].startswith("2026-09-24T18:21")
    assert ns.eta_text(got[0]) == "in 22 min (18:21Z)"
    # Every place ahead, hit or not, for the saved ones.
    near = ns.arrivals(cell, lat0, lon0, names, lats, lons, only_hits=False)
    north = next(e for e in near if e["name"] == "north")
    assert north["eta_min"] == 0 and not north["hit"]   # abreast right now
    assert ns.eta_text(north) == "passes 20 km off, closest now"
    assert "behind" not in [e["name"] for e in near]
    lats2, lons2 = ns.xy_to_latlon(lat0, lon0, [30.0], [15.0])
    (e,) = ns.arrivals(cell, lat0, lon0, ["home"], lats2, lons2,
                       only_hits=False)
    assert not e["hit"] and e["miss_km"] == pytest.approx(15.0, abs=0.1)
    assert ns.eta_text(e).startswith("passes 15 km off, closest in 32 min")
    # A new cell has no motion and no arrivals.
    assert ns.arrivals({"id": "N1", "x": 0, "y": 0, "new": True}, lat0, lon0,
                       names, lats, lons) == []


def test_the_seminole_storm_reaches_seminole(vol22):
    """K2 at 00:52Z: the gazetteer's towns ahead of it within the hour."""
    import nexrad_overlay
    towns = nexrad_overlay.gazetteer()
    if towns is None:
        pytest.skip("no town gazetteer in this checkout")
    got = ns.town_arrivals(_cell(vol22, "K2"), vol22["lat"], vol22["lon"],
                           towns, valid=vol22["valid"])
    assert got and got[0]["name"] == "Seminole"
    assert 5 <= got[0]["eta_min"] <= 15


def test_saved_places_are_the_location_watches(tmp_path, monkeypatch):
    import location_watch
    store = tmp_path / "watches.json"
    store.write_text(json.dumps({"watches": [
        {"name": "Home", "lat": 34.12, "lon": -84.85, "rules": []},
        {"name": "broken"}]}))
    monkeypatch.setattr(location_watch, "STORE", str(store))
    assert ns.saved_places() == [("Home", 34.12, -84.85)]


def test_frame_geo_reads_the_window_off_the_frame_name():
    """render_ppi's simple frame: x spans +-view_km * aspect over the whole
    width and the top edge is +view_km, whatever the bar adds at the foot."""
    f = "/c/panel/KTLX/N0B/ktlx_n0b_20260924_0100_w_r300_a1p5_p650_vcp_L_ovm.png"
    kpp, x0, y0 = ns.frame_geo(f, 1950)
    assert kpp == pytest.approx(2 * 300 * 1.5 / 1950)
    assert x0 == 975.0 and y0 == pytest.approx(300 / kpp)
    kpp, x0, y0 = ns.frame_geo("kffc_n0b_20260924_0100_w_r300_vcp_L.png", 1300)
    assert kpp == pytest.approx(600 / 1300)
    assert ns.frame_geo("kffc_n0b_20260924_0100_w_vcp_L.png", 1300) is None
    # And it is the slot radar_nexrad names.
    path = rn.panel_frame_path("KTLX", "N0B", datetime(2026, 9, 24, 1, 0),
                               True, view_km=300, aspect=2.0, pane_h=650,
                               overlay=True, vector_map=True)
    assert ns.frame_geo(path, 2600)[0] == pytest.approx(2 * 300 * 2.0 / 2600)


# --------------------------------------------------------------------------
# The lane
# --------------------------------------------------------------------------
def test_the_lane_writes_a_volume_per_scan_and_replays_them(monkeypatch,
                                                            tmp_path):
    said = []
    monkeypatch.setattr(ns, "_say", lambda tag, *p: said.append(
        (tag, " ".join(map(str, p)))))
    monkeypatch.setattr(ns, "storms_dir", lambda icao: str(tmp_path))
    listed = {c: [(f"Level3_TLX_{c}_20220503_0052.nids", f"u/{c}")]
              for c in ("NST", "NMD", "NHI", "NTV", "EET")}
    asked = []

    def fake_list(icao, code, n, max_days=4):
        asked.append((code, max_days))
        return listed[code]
    fetched = []

    def fake_download(url, fname, icao, code, timeout=60):
        fetched.append(code)
        return os.path.join(DATA, fname)
    monkeypatch.setattr(rn, "recent_nexrad_files", fake_list)
    monkeypatch.setattr(rn, "download_nids", fake_download)
    monkeypatch.setattr(rn, "_prune_cache", lambda *a, **k: None)
    # The Level II pass has its own test below; here it would go online.
    monkeypatch.setattr(ns, "rotation_pass", lambda *a, **k: None)

    assert ns.panel("KTLX", 6) == 1
    tag, text = said[0]
    assert tag == "STORMS_VOLUME" and text.startswith("2022-05-03T00:52")
    body = ns.read_volume(text.split(" ", 1)[1])
    assert body["have"] == ["NST", "NMD", "NHI", "NTV", "EET"]
    assert said[-1] == ("STORMS_DONE", "1")
    # The retired two are asked one day back only.
    assert ("NHI", 1) in asked and ("NTV", 1) in asked
    # A second run replays the volume without fetching a thing.
    said.clear()
    fetched.clear()
    assert ns.panel("KTLX", 6) == 1 and not fetched


def test_the_lane_says_when_there_is_nothing(monkeypatch):
    said = []
    monkeypatch.setattr(ns, "_say", lambda tag, *p: said.append(
        (tag, " ".join(map(str, p)))))
    monkeypatch.setattr(rn, "recent_nexrad_files",
                        lambda icao, code, n, max_days=4: [])
    assert ns.panel("KTLX", 6) == 0
    assert said[0][0] == "STORMS_ERROR" and "NST" in said[0][1]

    def dead(icao, code, n, max_days=4):
        raise rn.FeedUnreachable("HTTP 503")
    monkeypatch.setattr(rn, "recent_nexrad_files", dead)
    said.clear()
    assert ns.panel("KTLX", 6) == 0
    assert "not answering" in said[0][1] and said[-1] == ("STORMS_DONE", "0")


# --------------------------------------------------------------------------
# The forecast timing zone (Evan, 2026-09-29)
# --------------------------------------------------------------------------
NE_CELL = {"id": "Q6", "x": 10.0, "y": 20.0, "dir_from": 225.0, "spd_kt": 30.0}


def test_the_timing_zone_is_the_cells_motion_widening_to_the_hour():
    z = ns.timing_zone(NE_CELL, valid="2026-09-30T01:22:00+00:00")
    kmmin = 30.0 * ns.KT_TO_KMMIN
    reach = kmmin * ns.HORIZON_MIN
    (x0, y0), (x1, y1) = z["axis"]
    assert (x0, y0) == (10.0, 20.0)
    assert x1 == pytest.approx(10 + reach * math.sin(math.radians(45)), abs=1e-2)
    assert y1 == pytest.approx(20 + reach * math.cos(math.radians(45)), abs=1e-2)
    assert [t["min"] for t in z["ticks"]] == [15, 30, 45, 60]
    assert [datetime.fromisoformat(t["at"]).strftime("%H:%MZ")
            for t in z["ticks"]] == ["01:37Z", "01:52Z", "02:07Z", "02:22Z"]
    for t in z["ticks"]:
        half = ns.ZONE_START_KM + kmmin * t["min"] * math.tan(
            math.radians(ns.ZONE_SPREAD_DEG))
        (ax, ay), (bx, by) = t["a"], t["b"]
        assert math.hypot(bx - ax, by - ay) == pytest.approx(2 * half,
                                                             abs=1e-2)
        # The time goes off the right-hand end: southeast of a cell
        # heading northeast.
        lx, ly = t["label"]
        cx, cy = (ax + bx) / 2, (ay + by) / 2
        assert (lx - cx) > 0 and (ly - cy) < 0
    out = z["outline"]
    assert out[0] == pytest.approx(out[-1], abs=1e-2)       # closed
    # The rounded back reaches ZONE_START_KM behind the cell.
    behind = min(out, key=lambda q: (q[0] - 10) + (q[1] - 20))
    assert math.hypot(behind[0] - 10, behind[1] - 20) == pytest.approx(
        ns.ZONE_START_KM, abs=0.05)
    assert ns.timing_zone({"id": "N1", "x": 0, "y": 0, "new": True}) is None


def test_the_zone_names_the_towns_inside_it():
    kmmin = 30.0 * ns.KT_TO_KMMIN
    lat0, lon0 = 35.23, -101.71
    ux = uy = math.sqrt(0.5)                 # heading NE
    rx, ry = uy, -ux

    def place(t_min, off_km):
        x = 10 + ux * kmmin * t_min + rx * off_km
        y = 20 + uy * kmmin * t_min + ry * off_km
        la, lo = ns.xy_to_latlon(lat0, lon0, x, y)
        return float(la), float(lo)
    spots = {"Onpath": (30, 0.0, 9000), "Edge": (45, 10.0, 5000),
             "Outside": (20, 20.0, 50000), "Behind": (-20, 0.0, 80000),
             "Tiny": (30, 1.0, 300)}
    names = list(spots)
    lats, lons = zip(*(place(t, off) for t, off, _p in spots.values()))
    pops = [p for _t, _o, p in spots.values()]
    got = ns.zone_towns(NE_CELL, lat0, lon0, (names, lats, lons, pops),
                        valid="2026-09-30T01:22:00+00:00")
    assert [e["name"] for e in got] == ["Onpath", "Edge"]
    assert got[0]["eta_min"] == pytest.approx(30, abs=0.5)
    assert datetime.fromisoformat(got[0]["at"]).strftime("%H:%MZ") == "01:52Z"
    x, y = ns.latlon_to_xy(lat0, lon0, lats[0], lons[0])
    assert (got[0]["x"], got[0]["y"]) == pytest.approx((float(x), float(y)),
                                                       abs=0.01)
    one = ns.zone_towns(NE_CELL, lat0, lon0, (names, lats, lons, pops),
                        limit=1)
    assert [e["name"] for e in one] == ["Onpath"]          # the bigger


def test_frostbytes_detections_go_on_their_storms():
    body = {"lat": 35.23, "lon": -101.71,
            "cells": [{"id": "Q6", "x": 0.0, "y": -20.0},
                      {"id": "U9", "x": -45.0, "y": -46.0}]}
    dets = [{"kind": "rot", "x": 1.0, "y": -19.0, "dv_kt": 66},
            {"kind": "tvs", "x": 0.5, "y": -19.5, "dv_kt": 71, "etvs": False,
             "low_dv_kt": 70, "tilts": 5, "base_kft": 0.6, "top_kft": 2.8},
            {"kind": "rot", "x": -44.0, "y": -45.0, "dv_kt": 48}]
    ns.attach_rotation(body, dets)
    assert [d["storm_id"] for d in body["rot"]] == ["Q6", "Q6", "U9"]
    q6, u9 = body["cells"]
    assert q6["rot"]["kind"] == "tvs" and q6["rot"]["dv_kt"] == 71
    assert u9["rot"]["kind"] == "rot"
    assert ns.rotating(q6) and ns.rotating(u9)
    assert ns.fb_tvs(q6) and not ns.fb_tvs(u9)
    assert ns._tvs_cell(q6) == ("TVS FB", 2.0)
    assert ns._tvs_cell(u9) == ("rot FB", 1.0)
    assert ns._tvs_cell({"tvs": True, "rot": u9["rot"]}) == ("TVS", 3.0)
    assert "lat" in body["rot"][0]
    # Again, with nothing: the cells' marks go.
    ns.attach_rotation(body, [])
    assert body["rot"] == [] and "rot" not in q6


def test_the_lane_adds_frostbytes_tvss_in_a_second_pass(monkeypatch,
                                                        tmp_path):
    """The Level III pass speaks each volume; the Level II pass then finds
    the candidates once per volume (kept in its json), drops the fixed
    ones over the run, and speaks a volume again when its TVSs changed."""
    import nexrad_l2
    import nexrad_tvs
    from datetime import timedelta
    said = []
    monkeypatch.setattr(ns, "_say", lambda tag, *p: said.append(
        (tag, " ".join(map(str, p)))))
    monkeypatch.setattr(ns, "storms_dir", lambda icao: str(tmp_path))
    t0 = datetime(2026, 9, 30, 1, 4, tzinfo=timezone.utc)
    paths = []
    for k in range(4):
        v = t0 + timedelta(minutes=6 * k)
        body = {"v": ns.VERSION, "icao": "KAMA", "valid": v.isoformat(),
                "lat": 35.23, "lon": -101.71, "mesos": [], "tvs": [],
                "cells": [{"id": "Q6", "x": -8.0 + k, "y": -30.0 + 3 * k,
                           "dbz": 62, "spd_kt": 25.0}]}
        p = ns.volume_path("KAMA", v)
        ns._write_volume(p, body)
        paths.insert(0, p)                      # newest first

    class Ref:
        def __init__(self, v):
            self.valid, self.key = v, v.strftime("%H%M")
    refs = [Ref(t0 + timedelta(minutes=6 * k, seconds=20)) for k in range(4)]
    monkeypatch.setattr(nexrad_l2, "recent_volumes", lambda icao, n: refs)
    monkeypatch.setattr(nexrad_l2, "Volume", lambda ref: ref)
    asked = []

    def fake_detect(vol, cells, session=None, swath=None):
        asked.append(vol.key)
        if swath is not None:
            swath["shear"] = [[0.0, -18.0, 44]]
        k = refs.index(vol)
        moving = {"kind": "tvs", "x": -8.0 + k, "y": -29.0 + 3 * k,
                  "dv_kt": 80}
        farm = {"kind": "rot", "x": 0.0, "y": -18.0, "dv_kt": 90}
        return [moving, farm]
    monkeypatch.setattr(nexrad_tvs, "detect", fake_detect)

    ns.rotation_pass("KAMA", paths)
    # The newest first, then the two ten-odd minutes behind it.
    assert asked[:3] == ["0122", "0110", "0104"]
    for p in paths:
        body = ns.read_volume(p)
        assert [d["kind"] for d in body["rot"]] == ["tvs"], p
        assert body["cells"][0]["rot"]["dv_kt"] == 80
        assert len(body["rot_cand"]) == 2
        assert body["shear"] == [[0.0, -18.0, 44]] and body["hail"] == []
    spoken = [t for tag, t in said if tag == "STORMS_VOLUME"]
    assert {t.split(" ", 1)[1] for t in spoken} == set(paths)
    # The farm is remembered, once per volume it dropped in.
    mem = ns.read_fixed("KAMA")
    assert len(mem) == 1 and mem[0]["n"] == 4 and (mem[0]["x"], mem[0]["y"]) \
        == (0.0, -18.0)
    # A second run finds nothing new to fetch and says nothing new.
    asked.clear()
    said.clear()
    ns.rotation_pass("KAMA", paths)
    assert asked == [] and not [s for s in said if s[0] == "STORMS_VOLUME"]
    # A TDWR has no Level II.
    ns.rotation_pass("TATL", paths)
    assert asked == []


# --------------------------------------------------------------------------
# TDWRs
# --------------------------------------------------------------------------
def test_the_tdwrs_are_sites_with_their_own_products():
    assert len(nexrad_sites.TDWR_SITES) == 45
    assert all(k in nexrad_sites.SITES for k in nexrad_sites.TDWR_SITES)
    assert nexrad_sites.site3("TATL") == "ATL"
    assert nexrad_sites.resolve("atl") == "TATL"
    # A shared three letters goes to the radar on the feed.
    assert nexrad_sites.resolve("FLL") == "TFLL"
    assert nexrad_sites.resolve("GLD") == "KGLD"
    sp = nexrad_sites.site_product
    assert sp("TATL", "N0B") == "TZ0" and sp("TATL", "N3B") == "TZL"
    assert sp("TATL", "N0G") == "TV0" and sp("TATL", "NVW") == "NVW"
    assert sp("TATL", "N0C") is None and sp("TATL", "TZL") == "TZL"
    assert sp("KFFC", "N0B") == "N0B" and sp("KFFC", "TZL") is None
    for code in nexrad_sites.TDWR_CODES:
        assert code in rn.PRODUCTS and rn.product_style(code)["cmap"]


def test_a_tdwr_velocity_scan_decodes_in_knots():
    d = rn.read_level3(_l3("LAS", "TV0", "20260924_0149"))
    assert d["kind"] == "radial"
    assert d["rng"][-1] == pytest.approx(90.0)      # 48 nm
    # 44.5 m/s is the product's top code; drawn on the knots scale.
    assert float(np.nanmax(np.abs(d["data"]))) <= 44.5 * rn.MS_TO_KT + 0.01


def test_the_panel_says_what_a_tdwr_does_not_make(monkeypatch):
    said = []
    monkeypatch.setattr(rn, "_say", lambda tag, *p: said.append(
        (tag, " ".join(map(str, p)))))
    monkeypatch.setattr(rn, "recent_nexrad_files",
                        lambda *a, **k: pytest.fail("listed a product the "
                                                    "radar does not make"))
    assert rn.panel("TATL", "N0C", 6) == 0
    assert "TDWR" in said[0][1] and "N0C" in said[0][1]
    said.clear()
    assert rn.panel("KFFC", "TZL", 6) == 0
    assert "WSR-88D" in said[0][1]


def test_a_tdwr_tilt_button_loads_its_own_product(monkeypatch):
    asked = []
    monkeypatch.setattr(rn, "_say", lambda *a: None)

    def fake_list(icao, code, n, max_days=4):
        asked.append(code)
        return []
    monkeypatch.setattr(rn, "recent_nexrad_files", fake_list)
    rn.panel("TATL", "N0B", 6)
    rn.panel("TATL", "N3B", 6)
    assert asked == ["TZ0", "TZL"]


# --------------------------------------------------------------------------
# The AWS second opinion
# --------------------------------------------------------------------------
class _Resp:
    def __init__(self, status, text=""):
        self.status_code = status
        self.text = text


def test_aws_lists_a_day_the_thredds_way(monkeypatch):
    pages = [
        "<Key>ATL_TV0_2026_09_24_19_10_05</Key><Key>ATL_TV0_2026_09_24_19_10_"
        "34</Key><NextContinuationToken>abc</NextContinuationToken>",
        "<Key>ATL_TV0_2026_09_24_19_11_34</Key>",
    ]
    seen = []

    def fake_get(url, params=None, timeout=30):
        seen.append(dict(params))
        return _Resp(200, pages[len(seen) - 1])
    monkeypatch.setattr(rn.requests, "get", fake_get)
    got = rn._aws_day_files("TV0", "TATL", "20260924")
    assert [f for f, _u in got] == ["Level3_ATL_TV0_20260924_1910.nids",
                                    "Level3_ATL_TV0_20260924_1911.nids"]
    # Two scans in one minute keep the later.
    assert got[0][1].endswith("/ATL_TV0_2026_09_24_19_10_34")
    assert seen[0]["prefix"] == "ATL_TV0_2026_09_24"
    assert seen[1]["continuation-token"] == "abc"
    assert rn._parse_valid(got[1][0]).minute == 11


def test_an_empty_thredds_day_asks_aws_and_a_dead_one_does_not(monkeypatch):
    monkeypatch.setattr(rn, "_day_files", lambda code, icao, day: [])
    monkeypatch.setattr(rn, "_aws_day_files", lambda code, icao, day: [
        (f"Level3_ATL_TZL_{day}_0100.nids", "u")])
    got = rn.recent_nexrad_files("TATL", "TZL", 2)
    assert len(got) == 2
    asked = []

    def dead(code, icao, day):
        raise rn.FeedUnreachable("HTTP 503")
    monkeypatch.setattr(rn, "_day_files", dead)
    monkeypatch.setattr(rn, "_aws_day_files",
                        lambda *a: asked.append(a) or [])
    with pytest.raises(rn.FeedUnreachable):
        rn.recent_nexrad_files("TATL", "TZL", 2)
    assert not asked
    # And AWS failing is only "nothing there".
    monkeypatch.setattr(rn, "_day_files", lambda code, icao, day: [])

    def boom(*a):
        raise OSError("no route")
    monkeypatch.setattr(rn, "_aws_day_files", boom)
    assert rn.recent_nexrad_files("TATL", "TZL", 2) == []


def test_cod_has_no_tdwr_link():
    import nexrad_tools
    assert nexrad_tools.cod_link("TATL", "N0B") is None
    assert nexrad_tools.cod_link("KFFC", "N0B")


def test_the_zone_and_the_arrivals_start_at_the_circulation():
    """Evan, 2026-09-30: the MDA's ring sat 6 km off U9's centroid while
    the cone started at the centroid. The zone and the arrivals start at
    the cell's circulation -- FrostByte's detection first, then the
    radar's TVS, then its mesocyclone -- and without one, at NST's
    centroid as before."""
    cell = dict(NE_CELL)
    body = {"rot": [{"storm_id": "Q6", "x": 12.0, "y": 21.0, "kind": "rot"}],
            "tvs": [{"storm_id": "Q6", "x": 13.0, "y": 22.0}],
            "mesos": [{"id": "77", "storm_id": "Q6", "x": 14.0, "y": 23.0}]}
    assert ns.circulation(cell, body) == (12.0, 21.0, "fb")
    assert ns.circulation(cell, dict(body, rot=[])) == (13.0, 22.0, "ntv")
    assert ns.circulation(cell, {"mesos": body["mesos"]}) == (14.0, 23.0, "mda")
    # The MDA's own id ties a mesocyclone to its cell when its storm_id
    # is blank.
    loose = {"mesos": [dict(body["mesos"][0], storm_id="")]}
    assert ns.circulation(dict(cell, meso_id="77"), loose) == (14.0, 23.0,
                                                               "mda")
    assert ns.circulation(cell, {"rot": [{"storm_id": "ZZ", "x": 0.0,
                                          "y": 0.0}]}) is None
    assert ns.circulation_text(cell, "mda") == "its mesocyclone (MDA)"
    assert ns.circulation_text(dict(cell, rot={"kind": "rot"}), "fb") \
        == "FrostByte's rotation"
    assert ns.circulation_text(dict(cell, rot={"kind": "tvs"}), "fb") \
        == "FrostByte's TVS"
    z0 = ns.timing_zone(cell)
    z1 = ns.timing_zone(cell, origin=(14.0, 23.0))
    assert z0["axis"][0] == (10.0, 20.0) and z1["axis"][0] == (14.0, 23.0)
    for (a, b), (c, d) in zip(z0["outline"], z1["outline"]):
        assert (c, d) == pytest.approx((a + 4.0, b + 3.0), abs=1e-2)
    # A town on the circulation's path, 10 km right of the centroid's:
    # missed from the centroid, reached from the circulation.
    kmmin = 30.0 * ns.KT_TO_KMMIN
    ux = uy = math.sqrt(0.5)
    rx, ry = uy, -ux
    ox, oy = 10.0 + rx * 10.0, 20.0 + ry * 10.0
    la, lo = ns.xy_to_latlon(35.23, -101.71, ox + ux * kmmin * 30,
                             oy + uy * kmmin * 30)
    lat0, lon0 = 35.23, -101.71
    assert ns.arrivals(cell, lat0, lon0, ["T"], [float(la)], [float(lo)]) == []
    got = ns.arrivals(cell, lat0, lon0, ["T"], [float(la)], [float(lo)],
                      origin=(ox, oy))
    assert [e["name"] for e in got] == ["T"]
    assert got[0]["eta_min"] == pytest.approx(30, abs=0.5)
    assert got[0]["miss_km"] < 0.1
    towns = (["T"], [float(la)], [float(lo)], [9000])
    assert ns.zone_towns(cell, lat0, lon0, towns) == []
    assert [e["name"] for e in ns.zone_towns(cell, lat0, lon0, towns,
                                             origin=(ox, oy))] == ["T"]


def test_a_debris_signature_leads_the_table_and_the_cell_carries_it():
    body = {"cells": [{"id": "A1", "x": 10.0, "y": 10.0, "dbz": 55},
                      {"id": "B2", "x": -30.0, "y": 5.0, "dbz": 60,
                       "tvs": True}],
            "lat": 35.0, "lon": -101.0}
    dets = [{"kind": "tvs", "x": -29.0, "y": 6.0, "dv_kt": 90,
             "tds": False, "tds_cc": None},
            {"kind": "rot", "x": 11.0, "y": 9.0, "dv_kt": 48,
             "tds": True, "tds_cc": 0.61}]
    ns.attach_rotation(body, dets)
    a1 = body["cells"][0]
    assert a1["rot"]["tds"] and a1["rot"]["tds_cc"] == 0.61
    assert body["rot"][0]["storm_id"] == "A1"          # debris first
    assert ns.fb_tds(a1) and ns.fb_tvs(a1)
    assert ns._tvs_cell(a1) == ("TDS FB", 4.0)
    assert ns._tvs_cell(body["cells"][1]) == ("TVS", 3.0)
    assert ns.circulation_text(a1, "fb") == "FrostByte's TDS"
    assert [r[0] for r in ns.table_rows(body)] == ["A1", "B2"]


def test_the_picked_cells_trend_runs_through_the_volumes_it_was_in():
    def vol(minute, cells):
        return {"valid": f"2026-09-30T02:{minute:02d}:00+00:00",
                "cells": cells}
    now = vol(30, [{"id": "U9", "dbz": 58, "dbz_hgt_kft": 10.4, "top_kft": 22,
                    "rot": {"dv_kt": 54, "tds": True}}])
    history = [vol(24, [{"id": "U9", "dbz": 62, "dbz_hgt_kft": 12.0,
                         "top_kft": 25}]),
               vol(18, [{"id": "Q6", "dbz": 50}]),           # U9 not tracked
               vol(12, [{"id": "U9", "dbz": 64, "dbz_hgt_kft": 18.5,
                         "top_kft": 40, "posh": 70,
                         "rot": {"dv_kt": 58}}])]
    rows = ns.cell_trend("U9", now, history)
    assert [r["min"] for r in rows] == [-18.0, -6.0, 0.0]
    assert [r["dbz"] for r in rows] == [64, 62, 58]
    assert [r["dv"] for r in rows] == [58, None, 54]
    assert [r["posh"] for r in rows] == [70, None, None]
    assert rows[-1]["tds"] and not rows[0]["tds"]
    assert ns.cell_trend("ZZ", now, history) == []
    assert ns.cell_trend("U9", None, history) == []


def test_a_mesocyclone_must_hold_two_volumes_to_earn_a_zone():
    """Evan, 2026-10-01: a rank-5 NMD ring on a KTLX cell for ONE volume
    drew a timing zone -- "there's no tornado or spin there". A
    mesocyclone or FrostByte's rotation is corroborated only when the same
    storm rotated on an earlier volume within PERSIST_MIN: by NST id, or
    within PERSIST_KM of where this cell was then. A TVS or debris counts
    at once; a quiet cell never does."""
    now = {"valid": "2026-10-01T06:42:42+00:00",
           "cells": [{"id": "K3", "x": 9.5, "y": 155.25, "past": [[6.5,
                      151.75]], "meso_rank": 5, "meso_id": "568"}]}
    k3 = now["cells"][0]
    assert ns.rotating(k3)
    assert not ns.corroborated(k3, now)                 # no history at all
    quiet = {"valid": "2026-10-01T06:35:48+00:00",
             "cells": [{"id": "K3", "x": 6.5, "y": 151.75}]}
    assert not ns.corroborated(k3, now, [quiet])        # was quiet before
    held = {"valid": "2026-10-01T06:35:48+00:00",
            "cells": [{"id": "K3", "x": 6.5, "y": 151.75, "meso_rank": 4}]}
    assert ns.corroborated(k3, now, [held])
    # The gate looks through every volume in reach (newest first): a
    # quiet newer one does not hide an older one that held.
    assert ns.corroborated(k3, now, [quiet, held])
    # Re-labelled by NST: the same spot under another id still counts...
    relabel = {"valid": "2026-10-01T06:35:48+00:00",
               "cells": [{"id": "Q1", "x": 7.0, "y": 150.0, "meso_rank": 4}]}
    assert ns.corroborated(k3, now, [relabel])
    # ...a rotating cell 30 km away does not.
    other = {"valid": "2026-10-01T06:35:48+00:00",
             "cells": [{"id": "Q1", "x": 36.0, "y": 150.0, "meso_rank": 4}]}
    assert not ns.corroborated(k3, now, [other])
    # Too long ago is no corroboration either.
    stale = dict(held, valid="2026-10-01T06:20:00+00:00")
    assert not ns.corroborated(k3, now, [stale])
    # A TVS or debris is a zone the moment it shows.
    assert ns.corroborated(dict(k3, tvs=True), now)
    assert ns.corroborated(dict(k3, rot={"kind": "tvs", "dv_kt": 80}), now)
    assert ns.corroborated(dict(k3, meso_rank=None,
                                rot={"kind": "rot", "dv_kt": 50, "tds": True}),
                           now)
    # FrostByte's rotation alone is held to the same bar.
    r = dict(k3, meso_rank=None, rot={"kind": "rot", "dv_kt": 50})
    assert not ns.corroborated(r, now) and ns.corroborated(r, now, [held])
    assert not ns.corroborated({"id": "Z0", "x": 0.0, "y": 0.0}, now, [held])


def test_threats_are_the_saved_places_inside_a_rotating_cells_zone():
    """A rotating cell whose timing zone (from its circulation) covers a
    saved place is a threat to it, with the ETA; a quiet cell is none; a
    place off the zone is none; debris outranks a TVS at equal ETA; and
    rotation short of a TVS needs the volume before to back it."""
    lat0, lon0 = 35.23, -101.71
    kmmin = 30.0 * ns.KT_TO_KMMIN
    ux = uy = math.sqrt(0.5)
    body = {"lat": lat0, "lon": lon0, "valid": "2026-09-30T01:22:00+00:00",
            "cells": [dict(NE_CELL, rot={"kind": "rot", "dv_kt": 48}),
                      {"id": "Z9", "x": -40.0, "y": -40.0, "dir_from": 225.0,
                       "spd_kt": 30.0},
                      {"id": "T1", "x": 12.0, "y": 22.0, "dir_from": 225.0,
                       "spd_kt": 30.0, "rot": {"kind": "tvs", "dv_kt": 80,
                                               "tds": True}}],
            "rot": [{"storm_id": "Q6", "x": 12.0, "y": 22.0, "kind": "rot"}]}
    before = {"valid": "2026-09-30T01:16:00+00:00",
              "cells": [dict(NE_CELL, x=6.0, y=16.0,
                             rot={"kind": "rot", "dv_kt": 44})]}

    def place(x, y):
        la, lo = ns.xy_to_latlon(lat0, lon0, x, y)
        return float(la), float(lo)
    ahead = place(12.0 + ux * kmmin * 30, 22.0 + uy * kmmin * 30)
    aside = place(12.0 + ux * kmmin * 30 + 30.0, 22.0 + uy * kmmin * 30)
    got = ns.threats(body, [("Home", *ahead), ("Cabin", *aside)],
                     history=[before])
    assert [(t["place"], t["cell"], t["kind"]) for t in got] == [
        ("Home", "T1", "tds"), ("Home", "Q6", "rot")]
    assert got[0]["eta_min"] == pytest.approx(30, abs=1.5)
    assert datetime.fromisoformat(got[0]["at"]).strftime("%H:%MZ") == "01:52Z"
    # Without the volume before, Q6's one-volume rotation is no threat
    # yet; T1's debris is.
    assert [t["cell"] for t in ns.threats(body, [("Home", *ahead)])] == ["T1"]
    assert ns.threats(body, []) == []
    assert ns.threats({"cells": body["cells"]}, [("Home", *ahead)]) == []
    ns.attach_threats(body, [("Home", *ahead)], history=[before])
    assert [t["cell"] for t in body["threats"]] == ["T1", "Q6"]
    assert ns.threat_kind({"meso_rank": 3}) == "meso"
    assert ns.threat_kind({"tvs": True}) == "tvs"
    assert ns.threat_kind({"dbz": 60}) is None


def test_the_hail_swath_comes_off_the_cached_column_products(tmp_path):
    """MESH from the column npz beside a volume, ¾ in and up, one point a
    km bin, biggest first; nothing without the cache."""
    import numpy as np
    import nexrad_l2
    import nexrad_l2_analysis as A
    path = str(tmp_path / "KAMA20260930_020000")
    open(path, "wb").close()
    vol = nexrad_l2.Volume(path=path)
    assert ns.hail_points(vol) == []
    naz, ngate = 360, 40
    mesh = np.full((naz, ngate), np.nan, np.float32)
    mesh[90, 20] = 1.5           # due east, 10 km out
    mesh[90, 21] = 2.2           # same km bin: the bigger stays
    mesh[180, 30] = 0.8          # due south, 15 km
    mesh[0, 10] = 0.3            # too small
    A._save_columns(path + ".col3_4000_7000.npz", {"MESH": mesh},
                    np.arange(ngate + 1) * A.COLUMN_KM, None, 5)
    pts = ns.hail_points(vol)
    assert [round(p[2], 1) for p in pts] == [2.2, 0.8]
    x, y, _s = pts[0]
    assert x == pytest.approx(10.75, abs=0.3) and abs(y) < 0.2
    x, y, _s = pts[1]
    assert abs(x) < 0.3 and y == pytest.approx(-15.25, abs=0.3)
