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
    # A saved place 10 km along K2's track, and one well off it.
    import math
    b = math.radians((k2["dir_from"] + 180) % 360)
    la, lo = ns.xy_to_latlon(35.333, -97.278, k2["x"] + 10 * math.sin(b),
                             k2["y"] + 10 * math.cos(b))
    fa, fo = ns.xy_to_latlon(35.333, -97.278, k2["x"] - 60, k2["y"] + 60)
    text = p.arrivals_html("K2", saved=[("Home", float(la), float(lo)),
                                        ("Cabin", float(fa), float(fo))])
    assert "Cell K2" in text and "252° 23 kt" in text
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
