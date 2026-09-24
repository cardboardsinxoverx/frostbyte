"""GR placefiles on the NEXRAD pane (fb_placefile_paint, fb_placefile_gui).

Backlog item 4 (2026-09-24): placefiles drawn over the radar pane, read on
their own refresh interval only while the pane is on screen, managed from a
small window and kept in settings. These pin the drawing (icons out of a
sheet, black made clear, offsets that hold under zoom, hover notes), the
feed scheduler, the manager, and the pane's wiring through Save.

No network: fb_placefile.fetch / icon_sheet are stood in for.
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
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtGui import QColor, QImage, QPainter, QTransform  # noqa: E402
from PyQt6.QtWidgets import QApplication                      # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

import fb_nexrad_view as nv                                   # noqa: E402
import fb_placefile as P                                      # noqa: E402
import fb_placefile_gui as PG                                 # noqa: E402
import fb_placefile_paint as PP                               # noqa: E402
import nexrad_overlay as no                                   # noqa: E402

SITE = (35.0, -86.0)
W, H = 400, 300


def _geo():
    lat, lon = SITE
    return {"proj4": f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 "
                     "+units=m +no_defs",
            "a": [W / 2.0, 1.0 / 1000.0, H / 2.0, -1.0 / 1000.0],
            "site": [lat, lon], "ll": [lon - 3, lon + 3, lat - 2, lat + 2]}


def _sheet(tmp_path):
    """A 2 x 2 sheet of 10 px icons, NO alpha: red, green / blue, black.
    The black one must come out clear."""
    img = QImage(20, 20, QImage.Format.Format_RGB32)
    for (x, y), c in {(0, 0): "#ff0000", (10, 0): "#00ff00",
                      (0, 10): "#0000ff", (10, 10): "#000000"}.items():
        for i in range(10):
            for j in range(10):
                img.setPixelColor(x + i, y + j, QColor(c))
    path = str(tmp_path / "sheet.png")
    assert img.save(path)
    return path


def _canvas():
    img = QImage(W, H, QImage.Format.Format_ARGB32)
    img.fill(QColor(0, 0, 0, 0))
    return img


def _draw(layers, tr=None):
    img = _canvas()
    p = QPainter(img)
    PP.paint(p, layers, tr or QTransform(), W, H)
    p.end()
    return img


def _layer(text, sheet):
    pf = P.parse(text)
    return {"prims": P.place(pf, _geo()), "sheets": {1: sheet},
            "fonts": pf["fonts"], "icon_files": pf["icon_files"]}


def test_icons_come_out_of_the_sheet_by_row(tmp_path):
    sheet = _sheet(tmp_path)
    head = 'IconFile: 1, 10, 10, 5, 5, "sheet.png"\n'
    img = _draw([_layer(head + "Icon: 35.0, -86.0, 0, 1, 3, \"blue\"\n",
                        sheet)])
    c = img.pixelColor(W // 2, H // 2)
    assert (c.red(), c.green(), c.blue()) == (0, 0, 255)
    img = _draw([_layer(head + "Icon: 35.0, -86.0, 0, 1, 2\n", sheet)])
    assert img.pixelColor(W // 2, H // 2).green() == 255
    # Icon 4 is solid black in a sheet with no alpha: clear, per the spec.
    img = _draw([_layer(head + "Icon: 35.0, -86.0, 0, 1, 4\n", sheet)])
    assert img.pixelColor(W // 2, H // 2).alpha() == 0
    # Past the sheet: nothing, no error.
    img = _draw([_layer(head + "Icon: 35.0, -86.0, 0, 1, 9\n", sheet)])
    assert img.pixelColor(W // 2, H // 2).alpha() == 0


def test_object_offsets_hold_their_size_under_zoom(tmp_path):
    sheet = _sheet(tmp_path)
    text = ('IconFile: 1, 10, 10, 5, 5, "sheet.png"\n'
            "Object: 35.0, -86.0\nIcon: 40, 30, 0, 1, 1\nEnd:\n")
    layer = _layer(text, sheet)
    for zoom in (1.0, 3.0):
        # Zoom about the radar: the anchor stays put, the offset does not
        # grow with the map.
        tr = QTransform(zoom, 0, 0, zoom, W / 2 * (1 - zoom),
                        H / 2 * (1 - zoom))
        img = _draw([layer], tr)
        x = int(W / 2 + 40 * PP.GR_PX)
        y = int(H / 2 - 30 * PP.GR_PX)                 # +y up
        assert img.pixelColor(x, y).red() == 255, zoom


def test_lines_polygons_and_text_draw_in_their_colors(tmp_path):
    text = ("Color: 0 255 0\nLine: 4, 0\n35.0, -86.5\n35.0, -85.5\nEnd:\n"
            "Polygon:\n34.5, -86.5, 255, 0, 255, 255\n34.5, -86.2\n"
            "34.7, -86.2\n34.5, -86.5\nEnd:\n"
            'Font: 1, 14, 1, "DejaVu Sans"\nColor: 255 255 0\n'
            'Text: 35.5, -86.0, 1, "WWWW"\n')
    layer = _layer(text, None)
    img = _draw([layer])
    g = img.pixelColor(W // 2 + 20, H // 2)
    assert g.green() > 200 and g.red() < 60
    poly = next(p for p in layer["prims"] if p["kind"] == "polygon")
    cx, cy = poly["xy"][:3].mean(axis=0)               # inside the triangle
    c = img.pixelColor(int(cx), int(cy))
    assert c.red() > 200 and c.blue() > 200 and c.green() < 60
    top = int(H / 2 - 55.6)                            # 0.5 deg N
    yellow = [(i, j) for i in range(W // 2 - 30, W // 2 + 30)
              for j in range(top - 8, top + 8)
              if img.pixelColor(i, j).red() > 200
              and img.pixelColor(i, j).green() > 200
              and img.pixelColor(i, j).blue() < 80]
    assert yellow


def test_hover_finds_the_icon_and_the_track(tmp_path):
    sheet = _sheet(tmp_path)
    text = ('IconFile: 1, 10, 10, 5, 5, "sheet.png"\n'
            'Object: 35.0, -86.0\nIcon: 0, 0, 0, 1, 1, "Omar\\nSTATIONARY"\n'
            "End:\n"
            'Line: 2, 0, "Warning track"\n35.3, -86.5\n35.3, -85.5\nEnd:\n')
    layers = [_layer(text, sheet)]
    tr = QTransform()
    assert PP.hover_at(layers, tr, W / 2 + 2, H / 2 - 2) == "Omar\nSTATIONARY"
    y = H / 2 - 0.3 * 111.2
    assert PP.hover_at(layers, tr, W / 2 + 30, y) == "Warning track"
    assert PP.hover_at(layers, tr, 5, 5) == ""


# ---- the scheduler ----------------------------------------------------------
PF_TEXT = ("Title: Stand-in\nRefreshSeconds: 60\n"
           "Place: 35.1, -86.1, near\n")


@pytest.fixture
def stand_in(monkeypatch):
    calls = []

    def fetch(url, lat=None, lon=None, **_kw):
        calls.append((url, lat, lon))
        return PF_TEXT, {"url": url, "stale": False, "error": None}
    monkeypatch.setattr(P, "fetch", fetch)
    monkeypatch.setattr(P, "icon_sheet", lambda *a, **k: None)
    return calls


def _settle(feeds, n=1, timeout=5.0):
    t = time.monotonic() + timeout
    while time.monotonic() < t and (feeds._busy or len(feeds._state) < n):
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


def test_nothing_is_fetched_while_the_pane_is_hidden(stand_in):
    seen = {"v": False}
    feeds = PG.PlacefileFeeds(visible=lambda: seen["v"])
    feeds.set_entries([{"url": "https://x.org/a.txt"}])
    assert feeds.layers_for(_geo()) == []               # learns the site
    feeds.tick()
    assert stand_in == [] and feeds.status("https://x.org/a.txt") \
        == "waiting to be read"
    seen["v"] = True
    feeds.tick()
    _settle(feeds)
    assert stand_in == [("https://x.org/a.txt", 35.0, -86.0)]
    layers = feeds.layers_for(_geo())
    assert [p["text"] for p in layers[0]["prims"]] == ["near"]
    assert feeds.titles() == {"https://x.org/a.txt": "Stand-in"}
    assert feeds.note() == "📍 1/1 placefile"
    assert "1 items" in feeds.status("https://x.org/a.txt")
    feeds._timer.stop()


def test_the_files_own_interval_decides_the_next_read(stand_in):
    feeds = PG.PlacefileFeeds(visible=lambda: True)
    feeds.set_entries([{"url": "https://x.org/a.txt"}])
    feeds.layers_for(_geo())
    feeds.tick()
    _settle(feeds)
    feeds.tick()
    _settle(feeds)
    assert len(stand_in) == 1                     # not due yet
    feeds._state["https://x.org/a.txt"]["at"] -= 61.0
    feeds.tick()
    _settle(feeds)
    assert len(stand_in) == 2                     # RefreshSeconds: 60
    # A new radar: read again at once (GR sends the site with the request).
    feeds.layers_for(dict(_geo(), site=[34.93, -86.08]))
    feeds.tick()
    _settle(feeds)
    assert stand_in[-1][1:] == (34.93, -86.08)
    feeds._timer.stop()


def test_switching_off_or_removing_takes_it_away(stand_in):
    feeds = PG.PlacefileFeeds(visible=lambda: True)
    feeds.set_entries([{"url": "https://x.org/a.txt"}])
    feeds.layers_for(_geo())
    feeds.tick()
    _settle(feeds)
    assert feeds.layers_for(_geo())
    feeds.set_entries([{"url": "https://x.org/a.txt", "on": False}])
    assert feeds.layers_for(_geo()) == [] and feeds.note() == ""
    assert feeds.status("https://x.org/a.txt") == "off"
    feeds.set_entries([])
    assert not feeds._timer.isActive()


# ---- the manager --------------------------------------------------------------
def test_the_manager_adds_toggles_and_removes():
    got = []
    dlg = PG.PlacefileManager([], status_fn=lambda u: "fine")
    dlg.changed.connect(got.append)
    assert dlg.add("ftp://nope") and got == []
    assert "http" in dlg.note.text()
    assert dlg.add("https://www.spotternetwork.org/feeds/gr.txt") == ""
    assert got[-1] == [{"url": "https://www.spotternetwork.org/feeds/gr.txt",
                        "title": "", "on": True}]
    assert dlg.add("https://www.spotternetwork.org/feeds/gr.txt")   # dupe
    dlg.suggest.setCurrentIndex(1)
    dlg._add_suggested()
    assert got[-1][1]["title"] == P.SUGGESTED[1]["title"]
    cb, st = dlg._rows["https://www.spotternetwork.org/feeds/gr.txt"]
    assert st.text() == "fine"
    cb.setChecked(False)
    assert got[-1][0]["on"] is False
    dlg._remove("https://www.spotternetwork.org/feeds/gr.txt")
    assert [e["url"] for e in got[-1]] == [P.SUGGESTED[1]["url"]]
    dlg.refresh_status({P.SUGGESTED[1]["url"]: "IEM HTX Attributes"})
    assert dlg._rows[P.SUGGESTED[1]["url"]][0].text() == "IEM HTX Attributes"
    dlg.deleteLater()


# ---- the pane ------------------------------------------------------------------
def _frame_on_disk(tmp_path):
    frame = str(tmp_path / "f.png")
    img = QImage(W, H, QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    assert img.save(frame)
    no.write({"v": no.VERSION, "size": [W, H], "dpi": 2 * nv.SCREEN_DPI,
              "polys": [], "lines": [], "dots": [], "icons": [], "labels": [],
              "pins": [], "key": None, "bar": None, "geo": _geo()}, frame)
    return frame


def test_the_pane_lays_placefiles_on_and_save_carries_them(stand_in,
                                                          tmp_path):
    from frostbyte_gui import NexradSiteViewer
    frame = _frame_on_disk(tmp_path)
    v = NexradSiteViewer()
    feeds = v.placefile_feeds()
    feeds._visible = lambda: True        # offscreen: never "shown"
    try:
        v.set_placefiles([{"url": "https://x.org/a.txt"}])
        v.add_frames([("2026-09-24T19:00:00+00:00", frame)])
        _settle(feeds)
        layers = v._img.places()
        assert layers and layers[0]["prims"][0]["text"] == "near"
        assert v._pf_note.text() == "📍 1/1 placefile"
        cell = v.export_plan()["frames"][0]["cells"][0]
        assert cell["places"] is not None
        # Save draws them: the label's white type where the dark frame
        # had none.
        ov = nv.Overlay.for_frame(frame)
        base = nv.load_base(frame)
        w, h = nv.natural_size(frame)
        on = nv.compose([(0, 0, w, h, base, ov, (1.0, 0.5, 0.5), True,
                          None, cell["places"])], (w, h))
        off = nv.compose([(0, 0, w, h, base, ov, (1.0, 0.5, 0.5), True)],
                         (w, h))

        def white(img):
            return sum(1 for i in range(0, img.width(), 2)
                       for j in range(0, img.height(), 2)
                       if img.pixelColor(i, j).lightness() > 200)
        assert white(on) > 5 and white(off) == 0
        v.set_placefiles([])
        assert v._img.places() is None and not v._pf_note.isVisible()
    finally:
        feeds._timer.stop()
        v._glm_timer.stop()
        v._auto_timer.stop()
        v.stop_playback()


def test_the_launcher_saves_the_list_and_hands_it_to_the_pane(stand_in):
    """The rail's manager wiring, on a stand-in host (no launcher build):
    the list reaches the pane and settings.json, titles the files gave
    ride along."""
    from PyQt6.QtWidgets import QWidget
    from frostbyte_gui import NexradSiteViewer, WeatherLauncherApp as L

    class Host(QWidget):
        _open_nexrad_placefiles = L._open_nexrad_placefiles
        _on_nexrad_placefiles = L._on_nexrad_placefiles
        _nexrad_save_placefiles = L._nexrad_save_placefiles
        _nexrad_placefiles_status = L._nexrad_placefiles_status

        def __init__(self):
            super().__init__()
            self.saved = {}
            self.nexrad_viewer = NexradSiteViewer()
            self._radar_placefiles = []

        def _update_config(self, **kv):
            self.saved.update(kv)

    h = Host()
    feeds = h.nexrad_viewer.placefile_feeds()
    try:
        h._open_nexrad_placefiles()
        dlg = h._nexrad_pf_dlg
        assert dlg is not None and dlg.isVisible()
        h._open_nexrad_placefiles()                   # one window, raised
        assert h._nexrad_pf_dlg is dlg
        dlg.add("https://x.org/a.txt")
        assert feeds.entries() == [{"url": "https://x.org/a.txt",
                                    "title": "", "on": True}]
        assert h.saved["radar_placefiles"][0]["url"] == "https://x.org/a.txt"
        feeds._state["https://x.org/a.txt"] = {
            "pf": P.parse(PF_TEXT), "site": None, "at": 0.0, "info": {}}
        h._nexrad_save_placefiles()
        assert h.saved["radar_placefiles"][0]["title"] == "Stand-in"
        dlg.close()
        app.processEvents()
        assert h._nexrad_pf_dlg is None
    finally:
        feeds._timer.stop()
        h.nexrad_viewer._auto_timer.stop()
