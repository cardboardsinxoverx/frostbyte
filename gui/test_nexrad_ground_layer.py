"""The NEXRAD pane's ground layer (fb_nexrad_view._paint_ground).

Evan, 2026-09-25: "the radar tab of the app is laggy, as in how the cursor
changes or how it highlights what you want to click on." KDIX under a coastal
storm carried ~3000 zone-warning polygons per frame, and every paint stroked
all of them -- 234 ms a repaint, 51 ms even for a button's hover repainting a
corner of the scan, two panes looping at 8 fps. The map's lines were already
drawn once per view; now everything under the towns rides in that same
layer, keyed by what it is, so a loop under unchanged warnings paints it once.

These pin the sharing: frames with the same warnings share one layer, new
warnings make a new one, draw order under the towns holds, and one map name
is one Basemap whichever product folder it was read from.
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
import copy
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import Qt                                   # noqa: E402
from PyQt6.QtGui import QImage, QPainter                      # noqa: E402
from PyQt6.QtWidgets import QApplication                      # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

import fb_nexrad_view as nv                                   # noqa: E402

W, H = 400, 300


def _spec(fill=(255, 0, 0, 120)):
    box = [[100, 100], [300, 100], [300, 250], [100, 250]]
    return {
        "size": [W, H],
        "lines": [{"pts": [[0, 150], [400, 150]], "lw": 0.7,
                   "color": [0, 191, 255, 140], "z": 11.5}],
        "labels": [{"kind": "ring", "text": "50 NMI", "tie": [200, 150],
                    "z": 11.5, "pt": 7.0, "color": [0, 191, 255, 255]},
                   {"kind": "wwa", "text": "SVR", "tie": [200, 120],
                    "z": 15.0, "pt": 7.0, "color": [255, 255, 255, 255]}],
        "polys": [{"rings": [box], "fill": list(fill), "edge": [255, 0, 0, 255],
                   "lw": 1.5, "hatch": "///", "casing": [[3.0, [0, 0, 0, 255]]],
                   "z": 12.0}],
    }


def _paint(ov, cache, zoom=1.0):
    img = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.black)
    pix = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    pix.fill(Qt.GlobalColor.darkGreen)
    p = QPainter(img)
    nv.paint(p, W, H, pix, ov, zoom=zoom, sprites=cache)
    p.end()
    return img


def test_everything_under_the_towns_is_ground():
    ov = nv.Overlay(_spec(), "/nonexistent/frame.png")
    kinds = [k for _z, k, _o in ov.items[:ov.vec_n]]
    # The ring, its label and the polygon -- in the renderer's order -- but
    # not the warning chip, which sits over the towns.
    assert kinds == ["line", "label", "poly"]
    assert ov.items[ov.vec_n][1] == "label"
    assert ov.items[ov.vec_n][2]["kind"] == "wwa"


def test_a_loop_under_the_same_warnings_shares_one_layer():
    cache = nv.SpriteCache()
    a = nv.Overlay(_spec(), "/nonexistent/a.png")
    b = nv.Overlay(copy.deepcopy(_spec()), "/nonexistent/b.png")
    assert a is not b and a.vec_sig == b.vec_sig
    _paint(a, cache)
    _paint(b, cache)
    assert len(cache.layers) == 1


def test_new_warnings_keep_the_map_and_stamp_their_own_polygons():
    """Since each scan wears its own warnings (2026-09-29), a loop's ground
    changed a dozen times a lap and a layer keyed by all of it missed on
    nearly every frame -- the map stroked again each step, and the loop
    could not go faster than that (Evan: the FPS "doesn't change fps"). The
    map is one layer whatever the warnings; each polygon is drawn once per
    view and stamped."""
    cache = nv.SpriteCache()
    a = nv.Overlay(_spec(), "/nonexistent/a.png")
    b = nv.Overlay(_spec(fill=(0, 0, 255, 120)), "/nonexistent/b.png")
    assert a.vec_sig != b.vec_sig and a.static_sig == b.static_sig
    _paint(a, cache)
    _paint(b, cache)
    assert len(cache.layers) == 1, "the map was drawn again for new warnings"
    assert len(cache.polys) == 2
    _paint(a, cache)
    assert len(cache.polys) == 2, "a polygon already drawn was drawn again"


def test_the_layer_is_the_picture_it_replaced():
    """The ground through the layer against the same items drawn straight
    onto the pane (the painter as it was): compositing rounding only."""
    ov = nv.Overlay(_spec(), "/nonexistent/a.png")
    got = _paint(ov, nv.SpriteCache(), zoom=1.6)
    ov.vec_n = 0                   # nothing in the layer: all drawn live
    want = _paint(ov, nv.SpriteCache(), zoom=1.6)
    worst = 0
    for y in range(0, H, 3):
        for x in range(0, W, 3):
            c, d = got.pixelColor(x, y), want.pixelColor(x, y)
            worst = max(worst, abs(c.red() - d.red()),
                        abs(c.green() - d.green()), abs(c.blue() - d.blue()))
    assert worst <= 4


def test_one_map_name_is_one_basemap_across_product_folders(tmp_path):
    body = {"size": [W, H], "km_per_px": 0.5, "towns": [],
            "layers": [{"z": 2.0, "color": [255, 255, 255, 255], "lw": 0.5,
                        "lines": [[[0, 0], [100, 100]]]}]}
    name = "_map_testgroundlayer1.json"
    frames = []
    for prod in ("N0B", "L2VEL_E005"):
        d = tmp_path / prod
        d.mkdir()
        (d / name).write_text(json.dumps(body))
        frames.append(str(d / "f.png"))
    nv.Basemap._cache.pop(name, None)
    a = nv.Basemap.for_frame(frames[0], name)
    b = nv.Basemap.for_frame(frames[1], name)
    assert a is not None and a is b


def test_a_zone_heavy_ground_is_one_cached_layer_not_a_stamp_each():
    """Past WARN_DIRECT_MAX polygons (a coastal storm's zone warnings were
    ~3000 at KDIX) the warnings are one cached layer of their own: a stamp
    each would cost more than the drawing it saves."""
    spec = _spec()
    box = spec["polys"][0]
    spec["polys"] = [dict(box, rings=[[[x + 10 * k % 300, y] for x, y in
                                       box["rings"][0]]])
                     for k in range(nv.WARN_DIRECT_MAX + 10)]
    ov = nv.Overlay(spec, "/nonexistent/zones.png")
    cache = nv.SpriteCache()
    _paint(ov, cache)
    _paint(ov, cache)
    assert len(cache.warn_layers) == 1 and not cache.polys
