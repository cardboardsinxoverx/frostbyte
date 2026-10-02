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
    Box/Disc/Badge/Poly/Dot/Hazard   what can be drawn and picked

Two projections. The default is the flat equirectangular frame every picker
has always drawn. set_projection("globe") turns the same canvas into the
orthographic drag-to-spin earth the Mesoanalysis pane made the house look —
same features, same readout strip, same armed ring, just projected onto the
front hemisphere with scroll-zoom anchored under the cursor. It is still
QPainter all the way down: the globe is a projection function, not a browser.

A Feature is what the caller gets back from `picked` -- the same object it
handed in, `payload` and all -- so the launcher reads its own catalog entry
rather than re-deriving one from a key string.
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

import numpy as np
from PyQt6.QtCore import Qt, QElapsedTimer, QPointF, QRectF, QTimer, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetricsF,
                         QLinearGradient, QPainter, QPainterPath, QPen,
                         QPolygonF, QRadialGradient)
from PyQt6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                             QVBoxLayout, QWidget)

import fb_metar_live
import fb_pickmap_geo as geo

# --- palette (the night console; same values the canvas pages used) ---------
GROUND_TOP = "#0a1826"
GROUND_MID = "#08131f"
COAST_INK = "#3a556e"
# INLAND REFERENCE, IN ITS OWN HAND. Once the wheel is deep enough to be over
# one state, a coastline three states away places nothing -- so the state and
# province borders come in (Evan, 2026-09-09: "add the state borders"). They
# are drawn DASHED and in a cooler, lighter ink than the shore because they
# are a different KIND of line: a coastline is where the world ends and a
# state line is an agreement about it, and a map that draws both in one hand
# is a map where Lake Michigan and the Illinois line read the same. The bake
# is the inland boundary only (fb_pickmap_geo._STATE_FILE), so nothing here
# retraces a shore in the other style.
STATE_INK = "#7d93a8"
STATE_DASH = (5.0, 4.0)         # on, off — in pen widths, so px at width 1
# What the layer costs to earn, in PIXELS PER DEGREE like everything else
# here that has to mean the same thing in a strip and a full pane (see
# STATION_PX_PER_DEG, GLOBE_MAX_PX_PER_DEG). Twenty is the whole country
# across a wide pane -- the framing the surface chart itself is drawn at,
# which is the point of comparison Evan named -- and a few states across a
# short one. Wider than that and it is every province on earth, which is a
# hairnet over the continents and, measured, 90 ms a repaint.
STATE_PX_PER_DEG = 20.0
# ...and the ink budget that goes with it. The gate above says a degree has
# room to be read; this says the frame is not asking for more line than a
# drag can carry. It binds where the gate cannot: at a fixed pixels per
# degree a 4K pane holds twice the ground a laptop does, so the same zoom
# that costs 7 ms there costs 90 here. 16,000 vertices is about 9 ms of
# path building, measured -- the layer stays a layer, not a stall.
STATE_MAX_VERTS = 16000
CYAN = (0, 191, 255)
AMBER = (255, 176, 32)
DIM = (157, 179, 201)
FAINT = (99, 121, 143)
LABEL_HOT = "#aee6ff"
LABEL_AMBER_HOT = "#ffd894"

FLASH_MS = 550          # how long a click stays lit
GLOBE_FLY_MS = 420      # how long the globe takes to glide to a new framing
DISC_R = 15
DOT_R = 5
DRAG_PX = 4             # movement before a click becomes a pan
MAX_ZOOM = 8            # flat frame: deepest the wheel goes, in full views
# HOW CLOSE THE GLOBE LETS YOU STAND. The flat frame's cap is a multiple of
# its own extent; a sphere has no extent to be a multiple of, and eight
# whole-earth widths bottomed the wheel out around 34 deg across a wide pane
# -- which is where the station models start being useful rather than where
# they run out (Evan, 2026-09-09: "allow this to zoom in further like the
# sfc chart"). So the globe's ceiling is written in PIXELS PER DEGREE
# instead: the same unit the models are gated in, and the only one that
# means the same thing in a 330 px strip and a full pane. At 320 px/deg a
# wide pane holds a metro and the ring of fields around it -- about a state
# sector of the drawn surface chart, with room for every one of them to wear
# a model. It doubles as the painter's own safety rail: the disc's radius is
# px/deg * 180/pi, so nothing on the sphere projects past ~18,300 px, well
# inside the raster engine's coordinate limit (where whole paths vanish
# rather than clip).
GLOBE_MAX_PX_PER_DEG = 320.0
ASPECT = 0.42           # map height as a fraction of its width

# --- station models --------------------------------------------------------
# Below this scale a station model is a smear of numbers over a map too small
# to place them on, so the dots stay dots. Measured in PIXELS PER DEGREE
# rather than in a zoom factor, because the same panel is a 330 px strip above
# the tabs and a full column beside a rail, and "how much room a station has"
# is the question either way.
STATION_PX_PER_DEG = 14.0
# The drawn model's footprint, in pixels: what one station reserves so the
# next cannot land on top of it. Wider than tall, the way the plot is.
STATION_FOOT = (84.0, 44.0)
# AWC flight-category palette — weather_maps._FLTCAT_COLORS, so a station
# reads the same category here as on the chart this map launches.
FLTCAT_COLOR = {"VFR": "#00d26a", "MVFR": "#35a7ff",
                "IFR": "#ff4d4d", "LIFR": "#d65cff"}
# The corner colors the meso globe's station models already use.
INK_TEMP = "#ff6b5e"
INK_DEWP = "#5fd08a"
INK_ALTIM = "#e0e0e0"
INK_ID = "#9fb3c8"
INK_VIS = "#d7b8ff"
INK_CEIL = "#8fd6ff"
INK_WX = "#ffd166"


def _c(rgb, a=1.0):
    return QColor(rgb[0], rgb[1], rgb[2], max(0, min(255, int(round(a * 255)))))


def _esc(text):
    """Catalog copy is plain text, and some of it carries an ampersand
    ("Space & Astro", "Kuchera & 10:1"). The strip is a rich-text QLabel, so
    it goes through here rather than being trusted as markup."""
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def _grat_ticks(a, b, step, closed=True):
    """The multiples of `step` inside [a, b] — the graticule's own lines for
    a window that no longer starts on a round number. `closed=False` drops
    the far end, so a full turn of longitude does not draw the antimeridian
    at both -180 and +180."""
    out = []
    t = math.ceil(a / step - 1e-9) * step
    while (t <= b + 1e-9) if closed else (t < b - 1e-9):
        out.append(t)
        t += step
    return out


def _line(color, name, tip):
    """One readout line: a colored name, then what it does."""
    return ('<span style="color:%s;font-weight:bold">&#9656; %s</span>&nbsp; %s'
            % (color, _esc(name), _esc(tip)))


def _ob_summary(ob):
    """One plain-text line of what a station is reporting, for the readout
    strip under the map: the model's own numbers plus the two things a
    four-corner plot has no room for — the gust and the report's age."""
    bits = []
    t, d = ob.get("atmp_f"), ob.get("dewp_f")
    if t is not None and d is not None:
        bits.append("%.0f/%.0f°F" % (t, d))
    elif t is not None:
        bits.append("%.0f°F" % t)
    if ob.get("wspd_kt") is not None:
        if ob["wspd_kt"] < 1:
            bits.append("calm")
        else:
            gust = ob.get("gust_kt")
            bits.append("%s %.0f%s kt" % (
                "%03.0f°" % ob["wdir"] if ob.get("wdir") is not None
                else "variable", ob["wspd_kt"],
                "G%.0f" % gust if gust else ""))
    if ob.get("vis_mi") is not None:
        bits.append(("%.2f" % ob["vis_mi"]).rstrip("0").rstrip(".") + " mi")
    if ob.get("wx"):
        bits.append(str(ob["wx"]))
    if ob.get("ceil_hft") is not None:
        bits.append("ceiling %d ft" % round(ob["ceil_hft"] * 100))
    if ob.get("altim_inhg") is not None:
        bits.append("A%04d" % (round(ob["altim_inhg"] * 100) % 10000))
    if ob.get("fltcat"):
        bits.append(str(ob["fltcat"]))
    age = ob.get("age_h")
    if age is not None:
        bits.append("%d min ago" % max(0, round(age * 60)) if age < 1.5
                    else "%.1f h ago" % age)
    return " · ".join(bits) if bits else "reporting"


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
    # Below this zoom the feature is neither drawn nor pickable. A network
    # of a thousand stations is soup on a whole globe and the instrument it
    # belongs to once you are over a state, so density is revealed by
    # zooming rather than by a switch nobody finds. 0 = always.
    min_zoom = 0.0
    # And the other end of the same idea. A region box is NAVIGATION -- it
    # says "the chart for this quarter of the world" -- and it stops meaning
    # anything once the wheel is over one state: what a click wants there is
    # the place under the cursor, not the quarter it sits in. A box that
    # went on being pickable at depth ate that click, because pick_at
    # resolves features before it will read bare map (see point mode), so a
    # map carrying both could only ever offer one of them. 0 = no ceiling.
    max_zoom = 0.0

    def __init__(self, key, label, tip="", payload=None):
        self.key = key
        self.label = label
        self.tip = tip
        self.payload = payload

    def visible_at(self, zoom):
        if zoom < self.min_zoom:
            return False
        return not self.max_zoom or zoom <= self.max_zoom


class Box(Feature):
    """A lon/lat rectangle. Overlaps resolve smallest-area-wins, so a tight box
    nested inside a broad one is still reachable."""

    kind = "box"

    def __init__(self, key, label, lon0, lon1, lat0, lat1, tip="",
                 payload=None, glyph=None, max_zoom=0.0):
        super().__init__(key, label, tip, payload)
        self.lon0, self.lon1 = lon0, lon1
        self.lat0, self.lat1 = lat0, lat1
        self.glyph = glyph          # "tc" draws a cyclone mark in the middle
        self.max_zoom = float(max_zoom or 0.0)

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
                 color=None, min_zoom=0.0):
        super().__init__(key, label, tip, payload)
        self.lon, self.lat = lon, lat
        self.color = color
        self.min_zoom = float(min_zoom)


class Hazard(Feature):
    """A live hazard polygon — an AIRMET/SIGMET from the AWC feed, drawn the
    way the AWC site's own global chart draws them: translucent fill in the
    hazard's color, solid outline for a SIGMET, dashed for an AIRMET.

    `lonlat` must be antimeridian-UNWRAPPED (fb_airsig_live.unwrap_lonlat):
    successive longitudes within 180° of each other, the first in [-180, 180].
    The map paints a ±360° copy for whatever runs past the frame, so the
    Anchorage FIR is a shape and not a smear. `color` is an (r, g, b) triple —
    the color IS the reading here, exactly like a storm dot's Saffir fill.
    """

    kind = "hazard"

    def __init__(self, key, label, lonlat, color, tip="", payload=None,
                 solid=True):
        super().__init__(key, label, tip, payload)
        self.lonlat = list(lonlat)
        self.color = color
        self.solid = solid

    def area(self):
        """Shoelace |area| in square degrees — overlapping hazards resolve
        smallest-wins, the Box rule, so a tight SIGMET inside a sprawling
        AIRMET stays reachable."""
        a = 0.0
        n = len(self.lonlat)
        for i in range(n):
            x0, y0 = self.lonlat[i]
            x1, y1 = self.lonlat[(i + 1) % n]
            a += x0 * y1 - x1 * y0
        return abs(a) / 2.0

    def contains(self, lon, lat):
        """Point-in-ring against the unwrapped ring; the click is tested at
        its own longitude and both ±360° aliases, so the copy the map painted
        across the antimeridian is as clickable as the original."""
        lons = [p[0] for p in self.lonlat]
        lats = [p[1] for p in self.lonlat]
        return any(_in_ring(lons, lats, lon + s, lat) for s in (0, 360, -360))


# --------------------------------------------------------------------------
# the map
# --------------------------------------------------------------------------
class PickMap(QWidget):
    """Equirectangular map of `extent` [lon0, lon1, lat0, lat1].

    Signals: `picked(Feature)`, `pointPicked(lat, lon)` for a click on bare map
    when point mode is on, `detailRequested(Feature)` for a right-click on one,
    and `readout(str)` carrying the rich-text line the panel shows under the
    map.
    """

    picked = pyqtSignal(object)
    pointPicked = pyqtSignal(float, float)
    detailRequested = pyqtSignal(object)
    readout = pyqtSignal(str)
    # The frame settled somewhere new — a spin, a wheel, a pan, the end of a
    # fly. Carries the visible box (lon0, lon1, lat0, lat1) so a caller that
    # fetches per view has the box in hand. Debounced: a drag is one signal
    # when the hand stops, not sixty on the way.
    viewChanged = pyqtSignal(tuple)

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
        self._dot_idx = None              # the dots as arrays (see _dot_index)
        self._dot_frame_key = None        # ... and projected, per frame
        self._dot_frame_val = ([], {})
        self._legend = []
        self._context = ()
        self._obs = {}                    # feature key -> plotted observation
        self._station_at = {}             # key -> (x, y) for the models drawn
        self._view_timer = QTimer(self)   # the settle debounce for viewChanged
        self._view_timer.setSingleShot(True)
        self._view_timer.setInterval(350)
        self._view_timer.timeout.connect(
            lambda: self.viewChanged.emit(self.visible_box()))
        self._proj = "flat"
        self._label_keys = None           # globe: which boxes may caption
        self._gdefault = (30.0, -90.0)    # (lat, lon) the globe faces
        self._glat, self._glon = self._gdefault
        self._gzoom = 1.0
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
        self._fly = None
        self._fly_clock = QElapsedTimer()
        self._fly_timer = QTimer(self)
        self._fly_timer.setInterval(16)
        self._fly_timer.timeout.connect(self._tick_fly)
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
        self._dot_idx = None
        self._dot_frame_key = None
        for i, f in enumerate(b for b in self._features if b.kind == "badge"):
            f.index = i
        self._hover = self._flash = None
        self.update()

    # --- the dots, as arrays ----------------------------------------------
    def _dot_index(self):
        """(dots, lons, lats, lo, hi): every dot feature in draw order with
        its coordinates and zoom gates as arrays, built once per
        set_features.

        The Aviation map carries nine thousand dots once the METAR fields
        ride on it, and three loops used to walk every one of them per
        repaint -- the pack, the paint and the hover pick -- each paying a
        Python projection call a dot. Measured: 57 ms a repaint and 20 ms a
        pick at state zoom, which is a globe that drags. As arrays the
        whole set is gated, boxed and projected in one numpy pass."""
        idx = self._dot_idx
        if idx is None:
            dots = [f for f in self._features if f.kind == "dot"]
            idx = self._dot_idx = (
                dots,
                np.array([f.lon for f in dots], np.float64),
                np.array([f.lat for f in dots], np.float64),
                np.array([f.min_zoom for f in dots], np.float64),
                np.array([float(f.max_zoom or 0.0) for f in dots],
                         np.float64))
        return idx

    def _dot_frame(self, r):
        """([(f, x, y), ...], {key: (x, y)}) -- the dots this frame can
        show, in draw order: past their zoom gate, on the visible face and
        inside the frame with a quarter of a station model to spare (the
        reserve _pack_dots keeps, so a model half off the frame is still
        noise it can refuse). Projected in one numpy pass and kept until
        the view or the frame moves; the pack, the paint and the pick all
        read this rather than projecting dots of their own."""
        dots, lons, lats, lo, hi = self._dot_index()
        if not dots:
            return [], {}
        key = (self._proj, self._glat, self._glon, self._gzoom,
               tuple(self._view), r.x(), r.y(), r.width(), r.height(),
               id(dots))
        if key == self._dot_frame_key:
            return self._dot_frame_val
        zoom = self._gzoom if self._proj == "globe" else self._zoom()
        ok = (lo <= zoom) & ((hi == 0.0) | (zoom <= hi))
        mx, my = 0.25 * STATION_FOOT[0], 0.25 * STATION_FOOT[1]
        if self._proj == "globe":
            # The view box first, so a tight view over one state projects
            # a few dozen points and not the world's.
            inbox = np.zeros(len(dots), bool)
            for w, e, so, n in self._seam_boxes(self._globe_view_box(r)):
                inbox |= ((lons >= w) & (lons <= e)
                          & (lats >= so) & (lats <= n))
            ok &= inbox
            at = np.nonzero(ok)[0]
            xs, ys, vis = self._project_arr(lons[at], lats[at], r)
        else:
            at = np.nonzero(ok)[0]
            w, e, so, n = (float(v) for v in self._view[:4])
            xs = r.x() + (lons[at] - w) / (e - w) * r.width()
            ys = r.y() + (n - lats[at]) / (n - so) * r.height()
            vis = np.ones(len(at), bool)
        keep = (vis & (xs >= r.left() - mx) & (xs <= r.right() + mx)
                & (ys >= r.top() - my) & (ys <= r.bottom() + my))
        out = [(dots[i], float(x), float(y))
               for i, x, y, k in zip(at.tolist(), xs.tolist(), ys.tolist(),
                                     keep.tolist()) if k]
        self._dot_frame_key = key
        self._dot_frame_val = (out, {f.key: (x, y) for f, x, y in out})
        return self._dot_frame_val

    def set_extent(self, extent, grat=None):
        """Point the map somewhere else (the specialty hub does this per
        sub-tab). Resets any zoom, which would mean nothing in a new frame."""
        self._full = list(extent)
        self._view = list(extent)
        if grat is not None:
            self._grat = grat
        self._view_settled()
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

    def set_legend(self, entries):
        """A key to the meaning-colored features, drawn bottom-left the way
        the AWC global chart keys its hazards: [((r, g, b), label), ...],
        or [] / None for no legend. Paint-only — nothing here is pickable."""
        self._legend = list(entries or [])
        self.update()

    def set_context_lines(self, lines):
        """Furniture polylines under the features — the FIR boundaries on
        the Aviation hub. Same shape as the coast, ((lons, lats), ...); ()
        clears. Fainter than the coastline so airspace reads as chart
        furniture, never as geography. Paint-only, not pickable."""
        self._context = tuple(lines or ())
        self.update()

    def set_station_obs(self, obs):
        """What the dots are REPORTING: {feature key: ob}, or {} to clear.

        The surface chart has plotted station models for years and this map
        had the same airports on it as bare dots, so it could name 1,485
        fields and say nothing about any of them. An ob here puts the chart's
        own model on the dot — sky cover in the flight category's color, a
        wind barb, temperature and dewpoint at the corners, the altimeter,
        the ceiling — and the dot becomes the reading instead of a pin.

        Paint-only, like the legend and the FIR lines: the FEATURES do not
        change, so picking, arming and the hover readout are exactly what
        they were, and a refresh is a repaint rather than 1,485 rebuilt
        features. An ob is the plot-ready dict [fb_metar_live] returns,
        which is the shape weather_maps.fetch_metar_obs hands the charts.
        """
        self._obs = dict(obs or {})
        self.update()

    def station_obs(self):
        return self._obs

    def visible_box(self):
        """(lon0, lon1, lat0, lat1) for what is on screen — the view itself
        on the flat map, the front hemisphere's box on the globe.

        Clamped to the world and never wrapped: a globe facing the dateline
        has a box that would run past ±180, and a caller asking a feed for
        it wants the belt rather than a box the wrong way round."""
        if self._proj != "globe":
            return tuple(self._view)
        span = 360.0 / max(self._gzoom, 1e-6)
        if span >= 180.0:
            return (-180.0, 180.0, -90.0, 90.0)
        w, e = self._glon - span / 2.0, self._glon + span / 2.0
        if w < -180.0 or e > 180.0:        # straddling the seam: the belt
            w, e = -180.0, 180.0
        return (w, e, max(-90.0, self._glat - span / 3.0),
                min(90.0, self._glat + span / 3.0))

    def visible_dots(self, limit=None):
        """The point features a caller should go and get data FOR: spread
        evenly over the frame rather than heaped in the middle, and [] when
        the map has no room to draw station models at all.

        This is how a caller fetches for the view without guessing. The map
        already knows which dots pass their zoom gate, which are on the
        visible face and how many will fit — so it answers "which stations
        am I showing", and the launcher turns that into one request.

        SPREAD FIRST, then the rest. The head of the list is packed at HALF
        a model's footprint, so a `limit` that cannot hold the whole frame
        still covers all of it instead of heaping every id in the middle and
        leaving the edges bare; whatever budget is left goes to the dots
        that packing passed over, nearest the middle first. Under the limit
        the answer is simply every dot on screen, which is what makes it a
        superset of whatever the drawing pass later picks.
        """
        r = self._map_rect()
        if self._px_per_deg(r) < STATION_PX_PER_DEG:
            return []
        cx, cy = r.center().x(), r.center().y()
        packed = self._pack_dots(
            r, (STATION_FOOT[0] / 2.0, STATION_FOOT[1] / 2.0),
            lambda f, x, y: math.hypot(x - cx, y - cy), spill=True)
        if limit is not None:
            packed = packed[:int(limit)]
        return [f for f, _x, _y in packed]

    def _pack_dots(self, r, foot, order, keep=None, spill=False):
        """Greedy screen-space packing of the visible dots: [(f, x, y), ...]
        in the order they were taken, none within `foot` = (w, h) pixels of
        another on both axes.

        The rule the charts' own METAR plots use, and the reason two station
        models can never overlap at any zoom, projection or panel size: the
        reserve is measured in PIXELS, so a tighter view simply fits more of
        them. `order(f, x, y)` is the sort key that decides who gets a
        slot first when two want the same one, and `keep(f)` drops a dot
        before any of that — this runs on every repaint, and 1,485 dots the
        caller has already ruled out are work to skip rather than sort.

        `spill` appends the dots that lost their slot, in the same order,
        after the ones that won: still spread-first, but no longer thinned —
        which is what a caller wants when it is choosing what to FETCH
        rather than what to draw.
        """
        fw, fh = foot
        cand = []
        # Zoom gate, visible face and the frame margin are _dot_frame's.
        for f, x, y in self._dot_frame(r)[0]:
            if keep is not None and not keep(f):
                continue
            cand.append((order(f, x, y), f, x, y))
        cand.sort(key=lambda t: t[0])
        out, rest, kept = [], [], []
        for _k, f, x, y in cand:
            if any(abs(x - kx) < fw and abs(y - ky) < fh for kx, ky in kept):
                rest.append((f, x, y))
                continue
            kept.append((x, y))
            out.append((f, x, y))
        return out + rest if spill else out

    def _view_settled(self):
        """The frame moved; tell anyone fetching per view once it stops."""
        self._view_timer.start()

    def set_idle_text(self, text):
        self._idle = text
        if self._hover is None:
            self.readout.emit(self._idle_html())

    def set_projection(self, proj, center=None):
        """"flat" (the equirectangular frame every picker started with) or
        "globe" — the orthographic drag-to-spin earth. `center` is the
        (lat, lon) the globe faces on entry and on double-click reset.

        Switching modes resets the framing; re-asserting the current mode
        keeps it — the hub re-applies its mode table on every hazard
        refresh, and a refresh must not yank the globe out from under a
        spin. The globe ignores the `zoomable` construction flag: spin and
        zoom are what a globe IS, not an option on it."""
        if center is not None:
            self._gdefault = (float(center[0]), float(center[1]))
        if proj != self._proj:
            self._stop_fly()
            self._proj = proj
            self._glat, self._glon = self._gdefault
            self._gzoom = 1.0
        self._view_settled()
        self.update()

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

    # --- the globe (orthographic) ----------------------------------------
    def _globe_geom(self, r):
        """(cx, cy, R): disc center and radius in pixels. R grows with the
        wheel; the disc centers in the same frame the flat map used."""
        return (r.center().x(), r.center().y(),
                0.49 * min(r.width(), r.height()) * self._gzoom)

    def _globe_zoom_cap(self, r):
        """Deepest zoom this panel allows: where a degree is worth
        GLOBE_MAX_PX_PER_DEG pixels. Read from the frame rather than fixed,
        because the same zoom NUMBER is a different closeness in a 330 px
        strip and a full pane — what the wheel should stop at is how big the
        ground has got, which is the same question in both.

        A frame with no size is a panel that has not been laid out yet, and
        the whole globe is the safe answer for it: the first wheel notch
        after layout gets the real ceiling, where letting it through
        unclamped would leave a sphere too big to paint."""
        base = 0.49 * min(r.width(), r.height()) * math.pi / 180.0
        if base <= 1e-9:
            return 1.0
        return max(1.0, GLOBE_MAX_PX_PER_DEG / base)

    def _project(self, lon, lat, r):
        """(x, y, visible) — orthographic, centered on (_glat, _glon).
        `visible` is the front-hemisphere test; the far side projects to
        real pixels that must never be drawn or hit."""
        cx, cy, R = self._globe_geom(r)
        lam = math.radians(lon - self._glon)
        phi = math.radians(lat)
        phi0 = math.radians(self._glat)
        cosc = (math.sin(phi0) * math.sin(phi)
                + math.cos(phi0) * math.cos(phi) * math.cos(lam))
        x = cx + R * math.cos(phi) * math.sin(lam)
        y = cy - R * (math.cos(phi0) * math.sin(phi)
                      - math.sin(phi0) * math.cos(phi) * math.cos(lam))
        return x, y, cosc >= 0.0

    def _project_arr(self, lons, lats, r):
        """_project over numpy arrays — the polyline layers (coast, FIR,
        graticule) are tens of thousands of points per repaint, and a
        Python-loop projection there is a globe that lags under the drag."""
        cx, cy, R = self._globe_geom(r)
        lam = np.radians(np.asarray(lons, np.float64) - self._glon)
        phi = np.radians(np.asarray(lats, np.float64))
        sphi0 = math.sin(math.radians(self._glat))
        cphi0 = math.cos(math.radians(self._glat))
        cphi, sphi, clam = np.cos(phi), np.sin(phi), np.cos(lam)
        cosc = sphi0 * sphi + cphi0 * cphi * clam
        x = cx + R * cphi * np.sin(lam)
        y = cy - R * (cphi0 * sphi - sphi0 * cphi * clam)
        return x, y, cosc >= 0.0

    def _unproject(self, px, py, r):
        """(lon, lat) under a widget-space pixel, or None off the disc."""
        cx, cy, R = self._globe_geom(r)
        dx = (px - cx) / R
        dy = (cy - py) / R
        rho = math.hypot(dx, dy)
        if rho > 1.0:
            return None
        if rho < 1e-9:
            return self._glon, self._glat
        c = math.asin(min(1.0, rho))
        phi0 = math.radians(self._glat)
        sinc, cosc = math.sin(c), math.cos(c)
        lat = math.asin(max(-1.0, min(1.0, cosc * math.sin(phi0)
                                      + dy * sinc * math.cos(phi0) / rho)))
        lon = self._glon + math.degrees(math.atan2(
            dx * sinc,
            rho * math.cos(phi0) * cosc - dy * math.sin(phi0) * sinc))
        return ((lon + 180.0) % 360.0) - 180.0, math.degrees(lat)

    # --- flying the globe to a framing ------------------------------------
    def fly_to(self, lat, lon, zoom, ms=None):
        """Glide the globe to a framing rather than cutting to it.

        The MOVE is what says where you went. A cut straight to a zoomed
        disc of unfamiliar coastline is a puzzle to be re-solved; the same
        arrival watched is an answer. `ms=0` cuts (what the tests use)."""
        if self._proj != "globe":
            return
        ms = GLOBE_FLY_MS if ms is None else ms
        lat = max(-88.0, min(88.0, float(lat)))
        lon = ((float(lon) + 180.0) % 360.0) - 180.0
        zoom = max(1.0, min(self._globe_zoom_cap(self._map_rect()),
                            float(zoom)))
        if ms <= 0:
            self._stop_fly()
            self._glat, self._glon, self._gzoom = lat, lon, zoom
            self._emit_idle()
            self.update()
            return
        # Spin the SHORT way round: a hop from Fiji to Hawaii crosses the
        # dateline, it does not tour Africa to get there.
        dlon = ((lon - self._glon + 180.0) % 360.0) - 180.0
        self._fly = (self._glat, self._glon, self._gzoom,
                     lat - self._glat, dlon, zoom - self._gzoom, float(ms))
        self._fly_clock.restart()
        self._fly_timer.start()

    def _stop_fly(self):
        """Drop any glide in progress — a hand on the globe outranks it."""
        self._fly = None
        self._fly_timer.stop()

    def _tick_fly(self):
        if self._fly is None:
            self._fly_timer.stop()
            return
        lat0, lon0, z0, dlat, dlon, dz, ms = self._fly
        t = min(1.0, self._fly_clock.elapsed() / ms)
        e = 1.0 - (1.0 - t) ** 3            # ease out: fast away, soft arrival
        self._glat = lat0 + dlat * e
        self._glon = ((lon0 + dlon * e + 180.0) % 360.0) - 180.0
        self._gzoom = z0 + dz * e
        if t >= 1.0:
            self._stop_fly()
            self._emit_idle()
            self._view_settled()
        self.update()

    def _emit_idle(self):
        """Refresh the strip's zoom reading, unless it is busy naming what
        the pointer is over."""
        if self._hover is None:
            self.readout.emit(self._idle_html())

    def _globe_fit(self, lons, lats, r, pad=0.8):
        """(lat, lon, zoom) that frames a geographic ring: centered on it,
        zoomed until it fills `pad` of the shorter frame axis.

        The zoom is solved in unit-sphere coordinates — project the ring
        about its own center with R=1, and the radius that fits it is the
        frame half-extent divided by the widest projected offset. Exact,
        and it costs no trial renders."""
        lat = (min(lats) + max(lats)) / 2.0
        # Circular mean longitude, so a box straddling the antimeridian
        # centers on itself instead of on Africa.
        cx = sum(math.cos(math.radians(v)) for v in lons)
        cy = sum(math.sin(math.radians(v)) for v in lons)
        lon = math.degrees(math.atan2(cy, cx)) if (cx or cy) else lons[0]
        phi0 = math.radians(lat)
        mx = my = 1e-6
        for lo, la in zip(lons, lats):
            lam = math.radians(lo - lon)
            phi = math.radians(la)
            cosc = (math.sin(phi0) * math.sin(phi)
                    + math.cos(phi0) * math.cos(phi) * math.cos(lam))
            if cosc < 0.0:
                # Wider than the hemisphere it would be seen on; nothing to
                # zoom into, so this is a whole-globe view of it.
                return lat, lon, 1.0
            mx = max(mx, abs(math.cos(phi) * math.sin(lam)))
            my = max(my, abs(math.cos(phi0) * math.sin(phi)
                             - math.sin(phi0) * math.cos(phi) * math.cos(lam)))
        radius = min(pad * r.width() / 2.0 / mx,
                     pad * r.height() / 2.0 / my)
        return lat, lon, radius / (0.49 * min(r.width(), r.height()))

    def _frame_on(self, f, r):
        """Fly to what was just picked, when it names a place.

        A box on a globe is a region you go TO -- clicking CONUS and being
        left looking at the whole earth is the click doing half its job.
        Badges are the way back out: they are the values with no geography
        (GLOBAL, N. HEMI), so they restore the opening framing. Everything
        else -- hazards, storms, dropped points -- leaves the view alone,
        because those answer a question about a place you are already
        looking at."""
        if f.kind == "box":
            lons, lats = self._box_ring(f, step=6.0)
            self.fly_to(*self._globe_fit(lons, lats, r))
        elif f.kind == "badge":
            self.fly_to(self._gdefault[0], self._gdefault[1], 1.0)

    def _feature_xy(self, lon, lat, r):
        """Where a geographic point lands on the widget, and whether it is
        on the visible face — True always, on the flat map."""
        if self._proj == "globe":
            return self._project(lon, lat, r)
        return self._lon2x(lon, r), self._lat2y(lat, r), True

    def _cursor_lonlat(self, pos, r):
        """(lon, lat) under the cursor, or None (off the globe's disc)."""
        if self._proj == "globe":
            return self._unproject(pos.x(), pos.y(), r)
        return self._x2lon(pos.x(), r), self._y2lat(pos.y(), r)

    def _zoom(self):
        return (self._full[1] - self._full[0]) / (self._view[1] - self._view[0])

    def _boxes_live(self, zoom):
        """True while some region box would still take a click at `zoom`.

        Only the readout asks: a map with no boxes at all (Meteograms' old
        mode, Space & Astro) has none live at any depth, which is exactly
        the answer that makes the strip say "click drops a point" from the
        first turn of the wheel."""
        return any(f.kind == "box" and f.visible_at(zoom)
                   for f in self._features)

    def _zoom_now(self):
        """How deep the map is, in the one number every `visible_at` gate is
        written against — the globe keeps its own zoom, and a feature table
        must not have to know which projection is up to say when its rows
        appear."""
        return self._gzoom if self._proj == "globe" else self._zoom()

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

    def _globe_grat_step(self, span):
        """Graticule interval for a globe showing `span` degrees, never
        coarser than the mode asked for. The flat frame has always refined
        its mesh as the view tightened; the globe could not, because until
        the wheel went deep there was nothing below 30 deg to refine for."""
        for edge, step in ((180.0, 30.0), (80.0, 15.0), (30.0, 5.0),
                           (8.0, 2.0), (3.0, 1.0), (1.2, 0.5)):
            if span > edge:
                break
        else:
            step = 0.2
        return min(float(self._grat or 30), step)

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
        if self._proj != "globe":
            # The instrument-badge discs live on the flat frame's right
            # edge; a globe has no edge to pin them to.
            for f in self._features:
                if f.kind == "disc" and self._disc_visible(f, r):
                    d = self._disc_xy(f, r) - pos
                    if d.x() * d.x() + d.y() * d.y() <= (DISC_R + 4) ** 2:
                        return f
        zoom = self._gzoom if self._proj == "globe" else self._zoom()
        for f, x, y in self._dot_frame(r)[0]:   # not drawn = not pickable
            d = QPointF(x, y) - pos
            if d.x() * d.x() + d.y() * d.y() <= (DOT_R + 4) ** 2:
                return f
        ll = self._cursor_lonlat(pos, r)
        if ll is None:                       # off the globe's disc
            return None
        lon, lat = ll
        # Hazards sit above the region boxes they overlap: the box is
        # navigation, the hazard is the content the map exists to show.
        # Among themselves they resolve smallest-wins like the boxes do.
        best, best_area = None, float("inf")
        for f in self._features:
            if f.kind == "hazard" and f.area() < best_area \
                    and f.contains(lon, lat):
                best, best_area = f, f.area()
        if best is not None:
            return best
        for f in self._features:
            if f.kind == "poly":
                for lons, lats in f.rings:
                    if _in_ring(lons, lats, lon, lat):
                        return f
        best, best_area = None, float("inf")
        for f in self._features:
            if f.kind == "box" and f.lon0 <= lon <= f.lon1 and f.lat0 <= lat <= f.lat1:
                if not f.visible_at(zoom):
                    continue      # past its ceiling: the click is the place
                if f.area() < best_area:
                    best, best_area = f, f.area()
        return best

    # --- events -----------------------------------------------------------
    def mouseMoveEvent(self, e):
        r = self._map_rect()
        if self._panning and self._proj == "globe":
            d = e.position() - self._pan_at
            if self._dragged or (d.x() * d.x() + d.y() * d.y()) > DRAG_PX ** 2:
                self._dragged = True
                self._stop_fly()          # a hand on the globe outranks it
                _cx, _cy, R = self._globe_geom(r)
                # One disc-width of drag is half a turn of the earth.
                k = 90.0 / max(R, 1.0)
                self._glon = ((self._glon - d.x() * k + 180.0) % 360.0) - 180.0
                self._glat = max(-88.0, min(88.0, self._glat + d.y() * k))
                self._pan_at = e.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._view_settled()
                self.update()
                return
        elif self._panning and self._zoomable and self._zoom() > 1.01:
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
                self._view_settled()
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
            if self._proj == "globe":
                self._frame_on(f, self._map_rect())
            self.update()
            self.picked.emit(f)
            return
        if self._point_tip is not None:
            r = self._map_rect()
            if not r.contains(e.position()):
                return
            ll = self._cursor_lonlat(e.position(), r)
            if ll is None:                   # off the globe's disc
                return
            lon, lat = round(ll[0], 2), round(ll[1], 2)
            self.readout.emit(
                _line("#00bfff", "%s / %s" % (lat, lon), self._point_tip))
            self.pointPicked.emit(lat, lon)

    def contextMenuEvent(self, e):
        """Right-click asks a feature to explain itself.

        The map does not know what "explain" means for any given feature --
        it flashes what was hit and emits, and the launcher decides. Most
        things have nothing more to say than the readout already says; a
        live hazard has the bulletin its agency issued.

        Right-click never aims anything: the standing ring stays where the
        left button put it, so reading a SIGMET cannot quietly re-point the
        rows underneath.
        """
        f = self.pick_at(QPointF(e.pos()))
        if f is None:
            return
        self._flash = f.key
        self._clock.restart()
        self._flash_timer.start()
        self.update()
        self.detailRequested.emit(f)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if self._proj == "globe":
            self._stop_fly()
            self.fly_to(self._gdefault[0], self._gdefault[1], 1.0)
            return
        if not self._zoomable:
            return
        self._view = list(self._full)
        self.readout.emit(self._idle_html())
        self._view_settled()
        self.update()

    def wheelEvent(self, e):
        if self._proj == "globe":
            step = e.angleDelta().y()
            if not step:
                return
            self._stop_fly()
            r = self._map_rect()
            z = self._gzoom * (1.25 if step > 0 else 0.8)
            z = max(1.0, min(self._globe_zoom_cap(r), z))
            if abs(z - self._gzoom) < 1e-6:
                return
            # Anchor under the cursor, the Google-Earth gesture: whatever
            # point the wheel turned over stays under the wheel.
            before = self._unproject(e.position().x(), e.position().y(), r)
            self._gzoom = z
            if before is not None:
                after = self._unproject(e.position().x(), e.position().y(), r)
                if after is not None:
                    dlon = ((before[0] - after[0] + 180.0) % 360.0) - 180.0
                    self._glon = ((self._glon + dlon + 180.0) % 360.0) - 180.0
                    self._glat = max(-88.0, min(
                        88.0, self._glat + before[1] - after[1]))
            self.readout.emit(self._idle_html())
            self._view_settled()
            self.update()
            e.accept()
            return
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
        self._view_settled()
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
        if self._proj == "globe":
            z = self._gzoom
            if z <= 1.01:
                # The gesture belongs to the instrument, not to each mode's
                # catalog line -- a hint repeated in every entry is a hint
                # to keep in step forever, and length here costs layout.
                return (_esc(self._idle) +
                        '<span style="color:#63798f"> &#183; drag to spin'
                        '</span>')
            zt = "%d" % round(z) if z >= 3 else "%.1f" % z
            head = ('<span style="color:#00bfff;font-weight:bold">'
                    'zoom &#215;%s</span> &#8212; ' % zt)
            # WHAT THE CLICK MEANS NOW, where that changed on the way in.
            # A map carrying both region boxes and point mode hands the
            # click to the boxes until they hit their ceiling (see
            # Feature.max_zoom) and to the place under the cursor after --
            # a silent handover is a map that behaves differently at two
            # zooms for no stated reason, so the strip states it.
            if self._point_tip is not None and not self._boxes_live(z):
                return head + ('click drops a point · double-click for the '
                               'whole globe')
            return head + ('drag to spin, scroll to zoom, double-click for '
                           'the whole globe')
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
        elif f.kind == "hazard":
            color = "#%02x%02x%02x" % tuple(f.color)
        line = _line(color, f.label, f.tip)
        ob = self._obs.get(f.key)
        if ob:
            # The plotted model is deliberately terse -- four corners and a
            # barb. The strip is where the rest of the report goes: the gust
            # the barb cannot show, the cloud layer the disc only counts, and
            # how old the whole thing is.
            line += ('<br><span style="color:#9fb3c8">&nbsp;&nbsp;%s</span>'
                     % _esc(_ob_summary(ob)))
        return line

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
        if self._proj == "globe":
            self._label_keys = self._globe_label_keys(r)
            self._paint_globe_base(p, r)
        else:
            self._label_keys = None
            self._paint_graticule(p, r)
            if self._coast:
                # Under the shore, so where a border runs down a river to
                # the sea the coastline is the line that survives.
                self._paint_states(p, r, tuple(self._view))
                self._paint_coast(p, r)
            if self._context:
                self._paint_context(p, r)
        glow = self._flash_glow()
        hot_keys = {self._hover, self._flash}
        # Which dots wear a station model this frame, decided BEFORE anything
        # is drawn: a dot that is about to become a sky-cover disc must not
        # also paint its plain pin underneath it.
        self._station_at = self._plan_station_models(r)
        # The plain dots go down in one fill per tint, where the first of
        # them sits in the draw order: fifteen hundred fields in frame at
        # state zoom were fifteen hundred fillPath calls, 22 ms of the
        # repaint, and nothing about a plain pin needs its own call.
        drawn_dots = False
        for f in self._features:
            if f.key in hot_keys:
                continue
            if f.kind == "dot":
                if not drawn_dots:
                    self._paint_plain_dots(p, r, hot_keys)
                    drawn_dots = True
                continue
            self._paint_feature(p, r, f, False, 0.0)
        if self._station_at:
            self._paint_station_models(p, r)
        for f in self._features:
            if f.key == self._hover:
                self._paint_feature(p, r, f, True, 0.6)
            elif f.key == self._flash and glow > 0:
                self._paint_feature(p, r, f, True, glow)
        if self._armed:
            self._paint_armed(p, r)
        if self._legend:
            self._paint_legend(p, r)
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
        coast, _n = geo.coast_for_view(self._view)
        p.strokePath(self._flat_path(coast, r), QPen(QColor(COAST_INK), 1))

    def _state_pen(self):
        """The borders' own hand: a fine dash, cooler than the shore."""
        pen = QPen(QColor(STATE_INK), 1.0)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern(list(STATE_DASH))
        return pen

    def _paint_states(self, p, r, box):
        """The state and province borders inside `box`, or nothing at all.

        Gated on how much room a degree has rather than on the zoom NUMBER,
        which means the same thing in either projection and at any panel
        size. Culled by the geometry module the way the coastline is: the
        world's inland borders are a quarter of a million vertices, and
        this is a layer that only ever wants the few dozen runs in
        frame."""
        if self._px_per_deg(r) < STATE_PX_PER_DEG:
            return
        lines, verts = self._cull_lines(box, geo.state_lines_for_view)
        if not lines or verts > STATE_MAX_VERTS:
            return
        if self._proj == "globe":
            p.strokePath(self._lines_path(lines, r), self._state_pen())
        else:
            p.strokePath(self._flat_path(lines, r), self._state_pen())

    def _flat_path(self, lines, r):
        """One QPainterPath for a stack of geographic polylines on the flat
        frame, with the dateline guard every layer here needs: a >180 deg
        jump breaks the stroke instead of drawing a line back across the
        whole map."""
        path = QPainterPath()
        for lons, lats in lines:
            path.moveTo(self._lon2x(lons[0], r), self._lat2y(lats[0], r))
            for j in range(1, len(lons)):
                pt = QPointF(self._lon2x(lons[j], r), self._lat2y(lats[j], r))
                if abs(lons[j] - lons[j - 1]) > 180:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
        return path

    def _paint_context(self, p, r):
        """The furniture polylines, coast-style but fainter. The FIR bake
        keeps a dateline-crossing boundary continuous by running past 180,
        so lines poking out of the frame are drawn again shifted ±360°
        (clipped where they land off-map); the >180-jump stroke break stays
        as a guard for lines that split instead."""
        p.setPen(QPen(_c(FAINT, 0.4), 1))
        path = QPainterPath()
        for lons, lats in self._context:
            shifts = [0]
            if max(lons) > self._view[1]:
                shifts.append(-360)
            if min(lons) < self._view[0]:
                shifts.append(360)
            for s in shifts:
                path.moveTo(self._lon2x(lons[0] + s, r),
                            self._lat2y(lats[0], r))
                for j in range(1, len(lons)):
                    pt = QPointF(self._lon2x(lons[j] + s, r),
                                 self._lat2y(lats[j], r))
                    if abs(lons[j] - lons[j - 1]) > 180:
                        path.moveTo(pt)
                    else:
                        path.lineTo(pt)
        p.strokePath(path, p.pen())

    def _arr_path(self, path, xs, ys, vis):
        """Append projected polyline runs to `path`, lifting the pen over
        back-hemisphere gaps."""
        down = False
        for x, y, v in zip(xs.tolist(), ys.tolist(), vis.tolist()):
            if not v:
                down = False
                continue
            if down:
                path.lineTo(x, y)
            else:
                path.moveTo(x, y)
                down = True

    def _lines_path(self, lines, r):
        """One QPainterPath for a stack of geographic polylines on the
        globe, array-projected.

        A line with no point on the front face is skipped outright. That is
        not a guess about what is on screen -- _arr_path lifts the pen over
        every back-face point, so such a line contributes nothing to the
        path either way. It is the FIR bake, whose far half is half the
        world's worth of segments to walk on every repaint of a globe that
        has zoomed past them."""
        path = QPainterPath()
        for lons, lats in lines:
            xs, ys, vis = self._project_arr(lons, lats, r)
            if not vis.any():
                continue
            self._arr_path(path, xs, ys, vis)
        return path

    def _globe_view_box(self, r, pad=1.25):
        """(w, e, s, n) — what the front of the sphere actually shows in
        this frame, padded, unwrapped, and (-180, 180, -90, 90) once that is
        most of a hemisphere.

        Read off the FRAME rather than off a fraction of the sphere's span:
        a wide pane shows far more longitude than a square one at the same
        zoom, and a box that assumed the square dropped the coastline down
        both edges. Near the middle of the disc the projection is close
        enough to linear for pixels/degree to be the whole story; the pad is
        what covers the rest, and it only ever costs a few polylines that
        turn out to be off screen."""
        ppd = self._globe_geom(r)[2] * math.pi / 180.0
        if ppd <= 1e-9:
            return (-180.0, 180.0, -90.0, 90.0)
        dlat = pad * (r.height() / 2.0) / ppd
        # Meridians crowd towards the poles, so a degree of longitude is
        # worth cos(lat) of one at the equator -- taken at the far edge of
        # the box, which is where they are tightest.
        edge = min(85.0, abs(self._glat) + dlat)
        dlon = pad * (r.width() / 2.0) / ppd / max(0.09, math.cos(
            math.radians(edge)))
        if dlon >= 175.0 or dlat >= 85.0:
            return (-180.0, 180.0, -90.0, 90.0)
        return (self._glon - dlon, self._glon + dlon,
                max(-90.0, self._glat - dlat), min(90.0, self._glat + dlat))

    @staticmethod
    def _seam_boxes(box):
        """`box` split at the antimeridian if it runs past it, so a
        dateline-facing view can be answered by bakes indexed in
        -180..180 — otherwise a Pacific spin loses half its geography."""
        w, e, s, n = box
        if w < -180.0:
            return ((-180.0, e, s, n), (w + 360.0, 180.0, s, n))
        if e > 180.0:
            return ((w, 180.0, s, n), (-180.0, e - 360.0, s, n))
        return ((w, e, s, n),)

    def _cull_lines(self, box, reader):
        """(polylines, vertex_count) from `reader(box)` over every box the
        seam split produced, each line taken once."""
        out, seen, count = [], set(), 0
        for b in self._seam_boxes(box):
            for line in reader(b)[0]:
                if id(line) not in seen:
                    seen.add(id(line))
                    out.append(line)
                    count += len(line[0])
        return tuple(out), count

    def _globe_coast(self, r):
        """The coastline for the current spin/zoom — the same scale rule the
        flat map uses (coarse on a whole disc, finer as the wheel comes in),
        culled to the frame and split at the antimeridian."""
        box = self._globe_view_box(r)
        if box[1] - box[0] > 150.0:
            return geo.coast_at("110m")
        return self._cull_lines(box, geo.coast_for_view)[0]

    def _globe_label_keys(self, r):
        """Which boxes may draw their label this frame.

        Two boxes share a label wherever a region the flat frame had to cut
        at the antimeridian is whole again on the sphere — the South
        Pacific is two boxes and one basin. Both stay pickable; only the
        one facing the viewer most squarely is named, so the globe does not
        caption one region twice."""
        best = {}
        cx, cy, _R = self._globe_geom(r)
        for f in self._features:
            if f.kind != "box":
                continue
            x, y, vis = self._project((f.lon0 + f.lon1) / 2.0,
                                      (f.lat0 + f.lat1) / 2.0, r)
            if not vis:
                continue
            d = math.hypot(x - cx, y - cy)
            if f.label not in best or d < best[f.label][0]:
                best[f.label] = (d, f.key)
        return {key for _d, key in best.values()}

    def _paint_globe_base(self, p, r):
        """The orthographic disc: rim, graticule, coastline and any context
        lines, projected onto the front hemisphere. Everything on the sphere
        clips to disc∩frame, so a zoomed globe never paints past either."""
        cx, cy, R = self._globe_geom(r)
        disc = QPainterPath()
        disc.addEllipse(QPointF(cx, cy), R, R)
        g = QRadialGradient(QPointF(cx - R * 0.25, cy - R * 0.25), R * 2.0)
        g.setColorAt(0.0, QColor(GROUND_TOP))
        g.setColorAt(1.0, QColor(GROUND_MID))
        p.fillPath(disc, QBrush(g))
        p.setPen(QPen(_c(CYAN, 0.35), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), R, R)
        p.save()
        p.setClipPath(disc, Qt.ClipOperation.IntersectClip)
        # THE MESH FOLLOWS THE ZOOM, the way the flat frame's always has: a
        # 30 deg graticule on a view five degrees across is no graticule at
        # all, and a mesh sampled every two degrees is a chord once the zoom
        # has made two degrees a screenful. Both the interval and the
        # sampling come off the span, and the runs are cut to the window in
        # front of the camera -- a deep globe should not project the far side
        # of the world to draw four lines.
        span = 360.0 / max(self._gzoom, 1e-6)
        step = self._globe_grat_step(span)
        if span >= 150.0:
            lo0, lo1, la0, la1, run, closed = -180.0, 180.0, -88.0, 88.0, \
                2.0, False
        else:
            lo0, lo1 = self._glon - span, self._glon + span
            la0 = max(-88.0, self._glat - span)
            la1 = min(88.0, self._glat + span)
            run, closed = max(0.02, min(2.0, span / 60.0)), True
        lat_run = np.arange(la0, la1 + 1e-9, run)
        lon_run = np.arange(lo0, lo1 + 1e-9, run)
        grat = QPainterPath()
        for lon in _grat_ticks(lo0, lo1, step, closed):
            xs, ys, vis = self._project_arr(
                np.full_like(lat_run, float(lon)), lat_run, r)
            self._arr_path(grat, xs, ys, vis)
        for lat in _grat_ticks(la0, la1, step):
            if abs(lat) < 1e-9 or abs(lat) >= 90.0:
                continue
            xs, ys, vis = self._project_arr(
                lon_run, np.full_like(lon_run, float(lat)), r)
            self._arr_path(grat, xs, ys, vis)
        p.strokePath(grat, QPen(_c(CYAN, 0.07), 1))
        if la0 <= 0.0 <= la1:
            eq = QPainterPath()
            xs, ys, vis = self._project_arr(
                lon_run, np.zeros_like(lon_run), r)
            self._arr_path(eq, xs, ys, vis)
            p.strokePath(eq, QPen(_c(CYAN, 0.13), 1))
        if self._coast:
            self._paint_states(p, r, self._globe_view_box(r))
            p.strokePath(self._lines_path(self._globe_coast(r), r),
                         QPen(QColor(COAST_INK), 1))
        if self._context:
            p.strokePath(self._lines_path(self._context, r),
                         QPen(_c(FAINT, 0.4), 1))
        p.restore()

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
        # The zoom gate, once, for every kind. It used to live inside
        # _paint_dot alone because dots were the only thing that had one;
        # a box with a ceiling that still DREW at depth would be a shape
        # the cursor walks over without it ever lighting up.
        if not f.visible_at(self._zoom_now()):
            return
        if f.kind == "box":
            self._paint_box(p, r, f, hot, glow)
        elif f.kind == "disc":
            # Pinned to the flat frame's right edge; a globe has no edge.
            if self._proj != "globe" and self._disc_visible(f, r):
                self._paint_disc(p, r, f, hot, glow)
        elif f.kind == "badge":
            self._paint_badge(p, r, f, hot, glow)
        elif f.kind == "poly":
            self._paint_poly(p, r, f, hot, glow)
        elif f.kind == "dot":
            self._paint_dot(p, r, f, hot, glow)
        elif f.kind == "hazard":
            self._paint_hazard(p, r, f, hot, glow)

    def _geo_ring_path(self, lons, lats, r):
        """A projected polygon from a geographic ring — a ring wholly behind
        the earth is an empty path.

        A ring the limb cuts is closed per visible RUN, not across the
        hidden gap: one polygon from all surviving vertices would chord a
        half-hidden box straight across the disc (the Pacific box smeared a
        band over the pole). Each run's own closing edge hugs the limb,
        which flattens the shape a little there and nothing more."""
        pts = [self._project(lon, lat, r)
               for lon, lat in zip(lons, lats)]
        runs, cur = [], []
        for x, y, vis in pts:
            if vis:
                cur.append(QPointF(x, y))
            elif cur:
                runs.append(cur)
                cur = []
        if cur:
            runs.append(cur)
        # The ring wraps: a run ending on the last vertex continues into
        # the one starting on the first.
        if len(runs) > 1 and pts[0][2] and pts[-1][2]:
            runs[0] = runs.pop() + runs[0]
        path = QPainterPath()
        for run in runs:
            if len(run) >= 3:
                path.addPolygon(QPolygonF(run))
                path.closeSubpath()
        return path

    def _box_ring(self, f, step=3.0):
        """A Box's outline densified for the sphere — straight lon/lat edges
        sampled every few degrees so they project as the curves they are."""
        lons, lats = [], []

        def edge(a0, a1, fixed, meridian):
            n = max(1, int(abs(a1 - a0) / step))
            for i in range(n):
                t = a0 + (a1 - a0) * i / n
                lons.append(fixed if meridian else t)
                lats.append(t if meridian else fixed)

        edge(f.lon0, f.lon1, f.lat1, False)
        edge(f.lat1, f.lat0, f.lon1, True)
        edge(f.lon1, f.lon0, f.lat0, False)
        edge(f.lat0, f.lat1, f.lon0, True)
        return lons, lats

    def _box_path(self, r, f):
        if self._proj == "globe":
            return self._geo_ring_path(*self._box_ring(f), r)
        x0, x1 = self._lon2x(f.lon0, r), self._lon2x(f.lon1, r)
        y0, y1 = self._lat2y(f.lat1, r), self._lat2y(f.lat0, r)
        path = QPainterPath()
        path.addRect(QRectF(x0, y0, x1 - x0, y1 - y0))
        return path

    def _paint_box(self, p, r, f, hot, glow):
        path = self._box_path(r, f)
        if path.isEmpty():                   # behind the globe
            return
        rect = path.boundingRect()
        # The fill exists to make a SMALL box findable against the world.
        # Once you have flown into one it is the frame, and a tint over the
        # whole screen only washes out the hazards you came to read -- so it
        # fades as the box takes over the view. The outline and the armed
        # ring keep saying which region this is.
        cover = min(1.0, (rect.width() * rect.height())
                    / max(1.0, r.width() * r.height()))
        fade = max(0.15, 1.0 - cover)
        self._glow(p, path, CYAN, glow, 1.6 if hot else 1.0)
        p.fillPath(path, _c(CYAN, (0.16 if hot else 0.05) * fade))
        p.setPen(QPen(_c(CYAN, 0.95 if hot else 0.42), 1.6 if hot else 1.0))
        p.drawPath(path)
        if hot or self._label_keys is None or f.key in self._label_keys:
            p.setFont(_mono(11))
            p.setPen(QColor(LABEL_HOT) if hot else _c(DIM, 0.75))
            p.drawText(QPointF(rect.x() + 5, rect.y() + 13), f.label)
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
        if self._proj == "globe":
            for lons, lats in f.rings:
                path.addPath(self._geo_ring_path(lons, lats, r))
            return path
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

    def _paint_plain_dots(self, p, r, hot_keys):
        """Every dot in frame that is neither hot nor wearing a station
        model, batched by tint: one drawPoints call per colour, under one
        casing pass for the coloured ones (a dot carrying a reading gets a
        dark rim so a black Cat 5 fill stays legible on the night plate).
        The hovered and flashed dots are painted after everything, as
        before, through _paint_feature."""
        by_tint = {}
        for f, x, y in self._dot_frame(r)[0]:
            if f.key in hot_keys or f.key in self._station_at:
                continue
            by_tint.setdefault(getattr(f, "color", None), []).append(
                QPointF(x, y))
        # Round-capped points, not ellipse paths: a path of fifteen hundred
        # tiny ellipses rasterizes in 40 ms, the same circles as one
        # drawPoints call in under 2. The casing is the same points under
        # a wider dark pen.
        rad = DOT_R - 1
        p.setBrush(Qt.BrushStyle.NoBrush)
        for tint, pts in by_tint.items():
            if tint:
                pen = QPen(_c((10, 14, 20), 0.9), 2.0 * rad + 2.2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawPoints(QPolygonF(pts))
            pen = QPen(_c(tint or AMBER, 0.75), 2.0 * rad)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawPoints(QPolygonF(pts))

    def _paint_dot(self, p, r, f, hot, glow, xy=None):
        """`xy` is the dot's place this frame when the caller already has
        it (the paint loop reads _dot_frame); the hovered and flashed dots
        come through _paint_feature and work it out here."""
        if xy is None:
            zoom = self._gzoom if self._proj == "globe" else self._zoom()
            if not f.visible_at(zoom):
                return
            x, y, vis = self._feature_xy(f.lon, f.lat, r)
            if not vis:                      # behind the globe
                return
            xy = (x, y)
        c = QPointF(*xy)
        rad = DOT_R + 1 if hot else DOT_R - 1
        tint = getattr(f, "color", None) or AMBER
        # A station wearing its model IS its sky-cover disc; painting the pin
        # under it would put an amber ring inside the cloud circle and read
        # as two stations at one field.
        if f.key not in self._station_at:
            path = QPainterPath()
            path.addEllipse(c, rad, rad)
            self._glow(p, path, tint, glow, 1.0)
            p.fillPath(path, _c(tint, 0.95 if hot else 0.75))
            # A coloured dot is carrying a reading, so it gets a casing to
            # keep a dark fill (Cat 5 is black) legible on the night plate.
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
            # The label's usual place is the model's altimeter corner, so a
            # station wearing one gets named above the plot instead of over
            # its own numbers.
            dy = -22 if f.key in self._station_at else -6
            p.drawText(QPointF(c.x() + 9, c.y() + dy), f.label)

    # --- station models ---------------------------------------------------
    def _px_per_deg(self, r):
        """How many pixels a degree is worth at the middle of the frame —
        the one number that says whether there is room for station models,
        in either projection and at any panel size."""
        if self._proj == "globe":
            return self._globe_geom(r)[2] * math.pi / 180.0
        span = self._view[1] - self._view[0]
        return r.width() / span if span > 1e-9 else 0.0

    def _plan_station_models(self, r):
        """Which dots draw a model this frame: {key: (x, y, ob, lon, lat)},
        in paint order.

        COLLISION-FREE BY CONSTRUCTION, the way the charts' METAR plots are:
        candidates are packed greedily in SCREEN space against the drawn
        model's own footprint, so two plots cannot overlap at any zoom or
        projection, and density follows the zoom because a tighter view
        simply fits more of them. The fullest report wins a slot first and
        the freshest breaks the tie — if only one field in a metro area can
        be drawn, it should be the one with the most to say.
        """
        if not self._obs:
            return {}
        if self._px_per_deg(r) < STATION_PX_PER_DEG:
            return {}                      # no room; the dots stay dots

        def order(f, _x, _y):
            ob = self._obs[f.key]
            rich = sum(ob.get(k) is not None for k in
                       ("atmp_f", "dewp_f", "wspd_kt", "altim_inhg", "sky",
                        "fltcat", "ceil_hft", "vis_mi"))
            rich += 1 if ob.get("wx") else 0
            age = ob.get("age_h")
            return (-rich, age if age is not None else 99.0)

        return {f.key: (x, y, self._obs[f.key], f.lon, f.lat)
                for f, x, y in self._pack_dots(
                    r, STATION_FOOT, order,
                    keep=lambda f: f.key in self._obs)}

    def _screen_compass(self, lon, lat, r):
        """((ex, ey), (nx, ny)) — which way is east and north ON SCREEN at a
        point. The identity on the flat map; the local tangent on the globe,
        where a barb near the limb leans with its own meridian."""
        if self._proj != "globe":
            return (1.0, 0.0), (0.0, -1.0)
        x, y, _v = self._project(lon, lat, r)
        xn, yn, _vn = self._project(lon, min(89.5, lat + 0.8), r)
        dx, dy = xn - x, yn - y
        n = math.hypot(dx, dy)
        if n < 1e-6:
            return (1.0, 0.0), (0.0, -1.0)
        nx, ny = dx / n, dy / n
        return (-ny, nx), (nx, ny)

    def _ink_text(self, p, x, y, text, color, size=10, align="left"):
        """One outlined number. The models sit on coastline, on hazard fill
        and on the night plate all at once, so every glyph is stroked black
        before it is filled — the TEXT_OUTLINE the charts give theirs."""
        font = _mono(size)
        path = QPainterPath()
        w = QFontMetricsF(font).horizontalAdvance(text)
        path.addText(QPointF(x - (w if align == "right" else 0), y),
                     font, text)
        p.strokePath(path, QPen(_c((6, 10, 16), 0.92), 2.6))
        p.fillPath(path, QColor(color))

    def _paint_sky_cover(self, p, x, y, sky, fltcat):
        """The disc at the model's centre: a pie filled to the reported
        oktas and COLORED BY FLIGHT CATEGORY, the way aviationweather.gov
        draws its METARs and the way this map's own charts do. A clear sky
        still gets the category ring, so VFR/MVFR/IFR/LIFR is never lost to
        an empty circle; obscured (fog hiding the layers, not eight oktas of
        cloud) gets an X so it cannot read as overcast."""
        c = QPointF(x, y)
        rad = 5.5
        col = QColor(FLTCAT_COLOR.get(fltcat or "", "#f2f6fb"))
        p.setBrush(_c((10, 14, 20), 0.94))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(c, rad, rad)
        if sky is not None and sky > 0:
            pie = QPainterPath()
            pie.moveTo(c)
            # Qt angles: degrees counter-clockwise from 3 o'clock. The pie
            # fills clockwise from 12, the way an okta circle is drawn.
            pie.arcTo(QRectF(x - rad, y - rad, 2 * rad, 2 * rad),
                      90.0, -360.0 * min(sky, 8) / 8.0)
            pie.closeSubpath()
            p.fillPath(pie, col)
            if sky >= 9:
                p.setPen(QPen(_c((10, 14, 20), 0.94), 1.2))
                d = rad * 0.7
                p.drawLine(QPointF(x - d, y - d), QPointF(x + d, y + d))
                p.drawLine(QPointF(x - d, y + d), QPointF(x + d, y - d))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_c((0, 0, 0), 0.9), 1.6))
        p.drawEllipse(c, rad, rad)
        p.setPen(QPen(col, 0.9))
        p.drawEllipse(c, rad, rad)

    def _paint_barb(self, p, x, y, wdir, wspd, lat, east, north):
        """One WMO barb: the staff points INTO the wind, feathers hang
        poleward off it and flip in the southern hemisphere — the charts'
        flip_barb rule, on the station's own screen compass so a barb near
        the limb leans with its meridian instead of with the window.

        Calm and near-calm draw nothing: a 1-knot barb is a bare staff
        pointing somewhere the anemometer is not really sure about."""
        if wspd is None or wdir is None or wspd < 2.5:
            return
        th = math.radians(wdir)
        u, v = -wspd * math.sin(th), -wspd * math.cos(th)
        ex, ey = east
        nx, ny = north
        sx, sy = -(u * ex + v * nx), -(u * ey + v * ny)
        n = math.hypot(sx, sy)
        if n < 1e-6:
            return
        sx, sy = sx / n, sy / n
        flip = lat < 0
        fx = (sy if flip else -sy) + sx * 0.45      # the classic rake
        fy = (-sx if flip else sx) + sy * 0.45
        L, FL, seg = 20.0, 9.0, 4.6

        def at(d):
            return x + sx * (L - d), y + sy * (L - d)

        path = QPainterPath()
        path.moveTo(QPointF(x, y))
        path.lineTo(QPointF(x + sx * L, y + sy * L))
        pennants = []
        kt = round(wspd / 5.0) * 5
        pos = 0.0
        while kt >= 50:                     # pennants: filled triangles
            ax, ay = at(pos)
            bx, by = at(pos + seg)
            tri = QPainterPath()
            tri.moveTo(QPointF(ax, ay))
            tri.lineTo(QPointF(ax + fx * FL, ay + fy * FL))
            tri.lineTo(QPointF(bx, by))
            tri.closeSubpath()
            pennants.append(tri)
            pos += seg + 2.2
            kt -= 50
        while kt >= 10:                     # full barbs
            cx, cy = at(pos)
            path.moveTo(QPointF(cx, cy))
            path.lineTo(QPointF(cx + fx * FL, cy + fy * FL))
            pos += seg
            kt -= 10
        if kt >= 5:                         # the half barb, never at the tip
            if pos == 0.0:
                pos = seg * 0.8
            hx, hy = at(pos)
            path.moveTo(QPointF(hx, hy))
            path.lineTo(QPointF(hx + fx * FL * 0.5, hy + fy * FL * 0.5))
        for tri in pennants:
            path.addPath(tri)
        # Black under ink: the outline that keeps a barb legible over the
        # coastline and over a hazard's fill both.
        p.strokePath(path, QPen(_c((6, 10, 16), 0.92), 2.6,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.strokePath(path, QPen(_c((235, 243, 252), 0.95), 1.0,
                                Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for tri in pennants:
            p.fillPath(tri, _c((235, 243, 252), 0.95))

    def _paint_wx(self, p, x, y, wx):
        """Present weather, west of the model — the family the report's own
        letters name, not the ~100-glyph WMO font the charts plot from
        metpy. A family nothing matches prints the raw group instead of
        drawing something that would be a guess."""
        fam = fb_metar_live.wx_family(wx)
        col = QColor(INK_WX)
        heavy = str(wx)[:1] == "+"
        if fam == "ts":
            path = QPainterPath()
            path.moveTo(QPointF(x + 2, y - 5))
            path.lineTo(QPointF(x - 2, y))
            path.lineTo(QPointF(x + 1, y))
            path.lineTo(QPointF(x - 2, y + 5))
            p.strokePath(path, QPen(_c((6, 10, 16), 0.9), 2.6))
            p.strokePath(path, QPen(col, 1.2))
        elif fam == "sn":
            self._ink_text(p, x - 3, y + 4, "*", INK_WX, 12)
        elif fam == "ra":
            n = 3 if heavy else 2
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                dx = (i - (n - 1) / 2.0) * 3.4
                p.setBrush(_c((6, 10, 16), 0.9))
                p.drawEllipse(QPointF(x + dx, y + 3), 2.0, 2.0)
                p.setBrush(col)
                p.drawEllipse(QPointF(x + dx, y + 3), 1.2, 1.2)
            p.setBrush(Qt.BrushStyle.NoBrush)
        elif fam == "fz":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(x, y + 1), 1.2, 1.2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(_c((6, 10, 16), 0.9), 2.6))
            p.drawLine(QPointF(x - 4, y + 5), QPointF(x + 4, y + 5))
            p.setPen(QPen(col, 1.1))
            p.drawLine(QPointF(x - 4, y + 5), QPointF(x + 4, y + 5))
        elif fam == "ip":
            path = QPainterPath()
            path.moveTo(QPointF(x, y - 4))
            path.lineTo(QPointF(x + 3, y + 3))
            path.lineTo(QPointF(x - 3, y + 3))
            path.closeSubpath()
            p.strokePath(path, QPen(_c((6, 10, 16), 0.9), 2.6))
            p.strokePath(path, QPen(col, 1.1))
        elif fam in ("fg", "du"):
            rows = (-3, 0, 3) if fam == "fg" else (-2.5, 2.5)
            path = QPainterPath()
            for dy in rows:
                path.moveTo(QPointF(x - 5, y + dy))
                path.lineTo(QPointF(x + 5, y + dy))
            p.strokePath(path, QPen(_c((6, 10, 16), 0.9), 2.6))
            p.strokePath(path, QPen(col, 1.1, Qt.PenStyle.SolidLine
                                    if fam == "fg" else Qt.PenStyle.DashLine))
        elif wx:
            self._ink_text(p, x + 6, y + 3, str(wx)[:8], INK_WX, 9, "right")

    def _paint_station_models(self, p, r):
        """The measured world on the dots: what each airport is reporting,
        in the layout the surface chart already uses — sky cover at the
        centre, barb off it, temperature NW and dewpoint SW, the altimeter's
        last three digits NE, the id SE, visibility and ceiling below."""
        for x, y, ob, lon, lat in self._station_at.values():
            self._paint_sky_cover(p, x, y, ob.get("sky"), ob.get("fltcat"))
            east, north = self._screen_compass(lon, lat, r)
            self._paint_barb(p, x, y, ob.get("wdir"), ob.get("wspd_kt"),
                             lat, east, north)
            if ob.get("wx"):
                self._paint_wx(p, x - 24, y, ob["wx"])
            # RESTRICTED visibility only, the analyst's rule the charts'
            # METAR plots already follow: ten miles under every station is
            # ink for "nothing to report", and the point of the column is
            # that a number there means something is in the way.
            vis = ob.get("vis_mi")
            for val, dx, dy, align, color, fmt in (
                    (ob.get("atmp_f"), -9, -5, "right", INK_TEMP, "%.0f"),
                    (ob.get("dewp_f"), -9, 13, "right", INK_DEWP, "%.0f"),
                    (ob.get("altim_inhg"), 9, -5, "left", INK_ALTIM, "alt3"),
                    (vis if vis is not None and vis < 6.0 else None,
                     -9, 26, "right", INK_VIS, "vis"),
                    (ob.get("ceil_hft"), 9, 26, "left", INK_CEIL, "%03.0f")):
                if val is None:
                    continue
                if fmt == "alt3":
                    # the setting's last three digits (29.92" -> 992)
                    text = "%03d" % (int(round(val * 100)) % 1000)
                elif fmt == "vis":
                    # whole miles once there is more than a mile or two of
                    # it; the fraction a METAR reports below that
                    text = ("%.0f" % val if val >= 3
                            else ("%.2f" % val).rstrip("0").rstrip("."))
                else:
                    text = fmt % val
                self._ink_text(p, x + dx, y + dy, text, color, 10, align)
            if ob.get("id"):
                self._ink_text(p, x + 9, y + 13, str(ob["id"])[:5], INK_ID, 10)

    def _hazard_path(self, r, f):
        """The unwrapped ring as pixels, plus a ±360° copy for whatever part
        of it runs past the frame — QPainter clips, so the copies cost nothing
        where they land off-map. On the globe no copies exist to need: the
        projection is 360°-periodic, so the unwrapped ring lands where the
        wrapped one would."""
        if self._proj == "globe":
            return self._geo_ring_path([pt[0] for pt in f.lonlat],
                                       [pt[1] for pt in f.lonlat], r)
        lons = [pt[0] for pt in f.lonlat]
        shifts = [0]
        if max(lons) > self._view[1]:
            shifts.append(-360)
        if min(lons) < self._view[0]:
            shifts.append(360)
        path = QPainterPath()
        for s in shifts:
            poly = QPolygonF([QPointF(self._lon2x(lo + s, r),
                                      self._lat2y(la, r))
                              for lo, la in f.lonlat])
            path.addPolygon(poly)
            path.closeSubpath()
        return path

    def _paint_hazard(self, p, r, f, hot, glow):
        path = self._hazard_path(r, f)
        self._glow(p, path, f.color, glow, 1.6 if hot else 1.0)
        p.fillPath(path, _c(f.color, 0.22 if hot else 0.09))
        pen = QPen(_c(f.color, 0.95 if hot else 0.55), 1.6 if hot else 1.1)
        if not f.solid:
            pen.setDashPattern([5, 3])
        p.setPen(pen)
        p.drawPath(path)

    def _paint_legend(self, p, r):
        p.setFont(_mono(10))
        fm = p.fontMetrics()
        lh, pad, sw = 16, 7, 10
        wide = max(fm.horizontalAdvance(t) for _rgb, t in self._legend)
        plate = QRectF(r.x() + 8,
                       r.bottom() - len(self._legend) * lh - 2 * pad - 8,
                       wide + sw + 3 * pad, len(self._legend) * lh + 2 * pad)
        path = QPainterPath()
        path.addRoundedRect(plate, 5, 5)
        ground = QColor(GROUND_MID)
        ground.setAlphaF(0.78)
        p.fillPath(path, ground)
        p.setPen(QPen(_c(CYAN, 0.25), 1))
        p.drawPath(path)
        for i, (rgb, text) in enumerate(self._legend):
            y = plate.y() + pad + i * lh
            box = QRectF(plate.x() + pad, y + (lh - sw) / 2, sw, sw)
            p.fillRect(box, _c(rgb, 0.8))
            p.setPen(QPen(_c(rgb, 0.95), 1))
            p.drawRect(box)
            p.setPen(_c(DIM, 0.92))
            p.drawText(QPointF(box.right() + pad, y + lh - 4.5), text)

    def _paint_armed(self, p, r):
        """A standing amber outline on whatever the launcher is aimed at.
        Amber because cyan already means hovered here (and, on the state map,
        active) -- a third meaning on one hue is not a distinction anyone can
        read at a glance."""
        f = next((x for x in self._features if x.key == self._armed), None)
        if f is None or not f.visible_at(self._zoom_now()):
            return
        pen = QPen(_c(AMBER, 0.95), 2.0)
        pen.setDashPattern([5, 3])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if f.kind == "box":
            p.drawPath(self._box_path(r, f))
        elif f.kind == "disc" and self._proj != "globe" \
                and self._disc_visible(f, r):
            p.drawEllipse(self._disc_xy(f, r), DISC_R + 3, DISC_R + 3)
        elif f.kind == "badge":
            p.drawRect(self._badge_rect(f.index, r).adjusted(-2, -2, 2, 2))
        elif f.kind == "poly":
            p.drawPath(self._poly_path(r, f))
        elif f.kind == "dot":
            x, y, vis = self._feature_xy(f.lon, f.lat, r)
            if vis:
                p.drawEllipse(QPointF(x, y), DOT_R + 5, DOT_R + 5)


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
        # THE STRIP MUST NOT SIZE THE PANEL. A non-wrapping QLabel asks its
        # layout for the full width of its text, and this one's text is
        # whatever a catalog entry or a hovered feature says -- one long
        # sentence and that demand propagates up through the panel and the
        # tab to the page's scroller, which grows a horizontal scrollbar and
        # shoves the whole tab sideways. Ignored means the layout reads 0 as
        # the minimum: the strip takes the width it is given and clips, and
        # the part it clips is the tail, because every line here leads with
        # the name and follows with the explanation.
        self.strip.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Preferred)
        self.strip.setMinimumWidth(0)
        # AND IT MUST NOT RESIZE THE MAP EITHER. A hovered station adds a
        # second line (what it is reporting, under what it is), and a strip
        # that grew for it would take those pixels off the map above --
        # which would twitch every time the cursor crossed an airport. Two
        # lines' worth is reserved once, so the readout says more without
        # anything moving.
        self.strip.setMinimumHeight(
            int(2 * QFontMetricsF(self.strip.font()).height()) + 12)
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
