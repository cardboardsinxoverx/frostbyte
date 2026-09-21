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
import html
import math
import os
import threading

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage,
                         QPainter, QPainterPath, QPen, QTransform)

import nexrad_overlay

SCREEN_DPI = nexrad_overlay.SCREEN_DPI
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


class SpriteCache:
    """Labels drawn once and stamped: a loop shows the same city names and
    chips on every frame, and a label is the same picture wherever it
    lands. Keyed by what the label looks like and the device pixel ratio
    it is drawn for. One per thread (see the module notes)."""

    MAX = 4000

    def __init__(self):
        self._d = {}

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
            if it.get("info") and it.get("fill"):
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
        items.sort(key=lambda e: e[0])            # stable: draw order holds
        self.items = items
        self.pins = list(spec.get("pins") or ())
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
def _pen(color, width_pt, dash_pt=None, cap=Qt.PenCapStyle.RoundCap):
    w = max(0.1, float(width_pt) * PX_PER_PT)
    pen = QPen(color, w)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(cap)
    if dash_pt:
        # Qt counts a dash in pen widths; the overlay keeps it in points as
        # drawn, the same length under a wide casing as on the line itself.
        pen.setDashPattern([max(0.05, float(d) / float(width_pt))
                            for d in dash_pt])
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


def _paint_items(p, ov, tr, w, h, sprites):
    """The overlay's ground-tied pieces, through `tr` (frame px -> pane)."""
    view = QRectF(-60.0, -60.0, w + 120.0, h + 120.0)
    for _z, kind, obj in ov.items:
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
    line = str(bar.get("line") or "")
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


def _paint_chrome(p, ov, w, h, sprites):
    """What stays put on the pane at every zoom: pinned text, the scale
    inside its edge, the bar across its foot."""
    for it in ov.pins:
        fx, fy = it.get("at") or (0.5, 0.5)
        _stamp(p, sprites, it, fx * w, fy * h)
    if ov.key is not None:
        img, key = ov.key
        x0, y0, x1, y1 = key["box"]
        kw, kh = img.width() * ov.k, img.height() * ov.k
        y = h - (ov.H - y1) * ov.k - kh
        if key.get("side") == "left":
            x = x0 * ov.k
        else:
            x = w - (ov.W - x1) * ov.k - kw
        p.drawImage(QRectF(x, y, kw, kh), img)
    if ov.bar:
        _paint_bar(p, ov.bar, w, h, sprites)


_SCREEN_SPRITES = SpriteCache()


def paint(p, w, h, pix, ov, zoom=1.0, cx=0.5, cy=0.5, fill=True,
          smooth=True, sprites=None, slack=FILL_SLACK):
    """Paint the pane: black, the frame's visible slice at the view, then the
    overlay. `pix` is a QPixmap on screen or a QImage in a save. Returns
    the frame's placement, or None when there was no frame to place."""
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
    _paint_items(p, ov, tr, w, h, sprites)
    _paint_chrome(p, ov, w, h, sprites)
    p.restore()
    return pl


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
    None, (zoom, cx, cy), fill) in the layout's logical px, `size` the
    layout's (w, h). Drawn at device pixel ratio `k`."""
    lw, lh = size
    img = QImage(max(2, int(round(lw * k))), max(2, int(round(lh * k))),
                 QImage.Format.Format_RGB32)
    img.setDevicePixelRatio(k)
    img.fill(QColor("#000000"))
    sprites = sprites if sprites is not None else SpriteCache()
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    for x, y, w, h, base, ov, view, fill in cells:
        p.save()
        p.translate(x, y)
        p.setClipRect(QRectF(0.0, 0.0, w, h))
        z, cx, cy = view
        paint(p, w, h, base, ov, z, cx, cy, fill,
              smooth=z <= 4.0, sprites=sprites)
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
                      bool(c.get("fill", True))))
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
