"""fb_placefile_paint.py -- GR placefiles drawn over the NEXRAD pane.

fb_placefile reads a placefile and places what a frame shows in that frame's
pixels; this draws it, inside fb_nexrad_view.paint, over the map and under
the chrome, for the pane and for Save/Copy alike.

A "layer" is one placefile ready for a frame:

    {"prims": fb_placefile.place(...), "sheets": {file number: local path},
     "fonts": the file's Font table, "icon_files": its IconFile table}

Sizes are GR's: icon sheets, fonts, line widths and Object offsets are in
screen pixels (GR_PX logical px each, 1.0 at the pane's 96 dpi), constant
under zoom the way the pane's labels are. Drawn in the file's own order,
since a placefile relies on it (a fill first, its outline over it).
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
import math
import os
import threading

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (QBrush, QColor, QFont, QImage, QPainterPath, QPen,
                         QPolygonF)

import nexrad_overlay

# One GR pixel in the pane's logical px (a pane point is SCREEN_DPI / 72 px;
# a GR pixel is a 96-dpi pixel).
GR_PX = nexrad_overlay.SCREEN_DPI / 96.0
HOVER_PX = 8.0

_LOCK = threading.Lock()
_SHEETS = {}                      # path -> (mtime, QImage)
_TILES = {}                       # (path, mtime, w, h, index) -> QImage


def sheet_image(path):
    """An icon sheet as a QImage with alpha, or None. The spec: a sheet with
    no alpha channel has its pure black (0, 0, 0) made transparent. QImage
    (not QPixmap), so a save thread may use it too."""
    if not path:
        return None
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    with _LOCK:
        hit = _SHEETS.get(path)
        if hit is not None and hit[0] == mt:
            return hit[1]
    img = QImage(path)
    if img.isNull():
        return None
    if not img.hasAlphaChannel():
        img = img.convertToFormat(QImage.Format.Format_ARGB32)
        import numpy as np
        ptr = img.bits()
        ptr.setsize(img.sizeInBytes())
        a = np.frombuffer(ptr, np.uint32).reshape(img.height(),
                                                  img.bytesPerLine() // 4)
        a[(a & 0x00FFFFFF) == 0] = 0
    else:
        img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    with _LOCK:
        if len(_SHEETS) > 64:
            _SHEETS.clear()
            _TILES.clear()
        _SHEETS[path] = (mt, img)
    return img


def icon_tile(path, spec, index):
    """Icon `index` (1-based, by row, left to right, top to bottom) of the
    sheet at `path`, or None when the sheet or the index is not there."""
    img = sheet_image(path)
    if img is None:
        return None
    w, h = int(spec.get("w") or 0), int(spec.get("h") or 0)
    if w <= 0 or h <= 0:
        return None
    key = (path, img.cacheKey(), w, h, int(index))
    with _LOCK:
        hit = _TILES.get(key)
    if hit is not None:
        return hit
    cols = max(1, img.width() // w)
    i = int(index) - 1
    r, c = divmod(i, cols)
    if i < 0 or (r + 1) * h > img.height():
        return None
    tile = img.copy(c * w, r * h, w, h)
    with _LOCK:
        if len(_TILES) > 4000:
            _TILES.clear()
        _TILES[key] = tile
    return tile


def _qc(c):
    c = tuple(c or (255, 255, 255, 255))
    return QColor(int(c[0]), int(c[1]), int(c[2]),
                  int(c[3]) if len(c) > 3 else 255)


def _font(spec):
    spec = spec or {}
    f = QFont()
    face = str(spec.get("face") or "Courier New")
    f.setFamilies([face, "DejaVu Sans Mono"])
    if "courier" in face.lower() or "mono" in face.lower():
        f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPixelSize(max(6, int(round(float(spec.get("px") or 11) * GR_PX))))
    flags = int(spec.get("flags") or 0)
    f.setBold(bool(flags & 1))
    f.setItalic(bool(flags & 2))
    return f


def screen_points(prim, tr):
    """A prim's points in pane px: the view's transform on its frame px,
    then its GR-pixel offsets (Object members) at their own size."""
    import numpy as np
    xy = np.asarray(prim["xy"], float)
    off = np.asarray(prim["off"], float)
    x = tr.m11() * xy[:, 0] + tr.dx() + off[:, 0] * GR_PX
    y = tr.m22() * xy[:, 1] + tr.dy() + off[:, 1] * GR_PX
    return x, y


def _onscreen(x, y, w, h, pad):
    return not (x.max() < -pad or x.min() > w + pad
                or y.max() < -pad or y.min() > h + pad)


def paint(p, layers, tr, w, h):
    """Every layer's prims over the pane (painter already antialiased and
    saved by fb_nexrad_view.paint)."""
    for layer in layers or ():
        if not layer:
            continue
        fonts = layer.get("fonts") or {}
        specs = layer.get("icon_files") or {}
        sheets = layer.get("sheets") or {}
        for prim in layer.get("prims") or ():
            try:
                _paint_prim(p, prim, tr, w, h, fonts, specs, sheets)
            except Exception as e:                           # noqa: BLE001
                print(f"[placefile] draw failed ({type(e).__name__}: {e})",
                      file=_sys.stderr)


def _paint_prim(p, prim, tr, w, h, fonts, specs, sheets):
    x, y = screen_points(prim, tr)
    if not x.size:
        return
    kind = prim["kind"]
    if kind == "icon":
        spec = specs.get(prim.get("file"))
        if spec is None:
            return
        pad = max(spec["w"], spec["h"]) * GR_PX
        if not _onscreen(x, y, w, h, pad):
            return
        tile = icon_tile(sheets.get(prim.get("file")), spec, prim.get("index"))
        if tile is None:
            return
        p.save()
        p.translate(float(x[0]), float(y[0]))
        if prim.get("angle"):
            p.rotate(float(prim["angle"]))           # clockwise on screen
        p.drawImage(QRectF(-spec["hx"] * GR_PX, -spec["hy"] * GR_PX,
                           spec["w"] * GR_PX, spec["h"] * GR_PX), tile)
        p.restore()
        return
    if kind in ("text", "place"):
        s = str(prim.get("text") or "")
        if not s or not _onscreen(x, y, w, h, 200.0):
            return
        f = _font(fonts.get(prim.get("font")) if kind == "text"
                  else {"px": 11, "flags": 1, "face": "DejaVu Sans"})
        path = QPainterPath()
        lines = s.split("\n")
        from PyQt6.QtGui import QFontMetricsF
        fm = QFontMetricsF(f)
        pitch = fm.lineSpacing()
        top = float(y[0]) - pitch * len(lines) / 2.0 + fm.ascent()
        for i, ln in enumerate(lines):
            path.addText(QPointF(float(x[0]) - fm.horizontalAdvance(ln) / 2.0,
                                 top + i * pitch), f, ln)
        casing = QPen(QColor(0, 0, 0, 200), 2.2 * GR_PX)
        casing.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.strokePath(path, casing)
        p.fillPath(path, QBrush(_qc(prim.get("color"))))
        return
    if not _onscreen(x, y, w, h, 20.0):
        return
    if kind == "line":
        pen = QPen(_qc(prim.get("color")),
                   max(0.6, float(prim.get("width") or 1.0) * GR_PX))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(float(a), float(b))
                                  for a, b in zip(x, y)]))
        return
    if kind == "polygon":
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        k = 0
        for n in prim.get("contours") or (len(x),):
            poly = QPolygonF([QPointF(float(x[j]), float(y[j]))
                              for j in range(k, k + n)])
            path.addPolygon(poly)
            path.closeSubpath()
            k += n
        p.fillPath(path, QBrush(_qc(prim.get("color"))))
        return
    if kind == "triangles":
        p.setPen(Qt.PenStyle.NoPen)
        cols = prim.get("colors") or ()
        for t in range(len(x) // 3):
            p.setBrush(QBrush(_qc(cols[t] if t < len(cols)
                                  else prim.get("color"))))
            p.drawPolygon(QPolygonF([QPointF(float(x[j]), float(y[j]))
                                     for j in range(3 * t, 3 * t + 3)]))


def _seg_dist(px, py, x, y):
    best = math.inf
    for i in range(len(x) - 1):
        ax, ay, bx, by = x[i], y[i], x[i + 1], y[i + 1]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx
                                                 + (py - ay) * dy) / L))
        best = min(best, math.hypot(px - (ax + t * dx), py - (ay + t * dy)))
    return best


def hover_at(layers, tr, px, py):
    """The hover text of what is under pane point (px, py), newest-drawn
    first, joined by blank lines -- "" when nothing with hover text is."""
    hits = []
    for layer in layers or ():
        specs = (layer or {}).get("icon_files") or {}
        for prim in (layer or {}).get("prims") or ():
            text = prim.get("hover")
            if not text:
                continue
            x, y = screen_points(prim, tr)
            if not x.size:
                continue
            kind = prim["kind"]
            if kind == "icon":
                spec = specs.get(prim.get("file")) or {}
                r = max(HOVER_PX, 0.5 * max(spec.get("w", 0),
                                            spec.get("h", 0)) * GR_PX)
                d = math.hypot(px - x[0], py - y[0])
                hit = d <= r
            elif kind == "line":
                hit = _seg_dist(px, py, x, y) <= (
                    HOVER_PX / 2 + float(prim.get("width") or 1) * GR_PX)
            elif kind == "polygon":
                path = QPainterPath()
                path.setFillRule(Qt.FillRule.OddEvenFill)
                k = 0
                for n in prim.get("contours") or (len(x),):
                    path.addPolygon(QPolygonF(
                        [QPointF(float(x[j]), float(y[j]))
                         for j in range(k, k + n)]))
                    path.closeSubpath()
                    k += n
                hit = path.contains(QPointF(px, py))
            else:
                hit = math.hypot(px - x[0], py - y[0]) <= HOVER_PX
            if hit:
                hits.append(text)
    seen, out = set(), []
    for t in reversed(hits):
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= 4:
            break
    return "\n\n".join(out)
