"""The radar pane's writing, kept its size at every zoom.

Evan, 2026-09-21, on the quad view at 2.3x: the bottom bar should "recreate
itself as you zoom in and out", a download should be rendered "at that zoom"
with the bar on it, and the watch / warning / advisory text should keep its
size. All three were one fact: the frame was ONE picture, bar and labels
baked in, and the zoom magnified all of it.

What this pins:

1. An --overlay frame (radar_nexrad render_ppi's overlay_to) leaves the
   labels, polygons, rings, scale and bar out of its PNG and writes them
   beside it (nexrad_overlay), each label tied to the ground it names.
2. The painter (fb_nexrad_view) draws them at their own size: a label is
   the same number of pixels at 1x and 3x, a polygon's rim the same width,
   and the bar and the scale stay on the pane.
3. Pointing at a polygon says what it is.
4. Save paints the view: every pane of a dual view at its zoom, each with
   its bar, and the dialog offers twice the pixels.
5. A lane only makes overlay frames when asked (--overlay), in slots of
   their own -- the app already running keeps getting the frames it draws.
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
from PyQt6.QtGui import QColor, QImage

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G                                       # noqa: E402
import fb_nexrad_view as nv                                     # noqa: E402
import nexrad_overlay as no                                     # noqa: E402
import radar_nexrad as rn                                       # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
_kept = []

YELLOW = (255, 255, 0)
RED = (255, 0, 0)
MAGENTA = (255, 0, 255)
ACCENT = (0, 191, 255)


@pytest.fixture(scope="module", autouse=True)
def _quiet():
    yield
    for w in _kept:
        try:
            w.stop_playback()
            w._auto_timer.stop()
            w.hide()
        except (RuntimeError, AttributeError):
            pass
    app.processEvents()


# --------------------------------------------------------------------------
# A frame with an overlay, built by hand: 800 x 400 frame pixels drawn at
# 192 dpi, so the pane that shows it whole is 400 x 200.
# --------------------------------------------------------------------------
def _frame(tmp_path, name="f.png", with_key=True, extra_labels=()):
    img = QImage(800, 400, QImage.Format.Format_RGB32)
    img.fill(QColor(60, 60, 60))
    path = str(tmp_path / name)
    assert img.save(path, "PNG")
    key = None
    if with_key:
        k = QImage(20, 100, QImage.Format.Format_ARGB32)
        k.fill(QColor(*MAGENTA))
        kp = no.paths(path)[1]
        assert k.save(kp, "PNG")
        key = {"png": os.path.basename(kp), "box": [760.0, 200.0, 780.0, 300.0],
               "side": "right"}
    spec = {"v": no.VERSION, "size": [800, 400], "dpi": 192.0,
            "polys": [{"rings": [[[300, 150], [500, 150], [500, 250],
                                  [300, 250]]],
                       "fill": [255, 0, 0, 40], "edge": list(RED) + [255],
                       "lw": 2.0, "dash": None, "hatch": None, "casing": [],
                       "z": 12.0,
                       "info": {"event": "Severe Thunderstorm Warning",
                                "id": "Severe Thunderstorm Warning  ·  "
                                      "KHUN SV.W #0123  ·  til 21:30Z",
                                "tag": "", "hazard": "60 mph wind",
                                "rank": 50.0}}],
            "lines": [], "dots": [], "icons": [],
            "labels": [{"kind": "wwa", "text": "LBL", "tie": [400.0, 100.0],
                        "off": [0.0, 0.0], "ha": "center", "va": "center",
                        "pt": 10.0, "color": list(YELLOW) + [255],
                        "weight": 700, "family": "DejaVu Sans", "ls": 1.2,
                        "stroke": None, "box": None, "z": 13.0},
                       *extra_labels],
            "pins": [], "key": key,
            "bar": {"line": "NEXRAD TEST BAR", "h": 0.2,
                    "accent": list(ACCENT) + [255], "face": [0, 0, 0, 255],
                    "text_h": 0.46, "pad": 0.14, "rule": 1.2,
                    "family": ["DejaVu Sans Mono", "monospace"]}}
    no.write(spec, path)
    return path


def _paint(path, zoom, cx=0.5, cy=0.5, size=(400, 200), k=1.0):
    ov = nv.Overlay.for_frame(path)
    assert ov is not None
    img = nv.compose([(0, 0, size[0], size[1], QImage(path), ov,
                       (zoom, cx, cy), True)], size, k)
    return img.convertToFormat(QImage.Format.Format_RGB888)


def _px(img):
    import numpy as np
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h = img.width(), img.height()
    b = img.constBits()
    b.setsize(img.sizeInBytes())
    a = np.frombuffer(b, np.uint8).reshape(h, img.bytesPerLine())
    return a[:, :3 * w].reshape(h, w, 3).astype(int)


def _near(a, rgb, tol=40):
    import numpy as np
    return np.abs(a - np.array(rgb)).sum(axis=-1) <= tol


def test_the_bar_and_the_scale_stay_on_the_pane_at_any_zoom(tmp_path):
    """The bar across the pane's foot and the scale inside its right edge,
    the same pixels at 1x and at 3x -- a zoom used to push both off."""
    import numpy as np
    path = _frame(tmp_path)
    bar_h = 0.2 * 96                                   # 19.2 logical px
    for zoom, cy in ((1.0, 0.5), (3.0, 0.2), (3.0, 0.8)):
        a = _px(_paint(path, zoom, 0.5, cy))
        h = a.shape[0]
        assert (a[h - 3] == 0).all(), (zoom, cy, "the bar's face is black")
        rule = int(h - bar_h + 0.5)
        assert _near(a[rule], ACCENT, 60).mean() > 0.95, (zoom, cy)
        # the text is set in the accent, centered
        text = _near(a[rule + 3:h - 1], ACCENT, 120)
        assert text.any() and abs(np.where(text)[1].mean() - 200) < 30
        # the scale: 10 x 50 logical px of magenta at the right edge,
        # its foot where the frame put it (100 frame px up = 50 px)
        mag = _near(a, MAGENTA, 30)
        ys, xs = np.where(mag)
        assert 400 < mag.sum() < 560, (zoom, mag.sum())
        assert xs.max() == 389 and ys.max() == 149, (zoom, xs.max(), ys.max())


def test_labels_and_rims_keep_their_size_as_the_map_grows(tmp_path):
    """A label is the same number of pixels at 1x and 3x and stays on the
    ground it names; a polygon's rim is as wide at 3x as at 1x while the
    polygon itself grows three times."""
    import numpy as np
    path = _frame(tmp_path)
    got = {}
    for zoom in (1.0, 3.0):
        a = _px(_paint(path, zoom, 0.5, 0.5))
        yel = _near(a, YELLOW, 60)
        ys, xs = np.where(yel)
        # the tie (400, 100) frame px: 1x -> (200, 50); 3x about the middle
        # -> (200, 200 * 0.5 - (200 - 100) * 1.5) = (200, -50): off the
        # top, so look at 1x only for position.
        got[zoom] = {"n": int(yel.sum()),
                     "c": (xs.mean(), ys.mean()) if len(xs) else None}
        red = _near(a, RED, 60)
        row = red[a.shape[0] // 2 - 10]
        runs = np.flatnonzero(np.diff(np.r_[0, row.astype(int), 0]))
        widths = runs[1::2] - runs[::2]
        got[zoom]["rim"] = int(widths.min()) if len(widths) else 0
        got[zoom]["span"] = (int(runs[0]), int(runs[-1])) if len(runs) else None
    assert got[1.0]["n"] > 30
    assert abs(got[1.0]["c"][0] - 200) < 3 and abs(got[1.0]["c"][1] - 50) < 3
    assert got[3.0]["n"] == 0, "a 3x view about the middle puts it off-pane"
    assert 1 <= got[1.0]["rim"] <= 4 and got[3.0]["rim"] == got[1.0]["rim"]
    # the box is 200 frame px wide: 100 px at 1x, 300 at 3x
    (l1, r1), (l3, r3) = got[1.0]["span"], got[3.0]["span"]
    assert 95 <= r1 - l1 <= 106 and 290 <= r3 - l3 <= 306

    # ...and zoomed about the label itself it is the same size it was
    a = _px(_paint(path, 3.0, 0.5, 0.25))
    yel = _near(a, YELLOW, 60)
    assert abs(int(yel.sum()) - got[1.0]["n"]) <= 0.15 * got[1.0]["n"]
    ys, xs = np.where(yel)
    assert abs(xs.mean() - 200) < 3 and abs(ys.mean() - 100) < 3


def test_a_double_size_save_has_twice_the_pixels_not_twice_the_type(tmp_path):
    import numpy as np
    path = _frame(tmp_path)
    one = _px(_paint(path, 1.0))
    two = _px(_paint(path, 1.0, k=2.0))
    assert two.shape[:2] == (400, 800)
    ys1, xs1 = np.where(_near(one, YELLOW, 60))
    ys2, xs2 = np.where(_near(two, YELLOW, 60))
    w1, h1 = np.ptp(xs1) + 1, np.ptp(ys1) + 1
    w2, h2 = np.ptp(xs2) + 1, np.ptp(ys2) + 1
    assert abs(w2 - 2 * w1) <= 3 and abs(h2 - 2 * h1) <= 3, (w1, h1, w2, h2)
    assert abs(xs2.mean() - 400) < 5 and abs(ys2.mean() - 100) < 5


def test_pointing_at_a_polygon_says_what_it_is(tmp_path):
    path = _frame(tmp_path)
    ov = nv.Overlay.for_frame(path)
    assert ov.hit(10, 10) == []
    got = ov.hit(400, 200)
    assert [i["event"] for i in got] == ["Severe Thunderstorm Warning"]
    text = nv.hit_text(got)
    assert "KHUN SV.W #0123" in text and "60 mph wind" in text
    img = G.ZoomPanImage()
    _kept.append(img)
    img.resize(400, 200)
    img.set_fill(True)
    from PyQt6.QtGui import QPixmap
    img.set_frame(QPixmap(path), ov)
    from PyQt6.QtCore import QPoint
    assert "SV.W" in img.hazards_at(QPoint(200, 100))
    assert img.hazards_at(QPoint(20, 20)) == ""


def test_a_rim_without_a_fill_still_says_what_it_is(tmp_path):
    """The NEXRAD polygons are rims only since 2026-09-29; the hover asked
    the fill patch, so pointing inside a warning would have said nothing."""
    path = _frame(tmp_path, name="rim.png")
    spec = json.load(open(no.paths(path)[0]))
    spec["polys"][0]["fill"] = None
    no.write(spec, path)
    ov = nv.Overlay.for_frame(path)
    got = ov.hit(400, 200)
    assert [i["event"] for i in got] == ["Severe Thunderstorm Warning"]


def test_a_frame_with_no_overlay_is_shown_as_it_is(tmp_path):
    """Frames drawn before overlays existed (and the VWP) have none: the
    pane shows the picture whole, as it always did."""
    img = QImage(80, 40, QImage.Format.Format_RGB32)
    img.fill(QColor(10, 200, 10))
    path = str(tmp_path / "old.png")
    img.save(path, "PNG")
    assert nv.Overlay.for_frame(path) is None
    out = _px(nv.compose([(0, 0, 80, 40, QImage(path), None,
                           (1.0, 0.5, 0.5), True)], (80, 40)))
    assert _near(out, (10, 200, 10), 10).mean() > 0.99


def test_save_paints_every_pane_at_its_zoom_with_its_own_bar(tmp_path):
    """A dual view zoomed to 2x: each saved frame is the grid as it stands,
    both panes at 2x, each with its bar; the linked pane on its scan for
    that time."""
    import numpy as np
    main = [(f"2026-09-21T20:{m:02d}:00+00:00",
             _frame(tmp_path, f"n0b_{m}.png")) for m in (40, 45, 50)]
    vel = [(f"2026-09-21T20:{m:02d}:00+00:00",
            _frame(tmp_path, f"n0g_{m}.png", with_key=False))
           for m in (39, 44)]
    v = G.NexradSiteViewer()
    _kept.append(v)
    v.resize(900, 330)
    v.show()
    app.processEvents()
    v.begin("KHTX · Base Reflectivity (N0B) · last 3 scans", depth=3,
            code="N0B")
    v.add_frames(main)
    v.finish()
    v.set_pane_count(2)
    pane = v.pane(1)
    pane.begin("N0G", 2, sig=("KHTX", "N0G"))
    pane.add_frames(vel)
    for _ in range(5):
        app.processEvents()
    v._img.set_view(2.0, 0.5, 0.5)
    v._follow_view(v._img)
    plan = v.export_plan(site="KHTX")
    assert plan["codes"] == ["N0B", "N0G"]
    assert [f["name"] for f in plan["frames"]] == [
        "khtx_n0b-n0g_20260921_2040.png", "khtx_n0b-n0g_20260921_2045.png",
        "khtx_n0b-n0g_20260921_2050.png"]
    cells = plan["frames"][-1]["cells"]
    assert [c["view"][0] for c in cells] == [2.0, 2.0]
    assert cells[1]["path"] == vel[-1][1], "the linked pane's scan for 20:50"
    assert plan["frames"][0]["cells"][1]["path"] == vel[0][1]
    (x0, y0, w0, h0), (x1, y1, w1, h1) = (c["rect"] for c in cells)
    assert y0 == y1 == 0 and x1 > x0 + w0 - 1
    out = nv.render_plan(plan, str(tmp_path), 1.0)
    assert len(out) == 3
    img = QImage(out[-1]).convertToFormat(QImage.Format.Format_RGB888)
    assert (img.width(), img.height()) == tuple(plan["size"])
    a = _px(img)
    for x, w in ((x0, w0), (x1, w1)):
        foot = a[h0 - 3, x + 5:x + w - 5]
        assert (foot == 0).all(), "each pane's bar, at its own foot"
        rule = a[int(h0 - 19.2 + 0.5), x + 5:x + w - 5]
        assert _near(rule, ACCENT, 60).mean() > 0.95


def test_the_save_dialog_offers_twice_the_pixels():
    import fb_nexrad_tools_gui as ntg
    dlg = ntg.SaveDialog(None, 12, size=(900, 330))
    _kept.append(dlg)
    assert dlg.scale == 1.0
    assert dlg.sizes.count() == 2 and "900×330" in dlg.sizes.itemText(0)
    assert "1800×660" in dlg.sizes.itemText(1)
    dlg.sizes.setCurrentIndex(1)
    assert dlg.scale == 2.0
    assert ntg.SaveDialog(None, 12).sizes is None


def test_a_lane_makes_overlay_frames_only_when_asked(monkeypatch, tmp_path):
    """--overlay is opt-in, in slots of its own: an app already running
    (old code in memory, lanes from the files on disk) keeps getting the
    frames it knows how to show."""
    import datetime as dt
    v = dt.datetime(2026, 9, 21, 20, 50, tzinfo=dt.timezone.utc)
    baked = rn.panel_frame_path("KHTX", "N0B", v, True, view_km=300,
                                aspect=2.0, pane_h=500)
    ov = rn.panel_frame_path("KHTX", "N0B", v, True, view_km=300,
                             aspect=2.0, pane_h=500, overlay=True)
    assert ov == baked[:-4] + "_ov.png"
    seen = []
    files = [("Level3_HTX_N0B_20260921_2050.nids", "u")]
    monkeypatch.setattr(rn, "recent_nexrad_files", lambda i, c, n: files)
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    monkeypatch.setattr(rn, "download_nids",
                        lambda url, fname, i, c, timeout=60: fname)
    monkeypatch.setattr(rn, "_panel_window_km", lambda p: 300.0)
    monkeypatch.setattr(rn, "_say", lambda *a: None)

    def render(nids, icao, code, out, **kw):
        seen.append((os.path.basename(kw.get("layers_to") or ""),
                     kw.get("overlay_to")))
        open(out, "wb").write(b"png")
    monkeypatch.setattr(rn, "render_ppi", render)
    rn.panel("KHTX", "N0B", 1, wwa=False)
    rn.panel("KHTX", "N0B", 1, wwa=False, overlay=True)
    (plain, none), (named, to) = seen
    assert none is None and not plain.endswith("_ov.png")
    assert named.endswith("_ov.png") and to.endswith(named)


def test_the_pane_asks_its_lanes_for_overlays():
    class _Owner:
        NEXRAD_VIEW_KM = 300

        def _nexrad_aspect(self):
            return 2.0

        def _nexrad_pane_h(self):
            return 500
    a = G.WeatherLauncherApp._nexrad_panel_args(_Owner(), "KHTX", "N0B",
                                                24, True)
    assert "--overlay" in a


def test_an_overlay_render_keeps_its_writing_out_of_the_picture(
        monkeypatch, tmp_path):
    """A real render with a warning and a statement on it: the PNG has no
    bar, no chip and no rim in it, and the overlay beside it has them all --
    the chip and the stamp tied to their polygons, the bar's line, the
    scale as its own picture."""
    import numpy as np
    from PIL import Image
    if not (rn._HAVE_WWA and rn._HAVE_THEME):
        pytest.skip("wwa_overlay / the map theme do not import here")
    monkeypatch.setenv("FB_NO_TOPO", "1")
    monkeypatch.setattr(rn, "read_level3", lambda _p: dict(
        kind="radial", az=np.linspace(0, 360, 37), rng=np.linspace(0, 200, 41),
        data=np.ma.masked_all((36, 40)), rf=None, valid=None, el=0.5,
        lat=None, lon=None, vcp=212, op_mode=2))
    lat, lon = rn.SITES["KHTX"][2], rn.SITES["KHTX"][3]
    box = [(lon - .4, lat - .3), (lon + .1, lat - .3), (lon + .1, lat + .1),
           (lon - .4, lat + .1)]
    box2 = [(x + .8, y) for x, y in box]
    alerts = [
        {"event": "Special Weather Statement", "color": "#7FFF00",
         "rings": [box2], "rank": 21, "tag": '40 mph  0.88" hail',
         "id": "SPSHUN", "expires": "21:15Z", "hazard": "40 mph gusts"},
        {"event": "Severe Thunderstorm Warning", "color": "#A50000",
         "rings": [box], "rank": 50, "tag": "", "id": "KHUN SV.W #0123",
         "expires": "21:30Z", "hazard": "60 mph wind"}]
    frames = {}
    for name, to in (("baked", None), ("ov", "ov")):
        f = str(tmp_path / f"{name}.png")
        rn.render_ppi("x.nids", "KHTX", "N0B", f, wwa=True,
                      wwa_alerts=[dict(a) for a in alerts], counties=False,
                      view_km=300, aspect=2.0, pane_h=300, layers_to=f,
                      overlay_to=f if to else None)
        frames[name] = np.asarray(Image.open(f).convert("RGB")).astype(int)
    b, o = frames["baked"], frames["ov"]
    # the statement's chartreuse (rim and chip) is in the baked frame only
    assert _near(b, (127, 255, 0), 30).sum() > 200
    assert _near(o, (127, 255, 0), 30).sum() == 0
    # the baked frame's foot is the bar (black); the overlay frame's is map
    assert (b[-3] == 0).mean() > 0.8 and (o[-3] == 0).mean() < 0.2
    spec = json.load(open(no.paths(str(tmp_path / "ov.png"))[0]))
    assert spec["bar"]["line"].startswith("NEXRAD KHTX")
    assert "VCP 212" in spec["bar"]["line"]
    assert os.path.exists(tmp_path / spec["key"]["png"])
    assert spec["key"]["side"] == "right"
    kinds = {lb["kind"] for lb in spec["labels"]}
    assert {"wwa", "ring", "city"} <= kinds, kinds
    wwa = {lb["text"]: lb for lb in spec["labels"] if lb["kind"] == "wwa"}
    assert set(wwa) == {"SV.W", '40 mph  0.88" hail'}
    # the stamp stands on its box's edge, the chip at its middle -- ties in
    # frame px that sit on the polygon's own outline / inside it
    polys = {p["info"]["event"]: p for p in spec["polys"] if p.get("info")}
    # rims only: no fill, no hatch (Evan, 2026-09-29)
    assert not [p for p in spec["polys"] if p.get("fill") or p.get("hatch")]
    for ev, text in (("Severe Thunderstorm Warning", "SV.W"),
                     ("Special Weather Statement", '40 mph  0.88" hail')):
        xs = [x for r in polys[ev]["rings"] for x, _y in r]
        ys = [y for r in polys[ev]["rings"] for _x, y in r]
        tx, ty = wwa[text]["tie"]
        assert min(xs) - 1 <= tx <= max(xs) + 1, ev
        assert min(ys) - 1 <= ty <= max(ys) + 1, ev
    assert wwa["SV.W"]["tie"][1] == pytest.approx(min(
        y for r in polys["Severe Thunderstorm Warning"]["rings"]
        for _x, y in r), abs=2.0), "the stamp stands on the box's top edge"
    assert any(ln.get("mark") == "+" for ln in spec["lines"])
    assert any(lb["text"] == "50 NMI" for lb in spec["labels"])
    # the statement's rim is dashed, the warning's cased black and white
    rims = [p for p in spec["polys"] if p.get("edge") and not p.get("fill")]
    assert any(p["dash"] for p in rims)
    assert any(len(p["casing"]) == 2 for p in rims)


def test_a_frames_overlay_is_pruned_with_it(tmp_path):
    import time as _t
    d = str(tmp_path)
    old = [os.path.join(d, f"k_n0b_{k:04d}_ov.png") for k in range(3)]
    for k, p in enumerate(old):
        for q in (p, *no.paths(p)):
            open(q, "wb").close()
            os.utime(q, (_t.time() - 100 + k, _t.time() - 100 + k))
    rn._prune_cache(d, keep=2, suffix=".png")
    left = sorted(os.listdir(d))
    assert not any(f.startswith("k_n0b_0000") for f in left), left
    assert len(left) == 6


def test_the_warnings_list_carries_storm_statements_after_warnings(
        monkeypatch):
    """Evan: the green polygons were not in the ⚠ list. A storm-based SPS
    is listed after the warnings; a zone-wide one (no polygon) is not."""
    import nexrad_tools as nt
    import requests

    def feat(event, poly=True):
        f = {"id": event, "properties": {
            "event": event, "areaDesc": "Madison, AL",
            "parameters": {"AWIPSidentifier": ["SPSHUN"],
                           "maxWindGust": ["40 MPH"],
                           "maxHailSize": ["0.88"]},
            "senderName": "NWS Huntsville AL",
            "sent": "2026-09-21T20:40:00+00:00",
            "expires": "2026-09-21T21:15:00+00:00"}}
        f["geometry"] = ({"type": "Polygon", "coordinates": [[
            [-86.8, 34.6], [-86.4, 34.6], [-86.4, 34.9], [-86.8, 34.6]]]}
            if poly else None)
        return f

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"features": [feat("Special Weather Statement"),
                                 feat("Special Weather Statement", False),
                                 feat("Severe Thunderstorm Warning")]}
    asked = {}

    def get(url, params=None, **k):
        asked.update(params or {})
        return _R()
    monkeypatch.setattr(requests, "get", get)
    rows = nt.active_warnings()
    assert "Special Weather Statement" in asked["event"]
    assert [r["event"] for r in rows] == ["Severe Thunderstorm Warning",
                                          "Special Weather Statement"]
    sps = rows[1]
    assert sps["wind"] == "40 MPH" and sps["hail"] == "0.88 in"
    assert sps["radars"] and sps["radars"][0] == "KHTX"


# --------------------------------------------------------------------------
# --vector-map: the map's own lines and the towns, drawn by the pane
# --------------------------------------------------------------------------
def _map_frame(tmp_path, name="m.png"):
    """_frame plus a shared map layer: one white road across the middle and
    three towns, biggest first."""
    path = _frame(tmp_path, name, with_key=False)
    body = {"v": no.VERSION, "size": [800, 400], "dpi": 192.0,
            "km_per_px": 0.6,
            "layers": [{"z": 11.0, "color": [255, 255, 255, 255], "lw": 1.0,
                        "dash": None, "lines": [[[0, 300], [800, 300]]]}],
            "towns": [["Bigtown", 200.0, 120.0, 60000],
                      ["Midtown", 250.0, 200.0, 12000],
                      ["Smallville", 260.0, 150.0, 1500]]}
    spec = no.read(path)
    spec = dict(spec, basemap=no.write_basemap(body, path))
    no.write(spec, path)
    no._READ.clear()
    return path


def test_the_maps_lines_stay_thin_as_the_map_grows(tmp_path):
    """A road is stroked by the pane: at 3x it is a little heavier (so an
    echo does not swallow it), never three times as wide."""
    import numpy as np
    path = _map_frame(tmp_path)
    widths = {}
    for zoom, cy in ((1.0, 0.5), (3.0, 0.75)):
        a = _px(_paint(path, zoom, 0.5, cy))
        col = a[:, 20].sum(axis=-1) > 330        # lighter than the gray map
        runs = np.flatnonzero(np.diff(np.r_[0, col.astype(int), 0]))
        widths[zoom] = int((runs[1::2] - runs[::2]).max()) if len(runs) else 0
    assert 1 <= widths[1.0] <= 3, widths
    assert widths[1.0] <= widths[3.0] <= widths[1.0] + 2, widths


def test_towns_come_in_as_the_view_closes_in(tmp_path):
    """None at the whole scan (the frame's own cities are that), the big
    ones first, the small ones only once the pane spans little enough."""
    path = _map_frame(tmp_path)
    ov = nv.Overlay.for_frame(path)
    assert ov.basemap is not None and len(ov.basemap.towns) == 3

    def named(zoom, cx, cy):
        from PyQt6.QtGui import QTransform
        pl = nv.placement(800, 400, 400, 200, zoom, cx, cy, True)
        s, ox, oy = pl[0], pl[1], pl[2]
        got = nv._place_towns(ov, ov.basemap, QTransform(s, 0, 0, s, ox, oy),
                              400, 200, zoom, nv.SpriteCache(), 1.0)
        return [item["text"] for _x, _y, _r, _g, item in got]
    assert named(1.0, 0.5, 0.5) == []
    # 2x: the pane spans 400 frame px * 0.6 km = 240 km -> 5,000 and up
    assert named(2.0, 0.3, 0.4) == ["Bigtown", "Midtown"]
    # 5x: ~96 km -> everything
    assert "Smallville" in named(5.0, 0.3, 0.37)


def test_a_moving_view_reuses_the_map_it_drew_and_settles_sharp(tmp_path):
    """Mid-glide the pane moves the layer it last stroked instead of
    stroking the whole map again; the settled view is stroked afresh."""
    path = _map_frame(tmp_path)
    ov = nv.Overlay.for_frame(path)
    base = QImage(path)
    cache = nv.SpriteCache()
    img = QImage(400, 200, QImage.Format.Format_RGB32)
    from PyQt6.QtGui import QPainter

    def go(zoom, moving):
        p = QPainter(img)
        nv.paint(p, 400, 200, base, ov, zoom, 0.5, 0.75, True,
                 sprites=cache, moving=moving)
        p.end()
    go(2.0, False)
    assert len(cache.layers) == 1
    go(2.1, True)
    assert len(cache.layers) == 1, "a moving view strokes nothing new"
    a = _px(img)
    assert _near(a, (255, 255, 255), 90).any(), "the road still shows"
    go(2.1, False)
    assert len(cache.layers) == 2


def test_a_vector_map_render_leaves_lines_and_towns_to_the_pane(
        monkeypatch, tmp_path):
    import numpy as np
    from PIL import Image
    if not rn._HAVE_THEME:
        pytest.skip("the map theme does not import here")
    if no.gazetteer() is None:
        pytest.skip("catalogs/nexrad_towns.npz is not baked")
    monkeypatch.setenv("FB_NO_TOPO", "1")
    monkeypatch.setattr(rn, "read_level3", lambda _p: dict(
        kind="radial", az=np.linspace(0, 360, 37), rng=np.linspace(0, 200, 41),
        data=np.ma.masked_all((36, 40)), rf=None, valid=None, el=0.5,
        lat=None, lon=None, vcp=212, op_mode=2))
    shots = {}
    for name, vm in (("ov", False), ("ovm", True)):
        f = str(tmp_path / f"{name}.png")
        rn.render_ppi("x.nids", "KHTX", "N0B", f, wwa=False, counties=True,
                      view_km=300, aspect=2.0, pane_h=300, layers_to=f,
                      overlay_to=f, vector_map=vm)
        shots[name] = np.asarray(Image.open(f).convert("RGB")).astype(int)
    white = lambda a: int(_near(a, (255, 255, 255), 20).sum())
    assert white(shots["ov"]) > 300, "roads are in an --overlay picture"
    assert white(shots["ovm"]) < 20, "and out of a --vector-map one"
    spec = no.read(str(tmp_path / "ovm.png"))
    body = no.read_basemap(str(tmp_path / "ovm.png"), spec["basemap"])
    assert body["km_per_px"] > 0
    zs = sorted(L["z"] for L in body["layers"])
    assert 2.2 in zs and 11.0 in zs, zs          # counties ... roads
    names = [t[0] for t in body["towns"]]
    for town in ("Decatur", "Madison", "Scottsboro", "Guntersville"):
        assert town in names, town
    # the frame already names Huntsville, AL: no second "Huntsville" at it
    # (Huntsville, AR, off at the window's west edge, is its own town)
    hx, hy = next(lb["tie"] for lb in spec["labels"]
                  if lb["text"] == "Huntsville")
    assert not [t for t in body["towns"] if t[0] == "Huntsville"
                and abs(t[1] - hx) < 120 and abs(t[2] - hy) < 120]
    pops = [t[3] for t in body["towns"]]
    assert pops == sorted(pops, reverse=True)
    assert no.read(str(tmp_path / "ov.png")).get("basemap") is None


def test_the_vector_map_is_asked_for_and_filed_apart(monkeypatch, tmp_path):
    import datetime as dt
    v = dt.datetime(2026, 9, 21, 20, 50, tzinfo=dt.timezone.utc)
    ov = rn.panel_frame_path("KHTX", "N0B", v, True, overlay=True)
    ovm = rn.panel_frame_path("KHTX", "N0B", v, True, overlay=True,
                              vector_map=True)
    assert ovm == ov[:-7] + "_ovmg.png"
    seen = []
    monkeypatch.setattr(rn, "recent_nexrad_files", lambda i, c, n: [
        ("Level3_HTX_N0B_20260921_2050.nids", "u")])
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    monkeypatch.setattr(rn, "download_nids",
                        lambda url, fname, i, c, timeout=60: fname)
    monkeypatch.setattr(rn, "_panel_window_km", lambda p: 300.0)
    monkeypatch.setattr(rn, "_say", lambda *a: None)

    def render(nids, icao, code, out, **kw):
        seen.append(kw.get("vector_map"))
        open(out, "wb").write(b"png")
    monkeypatch.setattr(rn, "render_ppi", render)
    rn.panel("KHTX", "N0B", 1, wwa=False, overlay=True, vector_map=True)
    rn.panel("KHTX", "N0B", 1, wwa=False, vector_map=True)
    assert seen == [True, False], "no map layer without an overlay"

    class _Owner:
        NEXRAD_VIEW_KM = 300

        def _nexrad_aspect(self):
            return 2.0

        def _nexrad_pane_h(self):
            return 500
    a = G.WeatherLauncherApp._nexrad_panel_args(_Owner(), "KHTX", "N0B",
                                                24, True)
    assert "--vector-map" in a


def test_linked_panes_follow_a_glide_and_settle_with_it(tmp_path):
    import time as _time
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QWheelEvent
    frames = [(f"2026-09-21T20:{m:02d}:00+00:00",
               _frame(tmp_path, f"g_{m}.png")) for m in (40, 45)]
    v = G.NexradSiteViewer()
    _kept.append(v)
    v.resize(900, 330)
    v.show()
    app.processEvents()
    v.begin("KHTX · N0B", depth=2, code="N0B")
    v.add_frames(frames)
    v.set_pane_count(2)
    pane = v.pane(1)
    pane.begin("N0G", 2, sig=("KHTX", "N0G"))
    pane.add_frames(frames)
    app.processEvents()
    at = QPointF(200, 150)
    v._img.wheelEvent(QWheelEvent(
        at, at, QPoint(0, 0), QPoint(0, 360), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    moving = []
    deadline = _time.monotonic() + 2.0
    while v._img._glide is not None and _time.monotonic() < deadline:
        app.processEvents()
        _time.sleep(0.005)
        moving.append(pane.img.moving)
    app.processEvents()
    assert any(moving), "the follower knew the view was traveling"
    assert not pane.img.moving and not v._img.moving
    assert pane.img.view() == pytest.approx(v._img.view())
