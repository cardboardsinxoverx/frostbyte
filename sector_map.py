#!/usr/bin/env python3
"""
sector_map.py -- COD-NEXLAB-style clickable sector map for FrostByte.

A QGraphicsScene map picker modeled on College of DuPage's satellite/radar
pages: a themed basemap with every sector drawn as a translucent box; hovering
a box lights it up (name + bounds in the readout bar), left-click selects it,
right-click lists every overlapping sector under the cursor (the SPC boxes
stack heavily), wheel zooms, middle-drag pans.

Sector geometry is NOT duplicated here: the lat/lon boxes are AST-extracted
straight out of sat.py (CUSTOM_REGIONS / HEMISPHERE_REGIONS / WEST_HEMI_REGIONS
/ HIMAWARI_SECTORS / COMPOSITE_SECTORS) and radar_mrms.py (REGIONS), so a
sector edit there moves the clickable box here automatically. Only 'conus'
(the native CMIPC scan, no crop box in sat.py) gets a nominal box.

Basemaps are rendered once per (extent, palette) with cartopy into
cache/sector_maps/ and reused; first open of a bird costs a few seconds,
after that it's instant. matplotlib/cartopy import lazily -- the module
itself only needs PyQt6 + stdlib, so the GUI can import it at startup.

Standalone demo:
    .venv-1/bin/python sector_map.py            # satellite picker (all birds)
    .venv-1/bin/python sector_map.py radar      # MRMS radar picker
    .venv-1/bin/python sector_map.py skewt      # Skew-T sounding-site picker
    .venv-1/bin/python sector_map.py skewtfc    # ... incl. forecast-only sites
"""

import ast
import hashlib
import json
import os
import sys
import threading

from PyQt6.QtCore import Qt, QRectF, QPointF, QObject, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QPen, QPixmap, QFont, QCursor,
                        QPolygonF)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFrame, QGraphicsEllipseItem,
    QGraphicsItem, QGraphicsPolygonItem, QGraphicsRectItem, QGraphicsScene,
    QGraphicsSimpleTextItem, QGraphicsView, QHBoxLayout, QLabel, QMenu,
    QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

HERE = os.path.dirname(os.path.abspath(__file__))
# Basemap cache must be USER-WRITABLE. In the installed app HERE is
# /opt/frostbyte/app (root-owned, read-only), so rendering the cache PNG here
# raises PermissionError -- which the loader surfaced as a bogus "Map background
# unavailable (offline?)". Route it through fb_paths: a per-user data dir when
# installed, and the identical in-tree path (<repo>/cache/sector_maps) on a dev
# checkout. Fallback keeps this module runnable standalone.
try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "sector_maps")
except Exception:
    CACHE_DIR = os.path.join(HERE, "cache", "sector_maps")
_PAL_VERSION = 3   # bump to invalidate cached basemaps after a palette change


# ---------------------------------------------------------------------------
# Palette -- FrostByte theme tokens with map-specific derived colors.
# ---------------------------------------------------------------------------
def _load_palette():
    tokens = {}
    try:
        with open(os.path.join(HERE, "frostbyte_theme.json")) as f:
            tokens = json.load(f).get("FrostByte", {})
    except Exception:
        pass
    t = lambda k, d: tokens.get(k, d)
    return {
        "bg":        t("bg", "#14161C"),
        "surface":   t("surface", "#1C1F28"),
        "inset":     t("inset", "#0F1116"),
        "text":      t("text", "#E6E9F0"),
        "muted":     t("text_muted", "#9AA3B4"),
        "cyan":      t("cyan", "#1FC4E8"),
        "cyan_hi":   t("cyan_bright", "#41E4FF"),
        "border":    t("border", "#2C3242"),
        # basemap fills (slightly deeper than the GUI surfaces so cyan pops)
        "m_ocean":   "#0C0E15",
        "m_land":    "#262B38",
        "m_coast":   "#56627C",
        "m_border":  "#3D4557",
        "m_state":   "#303747",
        "m_grid":    "#20263346",   # RGBA hex (matplotlib accepts #RRGGBBAA)
        # live/dynamic sectors (mesoscale floaters) — warm, to stand apart
        # from the cyan fixed sectors and read as "this one moves".
        "amber":     t("warning", "#E7B34D"),
        "amber_hi":  "#FFD27A",
    }


PAL = _load_palette()


# ---------------------------------------------------------------------------
# Sector geometry -- AST-extracted from sat.py / radar_mrms.py so the boxes
# can never drift from what the render scripts actually crop.
# ---------------------------------------------------------------------------
def _literal_assigns(path, wanted):
    """Return {name: literal_value} for top-level `NAME = <literal>` assigns."""
    with open(path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                name = getattr(tgt, "id", None) or getattr(tgt, "attr", None)
                if name in wanted and name not in out:
                    try:
                        out[name] = ast.literal_eval(node.value)
                    except (ValueError, SyntaxError):
                        pass
    return out


def load_sat_extents():
    """{region_key: [lon0, lon1, lat0, lat1]} for every geographic sat sector."""
    got = _literal_assigns(os.path.join(HERE, "sat.py"),
                           {"CUSTOM_REGIONS", "HEMISPHERE_REGIONS",
                            "WEST_HEMI_REGIONS", "EAST_HEMI_REGIONS",
                            "HIMAWARI_SECTORS", "COMPOSITE_SECTORS"})
    ext = {}
    for name in ("CUSTOM_REGIONS", "HEMISPHERE_REGIONS", "WEST_HEMI_REGIONS",
                 "EAST_HEMI_REGIONS", "HIMAWARI_SECTORS"):
        ext.update(got.get(name, {}))
    for key, cfg in got.get("COMPOSITE_SECTORS", {}).items():
        if isinstance(cfg, dict) and "extent" in cfg:
            ext[key] = cfg["extent"]
    # SLIDER twins share the raw Himawari sector boxes (hs_ prefix, see sat.py)
    for key, box in list(ext.items()):
        if key.startswith("himawari_"):
            ext["hs_" + key] = box
    # GOES-East CONUS is the native CMIPC scan (no crop box in sat.py); nominal
    # lower-48 frame for the picker only.
    ext.setdefault("conus", [-127.0, -65.0, 22.5, 51.5])
    return ext


def load_radar_regions():
    """{key: (lon0, lon1, lat0, lat1, domain)} straight from radar_mrms.py."""
    got = _literal_assigns(os.path.join(HERE, "radar_mrms.py"), {"REGIONS"})
    return got.get("REGIONS", {})


def load_fcst_domains():
    """Extents for the Forecast Models card's region combo (CONUS/ATL/EU/
    WPAC/AU/MIDEAST), read from each adapter script's own module constant."""
    def one(fname, name):
        got = _literal_assigns(os.path.join(HERE, fname), {name})
        return got.get(name)
    domains = {
        "CONUS":   ("CONUS (all models)", one("weather_maps.py", "EXTENT")),
        "ATL":     ("Atlantic", one("atl_weather_maps.py", "ATL_EXTENT")),
        "EU":      ("Europe", one("eu_weather_maps.py", "EU_EXTENT")),
        "WPAC":    ("W. Pacific", one("weather_maps_wpac.py", "WPAC_EXTENT")),
        "MIDEAST": ("Middle East", one("mideast_weather_maps.py", "ME_EXTENT")),
        "AU":      ("Australia / NZ",
                    load_au_domains().get("AU", ("", None))[1]),
    }
    return {k: v for k, v in domains.items() if v[1]}


def load_au_domains():
    """{code: (name, extent)} from au_weather_maps.py DOMAINS."""
    got = _literal_assigns(os.path.join(HERE, "au_weather_maps.py"), {"DOMAINS"})
    return {code: (cfg.get("name", code), cfg.get("extent"))
            for code, cfg in got.get("DOMAINS", {}).items()
            if isinstance(cfg, dict) and cfg.get("extent")}


def load_ant_domains():
    """{code: (name, extent)} from antarctica_weather_maps.py DOMAINS."""
    got = _literal_assigns(os.path.join(HERE, "antarctica_weather_maps.py"),
                           {"DOMAINS"})
    return {code: (cfg.get("name", code), cfg.get("extent"))
            for code, cfg in got.get("DOMAINS", {}).items()
            if isinstance(cfg, dict) and cfg.get("extent")}


def load_arc_domains():
    """{code: (name, extent)} from arctic_weather_maps.py DOMAINS."""
    got = _literal_assigns(os.path.join(HERE, "arctic_weather_maps.py"),
                           {"DOMAINS"})
    return {code: (cfg.get("name", code), cfg.get("extent"))
            for code, cfg in got.get("DOMAINS", {}).items()
            if isinstance(cfg, dict) and cfg.get("extent")}


def build_conus_sector_boxes(sector_labels):
    """Boxes for a CONUS + SPC-sector picker. `sector_labels` is the GUI's
    {combo label: weather_maps --sector key or None-for-CONUS} dict; extents
    come from radar_mrms.py REGIONS (same boxes as SPC_SECTORS by design)."""
    radar = load_radar_regions()
    conus = list(radar.get("conus", (-125, -66.5, 20, 50, ""))[:4])
    boxes = {}
    for label, key in sector_labels.items():
        if key is None:
            boxes[label] = (label, conus)
        elif key in radar:
            boxes[label] = (label, list(radar[key][:4]))
    return boxes


def load_skewt_stations():
    """Sounding sites from skewt.py: {code: (lat, lon, city, icao)}. The GUI's
    Skew-T card takes the bare code (its ICAO entry strips a leading K)."""
    got = _literal_assigns(os.path.join(HERE, "skewt.py"),
                           {"STATIONS", "NWS_STATIONS", "ICAO_LOCATIONS"})
    coords = got.get("STATIONS", {})
    icaos = got.get("NWS_STATIONS", {})
    cities = got.get("ICAO_LOCATIONS", {})
    out = {}
    for code, (lat, lon) in coords.items():
        icao = icaos.get(code, code)
        out[code] = (lat, lon, cities.get(icao, icao), icao)
    return out


def load_skewt_fcst_sites():
    """The forecast-only BUFKIT sites from skewt_fcst_sites.py, in the same
    {code: (lat, lon, city, icao)} shape as load_skewt_stations(), plus
    {region name: extent} for the picker's framing combo. ~1300 sites — model
    profiles exist far beyond the radiosonde network."""
    got = _literal_assigns(os.path.join(HERE, "skewt_fcst_sites.py"),
                           {"FORECAST_SITES", "MAP_REGIONS"})
    sites = {code: (lat, lon, city, bid)
             for code, (lat, lon, city, bid, _models)
             in got.get("FORECAST_SITES", {}).items()}
    regions = {k: list(v) for k, v in got.get("MAP_REGIONS", {}).items()}
    return sites, regions


def load_gui_satellites():
    """The GUI's SATELLITES {bird: {'pos':…, 'sectors': {label: key}}} dict,
    for the standalone demo (the GUI passes its own live dict). The 'prods'
    values in that dict are variable references, so literal_eval the outer
    dict per-field and keep only the literal 'pos'/'sectors' entries."""
    path = os.path.join(HERE, "frostbyte_gui.py")
    with open(path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign)
                and any(getattr(t, "attr", None) == "SATELLITES"
                        for t in node.targets)
                and isinstance(node.value, ast.Dict)):
            continue
        sats = {}
        for k_node, v_node in zip(node.value.keys, node.value.values):
            if not (isinstance(k_node, ast.Constant) and isinstance(v_node, ast.Dict)):
                continue
            entry = {}
            for fk, fv in zip(v_node.keys, v_node.values):
                if isinstance(fk, ast.Constant) and fk.value in ("pos", "sectors"):
                    try:
                        entry[fk.value] = ast.literal_eval(fv)
                    except (ValueError, SyntaxError):
                        pass
            if "sectors" in entry:
                sats[k_node.value] = entry
        return sats
    return {}


# Sectors with no fixed geography (storm/meso floaters) or that render the
# whole disk -- offered as buttons beside the map instead of boxes on it.
_NON_GEO = {"goes_east_fd", "west_fulldisk", "hs_fulldisk", "himawari_raw",
            "eumetsat_fd", "iodc_fd", "africa", "iodc", "eatlantic",
            "tcweb_floater"}


def _is_side_sector(key):
    return (key in _NON_GEO or "floater" in key or "meso" in key
            or "hemisphere" in key or key.endswith(("_nh", "_sh")))


# ---------------------------------------------------------------------------
# Basemap rendering (lazy cartopy) + cache
# ---------------------------------------------------------------------------
def _basemap_path(extent, ppd):
    tag = hashlib.md5(
        f"v{_PAL_VERSION}|{[round(v, 3) for v in extent]}|{round(ppd, 2)}"
        .encode()).hexdigest()[:12]
    return os.path.join(CACHE_DIR, f"bm_{tag}.png")


def _render_basemap(png_path, extent, ppd):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature

    lon0, lon1, lat0, lat1 = extent
    dpi = 100
    fig = plt.figure(figsize=((lon1 - lon0) * ppd / dpi,
                              (lat1 - lat0) * ppd / dpi), dpi=dpi)
    fig.patch.set_facecolor(PAL["m_ocean"])
    # add_axes([0,0,1,1]) + figsize matched to the extent aspect = the saved
    # PNG maps linearly px<->degrees with zero margins (the scene transform
    # relies on this exactness).
    ax = fig.add_axes([0, 0, 1, 1],
                      projection=ccrs.PlateCarree(central_longitude=(lon0 + lon1) / 2))
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor(PAL["m_ocean"])
    ax.axis("off")

    scale = "10m" if (lon1 - lon0) < 20 else "50m"
    ax.add_feature(cfeature.LAND.with_scale(scale),
                   facecolor=PAL["m_land"], edgecolor="none", zorder=1)
    ax.add_feature(cfeature.LAKES.with_scale(scale), facecolor=PAL["m_ocean"],
                   edgecolor=PAL["m_coast"], linewidth=0.3, zorder=2)
    ax.add_feature(cfeature.COASTLINE.with_scale(scale),
                   edgecolor=PAL["m_coast"], linewidth=0.6, zorder=3)
    ax.add_feature(cfeature.BORDERS.with_scale(scale),
                   edgecolor=PAL["m_border"], linewidth=0.45, zorder=3)
    try:
        ax.add_feature(cfeature.STATES.with_scale(scale),
                       edgecolor=PAL["m_state"], linewidth=0.3, zorder=3)
    except Exception:
        pass   # states shapefile unavailable at this scale -- cosmetic only
    ax.gridlines(draw_labels=False, xlocs=range(-180, 181, 10),
                 ylocs=range(-90, 91, 10), color=PAL["m_grid"],
                 linewidth=0.35, linestyle=(0, (2, 4)), zorder=4)

    os.makedirs(os.path.dirname(png_path), exist_ok=True)
    fig.savefig(png_path, dpi=dpi, facecolor=fig.get_facecolor())
    plt.close(fig)


def _ensure_basemap_png(path, extent, ppd):
    """Render the basemap PNG to `path` if it isn't cached yet, and return the
    path. Pure file/matplotlib/cartopy work — NO Qt — so it is safe to call
    from a worker thread (the first render of a given extent can trigger a
    cartopy Natural Earth shapefile download over the network, which must never
    block the GUI thread)."""
    if not os.path.exists(path):
        _render_basemap(path, extent, ppd)
    return path


def basemap_pixmap(extent, ppd):
    return QPixmap(_ensure_basemap_png(_basemap_path(extent, ppd), extent, ppd))


# ---------------------------------------------------------------------------
# Scene items
# ---------------------------------------------------------------------------
class SectorBoxItem(QGraphicsRectItem):
    """One clickable/hoverable sector box. Smaller boxes ride higher zValues so
    the topmost hover target is always the tightest sector under the cursor
    (COD behavior); right-click reaches the buried larger ones."""

    def __init__(self, key, label, extent, rect, owner, dashed=False):
        super().__init__(rect)
        self.key, self.label, self.extent, self.owner = key, label, extent, owner
        area = max(1e-6, (extent[1] - extent[0]) * (extent[3] - extent[2]))
        self.setZValue(1e6 / area)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{label}\n{fmt_extent(extent)}")
        p = QColor(PAL["cyan"]); p.setAlpha(185)
        self._pen_idle = QPen(p)
        self._pen_idle.setWidthF(1.2)
        self._pen_idle.setCosmetic(True)
        if dashed:   # sub-sector / derived boxes read differently from official ones
            self._pen_idle.setStyle(Qt.PenStyle.DashLine)
        self._pen_hot = QPen(QColor(PAL["cyan_hi"]))
        self._pen_hot.setWidthF(2.6)
        self._pen_hot.setCosmetic(True)
        c = QColor(PAL["cyan"]); c.setAlpha(11)
        self._brush_idle = QBrush(c)
        h = QColor(PAL["cyan_hi"]); h.setAlpha(70)
        self._brush_hot = QBrush(h)
        self.set_hot(False)

    def set_hot(self, hot):
        self.setPen(self._pen_hot if hot else self._pen_idle)
        self.setBrush(self._brush_hot if hot else self._brush_idle)

    def hoverEnterEvent(self, ev):
        self.set_hot(True)
        self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False)
        self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.owner.on_pick(self.key, self.label)
        else:
            super().mousePressEvent(ev)

    def readout_text(self):
        return f"{self.label}   —   {fmt_extent(self.extent)}"


class StationDotItem(QGraphicsEllipseItem):
    """A point site (sounding station): constant-size dot + code tag that
    don't scale with zoom, hover ring, click to pick.

    `secondary` draws the quieter variant used for the ~1300 forecast-only
    BUFKIT sites: a smaller, dimmer dot whose tag stays hidden until the view
    is zoomed in far enough for the labels not to collide."""

    R = 4.0
    R_SECONDARY = 2.6

    def __init__(self, code, city, icao, lat, lon, pos, owner,
                 secondary=False):
        r = self.R_SECONDARY if secondary else self.R
        super().__init__(-r, -r, 2 * r, 2 * r)
        self.r = r
        self.secondary = secondary
        self.key, self.label, self.owner = code, code, owner
        self.city, self.icao, self.lat, self.lon = city, icao, lat, lon
        self.setPos(pos)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.setZValue(4e6 if secondary else 5e6)   # above every sector box
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{code} — {city} ({icao})")
        p = QColor(PAL["cyan"]); p.setAlpha(120 if secondary else 220)
        self._pen_idle = QPen(p); self._pen_idle.setWidthF(1.0 if secondary else 1.2)
        self._pen_hot = QPen(QColor(PAL["cyan_hi"])); self._pen_hot.setWidthF(2.2)
        c = QColor(PAL["cyan"]); c.setAlpha(60 if secondary else 110)
        self._brush_idle = QBrush(c)
        self._brush_hot = QBrush(QColor(PAL["cyan_hi"]))
        self._tag = QGraphicsSimpleTextItem(code, self)
        f = QFont(); f.setPointSizeF(7.5); self._tag.setFont(f)
        self._tag.setPos(r + 2, -r - 3)
        self._tag.setVisible(not secondary)
        self.set_hot(False)

    def set_tag_visible(self, on):
        """Show/hide the code label — the zoom-declutter for dense networks.
        A hovered dot always keeps its label."""
        self._tag.setVisible(bool(on))

    def set_hot(self, hot):
        self.setPen(self._pen_hot if hot else self._pen_idle)
        self.setBrush(self._brush_hot if hot else self._brush_idle)
        if self.secondary:
            self.setZValue(6e6 if hot else 4e6)
            if hot:
                self._tag.setVisible(True)
            elif not getattr(self.owner, "_tags_on", True):
                self._tag.setVisible(False)
        self._tag.setBrush(QBrush(QColor(
            PAL["cyan_hi"] if hot else PAL["muted"])))

    def hoverEnterEvent(self, ev):
        self.set_hot(True)
        self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False)
        self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.owner.on_pick(self.key, self.label)
        else:
            super().mousePressEvent(ev)

    def readout_text(self):
        ns = "S" if self.lat < 0 else "N"
        ew = "W" if self.lon < 0 else "E"
        return (f"{self.key} — {self.city} ({self.icao})   ·   "
                f"{abs(self.lat):.2f}°{ns} {abs(self.lon):.2f}°{ew}")


class MesoFootprintItem(QGraphicsPolygonItem):
    """Live mesoscale-floater footprint: the actual (tilted, off-nadir) meso
    scan box drawn from its true corner lon/lats. Amber + dashed so it reads as
    a moving target next to the fixed cyan sectors. Click picks the sector."""

    def __init__(self, key, label, center, valid, poly_pts, owner):
        super().__init__(QPolygonF(poly_pts))
        self.key, self.label, self.owner = key, label, owner
        self.center, self.valid = center, valid
        self.setZValue(4e6)          # above sector boxes, below station dots
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        clat, clon = center
        self.setToolTip(f"{label} (live)\ncenter {abs(clat):.1f}°"
                        f"{'S' if clat < 0 else 'N'} {abs(clon):.1f}°"
                        f"{'W' if clon < 0 else 'E'}  ·  valid {valid}")
        p = QColor(PAL["amber"]); p.setAlpha(230)
        self._pen_idle = QPen(p); self._pen_idle.setWidthF(1.8)
        self._pen_idle.setCosmetic(True)
        self._pen_idle.setStyle(Qt.PenStyle.DashLine)
        self._pen_hot = QPen(QColor(PAL["amber_hi"])); self._pen_hot.setWidthF(2.8)
        self._pen_hot.setCosmetic(True)
        c = QColor(PAL["amber"]); c.setAlpha(45)
        self._brush_idle = QBrush(c)
        h = QColor(PAL["amber_hi"]); h.setAlpha(90)
        self._brush_hot = QBrush(h)
        # constant-size tag at the footprint's first corner
        self._tag = QGraphicsSimpleTextItem(
            f"{'M1' if key.endswith('1') else 'M2'} · {valid}", self)
        self._tag.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        f = QFont(); f.setPointSizeF(8.0); f.setBold(True); self._tag.setFont(f)
        self._tag.setPos(poly_pts[3])       # NW corner
        self.set_hot(False)

    def set_hot(self, hot):
        self.setPen(self._pen_hot if hot else self._pen_idle)
        self.setBrush(self._brush_hot if hot else self._brush_idle)
        self._tag.setBrush(QBrush(QColor(
            PAL["amber_hi"] if hot else PAL["amber"])))

    def hoverEnterEvent(self, ev):
        self.set_hot(True); self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False); self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.owner.on_pick(self.key, self.label)
        else:
            super().mousePressEvent(ev)

    def readout_text(self):
        clat, clon = self.center
        return (f"{self.label} (live)   —   center {abs(clat):.2f}°"
                f"{'S' if clat < 0 else 'N'} {abs(clon):.2f}°"
                f"{'W' if clon < 0 else 'E'}   ·   valid {self.valid}")


class _MesoSignals(QObject):
    """Carries the off-thread live-meso fetch result back to the GUI thread."""
    ready = pyqtSignal(str, object)


class _PreviewSignals(QObject):
    """Carries the off-thread live-imagery preview back to the GUI thread.
    Payload: (QImage-or-None, caption, token) -- the token lets the handler
    drop results from a fetch the user has already navigated away from."""
    ready = pyqtSignal(object, str, int)


class _BasemapSignals(QObject):
    """Carries the off-thread basemap-render result back to the GUI thread.
    `ready` payload is the rendered PNG path; `failed` carries an error string."""
    ready = pyqtSignal(str)
    failed = pyqtSignal(str)


def fmt_extent(e):
    def lon(v): return f"{abs(v):g}°{'W' if v < 0 else 'E'}"
    def lat(v): return f"{abs(v):g}°{'S' if v < 0 else 'N'}"
    return f"{lon(e[0])}–{lon(e[1])}, {lat(e[2])}–{lat(e[3])}"


class MapPanel:
    """One basemap pixmap + its sector boxes placed in the shared scene.
    Owns the linear lon/lat -> scene-pixel transform for its extent."""

    def __init__(self, scene, owner, extent, boxes, ppd, origin=(0.0, 0.0),
                 title=None):
        self.extent, self.ppd = extent, ppd
        self.x0, self.y0 = origin
        self.scene = scene
        self.owner = owner
        self.pix = None
        self._loading = None
        self._loader = None
        # Set True when a rebuild supersedes this panel: an in-flight async
        # basemap render then no-ops instead of painting a stale-extent pixmap
        # or touching scene items that scene.clear() has already deleted.
        self._cancelled = False
        # Callers build MapPanel as a local and discard it once __init__
        # returns; with the async load below the panel must outlive that to
        # receive the render signal, so pin it to the owner dialog.
        if owner is not None:
            try:
                owner._live_map_panels.append(self)
            except AttributeError:
                owner._live_map_panels = [self]
        # Geometry is a pure function of extent+ppd (the PNG is rendered at
        # exactly `ppd` px/deg with zero margins), so panel size and every
        # pos_for()/rect_for() transform are known WITHOUT the pixmap. That lets
        # us place the dots/boxes and fit the view immediately and load only the
        # background image asynchronously — the first render of an extent can hit
        # a cartopy shapefile download, which used to freeze the GUI thread.
        lon0, lon1, lat0, lat1 = extent
        self.width = max(1, round((lon1 - lon0) * ppd))
        self.height = max(1, round((lat1 - lat0) * ppd))

        # Ocean-coloured placeholder so the scene has real bounds (fit_all works)
        # before the map paints in.
        self._bg = scene.addRect(
            QRectF(self.x0, self.y0, self.width, self.height),
            QPen(Qt.PenStyle.NoPen), QBrush(QColor(PAL["m_ocean"])))
        self._bg.setZValue(-1.1e9)

        frame = QGraphicsRectItem(QRectF(self.x0, self.y0,
                                         self.width, self.height))
        fpen = QPen(QColor(PAL["border"])); fpen.setCosmetic(True)
        frame.setPen(fpen)
        frame.setZValue(-1e8)
        scene.addItem(frame)
        if title:
            t = QGraphicsSimpleTextItem(title)
            t.setBrush(QBrush(QColor(PAL["muted"])))
            f = QFont(); f.setPointSizeF(9); t.setFont(f)
            t.setPos(self.x0 + 4, self.y0 + self.height + 4)
            scene.addItem(t)
        for key, (label, box) in boxes.items():
            scene.addItem(SectorBoxItem(key, label, box,
                                        self.rect_for(box), owner))

        path = _basemap_path(extent, ppd)
        if os.path.exists(path):
            # Warm cache (the common case, always true for a returning user):
            # load synchronously — it's a cheap local PNG read, no freeze.
            self._place_pixmap(path)
        else:
            # Cold cache: render off-thread so a shapefile download can't hang
            # the UI. A centred "Loading map…" note shows meanwhile.
            self._loading = QGraphicsSimpleTextItem("Loading map…")
            lf = QFont(); lf.setPointSizeF(11); self._loading.setFont(lf)
            self._loading.setBrush(QBrush(QColor(PAL["muted"])))
            self._center_loading()
            self._loading.setZValue(-1e7)
            scene.addItem(self._loading)
            self._loader = _BasemapSignals(owner if isinstance(owner, QObject)
                                           else None)
            self._loader.ready.connect(self._place_pixmap)
            self._loader.failed.connect(self._on_load_failed)
            loader, e2, p2 = self._loader, extent, ppd

            def _work():
                try:
                    _ensure_basemap_png(path, e2, p2)
                    loader.ready.emit(path)
                except Exception as exc:            # offline / cartopy / perms
                    # Log the REAL cause -- the on-screen fallback says "offline?"
                    # but a read-only cache dir or missing shapefile looks the same.
                    print(f"[sector_map] basemap render failed ({type(exc).__name__}): "
                          f"{exc}  (cache={CACHE_DIR})", file=sys.stderr)
                    loader.failed.emit(str(exc))
            threading.Thread(target=_work, daemon=True).start()

    def _center_loading(self):
        if self._loading is None:
            return
        br = self._loading.boundingRect()
        self._loading.setPos(self.x0 + self.width / 2 - br.width() / 2,
                             self.y0 + self.height / 2 - br.height() / 2)

    def _place_pixmap(self, path):
        """GUI-thread slot: turn the rendered PNG into the scene background.
        QPixmap must be built on the GUI thread, so this never runs in _work."""
        if self._cancelled:                # a later rebuild replaced this panel
            return
        pm = QPixmap(path)
        if pm.isNull():
            self._on_load_failed("empty basemap")
            return
        self.pix = self.scene.addPixmap(pm)
        self.pix.setPos(self.x0, self.y0)
        self.pix.setZValue(-1e9)           # above the bg placeholder, below all
        self.width, self.height = pm.width(), pm.height()
        if self._loading is not None:
            try:                           # scene.clear() may have deleted it
                self.scene.removeItem(self._loading)
            except RuntimeError:
                pass
            self._loading = None

    def _on_load_failed(self, _msg):
        # Leave the ocean placeholder up — every dot/box is still selectable,
        # the map just has no coastlines this session.
        if self._cancelled:
            return
        if self._loading is not None:
            try:
                self._loading.setText("Map background unavailable (offline?) — "
                                      "sites are still selectable")
                self._center_loading()
            except RuntimeError:
                pass

    def rect_for(self, e):
        lon0, lon1, lat0, lat1 = self.extent
        x = self.x0 + (e[0] - lon0) * self.ppd
        y = self.y0 + (lat1 - e[3]) * self.ppd
        return QRectF(x, y, (e[1] - e[0]) * self.ppd, (e[3] - e[2]) * self.ppd)

    def pos_for(self, lon, lat):
        return QPointF(self.x0 + (lon - self.extent[0]) * self.ppd,
                       self.y0 + (self.extent[3] - lat) * self.ppd)


class SectorMapView(QGraphicsView):
    """Fit-to-window view with wheel zoom, middle-drag pan, and a right-click
    menu listing every sector box under the cursor (smallest first)."""

    def __init__(self, scene, owner):
        super().__init__(scene)
        self.owner = owner
        self._panning = False
        self._pan_last = QPointF()
        self._fitted = False
        self._rubber = None          # shift-drag box (custom extents)
        self._rubber_a = QPointF()
        self.setRenderHints(self.renderHints())
        self.setBackgroundBrush(QBrush(QColor(PAL["inset"])))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setTransformationAnchor(
            QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def fit_all(self):
        r = self.scene().itemsBoundingRect().adjusted(-8, -8, 8, 8)
        self.fitInView(r, Qt.AspectRatioMode.KeepAspectRatio)
        self._fitted = True
        self._notify_zoom()

    def _notify_zoom(self):
        """Tell the owner the current magnification, for dialogs that thin out
        their labels when zoomed out (the Skew-T forecast-site map)."""
        cb = getattr(self.owner, "on_view_zoom", None)
        if cb:
            cb(self.transform().m11())

    def showEvent(self, ev):
        super().showEvent(ev)
        self.fit_all()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._fitted:
            self.fit_all()

    def wheelEvent(self, ev):
        self._fitted = False
        s = 1.18 if ev.angleDelta().y() > 0 else 1 / 1.18
        self.scale(s, s)
        self._notify_zoom()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_last = ev.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if (ev.button() == Qt.MouseButton.LeftButton
                and ev.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and getattr(self.owner, "allow_custom_drag", False)):
            self._rubber_a = self.mapToScene(ev.pos())
            self._rubber = QGraphicsRectItem(QRectF(self._rubber_a, self._rubber_a))
            pen = QPen(QColor(PAL["cyan_hi"])); pen.setWidthF(2.2)
            pen.setCosmetic(True)
            pen.setStyle(Qt.PenStyle.DashLine)
            self._rubber.setPen(pen)
            fill = QColor(PAL["cyan_hi"]); fill.setAlpha(45)
            self._rubber.setBrush(QBrush(fill))
            self._rubber.setZValue(1e12)
            self.scene().addItem(self._rubber)
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._rubber is not None:
            r = QRectF(self._rubber_a, self.mapToScene(ev.pos())).normalized()
            self._rubber.setRect(r)
            self.owner.on_drag_preview(r)
            return
        if self._panning:
            d = ev.position() - self._pan_last
            self._pan_last = ev.position()
            self._fitted = False
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - int(d.y()))
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._rubber is not None and ev.button() == Qt.MouseButton.LeftButton:
            rect = self._rubber.rect().normalized()
            self.scene().removeItem(self._rubber)
            self._rubber = None
            self.owner.on_drag_rect(rect)
            return
        if ev.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.unsetCursor()
            return
        super().mouseReleaseEvent(ev)

    def contextMenuEvent(self, ev):
        pos = self.mapToScene(ev.pos())
        hits = [it for it in self.scene().items(pos)
                if isinstance(it, SectorBoxItem)]
        if not hits:
            return
        hits.sort(key=lambda it: -it.zValue())    # smallest area first
        menu = QMenu(self)
        for it in hits:
            menu.addAction(it.label,
                           lambda k=it.key, l=it.label: self.owner.on_pick(k, l))
        menu.exec(ev.globalPos())


# ---------------------------------------------------------------------------
# Dialog core
# ---------------------------------------------------------------------------
_HINT = ("Hover a sector to light it up · click to select · right-click for "
         "overlapping sectors · wheel zooms, middle-drag pans")


class _BaseMapDialog(QDialog):
    """Shared chrome: readout bar, graphics view, side-sector column,
    generate-now checkbox. Subclasses fill the scene via _rebuild()."""

    def __init__(self, parent=None, title="Select sector"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.picked_key = None
        self.picked_label = None
        self.picked_extent = None     # set only by custom picks (quadrants/drawn)
        self.allow_custom_drag = False
        self._hint = _HINT
        self.resize(1180, 820)
        # Own background always (the GUI stylesheet doesn't cover QDialog);
        # standalone demo additionally needs basic widget chrome.
        base_css = f"QDialog {{ background:{PAL['bg']}; }}"
        if parent is None:
            base_css += (
                f"QLabel {{ color:{PAL['text']}; }}"
                f"QComboBox, QPushButton {{ background:{PAL['surface']}; "
                f"color:{PAL['text']}; border:1px solid {PAL['border']}; "
                f"border-radius:6px; padding:4px 10px; }}"
                f"QPushButton:hover {{ border-color:{PAL['cyan']}; }}"
                f"QCheckBox {{ color:{PAL['text']}; }}")
        self.setStyleSheet(base_css)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        self.top_row = QHBoxLayout()
        outer.addLayout(self.top_row)

        self.readout = QLabel(_HINT)
        self.readout.setStyleSheet(
            f"color:{PAL['cyan_hi']}; font-weight:bold; font-size:13px;")
        self.readout.setMinimumHeight(22)
        outer.addWidget(self.readout)

        mid = QHBoxLayout()
        mid.setSpacing(8)
        outer.addLayout(mid, stretch=1)
        self._mid = mid          # subclasses append the live-preview pane here

        self.scene = QGraphicsScene(self)
        self.view = SectorMapView(self.scene, self)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding,
                                QSizePolicy.Policy.Expanding)
        mid.addWidget(self.view, stretch=1)

        # Side column: whole-disk / floating sectors (no fixed geography).
        self.side_box = QVBoxLayout()
        self.side_box.setSpacing(4)
        side_wrap = QWidget()
        side_wrap.setLayout(self.side_box)
        self.side_scroll = QScrollArea()
        self.side_scroll.setWidget(side_wrap)
        self.side_scroll.setWidgetResizable(True)
        self.side_scroll.setFixedWidth(230)
        self.side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.side_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # keep the column on the dialog's dark background (the default
        # QScrollArea/viewport paint an opaque light base otherwise)
        self.side_scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }")
        mid.addWidget(self.side_scroll)

        bottom = QHBoxLayout()
        self.generate_chk = QCheckBox("Generate immediately on pick")
        self._preview_installed = False
        # Background workers poll this so they stop once the dialog is gone.
        self._alive = True
        self.generate_chk.setChecked(True)
        bottom.addWidget(self.generate_chk)
        bottom.addStretch(1)
        fit_b = QPushButton("⤢ Fit")
        fit_b.clicked.connect(self.view.fit_all)
        bottom.addWidget(fit_b)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        outer.addLayout(bottom)

    @property
    def generate_now(self):
        return self.generate_chk.isChecked()

    # -- callbacks from scene items -------------------------------------
    def on_hover(self, item):
        self.readout.setText(self._hint if item is None else item.readout_text())

    def on_pick(self, key, label):
        self.picked_key, self.picked_label = key, label
        self.accept()

    def on_pick_custom(self, extent, label):
        self.picked_extent = [round(v, 2) for v in extent]
        self.picked_key, self.picked_label = "__custom__", label
        self.accept()

    # shift-drag hooks (active only when allow_custom_drag is set)
    def on_drag_preview(self, scene_rect):
        pass

    def on_drag_rect(self, scene_rect):
        pass

    # -- helpers ----------------------------------------------------------
    def _clear_side(self):
        while self.side_box.count():
            w = self.side_box.takeAt(0).widget()
            if w:
                w.deleteLater()

    def _add_side_header(self, text):
        h = QLabel(text)
        h.setStyleSheet(f"color:{PAL['muted']}; font-weight:bold; "
                        f"font-size:11px; margin-top:4px;")
        self.side_box.addWidget(h)

    def _add_side_button(self, key, label):
        b = QPushButton(label)
        b.setStyleSheet("text-align:left; padding:4px 8px;")
        b.setToolTip(label)
        b._full_label = label
        fm = b.fontMetrics()
        b.setText(fm.elidedText(label, Qt.TextElideMode.ElideRight, 186))
        b.clicked.connect(lambda _c, k=key, l=label: self.on_pick(k, l))
        self.side_box.addWidget(b)
        if not hasattr(self, "_side_buttons"):
            self._side_buttons = {}
        self._side_buttons[key] = b
        return b

    @staticmethod
    def _auto_extent(boxes, pad=2.5):
        lons = [b[0] for _, b in boxes.values()] + [b[1] for _, b in boxes.values()]
        lats = [b[2] for _, b in boxes.values()] + [b[3] for _, b in boxes.values()]
        return [min(lons) - pad, max(lons) + pad,
                max(-85.0, min(lats) - pad), min(85.0, max(lats) + pad)]

    # -- live-imagery preview pane ---------------------------------------
    # A thumbnail of what the instrument is looking at RIGHT NOW, so the sector
    # is chosen against real weather instead of an empty basemap. Deliberately
    # ONE fetch per dialog open (per bird for satellite): both upstreams are
    # shared public services -- RainViewer publishes a hard request ceiling and
    # 429s past it -- so hover-driven refetching is not an option.
    _PREVIEW_W = 300

    def _install_preview(self, title="Current imagery"):
        """Add the preview column. Safe to call once, from a subclass __init__
        after the base chrome exists."""
        if self._preview_installed:
            return
        self._preview_installed = True
        self._preview_token = 0
        self._preview_sig = _PreviewSignals()
        self._preview_sig.ready.connect(self._on_preview_ready)

        wrap = QWidget()
        wrap.setFixedWidth(self._PREVIEW_W + 16)
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        head = QLabel(title)
        head.setStyleSheet(f"color:{PAL['muted']}; font-weight:bold; font-size:11px;")
        col.addWidget(head)

        self.preview_img = QLabel("")
        self.preview_img.setFixedWidth(self._PREVIEW_W)
        self.preview_img.setMinimumHeight(self._PREVIEW_W)
        self.preview_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img.setStyleSheet(
            f"background:{PAL['surface']}; border:1px solid {PAL['border']}; "
            f"border-radius:6px; color:{PAL['muted']};")
        col.addWidget(self.preview_img)

        self.preview_cap = QLabel("")
        self.preview_cap.setWordWrap(True)
        self.preview_cap.setStyleSheet(f"color:{PAL['muted']}; font-size:11px;")
        col.addWidget(self.preview_cap)
        col.addStretch(1)

        self._preview_wrap = wrap
        self._mid.addWidget(wrap)

    def _start_preview(self, worker, loading="Loading current imagery…"):
        """Run `worker()` off-thread; it returns (QImage|None, caption) or None.
        Results arriving after the next _start_preview call are discarded."""
        if not self._preview_installed:
            return
        self._preview_token += 1
        token = self._preview_token
        self.preview_img.setText(loading)
        self.preview_img.setPixmap(QPixmap())
        self.preview_cap.setText("")
        # Bind the signal object HERE, not inside the thread: by the time a slow
        # fetch returns the dialog may be gone, and touching self.* from the
        # worker would then race the Qt teardown.
        sig = self._preview_sig

        def _work():
            try:
                out = worker()
            except Exception as e:                       # never take the dialog down
                out = (None, f"Preview unavailable ({type(e).__name__}).")
            if not out:
                out = (None, "Preview unavailable.")
            img, cap = out
            try:
                sig.ready.emit(img, cap, token)
            except Exception:
                pass                                     # dialog already closed

        threading.Thread(target=_work, daemon=True).start()

    def closeEvent(self, ev):
        # Invalidate any in-flight fetch: a result landing after this is for a
        # dialog the user has already dismissed, and stop the pre-warm walk.
        self._preview_token = getattr(self, "_preview_token", 0) + 1
        self._alive = False
        super().closeEvent(ev)

    def _on_preview_ready(self, img, caption, token):
        if token != getattr(self, "_preview_token", -1):
            return                                       # stale fetch
        try:
            self.preview_img.isVisible()                 # touch: raises if deleted
        except RuntimeError:
            return
        if img is None:
            self.preview_img.setPixmap(QPixmap())
            self.preview_img.setText(caption or "Preview unavailable.")
            self.preview_cap.setText("")
            return
        pix = QPixmap.fromImage(img).scaled(
            self._PREVIEW_W, self._PREVIEW_W,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        self.preview_img.setText("")
        self.preview_img.setPixmap(pix)
        self.preview_cap.setText(caption or "")


def _preview_ppd(extent, target_px=320.0):
    """Pixels-per-degree that renders `extent` at roughly the preview pane's
    width. A fixed ppd cannot serve both: at 3 px/deg the 59-deg CONUS view is a
    sane 177 px wide, but a 12-deg sector collapses to 36 px and the pane shows
    a blurry upscale. Clamped so a tiny sector doesn't demand a huge basemap
    render (cost scales with ppd squared)."""
    span = max(float(extent[1]) - float(extent[0]), 0.5)
    return max(3.0, min(48.0, target_px / span))


def _composite_over_basemap(rgba, lon_c, lat_c, extent, ppd=3.0):
    """Lay a lon/lat-gridded RGBA overlay onto this module's themed basemap for
    the same extent, returning one RGB array -- bare radar echoes on a
    transparent field give no clue WHERE the storms are.

    The overlay grid is NOT the basemap grid: RainViewer tiles are Web
    Mercator, so their row spacing is non-linear in latitude while the cartopy
    basemap is plain equirectangular. Pasting one on the other would slide the
    echoes several degrees north/south across CONUS, so each basemap row/column
    is matched to its nearest source cell instead. Nearest-neighbour is right
    here: interpolating would smear the palette's category edges.

    Best-effort -- returns None on any failure so the caller can fall back to
    the bare overlay."""
    try:
        import numpy as _np
        from PIL import Image as _PILImage

        path = _ensure_basemap_png(_basemap_path(extent, ppd), extent, ppd)
        base = _PILImage.open(path).convert("RGBA")
        W, H = base.size
        lon0, lon1, lat0, lat1 = extent

        src_lon = _np.asarray(lon_c, dtype=float)
        src_lat = _np.asarray(lat_c, dtype=float)
        want_lon = _np.linspace(lon0, lon1, W)
        want_lat = _np.linspace(lat1, lat0, H)        # image row 0 = north

        def _nearest(src, want):
            flip = src[0] > src[-1]                   # tiles run north->south
            s = src[::-1] if flip else src
            i = _np.clip(_np.searchsorted(s, want), 0, len(s) - 1)
            i_lo = _np.clip(i - 1, 0, len(s) - 1)
            i = _np.where(_np.abs(s[i_lo] - want) < _np.abs(s[i] - want), i_lo, i)
            return (len(src) - 1 - i) if flip else i

        rows = _nearest(src_lat, want_lat)
        cols = _nearest(src_lon, want_lon)
        over = _np.asarray(rgba)[rows][:, cols]
        if over.ndim != 3 or over.shape[2] != 4:
            return None

        ov = _PILImage.fromarray(_np.ascontiguousarray(over.astype(_np.uint8)), "RGBA")
        return _np.asarray(_PILImage.alpha_composite(base, ov).convert("RGB"))
    except Exception:
        return None


def _qimage_from_array(arr):
    """(H,W,3) or (H,W,4) uint8 numpy array -> a self-owned QImage.

    .copy() is REQUIRED: QImage wraps the buffer without taking a reference, so
    without it the array is freed on return from the worker and the widget
    paints garbage (or segfaults)."""
    from PyQt6.QtGui import QImage
    import numpy as _np
    a = _np.ascontiguousarray(arr)
    if a.dtype != _np.uint8:
        a = a.astype(_np.uint8)
    h, w = a.shape[:2]
    if a.ndim == 3 and a.shape[2] == 4:
        fmt, stride = QImage.Format.Format_RGBA8888, 4 * w
    elif a.ndim == 3 and a.shape[2] == 3:
        fmt, stride = QImage.Format.Format_RGB888, 3 * w
    else:
        return None
    return QImage(a.tobytes(), w, h, stride, fmt).copy()


# ---------------------------------------------------------------------------
# Satellite picker
# ---------------------------------------------------------------------------
class SatSectorMapDialog(_BaseMapDialog):
    """Pick (bird, sector) on a map. `satellites` is the GUI's SATELLITES dict
    ({bird: {'pos':…, 'sectors': {label: key}}}); picked_bird/picked_label
    match the Bird/Sector combo texts so the GUI can setCurrentText() them."""

    def __init__(self, parent=None, satellites=None, current_bird=None):
        super().__init__(parent, "Select satellite sector on map")
        self.satellites = satellites or load_gui_satellites()
        self.extents = load_sat_extents()
        self.picked_bird = None

        self.top_row.addWidget(QLabel("Bird"))
        self.bird_combo = QComboBox()
        self.bird_combo.addItems(list(self.satellites.keys()))
        if current_bird in self.satellites:
            self.bird_combo.setCurrentText(current_bird)
        self.bird_combo.currentTextChanged.connect(lambda _t: self._rebuild())
        self.top_row.addWidget(self.bird_combo)
        self.pos_lbl = QLabel("")
        self.pos_lbl.setStyleSheet(f"color:{PAL['muted']};")
        self.top_row.addWidget(self.pos_lbl)
        self.top_row.addStretch(1)
        self._alive = True
        self._meso_sig = _MesoSignals()
        self._meso_sig.ready.connect(self._on_meso_ready)
        self._meso_token = 0          # bumped per rebuild to drop stale fetches
        self._geo_panel = None
        self._install_preview("CURRENT VIEW")
        self._rebuild()

    def on_pick(self, key, label):
        self.picked_bird = self.bird_combo.currentText()
        super().on_pick(key, label)

    def closeEvent(self, ev):
        self._alive = False
        super().closeEvent(ev)

    def _rebuild(self):
        bird = self.bird_combo.currentText()
        info = self.satellites.get(bird, {})
        self.pos_lbl.setText(f"⌖ {info.get('pos', '')}")
        self.scene.clear()
        self._clear_side()
        self._side_buttons = {}
        self._geo_panel = None
        self._meso_token += 1

        geo, side = {}, []
        for label, key in info.get("sectors", {}).items():
            box = self.extents.get(key)
            if box is not None and not _is_side_sector(key):
                geo[key] = (label, box)
            else:
                side.append((key, label))

        if geo:
            extent = self._auto_extent(geo)
            ppd = max(4.0, min(24.0, 1500.0 / (extent[1] - extent[0])))
            self._geo_panel = MapPanel(self.scene, self, extent, geo, ppd)
        else:
            note = QGraphicsSimpleTextItem(
                "No fixed-geography sectors for this bird —\n"
                "pick from the list on the right.")
            note.setBrush(QBrush(QColor(PAL["muted"])))
            f = QFont(); f.setPointSizeF(12); note.setFont(f)
            self.scene.addItem(note)

        # Which meso floaters does this bird carry? (east_meso1/2 or west_meso1/2)
        self._meso_labels = {key: label
                             for label, key in info.get("sectors", {}).items()
                             if "meso" in key and self.extents.get(key) is None}

        if side:
            self._add_side_header("FULL DISK / FLOATERS")
            for key, label in side:
                self._add_side_button(key, label)
        self.side_scroll.setVisible(bool(side))
        self.side_box.addStretch(1)
        self.view.fit_all()

        if self._meso_labels and self._geo_panel is not None:
            self._start_meso_fetch(bird)

        self._start_bird_preview(bird)

    # -- live full-disk preview for the selected bird ----------------------
    # SLIDER id per bird, matched on the bird's combo label. IODC is checked
    # BEFORE the generic Meteosat test, else "Meteosat-9 (IODC)" would fall
    # through to the 0-degree prime satellite.
    @staticmethod
    def _slider_id_for_bird(bird):
        b = (bird or "").lower()
        if "goes-19" in b or "goes19" in b or "east" in b:
            return "goes-19"
        if "goes-18" in b or "goes18" in b or "west" in b:
            return "goes-18"
        if "himawari" in b:
            return "himawari"
        if "iodc" in b or "meteosat-9" in b or "45.5" in b:
            return "meteosat-9"
        if "meteosat" in b:
            return "meteosat-0deg"
        return None

    def _start_bird_preview(self, bird):
        sat_id = self._slider_id_for_bird(bird)
        if sat_id is None:
            self._start_preview(lambda: (None, "No live preview for this bird."))
            return

        def _work():
            # zoom 0 = SLIDER's single lowest-res tile: one HTTP GET for a whole
            # disk, which is all a 300 px thumbnail can show anyway.
            import sat as _sat
            out = _sat.fetch_himawari_geocolor(zoom=0, slider_sat=sat_id,
                                               product="geocolor")
            if not out:
                return (None, "Live imagery unavailable right now.")
            arr, ts = out
            return (_qimage_from_array(arr), f"GeoColor · {ts}")

        self._start_preview(_work, loading=f"Loading {sat_id} full disk…")

    # -- live mesoscale-floater positions (fetched off-thread from S3) -----
    def _start_meso_fetch(self, bird):
        side = "east" if "east" in bird.lower() else \
               "west" if "west" in bird.lower() else None
        if side is None:
            return
        for key, btn in self._side_buttons.items():
            if "meso" in key:
                btn.setText(btn._full_label + "  · locating…")
        token = self._meso_token
        import threading

        def _work():
            try:
                import sat
                data = sat.live_meso_sectors(side)
            except Exception as e:          # network/S3/import failure -> silent
                data = {"_error": str(e)}
            if self._alive:
                self._meso_sig.ready.emit(f"{bird}\x00{token}", data)

        threading.Thread(target=_work, daemon=True).start()

    def _on_meso_ready(self, tagged, data):
        if not self._alive:
            return
        bird, _, tok = tagged.partition("\x00")
        if int(tok) != self._meso_token or self._geo_panel is None:
            return                          # a newer rebuild superseded this
        panel = self._geo_panel
        pe = panel.extent
        drew = False
        for mkey in ("meso1", "meso2"):
            region = f"{'east' if 'east' in bird.lower() else 'west'}_{mkey}"
            label = self._meso_labels.get(region)
            btn = self._side_buttons.get(region)
            info = (data or {}).get(mkey)
            if not info or not info.get("available"):
                # Still selectable — sat.py will grab whatever the latest meso
                # frame is; we just can't preview a box that isn't scanning now.
                if btn is not None:
                    btn.setText(btn._full_label + "  · (not running now)")
                continue
            clat, clon = info["center"]
            valid = info.get("valid", "")
            if btn is not None:
                ns = "S" if clat < 0 else "N"; ew = "W" if clon < 0 else "E"
                btn.setText(f"{btn._full_label} · {abs(clat):.1f}{ns} "
                            f"{abs(clon):.1f}{ew} ({valid})")
            # draw the true footprint when it falls on the visible basemap
            corners = info.get("corners") or []
            in_view = (pe[0] - 1 <= clon <= pe[1] + 1
                       and pe[2] - 1 <= clat <= pe[3] + 1)
            if label and in_view and len(corners) == 4:
                pts = [panel.pos_for(lo, la) for lo, la in corners]
                self.scene.addItem(
                    MesoFootprintItem(region, label, (clat, clon),
                                      valid, pts, self))
                drew = True
        # A footprint can reach past the basemap edge (off-nadir mesos tilt into
        # Canada); refit so it's fully visible — but only if the user hasn't
        # already zoomed/panned during the fetch.
        if drew and getattr(self.view, "_fitted", False):
            self.view.fit_all()


# ---------------------------------------------------------------------------
# Radar (MRMS) picker
# ---------------------------------------------------------------------------
_RADAR_LABELS = {
    "conus": "CONUS", "chase": "Chase Alley (C. Plains)",
    "nw": "Pacific Northwest", "sw": "Southwest", "gb": "Great Basin",
    "nplains": "Northern Plains", "cplains": "Central Plains",
    "splains": "Southern Plains", "mw": "Midwest", "gl": "Great Lakes",
    "ne": "Northeast", "ec": "East Central", "se": "Southeast",
    "north_ga_al": "North GA + North AL",
    "alaska": "Alaska", "hawaii": "Hawaii", "pr": "Puerto Rico / USVI",
    "guam": "Guam / Marianas",
    "ak_southcentral": "AK Southcentral (Anchorage)",
    "ak_interior":     "AK Interior (Fairbanks)",
    "ak_southeast":    "AK Southeast (Juneau/Sitka)",
    "ak_southwest":    "AK Southwest (Bethel)",
    "ak_west":         "AK West (Nome)",
}


# City gazetteer for labeling sub-sector cells by the town they sit over (not the
# parent SPC sector, which — because the SPC sectors overlap heavily — can be
# geographically wrong, e.g. a Midwest-sector cell sitting over Georgia). Lazily
# pulled from sat.py's population-ranked list on first use, then cached.
_CITY_GAZ = None


def _city_gazetteer():
    """[(name, lat, lon, pop, state), ...] from sat.py, or [] if unavailable
    (caller then falls back to center coordinates)."""
    global _CITY_GAZ
    if _CITY_GAZ is None:
        try:
            import sat
            _CITY_GAZ = [(d["name"], d["lat"], d["lon"], d.get("pop", 0),
                          d.get("st", "")) for d in sat.cities]
        except Exception:
            _CITY_GAZ = []
    return _CITY_GAZ


class RadarMapDialog(_BaseMapDialog):
    """Pick an MRMS region: CONUS map with the SPC sector boxes + chase alley,
    and the OCONUS domains (Alaska/Hawaii/PR/Guam) as COD-style insets below.
    picked_key is the radar_mrms.py region key (== the GUI combo text) — OR,
    for the quadrant sub-sectors and shift-drawn boxes, picked_key is
    '__custom__' and picked_extent carries the box (radar_mrms.py --extent)."""

    def __init__(self, parent=None):
        super().__init__(parent, "Select radar region on map")
        self.allow_custom_drag = True
        self._hint = ("Hover a sector · click to select · right-click for "
                      "overlapping sectors · SHIFT-drag draws a custom box · "
                      "wheel zooms, middle-drag pans")
        self.readout.setText(self._hint)
        regions = load_radar_regions()
        self.top_row.addWidget(QLabel("NOAA MRMS mosaics — CONUS + OCONUS domains"))
        # Subdivision level: each SPC sector can split into an N×N grid of
        # overlapping (dashed) sub-sector boxes. Finer grid = smaller / more
        # zoomed localized views. Off by default (matches the old unchecked box).
        self._GRID_LEVELS = [
            ("off",         None),
            ("2×2 quarters", (2, 2)),
            ("3×3 grid",    (3, 3)),
            ("4×4 grid",    (4, 4)),
        ]
        self.grid_combo = QComboBox()
        for text, _dims in self._GRID_LEVELS:
            self.grid_combo.addItem(text)
        self.grid_combo.setToolTip(
            "Split each SPC sector into an N×N grid of overlapping (dashed) "
            "sub-sector boxes for localized views — finer = smaller / more zoomed")
        self.grid_combo.currentIndexChanged.connect(self._on_grid_change)
        self.top_row.addWidget(QLabel("Sub-sectors:"))
        self.top_row.addWidget(self.grid_combo)
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)
        self._quad_items, self._quads = [], {}

        conus_boxes, insets = {}, []
        for key, spec in regions.items():
            *box, domain = spec
            label = _RADAR_LABELS.get(key, key)
            if domain:                          # OCONUS -> its own inset panel
                insets.append((key, label, list(box)))
            elif key == "conus":                # the main panel frame itself
                self._conus_extent = list(box)
            else:
                conus_boxes[key] = (label, list(box))

        extent = [self._conus_extent[0] - 2, self._conus_extent[1] + 2,
                  self._conus_extent[2] - 2, self._conus_extent[3] + 2]
        # CONUS itself is a pickable box too (the full mosaic).
        conus_boxes["conus"] = ("CONUS", self._conus_extent)
        # SPC parents feed the quadrant toggle (not chase/conus).
        self._spc_boxes = {k: v for k, v in conus_boxes.items()
                           if k not in ("conus", "chase")}
        ppd = 1500.0 / (extent[1] - extent[0])
        self._main = MapPanel(self.scene, self, extent, conus_boxes, ppd)

        # Nest sub-sectors inside their parent panel rather than giving each one
        # its own inset: the five Alaska ak_* boxes all sit inside the alaska
        # mosaic, and as separate panels they'd swamp the OCONUS row. Detected
        # geometrically (strictly-inside + smaller), so any future hi_*/pr_*
        # split nests itself without touching this code.
        def _inside(a, b):
            return (a[0] >= b[0] and a[1] <= b[1] and a[2] >= b[2] and a[3] <= b[3]
                    and (a[1] - a[0]) < (b[1] - b[0]))

        parents, children = [], {}
        for key, label, box in insets:
            host = next((k for k, _l, b in insets if k != key and _inside(box, b)), None)
            if host:
                children.setdefault(host, []).append((key, label, box))
            else:
                parents.append((key, label, box))

        x, y = 0.0, self._main.height + 26.0
        for key, label, box in parents:
            ippd = 240.0 / max(box[1] - box[0], 3.0)
            boxes = {key: (label, box)}
            for ckey, clabel, cbox in children.get(key, []):
                boxes[ckey] = (clabel, cbox)
            panel = MapPanel(self.scene, self, box, boxes, ippd, origin=(x, y),
                             title=label)
            x += panel.width + 18.0
        self.view.fit_all()

        self._install_preview("CURRENT ECHOES")
        self._start_radar_preview()
        self._prewarm_oconus_grids(parents)

    def _prewarm_oconus_grids(self, parents):
        """Fetch the OCONUS mosaics in the background at dialog open.

        Without this the FIRST hover on an Alaska/Hawaii/PR/Guam box costs ~7 s
        (a RainViewer fetch plus a cold cartopy basemap) before anything shows.
        They're only a handful of tiles each, they're bounded by the same
        _MAX_EXTRA_GRIDS cap, and _grid_for dedupes -- so by the time the cursor
        reaches one it's usually already cached. Serial on one daemon thread so
        it never competes with the CONUS preview the user is waiting on.

        PARENT extents only. The ak_* sub-sectors all sit inside the alaska
        mosaic, so warming that one covers every one of them -- feeding the full
        inset list here instead burns the cap on Alaska's children and leaves
        Hawaii, PR and Guam cold."""
        boxes = [list(b) for _k, _l, b in parents]
        if not boxes:
            return

        def _work():
            for box in boxes[:self._MAX_EXTRA_GRIDS]:
                if not self._alive:
                    return
                try:
                    self._grid_for(box)
                except Exception:
                    pass                # best-effort warmth, never fatal

        threading.Thread(target=_work, daemon=True).start()

    def _start_radar_preview(self):
        """One low-zoom RainViewer mosaic over CONUS, so the region is picked
        against where the echoes actually are.

        RainViewer, not MRMS: the MRMS path renders from GRIB (a multi-second
        download + decode per region), which is far too heavy to run on dialog
        open. RainViewer already backs radar_world.py and serves a pre-rendered
        tile mosaic. ONE fetch per open -- the service publishes a request
        ceiling and 429s past it, so this must not follow the cursor. Hovering a
        sector re-crops the grid cached here, with no further network."""
        extent = list(getattr(self, "_conus_extent", [-125, -66, 24, 50]))
        self._rv_cache = None
        self._rv_extra = []
        self._rv_lock = threading.Lock()

        def ts_of(frame):
            import datetime as _dt
            return _dt.datetime.fromtimestamp(
                frame.get("time", 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

        def _work():
            import numpy as _np
            import radar_world as _rw
            man = _rw.fetch_manifest()
            host = man.get("host", "")
            frames = ((man.get("radar") or {}).get("past") or [])
            if not host or not frames:
                return (None, "RainViewer returned no recent frames.")
            last = frames[-1]
            # zoom 4, not 3: 8 tiles instead of 4 (still trivial against the
            # request ceiling) but 35 px/deg instead of 17, which is what makes
            # the per-sector crops legible -- a 7-deg sector lands at ~245 px,
            # filling the pane. The decoded grid is cached so hovering a sector
            # re-crops LOCALLY and never touches the network again.
            lon_c, lat_c, rgba = _rw._stitch_tiles(host, last["path"], extent, 4)
            self._rv_cache = (lon_c, lat_c, rgba, ts_of(last))
            ts = ts_of(last)
            comp = _composite_over_basemap(rgba, lon_c, lat_c, extent,
                                           ppd=_preview_ppd(extent))
            return (_qimage_from_array(comp if comp is not None else rgba),
                    f"RainViewer composite · {ts}\nPreview only — picking a "
                    f"region renders the full NOAA MRMS mosaic.")

        self._start_preview(_work, loading="Loading current echoes…")

    # -- per-sector preview on hover -------------------------------------
    # Cropped from the mosaic _start_radar_preview already cached, so this is
    # pure local work: no RainViewer request follows the cursor. Debounced so a
    # sweep across the map doesn't queue a basemap render per box it grazes.
    _HOVER_DEBOUNCE_MS = 350

    def on_hover(self, item):
        super().on_hover(item)
        if not getattr(self, "_preview_installed", False):
            return
        t = getattr(self, "_hover_timer", None)
        if t is not None:
            t.stop()
        key = getattr(item, "key", None)
        extent = getattr(item, "extent", None)
        label = getattr(item, "label", "")
        if extent is None or getattr(self, "_rv_cache", None) is None:
            return
        if key == getattr(self, "_preview_key", None):
            return                      # already showing this one
        from PyQt6.QtCore import QTimer
        t = QTimer(self)
        t.setSingleShot(True)
        t.timeout.connect(lambda: self._show_sector_preview(key, label, list(extent)))
        t.start(self._HOVER_DEBOUNCE_MS)
        self._hover_timer = t

    def _show_sector_preview(self, key, label, extent):
        cache = getattr(self, "_rv_cache", None)
        if cache is None:
            return
        lon_c, lat_c, rgba, ts = cache
        self._preview_key = key

        def _work():
            import numpy as _np
            lo = _np.asarray(lon_c, dtype=float)
            la = _np.asarray(lat_c, dtype=float)
            W, E, S, N = extent
            jx = _np.where((lo >= W) & (lo <= E))[0]
            iy = _np.where((la >= S) & (la <= N))[0]
            _lo, _la, _rgba, _ts = lo, la, rgba, ts
            if jx.size < 4 or iy.size < 4:
                # Outside the cached grid -- an OCONUS inset (Alaska, Hawaii,
                # PR, Guam) sits far from the CONUS fetch. RainViewer IS global,
                # so fetch that box once and keep it. Bounded on purpose: one
                # fetch per distinct area, at most _MAX_EXTRA_GRIDS per dialog,
                # and only after the cursor has settled -- this must never turn
                # into a request per hover.
                got = self._grid_for(extent)
                if got is None:
                    return (None, f"{label}\nLive echoes unavailable here.")
                _lo, _la, _rgba, _ts = got
                jx = _np.where((_lo >= W) & (_lo <= E))[0]
                iy = _np.where((_la >= S) & (_la <= N))[0]
                if jx.size < 4 or iy.size < 4:
                    return (None, f"{label}\nLive echoes unavailable here.")
            sub = _np.asarray(_rgba)[iy.min():iy.max() + 1, jx.min():jx.max() + 1]
            comp = _composite_over_basemap(sub, _lo[jx.min():jx.max() + 1],
                                           _la[iy.min():iy.max() + 1], extent,
                                           ppd=_preview_ppd(extent))
            img = _qimage_from_array(comp if comp is not None else sub)
            return (img, f"{label}\nRainViewer · {_ts}")

        self._start_preview(_work, loading=f"Cropping {label}…")

    _MAX_EXTRA_GRIDS = 5        # OCONUS domains: alaska / hawaii / pr / guam

    def _grid_for(self, extent):
        """Mosaic covering `extent`, fetched once and reused. Runs on the
        preview worker thread, never on the GUI thread. Returns
        (lon, lat, rgba, ts) or None."""
        import numpy as _np
        pad = 0.5
        W, E, S, N = extent
        lock = getattr(self, "_rv_lock", None)

        def _hit():
            for (lo, la, rgba, ts) in list(getattr(self, "_rv_extra", [])):
                if (lo.min() <= W + pad and lo.max() >= E - pad
                        and la.min() <= S + pad and la.max() >= N - pad):
                    return (lo, la, rgba, ts)
            return None

        # The pre-warm thread and a hover worker can both land here, so the
        # check-then-append is guarded: without it two threads racing on the
        # same domain both fetch, and the cap is enforced against a stale count.
        if lock is not None:
            with lock:
                got = _hit()
                if got is not None:
                    return got
                if len(getattr(self, "_rv_extra", [])) >= self._MAX_EXTRA_GRIDS:
                    return None
        else:
            got = _hit()
            if got is not None:
                return got
            if len(getattr(self, "_rv_extra", [])) >= self._MAX_EXTRA_GRIDS:
                return None
        try:
            import radar_world as _rw
            man = _rw.fetch_manifest()
            host = man.get("host", "")
            frames = ((man.get("radar") or {}).get("past") or [])
            if not host or not frames:
                return None
            last = frames[-1]
            box = [W - 1.0, E + 1.0, max(-84.0, S - 1.0), min(84.0, N + 1.0)]
            lo, la, rgba = _rw._stitch_tiles(host, last["path"], box, 4)
            import datetime as _dt
            ts = _dt.datetime.fromtimestamp(
                last.get("time", 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            got = (_np.asarray(lo, dtype=float), _np.asarray(la, dtype=float), rgba, ts)
            if lock is not None:
                with lock:
                    if _hit() is None:
                        self._rv_extra.append(got)
            else:
                self._rv_extra.append(got)
            return got
        except Exception:
            return None

    # -- SPC sub-sector grid (dashed N×N boxes, cells overlap ~10%) -------
    def _on_grid_change(self, idx):
        dims = self._GRID_LEVELS[idx][1] if 0 <= idx < len(self._GRID_LEVELS) else None
        self._set_subgrid(dims)

    @staticmethod
    def _cell_name(r, c, rows, cols):
        """Grid-coordinate slug for cell (r, c), r=0 the NORTH row, c=0 the WEST
        column. Used only to build a UNIQUE per-parent key (the visible label
        comes from _cell_label). 2×2/3×3 get compass slugs; larger use r#c#."""
        if (rows, cols) == (2, 2):
            return (("NW", "NE"), ("SW", "SE"))[r][c]
        if (rows, cols) == (3, 3):
            return (("NW", "N", "NE"), ("W", "C", "E"), ("SW", "S", "SE"))[r][c]
        return f"r{r + 1}c{c + 1}"

    @staticmethod
    def _cell_label(box):
        """Name a sub-sector cell by WHERE it is, not which parent SPC sector
        spawned it: the most prominent city inside the box, else the nearest city
        to its center, else the center coordinates. Fixes overlapping cells
        reading by a far-off parent name (a Midwest cell over Georgia → 'Atlanta,
        GA')."""
        lon0, lon1, lat0, lat1 = box
        clat, clon = (lat0 + lat1) / 2, (lon0 + lon1) / 2
        gaz = _city_gazetteer()
        if gaz:
            inside = [t for t in gaz if lon0 <= t[2] <= lon1 and lat0 <= t[1] <= lat1]
            if inside:
                n, _la, _lo, _p, st = max(inside, key=lambda t: t[3])
                return f"{n}, {st}" if st else n
            n, _la, _lo, _p, st = min(
                gaz, key=lambda t: (t[1] - clat) ** 2 + (t[2] - clon) ** 2)
            return f"near {n}, {st}" if st else f"near {n}"
        return (f"{abs(clat):.1f}°{'N' if clat >= 0 else 'S'} "
                f"{abs(clon):.1f}°{'W' if clon < 0 else 'E'}")

    def _set_subgrid(self, dims):
        for it in self._quad_items:
            self.scene.removeItem(it)
        self._quad_items, self._quads = [], {}
        if not dims:
            return
        rows, cols = dims
        ov = 0.10                                   # neighbor overlap = 10% of a cell
        for pkey, (plabel, box) in self._spc_boxes.items():
            lon0, lon1, lat0, lat1 = box
            cw = (lon1 - lon0) / cols
            ch = (lat1 - lat0) / rows
            for r in range(rows):                   # r=0 -> northern row (lat1 side)
                for c in range(cols):               # c=0 -> western column (lon0 side)
                    clon0 = lon0 + c * cw - (cw * ov if c > 0 else 0)
                    clon1 = lon0 + (c + 1) * cw + (cw * ov if c < cols - 1 else 0)
                    clat1 = lat1 - r * ch + (ch * ov if r > 0 else 0)
                    clat0 = lat1 - (r + 1) * ch - (ch * ov if r < rows - 1 else 0)
                    qbox = [max(clon0, lon0), min(clon1, lon1),
                            max(clat0, lat0), min(clat1, lat1)]
                    cname = self._cell_name(r, c, rows, cols)
                    key = f"q:{pkey}:{cname.lower()}"   # unique per parent+cell
                    label = self._cell_label(qbox)      # named by WHERE it sits
                    self._quads[key] = qbox
                    item = SectorBoxItem(key, label, qbox,
                                         self._main.rect_for(qbox), self,
                                         dashed=True)
                    self.scene.addItem(item)
                    self._quad_items.append(item)

    def on_pick(self, key, label):
        if key.startswith("q:"):
            self.on_pick_custom(self._quads[key], label)
        else:
            super().on_pick(key, label)

    # -- shift-drag: scene rect -> lon/lat box on the CONUS panel ---------
    def _rect_to_extent(self, r):
        p = self._main
        e = p.extent
        lon0 = e[0] + (r.left() - p.x0) / p.ppd
        lon1 = e[0] + (r.right() - p.x0) / p.ppd
        lat1 = e[3] - (r.top() - p.y0) / p.ppd
        lat0 = e[3] - (r.bottom() - p.y0) / p.ppd
        return [max(lon0, e[0]), min(lon1, e[1]),
                max(lat0, e[2]), min(lat1, e[3])]

    def on_drag_preview(self, r):
        b = self._rect_to_extent(r)
        self.readout.setText(f"Custom box   —   {fmt_extent(b)}")

    def on_drag_rect(self, r):
        b = self._rect_to_extent(r)
        if (b[1] - b[0]) < 1.2 or (b[3] - b[2]) < 1.2:
            self.readout.setText(
                "Custom box too small (needs ≥1.2°) — " + self._hint)
            return
        self.on_pick_custom(b, "Custom box")


# ---------------------------------------------------------------------------
# Skew-T sounding-site picker
# ---------------------------------------------------------------------------
class StationMapDialog(_BaseMapDialog):
    """Pick a Skew-T sounding site (COD sounding-page style): every station in
    skewt.py STATIONS as a hoverable dot with its code tag; non-CONUS sites go
    to the side list. picked_key is the station code the GUI's ICAO box takes.

    `mode` gates how much of the network is on offer, matching the GUI's
    Skew-T type combo. "observed" shows only the radiosonde sites — the ones
    that can actually answer an observed request. "forecast" adds the ~1300
    forecast-only BUFKIT sites from skewt_fcst_sites.py (dimmer, smaller dots),
    framed by a region combo since they don't fit one useful view."""

    def __init__(self, parent=None, mode="observed"):
        super().__init__(parent, "Select Skew-T sounding site on map")
        self.mode = "forecast" if str(mode).lower().startswith("f") else "observed"
        self._hint = ("Hover a site for its station · click to select · "
                      "wheel zooms (dots stay put), middle-drag pans")
        self.readout.setText(self._hint)
        self.generate_chk.setText("Plot immediately on pick")
        self._obs = load_skewt_stations()
        self._tags_on = True
        self._tag_scale_min = None     # zoom (px/deg) at which tags appear
        self._dots = []

        if self.mode == "observed":
            self.top_row.addWidget(
                QLabel("Skew-T sounding sites — skewt.py station list"))
            self.top_row.addStretch(1)
            self._build_observed()
            return

        try:
            self._fcst, self._regions = load_skewt_fcst_sites()
        except Exception as e:                              # noqa: BLE001
            print(f"[sector_map] forecast sites unavailable: {e}")
            self._fcst, self._regions = {}, {}
        # Observed sites are forecast sites too (BUFKIT profiles exist for the
        # RAOB network), so they stay on the map — just brighter and tagged.
        self._all = dict(self._fcst)
        self._all.update(self._obs)

        self.top_row.addWidget(QLabel("Forecast sounding sites — region"))
        self.region_combo = QComboBox()
        self.region_combo.addItems(list(self._regions.keys()) or ["CONUS"])
        self.region_combo.currentTextChanged.connect(lambda _t: self._rebuild())
        self.top_row.addWidget(self.region_combo)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet(f"color:{PAL['muted']};")
        self.top_row.addWidget(self.count_lbl)
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)
        self._rebuild()

    # -- observed: the small hand-curated network, one fixed frame -----------
    def _build_observed(self):
        conus, side = {}, []
        for code, (lat, lon, city, icao) in sorted(self._obs.items()):
            if -130 <= lon <= -60 and 20 <= lat <= 55:
                conus[code] = (lat, lon, city, icao)
            else:
                side.append((code, f"{code} — {city}"))

        lons = [v[1] for v in conus.values()]
        lats = [v[0] for v in conus.values()]
        extent = [min(lons) - 3, max(lons) + 3, min(lats) - 2.5, max(lats) + 2.5]
        panel = MapPanel(self.scene, self, extent, {},
                         1500.0 / (extent[1] - extent[0]))
        for code, (lat, lon, city, icao) in conus.items():
            self.scene.addItem(StationDotItem(code, city, icao, lat, lon,
                                              panel.pos_for(lon, lat), self))

        if side:
            self._add_side_header("INTERNATIONAL")
            for code, label in side:
                self._add_side_button(code, label)
        self.side_scroll.setVisible(bool(side))
        self.side_box.addStretch(1)
        self.view.fit_all()

    # -- forecast: the full BUFKIT network, reframed per region --------------
    def _rebuild(self):
        # Retire any prior panel so its in-flight basemap render can't repaint
        # into (or crash on) the scene we're about to clear.
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self.scene.clear()
        self._dots = []
        self._tags_on = False
        self._tag_scale_min = None

        name = self.region_combo.currentText()
        ext = list(self._regions.get(name, (-126.0, -66.0, 23.5, 50.0)))

        def inside(box, v):
            return box[0] <= v[1] <= box[1] and box[2] <= v[0] <= box[3]

        sub = {c: v for c, v in self._all.items() if inside(ext, v)}
        # The catch-all region spans the globe: show only what the named
        # regions DON'T already cover, then tighten the frame onto it — those
        # few overseas sites would otherwise be three pixels apart on a
        # whole-world map that's mostly empty ocean.
        if ext[1] - ext[0] > 180:
            others = [b for n, b in self._regions.items()
                      if n != name and b[1] - b[0] <= 180]
            sub = {c: v for c, v in sub.items()
                   if not any(inside(b, v) for b in others)}
            if sub:
                lons = [v[1] for v in sub.values()]
                lats = [v[0] for v in sub.values()]
                ext = [max(-180.0, min(lons) - 6), min(180.0, max(lons) + 6),
                       max(-90.0, min(lats) - 5), min(90.0, max(lats) + 5)]
        if not sub:
            self.readout.setText(f"No forecast sites in {name}.")
            return

        n_obs = sum(1 for c in sub if c in self._obs)
        self.count_lbl.setText(
            f"· {len(sub)} sites ({n_obs} with observed soundings)")
        self.readout.setText(self._hint)

        panel = MapPanel(self.scene, self, ext, {},
                         1500.0 / (ext[1] - ext[0]))
        # Code tags stay hidden until a degree of longitude is ~35 screen px
        # wide — below that the labels of a 1000-site network just collide.
        self._tag_scale_min = 35.0 / panel.ppd
        for code, (lat, lon, city, icao) in sorted(sub.items()):
            dot = StationDotItem(code, city, icao, lat, lon,
                                 panel.pos_for(lon, lat), self,
                                 secondary=code not in self._obs)
            self.scene.addItem(dot)
            if dot.secondary:
                self._dots.append(dot)
        self.view.fit_all()

    def on_view_zoom(self, scale):
        """SectorMapView hands us its zoom factor; reveal the forecast-site
        code tags once the view is magnified enough for them to be legible
        instead of a wall of overlapping text. The threshold is in on-screen
        px per degree (a fixed multiple of the fitted scale doesn't work — the
        fit changes when the basemap pixmap lands and grows the scene rect)."""
        if not self._dots or not self._tag_scale_min:
            return
        show = scale >= self._tag_scale_min
        if show == self._tags_on:
            return
        self._tags_on = show
        for d in self._dots:
            d.set_tag_visible(show)


# ---------------------------------------------------------------------------
# Airport catalog (airportsdata) — nearest-station lookups for the meteogram/
# windrose pickers and ICAO snapping in the cross-section route builder.
# ---------------------------------------------------------------------------
_AIRPORTS = None


def _airport_catalog():
    """(codes, names, lats[np], lons[np]) for US/CA airports with an IATA code
    (a good proxy for METAR-reporting sites). Loaded once, lazily (~1 s)."""
    global _AIRPORTS
    if _AIRPORTS is None:
        import numpy as np
        import airportsdata
        rows = [(a["icao"], f"{a['name']}, {a['city']} {a['subd']}",
                 a["lat"], a["lon"])
                for a in airportsdata.load("icao").values()
                if a["country"] in ("US", "CA") and a["iata"]]
        rows.sort()
        _AIRPORTS = ([r[0] for r in rows], [r[1] for r in rows],
                     np.array([r[2] for r in rows]),
                     np.array([r[3] for r in rows]))
    return _AIRPORTS


def _nearest_airport(lat, lon):
    """(icao, name, lat, lon, km) of the closest catalog airport."""
    import numpy as np
    codes, names, lats, lons = _airport_catalog()
    coslat = np.cos(np.radians(lat))
    d2 = (lats - lat) ** 2 + ((lons - lon) * coslat) ** 2
    i = int(np.argmin(d2))
    return codes[i], names[i], float(lats[i]), float(lons[i]), \
        float(np.sqrt(d2[i]) * 111.2)


class _NearestAirportMixin:
    """Adds a full-map hover catcher: as the cursor moves, the closest airport
    lights up (marker + readout); a click hands it to _on_airport_click()."""

    def _init_nearest(self, panel, dot_layer=True):
        self._panel = panel
        if dot_layer:   # faint density layer so the network is visible
            _, _, lats, lons = _airport_catalog()
            c = QColor(PAL["cyan"]); c.setAlpha(70)
            e = panel.extent
            for la, lo in zip(lats, lons):
                if e[0] <= lo <= e[1] and e[2] <= la <= e[3]:
                    d = QGraphicsEllipseItem(-1.1, -1.1, 2.2, 2.2)
                    d.setPos(panel.pos_for(lo, la))
                    d.setPen(QPen(Qt.PenStyle.NoPen))
                    d.setBrush(QBrush(c))
                    d.setZValue(-1e6)
                    self.scene.addItem(d)
        catcher = _HoverCatcher(QRectF(panel.x0, panel.y0,
                                       panel.width, panel.height), self)
        self.scene.addItem(catcher)
        self._near_marker = QGraphicsEllipseItem(-5, -5, 10, 10)
        self._near_marker.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        pen = QPen(QColor(PAL["cyan_hi"])); pen.setWidthF(2.2)
        self._near_marker.setPen(pen)
        self._near_marker.setBrush(QBrush(QColor(PAL["cyan_hi"])))
        self._near_marker.setZValue(6e6)
        self._near_tag = QGraphicsSimpleTextItem("", self._near_marker)
        f = QFont(); f.setPointSizeF(8.5); f.setBold(True)
        self._near_tag.setFont(f)
        self._near_tag.setBrush(QBrush(QColor(PAL["cyan_hi"])))
        self._near_tag.setPos(8, -16)
        self._near_marker.setVisible(False)
        self.scene.addItem(self._near_marker)
        self._near_icao = None

    def _lonlat_at(self, scene_pos):
        p = self._panel
        return (p.extent[0] + (scene_pos.x() - p.x0) / p.ppd,
                p.extent[3] - (scene_pos.y() - p.y0) / p.ppd)

    def _on_catcher_move(self, scene_pos):
        lon, lat = self._lonlat_at(scene_pos)
        icao, name, alat, alon, km = _nearest_airport(lat, lon)
        self._near_icao = icao
        self._near_marker.setPos(self._panel.pos_for(alon, alat))
        self._near_marker.setVisible(True)
        self._near_tag.setText(icao)
        self.readout.setText(
            f"{icao} — {name}   ·   {abs(alat):.2f}°N {abs(alon):.2f}°W"
            f"   ({km:.0f} km from cursor)")
        self._hover_lonlat = (lon, lat)

    def _on_catcher_leave(self):
        self._near_marker.setVisible(False)
        self.readout.setText(self._hint)

    def _on_catcher_click(self, scene_pos):
        self._on_airport_click(scene_pos)


class _HoverCatcher(QGraphicsRectItem):
    """Invisible full-panel item that forwards hover moves and clicks."""

    def __init__(self, rect, owner):
        super().__init__(rect)
        self.owner = owner
        self.setPen(QPen(Qt.PenStyle.NoPen))
        self.setBrush(QBrush(Qt.GlobalColor.transparent))
        self.setAcceptHoverEvents(True)
        self.setZValue(-1e5)          # under real boxes/dots, over the pixmap
        self.setCursor(Qt.CursorShape.CrossCursor)

    def hoverMoveEvent(self, ev):
        self.owner._on_catcher_move(ev.scenePos())

    def hoverLeaveEvent(self, ev):
        self.owner._on_catcher_leave()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.owner._on_catcher_click(ev.scenePos())
        else:
            super().mousePressEvent(ev)


# ---------------------------------------------------------------------------
# Generic fixed-box picker (CONUS sectors, AU domains, ...)
# ---------------------------------------------------------------------------
class SimpleBoxMapDialog(_BaseMapDialog):
    """One panel of fixed boxes; picked_key is the box key you passed in
    (for the GUI combos, pass the combo label as the key)."""

    def __init__(self, parent=None, title="Select region",
                 boxes=None, note="", gen_label=None):
        super().__init__(parent, title)
        if note:
            self.top_row.addWidget(QLabel(note))
        self.top_row.addStretch(1)
        if gen_label:
            self.generate_chk.setText(gen_label)
        self.side_scroll.setVisible(False)
        boxes = boxes or {}
        extent = self._auto_extent(boxes)
        MapPanel(self.scene, self, extent, boxes,
                 max(4.0, min(24.0, 1500.0 / (extent[1] - extent[0]))))
        self.view.fit_all()


# ---------------------------------------------------------------------------
# Forecast Models picker — 6 adapter domains, SPC sectors nested in CONUS,
# BoM city domains nested in AU.
# ---------------------------------------------------------------------------
class ForecastDomainDialog(_BaseMapDialog):
    """World map for the Forecast card. Click a domain box -> that region;
    click a dashed SPC box -> CONUS + that sector; click a dashed AU city
    domain -> AU + that code. Results: picked_region / picked_sector /
    picked_au."""

    def __init__(self, parent=None, sector_labels=None):
        super().__init__(parent, "Select forecast domain on map")
        self.picked_region = None
        self.picked_sector = None      # fcst_sector combo label (or None)
        self.picked_au = None          # fcst_au_domain code (or None)
        self.top_row.addWidget(QLabel(
            "Forecast domains — CONUS carries the SPC sector zooms, "
            "AU the BoM city domains (dashed)"))
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)

        domains = load_fcst_domains()
        extent = [-130.0, 190.0, -56.0, 74.0]
        ppd = 1600.0 / (extent[1] - extent[0])
        boxes = {f"d:{code}": (label, list(ext))
                 for code, (label, ext) in domains.items()}
        panel = MapPanel(self.scene, self, extent, boxes, ppd)

        dash = []
        for label, key in (sector_labels or {}).items():
            if key is None:
                continue
            box = build_conus_sector_boxes({label: key}).get(label)
            if box:
                dash.append((f"s:{label}", f"CONUS · {label} sector", box[1]))
        for code, (name, ext) in load_au_domains().items():
            if code != "AU":
                dash.append((f"a:{code}", f"AU · {name}", list(ext)))
        for key, label, ext in dash:
            self.scene.addItem(SectorBoxItem(key, label, ext,
                                             panel.rect_for(ext), self,
                                             dashed=True))
        self.view.fit_all()

    def on_pick(self, key, label):
        kind, _, val = key.partition(":")
        if kind == "d":
            self.picked_region = val
        elif kind == "s":
            self.picked_region, self.picked_sector = "CONUS", val
        elif kind == "a":
            self.picked_region, self.picked_au = "AU", val
        super().on_pick(key, label)


# ---------------------------------------------------------------------------
# Meteogram / windrose: click anywhere, nearest METAR-ish airport is picked
# ---------------------------------------------------------------------------
class NearestStationDialog(_BaseMapDialog, _NearestAirportMixin):
    """CONUS map with the airport network as faint dots; the closest site to
    the cursor lights up live, click selects it. picked_key = full ICAO."""

    def __init__(self, parent=None, title="Select station on map",
                 gen_label="Generate immediately on pick"):
        super().__init__(parent, title)
        self._hint = ("Move the cursor — the nearest station lights up · "
                      "click to select it · wheel zooms, middle-drag pans")
        self.readout.setText(self._hint)
        self.generate_chk.setText(gen_label)
        self.top_row.addWidget(QLabel(
            "US/CA airports with METAR-style IDs (airportsdata) — "
            "OCONUS/intl sites: type the ICAO instead"))
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)
        extent = [-130.0, -60.0, 20.0, 55.0]
        panel = MapPanel(self.scene, self, extent, {},
                         1500.0 / (extent[1] - extent[0]))
        self._init_nearest(panel, dot_layer=True)
        self.view.fit_all()

    def _on_airport_click(self, scene_pos):
        if self._near_icao:
            self.on_pick(self._near_icao, self._near_icao)


# ---------------------------------------------------------------------------
# Cross-section route builder — click waypoints, snap to airports, use route
# ---------------------------------------------------------------------------
class RouteMapDialog(_BaseMapDialog, _NearestAirportMixin):
    """Build a cross_section.py waypoint route by clicking the map. Clicks
    within ~15 km of a catalog airport snap to its ICAO; elsewhere they become
    lat,lon waypoints. picked_route is the ordered list of waypoint strings."""

    SNAP_KM = 15.0

    def __init__(self, parent=None):
        super().__init__(parent, "Draw cross-section route on map")
        self.picked_route = []
        self._wp_items = []
        self._hint = ("Click to add waypoints (snaps to airports within "
                      "15 km) · ↶ removes the last · ✓ Use route when done")
        self.readout.setText(self._hint)
        self.generate_chk.setText("Generate on Use route")
        self.top_row.addWidget(QLabel("Great-circle legs between waypoints — "
                                      "GFS: anywhere; RAP/HRRR: CONUS"))
        self.top_row.addStretch(1)
        for text, cb in (("↶ Undo", self._undo), ("✕ Clear", self._clear)):
            b = QPushButton(text); b.clicked.connect(cb)
            self.top_row.addWidget(b)
        use_b = QPushButton("✓ Use route")
        use_b.clicked.connect(self._use_route)
        self.top_row.addWidget(use_b)
        self.side_scroll.setVisible(False)

        extent = [-168.0, -52.0, 15.0, 72.0]
        panel = MapPanel(self.scene, self, extent, {},
                         1500.0 / (extent[1] - extent[0]))
        self._init_nearest(panel, dot_layer=True)
        pen = QPen(QColor(PAL["cyan_hi"])); pen.setWidthF(2.0)
        pen.setCosmetic(True)
        self._route_pen = pen
        self._line_items = []
        self.view.fit_all()

    def _on_airport_click(self, scene_pos):
        lon, lat = self._lonlat_at(scene_pos)
        icao, name, alat, alon, km = _nearest_airport(lat, lon)
        if km <= self.SNAP_KM:
            wp, plat, plon = icao, alat, alon
        else:
            wp, plat, plon = f"{lat:.2f},{lon:.2f}", lat, lon
        self.picked_route.append(wp)
        n = len(self.picked_route)
        dot = QGraphicsEllipseItem(-5, -5, 10, 10)
        dot.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        dot.setPos(self._panel.pos_for(plon, plat))
        dot.setPen(self._route_pen)
        dot.setBrush(QBrush(QColor(PAL["cyan"])))
        dot.setZValue(7e6)
        tag = QGraphicsSimpleTextItem(f"{n} · {wp}", dot)
        f = QFont(); f.setPointSizeF(8.5); f.setBold(True); tag.setFont(f)
        tag.setBrush(QBrush(QColor(PAL["cyan_hi"])))
        tag.setPos(8, -18)
        self.scene.addItem(dot)
        self._wp_items.append((dot, self._panel.pos_for(plon, plat)))
        self._redraw_lines()
        self._show_route()

    def _redraw_lines(self):
        for it in self._line_items:
            self.scene.removeItem(it)
        self._line_items = []
        pts = [p for _, p in self._wp_items]
        for a, b in zip(pts, pts[1:]):
            ln = self.scene.addLine(a.x(), a.y(), b.x(), b.y(), self._route_pen)
            ln.setZValue(6.5e6)
            self._line_items.append(ln)

    def _show_route(self):
        self.readout.setText("Route:  " + "  →  ".join(self.picked_route)
                             if self.picked_route else self._hint)

    def _undo(self):
        if not self.picked_route:
            return
        self.picked_route.pop()
        dot, _ = self._wp_items.pop()
        self.scene.removeItem(dot)
        self._redraw_lines()
        self._show_route()

    def _clear(self):
        while self.picked_route:
            self._undo()

    def _use_route(self):
        if len(self.picked_route) < 2:
            self.readout.setText("Need at least 2 waypoints — " + self._hint)
            return
        self.picked_key = "__route__"
        self.picked_label = " → ".join(self.picked_route)
        self.accept()


# ---------------------------------------------------------------------------
# State maps picker — clickable state polygons (Natural Earth admin-1)
# ---------------------------------------------------------------------------
class StateMapDialog(_BaseMapDialog):
    """Clickable state polygons for the state-maps card. `state_labels` is the
    GUI combo list ('Georgia (GA)', ...); picked_key returns that exact label."""

    def __init__(self, parent=None, state_labels=()):
        super().__init__(parent, "Select state on map")
        self.top_row.addWidget(QLabel("Detailed state weather maps"))
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)
        extent = [-127.0, -65.0, 23.0, 51.0]
        panel = MapPanel(self.scene, self, extent, {},
                         1500.0 / (extent[1] - extent[0]))

        import cartopy.io.shapereader as shpreader
        want = {}
        for lbl in state_labels:
            name = lbl.rsplit(" (", 1)[0]
            want[name] = lbl
        shp = shpreader.natural_earth(resolution="50m", category="cultural",
                                      name="admin_1_states_provinces_lakes")
        from PyQt6.QtGui import QPolygonF
        from PyQt6.QtWidgets import QGraphicsPolygonItem

        class _StatePoly(QGraphicsPolygonItem):
            def __init__(s, poly, key, label, owner):
                super().__init__(poly)
                s.key, s.label, s.owner = key, label, owner
                s.setAcceptHoverEvents(True)
                s.setCursor(Qt.CursorShape.PointingHandCursor)
                s.setToolTip(label)
                s.setZValue(10)
                p = QColor(PAL["cyan"]); p.setAlpha(200)
                s._pen_idle = QPen(p); s._pen_idle.setWidthF(1.3)
                s._pen_idle.setCosmetic(True)
                s._pen_hot = QPen(QColor(PAL["cyan_hi"]))
                s._pen_hot.setWidthF(2.4); s._pen_hot.setCosmetic(True)
                c = QColor(PAL["cyan"]); c.setAlpha(30)
                s._brush_idle = QBrush(c)
                h = QColor(PAL["cyan_hi"]); h.setAlpha(85)
                s._brush_hot = QBrush(h)
                s.set_hot(False)

            def set_hot(s, hot):
                s.setPen(s._pen_hot if hot else s._pen_idle)
                s.setBrush(s._brush_hot if hot else s._brush_idle)

            def hoverEnterEvent(s, ev):
                for part in s.owner._state_parts.get(s.key, ()):
                    part.set_hot(True)
                s.owner.on_hover(s)

            def hoverLeaveEvent(s, ev):
                for part in s.owner._state_parts.get(s.key, ()):
                    part.set_hot(False)
                s.owner.on_hover(None)

            def mousePressEvent(s, ev):
                if ev.button() == Qt.MouseButton.LeftButton:
                    s.owner.on_pick(s.key, s.label)

            def readout_text(s):
                return s.label

        self._state_parts = {}
        for rec in shpreader.Reader(shp).records():
            name = rec.attributes.get("name")
            # admin filter matters: NE admin-1 is global (Bulgaria has a
            # 'Montana' province; several countries have a 'Georgia'-alike)
            if (name not in want or
                    rec.attributes.get("admin") != "United States of America"):
                continue
            label = want[name]
            geom = rec.geometry.simplify(0.02)
            polys = getattr(geom, "geoms", [geom])
            for g in polys:
                pts = [panel.pos_for(x, y) for x, y in g.exterior.coords]
                item = _StatePoly(QPolygonF(pts), label, label, self)
                self.scene.addItem(item)
                self._state_parts.setdefault(label, []).append(item)
        self.view.fit_all()


# ---------------------------------------------------------------------------
# River gauge picker — every NWPS gauge as a category-colored dot; the nearest
# gauge to the cursor lights up live, click selects it (COD-style, scales to the
# ~12 k national set via nearest-neighbour search instead of 12 k hover items).
# ---------------------------------------------------------------------------
def load_hydro_gauges():
    """All NWPS river gauges from hydro_maps, cache-preferring: instant if any
    gauge cache exists (the usual case once a hydro map has been drawn); only a
    cold start triggers the tiled fetch. -> list of {lid,name,lat,lon,obs_cat,
    fcst_cat,flow} dicts."""
    import hydro_maps
    cached = hydro_maps._latest_good_cache()
    return cached if cached else hydro_maps.fetch_gauges()


class _GaugeSignals(QObject):
    """Carries the off-thread gauge-load result back to the GUI thread."""
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)


class GaugeMapDialog(_BaseMapDialog):
    """Pick an NWPS river gauge on a map: every gauge is a dot colored by its
    observed flood category (matching the flood-status maps); the nearest gauge
    to the cursor lights up live, click selects it. picked_key = the gauge's NWS
    id (lid), which the GUI's River-gauge box takes verbatim (hydro_maps.py gauge
    --loc <lid>). A Region combo switches the framed area (hydro_maps.REGIONS)."""

    def __init__(self, parent=None):
        super().__init__(parent, "Select river gauge on map")
        import numpy as np
        self._np = np
        self._hint = ("Move the cursor — the nearest river gauge lights up · "
                      "click to select it · wheel zooms, middle-drag pans")
        self.readout.setText("Loading river gauges…")
        self.generate_chk.setText("Plot immediately on pick")
        self.side_scroll.setVisible(False)

        import hydro_maps
        self.regions = {v.get("name", k): list(v["extent"])
                        for k, v in hydro_maps.REGIONS.items()}
        try:
            self._catcol = dict(hydro_maps.CAT_COLOR)
        except Exception:                        # noqa: BLE001
            self._catcol = {}
        self._flood = ("major", "moderate", "minor", "action")

        self.top_row.addWidget(QLabel("Region"))
        self.region_combo = QComboBox()
        self.region_combo.addItems(list(self.regions.keys()))
        self.region_combo.currentTextChanged.connect(lambda _t: self._rebuild())
        self.top_row.addWidget(self.region_combo)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet(f"color:{PAL['muted']};")
        self.top_row.addWidget(self.count_lbl)
        self.top_row.addStretch(1)

        self._gauges = None          # full national set once the loader returns
        self._panel = None
        self._sub = []               # gauges currently in the framed region
        self._lats = np.zeros(0)
        self._lons = np.zeros(0)
        self._near = None            # currently-highlighted gauge dict
        self._near_marker = None
        self._near_tag = None

        # Load off-thread: a warm cache is an instant JSON read, but a cold start
        # hits the tiled NWPS fetch, which must not freeze the dialog on open.
        self._sig = _GaugeSignals()
        self._sig.ready.connect(self._on_loaded)
        self._sig.failed.connect(self._on_load_failed)
        threading.Thread(target=self._load_worker, daemon=True).start()

    def _load_worker(self):
        try:
            self._sig.ready.emit(load_hydro_gauges())
        except Exception as e:                   # noqa: BLE001
            self._sig.failed.emit(str(e))

    def _on_load_failed(self, msg):
        self.readout.setText(f"Could not load gauges: {msg}")

    def _on_loaded(self, gauges):
        self._gauges = gauges or []
        self.readout.setText(self._hint)
        self._rebuild()

    def _rebuild(self):
        if self._gauges is None:                 # still loading; combo changed
            return
        np = self._np
        # Retire any prior panel so its in-flight basemap render can't repaint
        # into (or crash on) the scene we're about to clear.
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self.scene.clear()
        self._near = None
        ext = self.regions[self.region_combo.currentText()]
        sub = [g for g in self._gauges
               if ext[0] <= g["lon"] <= ext[1] and ext[2] <= g["lat"] <= ext[3]]
        self._sub = sub
        nflood = sum(1 for g in sub if g.get("obs_cat") in self._flood)
        self.count_lbl.setText(f"· {len(sub)} gauges ({nflood} at/above flood)")

        panel = MapPanel(self.scene, self, ext, {}, 1500.0 / (ext[1] - ext[0]))
        self._panel = panel
        # Dots colored by observed flood category, all BELOW the hover catcher
        # (zValue < -1e5) so the catcher receives every click; flooding gauges
        # sit above the quiet ones and are drawn larger.
        for g in sub:
            cat = g.get("obs_cat")
            is_flood = cat in self._flood
            r = 3.0 if is_flood else 1.5
            d = QGraphicsEllipseItem(-r, -r, 2 * r, 2 * r)
            d.setPos(panel.pos_for(g["lon"], g["lat"]))
            d.setPen(QPen(Qt.PenStyle.NoPen))
            c = QColor(self._catcol.get(cat, "#26a69a"))
            if not is_flood:
                c.setAlpha(150)
            d.setBrush(QBrush(c))
            d.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            d.setZValue(-5e5 if is_flood else -1e6)
            self.scene.addItem(d)

        self._lats = np.array([g["lat"] for g in sub]) if sub else np.zeros(0)
        self._lons = np.array([g["lon"] for g in sub]) if sub else np.zeros(0)

        catcher = _HoverCatcher(QRectF(panel.x0, panel.y0,
                                       panel.width, panel.height), self)
        self.scene.addItem(catcher)
        m = QGraphicsEllipseItem(-6, -6, 12, 12)
        m.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        pen = QPen(QColor(PAL["cyan_hi"])); pen.setWidthF(2.4)
        m.setPen(pen); m.setBrush(QBrush(Qt.GlobalColor.transparent))
        m.setZValue(6e6)
        tag = QGraphicsSimpleTextItem("", m)
        f = QFont(); f.setPointSizeF(8.5); f.setBold(True); tag.setFont(f)
        tag.setBrush(QBrush(QColor(PAL["cyan_hi"]))); tag.setPos(9, -16)
        m.setVisible(False)
        self.scene.addItem(m)
        self._near_marker, self._near_tag = m, tag
        self.view.fit_all()

    def _lonlat_at(self, sp):
        p = self._panel
        return (p.extent[0] + (sp.x() - p.x0) / p.ppd,
                p.extent[3] - (sp.y() - p.y0) / p.ppd)

    def _nearest(self, lon, lat):
        if len(self._lats) == 0:
            return None
        np = self._np
        cl = np.cos(np.radians(lat))
        d2 = (self._lats - lat) ** 2 + ((self._lons - lon) * cl) ** 2
        return self._sub[int(np.argmin(d2))]

    # -- _HoverCatcher callbacks ----------------------------------------
    def _on_catcher_move(self, sp):
        g = self._nearest(*self._lonlat_at(sp))
        if not g or self._near_marker is None:
            return
        self._near = g
        self._near_marker.setPos(self._panel.pos_for(g["lon"], g["lat"]))
        self._near_marker.setVisible(True)
        self._near_tag.setText(g.get("lid") or "")
        la, lo = g["lat"], g["lon"]
        cat = (g.get("obs_cat") or "n/a").replace("_", " ")
        flow = g.get("flow")
        fl = f"  ·  {flow:.1f} kcfs" if isinstance(flow, (int, float)) else ""
        self.readout.setText(
            f"{g.get('lid')} — {g.get('name') or ''}   ·   {cat}{fl}   ·   "
            f"{abs(la):.2f}°{'S' if la < 0 else 'N'} "
            f"{abs(lo):.2f}°{'W' if lo < 0 else 'E'}")

    def _on_catcher_leave(self):
        if self._near_marker is not None:
            self._near_marker.setVisible(False)
        self.readout.setText(self._hint)

    def _on_catcher_click(self, sp):
        if self._near:
            self.on_pick(self._near.get("lid"),
                         self._near.get("name") or self._near.get("lid"))


# ---------------------------------------------------------------------------
# Standalone demo
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)
    mode = (sys.argv[1] if len(sys.argv) > 1 else "sat").lower()
    _CONUS_SECTORS = {"CONUS": None, "NW": "nw", "SW": "sw", "GB": "gb",
                      "N Plns": "nplains", "C Plns": "cplains",
                      "S Plns": "splains", "MW": "mw", "GL": "gl",
                      "NE": "ne", "E Cntrl": "ec", "SE": "se"}
    _STATES = ["Alabama (AL)", "California (CA)", "Florida (FL)",
               "Georgia (GA)", "Louisiana (LA)", "Minnesota (MN)",
               "Mississippi (MS)", "Montana (MT)", "North Carolina (NC)",
               "Oklahoma (OK)", "South Carolina (SC)", "Tennessee (TN)",
               "Texas (TX)", "Virginia (VA)", "West Virginia (WV)"]
    if mode.startswith("rad"):
        dlg = RadarMapDialog()
    elif mode.startswith("skew"):
        dlg = StationMapDialog(mode="forecast" if "fc" in mode else "observed")
    elif mode.startswith("sec"):
        dlg = SimpleBoxMapDialog(
            title="Select CONUS sector",
            boxes=build_conus_sector_boxes(_CONUS_SECTORS),
            note="weather_maps.py --sector zooms")
    elif mode.startswith("fc") or mode.startswith("mod"):
        dlg = ForecastDomainDialog(sector_labels=_CONUS_SECTORS)
    elif mode.startswith("met") or mode.startswith("wind"):
        dlg = NearestStationDialog()
    elif mode.startswith("rou") or mode.startswith("cross"):
        dlg = RouteMapDialog()
    elif mode.startswith("gau") or mode.startswith("hyd") or mode.startswith("riv"):
        dlg = GaugeMapDialog()
    elif mode.startswith("st"):
        dlg = StateMapDialog(state_labels=_STATES)
    else:
        dlg = SatSectorMapDialog()
    if dlg.exec():
        print(f"picked: key={dlg.picked_key!r} label={dlg.picked_label!r}"
              + (f" bird={dlg.picked_bird!r}" if hasattr(dlg, "picked_bird") else "")
              + (f" route={dlg.picked_route!r}" if hasattr(dlg, "picked_route") else "")
              + (f" region={dlg.picked_region!r} sector={dlg.picked_sector!r}"
                 f" au={dlg.picked_au!r}" if hasattr(dlg, "picked_region") else "")
              + f" generate={dlg.generate_now}")
    else:
        print("cancelled")
