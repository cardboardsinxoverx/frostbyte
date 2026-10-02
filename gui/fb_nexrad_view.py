"""fb_nexrad_view.py -- the NEXRAD pane's picture, drawn.

The frame (radar_nexrad --panel) is the map at the reader's zoom; over it goes
everything nexrad_overlay kept out of the PNG, at the size it was set at: the
warning and statement polygons with their chips and stamps, city names and
dots, route shields, the range rings, the color scale and the data bar. So
zooming brings the ground closer without blowing the writing up, and the bar
and the scale stay on the pane -- the bar across its foot, the scale inside
its edge -- however far in the reader goes (Evan, 2026-09-21).

ONE PAINTER for the pane and for Save. paint() is what ZoomPanImage draws on
screen and what compose() draws into each frame of a saved loop, so a GIF,
MP4 or PNG out of the pane is the view the reader was looking at: the same
zoom, every pane of a dual or quad view, each with its own bar.

Sizes: everything on the overlay is in POINTS, and a point is 96/72 of a
logical pixel (radar_nexrad.PANE_SCREEN_DPI), whatever the zoom. A saved loop
at twice the pane's size is painted at a device pixel ratio of 2, so its
type and lines come out twice as many pixels, not twice as large.

Thread use: compose() runs on Save's worker thread. Everything here paints
QImages (never QPixmaps) and keeps its caches per SpriteCache, so the worker
and the pane never share one.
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
import hashlib
import html
import json
import math
import os
import threading
from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QPixmap,
                         QPainter, QPainterPath, QPen, QTransform)

import nexrad_overlay

SCREEN_DPI = nexrad_overlay.SCREEN_DPI
# The house credit, closing the data bar's line (Evan, 2026-09-22: the bare
# radar frames carry "Chart by Evan J. Lane · FROSTBYTE" in the strip's cyan).
# A COPY of fb_banner.LITE_BRAND -- fb_banner imports matplotlib, which the
# pane must not pay for -- pinned against it by test_radar_nexrad. Added HERE,
# at paint time, not baked into the overlay: every frame cached before today
# carries a caption-only line, and a loop mixing the two would flicker.
CREDIT = "Chart by Evan J. Lane  \u00b7  FROSTBYTE"
BAR_SEP = "  |  "
PX_PER_PT = SCREEN_DPI / 72.0
# ZoomPanImage._FILL_SLACK: how far a frame's shape may be from the pane's
# and still FILL it (crop the long way) rather than be fitted whole.
FILL_SLACK = 1.25


# --------------------------------------------------------------------------
# Where the frame lands
# --------------------------------------------------------------------------
def placement(iw, ih, w, h, zoom, cx, cy, fill, slack=FILL_SLACK):
    """(scale, ox, oy, dw, dh): where a iw x ih frame lands in a w x h pane
    at `zoom` about the frame-relative center (cx, cy) -- ZoomPanImage's
    rule, shared so a saved frame is placed exactly as the pane placed it.
    None when there is nothing to place."""
    if iw <= 0 or ih <= 0 or w <= 0 or h <= 0:
        return None
    near = max(iw * h, ih * w) <= slack * min(iw * h, ih * w)
    fit = (max if fill and near else min)(w / iw, h / ih)
    scale = fit * zoom
    dw, dh = iw * scale, ih * scale
    if dw <= w:
        ox = (w - dw) / 2.0
    else:
        ox = min(0.0, max(w - dw, w / 2.0 - cx * dw))
    if dh <= h:
        oy = (h - dh) / 2.0
    else:
        oy = min(0.0, max(h - dh, h / 2.0 - cy * dh))
    return scale, ox, oy, dw, dh


# --------------------------------------------------------------------------
# Type
# --------------------------------------------------------------------------
# Type is set in PIXELS at SUPER times its size and scaled back down: a
# point size would be turned into pixels at whatever dpi Qt takes the screen
# (or a QImage) to have, and a pixel size alone rounds a 7 pt chip to 9 px.
# This way a point is exactly 96/72 logical px on any thread and device.
SUPER = 32.0


_FONTS_DONE = False
_FONTS_LOCK = threading.Lock()


def _ensure_fonts():
    """The faces the renderer set its labels in, known to Qt. matplotlib
    bundles DejaVu; Windows and macOS do not ship it, and a substitute face
    would set every chip and name a different width than the frame was laid
    out for. Registered from matplotlib's own copy, once."""
    global _FONTS_DONE
    if _FONTS_DONE:
        return
    with _FONTS_LOCK:
        if _FONTS_DONE:
            return
        _FONTS_DONE = True
        try:
            from PyQt6.QtGui import QFontDatabase
            have = set(QFontDatabase.families())
            if {"DejaVu Sans", "DejaVu Sans Mono"} <= have:
                return
            import matplotlib
            ttf = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
            for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf",
                         "DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf"):
                path = os.path.join(ttf, name)
                if os.path.exists(path):
                    QFontDatabase.addApplicationFont(path)
        except Exception:                                # noqa: BLE001
            pass              # a substitute face beats no labels at all


def _font(family, pt, weight=400):
    """(font, factor): a font SUPER times `pt` points tall in pixels, and the
    factor that brings its metrics and outlines back to logical px."""
    _ensure_fonts()
    fams = [family] if isinstance(family, str) else list(family or ())
    names = [f for f in fams if f and f not in ("monospace", "sans-serif")]
    f = QFont()
    if names:
        f.setFamilies(names)
    if "monospace" in fams:
        f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPixelSize(max(1, int(round(float(pt) * PX_PER_PT * SUPER))))
    try:
        f.setWeight(QFont.Weight(int(weight)))
    except (ValueError, TypeError):
        f.setBold(int(weight or 400) >= 600)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f, 1.0 / SUPER


def _qcolor(c, default=None):
    if not c:
        return QColor(default) if default else None
    r, g, b = int(c[0]), int(c[1]), int(c[2])
    a = int(c[3]) if len(c) > 3 else 255
    return QColor(r, g, b, a)


def _snap(v, dpr):
    return math.floor(v * dpr + 0.5) / dpr


def _sig(entries):
    """What a run of overlay items IS, as a digest (None for none)."""
    if not entries:
        return None
    body = json.dumps([obj[1] if isinstance(obj, tuple) else obj
                       for _z, _k, obj in entries], separators=(",", ":"))
    return hashlib.sha1(body.encode()).hexdigest()


class SpriteCache:
    """Labels drawn once and stamped: a loop shows the same city names and
    chips on every frame, and a label is the same picture wherever it
    lands. Keyed by what the label looks like and the device pixel ratio
    it is drawn for. One per thread (see the module notes)."""

    MAX = 4000

    def __init__(self):
        self._d = {}
        # The ground layer as drawn for a view (the map's lines and the
        # warnings under everything else, _paint_ground), and the towns
        # placed for it: both are the same for every frame of a loop under
        # the same warnings, so a playing loop draws neither again.
        self.layers = {}
        self.warn_layers = {}
        self.towns = {}
        # Each warning polygon drawn once per view and stamped (_stamp_poly):
        # a TO.W lives through a dozen scans of a loop, and cased rims are
        # the dear part of a paint (~25 ms for twenty at full view).
        self.polys = {}
        self.poly_bytes = 0
        self._psig = {}

    POLY_BYTES = 160 * 1024 * 1024

    def poly_sig(self, it):
        """A polygon item's digest, kept while the item lives."""
        hit = self._psig.get(id(it))
        if hit is not None and hit[0] is it:
            return hit[1]
        if len(self._psig) > 20000:
            self._psig.clear()
        sig = hashlib.sha1(json.dumps(it, separators=(",", ":"),
                                      sort_keys=True).encode()).hexdigest()
        self._psig[id(it)] = (it, sig)
        return sig

    def get(self, item, dpr):
        key = (item.get("text"), item.get("pt"), tuple(item.get("color") or ()),
               item.get("weight"), repr(item.get("family")), item.get("ha"),
               item.get("va"), item.get("ls"), repr(item.get("stroke")),
               repr(item.get("box")), round(dpr, 3))
        hit = self._d.get(key)
        if hit is None:
            if len(self._d) >= self.MAX:
                self._d.clear()
            hit = self._d[key] = _label_sprite(item, dpr)
        return hit


def _text_metrics(font, lines, ls, px):
    """(ascent, descent, line widths, line pitch) in logical px. The box
    height is matplotlib's: the ink of "lp", not the face's line gap."""
    f, u = font
    fm = QFontMetricsF(f)
    tb = fm.tightBoundingRect("lp")
    asc, desc = -tb.top() * u, max(0.0, tb.bottom()) * u
    widths = [fm.horizontalAdvance(s) * u for s in lines]
    return asc, desc, widths, ls * px


def _text_path(font, s, x, y):
    """`s` as an outline with its baseline starting at (x, y), logical px."""
    f, u = font
    big = QPainterPath()
    big.addText(QPointF(0.0, 0.0), f, s)
    return QTransform(u, 0.0, 0.0, u, x, y).map(big)


def _label_sprite(item, dpr):
    """(image, rect): the label drawn at `dpr`, and where that image sits
    relative to the label's anchor, in logical px. The text is aligned on
    the anchor by its own box (matplotlib's ha/va), and a bbox, when there
    is one, is padded around that in fractions of the font size."""
    pt = float(item.get("pt") or 8.0)
    px = pt * PX_PER_PT
    font = _font(item.get("family") or "DejaVu Sans", pt,
                 item.get("weight") or 400)
    lines = str(item.get("text") or "").split("\n")
    asc, desc, widths, lh = _text_metrics(font, lines,
                                          float(item.get("ls") or 1.2), px)
    bw = max(widths) if widths else 0.0
    bh = asc + desc + lh * (len(lines) - 1)
    ha, va = item.get("ha") or "left", item.get("va") or "baseline"
    x0 = {"center": -bw / 2.0, "right": -bw}.get(ha, 0.0)
    y0 = {"top": 0.0, "center": -bh / 2.0, "bottom": -bh,
          "baseline": -asc, "center_baseline": -asc / 2.0}.get(va, -asc)
    box = item.get("box")
    stroke = item.get("stroke")
    pad = float(box["pad"]) * px if box else 0.0
    sw = float(stroke[0]) * PX_PER_PT if stroke else 0.0
    blw = float(box.get("lw") or 0.0) * PX_PER_PT if box else 0.0
    m = max(pad + blw / 2.0, sw / 2.0) + 1.5
    left = math.floor((x0 - m) * dpr) / dpr
    top = math.floor((y0 - m) * dpr) / dpr
    right = math.ceil((x0 + bw + m) * dpr) / dpr
    bottom = math.ceil((y0 + bh + m) * dpr) / dpr
    rect = QRectF(left, top, right - left, bottom - top)
    img = QImage(max(1, int(round(rect.width() * dpr))),
                 max(1, int(round(rect.height() * dpr))),
                 QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(dpr, dpr)
    p.translate(-left, -top)
    if box:
        fc = _qcolor(box.get("fc"))
        ec = _qcolor(box.get("ec"))
        r = float(box.get("round") or 0.0) * px
        p.setBrush(QBrush(fc) if fc is not None else Qt.BrushStyle.NoBrush)
        if ec is not None and blw > 0:
            p.setPen(QPen(ec, blw))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(x0 - pad, y0 - pad, bw + 2 * pad,
                                 bh + 2 * pad), r, r)
    path = QPainterPath()
    for i, s in enumerate(lines):
        lx = x0 + {"center": (bw - widths[i]) / 2.0,
                   "right": bw - widths[i]}.get(ha, 0.0)
        path.addPath(_text_path(font, s, lx, y0 + asc + i * lh))
    if stroke and sw > 0:
        sc = _qcolor(stroke[1], "#000000")
        pen = QPen(sc, sw)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.strokePath(path, pen)
    p.fillPath(path, _qcolor(item.get("color"), "#ffffff"))
    p.end()
    return img, rect


def _stamp(p, sprites, item, x, y):
    """Draw a label's sprite with its anchor at (x, y), on the device pixel
    grid so a stamped label is exactly the pixels it was drawn as."""
    dpr = p.device().devicePixelRatioF() or 1.0
    img, rect = sprites.get(item, dpr)
    p.drawImage(QRectF(_snap(x + rect.x(), dpr), _snap(y + rect.y(), dpr),
                       img.width() / dpr, img.height() / dpr), img)


# --------------------------------------------------------------------------
# The overlay, as Qt things
# --------------------------------------------------------------------------
_IMAGES = {}
_IMAGES_LOCK = threading.Lock()


def _image(path):
    """A shield's or a scale's PNG, decoded once per CONTENT: every frame of
    a loop saves its own copy of the same scale, and 96 overlays holding 96
    decoded copies of it would be 12 MB of one picture."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    import hashlib
    key = hashlib.sha1(data).digest()
    with _IMAGES_LOCK:
        img = _IMAGES.get(key)
    if img is None:
        img = QImage.fromData(data)
        if img.isNull():
            return None
        with _IMAGES_LOCK:
            if len(_IMAGES) > 64:
                _IMAGES.clear()
            _IMAGES[key] = img
    return img


class Overlay:
    """A frame's nexrad_overlay spec, parsed once: its polygons and rings
    as paths in frame pixels, its shields and scale as images, everything
    in one list in the order the renderer would have drawn it."""

    _cache = {}
    _lock = threading.Lock()

    def __init__(self, spec, frame):
        self.frame = frame
        self.W, self.H = (float(v) for v in spec.get("size") or (1, 1))
        self.dpi = float(spec.get("dpi") or 2 * SCREEN_DPI)
        self.k = SCREEN_DPI / self.dpi        # frame px -> logical px, unzoomed
        items = []
        self.hits = []
        for it in spec.get("polys") or ():
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            for ring in it.get("rings") or ():
                if len(ring) < 2:
                    continue
                path.moveTo(ring[0][0], ring[0][1])
                for x, y in ring[1:]:
                    path.lineTo(x, y)
                path.closeSubpath()
            if path.isEmpty():
                continue
            items.append((it.get("z", 12.0), "poly", (path, it)))
            # The rim answers too: the NEXRAD polygons are drawn without a
            # fill since 2026-09-29, and hit() says each product once.
            if it.get("info"):
                self.hits.append((path, it["info"]))
        for it in spec.get("lines") or ():
            if "mark" in it:
                items.append((it.get("z", 12.0), "mark", it))
                continue
            pts = it.get("pts") or ()
            if len(pts) < 2:
                continue
            path = QPainterPath()
            path.moveTo(pts[0][0], pts[0][1])
            for x, y in pts[1:]:
                path.lineTo(x, y)
            items.append((it.get("z", 11.5), "line", (path, it)))
        for it in spec.get("dots") or ():
            items.append((it.get("z", 14.0), "dot", it))
        folder = nexrad_overlay.icon_dir(frame)
        for it in spec.get("icons") or ():
            img = _image(os.path.join(folder, it.get("img") or ""))
            if img is not None:
                items.append((it.get("z", 14.5), "icon", (img, it)))
        for it in spec.get("labels") or ():
            items.append((it.get("z", 15.0), "label", it))
        self.basemap = Basemap.for_frame(frame, spec.get("basemap"))
        if self.basemap is not None and self.basemap.towns:
            # Over the polygons, under the chips and the city names: a
            # warning's own writing is never covered by a town's.
            items.append((TOWN_Z, "towns", None))
        items.sort(key=lambda e: e[0])            # stable: draw order holds
        self.items = items
        # Everything under the towns -- range rings and their labels, the
        # warning and statement polygons -- goes into the ground layer with
        # the map (_paint_ground), keyed by what it IS, so every frame of a
        # loop under the same warnings shares one picture. A coastal storm's
        # zone warnings at KDIX were ~3000 polygons and ~22000 strokes: a
        # quarter second a paint, with two panes looping at 8 fps.
        n = 0
        while n < len(items) and items[n][0] < TOWN_Z:
            n += 1
        self.vec_n = n
        self.vec_sig = _sig(items[:n])
        # THE WARNINGS ARE NOT THE MAP. Since 2026-09-29 every scan wears
        # its own moment's warnings, so the ground of a loop changes a dozen
        # times a lap (13 states in 24 KAMA frames), and a layer keyed by
        # all of it missed on nearly every frame: the whole map stroked
        # again each step, and the loop could not go faster than that (Evan:
        # the FPS "doesn't change fps"). The ground layer is now what never
        # changes -- the map, the range rings and their labels -- and the
        # polygons (with anything drawn over them under the towns: the
        # radar's mark) are the WARN layer: drawn straight onto the pane
        # while they are few, and cached by their own signature when a zone
        # product makes them many.
        first_poly = next((i for i in range(n) if items[i][1] == "poly"), n)
        self.vec_static = [e for e in items[:first_poly]]
        self.vec_warn = [e for e in items[first_poly:n]]
        self.static_sig = _sig(self.vec_static)
        self.warn_sig = _sig(self.vec_warn)
        self.pins = list(spec.get("pins") or ())
        # Where the ground is (radar_nexrad._frame_geo): what the pane's
        # live GLM flashes are placed by. None on a frame drawn before it.
        self.geo = spec.get("geo")
        self.bar = spec.get("bar")
        self.key = None
        key = spec.get("key")
        if key and key.get("png"):
            img = _image(os.path.join(os.path.dirname(frame), key["png"]))
            if img is not None:
                self.key = (img, key)

    @classmethod
    def for_frame(cls, frame):
        """The overlay beside `frame`, or None. Parsed once per file state."""
        if not frame:
            return None
        spec = nexrad_overlay.read(frame)
        if spec is None:
            return None
        with cls._lock:
            hit = cls._cache.get(frame)
            if hit is not None and hit[0] is spec:
                return hit[1]
        ov = cls(spec, frame)
        with cls._lock:
            if len(cls._cache) > 160:           # four panes of a 24-scan loop
                cls._cache.clear()
            cls._cache[frame] = (spec, ov)
        return ov

    def hit(self, x, y):
        """The polygons under frame pixel (x, y): their info, most severe
        first, each product once."""
        pt = QPointF(x, y)
        found, seen = [], set()
        for path, info in self.hits:
            if path.contains(pt):
                key = info.get("id") or id(info)
                if key not in seen:
                    seen.add(key)
                    found.append(info)
        found.sort(key=lambda i: -float(i.get("rank") or 0.0))
        return found


TOWN_Z = 12.9
# How big a town has to be to be named, by how many km the pane spans: the
# frame's own cities (matplotlib's declutter) are the whole-scan set, and
# these come in as the reader closes in (sat._city_pop_floor's idea, in km).
TOWN_FLOORS = ((900.0, 150000), (600.0, 50000), (350.0, 15000),
               (200.0, 5000), (100.0, 2000), (0.0, 0))
TOWN_MAX = 250


class Basemap:
    """A window's map layer (nexrad_overlay.write_basemap): its line work as
    paths in frame pixels, bucketed into tiles so a zoomed view only strokes
    what it can see, and its towns, biggest first."""

    TILE = 256.0
    _cache = {}
    _lock = threading.Lock()

    def __init__(self, body):
        self.W, self.H = (float(v) for v in body.get("size") or (1, 1))
        self.km_per_px = float(body.get("km_per_px") or 0.5)
        self.layers = []
        for L in body.get("layers") or ():
            buckets = {}
            for line in L.get("lines") or ():
                for i in range(0, len(line) - 1, 199):
                    chunk = line[i:i + 200]
                    if len(chunk) < 2:
                        continue
                    xs = [q[0] for q in chunk]
                    ys = [q[1] for q in chunk]
                    key = (int((min(xs) + max(xs)) / 2 // self.TILE),
                           int((min(ys) + max(ys)) / 2 // self.TILE))
                    b = buckets.get(key)
                    if b is None:
                        b = buckets[key] = [QPainterPath(), None]
                    b[0].moveTo(chunk[0][0], chunk[0][1])
                    for x, y in chunk[1:]:
                        b[0].lineTo(x, y)
                    r = QRectF(min(xs), min(ys), max(xs) - min(xs) + 0.01,
                               max(ys) - min(ys) + 0.01)
                    b[1] = r if b[1] is None else b[1].united(r)
            cells = [(r, path) for path, r in buckets.values()]
            if cells:
                self.layers.append((float(L.get("z", 2.0)),
                                    _qcolor(L.get("color"), "#ffffff"),
                                    float(L.get("lw") or 0.5),
                                    L.get("dash"), cells))
        self.layers.sort(key=lambda e: e[0])
        self.towns = list(body.get("towns") or ())

    @classmethod
    def for_frame(cls, frame, name):
        if not name:
            return None
        # The name is a hash of the content (write_basemap), so one name is
        # one map wherever its file sits. Each product's folder keeps its own
        # copy, and asking which copy was read made two panes of one site
        # build a new Basemap every frame -- a new id, so the ground layer
        # (keyed by it) missed and the whole map was stroked again.
        with cls._lock:
            hit = cls._cache.get(name)
        if hit is not None:
            return hit
        body = nexrad_overlay.read_basemap(frame, name)
        if body is None:
            return None
        bm = cls(body)
        with cls._lock:
            if len(cls._cache) > 16:
                cls._cache.clear()
            cls._cache[name] = bm
        return bm


def hit_text(infos):
    """What the pane's tooltip says for the polygons under the mouse."""
    rows = []
    for i in infos[:4]:
        ident = html.escape(i.get("id") or i.get("event") or "")
        bits = [f"<b>{ident}</b>"]
        if i.get("tag"):
            bits.append(html.escape(i["tag"]))
        if i.get("hazard"):
            bits.append(html.escape(i["hazard"]))
        rows.append("<br>".join(bits))
    if len(infos) > 4:
        rows.append(f"… and {len(infos) - 4} more")
    return "<hr>".join(rows)


# --------------------------------------------------------------------------
# Painting
# --------------------------------------------------------------------------
_PENS = {}


def _pen(color, width_pt, dash_pt=None, cap=Qt.PenCapStyle.RoundCap):
    """A pen, kept: a storm layer asks for ~200 a paint, and setPen copies
    the pen it is given, so one per (color, width, dash) serves them all."""
    c = color if isinstance(color, QColor) else QColor(color)
    key = (c.rgba(), float(width_pt), tuple(dash_pt) if dash_pt else None,
           cap)
    pen = _PENS.get(key)
    if pen is not None:
        return pen
    w = max(0.1, float(width_pt) * PX_PER_PT)
    pen = QPen(c, w)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(cap)
    if dash_pt:
        # Qt counts a dash in pen widths; the overlay keeps it in points as
        # drawn, the same length under a wide casing as on the line itself.
        pen.setDashPattern([max(0.05, float(d) / float(width_pt))
                            for d in dash_pt])
    if len(_PENS) > 512:
        _PENS.clear()
    _PENS[key] = pen
    return pen


_HATCH = {"/": Qt.BrushStyle.BDiagPattern, "\\": Qt.BrushStyle.FDiagPattern,
          "x": Qt.BrushStyle.DiagCrossPattern, "+": Qt.BrushStyle.CrossPattern,
          "|": Qt.BrushStyle.VerPattern, "-": Qt.BrushStyle.HorPattern}


def _paint_poly(p, path, it):
    fill = _qcolor(it.get("fill"))
    if fill is not None:
        p.fillPath(path, fill)
    edge = _qcolor(it.get("edge"))
    if edge is None:
        return
    hatch = it.get("hatch")
    if hatch and hatch[0] in _HATCH:
        p.fillPath(path, QBrush(edge, _HATCH[hatch[0]]))
    lw = float(it.get("lw") or 1.0)
    dash = it.get("dash")
    p.setBrush(Qt.BrushStyle.NoBrush)
    for cw, cc in it.get("casing") or ():
        # withStroke draws its casing and then the line itself, each time.
        p.strokePath(path, _pen(_qcolor(cc, "#000000"), cw, dash))
        p.strokePath(path, _pen(edge, lw, dash))
    p.strokePath(path, _pen(edge, lw, dash))


# How much the map's lines thicken as the view closes in: not with the map
# (a road 3.5 times its width at 3.5x is a smear across the county), but
# not a fixed hairline either, which a dense echo swallows. Sharp at every
# zoom, a little heavier the closer the reader is.
MAP_LW_GROW = 0.35
MAP_LW_MAX = 1.6


def _stroke_map(q, bm, tr, w, h, zoom=1.0):
    """The window's line work -- counties, state lines, coasts, roads --
    stroked at its own width (MAP_LW_GROW)."""
    grow = min(MAP_LW_MAX, max(1.0, float(zoom)) ** MAP_LW_GROW)
    s, ox, oy = tr.m11(), tr.dx(), tr.dy()
    view = QRectF((-ox - 6.0) / s, (-oy - 6.0) / s, (w + 12.0) / s,
                  (h + 12.0) / s)
    q.setBrush(Qt.BrushStyle.NoBrush)
    for _z, color, lw, dash, cells in bm.layers:
        q.setPen(_pen(color, lw * grow,
                      [d * grow for d in dash] if dash else None,
                      cap=Qt.PenCapStyle.FlatCap
                      if dash else Qt.PenCapStyle.RoundCap))
        for r, path in cells:
            if r.intersects(view):
                q.drawPath(tr.map(path))


# More polygons than this and the warn layer is cached, not drawn each paint
# (a coastal storm's zone warnings at KDIX were ~3000 polygons).
WARN_DIRECT_MAX = 120
LAYER_KEEP = 6


def _layer(p, layers, key, w, h, dpr, draw, moving):
    """One cached layer of the pane: `layers[key]` drawn by `draw(q)` into
    an image the loop reuses, stamped onto `p`. Mid-glide or mid-drag, a
    missing one is the last layer drawn for the same thing and pane moved
    to where the map is now -- a frame or two of soft lines while the view
    travels, drawn sharp when it stops."""
    img = layers.get(key)
    s, ox, oy = key[3], key[4], key[5]
    if img is None and moving:
        last = next((k for k in reversed(list(layers))
                     if k[0] == key[0] and k[1:3] == key[1:3]
                     and k[6] == key[6]), None)
        if last is not None:
            ls, lox, loy = last[3], last[4], last[5]
            k = s / ls
            p.save()
            p.setTransform(QTransform(k, 0.0, 0.0, k, ox - k * lox,
                                      oy - k * loy), True)
            p.drawImage(QRectF(0.0, 0.0, w, h), layers[last])
            p.restore()
            return
    if img is None:
        img = QImage(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        draw(q)
        q.end()
        if len(layers) >= LAYER_KEEP:
            layers.pop(next(iter(layers)))
        layers[key] = img
    p.drawImage(QRectF(0.0, 0.0, w, h), img)


def _stamp_poly(p, obj, tr, view, w, h, dpr, cache):
    """One warning polygon: drawn once for this view into an image just
    its (visible) size, at whole pixels, and stamped every paint after."""
    path, it = obj
    key = (cache.poly_sig(it),) + view
    hit = cache.polys.get(key)
    if hit is None:
        sp = tr.map(path)
        widths = [float(it.get("lw") or 1.0)] + [
            float(cw) for cw, _c in it.get("casing") or ()]
        pad = max(widths) / 2.0 + 2.0
        r = sp.controlPointRect().adjusted(-pad, -pad, pad, pad).intersected(
            QRectF(-60.0, -60.0, w + 120.0, h + 120.0)).toAlignedRect()
        img = None
        if r.width() > 0 and r.height() > 0:
            img = QImage(max(1, int(math.ceil(r.width() * dpr))),
                         max(1, int(math.ceil(r.height() * dpr))),
                         QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.GlobalColor.transparent)
            q = QPainter(img)
            q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            q.translate(-r.x(), -r.y())
            _paint_poly(q, sp, it)
            q.end()
            cache.poly_bytes += img.sizeInBytes()
            while cache.polys and cache.poly_bytes > cache.POLY_BYTES:
                _at, old = cache.polys.pop(next(iter(cache.polys)))
                if old is not None:
                    cache.poly_bytes -= old.sizeInBytes()
        hit = cache.polys[key] = (QPointF(r.x(), r.y()), img)
    if hit[1] is not None:
        p.drawImage(hit[0], hit[1])


def _paint_ground(p, ov, tr, w, h, cache, zoom=1.0, moving=False):
    """The map's line work and the overlay's items under the towns
    (ov.vec_n of them). The map and the range rings -- the same on every
    frame over one window -- are drawn once per view into an image the loop
    reuses; the warnings over them (Overlay.vec_warn) are drawn onto the
    pane each paint, or from a cache of their own when there are many.
    Returns how many items it drew."""
    bm, n = ov.basemap, ov.vec_n
    if bm is None and not n:
        return 0
    dpr = p.device().devicePixelRatioF() or 1.0
    s, ox, oy = tr.m11(), tr.dx(), tr.dy()
    view = (int(round(w)), int(round(h)), round(s, 7), round(ox, 2),
            round(oy, 2), round(dpr, 3))

    def ground(q):
        if bm is not None:
            _stroke_map(q, bm, tr, w, h, zoom)
        _paint_items(q, ov, tr, w, h, cache, zoom, items=ov.vec_static)
    _layer(p, cache.layers, ((id(bm), ov.static_sig),) + view, w, h, dpr,
           ground, moving)
    warn = ov.vec_warn
    if warn:
        if sum(1 for _z, k, _o in warn if k == "poly") <= WARN_DIRECT_MAX:
            p.save()
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            for e in warn:
                if e[1] == "poly" and not moving:
                    _stamp_poly(p, e[2], tr, view, w, h, dpr, cache)
                else:
                    _paint_items(p, ov, tr, w, h, cache, zoom, items=[e])
            p.restore()
        else:
            _layer(p, cache.warn_layers, (ov.warn_sig,) + view, w, h, dpr,
                   lambda q: _paint_items(q, ov, tr, w, h, cache, zoom,
                                          items=warn), moving)
    return n


def _town_style(ov, pop):
    """A town's label: the frame's own city style, a size down."""
    city = next((it for _z, k, it in ov.items
                 if k == "label" and it.get("kind") == "city"), None) or {}
    pt = 9.0 if pop >= 50000 else (8.0 if pop >= 10000 else 7.5)
    return {"pt": pt, "color": city.get("color") or [239, 227, 190, 255],
            "weight": 400, "family": city.get("family") or "DejaVu Sans",
            "ls": 1.2, "stroke": city.get("stroke") or [1.4, [0, 0, 0, 255]],
            "box": None, "va": "center"}


def _static_rects(ov, tr, w, h, sprites, dpr):
    """Where the frame's own writing sits on the pane -- city names and
    dots, shields, ring labels, the scale, the bar -- for towns to keep off.
    Not the warning chips: those move scan to scan, and a town that came
    and went under them would blink through the loop."""
    out = []
    for _z, kind, it in ov.items:
        if kind == "label" and it.get("kind") != "wwa":
            c = tr.map(QPointF(*it["tie"]))
            ox, oy = it.get("off") or (0.0, 0.0)
            _img, r = sprites.get(it, dpr)
            out.append(r.translated(c.x() + ox * PX_PER_PT,
                                    c.y() + oy * PX_PER_PT))
        elif kind == "dot":
            c = tr.map(QPointF(*it["at"]))
            rr = float(it.get("r") or 2.5) * PX_PER_PT + 1.0
            out.append(QRectF(c.x() - rr, c.y() - rr, 2 * rr, 2 * rr))
        elif kind == "icon":
            _img, it2 = it
            c = tr.map(QPointF(*it2["at"]))
            iw = float(it2.get("w") or it2["h"]) * PX_PER_PT / 2.0
            ih = float(it2["h"]) * PX_PER_PT / 2.0
            out.append(QRectF(c.x() - iw, c.y() - ih, 2 * iw, 2 * ih))
    bh = bar_height(ov)
    if bh:
        out.append(QRectF(0.0, h - bh - 2.0, w, bh + 2.0))
    if ov.key is not None:
        img, key = ov.key
        x0, _y0, x1, y1 = key["box"]
        kw, kh = img.width() * ov.k, img.height() * ov.k
        y = h - (ov.H - y1) * ov.k - kh
        x = x0 * ov.k if key.get("side") == "left" else \
            w - (ov.W - x1) * ov.k - kw
        out.append(QRectF(x - 4.0, y - 4.0, kw + 8.0, kh + 8.0))
    return out


def _place_towns(ov, bm, tr, w, h, zoom, sprites, dpr):
    """The towns this view has room to name: none at the whole scan (the
    frame's own cities are that), then more, and smaller, the closer the
    reader comes -- biggest first, each only where its dot and name clear
    everything already written."""
    if zoom <= 1.05:
        return []
    s = tr.m11()
    span_km = (w / max(s, 1e-9)) * bm.km_per_px
    floor = next(f for km, f in TOWN_FLOORS if span_km >= km)
    grid = {}
    G = 64.0

    def cells(r):
        for gx in range(int(r.left() // G), int(r.right() // G) + 1):
            for gy in range(int(r.top() // G), int(r.bottom() // G) + 1):
                yield gx, gy

    def free(r):
        return not any(o.intersects(r) for c in cells(r)
                       for o in grid.get(c, ()))

    def take(r):
        for c in cells(r):
            grid.setdefault(c, []).append(r)

    for r in _static_rects(ov, tr, w, h, sprites, dpr):
        take(r)
    bottom = h - bar_height(ov) - 6.0
    placed = []
    for name, x, y, pop in bm.towns:
        if pop < floor:
            break
        c = tr.map(QPointF(x, y))
        if not (6.0 <= c.x() <= w - 6.0 and 6.0 <= c.y() <= bottom):
            continue
        style = _town_style(ov, pop)
        rdot = (2.0 if pop >= 10000 else 1.6) * PX_PER_PT
        gap = rdot + 2.5
        item = dict(style, text=name, ha="left")
        _img, r = sprites.get(item, dpr)
        lab = r.translated(c.x() + gap, c.y())
        if lab.right() > w - 4.0:
            item = dict(style, text=name, ha="right")
            _img, r = sprites.get(item, dpr)
            lab = r.translated(c.x() - gap, c.y())
        dot = QRectF(c.x() - rdot - 1, c.y() - rdot - 1, 2 * rdot + 2,
                     2 * rdot + 2)
        whole = lab.united(dot).adjusted(-2.0, -1.0, 2.0, 1.0)
        if not free(whole):
            continue
        take(whole)
        placed.append((x, y, rdot, gap, item))
        if len(placed) >= TOWN_MAX:
            break
    return placed


def _paint_towns(p, ov, tr, w, h, zoom, sprites, moving=False):
    bm = ov.basemap
    dpr = p.device().devicePixelRatioF() or 1.0
    key = (id(bm), int(round(w)), int(round(h)), round(tr.m11(), 7),
           round(tr.dx(), 2), round(tr.dy(), 2), round(dpr, 3))
    placed = sprites.towns.get(key)
    if placed is None and moving:
        # Mid-motion: the towns last chosen, where the map has them now;
        # the choice is made again when the view settles.
        last = next((k for k in reversed(list(sprites.towns))
                     if k[0] == key[0] and k[1:3] == key[1:3]), None)
        if last is not None:
            placed = sprites.towns[last]
    if placed is None:
        placed = _place_towns(ov, bm, tr, w, h, zoom, sprites, dpr)
        if len(sprites.towns) >= 12:
            sprites.towns.pop(next(iter(sprites.towns)))
        sprites.towns[key] = placed
    if not placed:
        return
    dot = next((it for _z, k, it in ov.items if k == "dot"), None) or {}
    fill = _qcolor(dot.get("fill"), "#ffd966")
    edge = _qcolor(dot.get("edge"), "#000000")
    for fx, fy, rdot, gap, item in placed:
        c = tr.map(QPointF(fx, fy))
        x, y = c.x(), c.y()
        p.setBrush(QBrush(fill))
        p.setPen(_pen(edge, 0.5))
        p.drawEllipse(QPointF(x, y), rdot, rdot)
        _stamp(p, sprites, item, x + (gap if item["ha"] == "left" else -gap),
               y)


def _paint_items(p, ov, tr, w, h, sprites, zoom=1.0, moving=False, start=0,
                 stop=None, items=None):
    """The overlay's ground-tied pieces, through `tr` (frame px -> pane):
    items[start:stop] (the ones before `start` are in the ground layer), or
    the run `items` given."""
    view = QRectF(-60.0, -60.0, w + 120.0, h + 120.0)
    for _z, kind, obj in (ov.items[start:stop] if items is None else items):
        if kind == "towns":
            _paint_towns(p, ov, tr, w, h, zoom, sprites, moving)
            continue
        if kind in ("poly", "line"):
            path, it = obj
            sp = tr.map(path)
            if not sp.controlPointRect().intersects(view):
                continue
            if kind == "poly":
                _paint_poly(p, sp, it)
            else:
                p.strokePath(sp, _pen(_qcolor(it.get("color"), "#00bfff"),
                                      it.get("lw") or 1.0, it.get("dash")))
        elif kind == "label":
            at = tr.map(QPointF(*obj["tie"]))
            ox, oy = obj.get("off") or (0.0, 0.0)
            x = at.x() + ox * PX_PER_PT
            y = at.y() + oy * PX_PER_PT
            if -300 < x < w + 300 and -100 < y < h + 100:
                _stamp(p, sprites, obj, x, y)
        elif kind == "dot":
            c = tr.map(QPointF(*obj["at"]))
            if not view.contains(c):
                continue
            r = float(obj.get("r") or 2.5) * PX_PER_PT
            fill = _qcolor(obj.get("fill"))
            edge = _qcolor(obj.get("edge"))
            p.setBrush(QBrush(fill) if fill is not None
                       else Qt.BrushStyle.NoBrush)
            lw = float(obj.get("lw") or 0.0)
            p.setPen(_pen(edge, lw) if edge is not None and lw > 0
                     else Qt.PenStyle.NoPen)
            p.drawEllipse(c, r, r)
        elif kind == "icon":
            img, it = obj
            c = tr.map(QPointF(*it["at"]))
            if not view.contains(c):
                continue
            iw = float(it.get("w") or it["h"]) * PX_PER_PT
            ih = float(it["h"]) * PX_PER_PT
            p.drawImage(QRectF(c.x() - iw / 2.0, c.y() - ih / 2.0, iw, ih),
                        img)
        elif kind == "mark":
            c = tr.map(QPointF(*obj["at"]))
            if not view.contains(c):
                continue
            half = float(obj.get("size") or 10.0) * PX_PER_PT / 2.0
            p.setPen(_pen(_qcolor(obj.get("color"), "#00bfff"),
                          obj.get("lw") or 1.5, cap=Qt.PenCapStyle.FlatCap))
            if obj.get("mark") in ("+", "P"):
                p.drawLine(QPointF(c.x() - half, c.y()),
                           QPointF(c.x() + half, c.y()))
                p.drawLine(QPointF(c.x(), c.y() - half),
                           QPointF(c.x(), c.y() + half))
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, half / 2.0, half / 2.0)


# GLM flashes (fb_nexrad_glm), the products' purple -> red -> yellow age
# ramp (sat._draw_glm_overlay, sector_map._GLM_STOPS): earliest in the
# window, middle, newest. In POINTS, like everything else over the frame,
# so a cross is the same size at 1x and 8x -- and cased in black, because
# the ramp's red and yellow are reflectivity's own core colors.
GLM_STOPS = ((0.0, (0x8B, 0x00, 0xFF)),
             (0.5, (0xFF, 0x20, 0x20)),
             (1.0, (0xFF, 0xE6, 0x00)))
GLM_ARM_PT = 3.4
GLM_STROKE_PT = 1.25
GLM_CLOCK_PT = 7.5


def _glm_rgb(r):
    r = max(0.0, min(1.0, float(r)))
    for (a, ca), (b, cb) in zip(GLM_STOPS, GLM_STOPS[1:]):
        if r <= b:
            t = 0.0 if b == a else (r - a) / (b - a)
            return tuple(int(round(ca[i] + (cb[i] - ca[i]) * t))
                         for i in range(3))
    return GLM_STOPS[-1][1]


def _paint_glm(p, glm, tr, w, h):
    """The frame's flashes as crosses, oldest first so a fresh strike is
    never under a stale one. Thinned on the PANE's grid, one cross per
    cell a cross wide, newest kept: a core stacking dozens of flashes on a
    few km would otherwise paint itself solid, and zooming in pulls them
    apart again."""
    import numpy as np
    x = tr.m11() * np.asarray(glm["x"], float) + tr.dx()
    y = tr.m22() * np.asarray(glm["y"], float) + tr.dy()
    rec = np.asarray(glm["rec"], float)
    arm = GLM_ARM_PT * PX_PER_PT
    on = (x > -arm) & (x < w + arm) & (y > -arm) & (y < h + arm)
    if not np.any(on):
        return
    x, y, rec = x[on], y[on], rec[on]
    if x.size > 1:
        cell = arm * 1.5
        cid = (np.floor(x / cell).astype(np.int64) * np.int64(1_000_003)
               + np.floor(y / cell).astype(np.int64))
        newest = np.argsort(-rec, kind="stable")
        _u, first = np.unique(cid[newest], return_index=True)
        pick = newest[first]
        x, y, rec = x[pick], y[pick], rec[pick]
    stroke = GLM_STROKE_PT * PX_PER_PT
    casing = QPen(QColor(0, 0, 0, 170), stroke + max(1.2, stroke * 0.9))
    casing.setCapStyle(Qt.PenCapStyle.SquareCap)
    pen = QPen(QColor(255, 255, 255), stroke)
    pen.setCapStyle(Qt.PenCapStyle.SquareCap)
    for i in np.argsort(rec, kind="stable"):
        cx, cy = float(x[i]), float(y[i])
        pen.setColor(QColor(*_glm_rgb(rec[i]), 230))
        for pn in (casing, pen):
            p.setPen(pn)
            p.drawLine(QPointF(cx - arm, cy), QPointF(cx + arm, cy))
            p.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy + arm))


def _paint_glm_clock(p, glm, ov, w, h):
    """The products' strike clock (sat._plot_glm, sector_map._paint_glm_
    times): earliest, middle and latest flash in the window, purple over red
    over yellow, "YYYYMMDD: HH:MM:SS:mmm", cased in black -- at the pane's
    foot, just over the data bar, on the side the color scale is not."""
    import numpy as np
    t = np.asarray(glm.get("t")).astype("datetime64[ms]")
    if not t.size:
        return
    first, last = t.min(), t.max()
    rows = ((first, GLM_STOPS[0][1]),
            (first + (last - first) // 2, GLM_STOPS[1][1]),
            (last, GLM_STOPS[2][1]))
    font = _font(["DejaVu Sans Mono", "monospace"], GLM_CLOCK_PT)
    asc, desc, _w, pitch = _text_metrics(font, ["0"], 1.25,
                                         GLM_CLOCK_PT * PX_PER_PT)
    texts = []
    for t64, rgb in rows:
        d = t64.item()
        texts.append((f"{d:%Y%m%d}: {d:%H:%M:%S}:{d.microsecond // 1000:03d}",
                      rgb))
    f, u = font
    width = max(QFontMetricsF(f).horizontalAdvance(s) * u for s, _c in texts)
    pad = 6.0 * PX_PER_PT
    right = (ov is not None and ov.key is not None
             and ov.key[1].get("side") == "left")
    x = (w - pad - width) if right else pad
    base = h - bar_height(ov) - pad - desc
    casing = QPen(QColor(0, 0, 0, 200), max(1.2, PX_PER_PT))
    casing.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    for i, (s, rgb) in enumerate(texts):
        path = _text_path(font, s, x, base - (2 - i) * pitch)
        p.strokePath(path, casing)
        p.fillPath(path, QBrush(QColor(*rgb)))


def credited(line):
    """`line` with the house credit closing it -- the strip's caption is
    written by radar_nexrad and cached in the overlay beside each frame, so
    the credit is added HERE, as the pane paints, rather than baked: every
    frame cached before 2026-09-22 carries a caption-only line and a loop
    mixing the two would flicker."""
    if not line or CREDIT in line:
        return line
    return f"{line}{BAR_SEP}{CREDIT}"


def bar_height(ov):
    """The data bar's height on the pane, in logical px (0: no bar)."""
    bar = ov.bar if ov is not None else None
    return float(bar["h"]) * SCREEN_DPI if bar else 0.0


def _paint_bar(p, bar, w, h, sprites):
    """fb_databar's strip, laid across the foot of THIS pane: black, a cyan
    lid, one centered line of monospace capitals shrunk until it fits the
    pane's own width -- which a baked strip could not do once a zoom or a
    narrower pane had cut its ends off."""
    bh = float(bar["h"]) * SCREEN_DPI
    top = h - bh
    p.fillRect(QRectF(0.0, top, w, bh), _qcolor(bar.get("face"), "#000000"))
    accent = _qcolor(bar.get("accent"), "#00bfff")
    rule = max(float(bar.get("rule") or 1.2) / 72.0,
               0.02 * float(bar["h"])) * SCREEN_DPI
    p.fillRect(QRectF(0.0, top, w, rule), accent)
    line = credited(str(bar.get("line") or ""))
    if not line:
        return
    fam = bar.get("family") or ["DejaVu Sans Mono", "monospace"]
    avail = w - 2.0 * float(bar.get("pad") or 0.14) * SCREEN_DPI
    pt = max(4.0, float(bar.get("text_h") or 0.46) * float(bar["h"]) * 72.0)
    while pt > 3.5:
        f, u = _font(fam, pt)
        if QFontMetricsF(f).horizontalAdvance(line) * u <= avail:
            break
        pt -= 0.25
    item = {"text": line, "pt": pt, "color": [accent.red(), accent.green(),
                                              accent.blue(), accent.alpha()],
            "weight": 400, "family": fam, "ha": "center", "va": "center",
            "ls": 1.2, "stroke": None, "box": None}
    _stamp(p, sprites, item, w / 2.0, top + (bh + rule) / 2.0)


def key_rect(ov, w, h):
    """Where the key sits on a w x h pane -- pinned to its corner at its own
    size, whatever the zoom -- or None when the frame carries none."""
    if ov is None or ov.key is None:
        return None
    img, key = ov.key
    x0, y0, x1, y1 = key["box"]
    kw, kh = img.width() * ov.k, img.height() * ov.k
    y = h - (ov.H - y1) * ov.k - kh
    if key.get("side") == "left":
        x = x0 * ov.k
    else:
        x = w - (ov.W - x1) * ov.k - kw
    return QRectF(x, y, kw, kh)


def _paint_chrome(p, ov, w, h, sprites):
    """What stays put on the pane at every zoom: pinned text, the scale
    inside its edge, the bar across its foot."""
    for it in ov.pins:
        fx, fy = it.get("at") or (0.5, 0.5)
        _stamp(p, sprites, it, fx * w, fy * h)
    r = key_rect(ov, w, h)
    if r is not None:
        p.drawImage(r, ov.key[0])
    if ov.bar:
        _paint_bar(p, ov.bar, w, h, sprites)


# --------------------------------------------------------------------------
# The scale's hover marker: a white rule edged in black standing on the rung
# of the value under the cursor, the number on a tag beside it (Evan,
# 2026-09-28: "a bar that scrolls up and down the colorbar ... that shows you
# the value of whatever the mouse cursor is on top of").
#
# NOT PART OF paint(). paint() is also Save's painter (compose / render_plan)
# and a saved loop must not carry wherever the mouse happened to rest; the
# pane calls paint_key_marker after it, on screen only.
# --------------------------------------------------------------------------
def key_scale(ov):
    """The ladder inside the frame's key: {"body": (x0, y0, x1, y1) in KEY
    IMAGE pixels, "bounds", "extend", "unit"}, or None (the HHC class key,
    or nothing to go on). Worked out once per overlay.

    A frame drawn since the scale rode in its overlay says exactly where the
    colorbar's body is and what bins it spans (nexrad_overlay.Collector.key).
    An older one is measured: the body is the key's one tall opaque column,
    its extent the longest run of rows that column fills, and the bins come
    off the product dir's table.json (the same numbers, written by every
    render) -- or, from a table older than that, the index layer's own even
    span, which is the scale itself for every product whose bins are even."""
    memo = getattr(ov, "_scale_memo", False)
    if memo is not False:
        return memo
    out = None
    try:
        out = _key_scale(ov)
    except Exception:                                      # noqa: BLE001
        out = None
    ov._scale_memo = out
    return out


def _key_scale(ov):
    if ov is None or ov.key is None:
        return None
    img, key = ov.key
    sc = key.get("scale")
    if sc and sc.get("body") and sc.get("bounds"):
        bx0, by0 = key["box"][0], key["box"][1]
        x0, y0, x1, y1 = sc["body"]
        return {"body": (x0 - bx0, y0 - by0, x1 - bx0, y1 - by0),
                "bounds": [float(b) for b in sc["bounds"]],
                "extend": sc.get("extend") or "neither",
                "unit": sc.get("unit") or ""}
    import nexrad_tools
    table = nexrad_tools.frame_table(ov.frame) if ov.frame else None
    if table is None:
        return None                     # the HHC legend, or no scale at all
    body = _measure_body(img)
    if body is None:
        return None
    bounds = table.get("bounds")
    if not bounds:
        lo, step = float(table["lo"]), float(table["step"])
        bounds = [lo, lo + 253.0 * step]
    return {"body": body, "bounds": [float(b) for b in bounds],
            "extend": table.get("extend") or "both",
            "unit": table.get("unit") or ""}


def _measure_body(img):
    """(x0, y0, x1, y1) of a colorbar's body in its key image, or None: the
    columns at least 60% opaque down the image, and the longest run of rows
    those columns fill (the pointed ends narrow, the ticks and title are
    columns of their own)."""
    import numpy as np
    a = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = a.width(), a.height()
    if w < 4 or h < 16:
        return None
    ptr = a.constBits()
    ptr.setsize(a.sizeInBytes())
    px = np.frombuffer(ptr, np.uint8).reshape(h, a.bytesPerLine())[:, :4 * w]
    opaque = px.reshape(h, w, 4)[..., 3] > 200
    col = opaque.sum(axis=0)
    if not col.max():
        return None
    tall = np.where(col >= 0.6 * col.max())[0]
    c0, c1 = int(tall.min()), int(tall.max())
    full = opaque[:, c0:c1 + 1].mean(axis=1) >= 0.97
    best, start = (0, 0, 0), None
    for i, on in enumerate(list(full) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if i - start > best[0]:
                best = (i - start, start, i)
            start = None
    if best[0] < 16:
        return None
    return (float(c0), float(best[1]), float(c1 + 1), float(best[2]))


def key_frac(scale, value):
    """How far up the body `value` sits: 0 at its foot, 1 at its head,
    outside [0, 1] past either end. Uniform in BIN, not in value -- a
    colorbar drawn with boundaries gives every bin the same height."""
    b = scale["bounds"]
    if len(b) < 2:
        return 0.0
    n = len(b) - 1
    if value < b[0]:
        return -1.0
    if value > b[-1]:
        return 2.0
    import bisect
    i = min(n - 1, max(0, bisect.bisect_right(b, value) - 1))
    width = b[i + 1] - b[i]
    return (i + (0.0 if width <= 0 else (value - b[i]) / width)) / n


def paint_key_marker(p, ov, w, h, value, text):
    """The marker on the pane's key at `value`, its tag reading `text`.
    Returns the rule's y on the pane, or None when there is no ladder."""
    r = key_rect(ov, w, h)
    sc = key_scale(ov) if r is not None else None
    if sc is None:
        return None
    s = r.width() / max(1.0, float(ov.key[0].width()))
    x0 = r.left() + sc["body"][0] * s
    x1 = r.left() + sc["body"][2] * s
    top = r.top() + sc["body"][1] * s
    foot = r.top() + sc["body"][3] * s
    f = key_frac(sc, value)
    # past an end: into its point (a twentieth of the body long, the
    # colorbar's own extendfrac), not off the end of the key
    reach = 0.025 * (foot - top)
    if f > 1.0:
        y = top - (reach if sc["extend"] in ("both", "max") else 0.0)
    elif f < 0.0:
        y = foot + (reach if sc["extend"] in ("both", "min") else 0.0)
    else:
        y = foot - f * (foot - top)
    y = float(round(y))
    over = 4.0
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for color, width in ((QColor(0, 0, 0), 6.0), (QColor(255, 255, 255), 2.0)):
        pen = QPen(color)
        pen.setWidthF(width)
        pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(pen)
        p.drawLine(QPointF(x0 - over, y), QPointF(x1 + over, y))
    if text:
        font = QFont("DejaVu Sans Mono")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setBold(True)
        font.setPointSizeF(8.5)
        fm = QFontMetricsF(font)
        tw, th = fm.horizontalAdvance(text) + 10.0, fm.height() + 4.0
        # beside the ladder, on the side the pane has room: over the tick
        # labels a right-hand key carries on its left
        right = ov.key[1].get("side") == "left"
        tx = x1 + over + 3.0 if right else x0 - over - 3.0 - tw
        tx = min(max(tx, 2.0), w - tw - 2.0)
        ty = min(max(y - th / 2.0, 2.0), h - th - 2.0)
        tag = QRectF(tx, ty, tw, th)
        p.setPen(QPen(QColor(255, 255, 255), 1.0))
        p.setBrush(QColor(0, 0, 0, 235))
        p.drawRoundedRect(tag, 3.0, 3.0)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255))
        p.drawText(tag, int(Qt.AlignmentFlag.AlignCenter), text)
    p.restore()
    return y


_SCREEN_SPRITES = SpriteCache()


def paint(p, w, h, pix, ov, zoom=1.0, cx=0.5, cy=0.5, fill=True,
          smooth=True, sprites=None, slack=FILL_SLACK, moving=False,
          glm=None, places=None):
    """Paint the pane: black, the frame's visible slice at the view, then the
    overlay. `pix` is a QPixmap on screen or a QImage in a save. `moving`:
    the view is mid-glide or mid-drag, so the map's lines and the towns are
    carried over from the last settled view rather than worked out again.
    `glm`: the frame's lightning (fb_nexrad_glm.frame_flashes), or None.
    `places`: GR placefile layers (fb_placefile_paint), or None.
    Returns the frame's placement, or None when there was no frame."""
    p.fillRect(QRectF(0.0, 0.0, w, h), QColor("#000000"))
    if pix is None or pix.isNull():
        return None
    iw, ih = pix.width(), pix.height()
    pl = placement(iw, ih, w, h, zoom, cx, cy, fill, slack)
    if pl is None:
        return None
    scale, ox, oy, _dw, _dh = pl
    # ONLY THE VISIBLE SLICE: at the zoom ceiling the whole-frame form asks
    # Qt to scale the scan into an 18 000 px raster and throw most away.
    sx0, sy0 = max(0.0, -ox / scale), max(0.0, -oy / scale)
    sx1 = min(float(iw), (w - ox) / scale)
    sy1 = min(float(ih), (h - oy) / scale)
    if sx1 > sx0 and sy1 > sy0:
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, smooth)
        tgt = QRectF(ox + sx0 * scale, oy + sy0 * scale,
                     (sx1 - sx0) * scale, (sy1 - sy0) * scale)
        src = QRectF(sx0, sy0, sx1 - sx0, sy1 - sy0)
        if isinstance(pix, QImage):
            p.drawImage(tgt, pix, src)
        else:
            p.drawPixmap(tgt, pix, src)
    if ov is None:
        return pl
    sprites = sprites if sprites is not None else _SCREEN_SPRITES
    s = scale * (iw / ov.W if ov.W else 1.0)
    tr = QTransform(s, 0.0, 0.0, s, ox, oy)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    done = _paint_ground(p, ov, tr, w, h, sprites, zoom, moving)
    _paint_items(p, ov, tr, w, h, sprites, zoom, moving, start=done)
    if places:
        import fb_placefile_paint
        fb_placefile_paint.paint(p, places, tr, w, h)
    if glm is not None:
        _paint_glm(p, glm, tr, w, h)
    _paint_chrome(p, ov, w, h, sprites)
    if glm is not None:
        _paint_glm_clock(p, glm, ov, w, h)
    p.restore()
    return pl


# --------------------------------------------------------------------------
# Storm attributes (nexrad_storms): the radar's own cell tracks, MDA
# circulations, TVSs and hail, over the frame at their own size. The looks
# are the ones every D2D / GR reader already knows: the past track as white
# dots, the forecast track dashed with a + at each 15-minute step, the MDA
# as a yellow circle (thick from strength rank 5, spiked when low-level,
# dashed when elevated), a TVS as a red inverted triangle (hollow for an
# ETVS) and hail as a green triangle, filled for probable SEVERE hail.
#
# On top of the radar's own: FrostByte's TVSs (nexrad_tvs, off Level II) as
# the same red triangle rimmed white, each storm's TVS trail back through
# the last hour's volumes, and the forecast TIMING ZONE -- the cone a
# rotating cell's motion carries it through, cut every 15 minutes with the
# clock time, the towns inside it named with theirs (Evan, 2026-09-29: "a
# forecast timing zone and a TVS icon to track supercells"). Rims only, no
# fill: nothing over the echoes shifts the colors they are read by.
# --------------------------------------------------------------------------
STORM_TRACK = "#e8eef2"
STORM_FCST = "#7fd4ff"
STORM_MESO = "#ffd400"
STORM_TVS = "#ff2a2a"
STORM_HAIL = "#35d04a"
STORM_PICK = "#ff4fd8"


TRAIL_MIN = 60.0          # how far back a storm's TVS trail reaches
TRAIL_GAP_KM = 15.0       # one volume's TVS to the next along a trail
SWATH_MIN = 60.0          # how far back the rotation and hail swaths reach


def storm_layer(body, frame, width_px, selected=None, history=(),
                swaths=False):
    """What paint_storms draws for one frame: the volume json `body`
    placed on `frame` (a panel frame `width_px` wide), or None when the
    frame's window is unknown or there is no volume. `history` is the
    volumes before this one, newest first -- each storm's TVS trail comes
    from them, and with `swaths` the hour's rotation and hail swaths
    (swath_points). Plain data -- Save carries it to its worker thread."""
    if not body or not width_px:
        return None
    import nexrad_storms
    geo = nexrad_storms.frame_geo(frame, width_px)
    if geo is None:
        return None
    return {"geo": geo, "cells": body.get("cells") or (),
            "mesos": body.get("mesos") or (), "tvs": body.get("tvs") or (),
            "rot": body.get("rot") or (), "sel": selected,
            "icao": body.get("icao"), "valid": body.get("valid"),
            "zones": storm_zones(body, selected, history),
            "trails": tvs_trails(body, history),
            "swaths": swath_points(body, history) if swaths else None}


def swath_points(body, history=(), reach_min=SWATH_MIN):
    """{"shear": [[x, y, kt]], "hail": [[x, y, in]]} over this volume and
    the ones before it within `reach_min` (nexrad_tvs.shear_points and
    nexrad_storms.hail_points, kept on each volume): the rotation track
    and the hail swath the loop has seen, oldest first so the newest
    draws on top."""
    try:
        t0 = datetime.fromisoformat(body.get("valid"))
    except (TypeError, ValueError):
        return {"shear": [], "hail": []}
    vols = []
    for old in history or ():
        try:
            age = (t0 - datetime.fromisoformat(old.get("valid"))
                   ).total_seconds() / 60.0
        except (TypeError, ValueError):
            continue
        if 0 < age <= reach_min:
            vols.append((age, old))
    vols.sort(key=lambda av: -av[0])
    shear, hail = [], []
    for _age, b in vols + [(0.0, body)]:
        shear.extend(b.get("shear") or ())
        hail.extend(b.get("hail") or ())
    return {"shear": shear, "hail": hail}


# A frame's storm layer, drawn once per view and kept as a pixmap: a loop
# replays the same 48 layers, and drawing one from its data (tracks, icons,
# zones, ~50 haloed labels) was 10 ms a pane -- the loop's ceiling with
# Storms on. Keyed by what the drawing depends on: the volume, the pick,
# the frame's window, the view and the pane. Budgeted in bytes: past it the
# oldest go, and a loop that does not fit just draws (the miss costs one
# blit more than drawing straight to the pane).
_SPRITES = {}
_SPRITE_BYTES = [0]
STORM_SPRITE_BUDGET = 128 << 20


def _sprite_key(layer, pl, w, h, dpr):
    return (layer.get("icao"), layer.get("valid"), layer.get("sel"),
            layer.get("swaths") is not None, tuple(layer["geo"]),
            tuple((d.get("storm_id"), d.get("dv_kt"))
                  for d in layer.get("rot") or ()),
            tuple((z.get("id"), z.get("kind"))
                  for z in layer.get("zones") or ()),
            round(pl[0], 5), round(pl[1], 2), round(pl[2], 2),
            int(w), int(h), round(dpr, 3))


def paint_storms_cached(p, layer, pl, w, h):
    """paint_storms through the sprite cache: for the pane (Save draws each
    frame once and uses paint_storms itself)."""
    if not layer or pl is None or w <= 0 or h <= 0:
        return
    dpr = p.device().devicePixelRatioF() or 1.0
    key = _sprite_key(layer, pl, w, h, dpr)
    pm = _SPRITES.get(key)
    if pm is None:
        pm = QPixmap(max(1, int(math.ceil(w * dpr))),
                     max(1, int(math.ceil(h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        paint_storms(q, layer, pl)
        q.end()
        size = pm.width() * pm.height() * 4
        while _SPRITES and _SPRITE_BYTES[0] + size > STORM_SPRITE_BUDGET:
            old = next(iter(_SPRITES))
            gone = _SPRITES.pop(old)
            _SPRITE_BYTES[0] -= gone.width() * gone.height() * 4
        _SPRITES[key] = pm
        _SPRITE_BYTES[0] += size
    p.drawPixmap(0, 0, pm)


def storm_sprites():
    """(entries, bytes) held -- for tests and the diagnostics."""
    return len(_SPRITES), _SPRITE_BYTES[0]


_ZONES = {}


def storm_zones(body, selected=None, history=()):
    """The timing zones (nexrad_storms.timing_zone) of a volume's
    corroborated cells -- a TVS, the radar's or FrostByte's, or a
    mesocyclone / rotation carried since an earlier volume in `history`
    (newest first; nexrad_storms.corroborated) -- and of the picked one,
    each with its kind ("tvs", "meso", "pick"), what it starts from
    ("origin": the cell's circulation, nexrad_storms.circulation, or
    "cell") and the towns inside it (zone_towns). A one-volume
    mesocyclone gets none: the pick's zone is blue, not yellow, until the
    rotation holds. Kept per volume, pick and history: a loop asks every
    frame."""
    import nexrad_storms as ns
    history = [b for b in (history or ()) if b]
    key = (body.get("icao"), body.get("valid"), selected,
           tuple((d.get("storm_id"), d.get("dv_kt"))
                 for d in body.get("rot") or ()),
           tuple((b.get("valid"),
                  tuple(sorted(str(c.get("id")) for c in b.get("cells") or ()
                               if ns.rotating(c))))
                 for b in history[:3]))
    got = _ZONES.get(key)
    if got is not None:
        return got
    towns = None
    try:
        import nexrad_overlay
        towns = nexrad_overlay.gazetteer()
    except Exception:                                    # noqa: BLE001
        pass
    lat, lon, valid = body.get("lat"), body.get("lon"), body.get("valid")
    out = []
    for c in body.get("cells") or ():
        pick = c.get("id") == selected
        held = ns.corroborated(c, body, history)
        if not (pick or held):
            continue
        circ = ns.circulation(c, body)
        origin = circ[:2] if circ else None
        z = ns.timing_zone(c, valid, origin=origin)
        if z is None:
            continue
        kind = ("pick" if not held
                else "tvs" if c.get("tvs") or ns.fb_tvs(c) else "meso")
        z.update(id=c["id"], kind=kind, pick=pick,
                 origin=circ[2] if circ else "cell",
                 towns=ns.zone_towns(c, lat, lon, towns, valid=valid,
                                     limit=8 if pick else 5,
                                     origin=origin))
        out.append(z)
    if len(_ZONES) > 256:
        _ZONES.clear()
    _ZONES[key] = out
    return out


def _tvs_points(body):
    """[(storm id, x, y, src)] every TVS in a volume -- FrostByte's ("fb"),
    the MDA's flag ("mda"), NTV's ("ntv") -- and FrostByte's rotation
    ("fbrot"), which keeps a supercell's trail going between its TVSs."""
    out = [(d.get("storm_id") or "", d["x"], d["y"],
            "fb" if d.get("kind", "tvs") == "tvs" else "fbrot")
           for d in body.get("rot") or ()]
    out += [(m.get("storm_id") or "", m["x"], m["y"], "mda")
            for m in body.get("mesos") or () if m.get("tvs")]
    out += [(t.get("storm_id") or "", t["x"], t["y"], "ntv")
            for t in body.get("tvs") or ()]
    return out


def tvs_trails(body, history=()):
    """{storm id: [(x, y), ...]} where each storm with a TVS now had one in
    the volumes before (`history`, newest first) over the last TRAIL_MIN,
    newest first: the same storm's TVS nearest the trail's last point,
    within TRAIL_GAP_KM (a volume without one is stepped over)."""
    now = {}
    for sid, x, y, _src in _tvs_points(body):
        if sid and sid not in now:
            now[sid] = (x, y)
    if not now or not history:
        return {}
    try:
        t0 = datetime.fromisoformat(body.get("valid"))
    except (TypeError, ValueError):
        return {}
    trails = {sid: [] for sid in now}
    last = dict(now)
    for old in history:
        try:
            age = (t0 - datetime.fromisoformat(old.get("valid"))
                   ).total_seconds() / 60.0
        except (TypeError, ValueError):
            continue
        if age <= 0 or age > TRAIL_MIN:
            continue
        pts = _tvs_points(old)
        for sid in trails:
            lx, ly = last[sid]
            near = [(math.hypot(x - lx, y - ly), x, y)
                    for s2, x, y, _src in pts if s2 == sid]
            near = [n for n in near if n[0] <= TRAIL_GAP_KM]
            if near:
                _d, x, y = min(near)
                trails[sid].append((x, y))
                last[sid] = (x, y)
    return {sid: t for sid, t in trails.items() if t}


def _storm_xy(layer, pl, x, y):
    """km east/north of the radar -> pane point, through the frame."""
    kpp, x0, y0 = layer["geo"]
    scale, ox, oy = pl[0], pl[1], pl[2]
    return QPointF(ox + (x0 + x / kpp) * scale, oy + (y0 - y / kpp) * scale)


def _tri(c, r, down=False):
    s = -1.0 if down else 1.0
    path = QPainterPath()
    path.moveTo(c.x(), c.y() - s * r)
    path.lineTo(c.x() + 0.87 * r, c.y() + s * 0.5 * r)
    path.lineTo(c.x() - 0.87 * r, c.y() + s * 0.5 * r)
    path.closeSubpath()
    return path


_GLYPHS = {}
_GLYPH_PAD = 4.0


def _halo_text(p, pt, text, color, size_pt=8.0, bold=True):
    """Text with a black halo, baseline starting at `pt`. Rendered once per
    (text, color, size, device ratio) into a small image and blitted after
    that: a 55-cell volume puts ~50 of these on every paint of every pane,
    and stroking each as a path was a third of a loop step."""
    if not text:
        return
    dpr = p.device().devicePixelRatioF() or 1.0
    key = (text, str(color), float(size_pt), bool(bold), round(dpr, 3))
    hit = _GLYPHS.get(key)
    if hit is None:
        f = QFont()
        f.setPixelSize(max(1, int(round(size_pt * PX_PER_PT))))
        f.setBold(bold)
        fm = QFontMetricsF(f)
        asc, w = fm.ascent(), fm.horizontalAdvance(text)
        lw, lh = w + 2 * _GLYPH_PAD, asc + fm.descent() + 2 * _GLYPH_PAD
        img = QImage(max(1, int(math.ceil(lw * dpr))),
                     max(1, int(math.ceil(lh * dpr))),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addText(QPointF(_GLYPH_PAD, _GLYPH_PAD + asc), f, text)
        q.strokePath(path, _pen(QColor(0, 0, 0, 220), 2.2))
        q.fillPath(path, QBrush(QColor(color)))
        q.end()
        if len(_GLYPHS) > 1024:
            _GLYPHS.clear()
        hit = _GLYPHS[key] = (img, asc)
    img, asc = hit
    p.drawImage(QPointF(pt.x() - _GLYPH_PAD, pt.y() - asc - _GLYPH_PAD), img)


def _id_spot(c, here, size_pt=8.0):
    """Where a cell's ID goes: on its trailing side, opposite the way it
    moves, so the label never sits on its own forecast track (above-right
    for a cell with no motion yet). Returns the text's baseline start."""
    f = QFont()
    f.setPixelSize(max(1, int(round(size_pt * PX_PER_PT))))
    f.setBold(True)
    fm = QFontMetricsF(f)
    w, h = fm.horizontalAdvance(c["id"]), fm.ascent()
    d = c.get("dir_from")
    if d is None or not c.get("spd_kt"):
        return QPointF(here.x() + 6, here.y() - 6)
    # dir_from points back along the track; screen y runs down.
    ux, uy = math.sin(math.radians(d)), -math.cos(math.radians(d))
    reach = 8.0 + 0.5 * max(w, h)
    cx, cy = here.x() + ux * reach, here.y() + uy * reach
    return QPointF(cx - w / 2.0, cy + h / 2.0)


TVS_ICON_R = 9.0


def _tvs_icon(p, c, etvs=False, fb=False, r=TVS_ICON_R, tds=False):
    """The TVS triangle, point down: filled red, hollow for an ETVS; the
    radar's cased black, FrostByte's (nexrad_tvs) rimmed white. With
    debris (`tds`, a tornado on the ground) a black ball sits in it."""
    tri = _tri(c, r, down=True)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(QColor("#ffffff") if fb else QColor(0, 0, 0), 3.2))
    p.drawPath(tri)
    p.setPen(_pen(QColor(STORM_TVS), 1.6))
    p.setBrush(Qt.BrushStyle.NoBrush if etvs else QBrush(QColor(STORM_TVS)))
    p.drawPath(tri)
    if tds:
        p.setPen(_pen(QColor("#ffffff"), 0.8))
        p.setBrush(QBrush(QColor(0, 0, 0)))
        p.drawEllipse(QPointF(c.x(), c.y() - 0.1 * r), 0.36 * r, 0.36 * r)
    p.setBrush(Qt.BrushStyle.NoBrush)


def _rot_icon(p, c, r=7.0):
    """FrostByte's rotation tier: the MDA's yellow ring, rimmed white."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(QColor("#ffffff"), 3.4))
    p.drawEllipse(c, r, r)
    p.setPen(_pen(QColor(STORM_MESO), 1.8))
    p.drawEllipse(c, r, r)


# Orange, not the TVS red: a tornado warning's polygon is red, and a red
# zone over it read as one more rim of the warning.
STORM_ZONE_TVS = "#ff9a1f"
ZONE_COLORS = {"tvs": STORM_ZONE_TVS, "meso": STORM_MESO, "pick": STORM_FCST}


def _paint_zone(p, z, at):
    """One timing zone: its rim, the slices with their times, its axis,
    and the towns inside it with theirs. Cased black under every line so
    it reads over any echo; no fill."""
    color = QColor(ZONE_COLORS.get(z.get("kind"), STORM_FCST))
    casing = QColor(0, 0, 0, 200)
    rim = QPainterPath()
    pts = [at(x, y) for x, y in z["outline"]]
    rim.moveTo(pts[0])
    for q in pts[1:]:
        rim.lineTo(q)
    rim.closeSubpath()
    lw = 2.2 if z.get("pick") else 1.8
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(_pen(casing, lw + 1.8))
    p.drawPath(rim)
    p.setPen(_pen(color, lw))
    p.drawPath(rim)
    a, b = (at(x, y) for x, y in z["axis"])
    p.setPen(_pen(color, 0.9, dash_pt=(2.0, 3.0)))
    p.drawLine(a, b)
    for t in z["ticks"]:
        qa, qb = at(*t["a"]), at(*t["b"])
        p.setPen(_pen(casing, 2.6, dash_pt=(4.0, 2.5)))
        p.drawLine(qa, qb)
        p.setPen(_pen(color, 1.0, dash_pt=(4.0, 2.5)))
        p.drawLine(qa, qb)
        when = _hhmmz(t.get("at")) or f"+{t['min']}m"
        lq = at(*t["label"])
        _halo_text(p, QPointF(lq.x() - 2, lq.y() + 4), when,
                   color.name(), 8.0)
    for e in z.get("towns") or ():
        q = at(e["x"], e["y"])
        p.setPen(_pen(QColor(0, 0, 0), 1.0))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(q, 2.6, 2.6)
        p.setBrush(Qt.BrushStyle.NoBrush)
        when = _hhmmz(e.get("at")) or f"{e['eta_min']:.0f}m"
        _halo_text(p, QPointF(q.x() + 5, q.y() - 3),
                   f"{e['name']} {when}", "#ffffff", 7.5)


def _hhmmz(iso):
    try:
        return datetime.fromisoformat(iso).strftime("%H:%MZ")
    except (TypeError, ValueError):
        return ""


# The swaths' colors, by strength: the rotation track (couplet kt) in
# yellow, orange, red; the hail swath (MESH inches) in greens, darkest
# largest. Squares a bin wide, translucent, under everything else.
SHEAR_STEPS = ((80, "#ff2a2a"), (60, "#ff8a1f"), (40, "#ffd400"))
HAIL_STEPS = ((2.0, "#00a040"), (1.0, "#35d04a"), (0.75, "#9dff9d"))


def _paint_swaths(p, swaths, at, km_px):
    """The hour's rotation track and hail swath, one drawPoints a color:
    thousands of gates cost one call each."""
    from PyQt6.QtCore import QPointF as _P
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    for pts, steps, w_km, alpha in ((swaths.get("hail") or (), HAIL_STEPS,
                                     1.0, 120),
                                    (swaths.get("shear") or (), SHEAR_STEPS,
                                     0.5, 150)):
        if not pts:
            continue
        w = max(2.5, w_km * km_px)
        buckets = {c: [] for _s, c in steps}
        for x, y, v in pts:
            for s, c in steps:
                if v >= s:
                    buckets[c].append(at(x, y))
                    break
        for s, c in reversed(steps):
            q = buckets[c]
            if not q:
                continue
            col = QColor(c)
            col.setAlpha(alpha)
            pen = QPen(col, w)
            pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            p.setPen(pen)
            p.drawPoints([_P(pt) for pt in q])
    p.restore()


def _paint_trail(p, layer, sid, trail, at):
    """A storm's TVS trail: where its TVS (or FrostByte's rotation) was in
    the last hour's volumes, red dots joined back from the one it has now."""
    here = None
    for s2, x, y, _src in _tvs_points({"rot": layer.get("rot"),
                                       "mesos": layer.get("mesos"),
                                       "tvs": layer.get("tvs")}):
        if s2 == sid:
            here = at(x, y)
            break
    pts = [at(x, y) for x, y in trail]
    if here is not None:
        pts = [here] + pts
    if len(pts) >= 2:
        path = QPainterPath(pts[0])
        for q in pts[1:]:
            path.lineTo(q)
        p.setPen(_pen(QColor(0, 0, 0, 220), 3.6))
        p.drawPath(path)
        p.setPen(_pen(QColor(STORM_TVS), 1.8))
        p.drawPath(path)
    for q in pts[1 if here is not None else 0:]:
        p.setPen(_pen(QColor(0, 0, 0), 1.0))
        p.setBrush(QBrush(QColor(STORM_TVS)))
        p.drawEllipse(q, 3.0, 3.0)
        p.setBrush(Qt.BrushStyle.NoBrush)


def paint_storms(p, layer, pl):
    """Draw a storm_layer over a frame placed at `pl` (paint()'s return)."""
    if not layer or pl is None:
        return
    at = lambda x, y: _storm_xy(layer, pl, x, y)          # noqa: E731
    kpp = layer["geo"][0]
    km_px = pl[0] / kpp                    # pane px per km at this zoom
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if layer.get("swaths"):
        _paint_swaths(p, layer["swaths"], at, km_px)
    for z in layer.get("zones") or ():
        _paint_zone(p, z, at)
    for sid, trail in (layer.get("trails") or {}).items():
        _paint_trail(p, layer, sid, trail, at)
    for c in layer["cells"]:
        here = at(c["x"], c["y"])
        past = [at(x, y) for x, y in c.get("past") or ()]
        if past:
            p.setPen(_pen(QColor(STORM_TRACK), 0.9))
            path = QPainterPath(here)
            for q in past:
                path.lineTo(q)
            p.drawPath(path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(STORM_TRACK)))
            for q in past:
                p.drawEllipse(q, 2.0, 2.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
        fcst = [at(x, y) for x, y in c.get("fcst") or ()]
        if fcst:
            p.setPen(_pen(QColor(STORM_FCST), 1.0, dash_pt=(3.0, 2.0)))
            path = QPainterPath(here)
            for q in fcst:
                path.lineTo(q)
            p.drawPath(path)
            p.setPen(_pen(QColor(STORM_FCST), 1.1))
            for q in fcst:
                p.drawLine(QPointF(q.x() - 4, q.y()), QPointF(q.x() + 4, q.y()))
                p.drawLine(QPointF(q.x(), q.y() - 4), QPointF(q.x(), q.y() + 4))
    for m in layer["mesos"]:
        c = at(m["x"], m["y"])
        r = max(7.0, float(m.get("radius_km") or 0.0) * km_px)
        strong = (m.get("rank") or 0) >= 5 and not m.get("weak")
        pen = _pen(QColor(STORM_MESO), 2.2 if strong else 1.1,
                   dash_pt=(3.0, 2.0) if m.get("elevated") else None)
        p.setPen(pen)
        p.drawEllipse(c, r, r)
        if m.get("low"):
            for k in range(4):
                a = math.radians(45 + 90 * k)
                p.drawLine(QPointF(c.x() + r * math.cos(a),
                                   c.y() + r * math.sin(a)),
                           QPointF(c.x() + (r + 5) * math.cos(a),
                                   c.y() + (r + 5) * math.sin(a)))
        if m.get("tvs"):
            # The MDA's own TVS flag: a TVS goes with this circulation --
            # inside its ring, which stays in sight round it.
            _tvs_icon(p, QPointF(c.x(), c.y()),
                      r=max(5.0, min(TVS_ICON_R, r - 2.5)))
    for t in layer["tvs"]:
        _tvs_icon(p, at(t["x"], t["y"]), etvs=t.get("etvs"))
    for d in layer.get("rot") or ():
        if d.get("kind", "tvs") == "tvs" or d.get("tds"):
            _tvs_icon(p, at(d["x"], d["y"]), etvs=d.get("etvs"), fb=True,
                      tds=bool(d.get("tds")))
        else:
            _rot_icon(p, at(d["x"], d["y"]))
    for c in layer["cells"]:
        here = at(c["x"], c["y"])
        posh, poh = c.get("posh") or 0, c.get("poh") or 0
        if posh >= 50 or poh >= 50:
            hc = QPointF(here.x() + 10, here.y() + 8)
            p.setPen(_pen(QColor(STORM_HAIL), 1.2))
            p.setBrush(QBrush(QColor(STORM_HAIL)) if posh >= 50
                       else Qt.BrushStyle.NoBrush)
            p.drawPath(_tri(hc, 6.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if c.get("hail_text") and (c.get("hail_in") or 0) >= 0.75:
                _halo_text(p, QPointF(hc.x() + 7, hc.y() + 4),
                           c["hail_text"], STORM_HAIL, 7.0)
        p.setPen(_pen(QColor(STORM_TRACK), 1.2))
        p.drawEllipse(here, 4.0, 4.0)
        _halo_text(p, _id_spot(c, here), c["id"], "#ffffff", 8.0)
        if c["id"] == layer.get("sel"):
            p.setPen(_pen(QColor(STORM_PICK), 1.6))
            p.drawEllipse(here, 13.0, 13.0)
    p.restore()


def storm_at(layer, pl, pos, slop=14.0):
    """The cell whose marker is nearest pane point `pos`, within `slop`
    px, or None."""
    if not layer or pl is None:
        return None
    best, gap = None, slop
    by_id = {c["id"]: c for c in layer["cells"]}
    marks = [(c["x"], c["y"], c) for c in layer["cells"]]
    # A TVS icon answers for its storm too: it can sit a few km off the
    # cell's centroid, and it is what the reader points at.
    marks += [(x, y, by_id[sid]) for sid, x, y, _src in _tvs_points(
        {"rot": layer.get("rot"), "mesos": layer.get("mesos"),
         "tvs": layer.get("tvs")}) if sid in by_id]
    for x, y, c in marks:
        q = _storm_xy(layer, pl, x, y)
        d = math.hypot(q.x() - pos.x(), q.y() - pos.y())
        if d <= gap:
            best, gap = c, d
    return best


def storm_tip(c):
    """The tooltip for one cell: its table row, said out."""
    import nexrad_storms as ns
    row = dict(zip(ns.TABLE_COLUMNS, (t for t, _k in ns.cell_row(c))))
    bits = [f"<b>Cell {html.escape(c['id'])}</b>"]
    if c.get("tvs"):
        bits[0] += " · <span style='color:#ff5a5a'>TVS</span> (radar)"
    rot = c.get("rot")
    if rot:
        import nexrad_storms as ns
        kind = ("TDS" if rot.get("tds")
                else ("ETVS" if rot.get("etvs") else "TVS") if ns.fb_tvs(c)
                else "rotation")
        bits[0] += f" · <span style='color:#ff5a5a'>{kind}</span> (FrostByte)"
        bits.append(f"FrostByte {kind}: ΔV {rot.get('dv_kt')} kt, "
                    f"{rot.get('low_dv_kt')} kt at its base · "
                    f"{rot.get('tilts')} tilts, "
                    f"{rot.get('base_kft')}–{rot.get('top_kft')} kft ARL")
        if rot.get("tds"):
            bits.append("debris lofted in the couplet"
                        + (f" (CC {rot['tds_cc']:.2f})"
                           if rot.get("tds_cc") is not None else "")
                        + ": a tornado on the ground")
    bits.append(f"max {row['dBZ max']} dBZ at {row['Hgt kft']} kft · "
                f"top {row['Top kft']} kft")
    if row["Meso"] != "—":
        bits.append(f"mesocyclone, strength rank {row['Meso']}")
    if c.get("posh") is not None or c.get("poh") is not None:
        bits.append(f"hail: severe {row['POSH %']}% · any {row['POH %']}% · "
                    f"max {row['Hail in']} in")
    bits.append(f"moving from {row['Motion']} · {row['Az/Ran']}")
    return "<br>".join(bits)


# --------------------------------------------------------------------------
# Save: the view, frame by frame
# --------------------------------------------------------------------------
def load_base(path, floor=None):
    """A frame as a QImage, with the reader's threshold applied the way the
    pane applies it (nexrad_tools.apply_floor), off the GUI thread."""
    if floor is not None:
        try:
            import nexrad_tools
            arr = nexrad_tools.apply_floor(path, floor)
        except Exception:                                # noqa: BLE001
            arr = None
        if arr is not None:
            hh, ww = arr.shape[:2]
            return QImage(arr.tobytes(), ww, hh, 3 * ww,
                          QImage.Format.Format_RGB888).copy()
    return QImage(path)


def compose(cells, size, k=1.0, sprites=None):
    """One saved frame: `cells` are (x, y, w, h, base QImage, Overlay or
    None, (zoom, cx, cy), fill[, glm[, places[, storms]]]) in the layout's logical px, `size`
    the layout's (w, h). Drawn at device pixel ratio `k`."""
    lw, lh = size
    img = QImage(max(2, int(round(lw * k))), max(2, int(round(lh * k))),
                 QImage.Format.Format_RGB32)
    img.setDevicePixelRatio(k)
    img.fill(QColor("#000000"))
    sprites = sprites if sprites is not None else SpriteCache()
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for cell in cells:
        x, y, w, h, base, ov, view, fill = cell[:8]
        glm = cell[8] if len(cell) > 8 else None
        places = cell[9] if len(cell) > 9 else None
        storms = cell[10] if len(cell) > 10 else None
        p.save()
        p.translate(x, y)
        p.setClipRect(QRectF(0.0, 0.0, w, h))
        z, cx, cy = view
        pl = paint(p, w, h, base, ov, z, cx, cy, fill,
                   smooth=z <= 4.0, sprites=sprites, glm=glm, places=places)
        paint_storms(p, storms, pl)
        p.restore()
    p.end()
    return img


def natural_size(path):
    """A frame's size on the pane it was drawn for (logical px): half its
    pixels for an overlay frame (drawn at twice the pane's), its pixels for
    anything older."""
    img = QImage(path)
    if img.isNull():
        return None
    ov = Overlay.for_frame(path)
    k = ov.k if ov is not None else 1.0
    return max(2, int(round(img.width() * k))), max(2, int(round(img.height() * k)))


def frame_image(frame, size, k=1.0, sprites=None):
    """One frame of an export plan (NexradSiteViewer.export_plan) painted
    as a QImage, or None when none of its panes could be read."""
    cells = []
    for c in frame["cells"]:
        base = load_base(c["path"], c.get("floor"))
        if base.isNull():
            continue
        x, y, w, h = c["rect"]
        cells.append((x, y, w, h, base, Overlay.for_frame(c["path"]),
                      tuple(c.get("view") or (1.0, 0.5, 0.5)),
                      bool(c.get("fill", True)), c.get("glm"),
                      c.get("places"),
                      storm_layer(c.get("storms"), c["path"], base.width(),
                                  c.get("storm_sel"),
                                  history=c.get("storm_hist") or ())))
    if not cells:
        return None
    return compose(cells, size, k, sprites)


def render_plan(plan, out_dir, k=1.0, progress=None):
    """Every frame of an export plan as a PNG in `out_dir`; returns their
    paths in loop order. `progress(done, total)` is called after each."""
    sprites = SpriteCache()
    frames = plan["frames"]
    out = []
    for n, fr in enumerate(frames):
        img = frame_image(fr, plan["size"], k, sprites)
        if img is not None:
            path = os.path.join(out_dir, fr["name"])
            if not img.save(path, "PNG"):
                raise OSError(f"could not write {path}")
            out.append(path)
        if progress is not None:
            progress(n + 1, len(frames))
    if not out:
        raise ValueError("no frames to save")
    return out
