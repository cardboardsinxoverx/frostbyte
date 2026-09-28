"""The NEXRAD pane's key marker: the value under the cursor on the scale.

Evan, 2026-09-28: "have a bar that scrolls up and down the colorbar (white
highlighted in black) that shows you the value of whatever the mouse cursor
is on top of". On the radar pane the number comes out of the frame's INDEX
layer (the gray the threshold floor already reads), never out of its colors,
and the rule stands on the key's own ladder -- where the lane now says the
ladder is, or, on a frame drawn before it said, where it measures to be.
The marker is the pane's, not paint()'s: Save must never carry it.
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

import numpy as np
import pytest
from PIL import Image
from PyQt6.QtCore import QPointF
from PyQt6.QtGui import QColor, QImage, QPixmap

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G                                       # noqa: E402
import fb_nexrad_view as nv                                     # noqa: E402
import nexrad_overlay as no                                     # noqa: E402
import nexrad_tools                                             # noqa: E402
import radar_nexrad as rn                                       # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
_kept = []

LO, HI = -30.0, 75.0
STEP = (HI - LO) / 253.0
BOUNDS = [float(b) for b in range(-30, 80, 5)]
# the key picture: 40 x 200, its ladder's body at columns 20..30, rows
# 20..180 -- a pointed cap either end, ticks off to the left
BODY = (20.0, 20.0, 30.0, 180.0)
BOX = [740.0, 150.0, 780.0, 350.0]


def _key_png(path):
    a = np.zeros((200, 40, 4), np.uint8)
    a[20:180, 20:30] = (200, 60, 60, 255)                     # the body
    for i in range(10):                                       # the points
        half = max(0, 4 - i // 2)           # tapering from its base
        a[19 - i, 25 - half:25 + half] = (0, 0, 0, 255)
        a[180 + i, 25 - half:25 + half] = (0, 0, 0, 255)
    for y in range(30, 180, 30):                              # tick labels
        a[y - 3:y + 3, 4:14:2] = (255, 255, 255, 255)
    Image.fromarray(a, "RGBA").save(path)


def _frame(tmp_path, name="f.png", scale=True, g=200):
    """An 800 x 400 frame at 192 dpi (400 x 200 on the pane) with its index
    layer: gray `g` over the middle of the frame, no echo elsewhere."""
    path = str(tmp_path / name)
    QImage(800, 400, QImage.Format.Format_RGB32).save(path, "PNG")
    clear_p, idx_p = nexrad_tools.layer_paths(path)
    Image.new("RGB", (800, 400), (20, 20, 20)).save(clear_p)
    idx = np.zeros((400, 800), np.uint8)
    idx[150:250, 300:500] = g
    Image.fromarray(idx, "L").save(idx_p)
    with open(tmp_path / "table.json", "w") as f:
        json.dump({"key": "refl", "lo": LO, "step": STEP,
                   "symmetric": False}, f)
    kp = no.paths(path)[1]
    _key_png(kp)
    key = {"png": os.path.basename(kp), "box": list(BOX), "side": "right"}
    if scale:
        key["scale"] = {"bounds": BOUNDS, "extend": "both", "unit": "dBZ",
                        "body": [BOX[0] + BODY[0], BOX[1] + BODY[1],
                                 BOX[0] + BODY[2], BOX[1] + BODY[3]]}
    no.write({"v": no.VERSION, "size": [800, 400], "dpi": 192.0,
              "polys": [], "lines": [], "dots": [], "icons": [],
              "labels": [], "pins": [], "key": key}, path)
    return path


def _pane(path):
    img = G.ZoomPanImage()
    _kept.append(img)
    img.resize(400, 200)
    img.set_frame(QPixmap(path), nv.Overlay.for_frame(path))
    return img


def _want(g):
    return LO + (g - 0.5) * STEP


# --- the number -----------------------------------------------------------
def test_the_number_is_the_index_layers_gray(tmp_path):
    path = _frame(tmp_path)
    v, over = nexrad_tools.value_at(path, 0.5, 0.5)
    assert v == pytest.approx(_want(200)) and not over
    assert nexrad_tools.value_at(path, 0.05, 0.05) is None, "no echo there"
    assert nexrad_tools.value_at(path, 1.2, 0.5) is None, "off the frame"
    # the reader's floor took it off the picture: it reads nothing either
    assert nexrad_tools.value_at(path, 0.5, 0.5, floor=_want(200) + 1) is None
    assert nexrad_tools.value_at(path, 0.5, 0.5, floor=_want(200) - 1)
    top = _frame(tmp_path, "top.png", g=255)
    v, over = nexrad_tools.value_at(top, 0.5, 0.5)
    assert over and v == pytest.approx(HI)


def test_the_tag_says_what_one_step_can_tell_apart(tmp_path):
    path = _frame(tmp_path)
    assert nexrad_tools.value_text(path, 42.26, unit="dBZ") == "42.3 dBZ"
    assert nexrad_tools.value_text(path, 75.0, True, unit="dBZ") == \
        "≥75.0 dBZ"
    assert nexrad_tools.value_text(path, -0.02, unit="") == "0.0"


# --- the ladder -----------------------------------------------------------
def test_an_older_frame_is_measured_to_the_same_ladder(tmp_path):
    new = nv.key_scale(nv.Overlay.for_frame(_frame(tmp_path, "new.png")))
    old = nv.key_scale(nv.Overlay.for_frame(
        _frame(tmp_path, "old.png", scale=False)))
    assert new["body"] == pytest.approx(BODY)
    assert old["body"] == pytest.approx(BODY, abs=1.0), \
        "the key's tall opaque column, between its points"
    # an old table: the index's even span, which IS refl's scale
    assert old["bounds"] == pytest.approx([LO, HI])
    for v in (-30.0, -2.5, 42.0, 75.0):
        assert nv.key_frac(old, v) == pytest.approx(nv.key_frac(new, v))


def test_bins_are_even_on_the_ladder_whatever_their_width():
    sc = {"bounds": [0.2, 0.45, 0.65, 0.75, 0.8], "extend": "both"}
    assert nv.key_frac(sc, 0.45) == pytest.approx(0.25)
    assert nv.key_frac(sc, 0.775) == pytest.approx(0.875)
    assert nv.key_frac(sc, 0.9) > 1.0 and nv.key_frac(sc, 0.1) < 0.0


# --- the pane -------------------------------------------------------------
def _grab_rows(img, x):
    shot = img.grab().toImage()
    return [shot.pixelColor(x, y) for y in range(shot.height())]


def test_hovering_the_pane_stands_the_marker_on_its_rung(tmp_path):
    path = _frame(tmp_path)
    img = _pane(path)
    assert img.hover_value() is None
    img._set_hover(QPointF(200.0, 100.0))           # the echo, mid-frame
    v, text = img.hover_value()
    assert v == pytest.approx(_want(200))
    assert text == f"{_want(200):.1f} dBZ"
    # where the rule must be: on the key's body, at the value's bin
    r = nv.key_rect(img._ov, img.width(), img.height())
    s = r.width() / 40.0
    top, foot = r.top() + BODY[1] * s, r.top() + BODY[3] * s
    y = round(foot - nv.key_frac(nv.key_scale(img._ov), v) * (foot - top))
    x = int(r.left() + 25 * s)
    col = _grab_rows(img, x)
    for row in (y - 1, y):
        assert min(col[row].red(), col[row].green(), col[row].blue()) >= 235
    for row in (y - 3, y + 2):
        assert max(col[row].red(), col[row].green(), col[row].blue()) <= 30
    # no echo under the cursor, or off the pane: no marker
    img._set_hover(QPointF(20.0, 20.0))
    assert img.hover_value() is None
    img._set_hover(QPointF(200.0, 100.0))
    img._set_hover(None)
    assert img.hover_value() is None


def test_the_threshold_hides_the_number_with_the_echo(tmp_path):
    path = _frame(tmp_path)
    img = _pane(path)
    img.value_floor = _want(200) + 2.0
    img.set_frame(QPixmap(path), nv.Overlay.for_frame(path))
    img._set_hover(QPointF(200.0, 100.0))
    assert img.hover_value() is None


def test_save_never_carries_the_marker(tmp_path):
    path = _frame(tmp_path)
    img = _pane(path)
    ov = nv.Overlay.for_frame(path)

    def _save():
        return nv.compose([(0, 0, 400, 200, QImage(path), ov,
                            (1.0, 0.5, 0.5), True)], (400, 200), 1.0)

    before = _save()
    img._set_hover(QPointF(200.0, 100.0))
    assert img.hover_value() is not None
    assert _save() == before


# --- the lane -------------------------------------------------------------
def test_the_lane_writes_down_the_ladder_it_drew(monkeypatch, tmp_path):
    """A real overlay render: the key says where its colorbar's body is and
    what it spans, the table says the same bins, and both agree with what
    the key picture measures to."""
    if not (rn._HAVE_WWA and rn._HAVE_THEME):
        pytest.skip("wwa_overlay / the map theme do not import here")
    monkeypatch.setenv("FB_NO_TOPO", "1")
    data = np.ma.masked_all((36, 40))
    data[10:14, 10:20] = 42.0
    monkeypatch.setattr(rn, "read_level3", lambda _p: dict(
        kind="radial", az=np.linspace(0, 360, 37), rng=np.linspace(0, 200, 41),
        data=data, rf=None, valid=None, el=0.5, lat=None, lon=None,
        vcp=212, op_mode=2))
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    f = str(tmp_path / "ov.png")
    rn.render_ppi("x.nids", "KHTX", "N0B", f, wwa=False, counties=False,
                  view_km=300, aspect=1.0, pane_h=650, layers_to=f,
                  overlay_to=f)
    rn.write_table("KHTX", "N0B")
    spec = json.load(open(no.paths(f)[0]))
    sc = spec["key"]["scale"]
    style = rn.product_style("N0B")
    assert sc["bounds"] == [float(b) for b in style["bounds"]]
    assert sc["extend"] == style["extend"] and sc["unit"] == style["unit"]
    table = json.load(open(tmp_path / "table.json"))
    assert table["bounds"] == sc["bounds"] and table["unit"] == sc["unit"]
    ov = nv.Overlay.for_frame(f)
    exact = nv.key_scale(ov)["body"]
    measured = nv._measure_body(ov.key[0])
    assert measured == pytest.approx(exact, abs=1.5)
    # and the echo reads back as what was drawn
    idx = np.asarray(Image.open(nexrad_tools.layer_paths(f)[1]).convert("L"))
    ys, xs = np.nonzero(idx)
    assert len(ys), "the echo reached the index layer"
    v, _over = nexrad_tools.value_at(f, (xs[0] + 0.5) / idx.shape[1],
                                     (ys[0] + 0.5) / idx.shape[0])
    assert abs(v - 42.0) <= table["step"]
