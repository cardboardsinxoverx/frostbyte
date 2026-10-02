"""The legend's hover marker on the Satellite & Radar maps.

Evan, 2026-09-28: "have a bar that scrolls up and down the colorbar (white
highlighted in black) that shows you the value of whatever the mouse cursor
is on top of". What is pinned here:

* the marker is a white rule edged in black on the ladder, with the number on
  a tag, and it lands on the rung its value names -- binned tables included;
* it is on SCREEN only, never in the legend a saved frame is stamped with;
* the flat satellite map reads the COUNTS behind a thermal frame, never its
  color (the IR table repeats colors, so a color is not a temperature);
* the radar mosaics grew the legend they never had, and read their bin.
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
import io
import time

import numpy as np
import pytest
from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

import sector_map

app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Module-level, so a panel outlives the test that built it (its basemap
# thread emits into it after construction -- see test_map_hover.py).
_kept = []

_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
    "Full Disk": "goes_east_fd",
}}}

_TS = "20260907182617"
_TS_STR = "2026-09-07 18:26 UTC"


def _quiet(panel):
    """No live fetch may start from a test (test_map_hover's _quiet)."""
    panel._live = True
    panel._pend.clear()
    panel._start_imagery = lambda *a, **k: None
    panel._show_selected = lambda *a, **k: None
    panel._refresh_imagery = lambda *a, **k: None
    return panel


def _ir_strip(h=360):
    strip = sector_map._ColorbarStrip()
    spec = sector_map._flat_colorbar_spec("band_13", "Clean IR Window")
    strip.set_scale(*spec[1:])
    strip.resize(strip.width(), h)
    strip.setVisible(True)
    return strip


def _dbz_strip(h=360):
    from matplotlib.colors import BoundaryNorm, ListedColormap
    cmap = ListedColormap([tuple(c / 255.0 for c in rgb)
                           for rgb in sector_map._NWS_DBZ_RGB[:-1]])
    cmap.set_over((0, 0, 0))
    strip = sector_map._ColorbarStrip()
    strip.set_scale(cmap, BoundaryNorm(list(range(5, 80, 5)), cmap.N),
                    [5, 25, 45, 65], ["5", "25", "45", "65"], "dBZ",
                    extend="max")
    strip.resize(strip.width(), h)
    return strip


def _pump(until, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


# --- the marker on the ladder -------------------------------------------------
def test_the_marker_lands_on_the_rung_its_value_names():
    strip = _ir_strip()
    rect = QRectF(0, 0, strip.width(), strip.height())
    _x0, _x1, top, bottom, body_top, body_bottom = strip._bar_geom(rect)
    lo, hi = strip._norm.vmin, strip._norm.vmax
    strip.set_marker(lo, "lo")
    assert strip.marker_y() == pytest.approx(body_bottom)
    strip.set_marker(hi, "hi")
    assert strip.marker_y() == pytest.approx(body_top)
    strip.set_marker(0.5 * (lo + hi), "mid")
    assert strip.marker_y() == pytest.approx(0.5 * (body_top + body_bottom))
    # past either end: IN that end's point, not off the end of the widget
    strip.set_marker(hi + 50.0, "hot")
    assert top < strip.marker_y() < body_top
    strip.set_marker(lo - 50.0, "cold")
    assert body_bottom < strip.marker_y() < bottom
    strip.clear_marker()
    assert strip.marker() is None and strip.marker_y() is None


def test_a_binned_ladder_is_uniform_in_bin_and_points_only_where_it_runs_on():
    strip = _dbz_strip()
    rect = QRectF(0, 0, strip.width(), strip.height())
    _x0, _x1, top, bottom, body_top, body_bottom = strip._bar_geom(rect)
    assert body_bottom == pytest.approx(bottom), \
        "under 5 dBZ nothing is drawn: the low end is the end, no point"
    assert body_top > top, "past 75 runs on (black): the top points"
    per_bin = (body_bottom - body_top) / 14
    strip.set_marker(37.5, "35-40")             # the 7th bin, mid-way
    assert strip.marker_y() == pytest.approx(body_bottom - 6.5 * per_bin)
    strip.set_marker(80.0, "75+")
    assert top < strip.marker_y() < body_top
    # the bins are painted flat: two points inside one bin are one color
    img = QImage(strip.width(), strip.height(), QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    strip.paint_into(p, rect)
    p.end()
    x = int(0.5 * (_x0 + _x1))
    y_a = int(body_bottom - 6.2 * per_bin)
    y_b = int(body_bottom - 6.8 * per_bin)
    assert img.pixelColor(x, y_a) == img.pixelColor(x, y_b)
    want = QColor(*sector_map._NWS_DBZ_RGB[6])
    got = img.pixelColor(x, y_a)
    assert (got.red(), got.green(), got.blue()) == \
        (want.red(), want.green(), want.blue())


def test_the_marker_is_on_screen_and_never_in_a_saved_legend():
    """paint_into is also what stamps the legend into a saved frame; the
    cursor's resting place must not leave the building with it."""
    strip = _ir_strip()
    rect = QRectF(0, 0, strip.width(), strip.height())

    def _stamped():
        img = QImage(strip.width(), strip.height(),
                     QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        strip.paint_into(p, rect)
        p.end()
        return img

    bare_stamp, bare_screen = _stamped(), strip.grab().toImage()
    strip.set_marker(-60.0, "-60.0°C")
    assert _stamped() == bare_stamp
    shown = strip.grab().toImage()
    assert shown != bare_screen
    # white rule edged in black, across the bar at the marker's rung
    y = int(round(strip.marker_y()))
    x0, x1 = strip._bar_geom(rect)[:2]
    x = int((x0 + x1) / 2)
    for row in (y - 1, y):
        c = shown.pixelColor(x, row)
        assert min(c.red(), c.green(), c.blue()) >= 235, row
    for row in (y - 3, y - 2, y + 1, y + 2):
        c = shown.pixelColor(x, row)
        assert max(c.red(), c.green(), c.blue()) <= 30, row


# --- the numbers behind a frame ---------------------------------------------
def _cached_slot(tmp_path, monkeypatch, product, count, ts=_TS):
    """One CONUS slot of `product` on disk the way SLIDER ships a band: a
    palette PNG whose INDEX is the count, under a palette that says nothing
    (every entry the same grey), at every CONUS zoom."""
    from PIL import Image as PILImage
    monkeypatch.setattr(sector_map, "_SLIDER_DISK_DIR", str(tmp_path))
    monkeypatch.setattr(sector_map, "_slider_tiles", type(
        sector_map._slider_tiles)())
    monkeypatch.setattr(sector_map, "_slider_cached_slots_at", {})
    monkeypatch.setattr(sector_map, "_slider_unpaletted", set())
    im = PILImage.fromarray(np.full((625, 625), count, "uint8"), "P")
    im.putpalette([128] * 768)
    blob = io.BytesIO()
    im.save(blob, "PNG")
    for z in range(3):
        d = (tmp_path / ts[:4] / ts[4:6] / ts[6:8] / "goes-19---conus"
             / product / ts / f"{z:02d}")
        d.mkdir(parents=True, exist_ok=True)
        for ty in range(2 ** z):
            for tx in range(2 ** z):
                (d / f"{ty:03d}_{tx:03d}.png").write_bytes(blob.getvalue())


def test_the_numbers_behind_a_thermal_frame_are_its_counts(tmp_path,
                                                         monkeypatch):
    ext = [-100.0, -80.0, 30.0, 45.0]
    _cached_slot(tmp_path, monkeypatch, "band_13", 200)
    pic = sector_map.fetch_map_imagery("goes-19", ext, 600, 400,
                                       product="14", cache_only=True)
    assert pic is not None
    got = sector_map.fetch_map_values(["goes-19"], ext, 600, 400, "14",
                                      pic[1])
    assert got is not None
    counts, ok = got
    assert counts.shape == ok.shape == (400, 600)
    assert (ok == (pic[0][..., 3] > 0)).all(), "measured where it is drawn"
    assert ok.any() and (counts[ok] == 200).all()


def test_the_numbers_are_the_bands_never_the_pictures():
    """A color scheme with no single number behind it has nothing to read."""
    vp = sector_map._value_product
    assert vp("goes-19", "band_13") == "band_13"
    assert vp("goes-19", sector_map._SLIDER_SANDWICH) == "band_13", \
        "the Sandwich's tint is the window channel's"
    assert vp("goes-19", "geocolor") is None
    assert vp("goes-19", "band_02") is None      # its grey IS the value
    assert sector_map.fetch_map_values(
        ["goes-19"], [-100.0, -80.0, 30.0, 45.0], 60, 40, "geocolor",
        _TS_STR) is None
    eum = next(iter(sector_map._EUMETVIEW_LAYERS))
    assert sector_map.fetch_map_values(
        [eum], [0.0, 20.0, 30.0, 45.0], 60, 40, "14", _TS_STR) is None


# --- the flat satellite map ---------------------------------------------------
def _sat_with_frame(product, qimg, ts=_TS_STR):
    p = _quiet(sector_map.SatSectorMapPanel(None, _SATS, "Test bird"))
    _kept.append(p)
    p.show()
    app.processEvents()
    p.show_sector("composite_conus", "CONUS")
    panel = p._geo_panel
    assert panel is not None
    p._img_want = (("goes-19",), tuple(round(v, 3) for v in panel.extent),
                   product, False, False)
    p._anim_frames = [([(panel, qimg)], "cap", ("GOES-19", ts, ""))]
    p._anim_idx = 0
    p._paint_frame(p._anim_frames[0])
    p._update_colorbar()
    return p, panel


def test_hovering_a_thermal_frame_reads_its_counts(monkeypatch):
    asked = []

    def _values(ids, extent, w, h, product, ts_str, keep_going=None):
        asked.append((tuple(ids), w, h, product, ts_str))
        return np.full((h, w), 200, np.uint8), np.ones((h, w), bool)

    monkeypatch.setattr(sector_map, "fetch_map_values", _values)
    img = QImage(300, 200, QImage.Format.Format_RGBA8888)
    img.fill(QColor(90, 90, 90))                 # a grey the IR table repeats
    p, panel = _sat_with_frame("14", img)
    strip = p.colorbar_strip
    assert strip.has_bar()
    p._hover_value_update(panel.scene_rect().center())
    assert _pump(lambda: strip.marker() is not None), "the counts never came"
    want = float(sector_map._ir_bt_from_counts(200)) - 273.15
    assert strip.marker()[0] == pytest.approx(want)
    assert strip.marker()[1] == f"{want:.1f}°C"
    assert asked == [(("goes-19",), 300, 200, "14", _TS_STR)], \
        "the frame on screen, on its own grid and stamp"
    # the cursor leaves: the marker goes with it
    p._hover_value_update(None)
    assert strip.marker() is None


def test_hovering_a_visible_frame_reads_its_grey():
    img = QImage(300, 200, QImage.Format.Format_RGBA8888)
    img.fill(QColor(128, 128, 128))
    p, panel = _sat_with_frame("2", img)
    strip = p.colorbar_strip
    assert strip.has_bar()
    p._hover_value_update(panel.scene_rect().center())
    assert strip.marker() is not None
    assert strip.marker()[0] == pytest.approx(128 / 255.0)
    assert strip.marker()[1] == "0.50"


def test_no_marker_over_a_scene_key():
    """GeoColor wears chips, not a ladder: there is no rung to stand on."""
    img = QImage(300, 200, QImage.Format.Format_RGBA8888)
    img.fill(QColor(40, 90, 160))
    p, panel = _sat_with_frame("geocolor", img)
    p._hover_value_update(panel.scene_rect().center())
    assert not p.colorbar_strip.has_bar()
    assert p.colorbar_strip.marker() is None


# --- the radar mosaics --------------------------------------------------------
def test_the_mosaics_wear_a_dbz_ladder_and_read_their_bin():
    rad = _quiet(sector_map.RadarMapPanel())
    _kept.append(rad)
    rad.show()
    app.processEvents()
    panel = rad._main
    img = QImage(300, 200, QImage.Format.Format_RGBA8888)
    img.fill(QColor(0, 0, 0, 0))
    r, g, b = sector_map._NWS_DBZ_RGB[6]          # the 35-40 dBZ bin
    for x in range(100, 200):
        for y in range(50, 150):
            img.setPixelColor(x, y, QColor(r, g, b, 235))
    panel.set_imagery(img)
    rad._update_colorbar()
    strip = rad.colorbar_strip
    assert strip.has_bar() and strip.isVisible()
    assert strip._extend == "max"
    rect = panel.scene_rect()
    rad._hover_value_update(rect.center())
    assert strip.marker() == (37.5, "35–40")
    # a clear pixel (under 5 dBZ) reads nothing
    rad._hover_value_update(rect.topLeft() + (rect.center() - rect.topLeft()) * 0.1)
    assert strip.marker() is None


def test_the_sandwich_legend_wears_the_tint_the_map_paints():
    """The flat map's Sandwich key squeezed the whole IR table (-110..+56)
    into its -110..-20 span, so a -40 C top that the map paints green-blue
    stood on a grey rung -- plain the moment a marker pointed at it."""
    import sat
    full, full_norm = sat._goes_ir_wv_cmap('ch 14')[:2]
    spec = sector_map._flat_colorbar_spec(sector_map._SLIDER_SANDWICH,
                                          "Sandwich")
    cmap, norm = spec[1], spec[2]
    for t in (-105.0, -80.0, -62.0, -41.7, -25.0):
        want = np.asarray(full(full_norm(t)))[:3]
        got = np.asarray(cmap(norm(t)))[:3]
        assert np.abs(got - want).max() <= 2.0 / 255.0, (t, got, want)
