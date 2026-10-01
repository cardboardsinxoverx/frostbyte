"""The storm attributes on the NEXRAD pane: the icons over the scan, the
sortable cell table beside it, the picked cell's arrivals, and Save.

Built from the saved KTLX volume of 2022-05-03 00:52Z (engine/testdata/
level3; see engine/test_nexrad_storms.py) -- the Seminole, OK storm, K2.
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
from datetime import datetime, timedelta
import os

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import fb_nexrad_view as nv                                     # noqa: E402
import nexrad_storms as ns                                      # noqa: E402
from fb_nexrad_storms_gui import StormPanel                     # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

DATA = os.path.join(_fb_root, "engine", "testdata", "level3")
STAMP = "20220503_0052"
_kept = []


@pytest.fixture(scope="module", autouse=True)
def _quiet():
    yield
    for w in _kept:
        try:
            if hasattr(w, "stop_playback"):
                w.stop_playback()
                w._auto_timer.stop()
            w.hide()
        except RuntimeError:
            pass
    app.processEvents()


@pytest.fixture(scope="module")
def vol():
    parts = {c: ns.decode(os.path.join(DATA, f"Level3_TLX_{c}_{STAMP}.nids"))
             for c in ("NST", "NMD", "NHI", "NTV")}
    return ns.volume(parts, 35.333, -97.278, icao="KTLX")


@pytest.fixture()
def frame(tmp_path):
    """A 1200 px panel frame over a 300 km window: 0.5 km a pixel, the
    radar at (600, 600)."""
    path = tmp_path / f"ktlx_n0b_{STAMP}_w_r300_vcp_L.png"
    img = QImage(1200, 1300, QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    assert img.save(str(path))
    return str(path)


def _col(name):
    return ns.TABLE_COLUMNS.index(name)


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------
def test_the_table_lists_the_worst_cells_first(vol):
    p = StormPanel()
    _kept.append(p)
    p.set_volume(vol)
    t = p.table
    assert t.rowCount() == 22
    assert [t.item(r, 0).text() for r in range(3)] == ["K2", "R4", "N5"]
    assert t.item(0, _col("TVS")).text() == "TVS"
    assert "KTLX volume 00:52Z" in p._head.text()
    assert "22 cells" in p._head.text()


def test_columns_sort_as_numbers_with_blanks_last_both_ways(vol):
    p = StormPanel()
    _kept.append(p)
    p.set_volume(vol)
    t = p.table
    c = _col("Meso")
    for order in (Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder):
        t.sortByColumn(c, order)
        texts = [t.item(r, c).text() for r in range(t.rowCount())]
        n = sum(1 for x in texts if x != "—")
        assert n and all(x != "—" for x in texts[:n]), (order, texts)
        assert all(x == "—" for x in texts[n:])
    t.sortByColumn(_col("dBZ max"), Qt.SortOrder.DescendingOrder)
    dbz = [int(t.item(r, _col("dBZ max")).text()) for r in range(5)]
    assert dbz == sorted(dbz, reverse=True) and dbz[0] == 64


def test_the_pick_and_the_readers_sort_survive_a_new_volume(vol):
    p = StormPanel()
    _kept.append(p)
    picked = []
    p.on_select = picked.append
    p.set_volume(vol)
    p.table.horizontalHeader().sectionClicked.emit(_col("Hgt kft"))
    p.table.sortByColumn(_col("Hgt kft"), Qt.SortOrder.DescendingOrder)
    assert p.select("R4") and p.selected() == "R4" and picked[-1] == "R4"
    again = json.loads(json.dumps(vol))          # the next volume, same IDs
    p.set_volume(again)
    assert p.selected() == "R4"
    hgt = [float(p.table.item(r, _col("Hgt kft")).text())
           for r in range(p.table.rowCount())
           if p.table.item(r, _col("Hgt kft")).text() != "—"]
    assert hgt == sorted(hgt, reverse=True)
    # A volume without the cell drops the pick.
    later = json.loads(json.dumps(vol))
    later["cells"] = [c for c in later["cells"] if c["id"] != "R4"]
    p.set_volume(later)
    assert p.selected() is None


def test_the_arrivals_name_the_saved_places_and_the_towns(vol):
    p = StormPanel()
    _kept.append(p)
    p.set_volume(vol)
    k2 = next(c for c in vol["cells"] if c["id"] == "K2")
    # A saved place 10 km along K2's track -- from its circulation, the
    # radar's TVS, which is what the arrivals are timed from -- and one
    # well off it.
    import math
    tx, ty, src = ns.circulation(k2, vol)
    assert src == "ntv"
    b = math.radians((k2["dir_from"] + 180) % 360)
    la, lo = ns.xy_to_latlon(35.333, -97.278, tx + 10 * math.sin(b),
                             ty + 10 * math.cos(b))
    fa, fo = ns.xy_to_latlon(35.333, -97.278, k2["x"] - 60, k2["y"] + 60)
    text = p.arrivals_html("K2", saved=[("Home", float(la), float(lo)),
                                        ("Cabin", float(fa), float(fo))])
    assert "Cell K2" in text and "252° 23 kt" in text
    import html
    assert ("timed from the radar's TVS, 4 km off the cell's centroid"
            in html.unescape(text))
    assert "Home — in 14 min (01:06Z)" in text
    assert "Cabin — not in its path this hour" in text
    if p.towns():
        assert "Seminole" in text
    assert "a new cell" in p.arrivals_html("A6", saved=[])
    assert "Pick a cell" in p.arrivals_html(None)


# --------------------------------------------------------------------------
# The icons
# --------------------------------------------------------------------------
def _painted(layer, w=1200, h=1300):
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    p = QPainter(img)
    nv.paint_storms(p, layer, (1.0, 0.0, 0.0, float(w), float(h)))
    p.end()
    return img


def test_the_icons_land_where_the_radar_put_them(vol, frame):
    layer = nv.storm_layer(vol, frame, 1200, selected="K2")
    assert layer["geo"] == pytest.approx((0.5, 600.0, 600.0))
    img = _painted(layer)
    # MDA 924 (K2's) at (48.75, -13.75) km -> px (697.5, 627.5), with its
    # TVS flag: a filled red triangle at its middle, the yellow ring round it.
    # (Sampled below the middle: K2's own marker is drawn over the top.)
    mid = QColor(img.pixel(697, 631))
    assert mid.red() > 200 and mid.green() < 80, mid.name()
    ring = [QColor(img.pixel(697 + dx, 628)) for dx in range(6, 10)]
    assert any(c.red() > 200 and c.green() > 180 and c.blue() < 80
               for c in ring), [c.name() for c in ring]
    # K2's marker, its forecast "+" 15 minutes on at (59, -9) km -> (718, 618).
    fc = QColor(img.pixel(718, 618))
    assert fc.blue() > 200 and fc.green() > 150, fc.name()
    # The picked cell is ringed.
    pick = [QColor(img.pixel(697 + 13, 624 + dy)) for dy in range(-1, 2)]
    assert any(c.red() > 200 and c.blue() > 180 for c in pick)
    # Nothing is drawn without a layer.
    assert _painted(None).pixel(697, 628) == QColor("#000000").rgb()


def test_a_frame_without_its_window_gets_no_storms(vol, tmp_path):
    assert nv.storm_layer(vol, str(tmp_path / "old_frame.png"), 1200) is None
    assert nv.storm_layer(None, str(tmp_path / "x_r300.png"), 1200) is None


def test_hover_finds_the_cell_and_says_what_it_is(vol, frame):
    layer = nv.storm_layer(vol, frame, 1200)
    pl = (1.0, 0.0, 0.0, 1200.0, 1300.0)
    c = nv.storm_at(layer, pl, QPointF(697.0, 626.0))
    assert c is not None and c["id"] == "K2"
    assert nv.storm_at(layer, pl, QPointF(5.0, 5.0)) is None
    tip = nv.storm_tip(c)
    assert "Cell K2" in tip and "TVS" in tip and "64 dBZ" in tip
    assert "strength rank 9L" in tip and "severe 90%" in tip


# --------------------------------------------------------------------------
# The pane
# --------------------------------------------------------------------------
def _viewer():
    import frostbyte_gui
    v = frostbyte_gui.NexradSiteViewer()
    _kept.append(v)
    v.resize(1400, 800)
    return v


def _write_volume(tmp_path, vol):
    path = tmp_path / f"ktlx_storms_{STAMP}_v{ns.VERSION}.json"
    path.write_text(json.dumps(vol))
    return str(path)


def test_the_pane_puts_each_scans_volume_over_it(vol, frame, tmp_path):
    v = _viewer()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    assert v._img.storms() is None and v.storm_panel().isHidden()
    v.set_storms_enabled(True)
    assert not v.storm_panel().isHidden()
    assert v._img.storms() is None           # no volume yet
    assert "loading" in v.storm_panel()._head.text()
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00",
                          _write_volume(tmp_path, vol))])
    layer = v._img.storms()
    assert layer is not None and layer["geo"][0] == pytest.approx(0.5)
    assert v.storm_panel().table.rowCount() == 22
    # Picking a cell rings it on the map.
    v.storm_panel().select("K2")
    assert v._img.storms()["sel"] == "K2"
    # The volume that goes with a scan: at or before it, not too old.
    assert v.storm_volume_at("2022-05-03T00:57:00+00:00") is not None
    assert v.storm_volume_at("2022-05-03T01:10:00+00:00") is None
    assert v.storm_volume_at("2022-05-03T00:40:00+00:00") is None
    v.set_storms_enabled(False)
    assert v._img.storms() is None and v.storm_panel().isHidden()


def test_a_scan_with_no_volume_says_so(vol, frame, tmp_path):
    v = _viewer()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.set_storms_enabled(True)
    v.add_frames([("2022-05-03T02:00:00+00:00", frame)])
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00",
                          _write_volume(tmp_path, vol))])
    assert v._img.storms() is None
    assert "no storm-tracking volume" in v.storm_panel()._head.text()
    v.show_storm_problem("no storm-tracking (NST) files for KTLX")
    assert "NST" in v.storm_panel()._head.text()
    v.clear_storms()
    assert v.storm_volume_at("2022-05-03T00:52:31+00:00") is None


def test_save_carries_the_storms(vol, frame, tmp_path):
    v = _viewer()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.set_storms_enabled(True)
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00",
                          _write_volume(tmp_path, vol))])
    plan = v.export_plan(current=True)
    (cell,) = plan["frames"][0]["cells"]
    assert cell["storms"]["valid"].startswith("2022-05-03T00:52")
    img = nv.frame_image(plan["frames"][0], plan["size"])
    assert img is not None and not img.isNull()
    # Off, a saved frame has none.
    v.set_storms_enabled(False)
    assert "storms" not in v.export_plan(current=True)["frames"][0]["cells"][0]


# --------------------------------------------------------------------------
# The forecast timing zone, FrostByte's TVS and its trail (Evan, 2026-09-29:
# "a forecast timing zone and a TVS icon to track supercells")
# --------------------------------------------------------------------------
def _with_fb(vol, dets):
    body = json.loads(json.dumps(vol))
    return ns.attach_rotation(body, dets)


def test_rotating_cells_and_the_pick_get_timing_zones(vol, frame):
    layer = nv.storm_layer(vol, frame, 1200, selected="R4")
    zones = {z["id"]: z for z in layer["zones"]}
    # K2 carries the radar's TVS; every zone is a rotating cell or the pick.
    assert zones["K2"]["kind"] == "tvs"
    assert zones["R4"]["pick"]
    cells = {c["id"]: c for c in vol["cells"]}
    for cid, z in zones.items():
        assert ns.rotating(cells[cid]) or cid == "R4", cid
        assert [t["min"] for t in z["ticks"]] == [15, 30, 45, 60]
    assert [datetime.fromisoformat(t["at"]).strftime("%H:%MZ")
            for t in zones["K2"]["ticks"]][0] == "01:07Z"
    # Nothing turns a quiet cell into one: no pick, no zone for it.
    quiet = [c["id"] for c in vol["cells"] if not ns.rotating(c)
             and ns.motion(c) is not None]
    plain = {z["id"] for z in nv.storm_layer(vol, frame, 1200)["zones"]}
    assert quiet and not plain & set(quiet)


def test_a_one_volume_mesocyclone_draws_no_zone(vol, frame):
    """Evan, 2026-10-01, a KTLX cell with a rank-5 NMD ring for one
    volume and a yellow cone off it: "there's no tornado or spin there".
    A mesocyclone's zone waits for the volume before to agree; picked, the
    cell still gets its cone, but the pick's blue, not rotation's yellow.
    A TVS storm's zone never waits."""
    # Every mesocyclone in the outbreak volume carries a TVS: give a quiet
    # moving cell the MDA's rank-5 ring and nothing else, KTLX K3's case.
    vol = json.loads(json.dumps(vol))
    cells = {c["id"]: c for c in vol["cells"]}
    cid = next(c["id"] for c in vol["cells"]
               if not ns.rotating(c) and ns.motion(c) is not None)
    cells[cid].update(meso_rank=5, meso_low=False, meso_id="568")
    alone = nv.storm_layer(vol, frame, 1200)
    assert cid not in {z["id"] for z in alone["zones"]}
    assert "K2" in {z["id"] for z in alone["zones"]}        # the TVS storm
    picked = {z["id"]: z for z in
              nv.storm_layer(vol, frame, 1200, selected=cid)["zones"]}
    assert picked[cid]["pick"] and picked[cid]["kind"] == "pick"
    # The volume before, with the same storm rotating: yellow.
    t0 = datetime.fromisoformat(vol["valid"])
    before = {"valid": (t0 - timedelta(minutes=6)).isoformat(),
              "cells": [{"id": cid, "x": cells[cid]["x"] - 2.0,
                         "y": cells[cid]["y"] - 2.0, "meso_rank": 3}]}
    held = {z["id"]: z for z in
            nv.storm_layer(vol, frame, 1200, history=[before])["zones"]}
    assert held[cid]["kind"] == "meso" and not held[cid]["pick"]
    # A quiet volume before is no corroboration.
    quiet = dict(before, cells=[{"id": cid, "x": 0.0, "y": 0.0}])
    assert cid not in {z["id"] for z in
                       nv.storm_layer(vol, frame, 1200,
                                      history=[quiet])["zones"]}


def test_a_zone_is_rims_only(vol, frame):
    """No fill: the echoes under a zone keep the colors they are read by
    (Evan, the same evening, on the warning polygons)."""
    layer = nv.storm_layer(vol, frame, 1200)
    only_zone = dict(layer, cells=[], mesos=[], tvs=[], rot=[], trails={})
    k2 = next(z for z in layer["zones"] if z["id"] == "K2")
    img = _painted(only_zone)
    # Inside the cone, halfway between the axis and the rim at 30 min:
    # untouched black. On its rim: orange.
    # Between the 15- and 30-minute slices, halfway from the axis to the
    # right-hand rim: on no line at all.
    t1, t2 = k2["ticks"][0], k2["ticks"][1]
    mx = (t1["a"][0] + 3 * t1["b"][0] + t2["a"][0] + 3 * t2["b"][0]) / 8
    my = (t1["a"][1] + 3 * t1["b"][1] + t2["a"][1] + 3 * t2["b"][1]) / 8
    inside = QColor(img.pixel(int(600 + mx / 0.5), int(600 - my / 0.5)))
    assert inside.name() == "#000000", inside.name()
    ox, oy = k2["outline"][14]
    got = [QColor(img.pixel(int(600 + ox / 0.5) + dx, int(600 - oy / 0.5) + dy))
           for dx in (-1, 0, 1) for dy in (-1, 0, 1)]
    assert any(c.red() > 200 and 100 < c.green() < 190 and c.blue() < 90
               for c in got), [c.name() for c in got]


def test_frostbytes_tvs_is_drawn_trailed_and_answers_for_its_cell(vol,
                                                                  frame):
    k2 = next(c for c in vol["cells"] if c["id"] == "K2")
    here = {"kind": "tvs", "x": k2["x"] + 2.0, "y": k2["y"] - 1.0,
            "dv_kt": 84, "low_dv_kt": 66, "tilts": 4, "base_kft": 1.1,
            "top_kft": 7.9, "etvs": False}
    body = _with_fb(vol, [here])
    # Two earlier volumes, the TVS behind it along K2's track.
    hist = []
    for k, back in enumerate((5, 10), start=1):
        old = _with_fb(vol, [dict(here, x=here["x"] - 2.0 * k,
                                  y=here["y"] - 0.7 * k)])
        # Only FrostByte's TVS back then: the radar's would be on the trail
        # too, and nearer.
        old["tvs"] = []
        for m in old["mesos"]:
            m["tvs"] = False
        old["valid"] = (datetime.fromisoformat(vol["valid"])
                        - timedelta(minutes=back)).isoformat()
        hist.append(old)
    layer = nv.storm_layer(body, frame, 1200, history=hist)
    assert layer["trails"]["K2"] == [(here["x"] - 2.0, here["y"] - 0.7),
                                     (here["x"] - 4.0, here["y"] - 1.4)]
    img = _painted(dict(layer, zones=[]))
    px, py = 600 + here["x"] / 0.5, 600 - here["y"] / 0.5
    # The triangle's lower half (its top is under K2's own marker, drawn
    # last): red.
    tri = [QColor(img.pixel(int(px) + dx, int(py) + dy))
           for dx in (-1, 0, 1) for dy in (3, 4, 5)]
    assert any(c.red() > 200 and c.green() < 80 for c in tri), \
        [c.name() for c in tri]
    # A trail dot ten minutes back.
    tx, ty = 600 + (here["x"] - 4.0) / 0.5, 600 - (here["y"] - 1.4) / 0.5
    dot = QColor(img.pixel(int(round(tx)), int(round(ty))))
    assert dot.red() > 200 and dot.green() < 80, dot.name()
    pl = (1.0, 0.0, 0.0, 1200.0, 1300.0)
    c = nv.storm_at(layer, pl, QPointF(px, py + 1))
    assert c is not None and c["id"] == "K2"
    tip = nv.storm_tip(c)
    assert "FrostByte TVS: ΔV 84 kt" in tip and "4 tilts" in tip
    # The table says so too.
    p = StormPanel()
    _kept.append(p)
    p.set_volume(body)
    row = next(r for r in range(p.table.rowCount())
               if p.table.item(r, 0).text() == "K2")
    assert p.table.item(row, _col("TVS")).text() == "TVS"   # the radar's


def test_a_click_on_a_cell_picks_it_and_brings_up_its_zone(vol, frame,
                                                           tmp_path):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtTest import QTest
    v = _viewer()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    v.set_storms_enabled(True)
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00",
                          _write_volume(tmp_path, vol))])
    v.show()
    app.processEvents()
    img = v._img
    r4 = next(c for c in vol["cells"] if c["id"] == "R4")
    q = nv._storm_xy(img.storms(), img._placement(), r4["x"], r4["y"])
    QTest.mouseClick(img, Qt.MouseButton.LeftButton, pos=QPoint(
        int(round(q.x())), int(round(q.y()))))
    assert v.storm_panel().selected() == "R4"
    assert any(z["id"] == "R4" and z["pick"] for z in img.storms()["zones"])


def test_a_volume_spoken_again_is_read_again(vol, frame, tmp_path):
    """The lane's Level II pass rewrites a volume with FrostByte's TVSs and
    says its path again: the pane must not keep the first reading."""
    v = _viewer()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    v.set_storms_enabled(True)
    path = _write_volume(tmp_path, vol)
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00", path)])
    assert not v._img.storms()["rot"]
    k2 = next(c for c in vol["cells"] if c["id"] == "K2")
    with open(path, "w") as f:
        json.dump(_with_fb(vol, [{"kind": "tvs", "x": k2["x"], "y": k2["y"],
                                  "dv_kt": 80}]), f)
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00", path)])
    assert [d["storm_id"] for d in v._img.storms()["rot"]] == ["K2"]


def test_a_zone_starts_at_the_cells_circulation(vol, frame):
    """K2 carries the radar's TVS 3.5 km from its centroid: its cone and
    the towns in it start there (Evan, 2026-09-30, on the MDA ring 6 km
    off U9's cone). A cell with no circulation starts at NST's centroid."""
    layer = nv.storm_layer(vol, frame, 1200, selected="R4")
    zones = {z["id"]: z for z in layer["zones"]}
    tvs = next(t for t in vol["tvs"] if t["storm_id"] == "K2")
    cells = {c["id"]: c for c in vol["cells"]}
    assert (tvs["x"], tvs["y"]) != (cells["K2"]["x"], cells["K2"]["y"])
    assert zones["K2"]["origin"] == "ntv"
    assert tuple(zones["K2"]["axis"][0]) == (tvs["x"], tvs["y"])
    quiet = next(c for c in vol["cells"] if ns.motion(c) is not None
                 and ns.circulation(c, vol) is None)
    plain = {z["id"]: z for z in nv.storm_layer(vol, frame, 1200,
                                                selected=quiet["id"])["zones"]}
    assert plain[quiet["id"]]["origin"] == "cell"
    assert tuple(plain[quiet["id"]]["axis"][0]) == (quiet["x"], quiet["y"])


# --------------------------------------------------------------------------
# The key
# --------------------------------------------------------------------------
def test_the_key_draws_every_symbol_and_its_x_hides_it():
    """Every row of the key puts ink in its symbol column; the ✕ hides it
    and tells its owner; the viewer's 🔑 shows it beside the strip."""
    from PyQt6.QtCore import QPoint
    from PyQt6.QtTest import QTest
    from fb_nexrad_storms_gui import KEY_ROWS, StormKey, draw_key_symbol
    for kind, _text in KEY_ROWS:
        img = QImage(60, 40, QImage.Format.Format_RGB32)
        img.fill(QColor("#000000"))
        p = QPainter(img)
        draw_key_symbol(p, kind, QPointF(30.0, 20.0))
        p.end()
        inked = any(QColor(img.pixel(x, y)).name() != "#000000"
                    for x in range(16, 45) for y in range(6, 35))
        assert inked, kind
    hidden = []
    key = StormKey(on_hide=lambda: hidden.append(True))
    _kept.append(key)
    key.show()
    QTest.mouseClick(key, Qt.MouseButton.LeftButton,
                     pos=key.close_rect().center().toPoint())
    assert key.isHidden() and hidden == [True]
    import frostbyte_gui
    v = frostbyte_gui.NexradSiteViewer()
    _kept.append(v)
    v.resize(900, 700)
    v.show()
    assert not v.key_visible()
    v.set_key_visible(True)
    assert v.key_visible()
    assert v._key.x() >= v._tools.x() + v._tools.width()
    assert v._key.y() == v._tools.y()
    v._key.on_hide()
    v.set_key_visible(False)
    assert not v.key_visible()


def test_the_pane_paints_a_frames_storms_from_a_sprite(vol, frame):
    """A loop replays the same layers: each is drawn once per view into a
    pixmap and blitted after that, pixel for pixel what paint_storms
    draws; another pick is another sprite; the budget bounds it."""
    layer = nv.storm_layer(vol, frame, 1200, selected="R4")
    pl = (1.0, 0.0, 0.0, 1200.0, 1300.0)
    direct = _painted(layer)

    def cached():
        img = QImage(1200, 1300, QImage.Format.Format_RGB32)
        img.fill(QColor("#000000"))
        p = QPainter(img)
        nv.paint_storms_cached(p, layer, pl, 1200, 1300)
        p.end()
        return img
    nv._SPRITES.clear()
    nv._SPRITE_BYTES[0] = 0
    first = cached()
    n, nbytes = nv.storm_sprites()
    assert n == 1 and nbytes == 1200 * 1300 * 4
    assert cached() == first and nv.storm_sprites()[0] == 1
    # Same ink as drawing straight to the pane (a premultiplied blit can
    # differ by a rounding step on the anti-aliased edges).
    diff = 0
    for x in range(0, 1200, 7):
        for y in range(0, 1300, 7):
            a, b = QColor(direct.pixel(x, y)), QColor(first.pixel(x, y))
            if max(abs(a.red() - b.red()), abs(a.green() - b.green()),
                   abs(a.blue() - b.blue())) > 8:
                diff += 1
    assert diff == 0, diff
    other = nv.storm_layer(vol, frame, 1200, selected="K2")
    img = QImage(1200, 1300, QImage.Format.Format_RGB32)
    p = QPainter(img)
    nv.paint_storms_cached(p, other, pl, 1200, 1300)
    p.end()
    assert nv.storm_sprites()[0] == 2
    old = nv.STORM_SPRITE_BUDGET
    try:
        nv.STORM_SPRITE_BUDGET = 1200 * 1300 * 4 + 1
        p = QPainter(img)
        nv.paint_storms_cached(p, nv.storm_layer(vol, frame, 1200), pl,
                               1200, 1300)
        p.end()
        assert nv.storm_sprites()[0] == 1
    finally:
        nv.STORM_SPRITE_BUDGET = old


def test_a_debris_signature_wears_a_black_ball_and_says_so(vol, frame):
    body = json.loads(json.dumps(vol))
    k2 = next(c for c in body["cells"] if c["id"] == "K2")
    body["rot"] = [{"kind": "rot", "x": k2["x"] + 6.0, "y": k2["y"],
                    "dv_kt": 48, "low_dv_kt": 48, "tilts": 3,
                    "base_kft": 0.9, "top_kft": 2.1, "etvs": False,
                    "tds": True, "tds_cc": 0.58, "storm_id": "K2"}]
    k2["rot"] = {k: body["rot"][0][k] for k in ("kind", "dv_kt", "low_dv_kt",
                                                "tilts", "base_kft",
                                                "top_kft", "etvs", "tds",
                                                "tds_cc")}
    layer = nv.storm_layer(body, frame, 1200)
    only = dict(layer, cells=[], mesos=[], tvs=[], zones=[], trails={})
    img = _painted(only)
    cx, cy = 600 + (k2["x"] + 6.0) / 0.5, 600 - k2["y"] / 0.5
    # Red triangle around, black ball in the middle.
    mid = QColor(img.pixel(int(cx), int(cy) - 1))
    assert mid.red() < 40 and mid.green() < 40 and mid.blue() < 40, mid.name()
    rim = QColor(img.pixel(int(cx) - 6, int(cy) - 3))
    assert rim.red() > 180 and rim.green() < 90, rim.name()
    assert "TDS" in nv.storm_tip(k2) and "tornado on the ground" in \
        nv.storm_tip(k2)
    p = StormPanel()
    _kept.append(p)
    p.set_volume(body)
    import html
    text = html.unescape(p.arrivals_html("K2", saved=[]))
    assert "FrostByte TDS" in text and "debris lofted" in text \
        and "CC 0.58" in text
    assert "timed from FrostByte's TDS" in text


def test_the_panel_draws_the_picked_cells_trends(vol):
    """A pick with two or more volumes behind it gets sparklines: the
    lanes with values, the latest value written out; no pick, no strip."""
    from fb_nexrad_storms_gui import CellTrends
    p = StormPanel()
    _kept.append(p)
    p.resize(360, 600)
    p.show()
    older = json.loads(json.dumps(vol))
    older["valid"] = "2022-05-03T00:46:00+00:00"
    for c in older["cells"]:
        if c["id"] == "K2":
            c["dbz"] = c["dbz"] - 8
            c["top_kft"] = (c.get("top_kft") or 30) - 5
    p.set_volume(vol, history=[older])
    assert p.trends.isHidden()
    p.select("K2")
    assert not p.trends.isHidden()
    assert "dbz" in p.trends.lanes() and "hgt" in p.trends.lanes()
    img = QImage(p.trends.width(), p.trends.height(),
                 QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    p.trends.render(img)
    inked = sum(1 for x in range(0, img.width(), 5)
                for y in range(0, img.height(), 3)
                if QColor(img.pixel(x, y)).name() not in ("#000000",
                                                          "#05080b"))
    assert inked > 40
    # The same volume with no history: nothing to trend.
    p.set_volume(older, history=[])
    p.select("K2")
    assert p.trends.isHidden()
    t = CellTrends()
    t.set_trend("X", [])
    assert t.isHidden()


def test_the_probe_tool_reads_a_click_and_puts_its_readout_in_the_pane(frame):
    """⌖ armed: a click on the pane hands the frame point over (a drag
    still pans); the readout sits inside the pane where the click was,
    a row a tilt, a column a moment; ⌖ again takes it down."""
    from PyQt6.QtCore import QPoint
    from PyQt6.QtTest import QTest
    from fb_nexrad_tools_gui import ProbePanel
    import frostbyte_gui
    v = frostbyte_gui.NexradSiteViewer()
    _kept.append(v)
    v.resize(900, 700)
    v.show()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    app.processEvents()
    got = []
    v.arm_probe(lambda at, pos: got.append((at, pos)))
    assert v.probe_armed()
    img = v._img
    QTest.mouseClick(img, Qt.MouseButton.LeftButton,
                     pos=QPoint(img.width() // 2, img.height() // 2))
    assert len(got) == 1
    at, pos = got[0]
    assert 0.0 <= at[0] <= 1.0 and 0.0 <= at[1] <= 1.0
    rows = [{"tilt": 0.5, "el": 1, "h_kft": 1.2, "t": None,
             "vals": {"REF": 52.5, "VEL": -41.0, "SW": 9.0, "ZDR": 1.4,
                      "RHO": 0.97, "KDP": None}},
            {"tilt": 0.9, "el": 3, "h_kft": 2.0, "t": None,
             "vals": {"REF": 48.0, "VEL": "RF", "SW": "RF", "ZDR": 2.6,
                      "RHO": 0.61, "KDP": 1.1}}]
    v.show_probe(pos, "KTLX · 234° / 31.0 km", rows,
                 ["REF", "VEL", "SW", "ZDR", "RHO", "KDP"])
    pn = v.probe_panel()
    assert isinstance(pn, ProbePanel) and not pn.isHidden()
    assert pn.rows() == rows
    assert pn.x() >= 0 and pn.y() >= 0
    assert pn.x() + pn.width() <= img.width()
    assert pn.y() + pn.height() <= img.height()
    shot = QImage(pn.width(), pn.height(), QImage.Format.Format_RGB32)
    shot.fill(QColor("#000000"))
    pn.render(shot)
    inked = sum(1 for x in range(0, shot.width(), 4)
                for y in range(0, shot.height(), 3)
                if QColor(shot.pixel(x, y)).name() != "#000000")
    assert inked > 100
    v.show_probe(pos, "KTLX", note="no Level II volume cached")
    assert pn.rows() == [] and pn.height() < 60
    v.arm_probe(None)
    assert not v.probe_armed() and pn.isHidden()
    # A plain click with the tool away picks nothing and calls nobody.
    QTest.mouseClick(img, Qt.MouseButton.LeftButton,
                     pos=QPoint(img.width() // 2, img.height() // 2))
    assert len(got) == 1


def test_srv_can_take_the_picked_cells_motion_and_the_panes_follow_it(
        vol, frame, tmp_path):
    """The Storm motion box's "cell": SRV's motion is the picked cell's
    own NST motion, Bunkers until one is picked. Follow: at a zoom, the
    pick's circulation is centred; fitted, nothing moves. The newest
    volume goes to the alerts hook."""
    from types import SimpleNamespace
    import frostbyte_gui
    v = _viewer()
    v.show()
    v.begin("KTLX · test", depth=6, code="N0B")
    v.add_frames([("2022-05-03T00:52:31+00:00", frame)])
    v.set_storms_enabled(True)
    landed = []
    v.on_storm_volume = landed.append
    v.add_storm_volumes([("2022-05-03T00:52:31+00:00",
                          _write_volume(tmp_path, vol))])
    assert landed and landed[-1]["valid"] == vol["valid"]
    owner = SimpleNamespace(_radar_nexrad_motion="cell", nexrad_viewer=v)
    assert frostbyte_gui._nexrad_motion_spec(owner) == "bunkers"
    picks = []
    v.on_pick_changed = picks.append
    v.storm_panel().select("K2")
    assert picks == ["K2"]
    assert frostbyte_gui._nexrad_motion_spec(owner) == "252/23"
    owner._radar_nexrad_motion = "240/35"
    assert frostbyte_gui._nexrad_motion_spec(owner) == "240/35"
    # Follow the pick.
    img = v._img
    img.set_view(1.0, 0.5, 0.5)
    v.storm_panel().follow.setChecked(True)
    v._apply_storms()
    assert img.view()[0] == 1.0                    # fitted: nothing to do
    img.set_view(4.0, 0.2, 0.2)
    v._apply_storms()
    z, cx, cy = img.view()
    k2 = next(c for c in vol["cells"] if c["id"] == "K2")
    tx, ty, _src = ns.circulation(k2, vol)
    assert z == 4.0
    assert cx == pytest.approx((600 + tx / 0.5) / 1200.0, abs=0.02)
    assert cy == pytest.approx((600 - ty / 0.5) / 1300.0, abs=0.02)
    v.storm_panel().follow.setChecked(False)
    img.set_view(4.0, 0.2, 0.2)
    before = img.view()
    v._apply_storms()
    assert img.view() == before


def test_the_swaths_accumulate_the_hour_and_paint_under_the_icons(vol,
                                                                  frame):
    """The rotation track and hail swath are the hour's points over the
    volumes behind this one; painted as translucent bins under the icons
    only when asked (their own sprite); the key names both."""
    now = json.loads(json.dumps(vol))
    now["shear"] = [[20.0, 20.0, 45], [20.5, 20.0, 85]]
    now["hail"] = [[-30.0, -30.0, 1.2]]
    older = json.loads(json.dumps(vol))
    older["valid"] = "2022-05-03T00:40:00+00:00"
    older["shear"] = [[18.0, 18.0, 62]]
    stale = json.loads(json.dumps(vol))
    stale["valid"] = "2022-05-02T23:40:00+00:00"       # over an hour back
    stale["shear"] = [[0.0, 0.0, 99]]
    sw = nv.swath_points(now, [older, stale])
    assert sw["shear"] == [[18.0, 18.0, 62], [20.0, 20.0, 45],
                           [20.5, 20.0, 85]]
    assert sw["hail"] == [[-30.0, -30.0, 1.2]]
    plain = nv.storm_layer(now, frame, 1200, history=[older])
    assert plain["swaths"] is None
    layer = nv.storm_layer(now, frame, 1200, history=[older], swaths=True)
    assert layer["swaths"]["shear"][-1] == [20.5, 20.0, 85]
    only = dict(layer, cells=[], mesos=[], tvs=[], rot=[], zones=[],
                trails={})
    img = _painted(only)
    red = QColor(img.pixel(int(600 + 20.5 / 0.5), int(600 - 20.0 / 0.5)))
    assert red.red() > 120 and red.green() < 80, red.name()
    green = QColor(img.pixel(int(600 - 30.0 / 0.5), int(600 + 30.0 / 0.5)))
    assert green.green() > 80 and green.red() < 60, green.name()
    off = QColor(img.pixel(int(600 + 0.0 / 0.5), int(600 - 0.0 / 0.5)))
    assert off.name() == "#000000"                      # the stale one
    pl = (1.0, 0.0, 0.0, 1200.0, 1300.0)
    assert nv._sprite_key(layer, pl, 1200, 1300, 1.0) != \
        nv._sprite_key(plain, pl, 1200, 1300, 1.0)
    from fb_nexrad_storms_gui import KEY_ROWS
    kinds = [k for k, _t in KEY_ROWS]
    assert "swath_rot" in kinds and "swath_hail" in kinds
