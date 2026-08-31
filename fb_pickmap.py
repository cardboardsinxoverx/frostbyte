"""fb_pickmap.py — the clickable maps that aim the launcher's rows, in Qt.

WHAT THESE ARE. Three panels sit at the top of the regional launcher
(Mesoanalysis › Products), State Maps and Specialty Plots: hover a shape for
a one-line readout of what it carries, click it to aim the product rows below
and flash the row you just pointed at. They
are navigation aids. Launch state lives in the Qt rows either way, so a picker
that fails to build costs a shortcut, never a product.

WHY THEY MOVED. They were canvas pages in QWebEngineView panes talking back
over QWebChannel -- about 1,300 lines of JavaScript, a bridge object per panel,
a loadFinished gate before the launcher could push anything in, and a second
copy of the theme. All of it to draw static outlines and hit-test a click.
QPainter draws polygons and QPolygonF hit-tests them; nothing here needs a
browser. What the port bought: no bridge, no page-ready race (a widget is ready
when it is constructed), one theme, and the launcher's aim is now a method call
that cannot silently land on a page whose script has not run.

WHAT IS DELIBERATELY UNCHANGED. The geometry, the palette, the 550 ms click
flash, the standing amber "armed" ring, wheel-zoom anchored at the cursor,
4-px-before-a-drag, and the readout wording. This is the same instrument in a
different frame -- see fb_pickmap_geo.py for the outlines themselves.

THE PIECES.

    PickMap       the map canvas: projection, zoom/pan, hover, flash, armed
    PickMapPanel  a map with its readout strip, and optionally a chip row
    Box/Disc/Badge/Poly/Dot   what can be drawn and picked

A Feature is what the caller gets back from `picked` -- the same object it
handed in, `payload` and all -- so the launcher reads its own catalog entry
rather than re-deriving one from a key string.
"""
import math

from PyQt6.QtCore import Qt, QElapsedTimer, QPointF, QRectF, QTimer, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPolygonF)
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

import fb_pickmap_geo as geo

# --- palette (the night console; same values the canvas pages used) ---------
GROUND_TOP = "#0a1826"
GROUND_MID = "#08131f"
COAST_INK = "#3a556e"
CYAN = (0, 191, 255)
AMBER = (255, 176, 32)
DIM = (157, 179, 201)
FAINT = (99, 121, 143)
LABEL_HOT = "#aee6ff"
LABEL_AMBER_HOT = "#ffd894"

FLASH_MS = 550          # how long a click stays lit
DISC_R = 15
DOT_R = 5
DRAG_PX = 4             # movement before a click becomes a pan
MAX_ZOOM = 8
ASPECT = 0.42           # map height as a fraction of its width


def _c(rgb, a=1.0):
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(round(a * 255)))))


def _esc(text):
    """Catalog copy is plain text, and some of it carries an ampersand
    ("Space & Astro", "Kuchera & 10:1"). The strip is a rich-text QLabel, so
    it goes through here rather than being trusted as markup."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _line(color, name, tip):
    """One readout line: a colored name, then what it does."""
    return ('<span style="color:%s;font-weight:bold">&#9656; %s</span>&nbsp; %s'
            % (color, _esc(name), _esc(tip)))


def _mono(size, bold=True):
    f = QFont("DejaVu Sans Mono")
    f.setStyleHint(QFont.StyleHint.Monospace)
    f.setPixelSize(size)
    f.setBold(bold)
    return f


# --------------------------------------------------------------------------
# features
# --------------------------------------------------------------------------
class Feature:
    """Something drawable and pickable. `key` identifies it for hover/flash/
    armed bookkeeping; `payload` is the caller's own and is never inspected."""

    kind = "feature"
    amber = False          # readout tints amber for the polar/aurora kinds

    def __init__(self, key, label, tip="", payload=None):
        self.key = key
        self.label = label
        self.tip = tip
        self.payload = payload


class Box(Feature):
    """A lon/lat rectangle. Overlaps resolve smallest-area-wins, so a tight box
    nested inside a broad one is still reachable."""

    kind = "box"

    def __init__(self, key, label, lon0, lon1, lat0, lat1, tip="",
                 payload=None, glyph=None):
        super().__init__(key, label, tip, payload)
        self.lon0, self.lon1 = lon0, lon1
        self.lat0, self.lat1 = lat0, lat1
        self.glyph = glyph          # "tc" draws a cyclone mark in the middle

    def area(self):
        return (self.lon1 - self.lon0) * (self.lat1 - self.lat0)


class Disc(Feature):
    """A polar overview badge, pinned near the right edge at its latitude. It
    is a round product (a whole-hemisphere disc), not a rectangle on the map,
    so it is drawn as an instrument badge rather than a box."""

    kind = "disc"
    amber = True

    def __init__(self, key, label, lat, tip="", payload=None, spokes=True):
        super().__init__(key, label, tip, payload)
        self.lat = lat
        self.spokes = spokes        # meridian ticks (region) vs a ring (aurora)


class Badge(Feature):
    """A console chip in pixel space, top-left, for a value with no geography
    to point at -- "GLOBAL", "N. HEMI", "CONUS"."""

    kind = "badge"

    def __init__(self, key, label, tip="", payload=None):
        super().__init__(key, label, tip, payload)
        self.index = 0              # set when the map lays the stack out


class Poly(Feature):
    """A filled outline from real boundary geometry -- the states. `active`
    decides bright-vs-dim, and the launcher owns that flag: the map must not
    keep its own opinion about which states it will really act on."""

    kind = "poly"

    def __init__(self, key, label, rings, tip="", payload=None, active=True):
        super().__init__(key, label, tip, payload)
        self.rings = rings
        self.active = active


class Dot(Feature):
    """A point site -- the 7-day poster cities, and the live cyclones on the
    Specialty hub.

    `color` is an (r, g, b) triple for a dot that carries a MEANING in its
    colour: a storm dot wears its Saffir-Simpson fill so the hub says how
    strong at a glance, the way the globe does. Everything else leaves it
    None and keeps the amber every other pickable point has always used.
    """

    kind = "dot"
    amber = True

    def __init__(self, key, label, lon, lat, tip="", payload=None,
                 color=None):
        super().__init__(key, label, tip, payload)
        self.lon, self.lat = lon, lat
        self.color = color


# --------------------------------------------------------------------------
# the map
# --------------------------------------------------------------------------
class PickMap(QWidget):
    """Equirectangular map of `extent` [lon0, lon1, lat0, lat1].

    Signals: `picked(Feature)`, `pointPicked(lat, lon)` for a click on bare map
    when point mode is on, and `readout(str)` carrying the rich-text line the
    panel shows under the map.
    """

    picked = pyqtSignal(object)
    pointPicked = pyqtSignal(float, float)
    readout = pyqtSignal(str)

    def __init__(self, extent, parent=None, grat=None, coast=True,
                 zoomable=True, idle_text=""):
        super().__init__(parent)
        self._full = list(extent)
        self._view = list(extent)
        self._grat = grat                 # None = adaptive to the zoom
        self._coast = coast
        self._zoomable = zoomable
        self._idle = idle_text
        self._features = []
        self._hover = None
        self._flash = None
        self._armed = None
        self._point_tip = None
        self._panning = False
        self._dragged = False
        self._pan_at = QPointF()
        self._clock = QElapsedTimer()
        self._flash_timer = QTimer(self)
        self._flash_timer.setInterval(33)
        self._flash_timer.timeout.connect(self._tick_flash)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(120)

    # --- what is on it ----------------------------------------------------
    def set_features(self, features):
        """Replace the pickable set. Draw order is the order given, so callers
        put the quiet things first (dim states before bright ones); hovered,
        flashed and armed are always drawn last regardless."""
        self._features = list(features)
        for i, f in enumerate(b for b in self._features if b.kind == "badge"):
            f.index = i
        self._hover = self._flash = None
        self.update()

    def set_extent(self, extent, grat=None):
        """Point the map somewhere else (the specialty hub does this per
        sub-tab). Resets any zoom, which would mean nothing in a new frame."""
        self._full = list(extent)
        self._view = list(extent)
        if grat is not None:
            self._grat = grat
        self.update()

    def set_armed(self, key):
        """Mark what the launcher is aimed at, or None to clear it."""
        if key != self._armed:
            self._armed = key or None
            self.update()

    def armed(self):
        return self._armed

    def set_point_mode(self, tip):
        """Clicking bare map emits pointPicked; `tip` is the readout for it.
        None turns it off."""
        self._point_tip = tip

    def set_idle_text(self, text):
        self._idle = text
        if self._hover is None:
            self.readout.emit(self._idle_html())

    # --- projection -------------------------------------------------------
    def _map_rect(self):
        """The map's own rectangle inside the widget: full width, ASPECT tall,
        centered when the widget is shorter than that (the panels are short
        wide strips, so the height usually wins)."""
        w = self.width()
        h = int(round(w * ASPECT))
        if h > self.height():
            h = self.height()
            w = int(round(h / ASPECT))
        return QRectF((self.width() - w) / 2.0, (self.height() - h) / 2.0, w, h)

    def _lon2x(self, lon, r):
        return r.x() + (lon - self._view[0]) / (self._view[1] - self._view[0]) * r.width()

    def _lat2y(self, lat, r):
        return r.y() + (self._view[3] - lat) / (self._view[3] - self._view[2]) * r.height()

    def _x2lon(self, px, r):
        return self._view[0] + (px - r.x()) / r.width() * (self._view[1] - self._view[0])

    def _y2lat(self, py, r):
        return self._view[3] - (py - r.y()) / r.height() * (self._view[3] - self._view[2])

    def _zoom(self):
        return (self._full[1] - self._full[0]) / (self._view[1] - self._view[0])

    def _grat_step(self):
        if self._grat:
            return self._grat
        span = self._view[1] - self._view[0]
        if span > 180:
            return 30
        if span > 80:
            return 15
        if span > 30:
            return 5
        return 2

    def _clamp_view(self):
        sx = self._view[1] - self._view[0]
        sy = self._view[3] - self._view[2]
        if self._view[0] < self._full[0]:
            self._view[0] = self._full[0]; self._view[1] = self._full[0] + sx
        if self._view[1] > self._full[1]:
            self._view[1] = self._full[1]; self._view[0] = self._full[1] - sx
        if self._view[2] < self._full[2]:
            self._view[2] = self._full[2]; self._view[3] = self._full[2] + sy
        if self._view[3] > self._full[3]:
            self._view[3] = self._full[3]; self._view[2] = self._full[3] - sy

    def _disc_xy(self, d, r):
        return QPointF(r.right() - 46, self._lat2y(d.lat, r))

    def _disc_visible(self, d, r):
        y = self._lat2y(d.lat, r)
        return r.top() - DISC_R < y < r.bottom() + DISC_R

    def _badge_rect(self, i, r):
        return QRectF(r.x() + 10, r.y() + 10 + i * 26, 74, 20)

    # --- picking ----------------------------------------------------------
    def pick_at(self, pos):
        """Feature under a widget-space point, or None. Order matters: the
        pixel-space badges sit on top of everything, then the discs (which
        overlap the polar bands), then points, outlines, and boxes last."""
        r = self._map_rect()
        if not r.contains(pos):
            return None
        for f in self._features:
            if f.kind == "badge" and self._badge_rect(f.index, r).contains(pos):
                return f
        for f in self._features:
            if f.kind == "disc" and self._disc_visible(f, r):
                d = self._disc_xy(f, r) - pos
                if d.x() * d.x() + d.y() * d.y() <= (DISC_R + 4) ** 2:
                    return f
        for f in self._features:
            if f.kind == "dot":
                d = QPointF(self._lon2x(f.lon, r), self._lat2y(f.lat, r)) - pos
                if d.x() * d.x() + d.y() * d.y() <= (DOT_R + 4) ** 2:
                    return f
        lon, lat = self._x2lon(pos.x(), r), self._y2lat(pos.y(), r)
        for f in self._features:
            if f.kind == "poly":
                for lons, lats in f.rings:
                    if _in_ring(lons, lats, lon, lat):
                        return f
        best, best_area = None, float("inf")
        for f in self._features:
            if f.kind == "box" and f.lon0 <= lon <= f.lon1 and f.lat0 <= lat <= f.lat1:
                if f.area() < best_area:
                    best, best_area = f, f.area()
        return best

    # --- events -----------------------------------------------------------
    def mouseMoveEvent(self, e):
        r = self._map_rect()
        if self._panning and self._zoomable and self._zoom() > 1.01:
            d = e.position() - self._pan_at
            if self._dragged or (d.x() * d.x() + d.y() * d.y()) > DRAG_PX ** 2:
                self._dragged = True
                sx = (self._view[1] - self._view[0]) / r.width()
                sy = (self._view[3] - self._view[2]) / r.height()
                self._view[0] -= d.x() * sx; self._view[1] -= d.x() * sx
                self._view[2] += d.y() * sy; self._view[3] += d.y() * sy
                self._clamp_view()
                self._pan_at = e.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
                return
        f = self.pick_at(e.position())
        key = f.key if f else None
        if key != self._hover:
            self._hover = key
            self.setCursor(Qt.CursorShape.PointingHandCursor if f
                           else Qt.CursorShape.CrossCursor)
            self.readout.emit(self._hover_html(f) if f else self._idle_html())
            self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._panning = True
        self._dragged = False
        self._pan_at = e.position()

    def mouseReleaseEvent(self, e):
        self._panning = False
        self.setCursor(Qt.CursorShape.PointingHandCursor if self._hover
                       else Qt.CursorShape.CrossCursor)
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self._dragged:                     # a pan is not a pick
            self._dragged = False
            return
        f = self.pick_at(e.position())
        if f is not None:
            self._flash = f.key
            self._clock.restart()
            self._flash_timer.start()
            self.update()
            self.picked.emit(f)
            return
        if self._point_tip is not None:
            r = self._map_rect()
            if not r.contains(e.position()):
                return
            lat = round(self._y2lat(e.position().y(), r), 2)
            lon = round(self._x2lon(e.position().x(), r), 2)
            self.readout.emit(
                _line("#00bfff", "%s / %s" % (lat, lon), self._point_tip))
            self.pointPicked.emit(lat, lon)

    def mouseDoubleClickEvent(self, e):
        if not self._zoomable:
            return
        self._view = list(self._full)
        self.readout.emit(self._idle_html())
        self.update()

    def wheelEvent(self, e):
        if not self._zoomable:
            e.ignore()
            return
        r = self._map_rect()
        step = e.angleDelta().y()
        if not step:
            return
        f = 1.25 if step > 0 else 0.8
        z = self._zoom() * f
        if z < 1:                       # never wider than the full frame
            f /= z
        if z > MAX_ZOOM:                # cap how deep the wheel goes
            f *= MAX_ZOOM / z
        if abs(f - 1) < 1e-3:
            return
        lon = self._x2lon(e.position().x(), r)
        lat = self._y2lat(e.position().y(), r)
        self._view[0] = lon - (lon - self._view[0]) / f
        self._view[1] = lon + (self._view[1] - lon) / f
        self._view[2] = lat - (lat - self._view[2]) / f
        self._view[3] = lat + (self._view[3] - lat) / f
        self._clamp_view()
        self.readout.emit(self._idle_html())
        self.update()
        e.accept()

    def leaveEvent(self, e):
        self._panning = False
        if self._hover is not None:
            self._hover = None
            self.readout.emit(self._idle_html())
            self.update()

    def _tick_flash(self):
        if self._clock.elapsed() >= FLASH_MS:
            self._flash_timer.stop()
            self._flash = None
        self.update()

    def _flash_glow(self):
        if not self._flash:
            return 0.0
        return max(0.0, 1.0 - self._clock.elapsed() / float(FLASH_MS))

    # --- readout ----------------------------------------------------------
    def _idle_html(self):
        z = self._zoom()
        if not self._zoomable or z <= 1.01:
            return _esc(self._idle)
        zt = "%d" % round(z) if z >= 3 else "%.1f" % z
        return ('<span style="color:#00bfff;font-weight:bold">zoom &#215;%s</span>'
                ' &#8212; scroll to zoom, drag to pan, double-click to reset' % zt)

    def _hover_html(self, f):
        color = "#ffb020" if f.amber else "#00bfff"
        if f.kind == "poly" and not f.active:
            color = "#63798f"
        return _line(color, f.label, f.tip)

    # --- painting ---------------------------------------------------------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = self._map_rect()
        p.fillRect(self.rect(), QColor(GROUND_MID))
        g = QLinearGradient(r.x(), r.y(), r.x(), r.bottom())
        g.setColorAt(0.0, QColor(GROUND_TOP))
        g.setColorAt(0.5, QColor(GROUND_MID))
        g.setColorAt(1.0, QColor(GROUND_TOP))
        p.fillRect(r, QBrush(g))
        p.save()
        p.setClipRect(r)
        self._paint_graticule(p, r)
        if self._coast:
            self._paint_coast(p, r)
        glow = self._flash_glow()
        hot_keys = {self._hover, self._flash}
        for f in self._features:
            if f.key not in hot_keys:
                self._paint_feature(p, r, f, False, 0.0)
        for f in self._features:
            if f.key == self._hover:
                self._paint_feature(p, r, f, True, 0.6)
            elif f.key == self._flash and glow > 0:
                self._paint_feature(p, r, f, True, glow)
        if self._armed:
            self._paint_armed(p, r)
        p.restore()

    def _paint_graticule(self, p, r):
        p.setPen(QPen(_c(CYAN, 0.07), 1))
        step = self._grat_step()
        lon = math.ceil(self._view[0] / step) * step
        while lon <= self._view[1]:
            x = self._lon2x(lon, r)
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            lon += step
        lat = math.ceil(self._view[2] / step) * step
        while lat <= self._view[3]:
            y = self._lat2y(lat, r)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            lat += step
        if self._view[2] < 0 < self._view[3]:
            p.setPen(QPen(_c(CYAN, 0.13), 1))
            y = self._lat2y(0, r)
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))

    def _paint_coast(self, p, r):
        # The scale follows the VIEW, sat.py's rule: the coarse world set
        # when the whole planet is on screen, the 10m set once the box is
        # small enough to show islands the coarse one simply does not have.
        # geo.coast_for_view culls to the view as well -- cartopy clips for
        # the charts, nothing clips for a QPainter, and the whole 10m world
        # rebuilt per repaint is 348 ms of Python, which is a map that lags
        # under the cursor.
        p.setPen(QPen(QColor(COAST_INK), 1))
        path = QPainterPath()
        coast, _n = geo.coast_for_view(self._view)
        for lons, lats in coast:
            path.moveTo(self._lon2x(lons[0], r), self._lat2y(lats[0], r))
            for j in range(1, len(lons)):
                pt = QPointF(self._lon2x(lons[j], r), self._lat2y(lats[j], r))
                # dateline guard: break the stroke on a >180 deg jump rather
                # than drawing a line back across the whole map
                if abs(lons[j] - lons[j - 1]) > 180:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
        p.strokePath(path, p.pen())

    def _glow(self, p, path, rgb, amount, width):
        """QPainter has no shadow blur, so a glow is the same outline stroked
        a few times, wider and fainter each pass."""
        if amount <= 0:
            return
        for i, (w, a) in enumerate(((width + 6, 0.10), (width + 3, 0.16),
                                    (width + 1, 0.22))):
            p.setPen(QPen(_c(rgb, a * amount), w))
            p.drawPath(path)

    def _paint_feature(self, p, r, f, hot, glow):
        if f.kind == "box":
            self._paint_box(p, r, f, hot, glow)
        elif f.kind == "disc":
            if self._disc_visible(f, r):
                self._paint_disc(p, r, f, hot, glow)
        elif f.kind == "badge":
            self._paint_badge(p, r, f, hot, glow)
        elif f.kind == "poly":
            self._paint_poly(p, r, f, hot, glow)
        elif f.kind == "dot":
            self._paint_dot(p, r, f, hot, glow)

    def _paint_box(self, p, r, f, hot, glow):
        x0, x1 = self._lon2x(f.lon0, r), self._lon2x(f.lon1, r)
        y0, y1 = self._lat2y(f.lat1, r), self._lat2y(f.lat0, r)
        rect = QRectF(x0, y0, x1 - x0, y1 - y0)
        path = QPainterPath()
        path.addRect(rect)
        self._glow(p, path, CYAN, glow, 1.6 if hot else 1.0)
        p.fillPath(path, _c(CYAN, 0.16 if hot else 0.05))
        p.setPen(QPen(_c(CYAN, 0.95 if hot else 0.42), 1.6 if hot else 1.0))
        p.drawPath(path)
        p.setFont(_mono(11))
        p.setPen(QColor(LABEL_HOT) if hot else _c(DIM, 0.75))
        p.drawText(QPointF(x0 + 5, y0 + 13), f.label)
        if f.glyph == "tc":
            self._paint_cyclone(p, rect.center(), hot)

    def _paint_cyclone(self, p, c, hot):
        """The little spiral that marks a tropical basin box."""
        p.setPen(QPen(_c(CYAN, 0.8 if hot else 0.3), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, 5, 5)
        for sign in (1, -1):
            path = QPainterPath()
            rect = QRectF(c.x() + sign * 4 - 7, c.y() + sign * 6 - 7, 14, 14)
            path.arcMoveTo(rect, 34 if sign < 0 else 214)
            path.arcTo(rect, 34 if sign < 0 else 214, 92)
            p.drawPath(path)

    def _paint_disc(self, p, r, f, hot, glow):
        c = self._disc_xy(f, r)
        path = QPainterPath()
        path.addEllipse(c, DISC_R, DISC_R)
        self._glow(p, path, AMBER, glow, 1.6 if hot else 1.0)
        p.fillPath(path, _c(AMBER, 0.25 if hot else 0.08))
        p.setPen(QPen(_c(AMBER, 0.95 if hot else 0.5), 1.6 if hot else 1.0))
        p.drawPath(path)
        p.setPen(QPen(_c(AMBER, (0.95 if hot else 0.5) * 0.55), 1))
        if f.spokes:
            for k in range(4):
                a = k * math.pi / 2
                p.drawLine(c, QPointF(c.x() + math.cos(a) * (DISC_R - 4),
                                      c.y() + math.sin(a) * (DISC_R - 4)))
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(c.x(), c.y() + 2), DISC_R - 6, DISC_R - 6)
        p.setFont(_mono(10))
        p.setPen(QColor(LABEL_AMBER_HOT) if hot else _c(AMBER, 0.65))
        w = p.fontMetrics().horizontalAdvance(f.label)
        p.drawText(QPointF(c.x() - w - DISC_R - 6, c.y() + 3.5), f.label)

    def _paint_badge(self, p, r, f, hot, glow):
        rc = self._badge_rect(f.index, r)
        path = QPainterPath()
        path.addRoundedRect(rc, 4, 4)
        self._glow(p, path, CYAN, glow, 1.5 if hot else 1.0)
        p.fillPath(path, _c(CYAN, 0.2 if hot else 0.07))
        p.setPen(QPen(_c(CYAN, 0.95 if hot else 0.45), 1.5 if hot else 1.0))
        p.drawPath(path)
        p.setFont(_mono(10))
        p.setPen(QColor(LABEL_HOT) if hot else _c(DIM, 0.85))
        p.drawText(rc, int(Qt.AlignmentFlag.AlignCenter), f.label)

    def _poly_path(self, r, f):
        path = QPainterPath()
        for lons, lats in f.rings:
            poly = QPolygonF([QPointF(self._lon2x(lo, r), self._lat2y(la, r))
                              for lo, la in zip(lons, lats)])
            path.addPolygon(poly)
            path.closeSubpath()
        return path

    def _paint_poly(self, p, r, f, hot, glow):
        path = self._poly_path(r, f)
        if f.active:
            self._glow(p, path, CYAN, glow, 1.6 if hot else 1.1)
            p.fillPath(path, _c(CYAN, 0.24 if hot else 0.09))
            p.setPen(QPen(_c(CYAN, 0.95 if hot else 0.6), 1.6 if hot else 1.1))
        else:
            self._glow(p, path, DIM, glow, 1.2 if hot else 0.7)
            p.fillPath(path, _c(DIM, 0.13 if hot else 0.02))
            p.setPen(QPen(_c(DIM, 0.8) if hot else _c(FAINT, 0.5),
                          1.2 if hot else 0.7))
        p.drawPath(path)

    def _paint_dot(self, p, r, f, hot, glow):
        c = QPointF(self._lon2x(f.lon, r), self._lat2y(f.lat, r))
        rad = DOT_R + 1 if hot else DOT_R - 1
        tint = getattr(f, "color", None) or AMBER
        path = QPainterPath()
        path.addEllipse(c, rad, rad)
        self._glow(p, path, tint, glow, 1.0)
        p.fillPath(path, _c(tint, 0.95 if hot else 0.75))
        # A coloured dot is carrying a reading, so it gets a casing to keep
        # a dark fill (Cat 5 is black) legible on the night plate.
        if getattr(f, "color", None):
            p.setPen(QPen(_c((10, 14, 20), 0.9), 1.1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, rad, rad)
        if hot:
            p.setPen(QPen(_c(AMBER, 0.95), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(c, DOT_R + 5, DOT_R + 5)
            p.setFont(_mono(10))
            p.setPen(QColor(LABEL_AMBER_HOT))
            p.drawText(QPointF(c.x() + 9, c.y() - 6), f.label)

    def _paint_armed(self, p, r):
        """A standing amber outline on whatever the launcher is aimed at.
        Amber because cyan already means hovered here (and, on the state map,
        active) -- a third meaning on one hue is not a distinction anyone can
        read at a glance."""
        f = next((x for x in self._features if x.key == self._armed), None)
        if f is None:
            return
        pen = QPen(_c(AMBER, 0.95), 2.0)
        pen.setDashPattern([5, 3])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if f.kind == "box":
            x0, x1 = self._lon2x(f.lon0, r), self._lon2x(f.lon1, r)
            y0, y1 = self._lat2y(f.lat1, r), self._lat2y(f.lat0, r)
            p.drawRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        elif f.kind == "disc" and self._disc_visible(f, r):
            p.drawEllipse(self._disc_xy(f, r), DISC_R + 3, DISC_R + 3)
        elif f.kind == "badge":
            p.drawRect(self._badge_rect(f.index, r).adjusted(-2, -2, 2, 2))
        elif f.kind == "poly":
            p.drawPath(self._poly_path(r, f))
        elif f.kind == "dot":
            c = QPointF(self._lon2x(f.lon, r), self._lat2y(f.lat, r))
            p.drawEllipse(c, DOT_R + 5, DOT_R + 5)


def _in_ring(lons, lats, lon, lat):
    """Ray-cast point-in-polygon, in lon/lat rather than pixels so a zoom
    cannot change what a click hits."""
    inside = False
    j = len(lons) - 1
    for i in range(len(lons)):
        if (lats[i] > lat) != (lats[j] > lat) and \
                lon < (lons[j] - lons[i]) * (lat - lats[i]) / (lats[j] - lats[i]) + lons[i]:
            inside = not inside
        j = i
    return inside


# --------------------------------------------------------------------------
# the panel
# --------------------------------------------------------------------------
class PickMapPanel(QWidget):
    """A PickMap with the readout strip under it, and an optional chip row
    above -- the shape all three picker panels share."""

    chipClicked = pyqtSignal(str)

    def __init__(self, extent, parent=None, chips=None, **kw):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._chips = {}
        self._chip_tips = {}
        if chips:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 4)
            row.setSpacing(6)
            row.addStretch(1)
            for name in chips:
                # "&" in a button label is a Qt mnemonic: "Space & Astro"
                # renders as "Space _Astro" unless it is doubled.
                b = QPushButton(name.upper().replace("&", "&&"))
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setProperty("chip", True)
                b.setStyleSheet(_CHIP_CSS)
                b.clicked.connect(lambda _=False, n=name: self.chipClicked.emit(n))
                b.installEventFilter(self)
                self._chips[name] = b
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)

        self.map = PickMap(extent, self, **kw)
        lay.addWidget(self.map, 1)

        self.strip = QLabel("")
        self.strip.setTextFormat(Qt.TextFormat.RichText)
        self.strip.setStyleSheet(
            "color:#9db3c9; font-family:'DejaVu Sans Mono',Consolas,monospace;"
            "font-size:12px; padding:4px 12px 6px 12px;"
            "border-top:1px solid rgba(0,191,255,64);")
        self.strip.setWordWrap(False)
        lay.addWidget(self.strip)
        self.map.readout.connect(self.strip.setText)
        self.strip.setText(self.map._idle_html())

    def set_chip_tips(self, tips):
        self._chip_tips = dict(tips or {})

    def set_active_chip(self, name):
        for n, b in self._chips.items():
            b.setProperty("active", n == name)
            b.setStyleSheet(_CHIP_CSS_ACTIVE if n == name else _CHIP_CSS)

    def eventFilter(self, obj, e):
        """Chips explain themselves in the same strip the map uses, so the one
        line under the panel always describes whatever the pointer is over."""
        if e.type() == e.Type.Enter:
            for name, b in self._chips.items():
                if b is obj:
                    self.strip.setText(
                        _line("#00bfff", name, self._chip_tips.get(name, "")))
                    break
        elif e.type() == e.Type.Leave and obj in self._chips.values():
            self.strip.setText(self.map._idle_html())
        return False


_CHIP_CSS = """
QPushButton{font-family:'DejaVu Sans Mono',Consolas,monospace; font-size:11px;
  font-weight:bold; letter-spacing:1px; color:#9db3c9;
  background:rgba(0,191,255,13); border:1px solid rgba(0,191,255,90);
  border-radius:4px; padding:4px 9px;}
QPushButton:hover{color:#aee6ff; background:rgba(0,191,255,40);
  border-color:rgba(0,191,255,240);}
"""
_CHIP_CSS_ACTIVE = """
QPushButton{font-family:'DejaVu Sans Mono',Consolas,monospace; font-size:11px;
  font-weight:bold; letter-spacing:1px; color:#04141f;
  background:#00bfff; border:1px solid #00bfff; border-radius:4px;
  padding:4px 9px;}
"""
