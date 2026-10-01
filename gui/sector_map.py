#!/usr/bin/env python3
"""
sector_map.py -- COD-NEXLAB-style clickable sector map for FrostByte.

A QGraphicsScene map picker modeled on College of DuPage's satellite/radar
pages: a themed basemap with every sector drawn as a translucent box; hovering
a box lights it up (name + bounds in the readout bar), left-click selects it,
right-click lists every overlapping sector under the cursor (the SPC boxes
stack heavily), scroll zooms, drag pans.

The satellite + radar pickers also exist as always-on embedded panels
(SatSectorMapPanel / RadarMapPanel) for the GUI's Satellite & Radar tab:
same scene, but picks fire a callback instead of closing, live fetches wait
for first show, there is no separate preview pane — the live imagery IS the
map — and a pick drills the map into the zone it named (reframed on that box,
loop refetched at its own extent) instead of only lighting its box. Resting the cursor on a box does that same drill without the
click (Preview-on-hover), which is the only way to see what a 1000-km meso
floater or one of the stacked SPC sectors actually holds; ← steps back out.

SLIDER tiles are warped out of the geostationary plane, EUMETView WMS frames
come back already on it (the Meteosat birds — CIRA's Meteosat feeds are
frozen, see fetch_eumetview_map), and
RainViewer mosaics are resampled off Web Mercator, all onto each MapPanel's own
extent — so every sector box is drawn over the weather it would actually
capture. The geography goes back on top as a transparent coastline layer, and
the caption line under the map carries the source, the timestamp and any
attribution.

Sector geometry is NOT duplicated here: the lat/lon boxes are AST-extracted
straight out of sat.py (CUSTOM_REGIONS / HEMISPHERE_REGIONS / WEST_HEMI_REGIONS
/ HIMAWARI_SECTORS / COMPOSITE_SECTORS), radar_mrms.py (REGIONS) and
radar_world.py (WORLD_REGIONS), so a sector edit there moves the clickable box
here automatically. Only 'conus' (the native CMIPC scan, no crop box in sat.py)
gets a nominal box.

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

import ast
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from io import BytesIO

from PyQt6.QtCore import (Qt, QRect, QRectF, QPointF, QObject, QTimer,
                          pyqtSignal)
from PyQt6.QtGui import (QAction, QBrush, QColor, QImage, QLinearGradient,
                        QPainter, QPen, QPixmap, QFont, QFontMetricsF,
                        QCursor, QPainterPath, QPolygonF, QTransform)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsPixmapItem,
    QGraphicsPolygonItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView,
    QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QSizePolicy, QSlider,
    QVBoxLayout, QWidget,
)

HERE = _fb_sources.ROOT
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
_PAL_VERSION = 6   # bump to invalidate cached basemaps after a palette change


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
    cyan, cyan_hi = t("cyan", "#1FC4E8"), t("cyan_bright", "#41E4FF")
    return {
        "bg":        t("bg", "#14161C"),
        "surface":   t("surface", "#1C1F28"),
        "inset":     t("inset", "#0F1116"),
        "text":      t("text", "#E6E9F0"),
        "muted":     t("text_muted", "#9AA3B4"),
        "cyan":      cyan,
        "cyan_hi":   cyan_hi,
        "border":    t("border", "#2C3242"),
        "surface_hi": t("surface_high", "#242835"),
        "accent":    t("accent", "#3E37B3"),
        "hover":     t("outline_btn_hover", "#232D3A"),
        # basemap fills (slightly deeper than the GUI surfaces so cyan pops)
        "m_ocean":   "#0C0E15",
        "m_land":    "#262B38",
        "m_grid":    "#20263346",   # RGBA hex (matplotlib accepts #RRGGBBAA)
        # geography, on the bare basemap AND on the transparent layer that goes
        # back over live imagery — ONE set of colors for both (see
        # _add_geo_lines). They used to be styled separately, quieter under a
        # bare map on the theory that nothing bright was competing there, and
        # the cost of that was watching every border on screen change the
        # instant a frame landed.
        #
        # Nothing at one brightness survives satellite imagery: a light line
        # disappears into an overshooting top and a dark one disappears into
        # night ocean. So every line is drawn twice — cyan wrapped in
        # black. The cyan carries it over night ocean and dark land and reads as
        # FrostByte's own color rather than as a second white laid on a white
        # deck; the black wrap is what holds it against the cloud tops. Wrapped,
        # not cored: at these weights a black centre goes sub-pixel and leaves
        # you with a bare cyan line and nothing to separate it from an
        # overshooting top.
        #
        # TWO COLORS FOR TWO KINDS OF LINE. The ocean/land boundary gets the
        # theme cyan and the heaviest stroke — it is what you orient on. The
        # political lines (national borders, then the state/province mesh) get a
        # deeper cyan and thinner strokes, so on a CONUS view, where nearly
        # every line on screen is political, the coast still reads first instead
        # of drowning in the mesh.
        #
        # Neither of them takes cyan_hi. That one belongs to the sector boxes
        # when they are hovered or selected, and geography is backdrop: if the
        # coastline shouts in the same voice as the box the user is pointing at,
        # the box stops being the thing that answers.
        "m_coast_hi":  cyan,
        "m_border_hi": "#1795B0",
        "m_state_hi":  "#1795B0",
        "m_line_wrap": "#000000",
        # live/dynamic sectors (mesoscale floaters) — warm, to stand apart
        # from the cyan fixed sectors and read as "this one moves".
        "amber":     t("warning", "#E7B34D"),
        "amber_hi":  "#FFD27A",
    }


PAL = _load_palette()


def _chevron_qss(color, width=20, margin=6):
    """QSS for a combo box's drop-down arrow, in `color`. Styling
    QComboBox::drop-down at all suppresses the platform arrow, and Qt paints the
    CSS transparent-border triangle as a solid box, so the indicator has to be
    an image; this writes one to the cache on first use. Returns "" if the cache
    is not writable, which leaves the drop-down unstyled and hands the arrow
    back to the platform rather than losing it. Mirrors frostbyte_gui's
    _chevron_asset -- kept local because the GUI imports this module, not the
    other way round."""
    # The chevron lives beside the basemap cache, not inside it: it is a UI
    # asset and must survive a _PAL_VERSION basemap sweep.
    root = os.path.dirname(CACHE_DIR)
    path = os.path.join(root, f"chevron_{color.lstrip('#')}.svg")
    try:
        if not os.path.isfile(path):
            os.makedirs(root, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="10" '
                    'height="7" viewBox="0 0 10 7"><path d="M1 1.5 L5 5.5 L9 '
                    f'1.5" fill="none" stroke="{color}" stroke-width="1.6" '
                    'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    except Exception:
        return ""
    return (
        f"QComboBox::drop-down {{ subcontrol-origin:padding; "
        f"subcontrol-position:center right; border:0px; width:{width}px; }}"
        f"QComboBox::down-arrow {{ image:url({path.replace(chr(92), '/')}); "
        f"width:10px; height:7px; margin-right:{margin}px; }}"
    )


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
    got = _literal_assigns(_fb_sources.source("sat"),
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
    got = _literal_assigns(_fb_sources.source("radar_mrms"), {"REGIONS"})
    return got.get("REGIONS", {})


def load_fcst_domains():
    """Extents for the Forecast Models card's region combo (CONUS/ATL/EU/
    WPAC/AU/MIDEAST), read from each adapter script's own module constant."""
    def one(fname, name):
        got = _literal_assigns(_fb_sources.source(fname[:-3]), {name})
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
    got = _literal_assigns(_fb_sources.source("au_weather_maps"), {"DOMAINS"})
    return {code: (cfg.get("name", code), cfg.get("extent"))
            for code, cfg in got.get("DOMAINS", {}).items()
            if isinstance(cfg, dict) and cfg.get("extent")}


# (load_ant_domains / load_arc_domains lived here, reading the Antarctic and
# Arctic adapters' DOMAINS tables for the sector-box map dialogs. Those
# dialogs were deleted on 2026-09-20 with the plate-carrée polar sectors
# themselves -- a pole is the round chart -- and nothing else read them. The
# engines keep their DOMAINS: they still draw the world map's polar TILES.)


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


def load_skewt_raob_sites():
    """The radiosonde network from skewt_raob_sites.py, as
    {code: (lat, lon, place, icao, cycles)} plus {region name: extent}.

    This is the OBSERVED network — the sites that actually fly a balloon. It is
    NOT skewt.py's STATIONS dict, which is the union of that, ~1300 BUFKIT
    forecast sites and a few plain airports. The picker used to read STATIONS
    for Observed mode, which is how it came to offer LAX, ORD and DFW as
    sounding sites; none of them has ever launched one.

    `cycles` is the site's surveyed launch schedule ('00/12', '06/18', ...),
    the offline stand-in for skewt_avail's live per-cycle roster."""
    got = _literal_assigns(_fb_sources.source("skewt_raob_sites"),
                           {"RAOB_SITES", "MAP_REGIONS"})
    sites = {code: (row[0], row[1], row[2], row[3], row[6])
             for code, row in got.get("RAOB_SITES", {}).items()}
    regions = {k: list(v) for k, v in got.get("MAP_REGIONS", {}).items()}
    return sites, regions


def load_skewt_fcst_sites():
    """The forecast-only BUFKIT sites from skewt_fcst_sites.py, in the same
    {code: (lat, lon, city, icao)} shape as load_skewt_raob_sites(), plus
    {region name: extent} for the picker's framing combo. ~1300 sites — model
    profiles exist far beyond the radiosonde network."""
    got = _literal_assigns(_fb_sources.source("skewt_fcst_sites"),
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
            "tcweb_floater", "fbmw_floater"}


def _is_side_sector(key):
    return (key in _NON_GEO or "floater" in key or "meso" in key
            or "hemisphere" in key or key.endswith(("_nh", "_sh")))


# ---------------------------------------------------------------------------
# Regions -- the COD-style drill-down.
#
# A bird's sectors all on one map is unreadable: GOES-East draws 29 boxes, most
# of them stacked over the lower 48. So the map opens as an INDEX of regions,
# and picking one rebuilds it as that region's own view -- its sectors only, at
# its own extent, with imagery refetched there (a CONUS child view lands near
# 24 px/deg against the 4 px/deg of the whole-bird map, so it is genuinely
# sharper rather than just zoomed).
#
# Membership is geometric, NOT a hand-kept list: a sector belongs to the first
# region that contains most of it. Order therefore matters -- land regions come
# before the ocean basins they sit in, so 'Canada: Atlantic' lands in Canada
# rather than the Atlantic. A sector that no region claims (a continental view
# like 'North America') stays a direct pick on the index.
SAT_REGIONS = OrderedDict((
    ("CONUS",                 [-127.0, -65.0, 22.0, 52.0]),
    ("Canada",                [-142.0, -52.0, 41.0, 75.0]),
    ("Alaska",                [-172.0, -128.0, 51.0, 72.0]),
    ("Hawaii",                [-165.0, -152.0, 17.0, 24.0]),
    ("Mexico",                [-118.0, -85.0, 13.0, 33.0]),
    ("Caribbean / C. America", [-95.0, -58.0, 5.0, 28.0]),
    ("Europe",                [-15.0, 45.0, 33.0, 73.0]),
    ("Middle East",           [25.0, 70.0, 10.0, 45.0]),
    ("Africa",                [-22.0, 55.0, -37.0, 38.0]),
    ("E. Asia",               [95.0, 168.0, 5.0, 55.0]),
    ("SE Asia / Indonesia",   [90.0, 150.0, -14.0, 25.0]),
    ("Australia / NZ",        [108.0, 182.0, -50.0, -8.0]),
    ("Eastern Pacific",       [-165.0, -95.0, 0.0, 35.0]),
    ("Atlantic",              [-85.0, -8.0, 0.0, 55.0]),
    ("Indian Ocean",          [38.0, 105.0, -35.0, 28.0]),
))
_REGION_MIN = 3        # fewer members than this and the page isn't worth a click
_REGION_CLAIM = 0.6    # fraction of a sector that must fall inside its region


def _box_frac_inside(box, region):
    """Fraction of `box`'s area that lies inside `region`."""
    ox = max(0.0, min(box[1], region[1]) - max(box[0], region[0]))
    oy = max(0.0, min(box[3], region[3]) - max(box[2], region[2]))
    return (ox * oy) / max(1e-9, (box[1] - box[0]) * (box[3] - box[2]))


# ---------------------------------------------------------------------------
# The drilled-in level: one box's own frame.
#
# A pick reframes the map on that box and refetches the loop there, and
# SIZING it is the whole trick. The region views run at
# 24 px/deg -- COARSER than the imagery draped on them: SLIDER's deepest CONUS
# tiles are the 2 km ABI grid (~55 px/deg at mid-latitudes) and RainViewer's are
# about 1 km, so a sector drawn 8 deg wide inside a 60-deg region frame throws
# away more than half the detail the feeds already published. Reframing on the
# box recovers it -- and costs FEWER tiles, not more: the block covering a small
# extent at the deepest zoom is smaller than the one that covered the region
# (the zoom clamps in _slider_block / _rv_zoom_for do the rest).
_ZOOM_TARGET_PX = 1200.0     # panel width a drilled-in frame aims for
# px/deg ceiling. Past roughly 4x the native pixel the extra output is pure
# upsampling, and the basemap PNG (and its coastline overlay) are rendered at
# this same density, so it is what a tight box pays for.
_ZOOM_PPD_CEIL = 240.0
_ZOOM_PAD_FRAC = 0.08        # air around the box, so what you drilled into is
                             # not flush against the edge of the frame


def zoom_frame(box, pad_frac=_ZOOM_PAD_FRAC):
    """Map extent for a drilled-in view of `box`: padded, and clamped off the
    poles and the dateline the same way the region frames are."""
    lon0, lon1, lat0, lat1 = (float(v) for v in box[:4])
    px = max(0.2, (lon1 - lon0) * pad_frac)
    py = max(0.2, (lat1 - lat0) * pad_frac)
    return [max(-179.9, lon0 - px), min(179.9, lon1 + px),
            max(-85.0, lat0 - py), min(85.0, lat1 + py)]


def zoom_ppd(extent):
    """px/deg for a drilled-in frame -- about _ZOOM_TARGET_PX wide, capped."""
    span = max(0.25, float(extent[1]) - float(extent[0]))
    return min(_ZOOM_PPD_CEIL, max(6.0, _ZOOM_TARGET_PX / span))


def zoom_is_worth_it(box, frame, thresh=0.85):
    """False when `box` is most of `frame` already: drilling in would hand back
    the same picture with a Back button over it, and spend a whole loop's worth
    of requests doing it."""
    if not frame:
        return True
    return not ((box[1] - box[0]) >= thresh * (frame[1] - frame[0])
                and (box[3] - box[2]) >= thresh * (frame[3] - frame[2]))


# The sector you drilled INTO is not a box on its own page. As a SectorBoxItem
# it was a hover-and-click target for the view you were already standing in --
# clicking it lit the box under your feet and nothing else -- and on a frame
# that is 86% one sector it swallowed the cursor everywhere.
#
# Its edge used to be drawn anyway, as a dotted rectangle inset in the frame's
# padding, on the argument that it is where Generate actually crops. It isn't
# worth it: over live imagery that rectangle reads as something IN the weather,
# and a line the picture didn't put there is worse than an unmarked crop. The
# crumb already says the loop is fetched at this sector's own extent, and the
# graticule now says where every edge on screen is.


def group_sectors_by_region(geo, regions=None):
    """Split {key: (label, box)} into (regions, loose).

    `regions` is {region name: {key: (label, box)}} in definition order, only
    for regions that earned at least _REGION_MIN sectors; `loose` holds the rest
    (unclaimed whole-domain views like CONUS, and the one-off sectors whose
    region is too thin to deserve a page of its own -- Cocos, Cape Verde,
    Hawaii, Guam)."""
    defs = SAT_REGIONS if regions is None else regions
    claimed = OrderedDict((name, {}) for name in defs)
    loose = {}
    for key, (label, box) in geo.items():
        for name, region in defs.items():
            if _box_frac_inside(box, region) >= _REGION_CLAIM:
                claimed[name][key] = (label, box)
                break
        else:
            loose[key] = (label, box)
    regions = OrderedDict()
    for name, members in claimed.items():
        if len(members) >= _REGION_MIN:
            regions[name] = members
        else:
            loose.update(members)
    return regions, loose


def region_extent(members, pad=1.5):
    """Framing box for a region view: its members' union, padded."""
    boxes = [b for _l, b in members.values()]
    return [min(b[0] for b in boxes) - pad, max(b[1] for b in boxes) + pad,
            max(-85.0, min(b[2] for b in boxes) - pad),
            min(85.0, max(b[3] for b in boxes) + pad)]


# ---------------------------------------------------------------------------
# Basemap rendering (lazy cartopy) + cache
# ---------------------------------------------------------------------------
def _basemap_path(extent, ppd, kind="bm"):
    tag = hashlib.md5(
        f"v{_PAL_VERSION}|{[round(v, 3) for v in extent]}|{round(ppd, 2)}"
        .encode()).hexdigest()[:12]
    return os.path.join(CACHE_DIR, f"{kind}_{tag}.png")


def _geo_figure(extent, ppd, facecolor):
    """(fig, ax, scale) for `extent` at `ppd` px/degree, with the axes filling
    the whole canvas. add_axes([0,0,1,1]) + figsize matched to the extent aspect
    = the saved PNG maps linearly px<->degrees with zero margins (the scene
    transform relies on this exactness)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs

    lon0, lon1, lat0, lat1 = extent
    dpi = 100
    fig = plt.figure(figsize=((lon1 - lon0) * ppd / dpi,
                              (lat1 - lat0) * ppd / dpi), dpi=dpi)
    fig.patch.set_facecolor(facecolor)
    ax = fig.add_axes([0, 0, 1, 1],
                      projection=ccrs.PlateCarree(central_longitude=(lon0 + lon1) / 2))
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor(facecolor)
    ax.axis("off")
    return fig, ax, ("10m" if (lon1 - lon0) < 20 else "50m")


def _add_geo_lines(ax, scale):
    """Draw coast, national borders and the state/province mesh on `ax`.

    ONE helper for both layers on purpose. The basemap and the transparent
    layer that goes back over live imagery are two separate renders of the same
    geography, and when they were styled separately the lines visibly changed
    the moment imagery landed -- slate and amber under a bare map, something
    else on top of the clouds. Same colors and weights from one place means the
    imagery arrives and the geography just stays put.

    THREE WEIGHTS, EACH WRAPPED. Geography over satellite imagery has to survive
    both extremes in the same frame: a 0.35 px slate line vanishes into a white
    overshooting top, and a white one vanishes into a sunlit deck just as
    completely. Every line is therefore cyan wrapped in a black stroke a couple
    of pixels wider, which reads against cloud, land and night ocean alike. Two
    colors, and the hierarchy is carried by weight plus which cyan: the theme
    cyan on the ocean/land boundary, a deeper one on the political lines (see
    the palette).

    Cores are wider than the old light strokes were. The wrap is what the eye
    picks up on a bright deck, and at 0.6 px the cyan inside it washed out to a
    plain black line -- the color only survives if the core clears a pixel of
    its own. Each wrap stays ~0.8 px per side, enough to key the line against
    cloud without thickening the mesh into a smear.
    """
    import matplotlib.patheffects as pe
    import cartopy.feature as cfeature

    def _lines(feature, color, lw, wrap=1.7, alpha=1.0, z=3):
        ax.add_feature(
            feature, facecolor="none", edgecolor=color, linewidth=lw,
            alpha=alpha, zorder=z,
            path_effects=[pe.withStroke(linewidth=lw + wrap,
                                        foreground=PAL["m_line_wrap"],
                                        alpha=0.85)])

    # States and provinces first: they are the densest layer, so the coast and
    # the international borders draw over them where they run together (the
    # Great Lakes shoreline, the 49th parallel).
    try:
        _lines(cfeature.STATES.with_scale(scale), PAL["m_state_hi"], 0.9,
               wrap=1.5, alpha=0.95)
    except Exception:
        pass   # states shapefile unavailable at this scale -- cosmetic only
    _lines(cfeature.BORDERS.with_scale(scale), PAL["m_border_hi"], 1.1,
           wrap=1.7, z=3.1)
    _lines(cfeature.COASTLINE.with_scale(scale), PAL["m_coast_hi"], 1.4,
           wrap=1.8, z=3.2)


def _render_basemap(png_path, extent, ppd):
    import matplotlib.pyplot as plt
    import cartopy.feature as cfeature

    fig, ax, scale = _geo_figure(extent, ppd, PAL["m_ocean"])
    ax.add_feature(cfeature.LAND.with_scale(scale),
                   facecolor=PAL["m_land"], edgecolor="none", zorder=1)
    ax.add_feature(cfeature.LAKES.with_scale(scale), facecolor=PAL["m_ocean"],
                   edgecolor=PAL["m_coast_hi"], linewidth=0.3, zorder=2)
    _add_geo_lines(ax, scale)
    ax.gridlines(draw_labels=False, xlocs=range(-180, 181, 10),
                 ylocs=range(-90, 91, 10), color=PAL["m_grid"],
                 linewidth=0.35, linestyle=(0, (2, 4)), zorder=4)

    os.makedirs(os.path.dirname(png_path), exist_ok=True)
    fig.savefig(png_path, dpi=100, facecolor=fig.get_facecolor())
    plt.close(fig)


def _render_geo_lines(png_path, extent, ppd):
    """Coastlines/borders/states ALONE on a transparent canvas, same pixel grid
    as the basemap for this (extent, ppd).

    The embedded panels drape live imagery over the basemap, which buries every
    coastline under the clouds; this is the layer that goes back on top. No land
    fill and no graticule — over real imagery those would only mute it. The
    lines themselves are _add_geo_lines', the same ones the basemap under the
    imagery drew, so nothing about the geography changes when a frame lands.
    """
    import matplotlib.pyplot as plt

    fig, ax, scale = _geo_figure(extent, ppd, "none")
    fig.patch.set_alpha(0.0)
    ax.patch.set_alpha(0.0)
    _add_geo_lines(ax, scale)

    os.makedirs(os.path.dirname(png_path), exist_ok=True)
    fig.savefig(png_path, dpi=100, transparent=True)
    plt.close(fig)


def _ensure_basemap_png(path, extent, ppd, lines=False):
    """Render the basemap (or the transparent geography-lines layer) to `path`
    if it isn't cached yet, and return the path. Pure file/matplotlib/cartopy
    work — NO Qt — so it is safe to call from a worker thread (the first render
    of a given extent can trigger a cartopy Natural Earth shapefile download
    over the network, which must never block the GUI thread)."""
    if not os.path.exists(path):
        (_render_geo_lines if lines else _render_basemap)(path, extent, ppd)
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
        # The embedded panels mark the GUI's current sector here: with the live
        # imagery drawn AS the map there is no preview pane left to say which
        # sector is selected, so the box itself has to.
        self._pen_sel = QPen(QColor(PAL["cyan_hi"]))
        self._pen_sel.setWidthF(2.2)
        self._pen_sel.setCosmetic(True)
        s = QColor(PAL["cyan_hi"]); s.setAlpha(34)
        self._brush_sel = QBrush(s)
        self.selected = False
        self.set_hot(False)

    def set_selected(self, on):
        self.selected = bool(on)
        self.set_hot(False)

    def set_hot(self, hot):
        if hot:
            pen, brush = self._pen_hot, self._brush_hot
        elif self.selected:
            pen, brush = self._pen_sel, self._brush_sel
        else:
            pen, brush = self._pen_idle, self._brush_idle
        self.setPen(pen)
        self.setBrush(brush)

    def hoverEnterEvent(self, ev):
        self.set_hot(True)
        self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False)
        self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def activate(self, scene_pos=None):
        """A click landed on this box. Named rather than left in
        mousePressEvent because a press is no longer a click: the view holds
        every left press until the release says whether the hand travelled
        (see SectorMapView.mousePressEvent), so that a drag can pan the map
        instead of picking whatever it started over.

        `scene_pos` is where the click landed. Most targets do not care -- the
        box IS the answer -- but the full-panel catchers are nothing but the
        position, so every activate() takes it and most ignore it.

        There is deliberately no mousePressEvent left on any of these items.
        The view no longer forwards a left press to the scene at all, so one
        would be unreachable code that fires a SECOND pick the day anybody
        restores the forwarding.
        """
        self.owner.on_pick(self.key, self.label)

    def readout_text(self):
        return f"{self.label}   —   {fmt_extent(self.extent)}"


class RegionBoxItem(QGraphicsRectItem):
    """A region tile on the index map: click drills into that region's own view
    instead of picking a sector. Drawn heavier than a sector box and captioned
    with the region name and how many sectors it holds, so the index reads as a
    menu rather than as more boxes to aim at."""

    def __init__(self, name, count, extent, rect, owner):
        super().__init__(rect)
        self.key, self.label, self.extent = name, name, extent
        self.name, self.count, self.owner = name, count, owner
        self.setZValue(2e5)          # under the sector boxes, over the imagery
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{name} — {count} sectors\nClick to open this region")
        p = QColor(PAL["cyan"]); p.setAlpha(230)
        self._pen_idle = QPen(p); self._pen_idle.setWidthF(2.0)
        self._pen_idle.setCosmetic(True)
        self._pen_hot = QPen(QColor(PAL["cyan_hi"]))
        self._pen_hot.setWidthF(3.4); self._pen_hot.setCosmetic(True)
        c = QColor(PAL["cyan"]); c.setAlpha(16)
        self._brush_idle = QBrush(c)
        h = QColor(PAL["cyan_hi"]); h.setAlpha(58)
        self._brush_hot = QBrush(h)
        self._tag = QGraphicsSimpleTextItem(f"{name}  ({count})", self)
        f = QFont(); f.setPointSizeF(10); f.setBold(True)
        self._tag.setFont(f)
        self._tag.setPos(rect.left() + 6, rect.top() + 4)
        self.selected = False
        self.set_hot(False)

    def set_selected(self, on):
        """The GUI's selected sector lives in here — mark the way in."""
        self.selected = bool(on)
        self.set_hot(False)

    def set_hot(self, hot):
        self.setPen(self._pen_hot if hot or self.selected else self._pen_idle)
        self.setBrush(self._brush_hot if hot else self._brush_idle)
        self._tag.setBrush(QBrush(QColor(
            PAL["cyan_hi"] if hot or self.selected else PAL["cyan"])))

    def hoverEnterEvent(self, ev):
        self.set_hot(True)
        self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False)
        self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def activate(self, scene_pos=None):
        """A click landed on this region tile — see SectorBoxItem.activate."""
        self.owner.enter_region(self.name)

    def readout_text(self):
        return (f"{self.name}   —   {self.count} sectors   ·   "
                f"click to open this region")


class SideButton(QPushButton):
    """A sector's entry in the list beside the map.

    Every box on the map gets one, because the map alone is a poor index of
    itself: the sectors overlap heavily (COD-style, smallest-on-top), so the
    only way to reach a buried one with the cursor is to know it is there and
    right-click for the stack. The list is the flat, complete view — hovering a
    row lights its box on the map, clicking it picks the sector."""

    def __init__(self, key, label, owner):
        super().__init__(label)
        self.key, self.label, self.owner = key, label, owner
        self._full_label = label
        self.selected = False
        self.setToolTip(label)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # The column decides the width, never the label: a long floater label
        # ("Mesoscale Floater 1 · 37.0N 100.0W (05Z)") used to set the list's
        # minimum width and run off the window's edge.
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Fixed)
        self._restyle()

    def set_selected(self, on):
        self.selected = bool(on)
        self._restyle()

    def _restyle(self):
        # Quiet at rest, filled when picked. A column of fourteen accent-filled
        # rows gave the picked one nothing to stand out against.
        if self.selected:
            body = (f"background:{PAL['accent']}; color:{PAL['text']}; "
                    f"border:1px solid {PAL['cyan_hi']}; font-weight:bold;")
        else:
            body = (f"background:{PAL['surface_hi']}; color:{PAL['text']}; "
                    f"border:1px solid {PAL['border']}; font-weight:normal;")
        self.setStyleSheet(
            f"QPushButton {{ text-align:left; padding:4px 8px; {body} }}"
            f"QPushButton:hover {{ background:{PAL['hover']}; "
            f"border:1px solid {PAL['cyan']}; color:{PAL['cyan_hi']}; }}")
        self._elide_to_width()

    def setText(self, text):
        # Callers elide to a guessed column width with the font as it was
        # before the stylesheet landed; re-elide to the row's real width.
        full = str(text)
        if full.endswith("…") and self._full_label.startswith(full[:-1]):
            full = self._full_label   # a caller's pre-elided base label
        self._raw_text = full
        super().setText(text)
        self._elide_to_width()

    def _elide_to_width(self):
        w = self.width() - 20            # 8 px padding + 1 px border, each side
        if w <= 20 or not self.isVisible():
            return
        self.ensurePolished()
        raw = getattr(self, "_raw_text", self._full_label)
        text = self.fontMetrics().elidedText(
            raw, Qt.TextElideMode.ElideRight, w)
        self.setToolTip(raw)
        if text != self.text():
            QPushButton.setText(self, text)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide_to_width()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._elide_to_width()

    def enterEvent(self, ev):
        self.owner.on_side_hover(self.key, True)
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self.owner.on_side_hover(self.key, False)
        super().leaveEvent(ev)


class StationDotItem(QGraphicsEllipseItem):
    """A point site (sounding station): constant-size dot + code tag that
    don't scale with zoom, hover ring, click to pick.

    `secondary` draws the quieter variant used for the ~1300 forecast-only
    BUFKIT sites: a smaller, dimmer dot whose tag stays hidden until the view
    is zoomed in far enough for the labels not to collide."""

    R = 4.0
    R_SECONDARY = 2.6

    def __init__(self, code, city, icao, lat, lon, pos, owner,
                 secondary=False, note=""):
        super().__init__(-self.R, -self.R, 2 * self.R, 2 * self.R)
        self.key, self.label, self.owner = code, code, owner
        self.city, self.icao, self.lat, self.lon = city, icao, lat, lon
        self.setPos(pos)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pen_hot = QPen(QColor(PAL["cyan_hi"])); self._pen_hot.setWidthF(2.2)
        self._brush_hot = QBrush(QColor(PAL["cyan_hi"]))
        self._tag = QGraphicsSimpleTextItem(code, self)
        f = QFont(); f.setPointSizeF(7.5); self._tag.setFont(f)
        self.set_secondary(secondary, note)

    def set_secondary(self, secondary, note=""):
        """Set (or change) the dot's rank. Changeable after the fact because
        the sounding picker only learns which sites actually flew at the
        selected cycle once the live roster lands off-thread, and rebuilding
        the scene for that would blink the basemap out from under the user."""
        self.secondary = secondary = bool(secondary)
        self.note = note
        r = self.r = self.R_SECONDARY if secondary else self.R
        self.setRect(-r, -r, 2 * r, 2 * r)
        self.setZValue(4e6 if secondary else 5e6)   # above every sector box
        self.setToolTip(f"{self.key} — {self.city} ({self.icao})"
                        + (f"\n{note}" if note else ""))
        p = QColor(PAL["cyan"]); p.setAlpha(120 if secondary else 220)
        self._pen_idle = QPen(p); self._pen_idle.setWidthF(1.0 if secondary else 1.2)
        c = QColor(PAL["cyan"]); c.setAlpha(60 if secondary else 110)
        self._brush_idle = QBrush(c)
        self._tag.setPos(r + 2, -r - 3)
        self._tag.setVisible(not secondary
                             or bool(getattr(self.owner, "_tags_on", True)))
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

    def activate(self, scene_pos=None):
        """A click landed here — see SectorBoxItem.activate for why a press
        is no longer a click."""
        self.owner.on_pick(self.key, self.label)

    def readout_text(self):
        ns = "S" if self.lat < 0 else "N"
        ew = "W" if self.lon < 0 else "E"
        return (f"{self.key} — {self.city} ({self.icao})   ·   "
                f"{abs(self.lat):.2f}°{ns} {abs(self.lon):.2f}°{ew}"
                + (f"   ·   {self.note}" if getattr(self, "note", "") else ""))


class MesoFootprintItem(QGraphicsPolygonItem):
    """Live mesoscale-floater footprint: the actual (tilted, off-nadir) meso
    scan box drawn from its true corner lon/lats. Amber + dashed so it reads as
    a moving target next to the fixed cyan sectors. Click picks the sector."""

    def __init__(self, key, label, center, valid, poly_pts, owner, box=None):
        super().__init__(QPolygonF(poly_pts))
        self.key, self.label, self.owner = key, label, owner
        self.center, self.valid = center, valid
        # live lat/lon box [W,E,S,N] so hover/selection previews can crop the
        # imagery to where this meso is scanning RIGHT NOW
        self.extent = list(box) if box and len(box) == 4 else None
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

    def activate(self, scene_pos=None):
        """A click landed here — see SectorBoxItem.activate for why a press
        is no longer a click."""
        self.owner.on_pick(self.key, self.label)

    def readout_text(self):
        clat, clon = self.center
        return (f"{self.label} (live)   —   center {abs(clat):.2f}°"
                f"{'S' if clat < 0 else 'N'} {abs(clon):.2f}°"
                f"{'W' if clon < 0 else 'E'}   ·   valid {self.valid}")


def storm_floater_key(key):
    """Is `key` a tropical storm-floater sector (not a GOES meso floater)?"""
    return isinstance(key, str) and key.endswith("floater")


def storm_matches(storm, arg):
    """Does a typed/picked storm argument ('WP242026', '24W', 'dujuan') name
    this located system? The card's storm box is free text, so this is as
    forgiving as sat.resolve_wpac_storm's exact tiers and no more."""
    a = str(arg or "").strip().upper()
    return bool(a) and a in (str(storm.get("id", "")).upper(),
                             str(storm.get("desig", "")).upper(),
                             str(storm.get("name", "")).upper())


_NUMBER_WORDS = re.compile(
    r"(?:ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT|NINE|TEN|ELEVEN|TWELVE|"
    r"THIRTEEN|FIFTEEN|EIGHTEEN|TEEN|TEE|TWENTY|THIRTY|FORTY)+[A-Z]?")


def storm_short_label(storm):
    """What a storm is called in one word or two: its name once it has one,
    'TD 17E' while it is still a numbered depression, 'Invest 97E' before
    that. The b-decks carry an unnamed system as its number spelled out
    ('SEVENTEEN', 'SEVENTEE' truncated) or, via sat._norm_system, as the
    designation itself, and neither is a name."""
    desig = str(storm.get("desig") or "").strip()
    name = str(storm.get("name") or "").strip()
    if storm.get("kind") == "invest":
        return f"Invest {desig or name or storm.get('id', '')}".strip()
    bare = re.sub(r"[^A-Z]", "", name.upper())
    if (not name or not bare or name.upper() == desig.upper()
            or bare in ("TD", "DEPRESSION", "INVEST")
            or _NUMBER_WORDS.fullmatch(bare)):
        return f"TD {desig or name or storm.get('id', '')}".strip()
    return name


class StormFootprintItem(QGraphicsRectItem):
    """Where a storm floater would point right now: the +/- box the render
    crops to, centered on the dead-reckoned best-track fix. One per active
    system on the map, so aiming the floater is pointing at the storm.

    Amber like the meso footprints (this one moves too), but a plain lat/lon
    rectangle with the center marked -- a floater box is cut in lat/lon, not
    scanned off-nadir. `key` is '<floater sector>@<ATCF id>': several storms
    share the one floater sector, and the map needs to tell their boxes apart.
    `sector_key` is the sector the pick actually selects."""

    def __init__(self, sector_key, storm, title, rect, center_pos, owner,
                 box=None, on_top=True):
        super().__init__(rect)
        self.sector_key, self.storm, self.owner = sector_key, storm, owner
        self.key = f"{sector_key}@{storm['id']}"
        self.label = title
        self.extent = list(box) if box and len(box) == 4 else None
        self.selected = False
        # On the index nothing smaller is drawn, and the storm has to beat the
        # region tile it sits on. Inside a region it takes its place in the
        # smallest-on-top stack like any other box, or a 15-degree footprint
        # would bury every island sector under it.
        area = max(1e-6, float(rect.width()) * float(rect.height()))
        if self.extent:
            area = max(1e-6, (self.extent[1] - self.extent[0])
                       * (self.extent[3] - self.extent[2]))
        self.setZValue(4.1e6 if on_top else 1e6 / area)
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self.readout_text())
        p = QColor(PAL["amber"]); p.setAlpha(230)
        self._pen_idle = QPen(p); self._pen_idle.setWidthF(1.8)
        self._pen_idle.setCosmetic(True)
        self._pen_idle.setStyle(Qt.PenStyle.DashLine)
        self._pen_hot = QPen(QColor(PAL["amber_hi"])); self._pen_hot.setWidthF(2.8)
        self._pen_hot.setCosmetic(True)
        self._pen_sel = QPen(QColor(PAL["amber_hi"])); self._pen_sel.setWidthF(2.2)
        self._pen_sel.setCosmetic(True)
        c = QColor(PAL["amber"]); c.setAlpha(30)
        self._brush_idle = QBrush(c)
        h = QColor(PAL["amber_hi"]); h.setAlpha(80)
        self._brush_hot = QBrush(h)
        # constant-size center mark and name tag
        self._dot = QGraphicsEllipseItem(-3.5, -3.5, 7, 7, self)
        self._dot.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self._dot.setPos(center_pos)
        self._dot.setPen(QPen(QColor("#000000")))
        vmax = storm.get("vmax")
        wind = f" · {int(round(vmax))} kt" if vmax else ""
        self._tag = QGraphicsSimpleTextItem(f"{storm.get('name', '')}{wind}",
                                            self)
        self._tag.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        f = QFont(); f.setPointSizeF(8.0); f.setBold(True); self._tag.setFont(f)
        self._tag.setPos(rect.topLeft())
        # Above the box, not across its top edge: the tag is screen-sized, so
        # the lift is in pixels and rides the item's own transform.
        self._tag.setTransform(QTransform.fromTranslate(0.0, -15.0))
        self._hot = False
        self._restyle()

    def _restyle(self):
        hot = self._hot
        self.setPen(self._pen_hot if hot else
                    self._pen_sel if self.selected else self._pen_idle)
        self.setBrush(self._brush_hot if hot else self._brush_idle)
        ink = QBrush(QColor(PAL["amber_hi"] if (hot or self.selected)
                            else PAL["amber"]))
        self._tag.setBrush(ink)
        self._dot.setBrush(ink)

    def set_hot(self, hot):
        self._hot = bool(hot)
        self._restyle()

    def set_selected(self, on):
        self.selected = bool(on)
        self._restyle()

    def hoverEnterEvent(self, ev):
        self.set_hot(True); self.owner.on_hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self.set_hot(False); self.owner.on_hover(None)
        super().hoverLeaveEvent(ev)

    def activate(self, scene_pos=None):
        """A click landed here — see SectorBoxItem.activate for why a press
        is no longer a click."""
        self.owner.on_pick_storm(self.key)

    def readout_text(self):
        st = self.storm
        lat, lon = float(st["lat"]), float(st.get("lon180", st["lon"]))
        vmax = st.get("vmax")
        bits = [f"{self.label}",
                f"center {abs(lat):.1f}°{'S' if lat < 0 else 'N'} "
                f"{abs(lon):.1f}°{'W' if lon < 0 else 'E'}"]
        if vmax:
            bits.append(f"{int(round(vmax))} kt")
        if st.get("valid"):
            dr = st.get("dr_h") or 0
            bits.append(f"{st['valid']} fix" + (f" +{dr:g} h" if dr else ""))
        return "   ·   ".join(bits)


class _MesoSignals(QObject):
    """Carries the off-thread live-meso fetch result back to the GUI thread."""
    ready = pyqtSignal(str, object)


class _BasemapSignals(QObject):
    """Carries the off-thread basemap-render result back to the GUI thread.
    `ready` payload is the rendered PNG path; `failed` carries an error string."""
    ready = pyqtSignal(str)
    failed = pyqtSignal(str)


def fmt_extent(e):
    def lon(v): return f"{abs(v):g}°{'W' if v < 0 else 'E'}"
    def lat(v): return f"{abs(v):g}°{'S' if v < 0 else 'N'}"
    return f"{lon(e[0])}–{lon(e[1])}, {lat(e[2])}–{lat(e[3])}"


# Graticule labels. Same shape as fmt_extent's, with the two cases an extent
# corner never lands on spelled out: the prime meridian and the equator take no
# hemisphere (0°E is a compass reading, not a place), and ±180 is one line, so
# it is named for the meridian it is rather than for the side you approached
# it from.
def _lon_label(v):
    w = ((v + 180.0) % 360.0) - 180.0
    if abs(w) < 1e-6:
        return "0°"
    if abs(abs(w) - 180.0) < 1e-6:
        return "180°"
    return f"{abs(w):g}°{'W' if w < 0 else 'E'}"


def _lat_label(v):
    if abs(v) < 1e-6:
        return "0°"
    return f"{abs(v):g}°{'S' if v < 0 else 'N'}"


def _grat_ink(alpha):
    """The theme cyan at `alpha` -- the graticule's own weight of it."""
    c = QColor(PAL["cyan"])
    c.setAlpha(alpha)
    return c


# The data bar's one line, in the products' own words. Deliberately a COPY of
# fb_databar.bar_text rather than an import: fb_databar pulls matplotlib in at
# module scope, and the GUI must not pay a matplotlib import to open a window.
# test_sat_preview pins the two to the same answer so the copy cannot drift.
_DATABAR_SEP = "  |  "
# str.upper() maps the MICRO SIGN to a Greek capital Mu, which sets as a plain
# M -- so "(10.3µm)" came out of the caps pass reading "(10.3 MM)", relabelling
# micrometres as millimetres under every IR and WV channel on the menu. The
# whole unit is held, not just the sign: "µM" keeps the prefix but is
# micromolar, and a wavelength is not a concentration.
_DATABAR_KEEP = ("µm", "μm")
# The house credit that closes the strip's line (Evan, 2026-09-22: the bare
# imagery carries "Chart by Evan J. Lane · FROSTBYTE" in the strip's cyan). A
# copy of fb_banner.LITE_BRAND for the same no-matplotlib reason as the rule
# above; test_sat_preview pins the two together. It is NOT part of
# _databar_line, which stays the caption fb_databar.bar_text is pinned to.
_DATABAR_CREDIT = "Chart by Evan J. Lane  \u00b7  FROSTBYTE"


def _databar_fit_text(fm, caption, avail):
    """The strip's line as it will be DRAWN in `avail` px at `fm`'s size:
    the caption, the pipe, the credit -- and when that is too long even at
    the floor size, the CAPTION gives the characters up, not the credit. The
    full caption still reads in the line under the map; the credit is only
    ever on the picture. A tile too narrow for the credit alone elides the
    whole line from the right, as before."""
    tail = f"{_DATABAR_SEP}{_DATABAR_CREDIT}"
    full = f"{caption}{tail}" if caption else _DATABAR_CREDIT
    if fm.horizontalAdvance(full) <= avail:
        return full
    room = avail - fm.horizontalAdvance(tail)
    if caption and room >= fm.horizontalAdvance("M" * 6):
        return fm.elidedText(caption, Qt.TextElideMode.ElideRight,
                             int(room)) + tail
    return fm.elidedText(full, Qt.TextElideMode.ElideRight, int(avail))


def _databar_line(ident, valid, res=None):
    """'GOES-EAST · CLEAN IR WINDOW (10.3 µm)  ·  2.0 KM  |  2026-08-06 22:30 UTC'.

    `res` joins the IDENTITY half, where COD sets theirs and where fb_databar
    puts it -- the panel and the rendered products must read the same or the
    copy has drifted, which is what test_sat_preview pins."""
    ident = (ident or "").strip()
    res = (res or "").strip()
    if ident and res:
        ident = f"{ident}  \u00b7  {res}"
    elif res:
        ident = res
    parts = [p for p in (ident, (valid or "").strip()) if p]
    s, out, i = _DATABAR_SEP.join(parts), [], 0
    while i < len(s):
        for tok in _DATABAR_KEEP:
            if s.startswith(tok, i):
                out.append(tok)
                i += len(tok)
                break
        else:
            out.append(s[i].upper())
            i += 1
    return "".join(out)


# --- the FrostByte mark, for the panels ------------------------------------
# The rendered products stamp it through sat._frost_title_header; the live
# panels had nothing, so a frame saved off the map -- a PNG, or every frame of
# a GIF or an MP4 -- left the building unsigned. It is scene furniture here
# rather than pixels burned into the drape, for the same three reasons the
# data bar is: it stays crisp at any zoom, it is not baked into the frames the
# animation scrubs, and _render_panel draws the scene, so it rides every save
# without a call site of its own.
_WM_PIXMAP = {}


def _watermark_pixmap():
    """The ghosted FrostByte emblem as a QPixmap, or None.

    fb_watermark owns the art and the ghosting (it is the same asset the
    products stamp, so the live map and the file it renders cannot end up
    wearing two different marks). Built once; QPixmap needs the GUI thread,
    and every caller here is on it."""
    if "pm" in _WM_PIXMAP:
        return _WM_PIXMAP["pm"]
    pm = None
    try:
        import numpy as _np
        from fb_watermark import resolve_watermark
        arr = resolve_watermark()
        if arr is not None:
            a = _np.ascontiguousarray(_np.asarray(arr, dtype=_np.uint8))
            h, w = a.shape[:2]
            img = QImage(a.data, w, h, 4 * w,
                         QImage.Format.Format_RGBA8888).copy()
            pm = QPixmap.fromImage(img)
    except Exception as e:                                   # noqa: BLE001
        print(f"[sector_map] watermark unavailable "
              f"({type(e).__name__}: {e})", file=sys.stderr)
    _WM_PIXMAP["pm"] = pm
    return pm


# How the FALLBACK save signs and labels a frame. _render_panel draws the
# scene, which already carries all of this as vector items; this is for the
# one path that cannot -- when the scene has been rebuilt out from under the
# player, so there is no panel left whose rectangle would match the frames the
# player is still holding. It gets the identity (what, when, who) painted into
# the raster. What it still cannot have is the graticule: the degrees are laid
# out against a panel's extent, and the extent is exactly what has gone.
_STAMP_BAR_FRAC = 0.032
_STAMP_BAR_MIN = 14
_STAMP_BAR_MAX = 28


def stamp_frame_furniture(img, line):
    """A COPY of `img` with the data bar along its foot and the mark in its
    bottom-right corner. Never raises: an unstamped frame beats no frame."""
    if img is None or img.isNull():
        return img
    try:
        out = img.copy()
        h, w = out.height(), out.width()
        bar_h = int(min(_STAMP_BAR_MAX,
                        max(_STAMP_BAR_MIN, round(h * _STAMP_BAR_FRAC))))
        p = QPainter(out)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            floor = bar_h if line else 0
            pm = _watermark_pixmap()
            if pm is not None and not pm.isNull():
                mh = min(MapPanel._WM_MAX_PX,
                         max(MapPanel._WM_MIN_PX, h * MapPanel._WM_FRAC))
                scale = mh / max(1.0, float(pm.height()))
                mw = pm.width() * scale
                pad = MapPanel._WM_PAD_FRAC * mh
                p.drawPixmap(QRectF(w - pad - mw, h - floor - pad - mh,
                                    mw, mh), pm,
                             QRectF(0, 0, pm.width(), pm.height()))
            if line:
                p.fillRect(QRect(0, h - bar_h, w, bar_h), QColor("#000000"))
                p.fillRect(QRect(0, h - bar_h, w, max(1, bar_h // 14)),
                           QColor(PAL["cyan"]))
                f = QFont("DejaVu Sans Mono")
                f.setStyleHint(QFont.StyleHint.Monospace)
                f.setPointSizeF(MapPanel._BAR_PT)
                avail = max(1.0, w - 2 * MapPanel._BAR_PAD)
                fm = QFontMetricsF(f)
                cap = line
                line = f"{cap}{_DATABAR_SEP}{_DATABAR_CREDIT}"
                adv = fm.horizontalAdvance(line)
                if adv > avail:
                    f.setPointSizeF(max(MapPanel._BAR_PT_MIN,
                                        MapPanel._BAR_PT * avail / adv))
                    fm = QFontMetricsF(f)
                    line = _databar_fit_text(fm, cap, avail)
                p.setFont(f)
                p.setPen(QColor(PAL["cyan"]))
                p.drawText(QRect(0, h - bar_h, w, bar_h),
                           int(Qt.AlignmentFlag.AlignCenter), line)
        finally:
            p.end()
        return out
    except Exception as e:                                   # noqa: BLE001
        print(f"[sector_map] frame furniture skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return img


def _res_note(extent, cols):
    """'2.0 km' for a panel drape, or None.

    The fetches resample to the panel's own pixel grid (out_w x out_h for the
    extent), so this is what the drape actually samples at -- not the bird's
    spec, which the panel never sees at full rate anyway. A degree of latitude
    is 111.32 km, near enough for a label."""
    try:
        span = abs(float(extent[1]) - float(extent[0]))
        cols = int(cols)
        if cols < 2 or not (span > 0):
            return None
        km = span / cols * 111.32
        return f"{km:.1f} km" if km < 10 else f"{km:.0f} km"
    except Exception:
        return None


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
        # live-imagery layer (set_imagery) + its geography-lines cap
        self._img_qimg = None
        self._img_item = None
        self._lines_item = None
        self._lines_loader = None
        # data bar (set_databar): the strip along the map's foot
        self._bar_items = None
        self._bar_line = ""
        # the FrostByte mark, bottom-right above the bar (set_databar)
        self._wm_item = None
        # graticule labels (_lay_graticule): the degrees around the margin
        self._grat_items = None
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
        self._lay_graticule()
        # A scene rebuild always builds panels, so this one hook catches every
        # one of them: the fresh boxes default to visible, and the dialog
        # re-decides from where the cursor actually is.
        inval = getattr(owner, "_hover_boxes_invalidate", None)
        if inval is not None:
            inval()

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

            def _emit(which, arg):
                """Signal the GUI thread, unless nobody is listening any more.

                A render takes seconds on a cold cache, and this thread outlives
                whatever asked for it: switch birds twice quickly, or close the
                window, and the panel -- and its _BasemapSignals with it -- is
                gone by the time the PNG is ready. Touching it then raises
                RuntimeError from a daemon thread nobody is watching, which is
                noise at best and, on the way out of the process, a traceback
                over a torn-down Qt. There is no panel left to tell, so there is
                nothing to do about it.

                The signal is looked up BY NAME in here, not passed in: reaching
                for `loader.ready` is itself what raises, so doing it at the call
                site puts the one line that throws outside the guard meant to
                catch it."""
                try:
                    getattr(loader, which).emit(arg)
                except RuntimeError:
                    pass

            def _work():
                try:
                    _ensure_basemap_png(path, e2, p2)
                except Exception as exc:            # offline / cartopy / perms
                    # Log the REAL cause -- the on-screen fallback says "offline?"
                    # but a read-only cache dir or missing shapefile looks the same.
                    print(f"[sector_map] basemap render failed ({type(exc).__name__}): "
                          f"{exc}  (cache={CACHE_DIR})", file=sys.stderr)
                    _emit("failed", str(exc))
                    return
                _emit("ready", path)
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
        # A cold-cache basemap can land AFTER the imagery (the fetch is fast when
        # the tiles are warm); re-place it against the now-final pixel size.
        self._lay_graticule()
        if self._img_qimg is not None:
            self._apply_imagery()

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

    # -- live-imagery layer (the embedded panels' whole point) --------------
    # The imagery is warped/resampled into THIS panel's plate-carrée extent
    # before it gets here, so it lands pixel-for-pixel on the basemap and every
    # sector box keeps framing the same ground it always did. Alpha shows the
    # basemap through: off-disk satellite corners, echo-free radar cells.
    def set_imagery(self, qimg):
        """Drape live imagery over this panel's basemap (None clears it)."""
        self._img_qimg = qimg
        self._apply_imagery()

    def _apply_imagery(self):
        if self._cancelled:
            return
        if self._img_qimg is None:
            for attr in ("_img_item", "_lines_item"):
                item = getattr(self, attr)
                if item is not None:
                    try:
                        self.scene.removeItem(item)
                    except RuntimeError:
                        pass
                    setattr(self, attr, None)
            return
        pm = QPixmap.fromImage(self._img_qimg).scaled(
            self.width, self.height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        if self._img_item is None:
            self._img_item = self.scene.addPixmap(pm)
            self._img_item.setZValue(-9.5e8)      # over the basemap, under all
        else:
            try:
                self._img_item.setPixmap(pm)
            except RuntimeError:                  # scene.clear() got there first
                self._img_item = None
                return
        self._img_item.setPos(self.x0, self.y0)
        self._ensure_lines()

    # -- data bar ----------------------------------------------------------
    # The strip COD sets along the foot of every frame, in FrostByte's cyan:
    # black band across the map's bottom edge, one centred line of monospace
    # capitals saying what this is and when it is good for.
    #
    # THE PANEL DRAWS ITS OWN. The rendered plates get theirs from fb_databar,
    # but they also carry the banner overhead, so there the strip would be the
    # title twice and the engines opt out (sat.frost_databar). Here there is no
    # banner: the drape is bare imagery under the sector boxes, and without the
    # strip a screenshot of this panel says nothing about which bird, which
    # channel, or which minute.
    #
    # Scene items, not pixels burned into the imagery: the type stays vector
    # crisp at any zoom, the bar is not baked into the frames the animation
    # scrubs, and switching product or stepping a frame rewrites the text
    # without touching the drape.
    #
    # Qt's StyleHint.Monospace is what makes the family request a real
    # fixed-pitch face rather than whatever the desktop aliases "monospace" to.
    _BAR_H = 24.0          # scene px; the map is drawn at a fixed ppd
    _BAR_PAD = 10.0
    _BAR_RULE = 1.6
    _BAR_PT = 8.5           # the size the strip wants to be
    _BAR_PT_MIN = 6.0       # ...and the smallest it may be set to fit

    def set_databar(self, ident, valid, res=None):
        """Put (or update) the data bar along this panel's bottom edge. Either
        string may be empty; both empty clears it."""
        line = _databar_line(ident, valid, res)
        if not line:
            self.clear_databar()
            return
        if self._cancelled:
            return
        try:
            if self._bar_items is None:
                self._build_databar()
            # Kept unabridged: _place_databar may elide what it SETS, and
            # re-fitting an already-elided string would eat it a word at a time
            # every time the panel is re-laid out.
            self._bar_line = line
            self._place_databar()
            # THE MARK RIDES WITH THE BAR. Both are the furniture that makes a
            # frame legible once it has left the app -- what this is, when it
            # is good for, and who made it -- and hooking the mark here is
            # what gets it onto every sector of every bird (and the radar and
            # gauge maps) without a call site each.
            self._ensure_watermark()
            self._lay_graticule()       # the bottom row of degrees moves up
        except RuntimeError:                    # scene.clear() got there first
            self._bar_items = None

    def corner_inset(self):
        """(left, foot) scene px of the bottom-left corner that the panel's
        own furniture lays over: the latitude column down the left margin,
        and the data bar under the bottom row of longitudes. Anything burned
        into the drape's corner (the GLM strike clock) is set inside this, or
        the bar hides it and the degree labels print through it."""
        f = QFont()
        f.setPointSizeF(self._GRAT_PT)
        fm = QFontMetricsF(f)
        pad = self._GRAT_PAD
        return (pad + fm.horizontalAdvance("88\u00b0N") + pad,
                self._BAR_H + pad + fm.height() + pad)

    def clear_databar(self):
        items, self._bar_items = self._bar_items, None
        for it in (items or ()):
            try:
                self.scene.removeItem(it)
            except RuntimeError:
                pass
        self.clear_watermark()
        self._lay_graticule()

    def _build_databar(self):
        f = QFont("DejaVu Sans Mono")
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setPointSizeF(self._BAR_PT)
        rect = self.scene.addRect(
            QRectF(0, 0, self.width, self._BAR_H),
            QPen(Qt.PenStyle.NoPen), QBrush(QColor("#000000")))
        rule = self.scene.addRect(
            QRectF(0, 0, self.width, self._BAR_RULE),
            QPen(Qt.PenStyle.NoPen), QBrush(QColor(PAL["cyan"])))
        text = self.scene.addSimpleText("", f)
        text.setBrush(QBrush(QColor(PAL["cyan"])))
        # Above the imagery and the geography, below the sector boxes -- the
        # boxes are what the user is aiming with and nothing may cover them.
        for it, z in ((rect, -9.0e7), (rule, -8.9e7), (text, -8.8e7)):
            it.setZValue(z)
        self._bar_items = (rect, rule, text)

    def _place_databar(self):
        rect, rule, text = self._bar_items
        top = self.y0 + self.height - self._BAR_H
        rect.setRect(QRectF(self.x0, top, self.width, self._BAR_H))
        rule.setRect(QRectF(self.x0, top, self.width, self._BAR_RULE))

        # Fit in two moves, not a search. A centred line has nowhere to overflow
        # to, so it is SET SMALLER first -- and because the face is monospace,
        # width scales with point size, so one measurement gives the size that
        # fits instead of a loop creeping down to it. Below _BAR_PT_MIN the
        # answer stops being "smaller" and starts being unreadable, so what is
        # left is ELIDED: the region tiles and the smallest sub-panels are only
        # a couple of hundred pixels wide, and the caption line under the map
        # still carries the whole string either way.
        avail = max(1.0, self.width - 2 * self._BAR_PAD)
        f = text.font()
        f.setPointSizeF(self._BAR_PT)
        text.setFont(f)
        cap = self._bar_line
        full = (f"{cap}{_DATABAR_SEP}{_DATABAR_CREDIT}" if cap
                else _DATABAR_CREDIT)
        text.setText(full)
        w = text.boundingRect().width()
        if w > avail:
            f.setPointSizeF(max(self._BAR_PT_MIN, self._BAR_PT * avail / w))
            text.setFont(f)
            text.setText(_databar_fit_text(QFontMetricsF(f), cap, avail))
        br = text.boundingRect()
        text.setPos(self.x0 + (self.width - br.width()) / 2.0,
                    top + (self._BAR_H - br.height()) / 2.0)

    # -- the FrostByte mark ------------------------------------------------
    # BOTTOM RIGHT, the corner the simple-look render puts it in (see
    # sat._frost_title_header): the bottom left is where the provider
    # attribution and the GLM strike-time stamps land, and the live map and
    # the file it renders must not disagree about where the mark is.
    _WM_FRAC = 0.10         # of the panel's height
    _WM_MIN_PX = 16.0       # a region tile is small; the mark still shows
    _WM_MAX_PX = 140.0      # ...and a full disk is big; it stays a mark
    _WM_PAD_FRAC = 0.25     # padding, in units of the mark's own height

    def _ensure_watermark(self):
        """Put (or move) the mark in this panel's bottom-right corner."""
        if self._cancelled:
            return
        if self._wm_item is None:
            pm = _watermark_pixmap()
            if pm is None or pm.isNull():
                return
            item = self.scene.addPixmap(pm)
            # The bar's tier: over the imagery and the geography, under the
            # sector boxes -- the boxes are what the user is aiming with and
            # nothing may cover them.
            item.setZValue(-8.8e7)
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            self._wm_item = item
        self._place_watermark()

    def _place_watermark(self):
        item = self._wm_item
        if item is None:
            return
        pm = item.pixmap()
        src_h = max(1.0, float(pm.height()))
        h = min(self._WM_MAX_PX,
                max(self._WM_MIN_PX, self.height * self._WM_FRAC))
        scale = h / src_h
        item.setScale(scale)
        w = pm.width() * scale
        pad = self._WM_PAD_FRAC * h
        # Above the bar when there is one: the strip lands in the same corner,
        # and the mark was standing in it up to its ankles.
        floor = self._BAR_H if self._bar_items is not None else 0.0
        item.setPos(self.x0 + self.width - pad - w,
                    self.y0 + self.height - floor - pad - h)

    def _wm_rect(self):
        """The scene box the mark occupies, or None. The graticule steps
        around it: a number set half under the emblem is a number nobody can
        read, and every latitude is labelled on BOTH margins, so dropping the
        copy that collides loses nothing."""
        item = self._wm_item
        if item is None:
            return None
        try:
            pm = item.pixmap()
            sc = item.scale()
            pos = item.pos()
            return QRectF(pos.x(), pos.y(), pm.width() * sc, pm.height() * sc)
        except RuntimeError:
            return None

    def clear_watermark(self):
        item, self._wm_item = self._wm_item, None
        if item is not None:
            try:
                self.scene.removeItem(item)
            except RuntimeError:
                pass

    def _ensure_lines(self):
        """Put the coastlines back ON TOP of the imagery (cached transparent
        overlay, rendered off-thread on a cold cache like the basemap)."""
        if self._lines_item is not None or self._lines_loader is not None:
            return
        path = _basemap_path(self.extent, self.ppd, kind="ln")
        if os.path.exists(path):
            self._place_lines(path)
            return
        self._lines_loader = _BasemapSignals(
            self.owner if isinstance(self.owner, QObject) else None)
        self._lines_loader.ready.connect(self._place_lines)
        self._lines_loader.failed.connect(lambda _m: None)   # imagery still fine
        loader, e2, p2 = self._lines_loader, self.extent, self.ppd

        def _work():
            try:
                _ensure_basemap_png(path, e2, p2, lines=True)
                loader.ready.emit(path)
            except Exception as exc:
                print(f"[sector_map] geography overlay failed "
                      f"({type(exc).__name__}): {exc}", file=sys.stderr)
                loader.failed.emit(str(exc))
        threading.Thread(target=_work, daemon=True).start()

    def _place_lines(self, path):
        if self._cancelled or self._img_qimg is None or self._lines_item:
            return
        pm = QPixmap(path)
        if pm.isNull():
            return
        self._lines_item = self.scene.addPixmap(pm.scaled(
            self.width, self.height,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        self._lines_item.setPos(self.x0, self.y0)
        self._lines_item.setZValue(-9.0e8)        # imagery < lines < boxes

    # -- the graticule -----------------------------------------------------
    # WHERE YOU ARE, IN DEGREES.
    #
    # The basemap under the drape carries its own 10 deg grid, but the drape
    # buries it, so this is the one that goes back on top with the geography:
    # a dashed meridian and parallel at every labelled tick, and the number at
    # both ends of each.
    #
    # DASHED, AND UNDERWEIGHT ON PURPOSE. The graticule is the only line on
    # this map that is not a thing -- no coast, no border, no sector edge --
    # so it has to read as scaffolding rather than as geography, and a broken
    # line at half the coastline's weight is how a chart says that. It is the
    # same reason the drilled-in frame's old solid rectangle had to go: an
    # unbroken line over live imagery reads as something IN the weather.
    #
    # Each line stops short of the margins it is labelled in, so the numbers
    # sit at the ends of their own line instead of on top of it, and a tick
    # whose label will not fit gets neither -- a line nobody can name is just
    # something else drawn over the picture.
    #
    # The type is CONTOUR_LABEL_FS, the 8 pt the upper-air charts set their
    # decameter labels in: FrostByte's size for a number annotating somebody
    # else's field, normal weight, in the thin dark halo those carry for the
    # same reason the geography is wrapped in black -- nothing at one
    # brightness survives both night ocean and an overshooting top. The dashes
    # take a wrap of their own, softer, and they are part-transparent where
    # the numbers are not.
    _GRAT_PT = 8.0
    _GRAT_PAD = 5.0          # scene px in from the frame's edge
    _GRAT_MIN_PX = 105.0     # closest two labels on one axis may be set
    _GRAT_HALO = 1.6         # the halo's stroke, in the same scene px
    _GRAT_DASH = (4, 5)      # on, off -- in multiples of the pen's own width
    # ...and the smallest frame that gets any. The OCONUS insets under the
    # CONUS map are 240 px wide and carry one or two ticks per axis: on a
    # locator that size the numbers are furniture around a picture too small
    # to read a position off anyway. Every full panel -- index, region, and
    # every drilled-in frame (zoom_ppd targets 1200 px) -- clears it.
    _GRAT_MIN_W = 360.0
    # Degrees between labels. Whole numbers only: a graticule reading 2.5 deg
    # is a grid nobody navigates on, and the half-degree rung is there for the
    # meso floaters, whose frames are a couple of degrees across.
    _GRAT_STEPS = (0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 20.0, 30.0)

    def _grat_step(self):
        """Degrees between labels for this panel's scale. The coarsest rung is
        the fallback, so a whole-world frame still gets numbered."""
        for step in self._GRAT_STEPS:
            if step * self.ppd >= self._GRAT_MIN_PX:
                return step
        return self._GRAT_STEPS[-1]

    @staticmethod
    def _grat_ticks(a, b, step):
        """The multiples of `step` inside [a, b] -- the frame does not start on
        a round number (zoom_frame pads it off one), so the labels cannot be
        counted from its edge."""
        out, t = [], math.ceil(a / step - 1e-9) * step
        while t <= b + 1e-9:
            out.append(round(t, 6))
            t += step
        return out

    def _lay_graticule(self):
        """(Re)build the grid and its labels for this panel.

        Rebuilt outright rather than nudged: the whole graticule is two painter
        paths in four items (each wrapped in black, the way _add_geo_lines
        wraps the geography -- matplotlib's withStroke, which
        QGraphicsSimpleTextItem cannot do), so re-laying it when the data bar
        arrives and takes the bottom 24 px costs two paths.
        """
        if self._cancelled:
            return
        f = QFont()
        f.setPointSizeF(self._GRAT_PT)
        fm = QFontMetricsF(f)
        pad, step = self._GRAT_PAD, self._grat_step()
        lon0, lon1, lat0, lat1 = self.extent
        left, right = self.x0, self.x0 + self.width
        top = self.y0
        # The data bar owns the foot of the frame when there is one.
        bot = self.y0 + self.height - (self._BAR_H if self._bar_items else 0.0)
        room = (self.width >= self._GRAT_MIN_W
                and bot - top >= 4 * fm.height())
        lons = self._grat_ticks(lon0, lon1, step) if room else ()
        lats = self._grat_ticks(lat0, lat1, step) if room else ()
        # The margins the numbers are set in: the corners belong to the
        # latitude columns, and a tick whose label would land in somebody
        # else's margin is dropped -- line and number both.
        gutter = pad + max([fm.horizontalAdvance(_lat_label(v))
                            for v in lats] or [0.0]) + pad
        band = pad + fm.height() + pad
        half = fm.height() / 2

        cols, rows = [], []
        for v in lons:
            text = _lon_label(v)
            w = fm.horizontalAdvance(text)
            x = self.x0 + (v - lon0) * self.ppd
            if x - w / 2 >= left + gutter and x + w / 2 <= right - gutter:
                cols.append((x, w, text))
        for v in lats:
            y = self.y0 + (lat1 - v) * self.ppd
            if y - half >= top + band and y + half <= bot - band:
                rows.append((y, _lat_label(v)))

        wm = self._wm_rect()

        def _clear(x, baseline, w):
            """True unless this number would be set over the mark."""
            if wm is None:
                return True
            return not wm.intersects(
                QRectF(x, baseline - fm.ascent(), w, fm.height()))

        grid, text = QPainterPath(), QPainterPath()
        for x, w, label in cols:
            grid.moveTo(x, top + band)
            grid.lineTo(x, bot - band)
            text.addText(x - w / 2, top + pad + fm.ascent(), f, label)
            base = bot - pad - fm.descent()
            if _clear(x - w / 2, base, w):
                text.addText(x - w / 2, base, f, label)
        for y, label in rows:
            grid.moveTo(left + gutter, y)
            grid.lineTo(right - gutter, y)
            base = y + (fm.ascent() - fm.descent()) / 2
            w = fm.horizontalAdvance(label)
            text.addText(left + pad, base, f, label)
            if _clear(right - pad - w, base, w):
                text.addText(right - pad - w, base, f, label)

        if text.isEmpty() and self._grat_items is None:
            return
        try:
            if self._grat_items is None:
                self._grat_items = self._build_graticule()
            wrap, dash, halo, ink = self._grat_items
            for it in (wrap, dash):
                it.setPath(grid)
            for it in (halo, ink):
                it.setPath(text)
        except RuntimeError:                    # scene.clear() got there first
            self._grat_items = None

    def _build_graticule(self):
        """The four scene items the graticule is drawn with, back to front:
        the dashes in their black wrap, then the numbers in theirs. All of it
        rides over the imagery and the geography and under the sector boxes,
        which are what the user is aiming with and what nothing may cover."""
        def _dashed(color, width):
            pen = QPen(color, width)
            pen.setCosmetic(True)      # hairline at any zoom, like the boxes
            pen.setDashPattern(list(self._GRAT_DASH))
            item = self.scene.addPath(QPainterPath())
            item.setPen(pen)
            item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
            return item

        # BOTH ARE PART-TRANSPARENT, which is the whole difference between a
        # grid you can consult and a grid you have to look past. The dash is
        # the theme cyan at well under half strength; the wrap is what holds
        # it against a cloud top -- a touch wider, in the SAME pattern, so it
        # stays a shadow behind each stroke instead of filling the gaps back
        # in -- and it is softer again than the geography's, which is opaque
        # black on purpose. Weather first: the numbers keep full strength, the
        # lines between them do not.
        wrap = _dashed(QColor(0, 0, 0, 80), 1.9)
        dash = _dashed(_grat_ink(110), 1.0)
        halo = self.scene.addPath(QPainterPath())
        hp = QPen(QColor(0, 0, 0, 205), self._GRAT_HALO)
        hp.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        hp.setCapStyle(Qt.PenCapStyle.RoundCap)
        halo.setPen(hp)
        halo.setBrush(QBrush(Qt.BrushStyle.NoBrush))
        ink = self.scene.addPath(QPainterPath())
        ink.setPen(QPen(Qt.PenStyle.NoPen))
        ink.setBrush(QBrush(QColor(PAL["cyan"])))
        for it, z in ((wrap, -8.78e7), (dash, -8.76e7),
                      (halo, -8.72e7), (ink, -8.70e7)):
            it.setZValue(z)
        return (wrap, dash, halo, ink)

    def scene_rect(self):
        """This panel's own footprint in scene coordinates -- what counts as
        'the cursor is over THIS map' for the hover-reveal (see
        _BaseMapDialog._hover_boxes_update)."""
        return QRectF(self.x0, self.y0, self.width, self.height)

    def rect_for(self, e):
        lon0, lon1, lat0, lat1 = self.extent
        x = self.x0 + (e[0] - lon0) * self.ppd
        y = self.y0 + (lat1 - e[3]) * self.ppd
        return QRectF(x, y, (e[1] - e[0]) * self.ppd, (e[3] - e[2]) * self.ppd)

    def pos_for(self, lon, lat):
        return QPointF(self.x0 + (lon - self.extent[0]) * self.ppd,
                       self.y0 + (self.extent[3] - lat) * self.ppd)

    def lonlat_for(self, pos):
        """pos_for run backwards: a scene point as (lon, lat), or None when
        it is outside this panel's own rectangle. A dialog can be showing
        several panels at once — CONUS with the OCONUS insets beneath it —
        and each carries its own extent, so "which panel" has to be settled
        before "where in it"."""
        if not self.scene_rect().contains(pos):
            return None
        lon = self.extent[0] + (pos.x() - self.x0) / self.ppd
        lat = self.extent[3] - (pos.y() - self.y0) / self.ppd
        return lon, lat


class SectorMapView(QGraphicsView):
    """Fit-to-window view with wheel zoom, drag-to-pan, and a right-click
    menu listing every sector box under the cursor (smallest first)."""

    # True while the view sits at the fitted default, False once a wheel zoom
    # or a drag has moved it. The Fit button rides this: refitting
    # an already-fitted view is a no-op, and a button that silently does
    # nothing reads as broken, so it grays out instead.
    fitChanged = pyqtSignal(bool)

    # How far a press may travel and still be a click rather than a drag.
    # The live sky's number (fb_live_sky._SkyView.mouseReleaseEvent), because
    # it is the same judgement about the same hand.
    _CLICK_SLOP = 4.0

    def __init__(self, scene, owner):
        super().__init__(scene)
        self.owner = owner
        self._panning = False
        self._pan_last = QPointF()
        # A left press being held while we find out whether it is a click or
        # the start of a pan. See mousePressEvent.
        self._press_at = None
        self._press_dragged = False
        self._fitted = False
        # False until the view has been shown once; see showEvent.
        self._shown_once = False
        self._rubber = None          # shift-drag box (custom extents)
        self._rubber_a = QPointF()
        # Interpolate the drape when the view is magnified past the raster it
        # was fetched at. The imagery IS the map here and zooming deliberately
        # upscales rather than re-fetching (see _MapImageryMixin), so without
        # this a zoomed loop reads as blocks of flat color instead of cloud.
        self.setRenderHints(self.renderHints()
                            | QPainter.RenderHint.SmoothPixmapTransform)
        self.setBackgroundBrush(QBrush(QColor(PAL["inset"])))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setTransformationAnchor(
            QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        # Grow around the middle of the view rather than its top-left corner.
        # Only bites while the view is zoomed (a fitted one refits on resize),
        # and that is exactly when it matters: giving the map the whole tab
        # used to push the zone you were watching off toward one edge.
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # NO SCROLL BARS. They were how you moved a zoomed map, and they are
        # the wrong instrument for it: a bar moves one axis at a time, it is
        # nowhere near the thing you are looking at, and it appears only once
        # you are already lost. The map itself is the handle now — drag it —
        # so the bars are hidden and the fourteen pixels they were taking go
        # back to the weather. The scroll RANGE is untouched and still does
        # all the bounding (see _pin_scene_rect); only the widgets are gone.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    _FIT_MARGIN = 8           # breathing room fit_all leaves around the scene

    def _framed_rect(self):
        """The current scene, padded — what both the fit and the scroll range
        are measured against."""
        return self.scene().itemsBoundingRect().adjusted(
            -self._FIT_MARGIN, -self._FIT_MARGIN,
            self._FIT_MARGIN, self._FIT_MARGIN)

    def _pin_scene_rect(self):
        """Bound scrolling by what is on the scene NOW.

        QGraphicsScene's implicit sceneRect only ever GROWS: it is the union of
        everything the scene has ever held, and scene.clear() does not take it
        back. These scenes are rebuilt constantly at different extents -- an
        index, a region, a drilled-in sector -- so the scroll range went on
        belonging to the biggest map of the session. Sitting at the FITTED view
        of a drilled-in meso you could still scroll 183 px, and what that
        scrolls to is the empty space where a CONUS frame used to be.

        Pinned to the current items, the range is exactly the picture: zero at
        the fit (so the bars go away and nothing can drift), and no further
        than the edges once you have zoomed in.
        """
        r = self._framed_rect()
        if not r.isEmpty():
            self.scene().setSceneRect(r)

    def fit_all(self):
        self._pin_scene_rect()
        r = self._framed_rect()
        self.fitInView(r, Qt.AspectRatioMode.KeepAspectRatio)
        self._set_fitted(True)
        self._notify_zoom()

    def fit_scale(self):
        """The magnification fit_all would land on, from the scene AS IT IS.

        Computed rather than remembered on purpose: the scene is rebuilt under
        this view constantly (a bird switch, a region, a drill-in), and each
        rebuild changes what "the whole map" means. A cached number would be
        the floor for a scene that is no longer on screen.
        """
        r = self._framed_rect()
        vp = self.viewport().rect()
        if r.isEmpty() or vp.isEmpty():
            return None
        return min(vp.width() / r.width(), vp.height() / r.height())

    def zoom_to_rect(self, rect, pad_frac=0.06):
        """Frame `rect` (scene coords) instead of the whole scene. Returns
        whether it actually zoomed.

        A box that is most of the map already gets the fitted view instead: the
        two framings are the same picture, and the one that leaves ⤢ Fit lit
        makes the button look broken (it undoes nothing).
        """
        if rect is None or rect.isEmpty():
            return False
        full = self.scene().itemsBoundingRect()
        if (not full.isEmpty() and rect.width() >= 0.85 * full.width()
                and rect.height() >= 0.85 * full.height()):
            self.fit_all()
            return False
        self._pin_scene_rect()
        px, py = rect.width() * pad_frac, rect.height() * pad_frac
        self.fitInView(rect.adjusted(-px, -py, px, py),
                       Qt.AspectRatioMode.KeepAspectRatio)
        self._set_fitted(False)
        self._notify_zoom()
        return True

    def _set_fitted(self, val):
        """Assign _fitted, announcing real transitions to whoever is watching
        (the Fit button). Silent on repeats -- fit_all runs on every resize."""
        if bool(val) != self._fitted:
            self._fitted = bool(val)
            self.fitChanged.emit(self._fitted)

    def _notify_zoom(self):
        """Tell the owner the current magnification, for dialogs that thin out
        their labels when zoomed out (the Skew-T forecast-site map)."""
        cb = getattr(self.owner, "on_view_zoom", None)
        if cb:
            cb(self.transform().m11())

    def showEvent(self, ev):
        super().showEvent(ev)
        # Fit on the FIRST show -- nothing has framed the scene yet. On any
        # later re-show (a tab switch, the panel popping out into its own
        # window) fit only if the view is still sitting at the fitted default:
        # being shown again is not a request to throw away a zoom. Same rule
        # resizeEvent and the drape refit already follow.
        if self._fitted or not self._shown_once:
            self.fit_all()
        self._shown_once = True
        # Same case as enterEvent, from the other side: a map shown under a
        # stationary cursor has to work out its own hover state, because no
        # mouse event is coming to tell it.
        cb = getattr(self.owner, "_hover_boxes_refresh", None)
        if cb is not None:
            cb()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        cb = getattr(self.owner, "on_view_resized", None)
        if cb is not None:
            cb()                        # before the refit: it may reshape
        if self._fitted:
            self.fit_all()

    def wheelEvent(self, ev):
        # The scene may have been rebuilt since the last framing (a hover
        # drill, a product swap) without anything refitting it, so re-pin
        # before a gesture that can move the view off the picture.
        self._pin_scene_rect()
        s = 1.18 if ev.angleDelta().y() > 0 else 1 / 1.18
        # THE WHEEL BOTTOMS OUT ON THE FITTED VIEW. Zooming out past fit only
        # ever bought a smaller picture adrift in a bigger pane -- there is
        # nothing outside itemsBoundingRect to go and look at -- and on a map
        # whose whole job is the imagery that is the one direction with no
        # payoff in it. In is still unbounded: the drape upscales deliberately
        # (see the SmoothPixmapTransform note above).
        if s < 1.0:
            floor = self.fit_scale()
            # A hair of slack, so the last notch out lands ON the fit instead
            # of a percent above it and leaving ⤢ Fit lit with nothing to undo.
            if floor is not None and self.transform().m11() * s <= floor * 1.02:
                # ...and it lands on the fit properly: at the floor after a pan,
                # the scale would be right and the framing still off to one side.
                self.fit_all()
                return
        self._set_fitted(False)
        self.scale(s, s)
        self._notify_zoom()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.MiddleButton:
            self._pin_scene_rect()      # same reason as the wheel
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
        if ev.button() == Qt.MouseButton.LeftButton:
            # HELD, NOT FORWARDED. A left press on this map used to go
            # straight through to whatever box was under it, which picked
            # that sector on the way DOWN -- so the button was spent before
            # the hand had moved, and dragging the map was left to the scroll
            # bars. The press is kept here instead: travel past _CLICK_SLOP
            # makes it a pan, a release inside it makes it a click, and only
            # then does the box under the ORIGINAL press get told (see
            # mouseReleaseEvent). Nothing else on the scene can act on a press
            # it never receives, which is the point.
            self._pin_scene_rect()
            self._press_at = ev.position()
            self._press_dragged = False
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        # Before the rubber-band and pan branches below, both of which return
        # early: the boxes must keep up with the cursor during a shift-drag and
        # a pan too, on either button.
        self._hover_boxes(self.mapToScene(ev.pos()))
        if self._rubber is not None:
            r = QRectF(self._rubber_a, self.mapToScene(ev.pos())).normalized()
            self._rubber.setRect(r)
            self.owner.on_drag_preview(r)
            return
        if self._panning:
            d = ev.position() - self._pan_last
            self._pan_last = ev.position()
            self._pan_by(d)
            return
        if self._press_at is not None:
            d = ev.position() - self._press_at
            if not self._press_dragged:
                if abs(d.x()) + abs(d.y()) <= self._CLICK_SLOP:
                    return              # still might be a click; wait
                # The drag starts HERE, and it starts from the press, not from
                # wherever _pan_last was left by the last gesture -- seeded
                # from a stale point the first delta is an absolute screen
                # position and the map leaps off the pane.
                self._press_dragged = True
                self._pan_last = self._press_at
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._pan_by(ev.position() - self._pan_last)
            self._pan_last = ev.position()
            return
        super().mouseMoveEvent(ev)

    def _pan_by(self, d):
        """Slide the view by a mouse delta. Shared by the left-drag and the
        middle-drag, which are the same gesture on two buttons.

        Only a pan that actually MOVED something counts as leaving the fit.
        At the fitted view the scroll range is exactly zero (_pin_scene_rect),
        so a drag across a fitted map slides nothing -- and marking that view
        un-fitted anyway lit ⤢ Fit with nothing to undo and switched off the
        refit that showEvent and resizeEvent do while fitted. Harmless while
        panning was a middle-button rarity; on the primary button it would
        happen to every stray drag.
        """
        h, v = self.horizontalScrollBar(), self.verticalScrollBar()
        was = (h.value(), v.value())
        h.setValue(was[0] - int(d.x()))
        v.setValue(was[1] - int(d.y()))
        if (h.value(), v.value()) != was:
            self._set_fitted(False)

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
        if self._press_at is not None and ev.button() == Qt.MouseButton.LeftButton:
            at, dragged = self._press_at, self._press_dragged
            self._press_at, self._press_dragged = None, False
            self._pan_last = QPointF()
            self.unsetCursor()
            if not dragged:
                self._activate_at(at)
            return
        super().mouseReleaseEvent(ev)

    def _target_at(self, pos):
        """The topmost thing under `pos` that a click can act on, or None.

        Asked of the SCENE rather than of itemAt, and by capability rather
        than by type: the map is layered with things that are not targets --
        the drape, the geography, the graticule, the data bar -- and the
        answer wanted is the first item that has somewhere to go. Scene order
        is descending z, which is what puts the smallest sector of a stack on
        top, the same COD behaviour the right-click menu preserves.
        """
        scene = self.scene()
        if scene is None:
            return None
        for it in scene.items(self.mapToScene(pos.toPoint())):
            if callable(getattr(it, "activate", None)):
                return it
        return None

    def _activate_at(self, pos):
        """Tell the topmost target under `pos` that it was clicked."""
        it = self._target_at(pos)
        if it is not None:
            it.activate(self.mapToScene(pos.toPoint()))

    def keyPressEvent(self, ev):
        """Offered to the owner first (the microwave pass page steps with
        ← →); anything it passes on scrolls the view as before."""
        cb = getattr(self.owner, "on_view_key", None)
        if cb is not None and cb(ev.key()):
            ev.accept()
            return
        super().keyPressEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        """Double-click the MAP to fit it again -- the house reset, and the
        same thing the ⤢ Fit button does.

        Only off a target: a double-click that lands on a sector has already
        picked it on the first click, and throwing the zoom away underneath
        that pick would undo the framing it was picked FROM.

        Never forwarded to the scene either way. QGraphicsItem's default
        double-click handler re-runs mousePressEvent, and the items still have
        one, so passing this down would pick the box a second time.
        """
        if ev.button() == Qt.MouseButton.LeftButton:
            if self._target_at(ev.position()) is None:
                self.fit_all()
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)

    def enterEvent(self, ev):
        """Cursor arrived on the map widget. mouseMoveEvent would catch this a
        moment later anyway -- except when the cursor was ALREADY sitting where
        the map just appeared (a tab switch, the panel popping into a window),
        which produces an enter and no move at all."""
        try:
            self._hover_boxes(self.mapToScene(ev.position().toPoint()))
        except AttributeError:
            pass                        # synthetic event with no position
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        """Cursor left the map widget: put the boxes away."""
        self._hover_boxes(None)
        super().leaveEvent(ev)

    def _hover_boxes(self, scene_pos):
        cb = getattr(self.owner, "_hover_boxes_update", None)
        if cb is not None:
            cb(scene_pos)
        # the same cursor, read for the legend's marker (see
        # _MapImageryMixin._hover_value_update)
        cb = getattr(self.owner, "_hover_value_update", None)
        if cb is not None:
            cb(scene_pos)

    def contextMenuEvent(self, ev):
        """Right-click: pick a box out of a stack of them, or ask the point
        itself what is there.

        The disambiguation menu came first and stays first — nested boxes
        are the reason it exists, and it is the only way to reach one buried
        under three others. "What is here" is added UNDER it rather than in
        place of it, so a right-click that used to select a sector still
        selects that sector, and the new answer is one more line down.
        """
        pos = self.mapToScene(ev.pos())
        hits = [it for it in self.scene().items(pos)
                if isinstance(it, SectorBoxItem)]
        hits.sort(key=lambda it: -it.zValue())    # smallest area first
        menu = QMenu(self)
        for it in hits:
            menu.addAction(it.label,
                           lambda k=it.key, l=it.label: self.owner.on_pick(k, l))
        ll = self.owner.scene_to_lonlat(pos) \
            if hasattr(self.owner, "scene_to_lonlat") else None
        explain = getattr(self.owner, "explain_point", None)
        if ll is not None and explain is not None:
            if hits:
                menu.addSeparator()
            menu.addAction("What's here…  %.2f, %.2f" % (ll[1], ll[0]),
                           lambda p=ll: explain(p[0], p[1],
                                                [h.label for h in hits]))
        if menu.isEmpty():
            return
        menu.exec(ev.globalPos())


# ---------------------------------------------------------------------------
# MapPlayerControls -- COD Nexlab-style satellite and radar animation controls
# ---------------------------------------------------------------------------
class MapPlayerControls(QFrame):
    """Media player control bar under satellite & radar maps, styled after College of DuPage.

    Controls:
    - Play / Pause (▶ / ❚❚)
    - Step Prev (◄) / Step Next (►)
    - First Frame (│◄) / Last Frame (►│)
    - Frame Scrubber QSlider (smooth real-time frame dragging)
    - Speed selector (1x, 2x, 4x, 8x)
    - Loop Mode (🔁 Loop / 🔀 Rocker-bounce)
    - Readout label: Frame X/Y · Timestamp
    - ⤓ — everything that LEAVES this pane, in one menu (see enable_generate)
    """

    sig_play_toggled = pyqtSignal(bool)
    sig_frame_changed = pyqtSignal(int)
    sig_speed_changed = pyqtSignal(int)      # delay ms
    sig_fps_changed = pyqtSignal(int)        # ...the same move, in fps
    sig_frames_count_changed = pyqtSignal(int)
    sig_stride_changed = pyqtSignal(int)
    sig_save_requested = pyqtSignal(str)     # "frame" | "gif" | "mp4"
    sig_generate_requested = pyqtSignal()    # the rail's old Generate
    sig_generate_anim_requested = pyqtSignal()   # ...the same view, as a loop

    def __init__(self, parent=None, loop_dials=True):
        super().__init__(parent)
        self.setObjectName("Surface")
        self.setStyleSheet(
            f"QFrame#Surface {{ background-color:{PAL['surface']}; "
            f"border:1px solid {PAL['border']}; border-radius:6px; padding:2px; }}"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 3, 6, 3)
        lay.setSpacing(5)

        btn_style = (
            f"QPushButton {{ background:transparent; color:{PAL['cyan']}; "
            f"font-weight:bold; font-size:12px; border:1px solid {PAL['border']}; "
            f"border-radius:4px; padding:2px 5px; }}"
            f"QPushButton:hover {{ background:{PAL['border']}; color:#FFFFFF; }}"
        )
        self.btn_style = btn_style    # the owner dresses its Fit key to match

        combo_style = (
            f"QComboBox {{ background:{PAL['surface']}; color:{PAL['cyan']}; "
            f"font-weight:bold; font-size:11px; border:1px solid {PAL['border']}; "
            f"border-radius:4px; padding:1px 4px; }}"
            + _chevron_qss(PAL['cyan'], width=16, margin=4) +
            f"QComboBox QAbstractItemView {{ background:{PAL['surface']}; color:{PAL['text']}; "
            f"selection-background-color:{PAL['border']}; }}"
        )

        self.btn_first = QPushButton("│◄")
        self.btn_first.setToolTip("First frame (oldest)")
        self.btn_first.setStyleSheet(btn_style)
        self.btn_first.setFixedWidth(28)

        self.btn_prev = QPushButton("◄")
        self.btn_prev.setToolTip("Step backward")
        self.btn_prev.setStyleSheet(btn_style)
        self.btn_prev.setFixedWidth(28)

        self.btn_play = QPushButton("▶")
        self.btn_play.setToolTip("Play / Pause animation loop")
        self.btn_play.setStyleSheet(
            f"QPushButton {{ background:{PAL['cyan']}; color:#000000; "
            f"font-weight:bold; font-size:13px; border-radius:4px; padding:2px 8px; }}"
            f"QPushButton:hover {{ background:#ffffff; color:#000000; }}"
        )
        self.btn_play.setFixedWidth(34)

        self.btn_next = QPushButton("►")
        self.btn_next.setToolTip("Step forward")
        self.btn_next.setStyleSheet(btn_style)
        self.btn_next.setFixedWidth(28)

        self.btn_last = QPushButton("►│")
        self.btn_last.setToolTip("Last frame (newest)")
        self.btn_last.setStyleSheet(btn_style)
        self.btn_last.setFixedWidth(28)

        lay.addWidget(self.btn_first)
        lay.addWidget(self.btn_prev)
        lay.addWidget(self.btn_play)
        lay.addWidget(self.btn_next)
        lay.addWidget(self.btn_last)

        self.scrubber = QSlider(Qt.Orientation.Horizontal)
        self.scrubber.setRange(0, 0)
        self.scrubber.setToolTip("Scrub through animation frames")
        self.scrubber.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: 6px; background: {PAL['border']}; border-radius: 3px; }}"
            f"QSlider::sub-page:horizontal {{ background: {PAL['cyan']}; border-radius: 3px; }}"
            f"QSlider::handle:horizontal {{ background: #FFFFFF; width: 14px; margin-top: -4px; margin-bottom: -4px; border-radius: 7px; }}"
            f"QSlider::handle:horizontal:hover {{ background: {PAL['cyan']}; }}"
        )
        lay.addWidget(self.scrubber, 1)

        # HOW DEEP, HOW FAR APART, HOW FAST -- or nothing, when somebody
        # else owns those three.
        #
        # In a standalone picker dialog this bar is the only thing on
        # screen, so the dials belong here. Embedded in the Satellite &
        # Radar tab they do not: the rail carries one set of them (see
        # WeatherLauncherApp._build_loop_dials) and that set drives BOTH
        # the flat map and the globe, which take turns fronting the same
        # pane. Two sets of the same three settings, one of them hidden
        # whenever the other instrument is up, is how you end up looking
        # at a 12-frame loop while a control that says 48 is on screen.
        self.combo_frames = self.combo_stride = None
        if loop_dials:
            # Playable Frame Count Selector: 6, 12, 24, 48, 96
            self.combo_frames = QComboBox()
            self.combo_frames.setToolTip("Playable frame loop depth (6, 12, 24, 48, 96 frames)")
            self.combo_frames.setStyleSheet(combo_style)
            for count in [6, 12, 24, 48, 96]:
                self.combo_frames.addItem(f"{count} f", count)
            self.combo_frames.setCurrentIndex(1)  # Default 12 frames
            lay.addWidget(self.combo_frames)

            # Frame Interval / Stride Selector: all, 2n, 4n, 6n, 12n
            self.combo_stride = QComboBox()
            self.combo_stride.setToolTip("Frame interval (all, 2n, 4n, 6n, 12n)")
            self.combo_stride.setStyleSheet(combo_style)
            for label, val in [("all", 1), ("2n", 2), ("4n", 4), ("6n", 6), ("12n", 12)]:
                self.combo_stride.addItem(label, val)
            self.combo_stride.setCurrentIndex(0)  # Default 'all'
            lay.addWidget(self.combo_stride)

        # HOW FAST — and this one stays on the bar whoever owns the other
        # two. Depth and interval describe what the loop has to CONTAIN, so
        # they are a property of the product and belong wherever the product
        # is described; speed describes only how fast what is already held
        # goes past, which is a property of THIS playback, on this screen,
        # right now. It is also the one dial that never buys a fetch.
        #
        # It matters most where the rail cannot follow: a map popped out into
        # a window of its own takes its player bar and leaves the rail behind
        # (see enable_popout), and until now that window had no way to slow a
        # loop down at all.
        #
        # A minus, the number, a plus — the same control the rail carries and
        # the saved loop page carries, because a reader tuning an animation is
        # nudging it until it reads right, not choosing from a menu of four
        # speeds. (It replaced exactly that: a 1x/2x/4x/8x cycler, four
        # multiples of nothing in particular, which had to be clicked past 8x
        # to get back to 1x.)
        self._fps = self._DEFAULT_FPS
        fps_tip = ("Frames per second this loop plays at. It is also the "
                   "speed the ⤓ menu writes a GIF or an MP4 at.")
        self.btn_fps_down = QPushButton("−")
        self.lbl_fps = QLabel("%d fps" % self._fps)
        self.btn_fps_up = QPushButton("+")
        # Tabular figures so 9 fps and 10 fps are the same width: the label
        # sits between two buttons, and proportional digits walk them left and
        # right by a pixel or two on every click.
        try:
            fnt = self.lbl_fps.font()
            fnt.setFeature(QFont.Tag("tnum"), 1)
            self.lbl_fps.setFont(fnt)
        except Exception:                                    # noqa: BLE001
            pass
        self.lbl_fps.setStyleSheet(
            f"color:{PAL['cyan']}; font-size:11px; font-weight:bold;")
        self.lbl_fps.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_fps.setMinimumWidth(46)
        for wgt in (self.btn_fps_down, self.lbl_fps, self.btn_fps_up):
            wgt.setToolTip(fps_tip)
        for b in (self.btn_fps_down, self.btn_fps_up):
            b.setStyleSheet(btn_style)
            b.setFixedWidth(24)
        lay.addWidget(self.btn_fps_down)
        lay.addWidget(self.lbl_fps)
        lay.addWidget(self.btn_fps_up)

        self.rocker_mode = False
        self.btn_mode = QPushButton("🔁")
        self.btn_mode.setToolTip("Loop mode (click to switch to Rocker / Bounce mode)")
        self.btn_mode.setStyleSheet(btn_style)
        self.btn_mode.setFixedWidth(30)
        lay.addWidget(self.btn_mode)

        # EVERYTHING THAT LEAVES THIS PANE. The rest of the bar is about
        # looking; this is the one control that takes something away with
        # you, so it sits at the end of the row rather than among the
        # transport keys where it would be pressed by accident.
        #
        # A menu rather than a plain button because "take it with me" is
        # genuinely several questions on an animation player -- the frame
        # you are looking at, the whole loop, or the full rendered product
        # -- and guessing one of them wrong means the reader waits out an
        # encode for the wrong thing.
        self.btn_save = QPushButton("⤓")
        self.btn_save.setToolTip("Save the current frame, or the whole loop")
        self.btn_save.setStyleSheet(btn_style)
        # Wider than the other icon keys: Qt draws its own menu chevron
        # beside the glyph on a button that carries a QMenu, and at the 30
        # the transport keys use the two sit on top of each other.
        self.btn_save.setFixedWidth(42)
        self._save_menu = QMenu(self)
        # Filled in by enable_generate() when an owner has a full render to
        # offer; the standalone dialogs have none and keep the three quick
        # saves on their own, unsectioned.
        self.act_generate = None
        self.act_generate_anim = None
        self.act_save_frame = self._save_menu.addAction("This frame (PNG)")
        self.act_save_gif = self._save_menu.addAction("The loop (animated GIF)")
        self.act_save_mp4 = self._save_menu.addAction("The loop (MP4)")
        self.act_save_frame.triggered.connect(
            lambda: self.sig_save_requested.emit("frame"))
        self.act_save_gif.triggered.connect(
            lambda: self.sig_save_requested.emit("gif"))
        self.act_save_mp4.triggered.connect(
            lambda: self.sig_save_requested.emit("mp4"))
        self.btn_save.setMenu(self._save_menu)
        lay.addWidget(self.btn_save)

        self.frame_label = QLabel("1 / 1")
        self.frame_label.setStyleSheet(f"color:{PAL['text']}; font-size:11px; font-weight:bold;")
        lay.addWidget(self.frame_label)
        # Still mode's stand-in for the scrubber's stretch: without it the
        # keys that remain (⤢ Fit above all) grow to fill the whole bar.
        self._still_gap = QWidget()
        self._still_gap.setSizePolicy(QSizePolicy.Policy.Expanding,
                                      QSizePolicy.Policy.Preferred)
        self._still_gap.setVisible(False)
        lay.addWidget(self._still_gap, 1)

        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_first.clicked.connect(lambda: self.sig_frame_changed.emit(0))
        self.btn_last.clicked.connect(lambda: self.sig_frame_changed.emit(self.scrubber.maximum()))
        self.btn_prev.clicked.connect(self._step_prev)
        self.btn_next.clicked.connect(self._step_next)
        self.btn_mode.clicked.connect(self._toggle_mode)
        self.btn_fps_down.clicked.connect(lambda: self._nudge_fps(-1))
        self.btn_fps_up.clicked.connect(lambda: self._nudge_fps(1))
        if loop_dials:
            self.combo_frames.currentIndexChanged.connect(self._on_frames_count_changed)
            self.combo_stride.currentIndexChanged.connect(self._on_stride_changed)
        self.scrubber.valueChanged.connect(self._on_scrubber_changed)

        self._playing = False

    # -- the full product, on the same menu ---------------------------------
    def enable_generate(self, label="Generate the full product…", tip="",
                        anim_label="", anim_tip=""):
        """Put the owner's Generate at the top of the ⤓ menu.

        WHY IT MOVED HERE. It used to be an accent button at the top of the
        rail, three feet of screen away from the picture it renders and one
        of two unrelated ways to end up with a file -- the rail's, which
        makes the finished product, and this menu's, which keeps what is on
        the screen. A reader who wants "this, as a file" had to know which
        of the two was the one that gives it to them.

        They are the same question asked at two qualities, so they are one
        menu now: the product at the top, the quick saves under it, with
        what each one costs said in the item's own words.

        `anim_label` adds a SECOND product item under the first: the same
        view rendered as a loop rather than as one frame. Two items and not
        a switch somewhere else, because they are two different files with
        two different costs -- one scan against however many the rail's
        depth says, at the speed its band says -- and a reader asking for a
        movie should be able to see the price in the words of the thing they
        are clicking. (An earlier build put that choice on a rail switch and
        left this menu saying only "the full product"; then which of the two
        you got depended on a control on the other side of the page.) An
        owner with nothing to animate passes none and keeps one item.

        Idempotent -- calling it again only re-labels, so a panel whose
        product changes underneath it, or whose loop just got deeper, can
        keep the items honest without rebuilding the menu.
        """
        if self.act_generate is not None:
            self.act_generate.setText(label)
            if tip:
                self.act_generate.setToolTip(tip)
            if anim_label and self.act_generate_anim is not None:
                self.act_generate_anim.setText(anim_label)
                if anim_tip:
                    self.act_generate_anim.setToolTip(anim_tip)
            return
        first = (self._save_menu.actions() or [None])[0]
        act = QAction(label, self)
        if tip:
            act.setToolTip(tip)
        act.triggered.connect(lambda: self.sig_generate_requested.emit())
        # Sections rather than a bare separator: the two halves of this menu
        # differ in KIND, not in degree -- one spends a render and files a
        # product, the other writes what is already on screen -- and a
        # reader meeting the menu for the first time needs that said, not
        # inferred from a rule between two groups of items.
        self._save_menu.insertAction(first, act)
        if anim_label:
            anim = QAction(anim_label, self)
            if anim_tip:
                anim.setToolTip(anim_tip)
            anim.triggered.connect(
                lambda: self.sig_generate_anim_requested.emit())
            self._save_menu.insertAction(first, anim)
            self.act_generate_anim = anim
        self._save_menu.insertSection(first, "Keep what's on screen")
        self._save_menu.insertSection(act, "Make the product")
        self.act_generate = act
        if getattr(self, "_still", False):
            self.set_still_mode(True)     # the loop item is born hidden there
        # The button says so too. An unlabeled ⤓ was fine while the menu
        # held three ways to save a screenshot; it is not fine as the only
        # door to Generate, which is the one control on this page a
        # forecaster comes looking for by name.
        self.btn_save.setText("⤓ Generate")
        self.btn_save.setFixedWidth(104)
        # ...and it wears the accent the rail's button wore, for the same
        # reason: it is the one key on this bar that makes something.
        self.btn_save.setStyleSheet(
            f"QPushButton {{ background:{PAL['cyan']}; color:#000000; "
            f"font-weight:bold; font-size:12px; border-radius:4px; "
            f"padding:2px 6px; }}"
            f"QPushButton:hover {{ background:#ffffff; color:#000000; }}"
            f"QPushButton::menu-indicator {{ subcontrol-position: right "
            f"center; subcontrol-origin: padding; right: 4px; }}")
        self.btn_save.setToolTip(
            "Everything that leaves this pane: Generate renders the full "
            "product and files it in the output tree (and the product "
            "window), or keep what is on screen right now — this frame, "
            "or the whole loop as a GIF or an MP4.")

    def _toggle_play(self):
        self._playing = not self._playing
        self.btn_play.setText("❚❚" if self._playing else "▶")
        self.sig_play_toggled.emit(self._playing)

    def set_playing(self, playing):
        self._playing = playing
        self.btn_play.setText("❚❚" if self._playing else "▶")

    # -- how far a step moves ----------------------------------------------
    @property
    def stride(self):
        """Frames per ◄ / ► step. Off the combo when this bar has one; off
        the value the owner last pushed in when the rail owns the dials."""
        if self.combo_stride is not None:
            return self.combo_stride.currentData() or 1
        return max(1, int(getattr(self, "_stride", 1)))

    def set_loop_shape(self, frames=None, stride=None, interval_ms=None):
        """Show what somebody else's dials are set to.

        Display only -- the caller has already applied it. The bar with no
        dials of its own still has to STEP by the interval the rail chose,
        which is what `_stride` is for; frames and speed it only needs to
        not contradict, and with the combos gone there is nothing here to
        contradict them with."""
        if stride is not None:
            self._stride = max(1, int(stride))
            if self.combo_stride is not None:
                i = self.combo_stride.findData(self._stride)
                if i >= 0:
                    self.combo_stride.blockSignals(True)
                    self.combo_stride.setCurrentIndex(i)
                    self.combo_stride.blockSignals(False)
        if frames is not None and self.combo_frames is not None:
            i = self.combo_frames.findData(int(frames))
            if i >= 0:
                self.combo_frames.blockSignals(True)
                self.combo_frames.setCurrentIndex(i)
                self.combo_frames.blockSignals(False)
        if interval_ms is not None:
            self._show_fps(self.fps_for_interval(interval_ms))

    def _step_prev(self):
        stride = self.stride
        cur = self.scrubber.value()
        nxt = max(0, cur - stride)
        self.sig_frame_changed.emit(nxt)

    def _step_next(self):
        stride = self.stride
        cur = self.scrubber.value()
        nxt = min(self.scrubber.maximum(), cur + stride)
        self.sig_frame_changed.emit(nxt)

    # -- how fast it plays --------------------------------------------------
    # The same range and the same default the rail's band keeps, and the saved
    # loop page after it: one setting with three faces, so a loop nudged to 6
    # fps here reads 6 fps everywhere it is shown.
    _MIN_FPS, _MAX_FPS, _DEFAULT_FPS = 1, 30, 10

    @classmethod
    def interval_for_fps(cls, fps):
        """Milliseconds a frame is held at `fps`."""
        n = max(cls._MIN_FPS, min(cls._MAX_FPS, int(fps)))
        return max(20, int(round(1000.0 / n)))

    @classmethod
    def fps_for_interval(cls, interval_ms):
        """...and back, for a bar being told what somebody else's dial says."""
        ms = max(1, int(interval_ms))
        return max(cls._MIN_FPS, min(cls._MAX_FPS, int(round(1000.0 / ms))))

    @property
    def fps(self):
        return int(getattr(self, "_fps", self._DEFAULT_FPS))

    def _show_fps(self, fps):
        """The number, without telling anyone. For a bar catching up with a
        dial that has already been applied elsewhere (set_loop_shape)."""
        self._fps = max(self._MIN_FPS, min(self._MAX_FPS, int(fps)))
        self.lbl_fps.setText("%d fps" % self._fps)

    def set_fps(self, fps):
        """Play at `fps`, and say so. Clamped, and silent about a nudge that
        would run off either end -- the buttons are relative, and a reader
        holding − at 1 fps should not be sending the same speed down the wire
        thirty times."""
        want = max(self._MIN_FPS, min(self._MAX_FPS, int(fps)))
        if want == self.fps:
            return
        self._show_fps(want)
        # BOTH, because they answer different questions. The interval is what
        # the panel's own timer takes; the number is what an owner writes down
        # and puts on its rail (see _MapImageryMixin._on_player_fps_changed).
        self.sig_speed_changed.emit(self.interval_for_fps(want))
        self.sig_fps_changed.emit(want)

    def _nudge_fps(self, step):
        self.set_fps(self.fps + int(step))

    def _toggle_mode(self):
        self.rocker_mode = not self.rocker_mode
        self.btn_mode.setText("🔀" if self.rocker_mode else "🔁")
        self.btn_mode.setToolTip("Rocker mode (bounce)" if self.rocker_mode else "Loop mode")

    def _on_frames_count_changed(self, idx):
        val = self.combo_frames.itemData(idx)
        if val:
            self.sig_frames_count_changed.emit(val)

    def _on_stride_changed(self, idx):
        val = self.combo_stride.itemData(idx)
        if val:
            self.sig_stride_changed.emit(val)

    def _on_scrubber_changed(self, val):
        self.sig_frame_changed.emit(val)

    # -- a page of stills (the microwave pass gallery) ----------------------
    def set_still_mode(self, on):
        """Drop the transport for a page with nothing to play.

        The microwave floater is a gallery of passes, not a loop (see
        PassPanel), so play, the steppers, the scrubber, the speed and the
        loop saves all go; ⤢ Fit, ⤓ (Generate, and this pass as a PNG) and
        the readout stay. Off puts every one of them back."""
        on = bool(on)
        self._still = on
        for w in (self.btn_first, self.btn_prev, self.btn_play, self.btn_next,
                  self.btn_last, self.scrubber, self.combo_frames,
                  self.combo_stride, self.btn_fps_down, self.lbl_fps,
                  self.btn_fps_up, self.btn_mode):
            if w is not None:
                w.setVisible(not on)
        for a in (self.act_save_gif, self.act_save_mp4,
                  self.act_generate_anim):
            if a is not None:
                a.setVisible(not on)
        self.act_save_frame.setText("This pass (PNG)" if on
                                    else "This frame (PNG)")
        self._still_gap.setVisible(on)
        if on:
            self.set_playing(False)
            self.frame_label.setText("")

    def set_still_readout(self, text):
        """The readout, in still mode -- the page writes it (update_state is
        the loop's and says 'Frame 1 / 1' about a gallery)."""
        self.frame_label.setText(text or "")

    def update_state(self, index, total, ts_str=""):
        if getattr(self, "_still", False):
            return
        self.scrubber.blockSignals(True)
        self.scrubber.setRange(0, max(0, total - 1))
        self.scrubber.setValue(index)
        self.scrubber.blockSignals(False)
        lbl = f"Frame {index + 1} / {max(1, total)}"
        if ts_str:
            lbl += f"  ·  {ts_str}"
        self.frame_label.setText(lbl)


# ---------------------------------------------------------------------------
# Dialog core
# ---------------------------------------------------------------------------
_HINT = ("Hover a sector to light it up · click to select · right-click for "
         "overlapping sectors and what's under the point · scroll to "
         "zoom, drag to pan")


class _ReadoutLabel(QLabel):
    """The line over the map. It is two things: standing instructions while
    nothing is under the cursor, and the answer while something is. The
    instructions sat there in bold cyan all the time, the loudest text on the
    window, so they now go quiet gray and only an answer lights up."""

    _QUIET = f"color:{PAL['muted']}; font-weight:normal; font-size:12px;"
    _LIT = f"color:{PAL['cyan_hi']}; font-weight:bold; font-size:13px;"

    def __init__(self, hint_fn):
        super().__init__()
        self._hint_fn = hint_fn
        self._lit = None

    def setText(self, text):
        text = str(text)
        try:
            hint = self._hint_fn()
        except Exception:                                      # noqa: BLE001
            hint = _HINT
        lit = text not in (hint, _HINT)
        if lit != self._lit:
            self._lit = lit
            self.setStyleSheet(self._LIT if lit else self._QUIET)
        super().setText(text)


class _ColorbarStrip(QWidget):
    """The legend beside the flat map. Two kinds, because the products are
    two kinds (see _flat_colorbar_spec):

      * a BAR, for anything with one number behind the pixels -- the single
        bands (IR, WV, ozone, the solar-reflective channels) and the
        Sandwich, whose tint is the IR window over the span it paints.
      * a CHIP KEY, for the RGB recipes, where the colors are a scene
        vocabulary rather than a scale. The chips are the house ones the
        full renders already draw (sat.ABI_RGB_RECIPES[...]["legend"]), so
        the map and the product agree on what a color means.

    GeoColor alone gets neither: it is a true-color picture, and neither a
    ladder nor a chip set says anything the eye does not already have.

    The SLIDER tile underneath is CIRA's own color table, not FrostByte's --
    a LIKENESS, the same spirit as the rest of this picker (see
    _SLIDER_BY_CODE) -- so this reads as a scale to interpret the picture
    by, not a pixel-exact one.

    Hand-drawn with QPainter/QLinearGradient rather than an embedded
    matplotlib canvas: this module already avoids a module-scope matplotlib
    import for its cost, and every other legend/gradient in this GUI
    (fb_pickmap, fb_splash) is drawn the same way."""

    _WIDTH = 92          # the bar: a ladder and two or three digits
    _CHIP_WIDTH = 188    # the chip key: a swatch and a phrase per row
    _BAR_W = 20
    _MARGIN_TOP = 30
    _MARGIN_BOTTOM = 16
    _GRAD_STEPS = 32
    _CAP = 8             # the bar's over/under points
    _CHIP = 13           # swatch side
    _CHIP_GAP = 7        # between rows

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(self._WIDTH)
        self._mode = None            # "bar" | "chips"
        self._cmap = None
        self._norm = None
        self._extend = "both"
        self._ticks = ()
        self._ticklabels = ()
        self._chips = ()
        self._title = ""
        self._marker = None          # (value, text) under the cursor, or None
        self.setVisible(False)

    def set_scale(self, cmap, norm, ticks, ticklabels, title, extend="both"):
        """A ladder. `norm` may be a BoundaryNorm, and then the bar is drawn
        as its bins, each the same height (matplotlib's uniform spacing), the
        way a binned table reads -- the radar's 5 dBZ steps. `extend` says
        which ends point ("both", "max", "min" or "neither"): an end that
        points says the scale runs on past it."""
        self._mode = "bar"
        self._cmap = cmap
        self._norm = norm
        self._extend = extend or "neither"
        self._ticks = list(ticks)
        self._ticklabels = [str(t) for t in ticklabels]
        self._title = title or ""
        self._marker = None
        self.setFixedWidth(self._WIDTH)
        self.update()

    # -- the hover marker ------------------------------------------------
    # A white rule edged in black that rides the ladder to whatever the
    # cursor is over on the map, with the number on a tag beside it (Evan,
    # 2026-09-28: "a bar that scrolls up and down the colorbar ... that
    # shows you the value of whatever the mouse cursor is on top of").
    #
    # ON SCREEN ONLY. It is painted in paintEvent after paint_into, never
    # inside it: paint_into is also what stamps this legend into a saved
    # frame (_stamp_legend), and a saved picture must not carry wherever the
    # mouse happened to be resting when Save was pressed.
    def set_marker(self, value, text=""):
        """Put the marker at `value` (on the scale's own units); None clears
        it. A value past either end sits in that end's point."""
        want = None if value is None else (float(value), str(text or ""))
        if want == self._marker:
            return
        self._marker = want
        self.update()

    def clear_marker(self):
        self.set_marker(None)

    def marker(self):
        """(value, text) the marker is showing, or None."""
        return self._marker

    def set_chips(self, entries, title):
        """`entries` is sat.py's own legend shape: (text, color), where color
        is one (r, g, b) in 0-1 or a LIST of them for a gradient chip (the
        NT-Micro convection row runs developing -> deep cold core)."""
        self._mode = "chips"
        self._chips = list(entries)
        self._title = title or ""
        self._marker = None
        self.setFixedWidth(self._CHIP_WIDTH)
        self.update()

    def clear(self):
        """No key for what is draped. Cleared rather than just hidden, so
        `has_key` answers the same whether or not the panel is on screen --
        a save from a tab the reader has since switched away from must not
        stamp the last product's legend (see _stamp_legend)."""
        self._mode = None
        self._marker = None
        self.setVisible(False)
        self.update()

    def has_key(self):
        return self._mode is not None

    def has_bar(self):
        """A ladder with numbers on it -- the only kind a marker can ride."""
        return (self._mode == "bar" and self._cmap is not None
                and self._norm is not None)

    @staticmethod
    def _qcolor(rgb):
        r, g, b = rgb[:3]
        return QColor(int(r * 255), int(g * 255), int(b * 255))

    def natural_size(self, scale=1.0, bar_height=340.0):
        """What this legend wants to be at `scale`, in pixels. The bar
        takes whatever height it is given; a chip key's is its rows."""
        w = (self._CHIP_WIDTH if self._mode == "chips" else self._WIDTH) * scale
        if self._mode != "chips":
            return w, bar_height * scale
        f = QFont(self.font())
        f.setPointSizeF(8.0 * scale)
        fm = QFontMetricsF(f)
        text_x = (8 + self._CHIP + 7) * scale
        text_w = max(20.0, w - text_x - 6 * scale)
        flags = int(Qt.TextFlag.TextWordWrap)
        y = self._MARGIN_TOP * scale
        for text, _c in self._chips:
            need = fm.boundingRect(QRectF(0, 0, text_w, 400 * scale), flags,
                                   str(text)).height()
            y += max((self._CHIP + 2) * scale, need) + self._CHIP_GAP * scale
        return w, y + self._MARGIN_BOTTOM * scale

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())
        self.paint_into(p, rect)
        if self._marker is not None and self.has_bar():
            self._paint_marker(p, rect)

    def paint_into(self, p, rect, scale=1.0):
        """Draw the legend into `rect` of any painter.

        The widget on screen and the legend stamped into a saved frame both
        come through here, so what leaves the building is the key the reader
        was looking at rather than a second one that can drift from it.
        `scale` multiplies every metric AND the type, so a legend on a
        2400 px frame is drawn at that size instead of blown up from screen
        resolution."""
        if self._mode is None:
            return
        f = p.font()
        f.setPointSizeF(9.0 * scale)
        p.setFont(f)
        p.setPen(QColor(PAL["muted"]))
        p.drawText(QRectF(rect.left() + 2 * scale, rect.top() + 2 * scale,
                          rect.width() - 4 * scale,
                          (self._MARGIN_TOP - 4) * scale),
                   Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                   self._title)
        if self._mode == "chips":
            self._paint_chips(p, rect, scale)
        else:
            self._paint_bar(p, rect, scale)

    def _paint_bar(self, p, rect, scale=1.0):
        """The ladder, pointed at both ends the way the rendered products'
        own bars are (plot_goes draws its colorbar with extend='both'): the
        scales here are FIXED ranges, and a cloud top colder than the
        coldest level or a scene brighter than the top of the stretch is
        ordinary -- a squared-off end would claim the data stops there.

        The gradient is laid over the BODY only and Qt pads past its end
        stops, so each point comes out the flat over/under color, which is
        what matplotlib's extension triangles show too.

        A BINNED scale (a BoundaryNorm) is drawn as its bins instead, one
        equal-height band per bin: the radar's table is fourteen flat colors,
        and a gradient through them would show shades the map never paints.
        Its points take the table's own over/under colors."""
        if self._cmap is None or self._norm is None:
            return
        x0, x1, top, bottom, body_top, body_bottom = self._bar_geom(rect, scale)
        cx = (x0 + x1) / 2.0
        body_h = body_bottom - body_top
        bounds = self._bins()

        shape = QPainterPath()
        if self._points_up():
            shape.moveTo(cx, top)             # over-range point
            shape.lineTo(x1, body_top)
        else:
            shape.moveTo(x0, body_top)
            shape.lineTo(x1, body_top)
        shape.lineTo(x1, body_bottom)
        if self._points_down():
            shape.lineTo(cx, bottom)          # under-range point
        shape.lineTo(x0, body_bottom)
        shape.closeSubpath()

        if bounds is None:
            vmin, vmax = self._norm.vmin, self._norm.vmax
            grad = QLinearGradient(0, body_top, 0, body_bottom)
            for i in range(self._GRAD_STEPS + 1):
                frac = i / self._GRAD_STEPS
                value = vmax - frac * (vmax - vmin)   # top of the bar = highest value
                r, g, b, _a = self._cmap(self._norm(value))
                grad.setColorAt(frac, QColor(int(r * 255), int(g * 255), int(b * 255)))
            p.fillPath(shape, grad)
        else:
            n = len(bounds) - 1
            step = body_h / n
            p.save()
            p.setClipPath(shape)
            for i in range(n):
                mid = 0.5 * (bounds[i] + bounds[i + 1])
                y1 = body_bottom - i * step
                p.fillRect(QRectF(x0, y1 - step, x1 - x0, step + 0.5),
                           self._qcolor(self._cmap(self._norm(mid))))
            over, under = self._end_colors()
            if self._points_up():
                p.fillRect(QRectF(x0, top, x1 - x0, body_top - top + 0.5),
                           self._qcolor(over))
            if self._points_down():
                p.fillRect(QRectF(x0, body_bottom - 0.5, x1 - x0,
                                  bottom - body_bottom + 0.5),
                           self._qcolor(under))
            p.restore()
        pen = QPen(QColor(PAL["border"]))
        pen.setWidthF(max(1.0, scale))
        p.strokePath(shape, pen)

        p.setPen(QColor(PAL["text"]))
        for tick, label in zip(self._ticks, self._ticklabels):
            frac = min(1.0, max(0.0, self._frac_of(tick)))
            y = body_bottom - frac * body_h
            p.drawLine(QPointF(x1, y), QPointF(x1 + 4 * scale, y))
            p.drawText(QRectF(x1 + 6 * scale, y - 7 * scale,
                              rect.right() - x1 - 8 * scale, 14 * scale),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       label)

    def _points_up(self):
        return self._extend in ("both", "max")

    def _points_down(self):
        return self._extend in ("both", "min")

    def _bins(self):
        """The bin edges of a binned scale, ascending, or None."""
        b = getattr(self._norm, "boundaries", None)
        if b is None or len(b) < 2:
            return None
        return [float(v) for v in b]

    def _end_colors(self):
        """(over, under) RGBA for a binned table's points: the colormap's
        own where it names them (the radar's black past 75 dBZ), else the
        end bins stretched."""
        b = self._bins()
        top = self._cmap(self._norm(0.5 * (b[-2] + b[-1])))
        low = self._cmap(self._norm(0.5 * (b[0] + b[1])))
        try:
            over = self._cmap.get_over()
        except Exception:                                      # noqa: BLE001
            over = top
        try:
            under = self._cmap.get_under()
        except Exception:                                      # noqa: BLE001
            under = low
        # an unset over/under is the end color already; a transparent one
        # (nothing drawn below the floor) would paint a hole, so take the bin
        over = over if len(over) < 4 or over[3] > 0 else top
        under = under if len(under) < 4 or under[3] > 0 else low
        return over, under

    def _bar_geom(self, rect, scale=1.0):
        """(x0, x1, top, bottom, body_top, body_bottom): the ladder's column,
        the points' tips, and the BODY between them that the scale spans.
        One answer for the painter, the ticks and the marker, so the marker
        lands on the rung the ladder drew."""
        x0 = rect.left() + 10.0 * scale
        x1 = x0 + self._BAR_W * scale
        top = rect.top() + self._MARGIN_TOP * scale
        bottom = rect.bottom() - self._MARGIN_BOTTOM * scale
        cap = self._CAP * scale
        body_top = top + (cap if self._points_up() else 0.0)
        body_bottom = max(body_top + 1.0,
                          bottom - (cap if self._points_down() else 0.0))
        return x0, x1, top, bottom, body_top, body_bottom

    def _frac_of(self, value):
        """How far up the body `value` sits: 0 at its bottom edge, 1 at its
        top, outside [0, 1] past either end. A binned scale is uniform in
        BIN, not in value, the way it is drawn."""
        value = float(value)
        b = self._bins()
        if b is None:
            vmin, vmax = float(self._norm.vmin), float(self._norm.vmax)
            return 0.0 if vmax == vmin else (value - vmin) / (vmax - vmin)
        n = len(b) - 1
        if value < b[0]:
            return -1.0
        if value > b[-1]:
            return 2.0
        import bisect
        i = min(n - 1, max(0, bisect.bisect_right(b, value) - 1))
        width = b[i + 1] - b[i]
        within = 0.0 if width <= 0 else (value - b[i]) / width
        return (i + within) / n

    def marker_y(self, rect=None):
        """The marker's y in `rect` (the widget by default), or None."""
        if self._marker is None or not self.has_bar():
            return None
        if rect is None:
            rect = QRectF(0, 0, self.width(), self.height())
        _x0, _x1, top, bottom, body_top, body_bottom = self._bar_geom(rect)
        f = self._frac_of(self._marker[0])
        if f > 1.0:
            # into the over point, not off the end of the ladder
            return (top + body_top) / 2.0 if self._points_up() else body_top
        if f < 0.0:
            return ((body_bottom + bottom) / 2.0 if self._points_down()
                    else body_bottom)
        return body_bottom - f * (body_bottom - body_top)

    def _paint_marker(self, p, rect):
        """The white rule across the ladder, edged in black so it reads over
        the white and the black rungs alike, and the number on a black tag
        beside it -- over the tick labels, which it is standing in for."""
        y = self.marker_y(rect)
        if y is None:
            return
        # on a whole pixel, so the two-pixel white core and its black edges
        # come out as crisp rows instead of a smear of partial ones
        y = float(round(y))
        x0, x1 = self._bar_geom(rect)[:2]
        over = 4.0
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge = QPen(QColor(0, 0, 0))
        edge.setWidthF(6.0)
        edge.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(edge)
        p.drawLine(QPointF(x0 - over, y), QPointF(x1 + over, y))
        rule = QPen(QColor(255, 255, 255))
        rule.setWidthF(2.0)
        rule.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(rule)
        p.drawLine(QPointF(x0 - over, y), QPointF(x1 + over, y))
        text = self._marker[1]
        if text:
            f = QFont(p.font())
            f.setBold(True)
            pt = 8.5
            f.setPointSizeF(pt)
            fm = QFontMetricsF(f)
            left = x1 + over + 2.0
            room = rect.right() - left - 1.0
            while fm.horizontalAdvance(text) + 8.0 > room and pt > 6.0:
                pt -= 0.5
                f.setPointSizeF(pt)
                fm = QFontMetricsF(f)
            w = min(room, fm.horizontalAdvance(text) + 8.0)
            h = fm.height() + 3.0
            ty = min(max(y - h / 2.0, rect.top() + 1.0), rect.bottom() - h - 1.0)
            tag = QRectF(left, ty, w, h)
            p.setPen(QPen(QColor(255, 255, 255), 1.0))
            p.setBrush(QColor(0, 0, 0, 235))
            p.drawRoundedRect(tag, 3.0, 3.0)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255))
            p.drawText(tag, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def _paint_chips(self, p, rect, scale=1.0):
        f = p.font()
        f.setPointSizeF(8.0 * scale)
        p.setFont(f)
        fm = QFontMetricsF(f)
        chip = self._CHIP * scale
        x = rect.left() + 8 * scale
        text_x = x + chip + 7 * scale
        text_w = max(20.0, rect.right() - text_x - 6 * scale)
        y = rect.top() + self._MARGIN_TOP * scale
        for text, color in self._chips:
            box = QRectF(x, y + scale, chip, chip)
            if isinstance(color, (list, tuple)) and color \
                    and isinstance(color[0], (list, tuple)):
                grad = QLinearGradient(box.left(), 0, box.right(), 0)
                last = max(1, len(color) - 1)
                for i, c in enumerate(color):
                    grad.setColorAt(i / last, self._qcolor(c))
                p.fillRect(box, grad)
            else:
                p.fillRect(box, self._qcolor(color))
            p.setPen(QColor(PAL["border"]))
            p.drawRect(box)

            flags = int(Qt.TextFlag.TextWordWrap)
            need = fm.boundingRect(QRectF(text_x, y, text_w, 400.0 * scale),
                                   flags, str(text)).height()
            p.setPen(QColor(PAL["text"]))
            p.drawText(QRectF(text_x, y, text_w, need), flags, str(text))
            y += max((self._CHIP + 2) * scale, need) + self._CHIP_GAP * scale
            if y > rect.bottom():
                break


class _BaseMapDialog(QDialog):
    """Shared chrome: readout bar, graphics view, side-sector column,
    generate-now checkbox. Subclasses fill the scene via _rebuild()."""

    # Whether this picker offers "…immediately on pick".
    #
    # TRUE for the MODAL pickers, where it is the whole shape of the thing: a
    # station map opens, you click a site, it closes, and the checkbox is how
    # you say whether the click was "put that ICAO in the box" or "put it in
    # the box and run it". There is nowhere else to press Generate from —
    # the dialog is gone.
    #
    # FALSE for the embedded Satellite & Radar panels, which are not modal
    # and never close: see _EmbeddedMixin.
    wants_generate_chk = True

    # Whether the player bar carries its own frames / interval / speed dials.
    # Same split, same reason: a standalone picker has nowhere else to put
    # them, an embedded panel has the tab's rail (see _EmbeddedMixin).
    wants_loop_dials = True

    # -- where did I just right-click, and who answers for it ---------------
    def scene_to_lonlat(self, pos):
        """A scene point as (lon, lat), or None if it is off every panel.

        Walked over the LIVE panels, newest first: a dialog can show several
        at once — CONUS with the OCONUS insets beneath it — each with its
        own extent, so "which panel" has to be settled before "where in it".
        Panels a rebuild superseded are marked cancelled and skipped, or a
        click would be answered by the extent of a map that is gone."""
        for p in reversed(list(getattr(self, "_live_map_panels", ()))):
            if getattr(p, "_cancelled", False):
                continue
            try:
                ll = p.lonlat_for(pos)
            except Exception:                                  # noqa: BLE001
                continue
            if ll is not None:
                return ll
        return None

    def explain_point(self, lon, lat, sectors=()):
        """Hand the point up to whoever can answer for it.

        The map knows WHERE; it does not know what is worth saying about a
        place, and it must not import the launcher to find out. So it walks
        up its own parents for something that answers `_on_map_point` — the
        launcher does — and a dialog running standalone (the demo, the
        tests) simply finds nobody and does nothing."""
        w = self.parent()
        while w is not None:
            fn = getattr(w, "_on_map_point", None)
            if callable(fn):
                fn(lon, lat, list(sectors), self.windowTitle())
                return True
            w = w.parent() if hasattr(w, "parent") else None
        return False

    def __init__(self, parent=None, title="Select sector"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.picked_key = None
        self.picked_label = None
        self.picked_extent = None     # set only by custom picks (quadrants/drawn)
        self.allow_custom_drag = False
        # (key, label, box) of the box the map is drilled into, or None. Only
        # the satellite and radar pickers have this level; see enter_zoom.
        self._zoom = None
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
                f"QPushButton:disabled {{ color:{PAL['muted']}; "
                f"background:{PAL['inset']}; }}"
                f"QCheckBox {{ color:{PAL['text']}; }}")
        self.setStyleSheet(base_css)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(6)

        self.top_row = QHBoxLayout()
        outer.addLayout(self.top_row)

        # Breadcrumb for the region drill-down. Its own row, NOT top_row: the
        # embedded panels hide every top_row widget (the card above already
        # shows Bird + position), and the way back out of a region must not go
        # with them.
        self.crumb_row = QHBoxLayout()
        self.crumb_row.setSpacing(6)
        self.back_btn = QPushButton("← Regions")
        self.back_btn.setObjectName("Outline")
        self.back_btn.setToolTip("Back to the region index for this bird")
        # ONE handler for every level, because there are three now: a drilled-in
        # sector steps out to the region it came from, a region to its index.
        self.back_btn.clicked.connect(self.go_back)
        self.back_btn.hide()
        self.crumb = QLabel("")
        self.crumb.setStyleSheet(f"color:{PAL['muted']}; font-size:12px;")
        self.crumb_row.addWidget(self.back_btn)
        self.crumb_row.addWidget(self.crumb)
        self.crumb_row.addStretch(1)
        outer.addLayout(self.crumb_row)

        self.readout = _ReadoutLabel(lambda: self._hint)
        self.readout.setText(_HINT)
        self.readout.setMinimumHeight(22)
        # ...but no minimum WIDTH. A QLabel with no word wrap reports its
        # whole text as its minimum size hint, so the hint string became the
        # panel's floor: adding "and what's under the point" to _HINT took
        # that floor from 741 px to 920, which silently widened a saved
        # 900-wide pop-out and pushed the tab past a 1366-wide screen. The
        # bar is a status line -- it may be clipped; it may not be the thing
        # that decides how narrow the map can get.
        self.readout.setMinimumWidth(1)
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

        # Legend for single-band imagery (IR, WV, …). Hidden until a
        # subclass that knows how to read its own product code populates it
        # (see _MapImageryMixin._update_colorbar) -- most _BaseMapDialog
        # subclasses (the station/route/hydro pickers) never touch it.
        self.colorbar_strip = _ColorbarStrip(self)
        mid.addWidget(self.colorbar_strip)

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
        self.bottom_row = bottom      # the panels insert their own toggles here
        # Background workers poll this so they stop once the dialog is gone.
        self._alive = True
        if self.wants_generate_chk:
            self.generate_chk = QCheckBox("Generate immediately on pick")
            self.generate_chk.setChecked(True)
            bottom.addWidget(self.generate_chk)
        bottom.addStretch(1)
        # Starts gray: the view fits itself on show, so until the user zooms
        # or pans there is nothing for Fit to undo.
        self.fit_btn = QPushButton("⤢ Fit")
        self.fit_btn.setEnabled(False)
        self.fit_btn.setToolTip(
            "Reset the map to fit the pane.\nGrayed out while the map is "
            "already fitted — scroll to zoom, drag to pan, or "
            "double-click the map.")
        self.fit_btn.clicked.connect(self.view.fit_all)
        self.view.fitChanged.connect(
            lambda fitted: self.fit_btn.setEnabled(not fitted))
        bottom.addWidget(self.fit_btn)
        # kept as an attribute so the embedded-panel mixin can hide it
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        bottom.addWidget(self.cancel_btn)
        outer.addLayout(bottom)

    @property
    def generate_now(self):
        """Did the pick that just happened also order a render?

        Always no where there is no checkbox to ask -- the embedded panels
        never render on a pick at all (see _EmbeddedMixin.accept)."""
        chk = getattr(self, "generate_chk", None)
        return bool(chk is not None and chk.isChecked())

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
                # hide + unparent BEFORE deleteLater: the deferred delete only
                # runs once control reaches the event loop, and until then a
                # merely-removed child keeps painting -- on the embedded panel
                # a bird switch briefly showed both birds' side lists.
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _set_side_visible(self, on):
        """Show or hide the sector column beside the map.

        NEVER shows it once the list has been rehomed into a rail. The rehome
        takes side_scroll out of the mid layout and leaves it behind as an empty
        container (see rehome_side_list), so showing it hands it its default
        geometry -- a 230x480 rectangle in the panel's top-left corner, right on
        top of the breadcrumb row and the corner of the map. It is transparent
        and empty, so nothing looks wrong; it just swallows every click that
        lands inside it, the ← button among them. A rebuild is what re-showed
        it, which is why the button worked until the map was first rebuilt and
        never again."""
        self.side_scroll.setVisible(
            bool(on) and getattr(self, "_side_host", None) is None)

    def _add_side_header(self, text):
        h = QLabel(text)
        h.setStyleSheet(f"color:{PAL['muted']}; font-weight:bold; "
                        f"font-size:11px; margin-top:4px;")
        self.side_box.addWidget(h)

    def _add_side_button(self, key, label):
        b = SideButton(key, label, self)
        fm = b.fontMetrics()
        b.setText(fm.elidedText(label, Qt.TextElideMode.ElideRight,
                                getattr(self, "_side_elide_px", 186)))
        b.clicked.connect(lambda _c, k=key, l=label: self.on_pick(k, l))
        self.side_box.addWidget(b)
        if not hasattr(self, "_side_buttons"):
            self._side_buttons = {}
        self._side_buttons[key] = b
        return b

    def enter_region(self, name):
        """Open a region's own view (None returns to the index). Only the
        satellite picker has regions; everything else ignores it."""

    def enter_zoom(self, key, label=None, extent=None):
        """Drill into ONE box: reframe the map on it and refetch the imagery at
        its own extent. Returns whether it drilled in. Only the satellite and
        radar pickers have a level under their regions; everything else
        declines and the caller falls back to magnifying what is drawn."""
        return False

    def exit_zoom(self):
        """Back out of a drilled-in frame to the level it was opened from."""

    def go_back(self):
        """One level out: the drilled-in frame first, then the region."""
        if self._zoom is not None:
            self.exit_zoom()
            return
        self.enter_region(None)

    def _mark_side_selected(self, key, keep=False):
        """Mark `key`'s row. `keep` marks it without clearing the others — the
        index marks both the selected sector's region row and, if the sector is
        a top-level pick, its own."""
        for k, b in getattr(self, "_side_buttons", {}).items():
            try:
                if k == key:
                    b.set_selected(True)
                elif not keep:
                    b.set_selected(False)
            except RuntimeError:
                pass                      # button already torn down by a rebuild

    def _add_region_button(self, name, count):
        """Index row for a region: opens it rather than picking a sector."""
        b = SideButton(f"region:{name}", f"▸ {name}  ({count})", self)
        fm = b.fontMetrics()
        b.setText(fm.elidedText(b._full_label, Qt.TextElideMode.ElideRight,
                                getattr(self, "_side_elide_px", 186)))
        b.clicked.connect(lambda _c, n=name: self.enter_region(n))
        self.side_box.addWidget(b)
        if not hasattr(self, "_side_buttons"):
            self._side_buttons = {}
        self._side_buttons[f"region:{name}"] = b
        return b

    # -- boxes on hover ----------------------------------------------------
    # The imagery pickers draw their selection boxes ON TOP of live weather.
    # That is right while you are aiming at one and wrong the rest of the time:
    # a dozen cyan rectangles and their labels sit over exactly the echoes and
    # cloud tops the map exists to show, and a resting cursor has no reason to
    # keep them there. So they come up when the cursor is over the map they
    # belong to, and go away when it leaves.
    #
    # PER PANEL, not per scene. The radar index is a CONUS map with four OCONUS
    # insets under it; hovering Alaska should not light up the boxes over the
    # lower 48. Panels are hit-tested by their own scene_rect, and an item
    # belongs to whichever panel holds its centre.
    #
    # Opt-in. The station, route, gauge and state maps have no imagery
    # underneath and their markers ARE the content -- hiding those would leave
    # an empty map with nothing to aim at.
    hover_boxes = False
    _HOVER_HIDEABLE = (SectorBoxItem, RegionBoxItem, MesoFootprintItem,
                       StormFootprintItem)

    def _hover_boxes_invalidate(self):
        """The scene gained items; re-decide visibility once it has settled.

        Deferred a tick on purpose. This fires from MapPanel.__init__, i.e.
        PART WAY through a rebuild -- the region tiles, quadrant cells and
        frame outline are added after it returns, and a pass run now would miss
        every one of them.
        """
        if not self.hover_boxes or getattr(self, "_hover_pending", False):
            return
        self._hover_pending = True
        QTimer.singleShot(0, self._hover_boxes_refresh)

    def _hover_boxes_refresh(self):
        """Re-apply from where the cursor is right now, whether or not it has
        moved. This is what handles a rebuild the cursor did not cause -- a
        side-list click, a combo change -- after which the new boxes would
        otherwise stay up until the next mouse move."""
        self._hover_pending = False
        if not self.hover_boxes:
            return
        try:
            view = self.view
            vp = view.viewport()
            pos = vp.mapFromGlobal(QCursor.pos())
            inside = vp.rect().contains(pos)
            self._hover_boxes_update(view.mapToScene(pos) if inside else None)
        except RuntimeError:
            pass                        # dialog torn down under the timer

    def _hover_boxes_update(self, scene_pos):
        """Cursor moved to `scene_pos` (None = off the map entirely)."""
        if not self.hover_boxes:
            return
        panel = None
        if scene_pos is not None:
            for p in getattr(self, "_live_map_panels", ()):
                try:
                    if not p._cancelled and p.scene_rect().contains(scene_pos):
                        panel = p
                        break
                except RuntimeError:
                    continue            # panel's items went with a scene.clear()
        self._apply_hover_boxes(panel)

    def _hover_boxes_hold(self, on):
        """Force every box up regardless of the cursor, for as long as `on`.

        The side list is the reason. Its rows point AT the map -- hovering one
        lights that sector's box (on_side_hover) -- and a box that is hidden
        because the cursor is over the list instead of the map is a highlight
        nobody can see. Releasing re-decides from the cursor.
        """
        if not self.hover_boxes:
            return
        self._hover_held = bool(on)
        if on:
            self._apply_hover_boxes(None, force_all=True)
        else:
            self._hover_boxes_refresh()

    def _apply_hover_boxes(self, panel, force_all=False):
        """Show the boxes sitting on `panel`, hide the rest.

        Cheap on the common path: the visibility of an item that is already
        right is not touched, so a cursor wandering inside one panel costs a
        containment test per box and no scene updates at all.
        """
        if not force_all and getattr(self, "_hover_held", False):
            return                      # the side list has them pinned up
        rects = []
        for p in getattr(self, "_live_map_panels", ()):
            try:
                if not p._cancelled:
                    rects.append((p, p.scene_rect()))
            except RuntimeError:
                continue
        try:
            items = self.scene.items()
        except RuntimeError:
            return
        for it in items:
            if not isinstance(it, self._HOVER_HIDEABLE):
                continue
            if force_all:
                want = True
            elif panel is None:
                want = False
            else:
                try:
                    centre = it.sceneBoundingRect().center()
                except RuntimeError:
                    continue
                want = any(p is panel and r.contains(centre) for p, r in rects)
            if it.isVisible() != want:
                it.setVisible(want)

    def _box_item(self, key):
        """The map box for `key`, or None (side-list-only sectors have none).
        A 'region:<name>' key resolves to that region's tile on the index."""
        want, cls = key, (SectorBoxItem, StormFootprintItem)
        if isinstance(key, str) and key.startswith("region:"):
            want, cls = key[7:], RegionBoxItem
        for item in self.scene.items():
            if isinstance(item, cls) and item.key == want:
                return item
        return None

    def on_side_hover(self, key, on):
        """Cursor entered/left a list row: light its box on the map and put it
        in the readout, exactly as hovering the box itself would."""
        # ...which means the boxes have to BE there. The cursor is over the
        # list, not the map, so the hover-reveal would otherwise have just
        # hidden the box this is about to highlight.
        self._hover_boxes_hold(on)
        item = self._box_item(key)
        if item is None:
            self.readout.setText(
                self._hint if not on else
                f"{self._side_buttons[key]._full_label}   —   "
                f"no fixed box on this map")
            return
        item.set_hot(on)
        self.on_hover(item if on else None)

    @staticmethod
    def _auto_extent(boxes, pad=2.5):
        lons = [b[0] for _, b in boxes.values()] + [b[1] for _, b in boxes.values()]
        lats = [b[2] for _, b in boxes.values()] + [b[3] for _, b in boxes.values()]
        return [min(lons) - pad, max(lons) + pad,
                max(-85.0, min(lats) - pad), min(85.0, max(lats) + pad)]

    def _debounce(self, attr, ms, fn):
        """(Re)start a single-shot debounce timer stored as self.<attr>. ONE
        reused QTimer per slot -- hover fires constantly, and a new parented
        QTimer per event would pile up for the life of an embedded panel."""
        t = getattr(self, attr, None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            setattr(self, attr, t)
        t.stop()
        try:
            t.timeout.disconnect()
        except TypeError:
            pass
        t.timeout.connect(fn)
        t.start(ms)

# ---------------------------------------------------------------------------
# MapPlayerControls is defined above _BaseMapDialog
# ---------------------------------------------------------------------------

    # -- live imagery ------------------------------------------------------
    # There is no preview column: the imagery is drawn as the map itself (see
    # _MapImageryMixin), so the only chrome it needs is one caption line under
    # the map. Subclasses call this once their own chrome exists.
    def _install_caption(self):
        """Add the player control bar and source/timestamp line, directly above
        the bottom button row (always the last item in the outer layout)."""
        self.player_bar = MapPlayerControls(
            self, loop_dials=self.wants_loop_dials)
        self.preview_cap = QLabel("")
        self.preview_cap.setWordWrap(True)
        self.preview_cap.setStyleSheet(f"color:{PAL['muted']}; font-size:11px;")
        self.preview_cap.setMinimumHeight(24)
        lay = self.layout()
        lay.insertWidget(lay.count() - 1, self.player_bar)
        lay.insertWidget(lay.count() - 1, self.preview_cap)
        # ⤢ Fit is a view control; with a player on the map it rides the
        # player's bar instead of sitting alone in the far bottom corner.
        fit = getattr(self, "fit_btn", None)
        if fit is not None:
            self.bottom_row.removeWidget(fit)
            fit.setStyleSheet(
                self.player_bar.btn_style
                + f"QPushButton:disabled {{ color:{PAL['muted']}; }}")
            bl = self.player_bar.layout()
            bl.insertWidget(bl.indexOf(self.player_bar.frame_label), fit)

    # -- the owner's Generate, on the player's ⤓ menu -----------------------
    def enable_generate(self, callback, label="Generate the full product…",
                        tip="", anim_callback=None, anim_label="",
                        anim_tip=""):
        """Hand this panel the render its owner would have put on the rail.

        `anim_callback` is the same view as a LOOP -- a second item on the
        menu, worded with what it will cost (see MapPlayerControls). An owner
        with no animation to offer leaves it out and the menu keeps one.

        The panel does not know how to make a product -- that is a launcher
        job, spawned with the rail's own combos -- so all this does is put
        the item on the menu and call back. Panels with no owner to ask (the
        standalone dialogs, the demo) never call this and keep the three
        quick saves alone.
        """
        bar = getattr(self, "player_bar", None)
        if bar is None:
            return
        self.on_generate = callback
        self.on_generate_anim = anim_callback
        if not getattr(self, "_generate_wired", False):
            bar.sig_generate_requested.connect(self._on_player_generate)
            bar.sig_generate_anim_requested.connect(
                self._on_player_generate_anim)
            self._generate_wired = True
        bar.enable_generate(label, tip, anim_label, anim_tip)

    def _on_player_generate(self):
        cb = getattr(self, "on_generate", None)
        if callable(cb):
            cb()

    def _on_player_generate_anim(self):
        cb = getattr(self, "on_generate_anim", None)
        if callable(cb):
            cb()

    def closeEvent(self, ev):
        # Invalidate any in-flight fetch: a result landing after this is for a
        # dialog the user has already dismissed.
        self._img_token = getattr(self, "_img_token", 0) + 1
        self._alive = False
        super().closeEvent(ev)


def _nearest_index(src, want):
    """Index of the closest `src` value to each `want`, for a monotonic `src`
    running in EITHER direction (RainViewer rows come back north->south)."""
    import numpy as _np
    src = _np.asarray(src, dtype=float)
    flip = src[0] > src[-1]
    s = src[::-1] if flip else src
    i = _np.clip(_np.searchsorted(s, want), 0, len(s) - 1)
    i_lo = _np.clip(i - 1, 0, len(s) - 1)
    i = _np.where(_np.abs(s[i_lo] - want) < _np.abs(s[i] - want), i_lo, i)
    return (len(src) - 1 - i) if flip else i


def resample_rgba_to_extent(rgba, lon_c, lat_c, extent, out_w, out_h):
    """A lon/lat-gridded RGBA overlay resampled onto a MapPanel's own pixel
    grid (`out_w` x `out_h` spanning `extent`), ready to drape over its
    basemap. Returns an (out_h, out_w, 4) uint8 array, or None on failure.

    Nearest-neighbour on purpose: the source rows are Web Mercator and
    interpolating would smear the dBZ palette's category edges. Plus a coverage
    mask: the panel extent is padded wider
    than the fetched grid, and without the mask searchsorted's clamp would
    stretch the edge row and column across that whole margin."""
    try:
        import numpy as _np
        src = _np.asarray(rgba)
        if src.ndim != 3 or src.shape[2] != 4:
            return None
        lo = _np.asarray(lon_c, dtype=float)
        la = _np.asarray(lat_c, dtype=float)
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        want_lon = _np.linspace(lon0, lon1, int(out_w))
        want_lat = _np.linspace(lat1, lat0, int(out_h))    # row 0 = north

        out = src[_nearest_index(la, want_lat)][:, _nearest_index(lo, want_lon)]
        out = _np.ascontiguousarray(out.astype(_np.uint8))

        dlon = float(_np.median(_np.abs(_np.diff(lo)))) if lo.size > 1 else 0.0
        dlat = float(_np.median(_np.abs(_np.diff(la)))) if la.size > 1 else 0.0
        inx = (want_lon >= lo.min() - dlon) & (want_lon <= lo.max() + dlon)
        iny = (want_lat >= la.min() - dlat) & (want_lat <= la.max() + dlat)
        out[~iny, :, 3] = 0
        out[:, ~inx, 3] = 0
        return out
    except Exception:
        return None


# Standard NWS/NEXRAD base-reflectivity table (frozen copy of
# radar_mrms._DBZ_BOUNDS/_DBZ_COLORS so the preview matches the real products
# without importing the render stack at module scope).
_NWS_DBZ_BOUNDS = [5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75]
_NWS_DBZ_RGB = [
    (0x04, 0xE9, 0xE7), (0x01, 0x9F, 0xF4), (0x03, 0x00, 0xF4),
    (0x02, 0xFD, 0x02), (0x01, 0xC5, 0x01), (0x00, 0x8E, 0x00),
    (0xFD, 0xF8, 0x02), (0xE5, 0xBC, 0x00), (0xFD, 0x95, 0x00),
    (0xFD, 0x00, 0x00), (0xD4, 0x00, 0x00), (0xBC, 0x00, 0x00),
    (0xF8, 0x00, 0xFD), (0x98, 0x54, 0xC6),
    (0x00, 0x00, 0x00),       # >= 75 dBZ: black, radar_mrms._DBZ_OVER
]


def _recolor_rainviewer(rgba):
    """RainViewer's served palette -> the standard NWS reflectivity look.

    The raw tiles use RainViewer's own ramp (tan drizzle wash, cyan->red),
    which reads nothing like the NOAA colortable every real FrostByte radar
    product draws. radar_world already decodes the served colors back to dBZ
    (frozen anchor table), so the preview re-paints those dBZ with the same
    NWS bins as radar_mrms -- and drops sub-5 dBZ, killing the drizzle
    clutter, exactly like the products' mask_below=5. Best-effort: returns
    the input unchanged on any failure."""
    try:
        import numpy as _np
        import radar_world as _rw
        arr = _np.asarray(rgba)
        if arr.ndim != 3 or arr.shape[2] != 4:
            return rgba
        dbz = _rw.decode_rgba(arr)
        out = _np.zeros(arr.shape, dtype=_np.uint8)
        good = _np.isfinite(dbz) & (dbz >= _NWS_DBZ_BOUNDS[0])
        if good.any():
            idx = _np.clip(
                _np.searchsorted(_NWS_DBZ_BOUNDS, dbz[good], side="right") - 1,
                0, len(_NWS_DBZ_RGB) - 1)
            cols = _np.asarray(_NWS_DBZ_RGB, dtype=_np.uint8)[idx]
            out[good, :3] = cols
            out[good, 3] = 235
        return out
    except Exception:
        return rgba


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


def load_world_radar_regions():
    """{key: (lon0, lon1, lat0, lat1)} straight from radar_world.py, so the
    embedded radar panel can preview the RainViewer worldwide regions the GUI
    combo offers (Europe, China, Australia, …) without importing that stack."""
    got = _literal_assigns(_fb_sources.source("radar_world"),
                           {"WORLD_REGIONS"})
    return got.get("WORLD_REGIONS", {})


def load_world_radar_titles():
    """{key: display name} for the worldwide regions, same provenance as
    load_world_radar_regions (radar_world.py's own REGION_TITLE)."""
    got = _literal_assigns(_fb_sources.source("radar_world"),
                           {"REGION_TITLE"})
    return got.get("REGION_TITLE", {})


# ---------------------------------------------------------------------------
# CIRA SLIDER sector fetch -- the satellite panel's live preview.
#
# The old dialog preview was ONE whole-disk tile regardless of which sector was
# hovered/selected; the embedded panel instead shows the chosen sector itself.
# Self-contained on purpose (requests + PIL + pyproj): importing sat.py drags
# in matplotlib/cartopy, several seconds the preview thread shouldn't cost.
# The geostationary constants mirror sat.GEO_SATS -- lon is the SLIDER
# imagery's projection origin (NOT the station longitude, see sat.py), `half`
# the full-disk limb half-angle; metres in the geos plane = scan-angle * H.
#
# THE HOST IS slider, NOT rammb-slider. CIRA renamed the service; the old name
# still answers, but with a 302 to this one -- and a redirect is not free, it is
# a whole second DNS + TCP + TLS handshake on every request the panel makes.
# Measured 2026-09-07 from this machine: 4.3 s to the old name against 2.2 s to
# this one for the SAME latest_times.json, and a sector map is dozens of those.
# ---------------------------------------------------------------------------
_SLIDER_BASE = "https://slider.cira.colostate.edu/data"
_SLIDER_H = 35786023.0
# `half` is the LIMB: the disk's angular radius, which is what decides how much
# of a map a bird can see. `span` is the PYRAMID: how much sky CIRA's square
# tile grid covers, which is what decides where in it a given piece of ground
# lands. They are not the same number, and assuming they were put every
# Himawari map 1.2% off.
#
# GOES's full-disk pyramid is cropped to the disk -- the limb touches the left
# and right edges of the square, measured at zoom 2 as x half-fraction 0.500000
# -- so there the two ARE equal, which is why nothing caught this. Himawari's
# is not: AHI's 5500 x 5500 2 km grid is published with its space margin
# intact, and the disk fills 0.98765 of the square. Its span is that grid's own
# half-width, (5500/2) x 2^16 / CFAC 20466275 degrees = 0.153692 rad, which the
# limb measurement independently puts at 0.15375 +/- 0.0001.
#
# Reading a 0.153692 pyramid as a 0.151852 one samples every pixel 1.2% too far
# out, which draws the ground 1.2% of its distance from nadir TOWARD nadir:
# nothing at the sub-satellite point, a quarter degree over northern Australia,
# half a degree by Indochina. The Meteosat spans are measured off their zoom-0
# tiles (those pyramids carry a margin too) and are unexercised -- both birds
# come off EUMETView here, and CIRA's Meteosat feeds stopped in July.
_SLIDER_GEO = {
    "goes-19":       {"lon": -75.0,  "sweep": "x", "half": 0.151844,
                      "span": 0.151852},
    "goes-18":       {"lon": -137.0, "sweep": "x", "half": 0.151844,
                      "span": 0.151852},
    "himawari":      {"lon": 140.7,  "sweep": "y", "half": 0.151872,
                      "span": 0.153692},
    "meteosat-0deg": {"lon": 0.0,    "sweep": "y", "half": 0.151844,
                      "span": 0.155884},
    "meteosat-9":    {"lon": 45.5,   "sweep": "y", "half": 0.151844,
                      "span": 0.155884},
}
# The 5-minute scan. A GOES full disk is one image every 10 minutes; the CONUS
# (GOES-East) and PACUS (GOES-West) sectors are re-scanned every 5, and SLIDER
# publishes each as its own tile pyramid -- so a map that fits inside one is
# draped from it instead, and its loop steps 5 minutes a frame.
#
# GEOMETRY. Scan-angle (rad) edges of the ABI 2 km sector grid: 2500 x 1500
# pixels at 56 urad, so 0.14 rad across and 0.084 down. SLIDER lays a
# non-square sector into a SQUARE pyramid whose side is the image WIDTH, with
# the image centred vertically and black above and below it (verified against
# the zoom-0 tile: content in rows 125..499 of 625). `_slider_view` turns these
# into the same (origin, side) pair the full disk gets, and the y edges also
# mark where the imagery stops -- past them is padding, which must read as
# transparent rather than as black night. Both tables were checked by warping a
# sector tile and a full-disk tile onto the same lat/lon grid: the cross
# correlation peaks at zero shift for each bird.
_SLIDER_CONUS_GEO = {
    "goes-19": {"x0": -0.101360, "x1": 0.038640, "yt": 0.128240, "yb": 0.044240},
    "goes-18": {"x0": -0.070000, "x1": 0.070000, "yt": 0.128240, "yb": 0.044240},
}
# Native resolution is 2 km at zoom 2 (4x4 tiles of 625 px = the 2500 px grid),
# exactly what the full disk gives at its own zoom 3 -- deeper is upsampling.
# The 12-tile block cap then does the rest: a whole-CONUS map lands on zoom 1
# (4 tiles, the same ground resolution the full disk's zoom 2 was giving it),
# and only a map small enough to fit inside 12 of the zoom-2 tiles pays for
# them. Letting a full-CONUS view take all 16 quadruples a loop's requests --
# measured at 60 s to first frame against 27 -- for detail the pane can't show.
_SLIDER_CONUS_MAX_ZOOM = 2
# HOW DEEP EACH FULL-DISK PYRAMID ACTUALLY GOES, per product.
#
# It was a flat 3 for every product, and that is true of the BANDS and wrong
# for GeoColor -- which is the one the globe drapes the planet in. Probed
# live against the service on 2026-09-07, tile 000 of the middle row:
#
#     goes-19  geocolor  z0..z4 = 200,  z5 = 404      678 px tiles
#     goes-18  geocolor  z0..z4 = 200,  z5 = 404
#     himawari geocolor  z0..z4 = 200,  z5 = 404      688 px tiles
#     goes-19  band_13   z0..z3 = 200,  z4 = 404
#
# So GeoColor carries a whole extra level -- 10848 px across the disk against
# 5424, about 76 px/deg against 38 -- and capping it at 3 was throwing half
# the resolution of the imagery globe away at exactly the zoom someone leans
# in to read it.
#
# A TABLE, NOT AN ASSERTION: _slider_block steps down a level whenever a zoom
# comes back with nothing at all (see its walk), so an entry that is too
# generous costs one wasted round trip and never a blank map. That is what
# makes it safe to state a measured number here rather than probe every time.
_SLIDER_MAX_ZOOM = {"geocolor": 4}
_SLIDER_MAX_ZOOM_DEFAULT = 3
# Below this much of the map inside the sector's footprint, the sector is not
# worth it -- the CONUS scan stops around 51 N, so a view reaching well into
# Canada is mostly full disk anyway. Above it the uncovered strip is filled in
# from the full disk (see fetch_slider_map).
_SLIDER_CONUS_MIN_COVER = 0.55
# At or above this much, the 5-minute scan IS the map: no strip is filled in
# from the full disk. Below it a still gets its strip, and a loop goes to the
# full disk altogether (see loop_plan).
_SLIDER_CONUS_FULL_COVER = 0.985
_SLIDER_UA = {"User-Agent": "Mozilla/5.0 Frostbyte/1.0"}
_SLIDER_DEFAULT_PRODUCT = "geocolor"
# The Sandwich (card code 204) is not a SLIDER product -- CIRA doesn't publish
# one -- so the map used to answer the pick with plain GeoColor and an apology
# in the caption. It is BLENDED HERE instead, out of two pyramids that do
# exist. This id stands in for it everywhere a product id goes:
# _slider_latest_ts hands back the IR band's slots for it, _slider_warp routes
# it to _sandwich_warp, and the sector picking, the loop and the caption never
# learn the difference.
_SLIDER_SANDWICH = "fb_sandwich"
# Its two ingredients per bird: the luminance base, and the window channel that
# tints it.
#
# GeoColor for the base rather than the raw red visible. The RENDERED product
# is vis x IR and goes black at night, which is correct for a day product and
# useless for aiming a floater at 03Z -- and GeoColor's day side is that same
# visible, so by daylight this is the same picture with true-color land and
# ocean under it. After dark the base becomes GeoColor's own IR cloud
# rendering, and the tint still lands on the tops that are cold.
#
# Both birds' window channel is band_13 (10.3 µm on ABI, 10.4 on AHI), and
# SLIDER renders every one of them through CIRA's ircimss2 count scale, which
# is what makes _ir_bt_from_counts a single formula. Meteosat is absent on
# purpose: those birds come off EUMETView here (CIRA's Meteosat feeds are
# frozen), and that WMS serves finished pictures with no counts to read.
_SANDWICH_PARTS = {
    "goes-19":  ("geocolor", "band_13"),
    "goes-18":  ("geocolor", "band_13"),
    "himawari": ("geocolor", "band_13"),
}
_SLIDER_TIMES_TTL = 240.0     # re-check latest_times.json at most this often
# Slots kept per product. The player offers loops of up to 96 frames and a
# stride on top of that, so this is what bounds how far back a loop can reach:
# at the CONUS sector's 5-minute cadence, 10 slots would be under an hour.
_SLIDER_TIMES_KEEP = 120
_SLIDER_TILE_CAP = 36         # decoded tiles kept (LRU); ~1.4 MB each
# How many tiles one block may span, which is the ceiling on how DEEP into the
# pyramid a map is allowed to go: _slider_block picks the zoom that matches the
# panel, then steps back down until the block fits under this.
#
# Sixteen, because that is exactly what the CONUS pyramid's deepest level is.
# GOES CONUS publishes to zoom 2 and no further -- a 4 x 4 grid of 625 px tiles,
# 2500 px across the scan -- so a map showing all of CONUS needs all sixteen or
# it cannot have that level at all. At twelve it fell to zoom 1: a 1250 px
# source stretched across a 1300 px panel, which is the soft, upscaled look the
# CONUS index view has always had. The extra four tiles are about a megabyte.
_SLIDER_BLOCK_TILES = 16
# How far back the CACHE-ONLY pass looks for a complete block. Checking a slot
# costs a stat() there, so it can afford to be generous where the live walk
# (three slots) cannot: an hour of CONUS scans, which is what a session that
# was open a moment ago will have on disk.
_SLIDER_CACHE_SLOTS = 12
# Tiles are fetched this many at a time (see _slider_fetch_tiles). One block is
# up to 16 tiles and each request costs the better part of a second, so fetching
# them one after another put a sector map 10-15 s behind the moment it was asked
# for — long enough that the boot window gave up on it. Six is the same ceiling
# a browser uses per host, against a block size that is already capped.
_SLIDER_TILE_WORKERS = 6
# Loop frames fetched at once. A block is only a handful of tiles, so a loop
# spent most of its time waiting one block at a time: twelve frames took ~35 s,
# and pressing play in the meantime played a single still. Frames are
# independent, so they overlap -- measured 35 s -> 15 s for a 12-frame CONUS
# loop. It costs some duplication: neighbouring frames share a full-disk fill
# slot (the 10-minute scan behind the 5-minute one) and running at the same
# time they both miss the tile cache, so a loop fetches about a third more
# tiles than it did serially. The ceiling below is what keeps that polite.
_SLIDER_LOOP_WORKERS = 4
# ...but the requests they make all land on ONE public service, so the total in
# flight is capped here rather than at 4 x 6. Twice what a browser opens per
# host, for a fetch the user is actively waiting on.
_SLIDER_HTTP_CAP = 12
_slider_http_sem = threading.BoundedSemaphore(_SLIDER_HTTP_CAP)
# ...over CONNECTIONS THAT STAY OPEN. requests.get() builds a fresh session per
# call, which means a fresh TCP handshake and a fresh TLS negotiation for every
# single tile -- two round trips of pure setup in front of 250 KB of picture.
# A browser has never done that: it opens a few sockets to the host and every
# tile after the first rides one that is already warm. This is that, and on a
# link with a slow round trip (Wi-Fi, a saturated uplink) it is most of the
# wait. One pool, shared by every SLIDER request in the process; requests'
# Session is thread-safe for concurrent GETs, and the pool is sized to the
# ceiling above so no thread ever waits for a free connection.
_slider_session = None
_slider_session_lock = threading.Lock()


def _slider_http():
    """The shared keep-alive session for every CIRA request."""
    global _slider_session
    with _slider_session_lock:
        if _slider_session is None:
            import requests
            s = requests.Session()
            s.headers.update(_SLIDER_UA)
            s.mount("https://", requests.adapters.HTTPAdapter(
                pool_connections=4, pool_maxsize=_SLIDER_HTTP_CAP + 4,
                max_retries=0))
            _slider_session = s
        return _slider_session
_slider_lock = threading.Lock()
_slider_times = {}            # (sat, prod, sector) -> (monotonic, [newest ts...])
_slider_tiles = OrderedDict() # (sat, prod, sector, ts, zoom, ty, tx) -> uint8 RGB
_slider_tile_px = {}          # (sat_id, sector) -> measured tile edge (px)
# (sat, prod, sector) whose tiles arrived as plain RGB, with no counts to
# read: a thermal band there drapes the picture instead (see _slider_warp).
_slider_unpaletted = set()


def _slider_latest_ts(sat_id, product=_SLIDER_DEFAULT_PRODUCT, timeout=12,
                      sector="full_disk"):
    """Newest timeslot ints for `sat_id`'s `product`, TTL-cached. A slot can
    be mid-upload (tiles 404), so callers walk this list oldest-ward.

    Per product, not per satellite: the bands and the RGB composites are
    rendered on their own schedules, and a band's newest slot is regularly one
    behind GeoColor's. Per sector too -- the same product is scanned on
    different cadences per sector (full disk 10 min, CONUS 5)."""
    if product == _SLIDER_SANDWICH:
        # The blend is paired to the IR band's clock -- the base is aged onto
        # whichever IR slot answered (see _sandwich_warp) -- so the IR band's
        # slots ARE the Sandwich's, and every caller that walks them (the loop,
        # the sector pick, the CONUS/full-disk pairing) walks the right list.
        parts = _SANDWICH_PARTS.get(sat_id)
        if parts is None:
            return None
        product = parts[1]
    now = time.monotonic()
    key = (sat_id, product, sector)
    with _slider_lock:
        hit = _slider_times.get(key)
        if hit and now - hit[0] < _SLIDER_TIMES_TTL:
            return hit[1]
    try:
        j = _slider_http().get(
            f"{_SLIDER_BASE}/json/{sat_id}/{sector}/{product}/latest_times.json",
            timeout=timeout).json()
        times = sorted({int(t) for t in j.get("timestamps_int", [])
                        if int(t) > 20150000000000},
                       reverse=True)[:_SLIDER_TIMES_KEEP]
    except Exception:
        times = []
    if not times:
        return None
    with _slider_lock:
        _slider_times[key] = (now, times)
    return times


# Where CIRA's own tiles are kept between runs, and how long for.
#
# Keyed by URL, because that is what the tile IS: a timestamped, immutable
# picture. A slot's tiles never change once published, so a hit is always
# correct and only ever becomes uninteresting -- which is what the age cap
# is for. Three hours covers a loop's worth of slots plus the browsing
# either side of it; past that the imagery is not being looked at again.
_SLIDER_DISK_DIR = os.path.join(CACHE_DIR, "slider_tiles")
_SLIDER_DISK_MAX_AGE_S = 3 * 3600
_SLIDER_DISK_SWEEP_EVERY = 400        # tiles written between sweeps
_slider_disk_writes = 0


def _slider_disk_path(url):
    """A tile's place on disk, mirroring the service's own layout so the
    directory is readable and two products can never collide."""
    tail = url.split("/imagery/", 1)[-1]
    if not tail or ".." in tail:
        return None
    return os.path.join(_SLIDER_DISK_DIR, *tail.split("/"))


def _slider_disk_read_key(key):
    """The cache under a plain relative key -- what the WMS half uses,
    having no URL path worth mirroring."""
    if not key or ".." in key:
        return None
    p = os.path.join(_SLIDER_DISK_DIR, *key.split("/"))
    try:
        if time.time() - os.path.getmtime(p) > _SLIDER_DISK_MAX_AGE_S:
            return None
        with open(p, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _slider_disk_write_key(key, blob):
    if not key or ".." in key or not blob:
        return
    _slider_disk_put(os.path.join(_SLIDER_DISK_DIR, *key.split("/")), blob)


def _slider_disk_read(url):
    p = _slider_disk_path(url)
    if not p:
        return None
    try:
        if time.time() - os.path.getmtime(p) > _SLIDER_DISK_MAX_AGE_S:
            return None
        with open(p, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _slider_disk_write(url, blob):
    p = _slider_disk_path(url)
    if not p or not blob:
        return
    _slider_disk_put(p, blob)


def _slider_disk_put(p, blob):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".part"
        with open(tmp, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, p)              # atomic: a torn tile is never read
    except OSError:
        return
    global _slider_disk_writes
    _slider_disk_writes += 1
    if _slider_disk_writes % _SLIDER_DISK_SWEEP_EVERY == 0:
        _slider_disk_sweep()


def _slider_disk_sweep():
    """Drop tiles past the age cap. Cheap and occasional -- every few
    hundred writes -- rather than a timer nothing owns."""
    now = time.time()
    try:
        for root, _dirs, files in os.walk(_SLIDER_DISK_DIR):
            for fn in files:
                p = os.path.join(root, fn)
                try:
                    if now - os.path.getmtime(p) > _SLIDER_DISK_MAX_AGE_S:
                        os.unlink(p)
                except OSError:
                    pass
    except OSError:
        pass


def _slider_fetch_tiles(sat_id, product, ts, zoom, ty0, ty1, tx0, tx1,
                        timeout=12, sector="full_disk", raw=False,
                        report=None, cache_only=False, keep_going=None):
    """Stitch tiles [ty0..ty1]x[tx0..tx1] of the `zoom` grid into one RGB
    array. ALL tiles must exist (a partial timeslot shows black wedges --
    caller falls back to an older slot). Returns (canvas, tile_px) or None.

    `cache_only` answers out of what is already here -- the decoded LRU and
    the tile files on disk -- and returns None the moment a tile would have to
    be downloaded. That is the browser's own trick: paint what the cache holds
    NOW, then go and see whether the sky has moved on. See _refresh_imagery.

    `keep_going()`, if given, is asked before every download, and a False
    answer makes this block a miss without another request going out. It is
    how a map build nobody is waiting for any more stops spending the shared
    connection ceiling (_slider_http_sem) on tiles it will throw away; see
    _MapImageryMixin._start_imagery.

    `report`, if given, is a dict this sets "transport" in when a tile failed
    to ARRIVE (timeout, reset, refused) rather than failing to exist. The two
    look identical from here -- both are a missing tile -- and the caller's
    answer to them is opposite: a 404 means walk to an older slot or a shallower
    zoom, while a timeout means the picture is fine and the LINK is busy, and
    walking down for that trades resolution the user can see for a wait they
    would have paid anyway. See _slider_block.

    `raw` stitches the PALETTE INDEX plane instead ((H, W) uint8, no color).
    SLIDER ships its band imagery as palette PNGs with the enhancement in the
    palette, so the index is still the 8-bit brightness count the channel was
    scaled to -- which is DATA, and the only reason the Sandwich can be blended
    from a tile service. A tile that isn't paletted has no counts to read and
    comes back as a miss."""
    import numpy as _np
    from PIL import Image as _PILImage
    from concurrent.futures import ThreadPoolExecutor
    tsS = str(ts)
    tiles, tile_px = {}, None
    want = [(ty, tx) for ty in range(ty0, ty1 + 1)
            for tx in range(tx0, tx1 + 1)]
    # Cache first, on this thread: a re-fetch of the same slot (a zoom that
    # lands on the same block, an auto-reload that ticked before this sector
    # scanned again) then costs nothing and never spins up a pool.
    missing = []
    for ty, tx in want:
        key = (sat_id, product, sector, ts, zoom, ty, tx, raw)
        with _slider_lock:
            arr = _slider_tiles.get(key)
            if arr is not None:
                _slider_tiles.move_to_end(key)
        if arr is None:
            missing.append((ty, tx))
        else:
            tiles[(ty, tx)] = arr

    def _one(cell):
        """Fetch and decode one tile. None means this timeslot is incomplete —
        the caller falls back to an older one rather than drawing black wedges."""
        ty, tx = cell
        url = (f"{_SLIDER_BASE}/imagery/{tsS[0:4]}/{tsS[4:6]}/{tsS[6:8]}/"
               f"{sat_id}---{sector}/{product}/{tsS}/{zoom:02d}/"
               f"{ty:03d}_{tx:03d}.png")
        # ON DISK FIRST, and this is the difference between the globe
        # feeling instant and feeling broken. Measured on one 15-degree
        # tile of GeoColor: downloading CIRA's source tiles 9.58 s, the
        # warp that turns them into our sheet 0.16 s. Ninety-eight per
        # cent of the wait was the network -- and the LRU above it lives
        # in memory, while the overlay builder is a FRESH SUBPROCESS every
        # time, so every run re-downloaded tiles the last one had just
        # fetched. SLIDER's own viewer has never paid this twice: its
        # tiles are <img src> and the browser's URL cache keeps them. This
        # is that cache, on disk, keyed the same way -- by the URL.
        blob = _slider_disk_read(url)
        if blob is None:
            if cache_only:
                return cell, None       # would have cost a download; stop
            try:
                with _slider_http_sem:  # shared ceiling across concurrent frames
                    # Asked AFTER the wait for a slot, not before it: a build
                    # that was superseded while it queued here must hand the
                    # slot straight to the build that replaced it.
                    if _cancelled(keep_going):
                        return cell, None
                    r = _slider_http().get(url, timeout=timeout)
            except Exception:
                if report is not None:
                    report["transport"] = True
                return cell, None
            if (r.status_code != 200 or
                    not r.headers.get("Content-Type", "").startswith("image")):
                return cell, None
            blob = r.content
            _slider_disk_write(url, blob)
        try:
            im = _PILImage.open(BytesIO(blob))
            if not raw:
                return cell, _np.asarray(im.convert("RGB"))
            # convert() would throw the counts away, and the color it leaves
            # behind is not invertible: ircimss2 hands the same black to a
            # +57 C surface and a -80 C overshoot.
            arr = _np.asarray(im) if im.mode == "P" else None
            if arr is None or arr.ndim != 2:
                _slider_unpaletted.add((sat_id, product, sector))
                return cell, None
            return cell, arr
        except Exception:
            return cell, None

    if missing and cache_only:
        # On this thread and no pool: every one of these is a file read that
        # either hits or ends the pass, so there is nothing to overlap.
        for cell in missing:
            _, arr = _one(cell)
            if arr is None:
                return None             # not all here; the caller wanted free
            tiles[cell] = arr
            key = (sat_id, product, sector, ts, zoom, cell[0], cell[1], raw)
            with _slider_lock:
                _slider_tiles[key] = arr
                while len(_slider_tiles) > _SLIDER_TILE_CAP:
                    _slider_tiles.popitem(last=False)
        missing = []
    if missing:
        if _cancelled(keep_going):
            return None                 # nobody is waiting for this block
        with ThreadPoolExecutor(
                max_workers=min(_SLIDER_TILE_WORKERS, len(missing))) as pool:
            for cell, arr in pool.map(_one, missing):
                if arr is None:
                    return None         # incomplete slot; the rest is wasted
                tiles[cell] = arr
                key = (sat_id, product, sector, ts, zoom, cell[0], cell[1], raw)
                with _slider_lock:
                    _slider_tiles[key] = arr
                    while len(_slider_tiles) > _SLIDER_TILE_CAP:
                        _slider_tiles.popitem(last=False)
    for arr in tiles.values():
        tile_px = arr.shape[0]
    if tile_px is None or len(tiles) != len(want):
        return None
    canvas = _np.zeros(((ty1 - ty0 + 1) * tile_px,
                        (tx1 - tx0 + 1) * tile_px) + (() if raw else (3,)),
                       _np.uint8)
    for (ty, tx), a in tiles.items():
        canvas[(ty - ty0) * tile_px:(ty - ty0 + 1) * tile_px,
               (tx - tx0) * tile_px:(tx - tx0 + 1) * tile_px] = (
            a[:tile_px, :tile_px] if raw else a[:tile_px, :tile_px, :3])
    return canvas, tile_px


def _cancelled(keep_going):
    """True when the build asking has been superseded (see keep_going on
    _slider_fetch_tiles). A callable that raises counts as still wanted: a
    broken check must not quietly blank a map someone is looking at."""
    if keep_going is None:
        return False
    try:
        return not keep_going()
    except Exception:                                        # noqa: BLE001
        return False


def _slider_view(sat_id, sector="full_disk"):
    """Where a sector's SQUARE tile pyramid sits in the geos plane, as
    {'lon', 'sweep', 'left', 'top', 'side', 'clip'} in metres -- 'left'/'top'
    the north-west corner of the square, 'side' its edge, and 'clip'
    (x0, x1, yb, yt) the part of it the instrument actually scans (None for a
    full disk, where the limb is the only edge). None if this bird doesn't
    publish the sector.

    The full disk's square is the bird's `span`, NOT its `half`: what the
    pyramid covers, not what the disk fills. On GOES those are the same number
    and on Himawari they are not -- see _SLIDER_GEO."""
    meta = _SLIDER_GEO.get(sat_id)
    if meta is None:
        return None
    if sector == "full_disk":
        X = _SLIDER_H * meta["span"]
        return {"lon": meta["lon"], "sweep": meta["sweep"],
                "left": -X, "top": X, "side": 2 * X, "clip": None}
    geo = _SLIDER_CONUS_GEO.get(sat_id) if sector == "conus" else None
    if geo is None:
        return None
    x0, x1 = geo["x0"] * _SLIDER_H, geo["x1"] * _SLIDER_H
    yt, yb = geo["yt"] * _SLIDER_H, geo["yb"] * _SLIDER_H
    side = x1 - x0                       # the pyramid is square on the WIDTH
    return {"lon": meta["lon"], "sweep": meta["sweep"], "left": x0,
            "top": (yt + yb) / 2.0 + side / 2.0, "side": side,
            "clip": (x0, x1, yb, yt)}


def _geos_frac_box(sat_id, extent, pad=0.02, sector="full_disk"):
    """Fractional [fx0, fx1, fy0, fy1] (0..1, x east, y down) of the lat/lon
    `extent`'s footprint within the sector's image square, via the geos forward
    projection. None when the box is essentially off this satellite's disk
    (caller then shows the whole disk instead).

    PARTLY off the disk is not off the disk. This used to project the box
    PERIMETER and give up the moment any point of it came back non-finite,
    which is any box that runs past the limb — North America seen from
    GOES-East, whose northwest corner is over the horizon. The caller reads
    None as "no imagery", so a view that is three quarters visible reported
    "Live imagery unavailable right now." and drew nothing at all.

    So the off-disk samples are dropped and what remains is boxed. Nothing
    downstream is misled by that: this box only decides WHICH TILES to pull,
    and _slider_warp maps every output pixel through the projection itself and
    leaves what the bird cannot see transparent, which is how the themed
    basemap is meant to keep the corners of a wide sector map.

    A grid, not a perimeter, for the same reason. Once the limb cuts the box,
    the edge of what's visible is partly the limb ARC — which no perimeter
    sample touches — so boxing the surviving edge points alone would come up
    short exactly where the disk bulges into the view.
    """
    view = _slider_view(sat_id, sector)
    if view is None or extent is None:
        return None
    try:
        import numpy as _np
        from pyproj import Proj
        W, E, S, N = (float(v) for v in extent)
        S, N = max(S, -81.0), min(N, 81.0)
        if E <= W or N <= S:
            return None
        k = 41
        lons, lats = _np.meshgrid(_np.linspace(W, E, k), _np.linspace(S, N, k))
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=view["lon"],
                 sweep=view["sweep"], ellps="WGS84")
        gx, gy = p(lons.ravel(), lats.ravel())
        gx, gy = _np.asarray(gx), _np.asarray(gy)
        X = _SLIDER_H * _SLIDER_GEO[sat_id]["half"]
        seen = (_np.isfinite(gx) & _np.isfinite(gy)
                & (gx * gx + gy * gy <= X * X))
        if seen.sum() < 3:
            return None                 # essentially off this bird's disk
        gx, gy = gx[seen], gy[seen]
        fx = (gx - view["left"]) / view["side"]
        fy = (view["top"] - gy) / view["side"]
        fx0, fx1 = max(0.0, fx.min()), min(1.0, fx.max())
        fy0, fy1 = max(0.0, fy.min()), min(1.0, fy.max())
        pw, ph = (fx1 - fx0) * pad, (fy1 - fy0) * pad
        box = [max(0.0, fx0 - pw), min(1.0, fx1 + pw),
               max(0.0, fy0 - ph), min(1.0, fy1 + ph)]
        if box[1] - box[0] < 1e-3 or box[3] - box[2] < 1e-3:
            return None
        return box
    except Exception:
        return None


def _slider_block(sat_id, frac, target_px=440, max_tiles=_SLIDER_BLOCK_TILES,
                  product=_SLIDER_DEFAULT_PRODUCT, ts_override=None,
                  sector="full_disk", raw=False, cache_only=False,
                  keep_going=None):
    """Fetch the smallest tile block covering `frac` (None -> the whole disk) at
    a zoom that renders it near `target_px` wide, walking back through the last
    few timeslots if the newest one is still uploading.

    `cache_only` builds the block only if every tile is already here, and
    since checking a slot then costs nothing it reaches further back through
    the list -- the newest complete cached frame is what it wants, not
    necessarily the newest published one. It never walks DOWN the pyramid,
    though; see the walk below.

    `keep_going` (see _slider_fetch_tiles) ends the walk the moment it says
    no: a block abandoned mid-download looks like a miss, and walking on to an
    older slot or a shallower zoom would download a whole new block for a map
    nobody is waiting on.

    Returns (canvas, tile_px, zoom, tx0, ty0, ts_str) or None; `raw` makes the
    canvas the 8-bit count plane instead of RGB (see _slider_fetch_tiles). Tile
    count is capped: SLIDER is a shared public service, and zoom 3 over a wide
    sector would be dozens of requests."""
    conus = sector == "conus"
    if ts_override is not None:
        tslist = [ts_override]
    else:
        tslist = _slider_slots(sat_id, product, sector, cache_only)
    if not tslist:
        return None
    T = _slider_tile_px.get((sat_id, sector), 625 if conus else 678)
    top = (_SLIDER_CONUS_MAX_ZOOM if conus
           else _SLIDER_MAX_ZOOM.get(product, _SLIDER_MAX_ZOOM_DEFAULT))
    if frac is None:
        zoom = 1
    else:
        fw = max(frac[1] - frac[0], 1e-3)
        zoom = int(math.ceil(math.log2(max(1.0, target_px / (fw * T)))))
        zoom = max(0, min(top, zoom))
        while zoom > 0:
            n = 2 ** zoom
            tx0 = min(n - 1, max(0, int(frac[0] * n)))
            tx1 = min(n - 1, max(0, int(frac[1] * n)))
            ty0 = min(n - 1, max(0, int(frac[2] * n)))
            ty1 = min(n - 1, max(0, int(frac[3] * n)))
            if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= max_tiles:
                break
            zoom -= 1

    # WALK DOWN, not just back. Timeslots answer "is this frame finished";
    # the ZOOM answers "does this pyramid go this deep", and only the service
    # knows -- a product whose table entry is one level too generous 404s
    # every tile at every slot, which the old single-zoom walk reported as no
    # imagery at all. Stepping down a level on a total miss makes
    # _SLIDER_MAX_ZOOM a measured hint instead of a promise.
    #
    # ...but ONLY on a miss the service actually answered. A tile that timed
    # out is not a tile that does not exist, and this loop could not tell the
    # difference: on a slow or busy link the deep level "failed", the next one
    # up "failed", and the map ended up draped two levels coarser than the
    # pyramid publishes -- soft imagery caused entirely by a slow connection,
    # which is the one explanation a forecaster looking at a blurry map will
    # never guess. `report` separates them (see _slider_fetch_tiles): a
    # transport failure buys one more pass at the SAME zoom before any
    # resolution is given up, and says on stderr when it finally is -- because
    # the fix for a busy link is to wait or free it up, not to quietly throw
    # away half the resolution and leave no trace of why.
    slow = retried = False
    while zoom >= 0:
        n = 2 ** zoom
        if frac is None:
            tx0 = ty0 = 0
            tx1 = ty1 = n - 1
        else:
            tx0 = min(n - 1, max(0, int(frac[0] * n)))
            tx1 = min(n - 1, max(0, int(frac[1] * n)))
            ty0 = min(n - 1, max(0, int(frac[2] * n)))
            ty1 = min(n - 1, max(0, int(frac[3] * n)))
        for ts in tslist[:(_SLIDER_CACHE_SLOTS if cache_only else 3)]:
            if _cancelled(keep_going):
                return None
            report = {}
            got = _slider_fetch_tiles(sat_id, product, ts, zoom, ty0, ty1,
                                      tx0, tx1, sector=sector, raw=raw,
                                      report=report, cache_only=cache_only,
                                      keep_going=keep_going)
            if got is not None:
                canvas, T = got
                _slider_tile_px[(sat_id, sector)] = T
                tsS = str(ts)
                return (canvas, T, zoom, tx0, ty0,
                        f"{tsS[0:4]}-{tsS[4:6]}-{tsS[6:8]} "
                        f"{tsS[8:10]}:{tsS[10:12]} UTC")
            if _cancelled(keep_going):
                return None      # abandoned, not missing: no walk, no warning
            if report.get("transport"):
                slow = True
                break            # the slot is not the problem; the link is
        if slow and not retried:
            # One more pass at THIS zoom before giving up any resolution. The
            # tiles that did arrive are on disk now, so the retry only asks for
            # the ones that didn't -- and a connection to the host is open and
            # warm, which is most of what the first attempt was waiting on.
            retried, slow = True, False
            continue
        if slow:
            print(f"[sector_map] {sat_id} {product} z{zoom:02d}: tiles timed "
                  f"out twice — the link is busy, not the pyramid. Dropping a "
                  f"zoom, so this frame draws soft.", file=sys.stderr)
        if zoom == 0:
            break
        if cache_only:
            # THE CACHE ANSWERS AT THIS ZOOM OR NOT AT ALL. Walking down is how
            # the live fetch finds the level the service really publishes; on
            # the disk it finds whatever a WIDER view left there -- the index
            # view's zoom-2 blocks under a sector drilled into from it -- and
            # hands that picture back upscaled, stamped with this slot's time.
            # The loop then holds the soft frame as if it were the real one
            # (fetch_map_imagery_loop's `reuse`), so the sharp tiles for that
            # slot were never asked for until it aged out of the loop, hours
            # later. A miss here costs the instant paint one frame, and the
            # live pass behind it draws that frame at the right zoom.
            break
        zoom -= 1        # silent, like every other miss in this module
        retried = False
    return None


# ---------------------------------------------------------------------------
# Satellite card product code -> SLIDER product.
#
# The card's codes are FrostByte's own (2 visible, 9 WV, 14 IR, 114 Dvorak BD,
# 201+ the RGB recipes); SLIDER publishes pre-rendered tiles under its own ids.
# This is the map between them, so picking a product in the card changes what
# the sector map is draped in instead of leaving GeoColor up under every choice.
#
# It is a LIKENESS, not the product: SLIDER's band renders carry CIRA's color
# tables and its RGBs are the agency recipes, while Generate renders the same
# channels through FrostByte's own colorbars. Close enough to aim with, which
# is what the map is for.
#
# Codes with no SLIDER equivalent map to the nearest honest stand-in (Dvorak BD
# -> the plain window) or to None, and the caption says which — see
# _slider_product_for. The Sandwich is the one that gets BUILT instead of stood
# in for: _SLIDER_SANDWICH is not a SLIDER id, it is the blend below.
_SLIDER_BY_CODE = {          # GOES/ABI numbering
    "2":   ("band_02", "Red Visible (0.64 µm)"),
    "4":   ("band_04", "Cirrus (1.37 µm)"),
    "5":   ("band_05", "Snow/Ice (1.6 µm)"),
    "6":   ("band_06", "Cloud Particle Size (2.2 µm)"),
    "8":   ("band_08", "Upper-Level WV (6.2 µm)"),
    "9":   ("band_09", "Mid-Level WV (6.9 µm)"),
    "10":  ("band_10", "Lower-Level WV (7.3 µm)"),
    "12":  ("band_12", "Ozone (9.6 µm)"),
    "13":  ("band_13", "Clean IR Window (10.3 µm)"),
    "14":  ("band_13", "Clean IR Window (10.3 µm)"),
    # Dvorak BD is FrostByte's own enhancement of the same window channel;
    # SLIDER has no BD tiles, so the preview shows the plain window.
    "114": ("band_13", "IR Window (10.3 µm — no BD enhancement)"),
    "201": ("jma_day_cloud_phase_distinction_rgb", "Day Cloud Phase RGB"),
    "202": ("eumetsat_nighttime_microphysics", "Nighttime Microphysics RGB"),
    "203": ("cira_natural_fire_color", "Day Fire RGB"),
    # No SLIDER equivalent, so this one is blended here out of two that exist
    # -- the label says which, the way 114's does (see _SANDWICH_PARTS).
    "204": (_SLIDER_SANDWICH, "Sandwich (GeoColor + Clean IR)"),
    "205": ("rgb_air_mass", "Airmass RGB"),
    "206": ("awips_dust", "Dust RGB"),
    "207": ("eumetsat_severe_storms_rgb", "Day Convection RGB"),
}
# AHI is not ABI: Himawari's red visible is band 3 (band 2 is green), its IR
# window menu entry is the 11.2 µm channel, and CIRA files its dust RGB under
# the EUMETSAT name rather than the AWIPS one.
_SLIDER_BY_CODE_AHI = {
    "2":   ("band_03", "Red Visible (0.64 µm)"),
    "6":   ("band_06", "Cloud Particle Size (2.3 µm)"),
    "14":  ("band_14", "IR Window (11.2 µm)"),
    "114": ("band_14", "IR Window (11.2 µm — no BD enhancement)"),
    "206": ("eumetsat_dust", "Dust RGB"),
}
# Codes that ARE SLIDER ids already (the Himawari SLIDER bird's menu).
_SLIDER_NATIVE_LABELS = {
    "geocolor": "GeoColor",
    "band_08": "Upper-Level WV (6.2 µm)",
    "band_09": "Mid-Level WV (6.9 µm)",
    "band_10": "Lower-Level WV (7.3 µm)",
    "band_13": "IR Window (10.4 µm)",
}


def _slider_product_for(sat_id, code):
    """(product id, label, unavailable label) for a card product `code`.

    product id is None when SLIDER has nothing like it; the third element is
    the label of what was ASKED for when that differs from what will be drawn,
    which is what the caption owes the user."""
    code = (code or "").strip()
    if not code or code in ("geocolor", _SLIDER_DEFAULT_PRODUCT):
        return _SLIDER_DEFAULT_PRODUCT, "GeoColor", None
    if code.startswith("band_") or code in _SLIDER_NATIVE_LABELS:
        return code, _SLIDER_NATIVE_LABELS.get(code, code), None
    table = dict(_SLIDER_BY_CODE)
    if sat_id == "himawari":
        table.update(_SLIDER_BY_CODE_AHI)
    hit = table.get(code)
    if hit is None:
        # Not a card code this map knows (the NRL microwave menu, say) —
        # GeoColor without an apology, since there is nothing to compare to.
        return _SLIDER_DEFAULT_PRODUCT, "GeoColor", None
    pid, label = hit
    if pid == _SLIDER_SANDWICH and sat_id not in _SANDWICH_PARTS:
        pid = None                      # nothing here to blend one out of
    if pid is None:
        return _SLIDER_DEFAULT_PRODUCT, "GeoColor", label
    return pid, label, None


# Scene keys for the two products that arrive with no house legend of their
# own. The RGB recipes each have one in sat.py (_LEGEND_DCP and friends,
# drawn on the full renders); GeoColor and Natural Color are the upstream's
# products rather than a FrostByte recipe, so theirs are written here, in
# the same shape and the same quick-guide spirit: chips representative of
# what the picture actually shows, not an exact sample of it.
_LEGEND_GEOCOLOR = [("day · cloud", (0.95, 0.96, 0.98)),
                    ("day · vegetated land", (0.30, 0.40, 0.24)),
                    ("day · ocean", (0.04, 0.10, 0.22)),
                    ("night · cloud (IR)", (0.66, 0.69, 0.74)),
                    ("night · low cloud / fog", (0.35, 0.74, 0.88)),
                    ("city lights", (1.00, 0.84, 0.42))]
# R 1.6µm · G 0.8µm · B 0.6µm -- ice takes the red out, so ice reads cyan
# while water cloud stays white.
_LEGEND_NATURAL = [("ice cloud / snow", (0.35, 0.85, 0.92)),
                   ("water cloud", (0.93, 0.94, 0.96)),
                   ("vegetation", (0.24, 0.55, 0.22)),
                   ("bare ground / desert", (0.72, 0.60, 0.40)),
                   ("ocean", (0.04, 0.07, 0.13))]

# label token -> the sat.py legend constant that reads it. Matched on the
# LABEL rather than the product code because the same code is not the same
# product on every bird: 203 is Day Fire on GOES and Natural Color on MSG
# (see _SLIDER_BY_CODE vs _EUMETVIEW_BY_CODE). The labels are already one
# set of house strings across both, so they are the thing to key on.
_CHIP_KEYS = (("day cloud phase", "_LEGEND_DCP"),
              ("microphysics", "_LEGEND_NTM"),
              ("fire", "_LEGEND_FIRE"),
              ("airmass", "_LEGEND_AIRMASS"),
              ("air mass", "_LEGEND_AIRMASS"),
              ("dust", "_LEGEND_DUST"),
              ("convection", "_LEGEND_DAYCONV"))


def _flat_colorbar_spec(pid, label):
    """The legend for whatever the flat map is draped in, as one of

        ("bar",   cmap, norm, ticks, ticklabels, title)
        ("chips", entries, title)

    or None when the drape is something no key describes.

    Keyed on the product LABEL, so it answers for the SLIDER birds and the
    EUMETView ones off one table (see _CHIP_KEYS). The numbers are
    FrostByte's own fixed scales -- engine.sat._goes_ir_wv_cmap for IR/WV,
    the ranges plot_goes draws for ozone -- and the chips are the house
    ones the full renders already carry, so the map and the product agree
    on what a color means even though the tile itself is the upstream's
    color table (see _SLIDER_BY_CODE)."""
    from matplotlib.colors import Normalize
    from matplotlib import colormaps as _mpl_colormaps
    import sat as _sat
    pid = pid or ""
    lbl = (label or "").lower()

    # FIRST, because its label names two other products: the Sandwich is
    # GeoColor with an IR tint laid over the cold tops, so the only thing
    # with a scale is that tint -- and only over the span it paints. Warmer
    # than the cold start the picture IS GeoColor, and a bar running on
    # past it would be describing pixels it does not color (the same span
    # the globe's own key uses).
    if pid == _SLIDER_SANDWICH or "sandwich" in lbl:
        # The tint's OWN colors over that span, cut out of the IR table on
        # the IR table's own norm. Handing the whole table over with a
        # -110..cold norm squeezed all of it (-110 to +56) into the span,
        # so the legend showed the IR table's warm greys and blacks at
        # -40 C where the map paints green and blue -- which the hover
        # marker, standing on the rung for the pixel under the cursor, made
        # plain.
        import numpy as _np
        from matplotlib.colors import ListedColormap
        full, full_norm = _sat._goes_ir_wv_cmap('ch 14')[:2]
        cold = float(_sat.SANDWICH_COLD_START_C)
        cmap = ListedColormap(full(full_norm(_np.linspace(-110.0, cold, 256))))
        ticks = list(range(-100, int(cold) + 1, 20))
        return ("bar", cmap, Normalize(vmin=-110.0, vmax=cold), ticks,
                [str(t) for t in ticks], "IR tint (°C)")
    if pid in ("band_13", "band_14") or "ir window" in lbl or "dvorak" in lbl:
        cmap, norm, cb_label, ticks, ticklabels = _sat._goes_ir_wv_cmap('ch 14')[:5]
        return ("bar", cmap, norm, ticks, ticklabels, cb_label)
    if pid in ("band_08", "band_09", "band_10") or "wv" in lbl or "water vapor" in lbl:
        cmap, norm, cb_label, ticks, ticklabels = _sat._goes_ir_wv_cmap('wv 6.9')[:5]
        return ("bar", cmap, norm, ticks, ticklabels, cb_label)
    if pid == "band_12" or "ozone" in lbl:
        ticks = list(range(-85, 6, 10))
        return ("bar", _mpl_colormaps["turbo_r"], Normalize(vmin=-85.0, vmax=5.0),
                ticks, [str(t) for t in ticks], "9.6µm Temp (°C)")
    # Clipped mid-word on purpose: the house label says Natural Color and
    # EUMETSAT's own layer says Natural Colour. One token reads both.
    if "natural col" in lbl:
        return ("chips", _LEGEND_NATURAL, "Scene key")
    for token, const in _CHIP_KEYS:
        if token in lbl:
            entries = getattr(_sat, const, None)
            if entries:
                return ("chips", entries, "Scene key")
    if "geocolor" in lbl or "geocolour" in lbl or pid == _SLIDER_DEFAULT_PRODUCT:
        return ("chips", _LEGEND_GEOCOLOR, "Scene key")
    if pid.startswith("band_") or "visible" in lbl or "cirrus" in lbl \
            or "snow" in lbl or "particle size" in lbl:
        # The solar-reflective bands. The tiles are the upstream's own
        # stretch, not this GUI's, so the ladder reads as relative
        # brightness rather than a claimed reflectance value.
        ticks = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
        return ("bar", _mpl_colormaps["gray"], Normalize(vmin=0.0, vmax=1.0),
                ticks, [f"{t:.1f}" for t in ticks], "Relative brightness")
    return None


_LIMB_TRIM = 0.985      # fraction of the limb radius kept (see fetch_slider_map)


_WGS84_F = 1 / 298.257223563    # flattening; the disk is not round on the ground


def geo_disk_extent(sat_id, trim=_LIMB_TRIM):
    """The lat/lon box a geostationary bird's disk fills, or None for an id
    with no geometry here. What a picker map frames itself to.

    `half` in _SLIDER_GEO is the limb SCAN angle -- asin(Re/(Re+H)), 8.70 deg
    -- and a plate-carree frame needs the EARTH-CENTRAL angle to the same
    point, which is a different number entirely: the horizon sits 81.30 deg of
    ground away. Since sin(half) IS Re/(Re+H), the conversion needs no radii of
    its own: for a scan angle a, the central angle is asin(sin a / sin half) - a.

    Framed to the TRIMMED radius rather than the geometric horizon, because the
    outer 1.5% of the scan radius is what _slider_warp drops (aliased limb
    smear, see there) -- and near the limb that 1.5% of scan is ~10 deg of
    ground. Frame to the horizon and every disk floats inside a ring of bare
    basemap it can never fill; frame here and the drawn disk meets the edge of
    the map north, south, east and west.

    Taller than it is wide, by 1.2 deg: the same scan angle reaches FURTHER in
    latitude than in longitude, because the flattened Earth curves away more
    slowly along a meridian. Squaring the box off the equatorial figure alone
    shaved the top and bottom off every disk -- the one direction where the
    ellipsoid is worth the constant (it lands within 0.05 deg of what pyproj
    gives, checked in test_sat_preview)."""
    meta = _SLIDER_GEO.get(sat_id)
    if meta is None:
        return None
    a = float(trim) * meta["half"]

    def _central(sin_limb):
        return math.degrees(math.asin(min(1.0, math.sin(a) / sin_limb)) - a)

    s = math.sin(meta["half"])
    lon_r, lat_r = _central(s), _central(s * (1 - _WGS84_F))
    return [meta["lon"] - lon_r, meta["lon"] + lon_r, -lat_r, lat_r]


# THE WARP'S GEOMETRY IS BUILT ONCE PER VIEW, not once per frame. Where each
# output pixel lands in a tile block depends only on the bird, the sector, the
# map's extent and raster size, and which block of which zoom was fetched --
# never on the slot, the product or the pixels. Every frame of a loop shares
# all of those, and so do the two halves of a Sandwich, yet the projection was
# run for each of them: 341 ms and a 191 MB float64 peak per block at the
# 2.3 Mpx index view, so a 48-frame Sandwich spent about 33 s of CPU on
# ninety-six copies of one answer, four workers at a time.
#
# Held as the `ok` mask plus one int32 source offset per drawn pixel, about
# 11 MB at the index view, and bounded in BYTES because the entries are the
# size of the map: a handful of views, which is what the panels, the loop's
# composite mate and a CONUS frame's full-disk fill ask for at once.
_WARP_INDEX_BYTES = 96 << 20
# Rows projected per pass when an index is built. The whole grid at once was
# the 191 MB peak -- meshgrid, both projected planes and every temporary the
# size of the map, in float64 -- and a slice of rows is the same arithmetic
# on the same numbers.
_WARP_INDEX_ROWS = 256
_warp_index_cache = OrderedDict()      # key -> (ok, src) or an in-flight Event
_warp_index_lock = threading.Lock()


def _warp_index(sat_id, sector, extent, out_w, out_h, zoom, T, tx0, ty0,
                shape):
    """(ok, src) for warping a tile block of `shape` (rows, cols) onto the
    `extent` grid: `ok` (out_h, out_w) bool, False past the limb, outside a
    sub-disk sector's scan or outside the block, and `src` the flat offset into
    the block of every True pixel of `ok`, in C order. None if the projection
    fails. Both arrays are shared between callers and read-only.

    Memoized by exactly those inputs (see _WARP_INDEX_BYTES). The loop's
    workers start together and all ask for the same view in the same instant,
    so one of them builds it and the others wait for that one rather than each
    paying the peak the cache is there to avoid."""
    key = (sat_id, sector, tuple(float(v) for v in extent), int(out_w),
           int(out_h), int(zoom), int(T), int(tx0), int(ty0),
           tuple(int(v) for v in shape[:2]))
    while True:
        with _warp_index_lock:
            hit = _warp_index_cache.get(key)
            if hit is None:
                claim = threading.Event()
                _warp_index_cache[key] = claim
                break
            if not isinstance(hit, threading.Event):
                _warp_index_cache.move_to_end(key)
                return hit
        hit.wait(60)            # another thread is building it
    got = None
    try:
        got = _warp_index_build(sat_id, sector, extent, int(out_w),
                                int(out_h), int(zoom), int(T), int(tx0),
                                int(ty0), shape)
    finally:
        with _warp_index_lock:
            if got is None:
                _warp_index_cache.pop(key, None)
            else:
                _warp_index_cache[key] = got
                _warp_index_cache.move_to_end(key)
                _warp_index_trim()
        claim.set()
    return got


def _warp_index_trim():
    """Drop the least recently used views past _WARP_INDEX_BYTES. Caller holds
    _warp_index_lock. An index still being built has no size yet and stays."""
    def _size(v):
        if isinstance(v, threading.Event):
            return 0
        return v[0].nbytes + v[1].nbytes
    total = sum(_size(v) for v in _warp_index_cache.values())
    for k in list(_warp_index_cache):
        if total <= _WARP_INDEX_BYTES:
            break
        v = _warp_index_cache[k]
        if isinstance(v, threading.Event):
            continue
        total -= _size(v)
        del _warp_index_cache[k]


def _warp_index_build(sat_id, sector, extent, out_w, out_h, zoom, T, tx0, ty0,
                      shape):
    """_warp_index without the memo: the projection itself."""
    view = _slider_view(sat_id, sector)
    if view is None:
        return None
    try:
        import numpy as _np
        from pyproj import Proj
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        lon_row = _np.linspace(lon0, lon1, out_w)
        lat_col = _np.linspace(lat1, lat0, out_h)            # row 0 = N
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=view["lon"],
                 sweep=view["sweep"], ellps="WGS84")
        X = _SLIDER_H * _SLIDER_GEO[sat_id]["half"]
        Wpx = (2 ** zoom) * T
        rows, cols = int(shape[0]), int(shape[1])
        idx_t = _np.int32 if rows * cols < 2 ** 31 else _np.int64
        ok = _np.zeros((out_h, out_w), bool)
        src = []
        for r0 in range(0, out_h, _WARP_INDEX_ROWS):
            r1 = min(out_h, r0 + _WARP_INDEX_ROWS)
            lons, lats = _np.meshgrid(lon_row, lat_col[r0:r1])
            gx, gy = p(lons, lats)
            gx, gy = _np.asarray(gx), _np.asarray(gy)
            # geos metres -> sector image pixels -> pixels inside the block
            px = ((gx - view["left"]) / view["side"] * Wpx - tx0 * T)
            py = ((view["top"] - gy) / view["side"] * Wpx - ty0 * T)
            k = (_np.isfinite(px) & _np.isfinite(py)
                 & (_np.abs(gx) < 1e12) & (_np.abs(gy) < 1e12))
            # Drop the last 1.5% of the disk radius. Right at the limb one
            # source column covers many degrees of ground, which warps into a
            # smeared, aliased ring -- worse than no imagery, and on the
            # composite birds it was masking ground the OTHER satellite sees
            # at a sane angle.
            k &= (gx * gx + gy * gy) <= (_LIMB_TRIM * X) ** 2
            if view["clip"] is not None:
                # A sub-disk sector is a square pyramid around a WIDER-than-
                # tall scan: the rows above and below the scan are black
                # padding, and painting them would drape night over ground the
                # bird simply didn't look at here.
                cx0, cx1, cyb, cyt = view["clip"]
                k &= (gx >= cx0) & (gx <= cx1) & (gy >= cyb) & (gy <= cyt)
            pxi = _np.where(k, px, 0).astype(_np.int64)
            pyi = _np.where(k, py, 0).astype(_np.int64)
            k &= (pxi >= 0) & (pxi < cols) & (pyi >= 0) & (pyi < rows)
            ok[r0:r1] = k
            src.append((pyi[k] * cols + pxi[k]).astype(idx_t))
        src = _np.concatenate(src) if src else _np.zeros(0, idx_t)
        ok.flags.writeable = False
        src.flags.writeable = False
        return ok, src
    except Exception:
        return None


def _slider_sample(sat_id, extent, out_w, out_h, max_tiles=_SLIDER_BLOCK_TILES,
                   product=_SLIDER_DEFAULT_PRODUCT, ts_override=None,
                   sector="full_disk", raw=False, cache_only=False,
                   keep_going=None):
    """A fetched tile block and where each output pixel of `extent` lands in
    it: (canvas, src, ok, ts_str) or None, with `ok` and `src` as _warp_index
    gives them -- `canvas.reshape(-1, bands)[src]` is the picture for
    `out[ok]`.

    The geometry half of _slider_warp, split out so the count plane the
    Sandwich blends from is sampled through exactly the same projection as the
    picture it is blended into -- two warps written twice would eventually
    disagree by a pixel, and the tint would sit off the tops it belongs to."""
    view = _slider_view(sat_id, sector)
    if view is None or extent is None:
        return None
    frac = _geos_frac_box(sat_id, extent, sector=sector)
    if frac is None:
        return None                     # extent doesn't touch this bird's disk
    got = _slider_block(sat_id, frac, target_px=out_w, max_tiles=max_tiles,
                        product=product, ts_override=ts_override, sector=sector,
                        raw=raw, cache_only=cache_only, keep_going=keep_going)
    if got is None:
        return None
    canvas, T, zoom, tx0, ty0, ts_str = got
    index = _warp_index(sat_id, sector, extent, out_w, out_h, zoom, T, tx0,
                        ty0, canvas.shape)
    if index is None:
        return None
    ok, src = index
    return canvas, src, ok, ts_str


def _slider_warp(sat_id, extent, out_w, out_h, max_tiles=_SLIDER_BLOCK_TILES,
                 product=_SLIDER_DEFAULT_PRODUCT, ts_override=None,
                 sector="full_disk", cache_only=False, keep_going=None,
                 values=False):
    """One sector's imagery for `extent`, WARPED out of the geostationary plane
    onto the plate-carrée grid a MapPanel draws on — this is what lets the
    embedded panels use the imagery as the map itself instead of showing it
    beside one.

    Returns ((out_h, out_w, 4) uint8 RGBA, ts_str) or None. Pixels past the
    limb, outside a sub-disk sector's scan, or outside the fetched tile block
    come back fully transparent, so the themed basemap keeps the corners of a
    wide sector map.

    The thermal bands (_SLIDER_THERMAL) are not CIRA's picture: their counts
    are read and drawn through FrostByte's own scale (_thermal_lut).

    `values` asks for the NUMBERS behind the picture instead, in the picture's
    own container (see _value_rgba), so fetch_slider_map's sector pick and
    gap fill and the composites' blend carry them without knowing."""
    if values:
        return _slider_warp_values(sat_id, extent, out_w, out_h,
                                   max_tiles=max_tiles, product=product,
                                   ts_override=ts_override, sector=sector,
                                   cache_only=cache_only,
                                   keep_going=keep_going)
    if product == _SLIDER_SANDWICH:
        return _sandwich_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                              ts_override=ts_override, sector=sector,
                              cache_only=cache_only, keep_going=keep_going)
    lut = (_thermal_lut(product) if product in _SLIDER_THERMAL
           and (sat_id, product, sector) not in _slider_unpaletted else None)
    got = _slider_sample(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                         product=product, ts_override=ts_override,
                         sector=sector, raw=lut is not None,
                         cache_only=cache_only, keep_going=keep_going)
    if got is None and lut is not None \
            and (sat_id, product, sector) in _slider_unpaletted \
            and not _cancelled(keep_going):
        # The tiles came, but as a picture with no counts in it. CIRA's
        # colors beat no drape at all -- or a GeoColor stand-in under a
        # band's caption.
        lut = None
        got = _slider_sample(sat_id, extent, out_w, out_h,
                             max_tiles=max_tiles, product=product,
                             ts_override=ts_override, sector=sector,
                             cache_only=cache_only, keep_going=keep_going)
    if got is None:
        return None
    canvas, src, ok, ts_str = got
    try:
        import numpy as _np
        out = _np.zeros((int(out_h), int(out_w), 4), _np.uint8)
        if lut is not None:
            out[ok] = lut[_np.ascontiguousarray(canvas).reshape(-1)[src]]
            return out, ts_str
        rgb = _np.ascontiguousarray(canvas[..., :3]).reshape(-1, 3)
        out[ok, :3] = rgb[src]
        out[ok, 3] = 255
        return out, ts_str
    except Exception:
        return None


# THE THERMAL BANDS WEAR THE KEY'S COLORS, not CIRA's.
#
# The flat map's legend has always been FrostByte's own scale (see
# _flat_colorbar_spec) while the tiles under it wore CIRA's enhancement, so
# the WV drape was CIRA's grey-and-orange water vapor under a red-to-violet
# bar that described none of it (Evan, 2026-09-24, on a POLO floater: "give
# this satellite product the color table in the colorbar"). The tiles are
# palette PNGs whose INDEX is the McIDAS brightness count, so the picture is
# re-drawn from temperature rather than recolored by guesswork: counts ->
# kelvin (_ir_bt_from_counts) -> the same cmap/norm the legend is baked from.
#
# The GVAR curve is not only the window channel's. Checked against NOAA's
# own CMIP for the same GOES-18 full-disk scan (2026-09-24 12:40Z), every
# on-disk pixel at SLIDER zoom 1: band_09 median bias 0.13 K, 95th
# percentile 1.4 K; band_12 0.23 K and 0.7 K. That is count quantization.
# All six bands below are palette PNGs on GOES-18, GOES-19 and Himawari.
#
# The reflective bands (2/4/5/6) stay CIRA's grey -- their legend already
# says "relative brightness" and claims no number.
_SLIDER_THERMAL = frozenset(("band_08", "band_09", "band_10", "band_12",
                             "band_13", "band_14"))
_thermal_luts = {}


def _thermal_lut(product):
    """(256, 4) uint8 RGBA for each count of `product`, off the scale its
    legend draws (_flat_colorbar_spec), or None when there is no scale to
    draw with -- the caller then drapes CIRA's picture as before. Beyond the
    scale's ends a count takes the end color, as the legend's extends do."""
    if product in _thermal_luts:
        return _thermal_luts[product]
    lut = None
    try:
        import numpy as _np
        spec = _flat_colorbar_spec(product, "")
        if spec is not None and spec[0] == "bar":
            cmap, norm = spec[1], spec[2]
            bt_c = _ir_bt_from_counts(_np.arange(256)) - 273.15
            lut = (_np.asarray(cmap(_np.clip(norm(bt_c), 0.0, 1.0))) * 255.0
                   + 0.5).astype(_np.uint8)
            lut[:, 3] = 255
    except Exception:                                          # noqa: BLE001
        lut = None
    _thermal_luts[product] = lut
    return lut


def _one_scale(sat_ids, product):
    """Do all of `sat_ids` draw card `product` from calibrated counts on the
    one scale? Then two of them already agree on what a color means, and
    _level_to must not re-expose one to match the other: a brightness affine
    on a temperature scale moves pixels to the wrong temperature."""
    for sat_id in sat_ids:
        if sat_id in _EUMETVIEW_LAYERS or sat_id not in _SLIDER_GEO:
            return False
        if _slider_product_for(sat_id, product)[0] not in _SLIDER_THERMAL:
            return False
    return True


def _slider_warp_counts(sat_id, extent, out_w, out_h, max_tiles=_SLIDER_BLOCK_TILES,
                        product="band_13", ts_override=None,
                        sector="full_disk", cache_only=False, keep_going=None):
    """The same warp, carrying the channel's 8-bit COUNTS instead of a picture:
    ((out_h, out_w) uint8, (out_h, out_w) bool valid, ts_str) or None. The
    valid mask is the caller's own to keep or change."""
    got = _slider_sample(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                         product=product, ts_override=ts_override,
                         sector=sector, raw=True, cache_only=cache_only,
                         keep_going=keep_going)
    if got is None:
        return None
    canvas, src, ok, ts_str = got
    try:
        import numpy as _np
        out = _np.zeros((int(out_h), int(out_w)), _np.uint8)
        out[ok] = _np.ascontiguousarray(canvas).reshape(-1)[src]
        return out, ok.copy(), ts_str
    except Exception:
        return None


# THE NUMBERS BEHIND A FRAME, for the legend's hover marker.
#
# The picture cannot be read back into a temperature. The IR table is not
# one-to-one (white at -110 C and again at -15, black at -75, +26 and +56,
# three grey ramps between them), and the Sandwich multiplies its tint into
# GeoColor's luminance -- a pale grey can be an overshooting top or a warm
# low deck. So the marker asks for the COUNTS instead: the same tiles, the
# same slot, the same warp index, the same sector pick and gap fill, the same
# composite blend and parallax pull -- only carrying the channel's count in
# place of its color. Everything that builds a picture already works on RGBA,
# so the count rides in it: R = G = B = count, alpha = where it was measured.
# Blends and the parallax resample then act on counts the way they act on
# color, and the GVAR curve turns whatever comes out back into kelvin.
def _value_product(sat_id, product):
    """The band whose counts stand behind `product`'s colors on `sat_id`
    (a SLIDER product id, as fetch_slider_map takes it), or None when the
    colors are not a scale of one measured number -- GeoColor, the RGB
    recipes, the reflective bands (whose grey IS the value, read off the
    picture), and a thermal band CIRA served without its counts."""
    if product == _SLIDER_SANDWICH:
        parts = _SANDWICH_PARTS.get(sat_id)
        return parts[1] if parts else None
    if product in _SLIDER_THERMAL:
        return product
    return None


def _value_rgba(counts, ok):
    """(h, w) counts + valid mask -> the RGBA container they ride in."""
    import numpy as _np
    out = _np.zeros(counts.shape + (4,), _np.uint8)
    out[..., 0] = out[..., 1] = out[..., 2] = counts
    out[..., 3] = _np.where(ok, 255, 0).astype(_np.uint8)
    return out


def _slider_warp_values(sat_id, extent, out_w, out_h,
                        max_tiles=_SLIDER_BLOCK_TILES,
                        product=_SLIDER_DEFAULT_PRODUCT, ts_override=None,
                        sector="full_disk", cache_only=False, keep_going=None):
    """_slider_warp(values=True): ((out_h, out_w, 4) count RGBA, ts_str) or
    None. `product` may be the picture's own id -- the Sandwich answers with
    its window channel -- or already the band."""
    pid = _value_product(sat_id, product)
    if pid is None or (sat_id, pid, sector) in _slider_unpaletted:
        return None
    got = _slider_warp_counts(sat_id, extent, out_w, out_h,
                              max_tiles=max_tiles, product=pid,
                              ts_override=ts_override, sector=sector,
                              cache_only=cache_only, keep_going=keep_going)
    if got is None:
        return None
    counts, ok, ts_str = got
    return _value_rgba(counts, ok), ts_str


# --- NOAA STAR: the nice-resolution half of the mix --------------------------
# "remember college of dupage AND NOAA's satellite view is mixed in too.
# can't you get the nice resolution sat imagery from NOAA and combine that
# with slider?" -- STAR's CDN publishes the ABI CONUS/PACUS GeoColor as
# whole timestamped JPEGs up to 10000x6000, which is half-kilometer class:
# about twice the linear detail SLIDER's full-disk pyramid tops out at
# (zoom 4, ~76 px/deg). The globe lays these over the SLIDER base wherever
# the view is zoomed deep enough for the difference to exist.
#
# CONUS and PACUS only, deliberately. STAR's timestamped full-disk ladder
# tops out usefully at 10848 (the 21696 exists but is a ~1.4 GB decode per
# frame), which is the resolution SLIDER already serves -- and Himawari is
# not on this CDN at all. So NOAA sharpens the ground the suite actually
# forecasts on, and SLIDER carries the rest of the planet.
#
# The IMAGE IS THE SCAN RECTANGLE. Unlike SLIDER's square pyramid there is
# no padding: the 10000x6000 frame maps corner-to-corner onto the CONUS
# clip box already tabled in _SLIDER_CONUS_GEO (the same ABI domain), so
# the warp below reuses those constants and cannot drift from the tile
# path's geometry. Verified against a SLIDER conus warp of the same box:
# the cross-correlation peaks at zero shift for both birds.
_STAR_BASE = "https://cdn.star.nesdis.noaa.gov"
_STAR_DIRS = {"goes-19": "GOES19", "goes-18": "GOES18"}
# the size ladder STAR renders CONUS GeoColor at, widths ascending
_STAR_WIDTHS = (1250, 2500, 5000, 10000)
_STAR_TIMES_TTL = 240.0
_star_times = {}                # sat_id -> (fetched_monotonic, {width: [ts]})
_star_decoded = OrderedDict()   # url -> (H, W, 3) uint8; tiny LRU, see below
_STAR_DECODE_KEEP = 2


def _star_conus_times(sat_id, timeout=15):
    """{width: [ts strings, newest first]} for a bird's CONUS GeoColor,
    parsed off the CDN's directory listing and cached for a few minutes
    like SLIDER's latest_times.json. The ts format is STAR's own
    YYYYJJJHHMM (julian day)."""
    import time as _t
    import re as _re
    hit = _star_times.get(sat_id)
    if hit is not None and _t.monotonic() - hit[0] < _STAR_TIMES_TTL:
        return hit[1]
    d = _STAR_DIRS.get(sat_id)
    if d is None:
        return {}
    url = f"{_STAR_BASE}/{d}/ABI/CONUS/GEOCOLOR/"
    try:
        r = _slider_http().get(url, timeout=timeout)
        r.raise_for_status()
        found = {}
        for ts, w in _re.findall(
                r'href="(\d{11})_[A-Z0-9]+-ABI-CONUS-GEOCOLOR-(\d+)x\d+\.jpg"',
                r.text):
            found.setdefault(int(w), []).append(ts)
        out = {w: sorted(set(v), reverse=True) for w, v in found.items()}
    except Exception as e:
        print(f"[sector_map] STAR listing unavailable for {sat_id} "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        out = {}
    if out:
        _star_times[sat_id] = (_t.monotonic(), out)
    return out


def _star_conus_image(sat_id, need_w, at=None, timeout=25):
    """One decoded CONUS GeoColor frame: ((H, W, 3) uint8, ts) or None.

    The size is the smallest rung of the ladder that answers `need_w`
    output pixels across the FULL domain, so a modest tile never pays for
    the 10000 px render. `at` (naive UTC) pins the newest frame at or
    before that minute, the loop's way in; None takes the newest.

    Fetched through the same 3-hour disk cache the SLIDER tiles ride
    (keyed by URL -- a timestamped frame is immutable), and the DECODE is
    memoized too: a deep-zoom build cuts several pyramid tiles out of one
    frame, and re-decoding a 10000x6000 JPEG per tile would cost more
    than the fetches."""
    import numpy as _np
    from datetime import datetime as _dt, timedelta as _td
    times = _star_conus_times(sat_id)
    if not times:
        return None
    widths = [w for w in _STAR_WIDTHS if w in times]
    if not widths:
        return None
    pick_w = next((w for w in widths if w >= need_w), widths[-1])
    slots = times[pick_w]
    ts = slots[0] if slots else None
    if at is not None and slots:
        tgt = (at + _td(minutes=1)).strftime("%Y%j%H%M")
        past = [s for s in slots if s <= tgt]
        ts = past[0] if past else None
    if ts is None:
        return None
    d = _STAR_DIRS[sat_id]
    h_of = {1250: 750, 2500: 1500, 5000: 3000, 10000: 6000}
    url = (f"{_STAR_BASE}/{d}/ABI/CONUS/GEOCOLOR/"
           f"{ts}_{d}-ABI-CONUS-GEOCOLOR-{pick_w}x{h_of[pick_w]}.jpg")
    got = _star_decoded.get(url)
    if got is None:
        blob = _slider_disk_read(url)
        if blob is None:
            try:
                r = _slider_http().get(url, timeout=timeout)
                r.raise_for_status()
                blob = r.content
                _slider_disk_write(url, blob)
            except Exception as e:
                print(f"[sector_map] STAR frame unavailable "
                      f"({type(e).__name__}: {e})", file=sys.stderr)
                return None
        try:
            from PIL import Image as _PILImage
            import io as _io
            arr = _np.asarray(
                _PILImage.open(_io.BytesIO(blob)).convert("RGB"))
        except Exception as e:
            print(f"[sector_map] STAR frame undecodable "
                  f"({type(e).__name__}: {e})", file=sys.stderr)
            return None
        arr = _star_declutter(arr)
        # The frame is imagery down to a WHITE CAPTION BAR ("07 Sep 2026
        # 10:01Z - NOAA/NESDIS/STAR - ..."), whose height is nearly fixed
        # in pixels and so a different fraction of every rung (measured:
        # 3.2% of 750, 1.4% of 6000). Found per frame -- rows more than
        # half pure white, walked up from the bottom -- rather than
        # tabled, so a rendering change upstream costs cropped ocean, not
        # a caption draped across the Gulf.
        h = arr.shape[0]
        white = (arr > 235).all(axis=2).mean(axis=1)
        bar_top = h
        while bar_top > int(h * 0.93) and white[bar_top - 1] > 0.5:
            bar_top -= 1
        got = (arr, bar_top)
        _star_decoded[url] = got
        while len(_star_decoded) > _STAR_DECODE_KEEP:
            _star_decoded.popitem(last=False)
    return got[0], ts, got[1]


def _star_declutter(arr):
    """The frame with NOAA's burned-in map lines taken back out.

    STAR draws coastlines and state borders INTO the imagery as thin
    pure-white strokes, and FrostByte draws its own vectors over the
    globe -- two map layers on one picture, one of them unremovable by
    toggle. A stroke is exactly white AND thin (its 5x5 neighborhood is
    mostly not white; a sunlit cloud interior is white WALL TO WALL), so
    those pixels -- dilated a couple of steps to catch the anti-aliased
    fringe -- are refilled with a grey OPENING of the scene: the erosion
    reaches past the stroke to the ground it was drawn over, the dilation
    restores that ground's own brightness, so the fill is dark over night
    ocean and bright over sunlit land alike (a plain minimum would scar
    the day side with a dark stroke-shadow). Where a stroke crosses
    bright cloud it was invisible anyway, and the white-fraction test
    leaves the cloud alone. Without scipy the lines stay, which is only
    cosmetic."""
    try:
        from scipy.ndimage import (uniform_filter, grey_opening,
                                   binary_dilation)
    except ImportError:                                     # pragma: no cover
        return arr
    import numpy as _np
    white = (arr >= 240).all(axis=2)
    if not white.any():
        return arr
    frac = uniform_filter(white.astype("float32"), size=5)
    line = white & (frac < 0.55)
    if not line.any():
        return arr
    line = binary_dilation(line, iterations=2)
    fill = grey_opening(arr, size=(5, 5, 1))
    out = arr.copy()
    out[line] = fill[line]
    return out


def star_domain_extent(sat_id):
    """The lat/lon box a bird's STAR CONUS frame can claim, or None --
    what gates the deep pyramid level to ground the sharper feed exists
    for. Derived from the same clip constants the warp uses."""
    geo = _SLIDER_CONUS_GEO.get(sat_id)
    meta = _SLIDER_GEO.get(sat_id)
    if geo is None or meta is None or sat_id not in _STAR_DIRS:
        return None
    try:
        import numpy as _np
        from pyproj import Proj
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=meta["lon"],
                 sweep=meta["sweep"], ellps="WGS84")
        xs = _np.linspace(geo["x0"], geo["x1"], 41) * _SLIDER_H
        ys = _np.linspace(geo["yb"], geo["yt"], 21) * _SLIDER_H
        gx, gy = _np.meshgrid(xs, ys)
        lon, lat = p(gx.ravel(), gy.ravel(), inverse=True)
        lon, lat = _np.asarray(lon), _np.asarray(lat)
        good = (_np.isfinite(lon) & _np.isfinite(lat)
                & (_np.abs(lon) <= 1e3) & (_np.abs(lat) <= 1e3))
        if good.sum() < 3:
            return None
        # Unwrapped AROUND THE BIRD, not folded at the antimeridian: the
        # PACUS domain crosses it, and a min/max on folded longitudes
        # came back as its own complement (-179.6..179.4).
        lon = ((lon[good] - meta["lon"] + 180.0) % 360.0
               - 180.0 + meta["lon"])
        return [float(lon.min()), float(lon.max()),
                float(lat[good].min()), float(lat[good].max())]
    except Exception:
        return None


def _star_conus_warp(sat_id, extent, out_w, out_h, at=None):
    """A bird's STAR CONUS GeoColor for `extent`, warped onto the same
    plate-carrée grid _slider_warp answers on: ((out_h, out_w, 4) uint8,
    ts str) or None. Transparent outside the scan rectangle and past the
    trimmed limb, so the caller can lay it straight over the SLIDER base
    and keep everything the sharper feed does not cover."""
    geo = _SLIDER_CONUS_GEO.get(sat_id)
    meta = _SLIDER_GEO.get(sat_id)
    if geo is None or meta is None:
        return None
    frac = _geos_frac_box(sat_id, extent, sector="conus")
    if frac is None:
        return None
    got = _star_conus_image(
        sat_id, int(out_w / max(frac[1] - frac[0], 1e-6)), at=at)
    if got is None:
        return None
    img, ts, bar_top = got
    try:
        import numpy as _np
        from pyproj import Proj
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        lons, lats = _np.meshgrid(_np.linspace(lon0, lon1, out_w),
                                  _np.linspace(lat1, lat0, out_h))
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=meta["lon"],
                 sweep=meta["sweep"], ellps="WGS84")
        gx, gy = p(lons, lats)
        gx, gy = _np.asarray(gx), _np.asarray(gy)
        x0, x1 = geo["x0"] * _SLIDER_H, geo["x1"] * _SLIDER_H
        yt, yb = geo["yt"] * _SLIDER_H, geo["yb"] * _SLIDER_H
        px = (gx - x0) / (x1 - x0) * img.shape[1]
        py = (yt - gy) / (yt - yb) * img.shape[0]
        ok = (_np.isfinite(px) & _np.isfinite(py)
              & (_np.abs(gx) < 1e12) & (_np.abs(gy) < 1e12))
        X = _SLIDER_H * _SLIDER_GEO[sat_id]["half"]
        ok &= (gx * gx + gy * gy) <= (_LIMB_TRIM * X) ** 2
        pxi = _np.where(ok, px, 0).astype(_np.int64)
        pyi = _np.where(ok, py, 0).astype(_np.int64)
        ok &= ((pxi >= 0) & (pxi < img.shape[1])
               & (pyi >= 0) & (pyi < bar_top))
        # ...and the NOAA roundel in the bottom-left corner, which rides
        # ABOVE the caption bar (measured to 7.3% of the width and at
        # most 11% of the height over the three rungs checked). Both
        # masked regions are open Pacific at the domain's south-west, so
        # the SLIDER base underneath keeps them.
        ok &= ~((pxi < int(0.08 * img.shape[1]))
                & (pyi > bar_top - int(0.11 * img.shape[0])))
        out = _np.zeros((int(out_h), int(out_w), 4), _np.uint8)
        out[ok, :3] = img[pyi[ok], pxi[ok]]
        out[ok, 3] = 255
        t = _dt_from_star(ts)
        return out, (t.strftime("%Y-%m-%d %H:%M UTC") if t else str(ts))
    except Exception as e:
        print(f"[sector_map] STAR warp failed ({type(e).__name__}: {e})",
              file=sys.stderr)
        return None


def _dt_from_star(ts):
    """STAR's YYYYJJJHHMM stamp as a naive UTC datetime, or None."""
    from datetime import datetime as _dt
    try:
        return _dt.strptime(str(ts), "%Y%j%H%M")
    except (ValueError, TypeError):
        return None


# --- the Sandwich, blended here ---------------------------------------------
# SLIDER has no sandwich product, so the map builds one: GeoColor with the
# house IR enhancement laid over the tops that are cold enough to have a height
# worth reading. See _SANDWICH_PARTS for which two pyramids that takes.

# How far the base may sit from the IR slot it is tinted onto. The two
# pyramids publish on their own clocks and the band lists routinely run a slot
# ahead of GeoColor's -- sometimes hours ahead, for a scan GeoColor has not
# rendered at all. Nearest-slot alone would pair that one with a two-hour-old
# base and draw the tint over cloud that has since crossed the map. Wide
# enough to ride out a missed slot, narrow enough that nothing else gets
# through.
_SANDWICH_PAIR_MAX_S = 900.0


def _slots_pair(ir_ts, base_ts, max_s=_SANDWICH_PAIR_MAX_S):
    """Are these two SLIDER slots close enough in REAL time to blend? Real
    time, not the digits: 175021 and 180021 are ten minutes apart and their
    slot numbers are five thousand."""
    import datetime as _dt
    try:
        a = _dt.datetime.strptime(str(ir_ts)[:14], "%Y%m%d%H%M%S")
        b = _dt.datetime.strptime(str(base_ts)[:14], "%Y%m%d%H%M%S")
    except Exception:
        return False
    return abs((a - b).total_seconds()) <= max_s


def _ir_bt_from_counts(counts):
    """Brightness temperature (K) from SLIDER's 8-bit IR counts.

    The band pyramids are palette PNGs with CIRA's enhancement in the palette,
    so the index behind the color is still the McIDAS brightness count the
    channel was scaled to -- the classic GVAR curve, half a kelvin a count down
    to 242 K and a whole one below it.

    Read back off the bird's own color table rather than assumed: under this
    curve, ircimss2's breaks land on -30, -41, -51, -71, -80 and -92 C, which
    is the CIMSS enhancement's published anchor set. Its two reserved ends land
    harmlessly -- count 0 comes out at +57 C and count 255 at -110 C, one too
    warm to tint and one already past the color table's cold end."""
    import numpy as _np
    c = _np.asarray(counts, dtype=_np.float32)
    return _np.where(c > 176.0, 418.0 - c, 330.0 - c / 2.0)


def _sandwich_blend(base_rgba, counts, ok):
    """GeoColor tinted by the IR window over cold tops -- the Sandwich, in the
    preview's own terms. Returns a new RGBA array, or None if sat.py (which
    owns the tint) can't be reached.

    THE TINT IS THE PRODUCT'S. The color table and both feather constants are
    imported from sat.py rather than restated here, so what the map calls a
    -60 C top and what Generate renders as one cannot drift apart.

    What differs is the luminance underneath: the rendered product multiplies
    the visible, this multiplies GeoColor (see _SANDWICH_PARTS). Where the tint
    is strong the base is pulled toward its own luminance first, so the color
    the eye reads is cloud-top temperature and not temperature times whatever
    GeoColor was painting there -- thin cirrus over green land, or the blue it
    gives low cloud after dark."""
    try:
        import numpy as _np
        import sat as _sat
        cmap, norm = _sat._goes_ir_wv_cmap('ch 14')[:2]
        bt_c = _ir_bt_from_counts(counts) - 273.15
        w = _np.clip((_sat.SANDWICH_COLD_START_C - bt_c)
                     / max(_sat.SANDWICH_FEATHER_C, 1e-6), 0.0, 1.0)
        # No counts for this pixel -> no tint, so a hole in the IR block leaves
        # plain GeoColor rather than a cold-looking bruise.
        w = _np.where(ok, w, 0.0).astype(_np.float32)[..., None]
        col = cmap(norm(bt_c))[..., :3].astype(_np.float32)
        base = base_rgba[..., :3].astype(_np.float32) / 255.0
        lum = (base * _np.array([0.299, 0.587, 0.114], _np.float32)
               ).sum(axis=2)[..., None]
        rgb = ((1.0 - w) * base + w * lum) * ((1.0 - w) + w * col)
        out = _np.empty_like(base_rgba)
        out[..., :3] = _np.clip(rgb * 255.0 + 0.5, 0, 255).astype(_np.uint8)
        out[..., 3] = base_rgba[..., 3]
        return out
    except Exception as e:
        print(f"[sector_map] sandwich blend unavailable "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return None


def _sandwich_warp(sat_id, extent, out_w, out_h, max_tiles=_SLIDER_BLOCK_TILES, ts_override=None,
                   cache_only=False,
                   sector="full_disk", keep_going=None):
    """The Sandwich for `extent`, on the same grid and with the same
    ((out_h, out_w, 4) uint8, ts_str) contract every other product's warp
    returns -- which is the whole point of doing it here: fetch_slider_map's
    sector pick, its CONUS-to-full-disk gap fill and the loop all keep working
    without knowing this one is two fetches.

    The IR leads and the base is AGED ONTO IT (_slider_nearest_ts): the two
    pyramids are rendered on their own schedules, and a slot of drift would put
    the tint on cloud that has already moved out from under it."""
    parts = _SANDWICH_PARTS.get(sat_id)
    if parts is None:
        return None
    base_pid, ir_pid = parts
    if ts_override is not None:
        cands = [int(ts_override)]
    else:
        cands = (_slider_slots(sat_id, ir_pid, sector, cache_only) or [])[
            :(_SLIDER_CACHE_SLOTS if cache_only else 3)]
    for ts in cands:
        if _cancelled(keep_going):
            return None                 # superseded: no older slot either
        # Settled off the (cached) slot lists BEFORE either block is fetched: a
        # scan the base hasn't been rendered for is not going to become
        # blendable once its IR tiles are in hand, and that is a whole tile
        # block spent to learn it.
        base_ts = _slider_nearest_ts(sat_id, base_pid, ts, sector=sector,
                                    cache_only=cache_only)
        if not _slots_pair(ts, base_ts):
            continue                    # no base near this scan: try an older one
        got = _slider_warp_counts(sat_id, extent, out_w, out_h,
                                  max_tiles=max_tiles, product=ir_pid,
                                  ts_override=ts, sector=sector,
                                  cache_only=cache_only, keep_going=keep_going)
        if got is None:
            continue                    # slot still uploading; try an older one
        counts, ok, ts_str = got
        base = _slider_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                            product=base_pid, ts_override=base_ts,
                            sector=sector, cache_only=cache_only,
                            keep_going=keep_going)
        if base is None:
            continue
        blended = _sandwich_blend(base[0], counts, ok)
        if blended is None:
            return None                 # no tint to be had: fall back to plain
        return blended, ts_str
    return None


def _conus_cover(sat_id, extent, out_w=120, out_h=60):
    """Fraction of `extent` the bird's CONUS/PACUS scan actually covers, 0 when
    it doesn't publish one. Decides whether the 5-minute sector is worth
    fetching for this map — see fetch_slider_map."""
    inside = _conus_inside(sat_id, extent, out_w, out_h)
    return 0.0 if inside is None else float(inside.mean())


def _conus_inside(sat_id, extent, out_w, out_h):
    """Which pixels of the map grid the bird's CONUS/PACUS scan reaches, row 0
    north like _view_radius's; None when it doesn't publish one."""
    view = _slider_view(sat_id, "conus")
    if view is None or extent is None:
        return None
    try:
        import numpy as _np
        from pyproj import Proj
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        lons, lats = _np.meshgrid(_np.linspace(lon0, lon1, out_w),
                                  _np.linspace(lat1, lat0, out_h))
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=view["lon"],
                 sweep=view["sweep"], ellps="WGS84")
        gx, gy = p(lons, lats)
        gx, gy = _np.asarray(gx), _np.asarray(gy)
        cx0, cx1, cyb, cyt = view["clip"]
        return (_np.isfinite(gx) & _np.isfinite(gy) & (gx >= cx0)
                & (gx <= cx1) & (gy >= cyb) & (gy <= cyt))
    except Exception:
        return None


_slider_cached_slots_at = {}          # (sat, prod, sector) -> (monotonic, [ts])
_SLIDER_CACHED_SLOTS_TTL = 20.0


def _slider_cached_slots(sat_id, product, sector):
    """The slots this machine already holds tiles for, newest first.

    The cache-only pass cannot ask the service which slots exist -- that is a
    network round trip, and on a busy link it was the entire cost of an
    "instant" paint that then found nothing (measured 7 s to answer None). It
    does not need to: the tile files are laid out under the slot they belong
    to, so the directory IS the answer, and it is the right answer, since a
    slot the cache has never heard of is one it could not draw anyway."""
    key = (sat_id, product, sector)
    now = time.monotonic()
    hit = _slider_cached_slots_at.get(key)
    if hit and now - hit[0] < _SLIDER_CACHED_SLOTS_TTL:
        return hit[1]
    import glob as _glob
    pat = os.path.join(_SLIDER_DISK_DIR, "*", "*", "*",
                       f"{sat_id}---{sector}", product, "*")
    out = []
    for d in _glob.glob(pat):
        base = os.path.basename(d)
        if len(base) == 14 and base.isdigit():
            out.append(int(base))
    out.sort(reverse=True)
    out = out[:_SLIDER_TIMES_KEEP]
    _slider_cached_slots_at[key] = (now, out)
    return out


def _slider_slots(sat_id, product, sector, cache_only=False):
    """The slot list to walk: the service's when there is a network to ask,
    the cache's own when the caller asked for a free answer."""
    if cache_only:
        return _slider_cached_slots(sat_id, product, sector)
    return _slider_latest_ts(sat_id, product, sector=sector)


def _slider_pick_sector(sat_id, extent, product=_SLIDER_DEFAULT_PRODUCT,
                        cache_only=False):
    """(sector, covered_fraction) the auto path will use for this map. Split
    out so a loop can ask for the timestamps of the SAME sector the frames will
    be fetched from — a full-disk slot number does not exist in the CONUS
    pyramid, and asking for one is a whole block of 404s.

    The sector carries a smaller product menu than the full disk, so the pick
    is settled against its published slots (one TTL-cached JSON) rather than by
    discovering the gap a block of tiles at a time."""
    cover = _conus_cover(sat_id, extent)
    if cover < _SLIDER_CONUS_MIN_COVER:
        return "full_disk", cover
    if not _slider_slots(sat_id, product, "conus", cache_only):
        return "full_disk", cover
    return "conus", cover


def _slider_nearest_ts(sat_id, product, target_ts, sector="full_disk",
                       cache_only=False):
    """The sector's slot closest in time to `target_ts`, or None. Used to pair
    a full-disk fill frame with the CONUS frame it is filling in behind."""
    tslist = _slider_slots(sat_id, product, sector, cache_only)
    if not tslist:
        return None
    try:
        return min(tslist, key=lambda t: abs(int(t) - int(target_ts)))
    except Exception:
        return None


# Warp cost (and peak memory) scales with the output grid; past ~2.4 Mpx the
# extra sharpness is invisible under a scene the user is about to zoom.
_MAP_MAX_PX = 2_400_000
# What one loop build may hold in pictures, all frames together. A frame at
# the 2.4 Mpx ceiling is 9.6 MB, so the ceiling alone let a 96-frame loop hold
# over 900 MB for a panel that shows the index view about 640 px tall. Under
# this, loops of up to 48 frames keep the full raster, and a 96-frame loop is
# warped a quarter smaller on each side -- still more pixels than the panel
# draws it at until it is zoomed in.
_LOOP_BYTES = 512 << 20


def _fit_raster(out_w, out_h, max_px):
    """(out_w, out_h) scaled down, aspect kept, to at most `max_px` pixels;
    never below 16 on a side."""
    out_w, out_h = int(max(16, out_w)), int(max(16, out_h))
    if out_w * out_h > max_px:
        s = math.sqrt(float(max_px) / (out_w * out_h))
        out_w, out_h = max(16, int(out_w * s)), max(16, int(out_h * s))
    return out_w, out_h


def _loop_raster(out_w, out_h, n_frames):
    """The raster a loop of `n_frames` is warped at: the panel's own, under
    both the per-frame ceiling and _LOOP_BYTES shared across the loop."""
    per_frame = _LOOP_BYTES // (4 * max(1, int(n_frames)))
    return _fit_raster(out_w, out_h, min(_MAP_MAX_PX, per_frame))


def fetch_slider_map(sat_id, extent, out_w, out_h, max_tiles=_SLIDER_BLOCK_TILES,
                     product=_SLIDER_DEFAULT_PRODUCT, ts_override=None,
                     sector=None, near_ts=None, cache_only=False,
                     keep_going=None, values=False):
    """Live imagery for `extent` in SLIDER's `product` (GeoColor, a single band,
    an RGB composite…), on the plate-carrée grid a MapPanel draws on.

    Picks the sector: a map that sits mostly inside a GOES CONUS/PACUS scan is
    draped from THAT pyramid, because it is re-scanned every 5 minutes against
    the full disk's 10 — the whole reason the sector code exists. Whatever the
    5-minute scan doesn't reach (it stops around 51 N, so most US views lose a
    strip of southern Canada) is filled in behind from the full disk rather
    than left as a bald band across the top of the map. The returned timestamp
    is the CONUS frame's; the fill is the full-disk slot nearest it, which is
    at most a scan cycle off and only in the part of the map no 5-minute scan
    covers.

    Pass `sector` explicitly to force one. `near_ts` asks for the slot closest
    in time to a stamp instead of the newest — how the second disk of a
    composite is aged onto the first one's frame, so the two birds are not ten
    minutes apart where they meet. Ignored when `ts_override` names a slot
    outright.

    `cache_only` draws only from tiles already on disk and never reaches the
    network -- the instant first paint, which the live fetch then replaces.

    `keep_going` (see _slider_fetch_tiles) makes a superseded fetch come back
    None -- never a CONUS frame missing the fill it was abandoned in.
    Returns ((out_h, out_w, 4) uint8 RGBA, ts_str) or None.

    `values` returns the counts behind the picture instead (see _value_rgba),
    through this same sector pick and fill; asked of the BAND, since that is
    what the Sandwich's slots and cached tiles are filed under."""
    if sat_id not in _SLIDER_GEO or extent is None:
        return None
    out_w, out_h = _fit_raster(out_w, out_h, _MAP_MAX_PX)
    if values:
        product = _value_product(sat_id, product)
        if product is None:
            return None

    if sector is not None:
        if ts_override is None and near_ts is not None:
            ts_override = _slider_nearest_ts(sat_id, product, near_ts,
                                             sector=sector,
                                             cache_only=cache_only)
        return _slider_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                            product=product, ts_override=ts_override,
                            sector=sector, cache_only=cache_only,
                            keep_going=keep_going, values=values)

    picked, cover = _slider_pick_sector(sat_id, extent, product,
                                        cache_only=cache_only)
    # Settled against the sector the frames actually come from: a full-disk slot
    # number does not exist in the CONUS pyramid.
    if ts_override is None and near_ts is not None:
        ts_override = _slider_nearest_ts(sat_id, product, near_ts,
                                         sector=picked, cache_only=cache_only)
    if picked == "conus":
        got = _slider_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                           product=product, ts_override=ts_override,
                           sector="conus", cache_only=cache_only,
                           keep_going=keep_going, values=values)
        if got is not None:
            rgba, ts_str = got
            if cover < _SLIDER_CONUS_FULL_COVER:
                # Best effort on the live fetch. In the instant pass it stays
                # free, and a gap the cache cannot fill makes the frame a MISS
                # rather than a frame with a bald strip across the top: the
                # loop holds cache-pass frames instead of fetching them again
                # (fetch_map_imagery_loop's `reuse`), so a strip left for "the
                # live fetch a moment later" was never filled at all -- the
                # live fetch skipped that slot.
                filled = _slider_fill_gap(rgba, sat_id, extent, out_w, out_h,
                                          max_tiles, product, ts_override,
                                          cache_only=cache_only,
                                          keep_going=keep_going,
                                          values=values)
                if cache_only and not filled:
                    return None
            if _cancelled(keep_going):
                return None
            return rgba, ts_str
        # No CONUS tiles for this product/slot (the sector doesn't carry every
        # product the full disk does) — the full disk still does. Unless the
        # miss was this fetch being abandoned, which the full disk won't fix.
        if _cancelled(keep_going):
            return None
    return _slider_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                        product=product, ts_override=ts_override,
                        sector="full_disk", cache_only=cache_only,
                        keep_going=keep_going, values=values)


def _slider_fill_gap(rgba, sat_id, extent, out_w, out_h, max_tiles, product,
                     conus_ts, cache_only=False, keep_going=None,
                     values=False):
    """Paint the full disk into whatever the CONUS scan left transparent, in
    place. Best effort: if the fill doesn't come back the map just keeps the
    basemap there, which is what it would have had anyway. Returns whether
    the fill came back (see fetch_slider_map's cache-only pass)."""
    fd_ts = (_slider_nearest_ts(sat_id, product, conus_ts,
                                cache_only=cache_only)
             if conus_ts is not None else None)
    got = _slider_warp(sat_id, extent, out_w, out_h, max_tiles=max_tiles,
                       product=product, ts_override=fd_ts, sector="full_disk",
                       cache_only=cache_only, keep_going=keep_going,
                       values=values)
    if got is None:
        return False
    fill = got[0]
    gap = (rgba[..., 3] == 0) & (fill[..., 3] > 0)
    rgba[gap] = fill[gap]
    return True


# --- one clock per loop -------------------------------------------------------
# A loop is only as smooth as its slowest part. The 5-minute CONUS/PACUS scan
# stops short of most maps that reach past the lower 48, and a still fills the
# rest in from the full disk (fetch_slider_map). In a loop that fill runs on
# the full disk's 10-minute clock under a 5-minute loop: each full-disk scan is
# shown twice, so that part of the map holds for a frame and then jumps while
# the rest moves every frame. A composite's second bird did the same over its
# whole share of the map whenever it was on a different sector than the first.
# Evan, 2026-09-29, on GOES-18's floater over Polo -- 63% inside PACUS, 37%
# filled: "some clouds move smoother than others".
#
# So a loop runs on ONE clock: the 5-minute scans when every bird's share of
# the map lies inside its own one, every bird's full disk otherwise. GOES-East
# CONUS and GOES-West PACUS scan on the same minutes, and the GOES, Himawari
# and MTG full disks all on the same ten, so the birds of a composite step
# together either way. Evan chose this over 5-minute frames with a stuttering
# edge, knowing CONUS-wide, the West Coast/Southwest views, Mexico and floaters
# that cross the scan's edge become 10-minute loops. Views inside the scan
# (Texas, the Southeast, the Midwest...) keep 5 minutes.

def _loop_shares(ids, extent, grid=None):
    """[(sat_id, mask)]: the pixels of a coarse map grid each bird paints, by
    _blend_view_pair's own rule -- any weight at all, across the feather too --
    in blend order. A bird that paints none of the map is left out. Stricter
    than _view_helps, whose margin is a FETCH decision: a second disk worth a
    round trip may still paint nothing, and must not set the loop's clock."""
    import numpy as _np
    grid = grid or _VIEW_PROBE
    shares, best = [], None
    for sat_id in ids:
        rad = _view_radius(sat_id, extent, *grid)
        if rad is None:
            continue
        on = rad <= _LIMB_TRIM
        if best is None:
            mine = on
        else:
            mine = on & ((rad < best + _VIEW_FEATHER) | (best > _LIMB_TRIM))
            # A feather-width closer to nadir than every bird before it: the
            # blend gives those pixels to this one outright.
            whole = on & (rad <= best - _VIEW_FEATHER)
            for _s, theirs in shares:
                theirs &= ~whole
        if mine.any():
            shares.append((sat_id, mine))
            best = rad if best is None else _np.minimum(best, rad)
    return [(s, m) for s, m in shares if m.any()]


# How much nearer nadir a second bird may be, anywhere it paints, and still be
# left out of a 5-minute loop the first bird's scan covers on its own (in disk
# radius, see _view_radius). A composite's regional box that reaches just past
# the East/West crossover -- Texas, the Central and Southern Plains -- has
# GOES-West painting a sliver there that PACUS does not reach, at most 0.08
# nearer nadir than GOES-East (a few km of parallax on a 10 km top). Leaving it
# out keeps those loops on the 5-minute scan, and makes them the GOES-East view
# of the same box. The Rockies and Great Basin boxes are GOES-West's by 0.15
# and more, and keep both birds.
_LOOP_SLIVER_GAIN = 0.1


def loop_plan(ids, extent, product=None, cache_only=False):
    """(birds, sector) for a loop over `extent`: which of `ids` it draws, and
    the ONE SLIDER sector all of them draw from (None when no SLIDER bird is
    in the picture).

    "conus" with every bird when each bird that paints any of the map has its
    own 5-minute scan over all of its share; "conus" with the first bird alone
    when its scan covers the whole map and the others only paint a crossover
    sliver (_LOOP_SLIVER_GAIN); "full_disk" with every bird otherwise --
    always when a Meteosat (EUMETView, 10 or 15 minutes) paints a share.

    The still in front of a loop and the hover readout ask too, so the frame
    on screen while the loop loads is the one it ends on, and the numbers under
    the cursor come off the scan the frame was drawn from."""
    ids = list(ids)
    shares = _loop_shares(ids, extent)
    if not any(s not in _EUMETVIEW_LAYERS for s, _m in shares):
        return ids, None
    if any(s in _EUMETVIEW_LAYERS for s, _m in shares):
        return ids, "full_disk"          # never a 5-minute clock
    covered = {}
    for sat_id, mine in shares:
        pid = _slider_product_for(sat_id, product)[0]
        inside = _conus_inside(sat_id, extent, *_VIEW_PROBE)
        covered[sat_id] = (
            inside is not None
            and bool(_slider_slots(sat_id, pid, "conus", cache_only))
            and float(inside[mine].mean()) >= _SLIDER_CONUS_FULL_COVER)
    if all(covered.values()):
        return ids, "conus"
    lead = shares[0][0]
    if covered[lead] and len(shares) > 1:
        rad = _view_radius(lead, extent, *_VIEW_PROBE)
        inside = _conus_inside(lead, extent, *_VIEW_PROBE)
        on = rad <= _LIMB_TRIM
        whole = bool(on.any()) and \
            float(inside[on].mean()) >= _SLIDER_CONUS_FULL_COVER
        sliver = all(
            float((rad - _view_radius(s, extent, *_VIEW_PROBE))[m].max())
            < _LOOP_SLIVER_GAIN for s, m in shares[1:])
        if whole and sliver:
            return [lead], "conus"
    return ids, "full_disk"


def loop_sector(ids, extent, product=None, cache_only=False):
    """loop_plan's sector alone, for a loop of these very birds."""
    return loop_plan(ids, extent, product, cache_only)[1]


def fetch_map_imagery_loop(sat_id, extent, out_w, out_h, product=None,
                           num_frames=6, cache_only=False, progress=None,
                           reuse=(), finish=None, keep_going=None, hold=None,
                           sector=None):
    """Fetch recent `num_frames` scan frames for `sat_id` and `product`.
    Returns list of (rgba, ts_str, source_label, unavailable) tuples (oldest to newest).

    `hold(frame)`, if given, runs on every freshly fetched frame after
    `finish`, and what it returns is what the loop keeps, hands to `progress`
    and returns in that frame's place -- how a caller that only wants the
    finished picture turns each frame into one as it lands and lets the raster
    go, instead of the loop holding every raster until the last one arrives.
    It must keep the slot's stamp at [1]. Held `reuse` frames skip it.

    `keep_going()` is asked before every frame and inside every tile block
    (see _slider_fetch_tiles); once it says no, no frame starts, no tile
    request goes out, and the loop comes back [] -- a loop cut short is not a
    loop, and nobody asked for one any more.

    `finish(frame)` runs on every freshly fetched frame before it is counted
    or handed to `progress` -- how a composite blends its second bird into
    each frame as it lands (see fetch_map_imagery_loop_multi). Held `reuse`
    frames skip it; they were finished when they were made.

    `reuse` is frames the caller already holds (this function's own tuples,
    typically the cache_only pass). A slot one of them already answers is
    handed back as-is instead of warped again, so a new scan landing costs
    ONE frame, not the whole loop. Fallback frames (a product that had not
    rendered yet) are not reused: the slot may have it by now.

    A held frame is matched on its slot ALONE, so it has to be the frame the
    live fetch would have drawn -- nothing checks its zoom or its fill. The
    cache_only pass is built to guarantee that: it answers at the zoom the
    live fetch starts at or not at all (_slider_block), and a CONUS frame
    whose full-disk fill is not on disk is a miss (fetch_slider_map). Anything
    softer would be held until its slot aged out of the loop.

    The frames are the SLOTS OF ONE SECTOR -- `sector`, or loop_sector's
    answer for this bird alone -- so every part of every frame is the same
    scan: 5 minutes where the CONUS scan covers the whole map, the full disk's
    10 anywhere it does not. Never a 5-minute loop with a 10-minute strip in
    it (see loop_sector)."""
    if sat_id in _EUMETVIEW_LAYERS:
        if cache_only:
            return []                    # the WMS half has no free frames
        return fetch_eumetview_loop(sat_id, extent, out_w, out_h, product,
                                    num_frames=num_frames,
                                    keep_going=keep_going)

    pid, label, missing = _slider_product_for(sat_id, product)
    if sector is None:
        sector = loop_sector([sat_id], extent, product,
                             cache_only=cache_only) or "full_disk"
    # Slot numbers are per pyramid: a full-disk slot does not exist in the
    # CONUS one, so the list comes from the sector the frames are drawn from.
    tslist = _slider_slots(sat_id, pid, sector, cache_only)
    if not tslist:
        return []
    ts_subset = sorted(tslist[:num_frames])
    held = {}
    for f in reuse or ():
        slot = _slot_of(f[1])
        if slot and not f[3]:
            held[slot[:12]] = f

    def _one(ts):
        """One slot, or None. A slot the product hasn't rendered yet falls back
        to GeoColor, which is what the caption then says it is."""
        if _cancelled(keep_going):
            return None
        if str(ts)[:12] in held:
            return held[str(ts)[:12]]
        fr = _fetch(ts)
        if fr is not None and finish is not None and not _cancelled(keep_going):
            try:
                finish(fr)
            except Exception:                                # noqa: BLE001
                pass            # an unblended frame still beats no frame
        if fr is not None and hold is not None and not _cancelled(keep_going):
            try:
                fr = hold(fr)
            except Exception:                                # noqa: BLE001
                pass            # the raster itself is still a frame
        return fr

    def _fetch(ts):
        got = fetch_slider_map(sat_id, extent, out_w, out_h, product=pid,
                               ts_override=ts, sector=sector,
                               cache_only=cache_only, keep_going=keep_going)
        if got is not None:
            return (got[0], got[1], label, missing)
        if pid == _SLIDER_DEFAULT_PRODUCT or _cancelled(keep_going):
            return None
        got = fetch_slider_map(sat_id, extent, out_w, out_h, ts_override=ts,
                               sector=sector, cache_only=cache_only,
                               keep_going=keep_going)
        if got is None:
            return None
        return (got[0], got[1], "GeoColor",
                _PRODUCT_CARD_LABELS.get((product or "").strip(), label))

    # Frames overlap; their tile requests still share one ceiling (see
    # _slider_http_sem). map() keeps them in slot order, so the loop plays
    # forward however the fetches finish.
    if cache_only:
        # Nothing to overlap: these are file reads and warps, and the pool
        # would only add threads to contend for the same CPU.
        out = [f for f in (_one(ts) for ts in ts_subset) if f is not None]
        return [] if _cancelled(keep_going) else out

    # HANDED OVER AS THEY LAND, because a 48-frame loop off a shared public
    # service is a minute of silence otherwise and the reader has no way to
    # tell it from a hang -- and because there is no reason to sit on frames
    # that are already decoded. `progress(done, total, landed)` gets the
    # count AND everything that has arrived, sorted oldest-first so it is a
    # playable loop in its own right rather than a bag of frames.
    #
    # The pool hands them back in completion order, not slot order, so the
    # sort is what makes a partial loop coherent: frames appear scattered
    # through the timeline and the animation fills in rather than growing
    # only at one end.
    done, seen = [0], threading.Lock()
    landed = []

    def _counted(ts):
        got = _one(ts)
        if progress is not None and not _cancelled(keep_going):
            with seen:
                done[0] += 1
                n = done[0]
                if got is not None:
                    landed.append(got)
                # copied under the lock: the caller walks this on its own
                # thread while the pool is still appending to the original
                snap = sorted(landed, key=lambda f: f[1])
            try:
                progress(n, len(ts_subset), snap)
            except Exception:                                # noqa: BLE001
                pass            # a broken readout must not lose the frame
        return got

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(
            max_workers=min(_SLIDER_LOOP_WORKERS, len(ts_subset))) as pool:
        out = [f for f in pool.map(_counted, ts_subset) if f is not None]
    return [] if _cancelled(keep_going) else out


# --- more than one disk under one map ---------------------------------------
# The composite birds are two satellites, and their sector maps are drawn wide
# enough that neither one reaches across: North America from GOES-East loses
# everything past its limb -- the Pacific, Alaska, the western third of the map
# -- which is exactly the ground GOES-West sits over.
#
# WHICH BIRD OWNS A PIXEL IS GEOMETRY, NOT FETCH ORDER. The disks used to be
# stacked: the first one to answer kept every pixel it had, and the rest only
# filled what it left transparent. That draws the seam on the PRIMARY BIRD'S
# LIMB, which is the worst line on the map to put it. A degree from the limb one
# source column covers hundreds of km of ground, cloud tops are thrown tens of km
# off position by parallax, and the scene washes out to a flat grey -- so the map
# handed the western third of North America to GOES-East at 72 deg off nadir
# while GOES-West sat directly over it. The result was a bright arc from the
# Yukon to the ITCZ with the same cloud drawn twice, offset, on either side of
# it.
#
# So each pixel goes to whichever bird is looking closest to straight down
# there, feathered across the crossover so nothing steps. That crossover is the
# meridian halfway between the two sub-points (about 106 W for East+West, 37 W
# for East+Meteosat), bowing poleward with latitude -- the same handoff
# COMPOSITE_SECTORS' per-sector `seam` makes in the products, arrived at from
# the geometry instead of a table, because this map spans every sector at once
# and no single seam longitude is right for all of them.
#
# Measured on the North America index view: GOES-East alone covers 62% of the
# box, and the second disk takes it to 92%.
#
# HOW WIDE THE HANDOFF IS. Half-width of the feather, in fractions of the disk
# radius. Radius difference runs about 0.011 per degree of longitude near the
# crossover, so this is a band about 1.5 deg wide at 40 N, widening on its own
# toward the pole where the two views separate more slowly.
#
# AND WHY IT IS NARROW. It was 0.05 once -- nine degrees, chosen to match the
# products' feather -- and nine degrees of crossfade is nine
# degrees of DOUBLE VISION. The two birds look at the same cloud from 75 W and
# 137 W, and at the crossover each is about 56 deg off nadir: a top at 10 km is
# drawn some 15 km west of the ground under it by East and 15 km east of it by
# West. Measured on the 2026-09-19 scans, warped to one grid: sea-level
# coastline registers to under a pixel at 150 px/deg, so the navigation is
# right and this is not a warp bug -- but cloud through the band correlates 15
# to 25 km apart. Averaging two pictures of the same storm that far apart is a
# ghost, and every extra degree of feather ghosts another degree of map.
#
# What a feather is FOR is hiding a STEP, and at the crossover there is no step
# left to hide. _level_to has already matched the exposure, and the crossover is
# by definition the meridian where the two birds see the ground equally well --
# high-frequency detail measured either side of it comes out the same whichever
# disk drew it. So the crossfade only has to run long enough for the eye to read
# a handoff instead of an edge, which is a degree or so; past that it buys
# nothing but the ghost.
_VIEW_FEATHER = 0.0085
# The same geometry asked about a FETCH rather than about a pixel, and that
# question wants the wider tolerance: "would this disk change anything
# ANYWHERE on the map" is worth a round trip on a margin the blend itself would
# round to one side. Split off the feather so narrowing the crossfade cannot
# quietly stop a second disk from being fetched at all.
_VIEW_MARGIN = 0.05
# Grid the "is this disk worth a fetch" question is answered on. Coarse on
# purpose: it asks whether a bird improves on the map ANYWHERE, which no amount
# of resolution changes, and it runs before every fetch including the ones it
# talks the caller out of.
_VIEW_PROBE = (120, 80)


def _view_radius(sat_id, extent, out_w, out_h):
    """How far off nadir this bird is looking, for every pixel of the map grid:
    0 straight down, 1 at the limb, inf past it (and for a bird with no known
    sub-point). Pure geometry -- no tiles, no network.

    Normalized disk radius rather than the ground angle it stands for: it is
    monotonic in that angle, so it orders the birds identically, and it is what
    the warp already computes to trim the limb."""
    meta = _SLIDER_GEO.get(sat_id)
    if meta is None or extent is None:
        return None
    try:
        import numpy as _np
        from pyproj import Proj
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        lons, lats = _np.meshgrid(_np.linspace(lon0, lon1, out_w),
                                  _np.linspace(lat1, lat0, out_h))  # row 0 = N
        p = Proj(proj="geos", h=_SLIDER_H, lon_0=meta["lon"],
                 sweep=meta["sweep"], ellps="WGS84")
        gx, gy = p(lons, lats)
        gx, gy = _np.asarray(gx, float), _np.asarray(gy, float)
        ok = (_np.isfinite(gx) & _np.isfinite(gy)
              & (_np.abs(gx) < 1e12) & (_np.abs(gy) < 1e12))
        rad = _np.full(gx.shape, _np.inf)
        X = _SLIDER_H * meta["half"]
        rad[ok] = _np.hypot(gx[ok], gy[ok]) / X
        return rad
    except Exception:
        return None


def _view_helps(base_rad, rad):
    """Would a bird with this view geometry change anything under a map already
    covered by `base_rad`? Decided before the fetch, so a bird that can only
    repeat what is already on screen at a worse angle never costs a round trip
    -- which is what keeps single-bird views and the small composite sectors at
    the price they were."""
    if base_rad is None or rad is None:
        return True                     # no geometry to judge on -- just fetch
    import numpy as _np
    return bool(_np.any((rad <= _LIMB_TRIM) & (rad < base_rad + _VIEW_MARGIN)))


def _stamp_time(ts_str):
    """A map caption's timestamp ('2026-08-06 22:10 UTC') as a datetime, or
    None. Real time, not the digits: two frames either side of an hour boundary
    are five minutes apart, and comparing their slot numbers as integers says
    otherwise."""
    try:
        import datetime as _dt
        return _dt.datetime.strptime(str(ts_str).replace(" UTC", ""),
                                     "%Y-%m-%d %H:%M")
    except Exception:
        return None


def _slot_of(ts_str):
    """The same stamp as the SLIDER slot the pyramids are keyed on, for asking a
    second disk for the frame that is already on screen. None if it doesn't
    parse."""
    t = _stamp_time(ts_str)
    return t.strftime("%Y%m%d%H%M%S") if t is not None else None


def _nearest_frame(frames, ts_str):
    """The frame of `frames` closest in time to `ts_str` — how a second bird's
    loop is paired to the primary's, since the two publish on their own slot
    clocks and can hand back loops of different lengths. Falls back to the
    newest when the stamps don't parse."""
    if not frames:
        return None
    want = _stamp_time(ts_str)
    if want is None:
        return frames[-1]
    best, best_gap = frames[-1], None
    for fr in frames:
        got = _stamp_time(fr[1])
        if got is None:
            continue
        gap = abs((got - want).total_seconds())
        if best_gap is None or gap < best_gap:
            best, best_gap = fr, gap
    return best


def _merge_rad(base_rad, rad):
    """The view geometry of a map that is now two birds deep: whichever of them
    is looking closer to straight down at each pixel. What a third disk would be
    judged against."""
    if base_rad is None or rad is None:
        return None
    import numpy as _np
    return _np.minimum(base_rad, rad)


def _fill_gap(base, fill):
    """Paint `fill` into `base`'s transparent pixels, in place. True if it
    changed anything. The no-geometry fallback for _blend_view_pair, and still
    the whole story within ONE bird (see _slider_fill_gap)."""
    gap = (base[..., 3] == 0) & (fill[..., 3] > 0)
    if not gap.any():
        return False
    base[gap] = fill[gap]
    return True


# TWO quantiles, not one. The composite birds' halves come from different
# services, and each renders the product its own way -- so what separates them
# is a CURVE, not a brightness. Measured live on the 10.3 um window
# (2026-08-11, GOES-19 via SLIDER against Meteosat-0 via EUMETView): CIRA's ramp
# ran 3.2x EUMETView's at the 5th percentile and 1.1x at the 95th. A single gain
# moved the mean quantile gap from 43 counts to 39 -- it changed how the map
# looked without joining the halves. Matching level AND spread takes it under 2.
_LEVEL_QUANTILES = (10.0, 90.0)
# Bounds. The two frames can be a scan cycle or more apart, so "shared ground"
# may be sunlit on one bird and past the terminator on the other; a fit that
# extreme is likelier to be that than a genuine difference of rendering, and
# half a map dragged to white is worse than a residual step. Past these it
# corrects as far as it can and leaves the rest.
_LEVEL_SPREAD_LIMITS = (0.40, 2.50)   # how far the fill's contrast may be rescaled
_LEVEL_SHIFT_LIMIT = 96.0             # counts its black point may be moved
_LEVEL_MIN_PX = 2000        # too little shared ground to fit anything on
_LEVEL_MIN_LUMA = 12.0      # a side that is essentially black: leave it alone
_LEVEL_MIN_SPREAD = 4.0     # a flat raster has no ramp to match


def _level_to(base, fill, both):
    """`fill` re-levelled to `base`'s brightness over the ground they SHARE.

    The composite birds draw their two halves from different services, and each
    renders its own way: the same cloud deck comes back materially brighter from
    one than the other, so the map reads as a bright half and a dark half with
    the join down the middle. Geometry decides which bird owns a pixel
    (_blend_view_pair); this decides they at least agree on exposure first.

    One affine on luminance -- fitted so the fill's two _LEVEL_QUANTILES land on
    the base's, then applied to all three channels together, which moves level
    and contrast while leaving hue alone. Per-channel fits would also neutralise
    colour, and the two services' colorizations are legitimately different: a
    cold top enhanced blue by one and red by the other should stay blue and red,
    not be argued into a common cast.

    Fitted on quantiles rather than extremes, so a cloud field on one side or a
    stray bright limb pixel can't set the ramp, and skipped rather than guessed
    at when there is too little shared ground, when a side is essentially black,
    or when either ramp is flat. Returns `fill` itself when it declines, so
    callers can assign unconditionally."""
    import numpy as _np
    if both is None or both.sum() < _LEVEL_MIN_PX:
        return fill
    b = base[..., :3][both].astype(_np.float32).mean(axis=1)
    f = fill[..., :3][both].astype(_np.float32).mean(axis=1)
    if float(_np.median(b)) < _LEVEL_MIN_LUMA or float(_np.median(f)) < _LEVEL_MIN_LUMA:
        return fill
    lo_b, hi_b = (float(v) for v in _np.percentile(b, _LEVEL_QUANTILES))
    lo_f, hi_f = (float(v) for v in _np.percentile(f, _LEVEL_QUANTILES))
    if (hi_b - lo_b) < _LEVEL_MIN_SPREAD or (hi_f - lo_f) < _LEVEL_MIN_SPREAD:
        return fill
    spread = float(_np.clip((hi_b - lo_b) / (hi_f - lo_f), *_LEVEL_SPREAD_LIMITS))
    shift = float(_np.clip(lo_b - spread * lo_f,
                           -_LEVEL_SHIFT_LIMIT, _LEVEL_SHIFT_LIMIT))
    if abs(spread - 1.0) < 0.02 and abs(shift) < 2.0:
        return fill                      # already matched; don't touch the bytes
    out = fill.copy()
    out[..., :3] = _np.clip(fill[..., :3].astype(_np.float32) * spread + shift,
                            0, 255).round().astype(_np.uint8)
    return out


def _blend_view_pair(base, base_rad, fill, fill_rad, level=True):
    """Merge `fill` into `base` in place, per pixel, by which bird sees the
    ground there at the better angle -- with a feather across the crossover so
    the handoff has no edge. Where only one bird reaches, that one is used
    whatever its angle: a smeared limb pixel still beats bare basemap.

    Returns True if anything changed. Falls back to the plain gap fill when
    either bird's geometry is unknown, and declines outright when the two
    rasters aren't the same grid -- the services size their own output (see
    fetch_slider_map's megapixel clamp), and half a map painted at the wrong
    scale is worse than one bird's honest coverage.

    `level=False` skips the exposure match, for two birds already drawn on
    one temperature scale (see _one_scale)."""
    if base.shape != fill.shape:
        return False
    import numpy as _np
    b_on = base[..., 3] > 0
    f_on = fill[..., 3] > 0
    if not f_on.any():
        return False
    both = b_on & f_on
    # Match exposure BEFORE deciding how the pixels are apportioned, so the
    # gap-fill fallback below gets a levelled fill too -- that path paints whole
    # regions of the map from the second bird, where a brightness mismatch shows
    # even more plainly than it does across a feathered crossover.
    if level:
        fill = _level_to(base, fill, both)
    if base_rad is None or fill_rad is None:
        return _fill_gap(base, fill)
    if base_rad.shape != base.shape[:2] or fill_rad.shape != base.shape[:2]:
        return _fill_gap(base, fill)
    # Weight ON THE FILL: 0.5 where the two see the ground equally well, 0 or 1
    # once one of them is a feather-width closer to its own nadir.
    w = _np.zeros(base.shape[:2], _np.float32)
    w[both] = _np.clip(
        0.5 + (base_rad[both] - fill_rad[both]) / (2.0 * _VIEW_FEATHER),
        0.0, 1.0)
    w[f_on & ~b_on] = 1.0               # nothing under it -- take the fill whole
    if not (w > 0).any():
        return False
    ww = w[..., None]
    b_rgb = base[..., :3].astype(_np.float32)
    f_rgb = fill[..., :3].astype(_np.float32)
    base[..., :3] = (b_rgb + (f_rgb - b_rgb) * ww).round().astype(_np.uint8)
    base[..., 3] = _np.where(b_on | f_on, 255, 0).astype(_np.uint8)
    return True


# --- parallax: the cloud where it IS, not where it looks from 75 W ----------
# A geostationary bird does not draw a cloud top over the ground beneath it. It
# draws it displaced AWAY from its own sub-point, by the top's height times the
# tangent of the view angle -- about 15 km for a 10 km top at the East/West
# crossover, where both birds are some 56 deg off nadir. East throws it west and
# West throws it east, so the same storm stands 30 km apart in the two pictures.
#
# That is what the crossfade was averaging, and what read as double vision
# (2026-09-19). Narrowing the feather confined it to a degree and a half; this
# removes it, by pulling each disk back onto the ground BEFORE the two are
# blended. With both birds agreeing about where the storm is there is nothing
# left to ghost -- and the answer is simply truer, since a top drawn 20 km off
# is 20 km off whether or not a second satellite is there to disagree about it.
#
# ONLY ON THE COMPOSITES. Every geostationary picture ever made has this in it,
# but correcting one costs the bird's IR window on top of the frame itself, and
# a single-bird view is the thing a user puts side by side with SLIDER's own
# site. The composites are where it shows, so they are where it is paid for.
#
# THE HEIGHT IS THE BIRD'S OWN IR WINDOW, read back with the same curve the
# Sandwich tint uses (_ir_bt_from_counts). Coarse on purpose: displacement is a
# smooth field -- it follows the cloud, not the pixel -- so a grid a few hundred
# wide resolves all of it and asks the pyramid for a tile or two instead of a
# block.
_PARALLAX_IR = "band_13"           # the window channel every composite bird has
_PARALLAX_GRID = 360               # widest height grid; the field is smooth
_PARALLAX_LAPSE = 6.5              # K/km through the troposphere
_PARALLAX_SFC_PCTL = 97.0          # warm end of a band = its clear ground
_PARALLAX_FLOOR_KM = 1.5           # under this a top is left where it was drawn
_PARALLAX_MIN_PX = 0.35            # ...and under this the whole pass is skipped
_EARTH_KM = 6371.0                 # sphere: the correction is tens of km, and
_GEO_ORBIT_KM = 42164.17           # the ellipsoid's 20 km is inside its own error


def _surface_bt(bt_k, ok, lat_deg):
    """The ground's own brightness temperature under this scene, per latitude
    band -- the warm end of what the window channel is seeing where it is not
    seeing cloud.

    READ OFF THE SCENE, not off a climatology. The height below is a
    temperature DIFFERENCE over a lapse rate, so the zero matters as much as
    the lapse does: a September afternoon over Colorado runs near 300 K and the
    annual mean for 40 N is 271, and twenty-nine kelvin of error is four and a
    half kilometers of height and three kilometers of displacement -- measured,
    it left half the parallax on the table. The scene knows its own season,
    hour and desert.

    A band with no clear ground in it has no warm end to find, so the
    climatological figure is the floor: an overcast band falls back to it
    rather than calling the cloud tops the surface."""
    import numpy as _np
    bt = _np.asarray(bt_k, _np.float32)
    gh = bt.shape[0]
    s2 = _np.sin(_np.radians(_np.asarray(lat_deg, _np.float32))) ** 2
    clim = _np.broadcast_to(288.0 - 40.0 * s2, (gh, 1)).reshape(gh)
    bands = int(_np.clip(gh // 16, 1, 12))
    edges = _np.linspace(0, gh, bands + 1).round().astype(int)
    warm = _np.empty(bands, _np.float32)
    for i in range(bands):
        cut = bt[edges[i]:edges[i + 1]][ok[edges[i]:edges[i + 1]]]
        warm[i] = (_np.percentile(cut, _PARALLAX_SFC_PCTL)
                   if cut.size >= 64 else _np.nan)
    mid = (edges[:-1] + edges[1:] - 1) * 0.5
    good = _np.isfinite(warm)
    rows = _np.arange(gh, dtype=_np.float32)
    if good.any():
        scene = _np.interp(rows, mid[good], warm[good])
    else:
        scene = _np.full(gh, -_np.inf, _np.float32)
    return _np.maximum(scene, clim).astype(_np.float32)[:, None]


def _cloud_top_km(bt_k, lat_deg, t_sfc):
    """Cloud-top height (km) from an IR window brightness temperature.

    A standard-atmosphere read, not a retrieval: the ground is where the scene
    says it is (_surface_bt), the tropopause falls away toward the pole, and
    between them the lapse is the textbook 6.5 K/km. It has to be good to a
    kilometer or two, which is a kilometer or two of displacement -- a pixel on
    a map drawn at 2 km. CO2 slicing would be better and is not worth a second
    channel and a radiative transfer for the difference.

    The floor is deliberate. Low cloud and bare ground are barely displaced at
    all, and shoving them about on the strength of a warm brightness
    temperature would drag coastlines and city lights around for nothing."""
    import numpy as _np
    s2 = _np.sin(_np.radians(_np.asarray(lat_deg, _np.float32))) ** 2
    trop = 16.5 - 8.0 * s2              # the lid the tops stop under
    km = (_np.asarray(t_sfc, _np.float32)
          - _np.asarray(bt_k, _np.float32)) / _PARALLAX_LAPSE
    km = _np.clip(km, 0.0, trop)
    return _np.where(km < _PARALLAX_FLOOR_KM, 0.0, km).astype(_np.float32)


def _parallax_apparent(sat_lon, lon, lat, km):
    """Where a bird over `sat_lon` DRAWS a point `km` above (lon, lat): the
    lon/lat its line of sight crosses the ground at, which is the place on the
    map its picture has to be read off to find that point.

    Vectorized over the grid, and exact at km = 0 -- the ray through a point
    already on the ground meets the ground there -- so a clear pixel is left
    strictly alone. Longitude comes back on the input's branch, because the
    wide index views are framed past -180."""
    import numpy as _np
    R, A = _EARTH_KM, _GEO_ORBIT_KM
    la, lo = _np.radians(lat), _np.radians(lon)
    cl = _np.cos(la)
    r = R + _np.asarray(km, _np.float64)
    sx, sy = A * _np.cos(_np.radians(sat_lon)), A * _np.sin(_np.radians(sat_lon))
    dx = cl * _np.cos(lo) * r - sx
    dy = cl * _np.sin(lo) * r - sy
    dz = _np.sin(la) * r
    a = dx * dx + dy * dy + dz * dz
    b = 2.0 * (sx * dx + sy * dy)
    c = A * A - R * R
    disc = b * b - 4.0 * a * c
    ok = disc > 0.0
    a_ok = _np.where(a > 0.0, a, 1.0)
    t = _np.where(ok, (-b - _np.sqrt(_np.where(ok, disc, 0.0))) / (2.0 * a_ok),
                  1.0)
    xx, xy, xz = sx + t * dx, sy + t * dy, t * dz
    lon_a = _np.degrees(_np.arctan2(xy, xx))
    lon_a = lon_a + 360.0 * _np.round((lon - lon_a) / 360.0)
    lat_a = _np.degrees(_np.arcsin(_np.clip(xz / R, -1.0, 1.0)))
    return _np.where(ok, lon_a, lon), _np.where(ok, lat_a, lat)


def _parallax_offsets(sat_lon, extent, km):
    """(dlon, dlat) per cell of the height grid `km` over `extent`: how far off
    a cell the bird's picture has to be read to find the cloud that is over it.

    Iterated, because the height field is indexed by where a top was DRAWN and
    the question is asked about where it IS. Starting at the cell itself lands
    somewhere on the same shield -- a displacement is tens of kilometers and a
    shield is hundreds -- and the refinements settle which part of it. A clear
    cell answers zero and stays exactly where it is, which is the property
    worth having: nothing drags bare ground around.

    Where it misses: a top whose whole footprint is narrower than its own
    displacement, because the cell under it reads as clear and never steps out
    to find it. That is a fair-weather cumulus, which at 3 km is three pixels
    of parallax and was never the thing that showed. Seeding the first guess
    from the tallest top NEARBY instead does catch them, and was measured no
    better where it matters (2026-09-19) while costing the guarantee above: on
    a clear sea-level scene it left a pixel of disagreement between the two
    disks where this leaves none, because it steps clear cells out toward
    storms they are not under."""
    import numpy as _np
    from scipy.ndimage import map_coordinates
    gh, gw = km.shape
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    lon = _np.linspace(lon0, lon1, gw)[None, :]
    lat = _np.linspace(lat1, lat0, gh)[:, None]     # row 0 = north, as the warp
    h = km.astype(_np.float32)
    for _ in range(2):
        lon_a, lat_a = _parallax_apparent(sat_lon, lon, lat, h)
        col = (lon_a - lon0) / (lon1 - lon0) * (gw - 1)
        row = (lat1 - lat_a) / (lat1 - lat0) * (gh - 1)
        h = map_coordinates(km, [row, col], order=1, mode="nearest")
    lon_a, lat_a = _parallax_apparent(sat_lon, lon, lat, h)
    return (lon_a - lon).astype(_np.float32), (lat_a - lat).astype(_np.float32)


def _parallax_heights(sat_id, extent, ts_str, cache_only=False, keep_going=None):
    """The bird's cloud-top height field over `extent`, on its own coarse grid,
    or None when this bird has no window channel here or none near enough in
    time to the frame being corrected.

    Paired on the clock the way the Sandwich pairs its two halves: a window
    scan from another hour would displace cloud that has since moved on, which
    is a worse answer than not correcting at all."""
    if sat_id in _EUMETVIEW_LAYERS or sat_id not in _SLIDER_GEO:
        return None                     # EUMETView serves pictures, not bands
    slot = _slot_of(ts_str)
    if slot is None:
        return None
    near = _slider_nearest_ts(sat_id, _PARALLAX_IR, slot, sector="full_disk",
                              cache_only=cache_only)
    if near is None or not _slots_pair(near, slot):
        return None
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    span_x, span_y = abs(lon1 - lon0), abs(lat1 - lat0)
    if not (span_x > 0 and span_y > 0):
        return None
    gw = int(_PARALLAX_GRID)
    gh = max(8, int(round(gw * span_y / span_x)))
    got = _slider_warp_counts(sat_id, extent, gw, gh, product=_PARALLAX_IR,
                              ts_override=near, sector="full_disk",
                              cache_only=cache_only, keep_going=keep_going)
    if got is None:
        return None
    import numpy as _np
    counts, ok, _ts = got
    lat = _np.linspace(lat1, lat0, gh)[:, None]
    bt = _ir_bt_from_counts(counts)
    km = _cloud_top_km(bt, lat, _surface_bt(bt, ok, lat))
    return _np.where(ok, km, 0.0).astype(_np.float32)


def _deparallax(rgba, sat_lon, extent, km):
    """Redraw `rgba` with every cloud over the ground it is actually above, in
    place. False when the scene has nothing high enough to be worth moving."""
    import numpy as _np
    from scipy.ndimage import map_coordinates
    h, w = rgba.shape[:2]
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    dlon, dlat = _parallax_offsets(sat_lon, extent, km)
    ppd_x = (w - 1) / (lon1 - lon0)
    ppd_y = (h - 1) / (lat1 - lat0)
    if (max(abs(float(dlon.max())), abs(float(dlon.min()))) * abs(ppd_x)
            < _PARALLAX_MIN_PX
            and max(abs(float(dlat.max())), abs(float(dlat.min())))
            * abs(ppd_y) < _PARALLAX_MIN_PX):
        return False                    # a clear scene: nothing to pull back
    gh, gw = km.shape
    rr = _np.broadcast_to(
        _np.linspace(0, gh - 1, h, dtype=_np.float32)[:, None], (h, w))
    cc = _np.broadcast_to(
        _np.linspace(0, gw - 1, w, dtype=_np.float32)[None, :], (h, w))
    up = lambda a: map_coordinates(a, [rr, cc], order=1, mode="nearest")
    col = _np.arange(w, dtype=_np.float32)[None, :] + up(dlon) * ppd_x
    row = _np.arange(h, dtype=_np.float32)[:, None] - up(dlat) * ppd_y
    # CUBIC for the color, NEAREST for the alpha. Every pixel of the picture
    # lands on a fractional offset here, and bilinear over the whole raster
    # costs about 8% of its high-frequency energy -- measured, and visible as a
    # softer cloud edge than the frame went in with. The spline holds it (and
    # does not ring on this material: no rim showed around a -60 C top), for
    # about 180 ms more per frame on a 1600 px map. Alpha is coverage, not
    # color: it is where the disk reaches, and it stays a hard yes or no.
    idx = [row, col]
    for ch in range(3):
        rgba[..., ch] = map_coordinates(rgba[..., ch].astype(_np.float32), idx,
                                        order=3, mode="nearest"
                                        ).round().clip(0, 255).astype(_np.uint8)
    rgba[..., 3] = map_coordinates(rgba[..., 3], idx, order=0, mode="nearest")
    return True


def _deparallax_set(pairs, extent, ts_str, cache_only=False, keep_going=None):
    """Pull EVERY raster in `pairs` -- [(sat_id, rgba), ...] -- back onto the
    ground, or none of them. Returns whether it ran.

    All or nothing on purpose. The point of this is that the disks agree about
    where a storm is, and one corrected disk blended against an uncorrected one
    disagrees by MORE than the untouched pair did."""
    try:
        heights = []
        for sat_id, rgba in pairs:
            if _cancelled(keep_going):
                return False
            km = _parallax_heights(sat_id, extent, ts_str,
                                   cache_only=cache_only, keep_going=keep_going)
            if km is None:
                return False            # one blind bird stands the whole pair down
            heights.append(km)
        for (sat_id, rgba), km in zip(pairs, heights):
            _deparallax(rgba, _SLIDER_GEO[sat_id]["lon"], extent, km)
        return True
    except Exception as e:                                       # noqa: BLE001
        print(f"[sector_map] parallax correction skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return False


def fetch_map_imagery_multi(ids, extent, out_w, out_h, product=None,
                            cache_only=False, keep_going=None, sector=None):
    """fetch_map_imagery for every bird that answers, merged into one map by
    view geometry (see _blend_view_pair). Same return shape, so a one-bird list
    behaves exactly as fetch_map_imagery does -- caption and timestamp stay the
    primary bird's, which is the one the product label names.

    The later disks are asked for the primary's scan minute, not their own
    newest: the birds run ten minutes out of step, and the blend band is over
    ground BOTH of them see well, which is exactly where two frames ten minutes
    apart would draw the same storm twice.

    `keep_going` as fetch_map_imagery_loop takes it: a superseded fetch comes
    back None rather than as one bird of two.

    `sector` pins every SLIDER bird to one sector -- the still in front of a
    loop passes loop_plan's birds and sector, so it is drawn the way the
    loop's frames are."""
    out = None
    primary = None                       # the bird `out` was drawn from
    best = None                          # best view angle so far, per pixel
    probe = None                         # the same, coarse, to decide on fetches
    fills = []                           # (sat_id, rgba, rad), in blend order
    for sat_id in ids:
        if _cancelled(keep_going):
            return None
        coarse = _view_radius(sat_id, extent, *_VIEW_PROBE)
        if out is not None and not _view_helps(probe, coarse):
            continue                     # nothing to add here -- don't fetch it
        got = fetch_map_imagery(sat_id, extent, out_w, out_h, product,
                                near_ts=_slot_of(out[1]) if out else None,
                                cache_only=cache_only, keep_going=keep_going,
                                sector=sector)
        if got is None:
            continue
        # Sized off the raster that ARRIVED, not the one asked for: the fetch
        # clamps its own output past ~2.4 Mpx, and the two have to be the same
        # grid to blend.
        h, w = got[0].shape[:2]
        rad = _view_radius(sat_id, extent, w, h)
        if out is None:
            out, best, probe = (got[0].copy(), got[1], got[2], got[3]), rad, coarse
            primary = sat_id
        else:
            fills.append((sat_id, got[0], rad))
            probe = _merge_rad(probe, coarse)
    # Every disk is pulled back onto the ground BEFORE any of them is blended:
    # the crossfade is over ground both birds see, which is exactly where two
    # uncorrected pictures disagree about where a storm is (see _deparallax_set).
    if out is not None and fills:
        _deparallax_set([(primary, out[0])] + [(s, r) for s, r, _ in fills],
                        extent, out[1], cache_only=cache_only,
                        keep_going=keep_going)
        for sat_id, rgba, rad in fills:
            _blend_view_pair(out[0], best, rgba, rad,
                             level=not _one_scale((primary, sat_id), product))
            best = _merge_rad(best, rad)
    return None if _cancelled(keep_going) else out


def fetch_map_imagery_loop_multi(ids, extent, out_w, out_h, product=None,
                                 num_frames=6, cache_only=False,
                                 progress=None, reuse=(), keep_going=None,
                                 hold=None, reuse_blended=False, sector=None):
    """fetch_map_imagery_loop with the same geometry blend, frame by frame.

    `hold` as fetch_map_imagery_loop takes it, applied after the blend -- and
    not at all when a Meteosat bird is blended in after the loop (below),
    which needs every raster still in hand.

    `progress(done, total)` reports the PRIMARY bird's frames only. The
    blend birds behind it are a minority of the wait and counting them
    would make the number run backwards when a second bird joins.

    `keep_going` reaches every bird's frames and tile blocks, and a loop it
    stops comes back [] (see fetch_map_imagery_loop).

    `reuse` only applies to a single bird: a held composite frame may have
    been blended out of the cache alone, with its mate missing. Unless
    `reuse_blended` says otherwise -- frames the caller took off its own
    finished loop were blended by a live pass and are the frames this
    function would draw, which is what makes a composite's five-minute
    refresh cost one scan instead of the whole loop (see _bank_loop).

    A SLIDER fill bird is blended INTO EACH FRAME AS IT LANDS. It used to be
    fetched as a loop of its own after the primary's had finished, and that
    was two faults at once. Every partial drape until then was the primary
    alone -- North America on GOES-East, limb smear from the Yukon down --
    and on a 48-frame Sandwich that lasted over two minutes (GOES-19's CONUS
    loop 18 s, GOES-18's full-disk loop 127 s behind it, measured
    2026-09-17). And the fill loop counted its OWN slots back from its own
    newest: 48 ten-minute full-disk scans reach back eight hours against the
    primary's four, so half of what it downloaded was paired with nothing.
    Asked per frame with `near_ts`, the fill bird fetches exactly the scans
    the loop plays.

    EUMETView takes no time hint (see fetch_map_imagery), so a Meteosat fill
    bird still comes as its own loop and is paired on the clock afterwards.

    Every SLIDER bird draws from ONE sector, `sector` or loop_plan's pick
    (which may also leave a sliver bird out): a second disk on another
    sector's clock than the first holds its share of the map every other
    frame. A caller passing `sector` passes loop_plan's birds with it."""
    if sector is None:
        ids, sector = loop_plan(ids, extent, product, cache_only=cache_only)
    probe = _view_radius(ids[0], extent, *_VIEW_PROBE)
    per_frame, after = [], []
    for sat_id in ids[1:]:
        coarse = _view_radius(sat_id, extent, *_VIEW_PROBE)
        if not _view_helps(probe, coarse):
            continue                     # nothing to add here -- don't fetch it
        (after if sat_id in _EUMETVIEW_LAYERS else per_frame).append(sat_id)
        probe = _merge_rad(probe, coarse)

    # View geometry per raster shape: pure numpy on a fixed grid, the same for
    # every frame, so it is built once and shared by the loop's worker threads.
    geo, geo_lock = {}, threading.Lock()

    def _rad(sat_id, shape):
        key = (sat_id, shape)
        with geo_lock:
            if key not in geo:
                geo[key] = _view_radius(sat_id, extent, shape[1], shape[0])
            return geo[key]

    def _finish(fr):
        shape = fr[0].shape[:2]
        mates = []
        for sat_id in per_frame:
            if _cancelled(keep_going):
                return
            mate = fetch_map_imagery(sat_id, extent, out_w, out_h, product,
                                     near_ts=_slot_of(fr[1]),
                                     cache_only=cache_only,
                                     keep_going=keep_going, sector=sector)
            if mate is not None:
                mates.append((sat_id, mate[0]))
        if not mates:
            return
        # Both disks onto the ground first, then blended -- a corrected frame
        # blended against an uncorrected one would disagree by more than the
        # untouched pair did (see _deparallax_set).
        _deparallax_set([(ids[0], fr[0])] + mates, extent, fr[1],
                        cache_only=cache_only, keep_going=keep_going)
        best = _rad(ids[0], shape)
        for sat_id, rgba in mates:
            rad = _rad(sat_id, shape)
            _blend_view_pair(fr[0], best, rgba, rad,
                             level=not _one_scale((ids[0], sat_id), product))
            best = _merge_rad(best, rad)

    base = fetch_map_imagery_loop(ids[0], extent, out_w, out_h, product,
                                  num_frames=num_frames, cache_only=cache_only,
                                  progress=progress, sector=sector,
                                  reuse=(reuse if (len(ids) == 1
                                                   or reuse_blended) else ()),
                                  finish=_finish if per_frame else None,
                                  keep_going=keep_going,
                                  hold=None if after else hold)
    if not base or not after:
        return base
    # THE FRAMES THAT STILL CARRY A RASTER. A held frame (`reuse`) has none:
    # it was blended when it was drawn and is handed back as it stands, so
    # there is nothing here to blend into and no shape to read off it.
    raw = [fr for fr in base if hasattr(fr[0], "shape")]
    if not raw:
        return base
    h, w = raw[-1][0].shape[:2]          # the grid the frames actually landed on
    best = _view_radius(ids[0], extent, w, h)
    for sat_id in per_frame:
        best = _merge_rad(best, _rad(sat_id, (h, w)))
    for sat_id in after:
        other = fetch_map_imagery_loop(sat_id, extent, out_w, out_h, product,
                                       num_frames=num_frames,
                                       cache_only=cache_only,
                                       keep_going=keep_going)
        if _cancelled(keep_going):
            return []
        if not other:
            continue
        oh, ow = other[-1][0].shape[:2]
        rad = _view_radius(sat_id, extent, ow, oh)
        # Paired ON THE CLOCK, frame by frame. The two birds publish on their
        # own slot times and a sector can hand back a short loop, so counting
        # back from the newest of each pairs two frames that may be a scan cycle
        # apart -- which now shows, because the blend band is ground both birds
        # see well rather than only what the primary was blind to.
        for fr in raw:
            mate = _nearest_frame(other, fr[1])
            if mate is not None:
                _blend_view_pair(fr[0], best, mate[0], rad,
                                 level=not _one_scale((ids[0], sat_id), product))
        best = _merge_rad(best, rad)
    return base


def fetch_map_values(ids, extent, out_w, out_h, product, ts_str,
                     keep_going=None):
    """The numbers behind a frame already on screen: ((h, w) uint8 counts,
    (h, w) bool measured) on the frame's own grid, or None when its colors
    are not a scale of one number (see _value_product) or the tiles are not
    on disk. Cache only -- the frame was drawn from these very tiles, so
    this never reaches the network.

    `ts_str` is the frame's stamp; every bird is pinned to it the way the
    loop pins them (fetch_map_imagery_loop_multi), and a composite is built
    the way the loop builds it: the SLIDER mates are pulled back onto the
    ground and blended on the same view geometry, with no exposure match
    (counts are already one scale). A bird whose share of the picture has no
    numbers behind it -- a Meteosat off EUMETView, a mate that fell back to
    GeoColor -- reads NOTHING over the ground it painted, rather than the
    lead bird's number for somebody else's pixel."""
    slot = _slot_of(ts_str)
    if not ids or slot is None:
        return None
    # The birds and the sector the loop drew the frame from (see loop_plan):
    # a frame off the full disk has no CONUS slot at its minute to read.
    ids, sector = loop_plan(ids, extent, product, cache_only=True)
    lead = ids[0]
    if lead in _EUMETVIEW_LAYERS or lead not in _SLIDER_GEO:
        return None
    pid, _label, missing = _slider_product_for(lead, product)
    if missing:
        return None                     # GeoColor is up in the product's place
    got = fetch_slider_map(lead, extent, out_w, out_h, product=pid,
                           near_ts=slot, sector=sector, cache_only=True,
                           keep_going=keep_going, values=True)
    if got is None or _cancelled(keep_going):
        return None
    base, base_ts = got
    h, w = base.shape[:2]
    probe = _view_radius(lead, extent, *_VIEW_PROBE)
    per_frame, pictures = [], []
    for sat_id in ids[1:]:
        coarse = _view_radius(sat_id, extent, *_VIEW_PROBE)
        if not _view_helps(probe, coarse):
            continue
        (pictures if sat_id in _EUMETVIEW_LAYERS else per_frame).append(sat_id)
        probe = _merge_rad(probe, coarse)
    mates = []
    for sat_id in per_frame:
        if _cancelled(keep_going):
            return None
        mpid, _l, mmiss = _slider_product_for(sat_id, product)
        mate = None if mmiss else fetch_slider_map(
            sat_id, extent, out_w, out_h, product=mpid,
            near_ts=_slot_of(base_ts), sector=sector, cache_only=True,
            keep_going=keep_going, values=True)
        if mate is not None and mate[0].shape[:2] == (h, w):
            mates.append((sat_id, mate[0]))
        else:
            pictures.insert(0, sat_id)
    if mates:
        _deparallax_set([(lead, base)] + mates, extent, base_ts,
                        cache_only=True, keep_going=keep_going)
    best = _view_radius(lead, extent, w, h)
    for sat_id, rgba in mates:
        rad = _view_radius(sat_id, extent, w, h)
        _blend_view_pair(base, best, rgba, rad, level=False)
        best = _merge_rad(best, rad)
    for sat_id in pictures:
        rad = _view_radius(sat_id, extent, w, h)
        _unmeasure_share(base, best, rad)
        best = _merge_rad(best, rad)
    if _cancelled(keep_going):
        return None
    return base[..., 0].copy(), base[..., 3] > 0


def _unmeasure_share(base, base_rad, rad):
    """Clear the count RGBA `base` wherever _blend_view_pair would have let a
    picture-only bird with view geometry `rad` into the color at all. With no
    geometry the blend only fills gaps, which the counts have none of."""
    if base_rad is None or rad is None or rad.shape != base.shape[:2]:
        return
    import numpy as _np
    on = (base[..., 3] > 0) & (rad <= 1.0)
    w = _np.clip(0.5 + (base_rad - rad) / (2.0 * _VIEW_FEATHER), 0.0, 1.0)
    base[on & (w > 0.0), 3] = 0


# ---------------------------------------------------------------------------
# EUMETView (EUMETSAT's own WMS) -- the Meteosat birds' map imagery.
#
# NOT SLIDER: CIRA's meteosat-0deg / meteosat-9 / meteosat-12 feeds all stalled
# on 2026-07-06 and still serve that day's frames, so the panel would have
# draped month-old cloud on the Europe/Africa and Indian Ocean maps. And NOT
# sat.py's fetch_seviri either -- that is the products' path (EUMETSAT Data
# Store + Data Tailor: credentials, a multi-minute chain and a metered download
# ledger), which must never run just because a tab was opened.
#
# EUMETView is the same provider, free and uncredentialed, and it serves
# EPSG:4326 straight out of the WMS -- so unlike the geostationary tiles these
# need no warp at all, the server reprojects onto the map's own grid.
#
# 0 deg gets MTG-I GeoColour, which is day/night by design and matches how the
# GOES and Himawari maps read. IODC has no GeoColour (it is still MSG/SEVIRI),
# so it gets Natural Colour Enhanced -- white cloud tops, where plain
# rgb_natural paints ice cyan -- and falls back to the IR window at night, when
# any visible-light RGB is simply black. rgb_eview is deliberately NOT used:
# it is the HRV product, and its narrow scan swath leaves a hard blue edge
# down the middle of the Indian Ocean map.
_EUMETVIEW = "https://view.eumetsat.int/geoserver/wms"
_EUMETVIEW_LAYERS = {
    # sat id -> (day layer, night layer, day label, night label, slot minutes)
    "meteosat-0deg": ("mtg_fd:rgb_geocolour", "", "MTG-I GeoColour", "", 10),
    "meteosat-9":    ("msg_iodc:rgb_naturalenhncd", "msg_iodc:ir108",
                      "MSG Natural Colour", "MSG IR 10.8µm", 15),
}
_EUMETVIEW_SLOTS = 8      # how far back to walk for a populated frame

# WHAT A LIVE PANE IS WILLING TO WAIT FOR.
#
# This WMS is the slowest upstream in the suite and the only one that fails
# by HANGING rather than refusing: a bad slot reads for the full 60 s, and
# _eumetview_walk may ask for eight of them. A product render can afford
# that -- it is building a file nobody is watching -- but the satellite
# globe put it in front of a reader: a cold pass measured 94 s, 60 of them
# spent on one IODC read that timed out and was thrown away (Evan,
# 2026-09-22: "this is taking a long time to load").
#
# So an interactive caller declares a BUDGET (eumetview_budget) and this
# half of the module works to a deadline: no request is issued that cannot
# finish inside it, and the slot walk stops when it is spent. A bird that
# does not answer in time is simply absent from the picture -- which is
# what the map already does with any bird it cannot reach, and a world
# sheet missing its Indian Ocean half NOW beats a whole one two minutes
# from now (it comes back on the next pass, from cache, in seconds).
#
# The budget also arms a COOLDOWN: a host that just timed out is not asked
# again by a budgeted caller for ten minutes, so the next pass spends its
# seconds on birds that are answering. Unbudgeted callers -- every product
# render in the suite -- are untouched by all of this and still wait the
# full 60 s, eight slots deep, because a chart that quietly drops Meteosat
# is a worse outcome than a slow chart.
_EUMETVIEW_COOLDOWN_S = 600
_eumetview_down_until = 0.0         # monotonic; set when a read times out
_EUMETVIEW_TL = threading.local()   # per-thread deadline: the globe's birds
                                    # are fetched on threads of their own


_eumetview_deadline_all = None      # a whole process working to one clock


def eumetview_budget_process(seconds):
    """Every EUMETView read in THIS PROCESS works to one deadline from now.

    The thread-local budget cannot reach the globe builder's bird threads
    (they are started deep inside the sheet fetch, and a thread does not
    inherit its parent's locals), and the builder is a one-shot subprocess
    whose entire job is one live pane's picture -- so it sets the clock
    once, for everything it will do."""
    global _eumetview_deadline_all
    _eumetview_deadline_all = time.monotonic() + float(seconds)


def _eumetview_deadline():
    """Seconds left in the budget in force here, or None when there is
    none. The tighter of this thread's and the process's."""
    dl = getattr(_EUMETVIEW_TL, "deadline", None)
    if _eumetview_deadline_all is not None:
        dl = (_eumetview_deadline_all if dl is None
              else min(dl, _eumetview_deadline_all))
    return None if dl is None else dl - time.monotonic()


@contextlib.contextmanager
def eumetview_budget(seconds):
    """Wait no more than `seconds` on EUMETView inside this block, on this
    thread. Nested budgets keep the tighter deadline."""
    prev = getattr(_EUMETVIEW_TL, "deadline", None)
    want = time.monotonic() + float(seconds)
    _EUMETVIEW_TL.deadline = want if prev is None else min(prev, want)
    try:
        yield
    finally:
        _EUMETVIEW_TL.deadline = prev

# Satellite card product code -> EUMETView layer, per bird. The Meteosat
# equivalent of _SLIDER_BY_CODE: the same card codes, resolved against what
# this WMS actually publishes, which is a different (smaller) menu per bird.
#
# The 0-degree bird is MTG-I now — full-resolution FCI visible and IR plus a
# few RGBs, and NO water-vapor layer at all; IODC is still MSG/SEVIRI, which
# carries WV and the whole EUMETSAT RGB set but no 1.6 µm or ozone band. A code
# that isn't here falls back to the bird's default day/night view and the
# caption says so, rather than the map quietly lying about which channel it is.
#
# Single-channel picks are served straight, with NO night fill: a visible
# channel at night IS black, and that is exactly what Generate would render.
# The fill only belongs on the default view, which is meant to read as a map.
# The IR window, ENHANCED. GeoServer publishes three styles against
# mtg_fd:ir105_hrfi and defaults to none of them, so the layer came back plain
# greyscale -- which on a composite bird put a black-and-white half next to
# SLIDER's rainbow-enhanced band_13 half and looked, in a word, goofy. style_02
# is the one that matches: grey background, cyan/blue rim, green-yellow-orange-
# red cores, the same ramp CIRA renders band_13 with (measured 2026-08-11:
# coloured pixels 5.19% against band_13's 5.54%). style_01 is a different
# purple/magenta palette and grayscale is the plain default under another name.
_MTG_IR_ENHANCED = ("mtg_fd:ir105_hrfi", "mtg_fd:mtg_fd_ir105_hrfi_style_02")

_EUMETVIEW_BY_CODE = {
    "meteosat-0deg": {
        "2":   ("mtg_fd:vis06_hrfi", "MTG Visible (0.64 µm)"),
        "14":  (_MTG_IR_ENHANCED, "MTG IR Window (10.5 µm)"),
        # SLIDER serves the same enhanced band_13 tiles for 114 as for 14 (it
        # has no BD product either), so this half stays enhanced too and the
        # two match under both codes.
        "114": (_MTG_IR_ENHANCED, "MTG IR Window (10.5 µm — no BD enhancement)"),
        "201": ("mtg_fd:rgb_cloudphase", "MTG Day Cloud Phase RGB"),
        "206": ("mtg_fd:rgb_dust", "MTG Dust RGB"),
    },
    "meteosat-9": {
        "2":   ("msg_iodc:vis006", "MSG Visible (0.6 µm)"),
        "9":   ("msg_iodc:wv062", "MSG WV (6.2 µm)"),
        "14":  ("msg_iodc:ir108", "MSG IR Window (10.8 µm)"),
        "114": ("msg_iodc:ir108", "MSG IR Window (10.8 µm — no BD enhancement)"),
        "202": ("msg_iodc:rgb_microphysics", "MSG Nighttime Microphysics RGB"),
        "203": ("msg_iodc:rgb_naturalenhncd", "MSG Natural Colour RGB"),
        "205": ("msg_iodc:rgb_airmass", "MSG Airmass RGB"),
        "206": ("msg_iodc:rgb_dust", "MSG Dust RGB"),
        "207": ("msg_iodc:rgb_convection", "MSG Day Convection RGB"),
    },
}
# What the card calls the codes EUMETView can't serve, for the caption.
_PRODUCT_CARD_LABELS = {
    "2": "Visible", "4": "Cirrus", "5": "Snow/Ice", "6": "Cloud Particle Size",
    "8": "Upper-Level WV", "9": "Water Vapor", "10": "Lower-Level WV",
    "12": "Ozone", "13": "IR Window", "14": "IR Window",
    "114": "Dvorak BD-Enhanced IR", "201": "Day Cloud Phase RGB",
    "202": "Nighttime Microphysics RGB", "203": "Natural Color RGB",
    "204": "Sandwich (Vis + IR)", "205": "Airmass RGB", "206": "Dust RGB",
    "207": "Day Convection RGB",
}


# WHAT EUMETVIEW HAS ACTUALLY INGESTED, per layer.
#
# GeoServer runs these layers with nearestValue on: a TIME it has no scan for
# is answered with the nearest scan it does have, silently -- no Warning
# header, same content type. Measured 2026-09-29 at 13:11Z: MTG GeoColour at
# 12:40 came back byte-identical to 12:30, IODC IR at 12:15 identical to
# 12:00; one step further on, the server errors. So the first unlanded slot
# a walk asks for answers with the PREVIOUS scan under the new time, and the
# disk cache below kept it under that time for three hours -- which the loop
# then read back as that bucket's sky, the one Meteosat share standing still
# while the rest of the globe moved.
#
# The layer's own capabilities (the per-layer endpoint, ~7 KB, well under a
# second) name the newest ingested time as the end of its time dimension.
_EUMETVIEW_NEWEST_TTL_S = 120.0     # a new scan lands every 10-15 minutes
_EUMETVIEW_NEWEST_FAIL_S = 60.0     # a failed lookup is not retried sooner
_eumetview_newest_memo = {}         # layer -> (monotonic, datetime or None)
_eumetview_newest_lock = threading.Lock()


def _eumetview_newest(layer, cache_only=False):
    """The newest time `layer` ("workspace:name", or a (layer, style) pair)
    has ingested, as naive UTC, or None when it cannot be said -- a failed
    lookup, a budget too spent to ask, a cache-only pass with nothing
    remembered. None means "unknown", and every caller treats it as the old
    behavior rather than as "nothing published"."""
    import datetime as _dt
    name = layer[0] if isinstance(layer, tuple) else layer
    if not name or ":" not in str(name):
        return None
    now = time.monotonic()
    with _eumetview_newest_lock:
        hit = _eumetview_newest_memo.get(name)
    if hit is not None:
        ttl = (_EUMETVIEW_NEWEST_TTL_S if hit[1] is not None
               else _EUMETVIEW_NEWEST_FAIL_S)
        if now - hit[0] < ttl or cache_only:
            return hit[1]
    if cache_only:
        return None
    left = _eumetview_deadline()
    if left is not None and (left < 3
                             or time.monotonic() < _eumetview_down_until):
        return hit[1] if hit is not None else None
    ws, lay = str(name).split(":", 1)
    newest = None
    try:
        r = _slider_http().get(
            "https://view.eumetsat.int/geoserver/%s/%s/ows" % (ws, lay),
            timeout=min(10.0, left) if left is not None else 10.0,
            params={"service": "WMS", "version": "1.3.0",
                    "request": "GetCapabilities"})
        m = re.search(r'<Dimension[^>]*name="time"[^>]*>([^<]*)</Dimension>',
                      r.text or "")
        # "start/end/period", or a list of instants or intervals: the newest
        # is the latest end among them
        for item in (m.group(1).split(",") if m else ()):
            parts = item.strip().split("/")
            s = parts[1] if len(parts) == 3 else parts[0]
            try:
                t = _dt.datetime.strptime(s.strip()[:19], "%Y-%m-%dT%H:%M:%S")
            except ValueError:
                continue
            newest = t if newest is None or t > newest else newest
    except Exception:                                        # noqa: BLE001
        newest = None
    with _eumetview_newest_lock:
        _eumetview_newest_memo[name] = (time.monotonic(), newest)
    return newest


# Bumped when what a kept raster MEANS changes, so the old files stop
# answering. 2: rasters kept before 2026-09-29 include nearest-matched ones
# stored under a later time than they show (see _eumetview_newest).
_EUMETVIEW_KEY_EPOCH = 2


def _eumetview_getmap(layer, extent, out_w, out_h, when, timeout=60,
                      cache_only=False):
    """One WMS GetMap, as an (H, W, 4) uint8 array (None if the server answered
    with anything but an image).

    `layer` is a layer name, or a (layer, style) pair to ask for one of the
    named styles GeoServer publishes against it -- which is how the Meteosat IR
    window gets an enhancement instead of the plain grey default.

    TIME is always explicit and never omitted: without it GeoServer serves the
    layer's default slot, which for these Meteosat layers comes back an empty
    raster even while frames from minutes ago render fine."""
    import numpy as _np
    from PIL import Image as _PILImage
    layer, style = layer if isinstance(layer, tuple) else (layer, "")
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    params = {
        "service": "WMS", "request": "GetMap", "version": "1.3.0",
        "layers": layer, "styles": style, "format": "image/png",
        "transparent": "true", "crs": "EPSG:4326",
        "time": when.strftime("%Y-%m-%dT%H:%M:00.000Z"),
        # WMS 1.3.0 + EPSG:4326 is lat/lon axis order, NOT lon/lat
        "bbox": f"{lat0},{lon0},{lat1},{lon1}",
        "width": int(out_w), "height": int(out_h)}
    # KEPT ON DISK like the SLIDER tiles, and for the same reason plus a
    # sharper one: an explicit TIME makes this request immutable, and this
    # is the slowest upstream in the suite (measured 8 s on a good run and
    # well past two minutes on a bad one -- see the boot-window note in
    # frostbyte_gui.prewarm_imagery). The globe asks for the same Meteosat
    # ground once per output tile and once per subprocess, so without a
    # cache it pays that over and over.
    key = "eumetview/" + hashlib.md5(
        repr((_EUMETVIEW_KEY_EPOCH, sorted(params.items()))).encode()
    ).hexdigest() + ".png"
    # WHAT THE SERVER HAS, before anything is asked of it or kept. A time
    # past its newest scan is never asked: the answer would be the newest
    # scan wearing this time (see _eumetview_newest). The newest scan itself
    # may still be ingesting -- granule-shaped holes -- so it is kept under
    # a PROVISIONAL name, and once a later scan exists the first ask for it
    # fetches it again and keeps it for good.
    try:
        newest = _eumetview_newest(layer, cache_only=cache_only)
    except Exception:                                        # noqa: BLE001
        newest = None
    at = when.replace(tzinfo=None, second=0, microsecond=0)
    if newest is not None and at > newest:
        return None
    if newest is not None and at >= newest:
        key = key[:-len(".png")] + ".fresh.png"
    blob = _slider_disk_read_key(key)
    if blob is None:
        if cache_only:
            return None                  # the instant pass never waits on a WMS
        global _eumetview_down_until
        left = _eumetview_deadline()
        if left is not None:
            # A BUDGETED CALLER NEVER STARTS A READ IT CANNOT FINISH. Under
            # 3 s there is no point asking -- this server has never
            # answered that fast cold -- so the bird is left out and the
            # picture ships without it.
            if time.monotonic() < _eumetview_down_until or left < 3:
                return None
            timeout = min(timeout, left)
        try:
            r = _slider_http().get(_EUMETVIEW, timeout=timeout, params=params)
        except Exception:                                    # noqa: BLE001
            # A hang is this server's usual failure. Remember it, so the
            # rest of THIS pass and the next few minutes of passes spend
            # their seconds on birds that are answering.
            if left is not None:
                _eumetview_down_until = time.monotonic() + _EUMETVIEW_COOLDOWN_S
            raise
        if not r.headers.get("Content-Type", "").startswith("image"):
            return None                  # GeoServer answers errors in XML
        blob = r.content
        _slider_disk_write_key(key, blob)
    try:
        return _np.asarray(_PILImage.open(BytesIO(blob)).convert("RGBA"))
    except Exception:
        return None


# How much of a given box a healthy frame actually paints, learned per
# (satellite, box) from what this session has seen. Deliberately NOT computed
# from the limb geometry: EUMETView clips its MSG products well inside the true
# limb, so a geometric yardstick calls every frame incomplete and the walk goes
# hunting backwards through the archive for one that measures up.
_eumetview_cov = {}


# What "daylit" means to the night-fill gate in _eumetview_frame: cos(solar
# zenith) above 0.17 is the sun better than nine degrees up -- clear of civil
# twilight, clear of the terminator's own smear, ground the visible-light layer
# genuinely has something to show. Coarse on purpose. The question it settles is
# never "is this pixel lit" but "is this box the night side", and solar geometry
# over half a planet is smooth enough that 24x24 samples put the terminator
# inside one cell -- a fifth of the tolerance either test below carries anyway.
_EUMETVIEW_LIT_COS = 0.17
_EUMETVIEW_LIT_GRID = 24


def _eumetview_daylight(extent, when):
    """Where the sun is up over `extent` at `when` (naive UTC), as a
    _EUMETVIEW_LIT_GRID square of booleans, or None if the almanac can't be
    reached.

    Row 0 is the NORTH edge, column 0 the WEST one, because this grid exists to
    be laid over a GetMap raster and that is the corner GeoServer starts its
    image at. Sampled at cell centres, so the grid describes the box it covers
    rather than its corners.

    sat.py owns the solar geometry for the whole suite (sat._solar_zenith_cos,
    the same NOAA approximation the terminator on the globe and the day/night
    strip are drawn from), and it is imported lazily here the way every other
    sat call in this module is: the picker has to come up on a machine where a
    heavyweight import is still warming, and a map is worth drawing even when
    the almanac isn't there. No almanac means None, and the caller falls back to
    the behaviour it had before this gate existed."""
    try:
        import numpy as _np
        import sat as _sat
        lon0, lon1, lat0, lat1 = (float(v) for v in extent)
        n = _EUMETVIEW_LIT_GRID
        step = (_np.arange(n) + 0.5) / n
        lon = lon0 + (lon1 - lon0) * step
        lat = lat1 - (lat1 - lat0) * step
        return (_sat._solar_zenith_cos(lat[:, None], lon[None, :], when)
                > _EUMETVIEW_LIT_COS)
    except Exception:
        return None


def _eumetview_lit_like(lit, shape):
    """`lit` blown up to a raster's own (h, w), nearest neighbour.

    Nearest rather than interpolated because the answer is a boolean and the
    only cell that could sensibly be smoothed is the one the terminator runs
    through -- one cell in twenty-four, against a threshold of a quarter."""
    import numpy as _np
    h, w = int(shape[0]), int(shape[1])
    n = lit.shape[0]
    iy = _np.minimum(_np.arange(h) * n // max(h, 1), n - 1)
    ix = _np.minimum(_np.arange(w) * n // max(w, 1), n - 1)
    return lit[iy[:, None], ix[None, :]]


def _eumetview_frame(cfg, extent, out_w, out_h, when, cache_only=False):
    """One slot as a single day/night image: the visible-light layer with the IR
    window filled in wherever it has nothing to show. Returns (rgba, label), or
    None for a slot the visible layer failed on over daylit ground.

    This is what MTG's GeoColour does internally and what MSG/IODC has no
    equivalent of — without it the IODC map goes transparent along the
    terminator and black behind it, which on a picker reads as broken rather
    than as nighttime."""
    day, night, day_lbl, night_lbl, _step = cfg
    arr = _eumetview_getmap(day, extent, out_w, out_h, when,
                            cache_only=cache_only)
    if not night:
        return (arr, day_lbl) if arr is not None else None
    dark = None
    if arr is not None:
        dark = (arr[..., 3] == 0) | (arr[..., :3].max(axis=2) < 14)
        if dark.mean() <= 0.02:
            return arr, day_lbl                  # all daylight, no IR needed
    # THE NIGHT FILL IS FOR NIGHT. Both of the branches below used to hand back
    # an IR picture for ground the sun was standing over, and that is how a
    # black rectangle ends up on Arabia at two in the afternoon: GeoServer
    # answered the IODC natural-colour GetMap with an error page for the 12:45,
    # 13:30 and 14:15 slots (2026-09-09), this returned the 10.8 um window
    # outright, the walk accepted it -- coverage is judged on the composite,
    # which the fill has by then made complete -- the tile writer dropped the
    # night half of the label, and the globe served that invented night sky as
    # the newest thing at its place for six hours, beside tiles that were lit.
    # The same slot rebuilt twelve minutes later measured 94 mean luma over
    # Arabia against the dark one's 14.
    #
    # So ask the almanac before filling. Where the sun is up, a visible layer
    # that is missing or holed is a TORN SLOT rather than nightfall, and the
    # honest answer is no frame at all: _eumetview_walk steps back a slot (eight
    # of them, two hours of Meteosat) and fb_globe_overlays._eumet_frame_at back
    # three, and both already `continue` past a None. If every slot in reach is
    # torn the bird drops out of that pass entirely, which is the trade worth
    # making -- the neighbouring disk's stale-but-lit limb beats a sky this
    # function made up.
    #
    # Both tests below hang off the same precondition -- a tenth of the box in
    # daylight -- and that floor is doing work in the second one as well as the
    # first. Under a sliver of daylight the fraction it measures is divided by
    # almost nothing, and a sliver is exactly where the visible layer is
    # weakest: ten degrees of sun over ocean can land under the threshold that
    # calls a pixel dark all by itself. Refusing there would walk the bird
    # backwards into imagery two hours old to escape a wedge of terminator.
    lit = _eumetview_daylight(extent, when)
    daylit = lit is not None and float(lit.mean()) > 0.10
    if daylit and arr is None:
        # Nothing came back for the visible layer at all -- the reported case,
        # GeoServer answering the RGB in XML. After dark that is ordinary and
        # the fill is the whole point; over daylight it is a failed request,
        # and the fill is not even asked for.
        return None
    ir = _eumetview_getmap(night, extent, out_w, out_h, when,
                           cache_only=cache_only)
    if ir is None:
        # No fill either, so nothing can be invented: whatever the visible
        # layer gave, holes and all, goes back as itself for the walk's
        # coverage test to judge.
        return (arr, day_lbl) if arr is not None else None
    if arr is None:
        return ir, night_lbl
    if daylit:
        # And the same rule again for a frame that came back holed rather than
        # missing -- granule-shaped gaps, which is what a slot still being
        # ingested looks like, and which the fill turns into rectangles of
        # night at noon.
        #
        # Counted over the pixels the fill would ACTUALLY paint, which is where
        # this departs from a plain (dark & lit) fraction: `dark` is true of
        # empty space too, and these windows are a disk's bounding box, so a
        # perfectly healthy frame is a fifth transparent before anything goes
        # wrong (a circle fills pi/4 of its own box; cached IODC windows here
        # measure 0.19 to 0.25 empty). Space gets no IR, cannot read as an
        # invented night, and must not count against the frame -- but a hole in
        # the middle of the disk gets filled, so it does.
        fill = dark & (ir[..., 3] > 0)
        lit_px = _eumetview_lit_like(lit, dark.shape)
        dark_lit = (float((fill & lit_px).sum())
                    / max(float(lit_px.sum()), 1.0))
        if dark_lit > 0.25:
            return None
    out = arr.copy()
    out[dark] = ir[dark]
    return out, (night_lbl if dark.mean() > 0.98
                 else f"{day_lbl} + {night_lbl}")


def _eumetview_walk(cfg, extent, out_w, out_h, sat_id=None, cache_only=False):
    """Newest COMPLETE frame: floor the clock to the layer's scan cadence and
    walk back a slot at a time. Returns (rgba, datetime, label) or None.

    A slot-walk rather than a jump to the capabilities' newest time: the
    advertised newest is not a promise that the raster is whole yet. The
    slots past it cost nothing -- _eumetview_getmap answers them with None
    without asking, because the server would answer the first of them with
    the PREVIOUS scan under this slot's time (nearest-value matching), which
    is how a stamp used to run one scan ahead of its picture.

    A slot whose ingest is still in progress renders with granule-shaped
    transparent holes — over sunlit ground those read on the map as rectangles
    of night — so a frame that paints materially less than this box normally
    gets loses to the previous slot. The norm is learned rather than derived,
    and the very first frame for a box is always accepted, so the common path
    stays one request.

    That test only means anything because _eumetview_frame has already filled
    the night side: judged on the raw visible-light layer it would reject every
    frame containing a terminator and walk back until it found more daylight —
    i.e. it would serve deliberately stale imagery to chase the sun. And
    requesting an explicit TIME is what keeps the holes honest in the first
    place: the mosaic's own default serves the newest granule PER FOOTPRINT,
    quietly mixing hours-old night granules into a daytime scene."""
    import datetime as _dt
    step_min = cfg[4]
    now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None, second=0,
                                                     microsecond=0)
    now = now.replace(minute=(now.minute // step_min) * step_min)
    # Keyed on the LAYER as well as the box: a single-channel layer and the
    # GeoColour mosaic paint different fractions of the same map, and a norm
    # learned from one would send the other walking back through the archive.
    key = (sat_id, cfg[0], tuple(round(float(v), 2) for v in extent))
    want = _eumetview_cov.get(key)
    best = None
    for i in range(_EUMETVIEW_SLOTS):
        left = _eumetview_deadline()
        if left is not None and (left <= 0
                                 or time.monotonic() < _eumetview_down_until):
            # the budget is spent, or this host just hung: stop walking and
            # answer with the best frame the walk already has (often None,
            # which is a bird missing from one pass, not a broken map)
            break
        when = now - _dt.timedelta(minutes=step_min * i)
        got = _eumetview_frame(cfg, extent, out_w, out_h, when,
                               cache_only=cache_only)
        if got is None:
            continue
        arr, label = got
        cov = float((arr[..., 3] > 0).mean())
        if cov >= (0.5 if want is None else 0.97 * want):
            _eumetview_cov[key] = max(want or 0.0, cov)
            return arr, when, label
        if cov > 0.02 and (best is None or cov > best[3]):
            best = (arr, when, label, cov)       # holey, but better than nothing
    return best[:3] if best else None


def _eumetview_clamp(out_w, out_h):
    """The WMS renders whatever size it is asked for; keep the ask sane.

    On the SLIDER half's rule first (_fit_raster at _MAP_MAX_PX, which is
    fetch_slider_map's): the composite birds blend a Meteosat raster into a
    GOES one pixel for pixel, and _blend_view_pair declines two grids that
    differ, so a composite map past the ceiling would get one bird's coverage
    instead of both. It also keeps the Meteosat maps' own frames to the size
    every other bird's are (the 0-degree Africa view asked for 2.55 Mpx). The
    per-side 2048 stays as the service's own limit."""
    w, h = _fit_raster(out_w, out_h, _MAP_MAX_PX)
    return min(2048, w), min(2048, h)


def _eumetview_cfg_for(sat_id, product):
    """(layer cfg, unavailable_label) for a bird and a satellite-card product
    code, or (None, None) if this bird isn't a EUMETView one. Shared by the
    still and the loop so a product pick routes to the same layer in both --
    they used to resolve it separately, which is exactly how a loop ends up
    playing a different channel than the still it replaced."""
    cfg = _EUMETVIEW_LAYERS.get(sat_id)
    if cfg is None:
        return None, None
    code = (product or "").strip()
    if code and code not in ("geocolor", _SLIDER_DEFAULT_PRODUCT):
        hit = _EUMETVIEW_BY_CODE.get(sat_id, {}).get(code)
        if hit is not None:
            return (hit[0], "", hit[1], "", cfg[4]), None
        return cfg, _PRODUCT_CARD_LABELS.get(code)
    return cfg, None


# The WMS is free and uncredentialed, so a loop asks for its slots a few at a
# time rather than all at once.
_EUMETVIEW_LOOP_WORKERS = 4
# How many slots deep to reach for `num_frames` DISTINCT ones. The declared
# cadence is the instrument's repeat cycle, but the published mosaic can lag it
# (a slot that hasn't landed answers with the previous raster, not an error), so
# a loop asking only `num_frames` slots back comes up short once the duplicates
# are dropped. 2x covers a mosaic published at half the scan rate; the caller's
# n + 12 ceiling keeps a long loop from fanning out unboundedly.
_EUMETVIEW_LOOP_REACH = 2


def fetch_eumetview_loop(sat_id, extent, out_w, out_h, product=None, num_frames=6,
                         keep_going=None):
    """`num_frames` consecutive EUMETView slots for `sat_id`, oldest to newest,
    in fetch_map_imagery_loop's tuple shape.

    Why this exists: the composite birds draw one half of the map from a
    Meteosat disk and the other from a GOES one, and the GOES half loops off
    SLIDER's slot list. This path had no loop at all -- it answered with the
    single newest frame -- so _nearest_frame handed that same frame to every
    frame of the GOES loop and the Meteosat half of the picker sat perfectly
    still while weather moved on the other side of the seam.

    Anchored on the newest COMPLETE slot (_eumetview_walk, which also settles
    the ingest-hole test and its learned coverage norm) rather than on the wall
    clock, so the newest frame of the loop is exactly the frame the still would
    have shown. Older slots step back at the layer's own scan cadence.

    Slots that don't render, or that come back holed, are DROPPED rather than
    substituted. A short honest loop beats one padded out with a repeated frame
    -- a frozen half is the artefact this function exists to remove.

    So are REPEATS: asked for a slot it hasn't published yet, this WMS answers
    with the newest raster it does have rather than a 502, so consecutive slot
    times can hand back the same image (observed 2026-08-11: the 0-degree
    GeoColour mosaic returned one raster for both 05:20 and 05:30). Frames are
    therefore de-duplicated on content and keep the EARLIEST slot that served
    them -- which is when the imagery is actually from -- and the walk reaches
    back past `num_frames` slots to make the count up out of distinct ones.

    DE-DUPLICATED AS THEY LAND, AND THE WALK STOPS WHEN IT HAS ENOUGH. The
    reach used to be fetched whole -- min(2n, n + 12) full rasters held at once
    before a single repeat was dropped, 60 of them for a 48-frame loop, about
    600 MB on the Africa view -- with two more copies of each for its hash.
    Slots now come back a few at a time, newest first, each one hashed and
    folded in, and the walk ends once n + 1 distinct rasters are in hand: the
    extra one is what proves the oldest kept frame's run of repeats is over,
    so its stamp is still the earliest slot that served it.

    `keep_going` is asked before the anchor and before every older slot, and
    a loop it stops comes back [] (see fetch_map_imagery_loop). The anchor walk
    itself runs to the end once started."""
    import datetime as _dt
    cfg, missing = _eumetview_cfg_for(sat_id, product)
    if cfg is None or extent is None or _cancelled(keep_going):
        return []
    out_w, out_h = _eumetview_clamp(out_w, out_h)
    n = max(1, int(num_frames))
    try:
        anchor = _eumetview_walk(cfg, extent, out_w, out_h, sat_id)
    except Exception:
        return []
    if anchor is None or _cancelled(keep_going):
        return []
    # One entry per distinct raster, stamped with the earliest slot that served
    # it.
    best = {}

    def _keep(a, w, lbl):
        h = _rgb_digest(a)
        prev = best.get(h)
        if prev is None or w < prev[1]:
            best[h] = (a, w, lbl)

    when = anchor[1]
    _keep(*anchor)
    anchor = None
    if n > 1:
        step = _dt.timedelta(minutes=cfg[4])
        older = [when - step * i
                 for i in range(1, min(_EUMETVIEW_LOOP_REACH * n, n + 12))]
        # The norm the walk just learned for this box: an older slot is only
        # worth showing if it paints about as much of the map as the newest one
        # did, or the loop flickers between full frames and granule-holed ones.
        key = (sat_id, cfg[0], tuple(round(float(v), 2) for v in extent))
        want = _eumetview_cov.get(key)
        floor = 0.5 if want is None else 0.97 * want

        def _one(w):
            if _cancelled(keep_going):
                return None
            try:
                got = _eumetview_frame(cfg, extent, out_w, out_h, w)
            except Exception:
                return None
            if got is None:
                return None
            a, lbl = got
            return (a, w, lbl) if float((a[..., 3] > 0).mean()) >= floor else None

        from concurrent.futures import ThreadPoolExecutor
        batch = min(_EUMETVIEW_LOOP_WORKERS, len(older))
        with ThreadPoolExecutor(max_workers=batch) as pool:
            for i in range(0, len(older), batch):
                if len(best) > n or _cancelled(keep_going):
                    break
                for f in pool.map(_one, older[i:i + batch]):
                    if f is not None:
                        _keep(*f)
        if _cancelled(keep_going):
            return []

    picked = sorted(best.values(), key=lambda f: f[1])[-n:]
    return [(a, w.strftime("%Y-%m-%d %H:%M UTC"), lbl, missing)
            for a, w, lbl in picked]


def _rgb_digest(a):
    """md5 of an RGBA raster's color planes -- the same digest as hashing
    `a[..., :3]` whole, fed a row at a time. The whole-raster version made a
    contiguous copy of the three planes and then a bytes copy of that, two
    full rasters per frame, to hash one."""
    import numpy as _np
    h = hashlib.md5()
    for row in a[..., :3]:
        h.update(_np.ascontiguousarray(row))
    return h.hexdigest()


def fetch_eumetview_map(sat_id, extent, out_w, out_h, product=None,
                        cache_only=False):
    """Live Meteosat imagery for `extent`, already on the map's own grid (the
    WMS reprojects to EPSG:4326 server-side, so there is nothing to warp).
    `product` is a satellite-card product code (None -> the bird's default
    day/night view). Returns (rgba, ts_str, source_label, unavailable) or None,
    where `unavailable` names the picked product when this WMS can't serve it
    and the default view was drawn instead."""
    cfg, missing = _eumetview_cfg_for(sat_id, product)
    if cfg is None or extent is None:
        return None
    out_w, out_h = _eumetview_clamp(out_w, out_h)
    try:
        got = _eumetview_walk(cfg, extent, out_w, out_h, sat_id,
                              cache_only=cache_only)
        if got is None:
            return None
        arr, when, label = got
        return arr, when.strftime("%Y-%m-%d %H:%M UTC"), label, missing
    except Exception:
        return None


def fetch_map_imagery(sat_id, extent, out_w, out_h, product=None, near_ts=None,
                      cache_only=False, keep_going=None, sector=None):
    """Live imagery for `extent` on a plate-carrée grid, from whichever service
    actually serves this bird, in the satellite card's currently picked
    `product` (a card product code; None -> the bird's default view).

    `near_ts` (a SLIDER slot stamp) asks for the frame nearest that time rather
    than the newest, so the second disk of a composite lands on the same scan
    minute as the first. EUMETView serves its own slot clock and takes no hint,
    so the Atlantic composite's Meteosat half is only as paired as its WMS
    allows.

    Returns (rgba, ts_str, source_label, unavailable) or None. `unavailable` is
    the card's name for the picked product when the service has no equivalent
    and the default view was drawn instead — the caption owes the user that
    much, since a map draped in the wrong channel looks like working imagery.

    `keep_going` (see _slider_fetch_tiles) reaches the SLIDER tile blocks; a
    fetch it stops is None, and does not go on to the GeoColor stand-in.

    `sector` pins a SLIDER bird to that sector instead of fetch_slider_map's
    auto pick (see loop_plan); EUMETView has none to pin."""
    if sat_id in _EUMETVIEW_LAYERS:
        if _cancelled(keep_going):
            return None
        return fetch_eumetview_map(sat_id, extent, out_w, out_h, product,
                                   cache_only=cache_only)
    pid, label, missing = _slider_product_for(sat_id, product)
    got = fetch_slider_map(sat_id, extent, out_w, out_h, product=pid,
                           near_ts=near_ts, sector=sector,
                           cache_only=cache_only, keep_going=keep_going)
    if _cancelled(keep_going):
        return None
    if got is None and pid != _SLIDER_DEFAULT_PRODUCT:
        # The product exists in the menu but not in the tiles right now (a band
        # whose newest slots are still uploading, an RGB this bird doesn't
        # render). A GeoColor map beats an empty one.
        got = fetch_slider_map(sat_id, extent, out_w, out_h, near_ts=near_ts,
                               sector=sector, cache_only=cache_only,
                               keep_going=keep_going)
        if _cancelled(keep_going):
            return None
        if got is not None:
            label, missing = "GeoColor", _PRODUCT_CARD_LABELS.get(
                (product or "").strip(), label)
    return (got[0], got[1], label, missing) if got else None


def preview_product_label(sat_id, code):
    """What the map WILL be draped in for card product `code` on `sat_id` —
    the same answer the caption gives once the frame lands, available before
    the fetch so the loading line can name the channel too."""
    if sat_id in _EUMETVIEW_LAYERS:
        hit = _EUMETVIEW_BY_CODE.get(sat_id, {}).get((code or "").strip())
        return hit[1] if hit else _EUMETVIEW_LAYERS[sat_id][2]
    return _slider_product_for(sat_id, code)[1]


def _eumetsat_credit():
    """EUMETSAT license para. 6 attribution for the on-screen imagery. Verbatim
    EUMETView frames, so `modified` is False -- we draw boxes over them, we
    don't recalibrate or recolour them the way the products do."""
    try:
        from fb_attribution import eumetsat_credit
        return eumetsat_credit(series="Meteosat", modified=False)
    except Exception:
        import datetime as _dt
        return f"Contains EUMETSAT Meteosat data {_dt.datetime.utcnow().year}"


def _mostly_dark(rgba, thresh=0.93):
    """Is this frame essentially all night? Only the painted pixels count --
    past the limb is transparent, not dark, and a wide sector map has plenty of
    both."""
    try:
        import numpy as _np
        lit = rgba[..., 3] > 0
        if not lit.any():
            return False
        return bool((rgba[..., :3].max(axis=2)[lit] < 22).mean() >= thresh)
    except Exception:
        return False


def _frame_age_note(ts_str, stale_h=3.0):
    """'· N h old' when a frame is far enough behind to matter, else ''.

    Cheap insurance against a silently frozen upstream: CIRA's Meteosat feeds
    kept serving month-old frames with a perfectly plausible timestamp, and
    without this the map would just look like unusually boring weather."""
    try:
        import datetime as _dt
        t = _dt.datetime.strptime(ts_str.replace(" UTC", ""), "%Y-%m-%d %H:%M")
        hrs = (_dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
               - t).total_seconds() / 3600.0
        if hrs < stale_h:
            return ""
        return f"  ·  {hrs / 24:.0f} days old" if hrs >= 48 else f"  ·  {hrs:.0f} h old"
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Live overlays: GLM flashes and MRMS echoes on the satellite map
# ---------------------------------------------------------------------------
# The card's two switches used to reach only the RENDERED product. sat.py drew
# lightning and echoes into the file Generate wrote, and the map directly under
# the switch went on showing bare imagery -- so the thing you toggled and the
# thing you were looking at disagreed until you paid for a render to find out
# what you had actually asked for. These put the same two layers on the live
# map, on the panel's own extent.
#
# PER FRAME, not once. A loop carrying one instant of echoes frozen over an
# hour of moving cloud tops is worse than no echoes at all: it reads as a storm
# that stopped raining. Each ABI scan takes the radar sweep nearest its own
# time, and flashes are selected by the window they actually fell in.
#
# The colors are sat.py's, deliberately. A flash on the live map and the same
# flash in the product Generate writes must not be two different colors.

# The composite reflectivity the Radar panel and the rendered radar products
# both use, so all three show the same field.
_MRMS_OVERLAY_PRODUCT = "MergedReflectivityQCComposite"
GLM_PANEL_WINDOW_S = 300.0        # matches sat.GLM_WINDOW_SEC
GLM_PANEL_BIN_S = 5.0             # matches sat.GLM_AGE_BIN_SEC
# LIGHTNING IS A LOOP'S WORTH, NOT A FRAME'S. The flashes used to be one
# windowed pull ending at the NEWEST frame, handed to every frame in the loop
# -- and paint_glm_on_image draws only what fell in the window ending at the
# frame it is drawing, which for every frame but the last is empty. So a
# 48-frame animation played four hours of cloud with lightning on the final
# picture and nowhere else.
#
# The whole loop is fetched now. GLM granules are 20 s each, so full coverage
# of a deep loop is hundreds of them (measured 2026-09-20: about 3.4 granules
# a second off the anonymous S3 mirror, and more threads do not move it), and
# this is the budget that keeps that bounded: the per-frame window shrinks as
# the loop deepens, down to a floor, so EVERY frame carries its own flashes
# rather than the newest few carrying all of them.
GLM_PANEL_MIN_WINDOW_S = 60.0     # never sample less than this per frame
GLM_PANEL_GRANULES = 200          # granules a whole loop may spend
_GLM_GRANULE_S = 20.0             # one L2 LCFA granule's coverage
_GLM_LOAD_WORKERS = 12
# purple = earliest in the window, red = mid, yellow = newest
_GLM_STOPS = ((0.0, (0x8B, 0x00, 0xFF)),
              (0.5, (0xFF, 0x20, 0x20)),
              (1.0, (0xFF, 0xE6, 0x00)))


def _ts_to_dt(ts_str):
    """A frame's caption timestamp back to an aware UTC datetime, or None."""
    import datetime as _dt
    try:
        t = _dt.datetime.strptime(
            str(ts_str).replace(" UTC", "").strip(), "%Y-%m-%d %H:%M")
        return t.replace(tzinfo=_dt.timezone.utc)
    except Exception:
        return None


def _alpha_over(base, over):
    """Alpha-composite an (H,W,4) overlay onto an (H,W,3|4) uint8 base."""
    import numpy as _np
    if base is None or over is None:
        return base
    b, o = _np.asarray(base), _np.asarray(over)
    if o.ndim != 3 or o.shape[2] != 4 or o.shape[:2] != b.shape[:2]:
        return base
    a = o[:, :, 3:4].astype(_np.float32) / 255.0
    out = b.copy()
    out[:, :, :3] = _np.clip(
        b[:, :, :3].astype(_np.float32) * (1.0 - a)
        + o[:, :, :3].astype(_np.float32) * a, 0, 255).astype(_np.uint8)
    return out


def _glm_color(recency):
    """sat.py's purple->red->yellow age ramp. 0 = oldest in window, 1 = newest."""
    r = max(0.0, min(1.0, float(recency)))
    for (a, ca), (b, cb) in zip(_GLM_STOPS, _GLM_STOPS[1:]):
        if r <= b:
            t = 0.0 if b == a else (r - a) / (b - a)
            return tuple(int(round(ca[i] + (cb[i] - ca[i]) * t)) for i in range(3))
    return _GLM_STOPS[-1][1]


def _glm_bird_name(bird):
    """The card's bird label as the name sat.py's GLM helpers expect.

    They test `"goes" in satellite_name` case-SENSITIVELY, and pick the bucket
    on `'east' in name.lower()`. The card's label is "GOES-East (GOES-19)",
    which fails that first test outright -- the helper logs "GLM is only
    available for GOES satellites" and hands back an empty list, so the overlay
    would have come up permanently, silently empty.

    Normalized here rather than loosened there: the render path passes its own
    keys through those same helpers, and a live preview is not the place to
    change what the product pipeline accepts.

    None for anything with no Lightning Mapper to ask -- Himawari, the
    Meteosats -- and for a two-disk composite, which names no single one.
    """
    b = (bird or "").lower()
    if "goes" not in b:
        return None
    if "east" in b:
        return "goes_east" if "west" not in b else None
    return "goes_west" if "west" in b else None


def fetch_glm_flashes(bird, end_dt, window_s=GLM_PANEL_WINDOW_S):
    """Flashes for `bird` in the window ending at `end_dt`, or None."""
    name = _glm_bird_name(bird)
    if name is None:
        return None
    try:
        import sat as _sat
        urls = _sat.get_glm_files_window(name, end_dt, window_s)
        return _sat.load_glm_flashes(urls, end_dt, window_s)
    except Exception as e:
        print(f"[sector_map] GLM unavailable ({type(e).__name__}: {e})",
              file=sys.stderr)
        return None


def glm_window_for(times, window_s=GLM_PANEL_WINDOW_S,
                   budget=GLM_PANEL_GRANULES):
    """The per-frame flash window a loop of `times` can afford to fetch.

    A dozen frames get the full 300 s the products draw; past that the window
    narrows so the granule count stays near the budget, and it stops narrowing
    at GLM_PANEL_MIN_WINDOW_S -- a minute of strikes on every frame beats five
    minutes on one. The number is in the caption, so what a frame is showing
    is never guesswork."""
    n = max(1, len(times or ()))
    per = max(1.0, float(budget) / n)          # granules this frame may spend
    return float(max(GLM_PANEL_MIN_WINDOW_S,
                     min(float(window_s), per * _GLM_GRANULE_S)))


def _glm_granule_start(url):
    """The scan start a GLM granule's filename carries, or None."""
    import datetime as _dt
    import re as _re
    m = _re.search(r"_s(\d{13})\d?_", os.path.basename(str(url)))
    if not m:
        return None
    try:
        return _dt.datetime.strptime(m.group(1), "%Y%j%H%M%S").replace(
            tzinfo=_dt.timezone.utc)
    except ValueError:
        return None


# EVERY GRANULE IS READ OFF THE NETWORK ONCE. A GLM granule never changes
# after it is published, and the loop used to re-read all of them on every
# build: turning the switch on, stepping the dial, a refresh a few minutes
# later, going back to a sector -- each paid the whole span again, a minute or
# two of a lightning switch that looked broken. The flashes each granule holds
# (quality-filtered, UNCROPPED, so every sector shares one copy) are kept on
# disk as a few KB of npz, and only granules no build has read yet go to the
# wire.
#
# And the wire is plain HTTPS, not s3fs. Measured 2026-09-22 on 215 KB
# granules: s3fs's h5netcdf-over-a-file-handle read ~3 granules/s (a dozen
# small ranged reads each, serialized through its one event loop), a pooled
# requests.Session GET of the whole object ~10/s. s3fs stays as the fallback.
_GLM_DISK = os.path.join(CACHE_DIR, "glm")
_GLM_DISK_KEEP_S = 36 * 3600      # a day and a half: the deepest loop and then some
_GLM_HTTP_WORKERS = 16
_glm_http_lock = threading.Lock()
_glm_http = [None]
_glm_pruned = [0.0]


def _glm_session():
    with _glm_http_lock:
        if _glm_http[0] is None:
            import requests
            from requests.adapters import HTTPAdapter
            sess = requests.Session()
            sess.mount("https://", HTTPAdapter(
                pool_connections=4, pool_maxsize=_GLM_HTTP_WORKERS * 2))
            _glm_http[0] = sess
        return _glm_http[0]


def _glm_disk_path(url):
    return os.path.join(_GLM_DISK, os.path.basename(str(url)) + ".npz")


def _glm_prune_disk():
    """Drop cached granules older than _GLM_DISK_KEEP_S, at most hourly."""
    now = time.time()
    if now - _glm_pruned[0] < 3600:
        return
    _glm_pruned[0] = now
    try:
        for name in os.listdir(_GLM_DISK):
            fp = os.path.join(_GLM_DISK, name)
            try:
                if now - os.path.getmtime(fp) > _GLM_DISK_KEEP_S:
                    os.remove(fp)
            except OSError:
                pass
    except OSError:
        pass


def _glm_granule_flashes(url, keep_going=None):
    """(lon, lat, time[ns]) of every good flash in one granule, or None.

    Off disk when any earlier build read it; otherwise fetched whole over
    HTTPS (s3fs if that fails), parsed, and written back for the next one. An
    empty granule is cached as empty -- a quiet hour is the common case, and
    it must not be asked for again every build."""
    import numpy as _np
    fp = _glm_disk_path(url)
    try:
        with _np.load(fp) as z:
            return (z["lon"].astype(float), z["lat"].astype(float),
                    z["time"].astype("datetime64[ns]"))
    except (OSError, ValueError, KeyError):
        pass
    if _cancelled(keep_going):
        return None
    key = str(url)[5:] if str(url).startswith("s3://") else str(url)
    raw = None
    try:
        bucket, obj = key.split("/", 1)
        r = _glm_session().get(
            f"https://{bucket}.s3.amazonaws.com/{obj}", timeout=30)
        if r.status_code == 200 and r.content:
            raw = r.content
    except Exception:                                        # noqa: BLE001
        raw = None
    if raw is None:
        try:
            import s3fs
            raw = s3fs.S3FileSystem(anon=True).cat(key)
        except Exception as e:                               # noqa: BLE001
            print(f"[sector_map] GLM granule skipped "
                  f"({type(e).__name__}: {e})", file=sys.stderr)
            return None
    got = _glm_parse_h5py(raw)
    if got is not None:
        lo, la, tt = got
    else:
        got = _glm_parse_xarray(raw)
        if got is None:
            return None
        lo, la, tt = got
    ok = _np.isfinite(lo) & _np.isfinite(la)
    lo, la, tt = lo[ok], la[ok], tt[ok]
    try:
        os.makedirs(_GLM_DISK, exist_ok=True)
        tmp = f"{fp}.{os.getpid()}.{threading.get_ident()}.tmp.npz"
        _np.savez(tmp, lon=lo.astype(_np.float32), lat=la.astype(_np.float32),
                  time=tt.astype("int64"))
        os.replace(tmp, fp)
    except OSError:
        pass
    return lo, la, tt


def _glm_parse_h5py(raw):
    """The three flash arrays straight out of the HDF5, or None to fall back.

    xarray's open_dataset costs ~150 ms a granule and holds the GIL doing it,
    so sixteen download threads queued behind one parser: 352 granules took
    105 s cold, and 53 of those were parsing. h5py reads the same arrays in
    about a millisecond. The CF decoding xarray did is done here by hand --
    the time offset is a packed UNSIGNED int16 (scale, offset, units "seconds
    since <granule start>"), and the quality flag is unsigned too."""
    import datetime as _dt
    import numpy as _np
    try:
        import h5py
        with h5py.File(BytesIO(raw), "r") as f:
            lo = _np.asarray(f["flash_lon"][()], dtype=float)
            la = _np.asarray(f["flash_lat"][()], dtype=float)
            v = f["flash_time_offset_of_first_event"]
            a = v.attrs
            q = _np.asarray(v[()])
            if _glm_attr(a, "_Unsigned") == "true" and q.dtype.kind == "i":
                q = q.view(q.dtype.str.replace("i", "u"))
            sec = (q.astype(float) * float(_glm_attr(a, "scale_factor", 1.0))
                   + float(_glm_attr(a, "add_offset", 0.0)))
            m = re.match(r"\s*seconds since\s+(.+?)\s*$",
                         _glm_attr(a, "units", ""))
            if not m:
                return None
            base = _dt.datetime.fromisoformat(m.group(1).replace("Z", ""))
            tt = (_np.datetime64(base, "ns")
                  + _np.round(sec * 1e9).astype("timedelta64[ns]"))
            if "flash_quality_flag" in f:
                fl = f["flash_quality_flag"]
                g = _np.asarray(fl[()])
                if _glm_attr(fl.attrs, "_Unsigned") == "true" and g.dtype.kind == "i":
                    g = g.view(g.dtype.str.replace("i", "u"))
                good = g == 0
                lo, la, tt = lo[good], la[good], tt[good]
        return lo, la, tt
    except Exception:                                        # noqa: BLE001
        return None


def _glm_attr(attrs, name, default=""):
    """One HDF5 attribute as a plain str/number (they come back as 1-element
    arrays and bytes)."""
    import numpy as _np
    if name not in attrs:
        return default
    v = attrs[name]
    if isinstance(v, _np.ndarray):
        v = v.reshape(-1)[0] if v.size else default
    if isinstance(v, (bytes, _np.bytes_)):
        v = v.decode("utf-8", "replace")
    if isinstance(default, float):
        return float(v)
    return v if not isinstance(default, str) else str(v).strip()


def _glm_parse_xarray(raw):
    """The slow, sure reader: what the loop used before h5py. None on failure."""
    import numpy as _np
    try:
        import xarray as _xr
        with _xr.open_dataset(BytesIO(raw), engine="h5netcdf") as g:
            lo = _np.asarray(g["flash_lon"].values, dtype=float)
            la = _np.asarray(g["flash_lat"].values, dtype=float)
            tt = _np.asarray(
                g["flash_time_offset_of_first_event"].values
            ).astype("datetime64[ns]")
            if "flash_quality_flag" in g:
                try:
                    good = _np.asarray(g["flash_quality_flag"].values) == 0
                    lo, la, tt = lo[good], la[good], tt[good]
                except Exception:                            # noqa: BLE001
                    pass
        return lo, la, tt
    except Exception as e:                                   # noqa: BLE001
        print(f"[sector_map] GLM granule skipped "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return None


def _load_glm_granules(urls, extent=None, keep_going=None):
    """Read GLM granules in parallel and keep EVERY flash in them.

    sat.load_glm_flashes filters to one window as it reads, which is right for
    a single rendered frame and wrong for a loop: the loop wants one pool the
    frames then each take their own window out of (see paint_glm_on_image).
    Cropped to `extent` as it goes -- a full-disk granule is mostly flashes
    this map cannot show, and dropping them here keeps the pool small enough
    to hand to every frame."""
    import numpy as _np
    if not urls:
        return None
    box = [float(v) for v in extent[:4]] if extent else None
    _glm_prune_disk()

    def _one(url):
        if _cancelled(keep_going):
            return None
        got = _glm_granule_flashes(url, keep_going)
        if got is None:
            return None
        lo, la, tt = got
        keep = _np.ones(lo.shape, bool)
        if box is not None:
            keep &= ((lo >= box[0]) & (lo <= box[1])
                     & (la >= box[2]) & (la <= box[3]))
        if not _np.any(keep):
            return None
        return lo[keep], la[keep], tt[keep]

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(
            max_workers=min(_GLM_HTTP_WORKERS, len(urls))) as pool:
        got = [g for g in pool.map(_one, urls) if g is not None]
    if not got or _cancelled(keep_going):
        return None
    return {"lon": _np.concatenate([g[0] for g in got]),
            "lat": _np.concatenate([g[1] for g in got]),
            "time": _np.concatenate([g[2] for g in got]).astype(
                "datetime64[ns]")}


# A finished hour's listing never changes; the current one does. Keyed by the
# hour directory, and only kept once the hour is over.
_glm_hour_cache = {}


def _glm_list_span(name, t0, t1):
    """s3:// URLs of every granule starting in [t0, t1], oldest first.

    sat.get_glm_files_window's rule -- operational bird, then its standby --
    with the hour directories listed in PARALLEL and finished hours
    remembered: a deep loop spans eight or more hours, and listing them one
    after another was ~0.8 s each before a single flash was read."""
    import datetime as _dt
    import sat as _sat
    import s3fs
    fs = s3fs.S3FileSystem(anon=True)
    now = _dt.datetime.now(_dt.timezone.utc)
    hours, cur = [], t0.replace(minute=0, second=0, microsecond=0)
    while cur <= t1:
        hours.append(cur)
        cur += _dt.timedelta(hours=1)
    from concurrent.futures import ThreadPoolExecutor
    for bucket, sat_id in _sat._goes_bucket_chain(name):
        prefix = f"OR_GLM-L2-LCFA_G{sat_id}_"

        def _ls(h, bucket=bucket, prefix=prefix):
            d = (f"{bucket}/GLM-L2-LCFA/{h.year}/"
                 f"{h.timetuple().tm_yday:03d}/{h:%H}")
            hit = _glm_hour_cache.get(d)
            if hit is not None:
                return hit
            try:
                names = fs.ls(d, detail=False, refresh=True)
            except FileNotFoundError:
                names = []
            except Exception as e:                           # noqa: BLE001
                print(f"[sector_map] GLM listing failed for {d} "
                      f"({type(e).__name__}: {e})", file=sys.stderr)
                return []
            out = []
            for f in names:
                b = os.path.basename(f)
                if not b.startswith(prefix):
                    continue
                s = _glm_granule_start(b)
                if s is not None:
                    out.append((s, f"s3://{f}"))
            if h + _dt.timedelta(hours=1, minutes=2) < now:
                _glm_hour_cache[d] = out
            return out

        with ThreadPoolExecutor(max_workers=min(8, len(hours))) as pool:
            rows = [r for part in pool.map(_ls, hours) for r in part]
        hits = sorted((s, u) for s, u in rows if t0 <= s <= t1)
        if hits:
            return [u for _, u in hits]
    return []


def fetch_glm_flashes_loop(bird, times, extent=None,
                           window_s=GLM_PANEL_WINDOW_S,
                           budget=GLM_PANEL_GRANULES, keep_going=None):
    """Flashes for EVERY frame of a loop. Returns (flashes, per-frame window).

    One listing and one parallel read covering the whole span, rather than a
    pull per frame: adjacent windows share granules, and the S3 listing is the
    same two or three hour directories however many frames ask for them.
    """
    when = sorted(t for t in (times or ()) if t is not None)
    win = glm_window_for(when, window_s, budget)
    name = _glm_bird_name(bird)
    if name is None or not when:
        return None, win
    import datetime as _dt
    lead = win + _GLM_GRANULE_S
    try:
        urls = _glm_list_span(name, when[0] - _dt.timedelta(seconds=lead),
                              when[-1])
    except Exception as e:                                   # noqa: BLE001
        print(f"[sector_map] GLM unavailable ({type(e).__name__}: {e})",
              file=sys.stderr)
        return None, win
    # ONLY THE GRANULES A FRAME WILL ACTUALLY DRAW FROM. A loop stepping five
    # minutes with a one-minute window touches a fifth of the span; reading
    # the gaps would be four times the download for flashes no frame shows.
    # A granule starting exactly `lead` before the frame ends as its window
    # opens, so it holds nothing the frame draws: the lower bound is strict.
    slots = []
    for t in when:
        slots.append((t.timestamp() - lead, t.timestamp()))
    wanted = []
    for u in urls:
        s = _glm_granule_start(u)
        if s is None:
            continue
        ss = s.timestamp()
        if any(a < ss <= b for a, b in slots):
            wanted.append(u)
    return _load_glm_granules(wanted, extent, keep_going), win


def paint_glm_on_image(img, glm, extent, end_dt, window_s=GLM_PANEL_WINDOW_S,
                       floor_frac=0.0, left_frac=0.0):
    """Draw the flashes that fell in [end_dt - window, end_dt] onto `img`.

    `floor_frac` and `left_frac` are the shares of the image the panel's data
    bar (foot) and latitude column (left) will lay over; the strike clock is
    set inside them rather than under them.

    Newest drawn last, so a fresh strike is never hidden under a stale one --
    the same ordering sat.py's scatter gets from sorting on recency.

    Returns the number of flashes in the window on this frame (0 for none,
    which is not a failure: most frames of most sectors have no lightning in
    them). That is the lightning, not the marks: thinning merges crosses,
    and neither the count nor the strike clock may shrink with it.
    """
    import numpy as _np
    if img is None or not glm or end_dt is None:
        return 0
    try:
        lon = _np.asarray(glm["lon"], dtype=float)
        lat = _np.asarray(glm["lat"], dtype=float)
        t = _np.asarray(glm["time"])
        end_np = _np.datetime64(end_dt.replace(tzinfo=None), "ns")
        age = (end_np - t) / _np.timedelta64(1, "s")
        keep = (age >= 0) & (age <= window_s)
        lon0, lon1, lat0, lat1 = (float(v) for v in extent[:4])
        keep &= (lon >= lon0) & (lon <= lon1) & (lat >= lat0) & (lat <= lat1)
        if not _np.any(keep):
            return 0
        lon, lat, age, t = lon[keep], lat[keep], age[keep], t[keep]
        # Quantized to the same 5 s bins the product uses, so two frames a few
        # seconds apart do not shimmer through slightly different colors.
        binned = _np.floor(age / GLM_PANEL_BIN_S) * GLM_PANEL_BIN_S
        recency = 1.0 - _np.clip(binned / max(window_s, 1.0), 0.0, 1.0)
        # A violent core (a major hurricane's eyewall) can stack dozens of
        # flashes on the same few square km over the window, and the black
        # casing below means those crosses paint the eye solid rather than
        # just standing off the cloud. Thin to one cross per grid cell,
        # keeping the most recent -- same cell size and rule as sat.py's
        # _draw_glm_overlay, which draws the same window for the rendered
        # product. The strike clock and the returned count keep the FULL
        # set, as sat.py's clock does: the earliest flash is usually the one
        # a newer strike in its cell displaced.
        n_flashes, t_all = int(lon.size), t
        if lon.size > 1:
            cell_deg = 0.12   # ~13 km
            gx = _np.round(lon / cell_deg).astype(_np.int64)
            gy = _np.round(lat / cell_deg).astype(_np.int64)
            cell_id = gx * _np.int64(1_000_003) + gy
            newest_first = _np.argsort(-recency)
            _, first_pos = _np.unique(cell_id[newest_first], return_index=True)
            thin = newest_first[first_pos]
            lon, lat, recency = lon[thin], lat[thin], recency[thin]
        w, h = img.width(), img.height()
        px = (lon - lon0) / max(lon1 - lon0, 1e-9) * w
        py = (lat1 - lat) / max(lat1 - lat0, 1e-9) * h
        order = _np.argsort(recency)                  # oldest first
        # SIZED TO THE RASTER, NOT IN FIXED PIXELS. The frame is warped at up
        # to _MAP_MAX_PX (~1850 px across) and the view shows it at a third of
        # that, so a fixed 5 px cross with a 1.1 px stroke came out about two
        # screen pixels wide and half a pixel thick: a caption saying "+13 GLM
        # flashes" over a map with none visible on it. And the ramp's red and
        # purple are the Sandwich/IR enhancement's own cold-top colors, so
        # every cross gets a black casing to stand off the cloud it sits in.
        arm = max(2.5, w * 0.006)
        stroke = max(1.1, arm * 0.4)
        # Both semi-transparent, not just the casing: opaque crosses over a
        # thinned-but-still-busy eyewall were still enough to blot the eye
        # out on a storm as strong as Polo.
        casing = QPen(QColor(0, 0, 0, 150))
        casing.setWidthF(stroke + max(1.0, stroke * 0.8))
        casing.setCapStyle(Qt.PenCapStyle.SquareCap)
        pen = QPen()
        pen.setWidthF(stroke)
        pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for i in order:
            r, g, b = _glm_color(float(recency[i]))
            pen.setColor(QColor(r, g, b, 190))
            x, y = float(px[i]), float(py[i])
            for p in (casing, pen):
                painter.setPen(p)
                painter.drawLine(QPointF(x - arm, y), QPointF(x + arm, y))
                painter.drawLine(QPointF(x, y - arm), QPointF(x, y + arm))
        _paint_glm_times(painter, w, h, t_all,
                         floor=h * max(0.0, float(floor_frac or 0.0)),
                         left=w * max(0.0, float(left_frac or 0.0)))
        painter.end()
        return n_flashes
    except Exception as e:
        print(f"[sector_map] GLM overlay failed ({type(e).__name__}: {e})",
              file=sys.stderr)
        return 0


def _paint_glm_times(painter, w, h, t, floor=0.0, left=0.0):
    """sat.py's bottom-left strike clock: earliest, mid and latest flash in the
    window, purple over red over yellow, "YYYYMMDD: HH:MM:SS:mmm", outlined in
    black. The rendered product has always carried it; the live map lost it
    when its frames stopped coming out of sat.py, and a flash with no time on
    it is only half the report. Sized to the raster like the crosses.

    `floor` and `left` are the raster px the live panel's data bar and
    degree labels lay over (scene items on top of the drape, not part of it):
    the clock sits inside them, or the black strip hides the newest row and
    the latitudes print through the oldest."""
    import numpy as _np
    t = _np.asarray(t).astype("datetime64[ms]")
    if not t.size:
        return
    first, last = t.min(), t.max()
    rows = ((first, _GLM_STOPS[0][1]),
            (first + (last - first) // 2, _GLM_STOPS[1][1]),
            (last, _GLM_STOPS[2][1]))
    font = QFont("DejaVu Sans Mono")
    font.setPixelSize(max(10, int(round(w * 0.014))))
    fm = QFontMetricsF(font)
    x = w * 0.012 + left
    step = fm.height() * 1.05
    base = h * (1.0 - 0.012) - floor - fm.descent()  # yellow row, the product's
    casing = QPen(QColor(0, 0, 0, 190))      # 0.012 up from the bottom
    casing.setWidthF(max(1.2, font.pixelSize() * 0.10))
    casing.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    for i, (t64, rgb) in enumerate(rows):
        d = t64.item()
        txt = (f"{d:%Y%m%d}: {d:%H:%M:%S}:{d.microsecond // 1000:03d}")
        path = QPainterPath()
        path.addText(QPointF(x, base - (2 - i) * step), font, txt)
        painter.strokePath(path, casing)
        painter.fillPath(path, QBrush(QColor(*rgb)))


def fetch_mrms_overlay(extent, out_w, out_h, n_frames=1, times=None):
    """MRMS reflectivity over `extent` as [(datetime, (H,W,4) uint8), ...].

    `times` are the frame times the sweeps are for: the mosaics publish every
    two minutes, so asking for the newest dozen reaches back twenty-four
    minutes, and a satellite loop that spans four hours then wears the same
    recent echoes on every frame in it (see radar_mrms.mrms_files_near).

    The same grids radar_mrms draws the rendered radar products from and the
    same grids the Radar panel's own map is built on -- read once here and
    resampled onto the satellite panel's pixel grid, so the echoes line up with
    the cloud tops they belong to.

    [] outside the mosaics (MRMS is a US product) and [] on any failure: a
    satellite map with no echoes on it beats one with an error where the
    weather should be.
    """
    try:
        import radar_mrms as _rm
    except Exception:
        return []
    try:
        domain = _rm.domain_for_extent(list(extent))
        if domain is None:
            return []                     # off the mosaics
        grids = _rm.panel_frames(list(extent), n_frames=max(1, int(n_frames)),
                                 product=_MRMS_OVERLAY_PRODUCT, domain=domain,
                                 times=times)
        out = []
        for lon_c, lat_c, rgba, ts in grids or []:
            arr = resample_rgba_to_extent(rgba, lon_c, lat_c, list(extent),
                                          out_w, out_h)
            if arr is not None:
                out.append((_ts_to_dt(ts), arr))
        return out
    except Exception as e:
        print(f"[sector_map] MRMS overlay unavailable "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return []


def nearest_overlay(frames, when):
    """The (dt, array) whose time is closest to `when`, or the newest if the
    frame carries no usable time. Time-matching per frame is the whole reason
    the loop is fetched rather than one scan reused."""
    if not frames:
        return None
    if when is None:
        return frames[-1][1]
    best, best_gap = None, None
    for t, arr in frames:
        if t is None:
            continue
        gap = abs((t - when).total_seconds())
        if best_gap is None or gap < best_gap:
            best, best_gap = arr, gap
    return best if best is not None else frames[-1][1]


def _qimage_to_array(qimg):
    """One QImage as an (H, W, 3) uint8 RGB array.

    Through RGBA8888 and the image's own bytesPerLine, because Qt PADS its
    scanlines to a 4-byte boundary: reading the buffer as width*4 gives a
    picture that shears further left on every row for any width the padding
    actually bites on."""
    import numpy as np
    from PyQt6.QtGui import QImage
    im = qimg.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h, stride = im.width(), im.height(), im.bytesPerLine()
    ptr = im.constBits()
    ptr.setsize(im.sizeInBytes())
    a = np.frombuffer(bytes(ptr), dtype=np.uint8)
    return a.reshape(h, stride // 4, 4)[:, :w, :3].copy()


def _write_gif(imgs, path, per_ms):
    """The loop as an animated GIF, at the speed it was being watched.
    `imgs` is any iterable of QImage -- the save hands in a generator that
    renders one frame at a time (see _iter_save_images).

    GIF is 256 colours a frame, which a satellite IR enhancement will band --
    that is the format, not a bug in the write, and it is why the MP4 option
    sits next to it. Quantised per frame with a shared adaptive palette so
    the banding at least does not CRAWL between frames."""
    from PIL import Image
    frames = [Image.fromarray(_qimage_to_array(q)) for q in imgs]
    if not frames:
        raise RuntimeError("no frames to write")
    pal = frames[0].quantize(colors=255, method=Image.MEDIANCUT)
    out = [f.quantize(palette=pal, dither=Image.FLOYDSTEINBERG)
           for f in frames]
    out[0].save(path, save_all=True, append_images=out[1:],
                duration=int(per_ms), loop=0, optimize=False, disposal=2)


def _ffmpeg_exe():
    """The ffmpeg binary, or "" -- imageio_ffmpeg ships one, and a system
    install answers just as well. Probed rather than assumed so the menu can
    say what is missing instead of failing at the end of an encode."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                                        # noqa: BLE001
        pass
    import shutil
    return shutil.which("ffmpeg") or ""


def _write_mp4(imgs, path, per_ms, exe):
    """The loop as H.264, fed to ffmpeg on a pipe.

    Piped rather than written out as a folder of PNGs first: a 96-frame loop
    at full sector size is most of a gigabyte on disk for a file that is
    about to be a few megabytes, and the temp directory is not the reader's
    to spend.

    Dimensions are forced EVEN -- yuv420p halves both axes for chroma, and
    an odd width makes libx264 refuse the stream outright.

    `imgs` is any ITERABLE of QImage, walked once: the save hands in a
    generator that renders a frame at a time, so a 96-frame loop is never
    more than one rendered frame in memory on its way to the pipe. The
    first frame is pulled off the front to size the stream and then put
    back at the head of the walk."""
    import subprocess
    from itertools import chain
    src = iter(imgs)
    first = next(src, None)
    if first is None:
        raise RuntimeError("no frames to encode")
    a0 = _qimage_to_array(first)
    h, w = a0.shape[0] & ~1, a0.shape[1] & ~1
    fps = max(1.0, min(60.0, 1000.0 / max(1, int(per_ms))))
    cmd = [exe, "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{w}x{h}", "-r", f"{fps:.3f}", "-i", "-",
           "-an", "-vcodec", "libx264", "-preset", "veryfast",
           "-crf", "18", "-pix_fmt", "yuv420p", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    try:
        for q in chain((first,), src):
            arr = _qimage_to_array(q)
            if arr.shape[0] < h or arr.shape[1] < w:
                continue          # a frame off a different grid; skip it
            proc.stdin.write(arr[:h, :w, :].tobytes())
    finally:
        try:
            proc.stdin.close()
        except Exception:                                    # noqa: BLE001
            pass
    err = proc.stderr.read().decode("utf-8", "replace")
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(err.strip()[:300] or "ffmpeg failed")


def _anim_frame_ts(frame):
    """The slot timestamp of one player frame, or "".

    Read off the DATA BAR tuple (ident, valid, res) the fetch builds, which
    is the only part of a frame that names its moment without being parsed
    back out of prose -- the caption grows notes ("night side", "+ 12 GLM
    flashes", "loading the loop… 12/48") and would not compare equal to
    itself across a rebuild."""
    if not isinstance(frame, tuple) or len(frame) < 3:
        return ""
    strip = frame[2]
    if isinstance(strip, (tuple, list)) and len(strip) >= 2:
        return str(strip[1] or "")
    return ""


class _ImagerySignals(QObject):
    """Carries an off-thread map-imagery fetch back to the GUI thread.
    Payload: (list of (MapPanel, QImage), caption, token) -- QImage is safe to
    build off-thread, QPixmap is not, so the drape itself happens in the slot."""
    ready = pyqtSignal(object, str, int)
    # A word about a fetch still running, on the same token so a superseded
    # one cannot talk over its replacement. Separate from `ready` because it
    # carries NO frames: emitting a progress note through ready would have
    # _on_imagery_ready adopt it as the animation and throw the loop away.
    note = pyqtSignal(str, int)


class _ValueSignals(QObject):
    """Carries the numbers behind one frame (see _MapImageryMixin._value_plane)
    back to the GUI thread: (key, (counts, measured) or None)."""
    ready = pyqtSignal(object, object)


class _MapImageryMixin:
    """Draws the live imagery AS the map instead of beside it.

    The original COD-style split put an empty basemap on the left to pick on
    and a thumbnail of what the instrument sees right now in a column at the
    right. That shows the same sky twice at two sizes, and the half you have to
    aim at is the one with no weather on it. Here the fetched imagery is warped
    into each MapPanel's own extent and drawn between the basemap and the
    sector boxes, so hovering a box means hovering the actual storm; all that
    is left of the preview column is the caption line under the map.

    ONE fetch per map (per bird and product for satellite) — never per hover.
    SLIDER, EUMETView and RainViewer are all shared public services and
    RainViewer 429s past a published ceiling, so imagery cannot follow the
    cursor: the old hover preview cost a debounce, a crop and a cold cartopy
    render per box, and quietly gave up on any sector past its fetch cap.
    Zooming in therefore upscales what was fetched rather than re-fetching.
    """

    _side_elide_px = 186     # the side list keeps its own narrow column here
    # Imagery older than this is refetched on re-show. Matched to the reload
    # tick below rather than left at the full disk's 10 minutes: a map that
    # comes back on screen holding a frame the CONUS scan has already replaced
    # is exactly the case this is here to catch.
    _STALE_S = 300.0
    # Auto-reload cadence, set to the fastest thing on the map: GOES posts a
    # new image every 5 minutes. The slower feeds (Himawari and MTG-I at 10,
    # MSG/IODC at 15, RainViewer about the same) are polled on the same tick
    # and simply re-serve the slot they already had until their next scan
    # lands -- the tiles come back off _slider_tiles, so an unchanged slot
    # costs a timestamp query rather than a download.
    _AUTO_REFRESH_S = 300.0
    _AUTO_MIN_GAP_S = 60.0   # a fetch that started this recently is new enough
    # Frames already fetched this session, so stepping the Product combo back
    # to something you just looked at (or back into a region you just left) is
    # instant instead of another round trip. Bounded in BYTES rather than
    # entries because the entries are whole warped rasters and their size is
    # the panel's, not a constant: ~5 MB on a CONUS-width map and up to 10 at
    # the 2.4 Mpx warp ceiling, so a count would mean 20 MB on one map and 60
    # on another. They expire at _STALE_S like everything else.
    _IMG_CACHE_BYTES = 32 << 20
    # How long a product change waits before it actually fetches. Arrowing or
    # scrolling through the menu walks every entry on the way past, and each
    # step would otherwise be its own block of tiles off a shared public
    # service. A superseded build now stops at its next frame or tile block
    # (see _start_imagery), but whatever it had already put on the wire by
    # then still ran; waiting for the menu to settle means it never starts.
    _DEBOUNCE_MS = 300
    # How often a still-arriving loop redraws. Every landed frame would be
    # 48 full drapes of a growing list -- the panel would spend the fetch
    # repainting instead of fetching, and the picture would flicker. Half a
    # second is faster than a reader can notice a gap and slow enough that
    # the drape is a rounding error against the network wait.
    _PARTIAL_EMIT_S = 0.5

    def _gate(self, name, thunk):
        """Run a live fetch now. The embedded panels override this to defer
        until first show — a dialog is only built when it's about to appear."""
        thunk()

    def _update_colorbar(self):
        """Default: no legend. SatSectorMapDialog overrides this -- its flat
        channels (IR, WV, …) have one FrostByte scale to show, via
        _flat_colorbar_spec; RadarMapDialog has no such per-code scale and
        keeps this no-op."""
        strip = getattr(self, "colorbar_strip", None)
        if strip is not None:
            strip.clear()

    # -- the legend's hover marker --------------------------------------------
    # Whatever the cursor rests on, the legend's marker stands at its value
    # (_ColorbarStrip.set_marker). What that value IS belongs to the drape --
    # a temperature out of the counts behind a thermal frame, a relative
    # brightness off a visible one, a dBZ bin off a radar one -- so each
    # dialog answers _hover_value_at; the cursor, the pixel under it and the
    # numbers behind a frame are shared here.
    #
    # The counts are FETCHED FOR THE FRAME ON SCREEN, the first time the
    # cursor asks, off the same cached tiles the frame was drawn from
    # (fetch_map_values); a paused frame answers within a moment of the first
    # hover. While the cursor stays on the map the rest of the loop is filled
    # in behind it, nearest frames first, so the marker keeps up with the
    # animation too. Held in BYTES, like the frame cache: the planes are the
    # size of the raster.
    _VALUE_PLANES_BYTES = 128 << 20
    _VALUE_MISS_RETRY_S = 30.0

    def _hover_value_update(self, scene_pos):
        """The cursor is at `scene_pos` on the map (None: it left)."""
        self._hover_at = scene_pos
        self._hover_value_show()

    def _hover_value_show(self):
        """Set the legend's marker for wherever the cursor last was. Never
        fatal -- it runs on every mouse move."""
        strip = getattr(self, "colorbar_strip", None)
        if strip is None:
            return
        got = None
        pos = getattr(self, "_hover_at", None)
        try:
            if pos is not None and strip.has_bar():
                got = self._hover_value_at(pos)
        except RuntimeError:
            got = None                  # a panel went with a scene.clear()
        except Exception as e:                                 # noqa: BLE001
            print(f"[sector_map] hover value unavailable "
                  f"({type(e).__name__}: {e})", file=sys.stderr)
            got = None
        try:
            if got is None:
                strip.clear_marker()
            else:
                strip.set_marker(*got)
        except RuntimeError:
            pass                        # the strip went with the dialog

    def _hover_value_at(self, scene_pos):
        """(value, text) for the legend's marker at `scene_pos`, or None.
        No drape of this dialog's has a scale unless it says so."""
        return None

    def _hover_pixel(self, scene_pos):
        """(panel, qimg, ix, iy): the drape pixel under `scene_pos`, off the
        frame itself rather than the smoothed pixmap on screen, or None."""
        for panel in reversed(list(getattr(self, "_live_map_panels", ()))):
            if getattr(panel, "_cancelled", False):
                continue
            qimg = getattr(panel, "_img_qimg", None)
            if qimg is None or qimg.isNull():
                continue
            if not panel.scene_rect().contains(scene_pos):
                continue
            w, h = qimg.width(), qimg.height()
            fx = (scene_pos.x() - panel.x0) / float(panel.width)
            fy = (scene_pos.y() - panel.y0) / float(panel.height)
            ix = min(w - 1, max(0, int(fx * w)))
            iy = min(h - 1, max(0, int(fy * h)))
            return panel, qimg, ix, iy
        return None

    def _shown_frame_ts(self):
        """The slot stamp of the frame on screen, or ""."""
        frames = getattr(self, "_anim_frames", None) or []
        idx = getattr(self, "_anim_idx", 0)
        if not (0 <= idx < len(frames)):
            return ""
        return _anim_frame_ts(frames[idx])

    def _value_plane(self, panel, qimg, ts):
        """(counts, measured) behind the frame `qimg` stamped `ts`, or None
        while it is being fetched (the marker waits) or when there are none.
        Asking is what starts the fetch."""
        want = getattr(self, "_img_want", None)
        if not want or not ts:
            return None
        key = (want, ts, qimg.width(), qimg.height())
        planes = self.__dict__.setdefault("_vplanes", OrderedDict())
        hit = planes.get(key)
        if hit is not None:
            planes.move_to_end(key)
            if hit[0] is None:          # a miss: ask again only once it is old
                if time.monotonic() - hit[1] < self._VALUE_MISS_RETRY_S:
                    return None
                planes.pop(key, None)
            else:
                return hit
        self._value_request(key, list(panel.extent))
        return None

    def _value_request(self, key, extent):
        """Queue the counts for `key`; one worker, the newest ask first."""
        if not hasattr(self, "_vsig"):
            self._vsig = _ValueSignals()
            self._vsig.ready.connect(self._on_value_plane)
            self._vlock = threading.Lock()
            self._vnext = None
            self._vbusy = None
        with self._vlock:
            if self._vbusy == key:
                return                  # already on its way
            self._vnext = (key, extent)
            if self._vbusy is not None:
                return                  # the running worker takes it next
            self._vbusy = key
        threading.Thread(target=self._value_worker, daemon=True).start()

    def _value_worker(self):
        while True:
            with self._vlock:
                job, self._vnext = self._vnext, None
                self._vbusy = job[0] if job is not None else None
            if job is None:
                return
            key, extent = job
            want, ts, w, h = key

            def _wanted(want=want):
                return (getattr(self, "_alive", True)
                        and getattr(self, "_img_want", None) == want)

            plane = None
            if _wanted():
                try:
                    plane = fetch_map_values(list(want[0]), extent, w, h,
                                             want[2], ts, keep_going=_wanted)
                except Exception as e:                         # noqa: BLE001
                    if sys.is_finalizing():
                        return
                    print(f"[sector_map] values for the hover marker "
                          f"unavailable ({type(e).__name__}: {e})",
                          file=sys.stderr)
            try:
                self._vsig.ready.emit(key, plane)
            except Exception:                                  # noqa: BLE001
                return                  # the dialog went away

    def _on_value_plane(self, key, plane):
        planes = self.__dict__.setdefault("_vplanes", OrderedDict())
        want = getattr(self, "_img_want", None)
        for k in [k for k in planes if k[0] != want]:
            planes.pop(k, None)         # another product's numbers: done with
        if key[0] != want:
            return
        planes[key] = ((None, time.monotonic()) if plane is None
                       else (plane[0], plane[1]))
        planes.move_to_end(key)
        total = sum(v[0].nbytes + v[1].nbytes for v in planes.values()
                    if v[0] is not None)
        while total > self._VALUE_PLANES_BYTES and len(planes) > 1:
            _k, v = planes.popitem(last=False)
            if v[0] is not None:
                total -= v[0].nbytes + v[1].nbytes
        self._hover_value_show()
        if plane is not None:
            self._value_warm_next()

    def _value_warm_next(self):
        """While the cursor is on the map, fetch the next frame of the loop
        that has no numbers yet -- nearest the one on screen first -- as long
        as the budget holds them."""
        if getattr(self, "_hover_at", None) is None:
            return
        panel = getattr(self, "_geo_panel", None)
        want = getattr(self, "_img_want", None)
        frames = getattr(self, "_anim_frames", None) or []
        planes = getattr(self, "_vplanes", {})
        if panel is None or not want or len(frames) < 2:
            return
        held = sum(v[0].nbytes + v[1].nbytes for v in planes.values()
                   if v[0] is not None)
        idx = getattr(self, "_anim_idx", 0)
        for i in sorted(range(len(frames)), key=lambda i: abs(i - idx)):
            fr = frames[i]
            ts = _anim_frame_ts(fr)
            qimg = next((q for p, q in (fr[0] if isinstance(fr, tuple)
                                        and fr else []) or []
                         if p is panel and q is not None), None)
            if not ts or qimg is None:
                continue
            key = (want, ts, qimg.width(), qimg.height())
            if key in planes:
                continue
            if held + 2 * qimg.width() * qimg.height() > self._VALUE_PLANES_BYTES:
                return
            self._value_request(key, list(panel.extent))
            return

    def _imagery_init(self):
        """Idempotent, and called lazily: the dialog __init__ this mixin rides
        on already kicks off a fetch (via _rebuild), so there is no window in
        which to run a normal init before the first _start_imagery."""
        if getattr(self, "_img_sig", None) is not None:
            return
        self._img_sig = _ImagerySignals()
        self._img_sig.ready.connect(self._on_imagery_ready)
        self._img_sig.note.connect(self._on_imagery_note)
        self._img_token = 0
        self._img_want = None      # what the draped imagery currently shows
        self._img_cache = OrderedDict()   # want -> (QImage, caption, monotonic)
        self._img_cache_lock = threading.Lock()   # filled on the fetch thread
        self._img_pending = None   # the fetch _debounce_timer is holding back
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(int(self._AUTO_REFRESH_S * 1000))
        self._auto_timer.timeout.connect(self._auto_refresh)
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._fire_pending)

        # Media player animation controls
        self._anim_timer = QTimer(self)
        # The bar's own default, so the number on screen and the speed the
        # frames actually go past at agree before anybody touches either.
        self._anim_timer.setInterval(
            MapPlayerControls.interval_for_fps(MapPlayerControls._DEFAULT_FPS))
        self._anim_timer.timeout.connect(self._anim_step)
        self._anim_frames = []               # list of (pairs, caption)
        self._anim_idx = 0
        self._anim_dir = 1                   # 1 or -1 for rocker mode
        self._resume_play = False            # playback to restore after a fetch
        self._num_frames = 12                # default playable frames count (6, 12, 24, 48, 96)
        self._anim_stride = 1                # default interval stride (1 for all, 2, 4, 6, 12)
        bar = getattr(self, "player_bar", None)
        if bar is not None:
            bar.sig_play_toggled.connect(self._on_player_play_toggled)
            bar.sig_frame_changed.connect(self._on_player_frame_changed)
            bar.sig_speed_changed.connect(self._on_player_speed_changed)
            bar.sig_fps_changed.connect(self._on_player_fps_changed)
            bar.sig_frames_count_changed.connect(self._on_player_frames_count_changed)
            bar.sig_stride_changed.connect(self._on_player_stride_changed)
            bar.sig_save_requested.connect(self._on_player_save_requested)

    # -- auto-reload -------------------------------------------------------
    # The map used to sit at whatever frame it fetched when you opened the tab:
    # leave it up for an hour and the terminator never moved. It now refetches
    # on its own while it is on screen, and only while it is on screen -- a
    # hidden tab costs nothing, which is the same rule the first fetch follows.
    def showEvent(self, ev):
        super().showEvent(ev)
        self._imagery_init()
        self._auto_timer.start()

    def hideEvent(self, ev):
        t = getattr(self, "_auto_timer", None)
        if t is not None:
            t.stop()
        super().hideEvent(ev)

    def _auto_refresh(self):
        if not self.isVisible():
            return                 # belt and braces; hideEvent stops the timer
        if (time.monotonic() - getattr(self, "_last_preview_at", 0.0)
                < self._AUTO_MIN_GAP_S):
            return                 # the last fetch is new enough
        # NOT WHILE THE LAST ONE IS STILL BUILDING. The gap above is measured
        # from when a fetch STARTED, and a 96-frame East+West Sandwich takes
        # longer than this tick: measured at over two minutes for 48 frames
        # (see fetch_map_imagery_loop_multi). A tick that lands on it used to
        # start a second build beside it; now that a new build cancels the
        # one before it (_start_imagery), it would throw that loop away and
        # start over, every five minutes, and never finish. The build in
        # flight is already fetching the newest scans, so it IS the refresh.
        flight = getattr(self, "_img_flight", None)
        if (flight is not None and flight[1].is_alive()
                and flight[0] == getattr(self, "_img_token", None)):
            return
        # The whole point of the tick is a NEWER frame, so nothing cached
        # survives it -- at the 5-minute tick a GOES entry is a full scan
        # cycle old, and a slower bird's re-fetch lands back on the slot it
        # already had off the tile cache.
        self._imagery_init()
        with self._img_cache_lock:
            self._img_cache.clear()
        self._refresh_imagery(force=True)

    # -- already-fetched frames --------------------------------------------
    def _cache_frame(self, key, qimg, caption, bar=None):
        """Remember a landed frame. Called ON THE FETCH THREAD (QImage is safe
        to build and hold off the GUI thread; only QPixmap is not) — so it
        never runs _imagery_init, whose QTimers belong to the GUI thread. The
        only way here is through _start_imagery, which has already run it."""
        if key is None or qimg is None \
                or getattr(self, "_img_cache", None) is None:
            return
        try:
            nbytes = int(qimg.sizeInBytes())
        except Exception:
            return                       # can't budget it, don't hold it
        with self._img_cache_lock:
            self._img_cache[key] = (qimg, caption, time.monotonic(), nbytes,
                                    bar)
            self._img_cache.move_to_end(key)
            total = sum(e[3] for e in self._img_cache.values())
            while total > self._IMG_CACHE_BYTES and len(self._img_cache) > 1:
                total -= self._img_cache.popitem(last=False)[1][3]

    def _cached_frame(self, key):
        """(QImage, caption, data bar) for `key` if one landed recently, else
        None. The bar rides the cache so the bridge frame -- the still put up
        while the loop refetches -- keeps naming what it is, rather than
        flashing a bare map foot on every product change."""
        if key is None:
            return None
        self._imagery_init()       # the first _refresh_imagery beats the init
        with self._img_cache_lock:
            hit = self._img_cache.get(key)
            if hit is None:
                return None
            if time.monotonic() - hit[2] > self._STALE_S:
                del self._img_cache[key]
                return None
            self._img_cache.move_to_end(key)
            return hit[0], hit[1], (hit[4] if len(hit) > 4 else None)

    # -- the loop already on screen ----------------------------------------
    # THE CHEAPEST FRAME IS THE ONE WE ARE ALREADY HOLDING.
    #
    # The five-minute tick exists to pick up ONE new scan. What it used to
    # cost was the whole loop: the cache pass read all 48 slots back off
    # disk, decoded them, warped them onto the panel's grid and built 48
    # fresh QImages -- to hand 47 of them back looking exactly as they
    # already did on screen. Measured on a 48-frame drilled-in sector that
    # is tens of seconds of CPU and a second full set of images, every five
    # minutes, for one frame's worth of new sky.
    #
    # So the finished frames are BANKED as they are drawn, and the next
    # build starts from them: they go straight back up (no disk, no warp),
    # and the live fetch is handed them as `reuse` so the only slot it goes
    # out for is the one that is actually new. The radar map has kept its
    # loop this way for a while -- see _mrms_loop's `prior`; this is the
    # same bargain on the satellite side, where the frames are dearer.
    #
    # Keyed by everything that decides what a frame LOOKS like -- bird,
    # product, extent, overlays, the raster the loop was warped onto and the
    # panel it was drawn for. Anything else and the bank is dropped rather
    # than adapted: a frame at the wrong zoom is not a saving.
    def _bank_loop(self, key, frames):
        """Keep `frames` ({slot: (reuse tuple, built frame)}) under `key`.

        Called ON THE FETCH THREAD at the end of a build, like _cache_frame,
        and holding the very objects the player is about to be handed -- so
        the bank costs references, not pictures.
        """
        self._loop_bank = (key, frames) if frames else None

    def _banked_loop(self, key):
        """The banked frames for `key`, or {} -- and a bank for anything
        else is DROPPED here rather than left to rot.

        A build that reframes or changes product is exactly when the old
        loop stops being worth holding, and it is also the moment its
        replacement is about to be built: keeping both would double the
        panel's peak for a set of frames nothing will ask for again.
        """
        bank = getattr(self, "_loop_bank", None)
        if bank is None:
            return {}
        if bank[0] != key:
            self._loop_bank = None
            return {}
        return bank[1]

    def _drape_cached(self, pairs, caption, bar=None):
        """Put a cached frame up now, superseding anything still in flight.
        Routed through _gate like a fetch, so a hidden panel still queues it
        (latest wins) rather than painting behind the user's back."""
        self._imagery_init()
        self._cancel_pending()

        def _go():
            self._img_token += 1
            self._on_imagery_ready([(pairs, caption, bar)], "",
                                   self._img_token)
        self._gate("imagery", _go)

    # -- bridge drape: weather on the map while the new frame is fetched ----
    # Reframing the map (into a region, into a drilled-in sector) used to blank
    # it for as long as the fetch took -- a few seconds warm, half a minute cold
    # on a 24-frame loop -- and for a click that means "show me that zone" a
    # blank map reads as the click having broken something. So the frame that
    # was on screen bridges the gap: one QImage crop of the ground the new frame
    # covers, at the old frame's resolution, replaced the moment the sharp loop
    # lands. It is a stand-in, and the caption says so.
    def _capture_bridge(self):
        """Remember the frame on screen. Called from the rebuild, BEFORE
        scene.clear() takes the panels (and their drapes) away."""
        self._bridge = None
        frames = getattr(self, "_anim_frames", None)
        idx = getattr(self, "_anim_idx", 0)
        if not frames or not (0 <= idx < len(frames)):
            return
        frame = frames[idx]
        if not isinstance(frame, tuple) or not frame:
            return
        cap = frame[1] if len(frame) > 1 else ""
        strip = frame[2] if len(frame) > 2 else None
        host = getattr(self, "_geo_panel", None) or getattr(self, "_main", None)
        for panel, qimg in (frame[0] or []):
            if panel is host and qimg is not None:
                self._bridge = (self._bridge_identity(), list(panel.extent),
                                qimg, cap, strip)
                return

    def _bridge_identity(self):
        """What the remembered frame IS (bird, product…) — a rebuild that
        changed it must not drape the old imagery under the new one's name."""
        return ()

    def _drape_bridge(self, panel):
        """Put the remembered frame's crop of `panel`'s extent up now, and say
        in the caption that the real one is still coming. Returns whether it
        draped anything."""
        b, self._bridge = getattr(self, "_bridge", None), None
        if not b or panel is None or getattr(panel, "_cancelled", False):
            return False
        # A cache hit beat us to it (backing into a frame visited minutes ago):
        # that drape is the real thing at full resolution, not a stand-in.
        if getattr(panel, "_img_qimg", None) is not None:
            return False
        ident, src, qimg, cap, strip = b
        if ident != self._bridge_identity():
            return False
        e = list(panel.extent)
        if _box_frac_inside(e, src) < 0.999:
            return False              # the new frame reaches past what we hold
        sw, sh = qimg.width(), qimg.height()
        if sw < 8 or sh < 8:
            return False
        fx = sw / max(1e-9, src[1] - src[0])
        fy = sh / max(1e-9, src[3] - src[2])
        crop = qimg.copy(QRect(int(round((e[0] - src[0]) * fx)),
                               int(round((src[3] - e[3]) * fy)),
                               max(1, int(round((e[1] - e[0]) * fx))),
                               max(1, int(round((e[3] - e[2]) * fy)))))
        if crop.isNull():
            return False
        # set_imagery scales it to the panel's own grid (smoothly), so a crop
        # that is now a third of the pixels the frame wants is soft rather than
        # blocky -- which is the right way for a stand-in to look.
        panel.set_imagery(crop)
        if strip:
            panel.set_databar(*strip)
        if cap:
            self._set_caption(base=f"{cap}  ·  refetching at this zoom…")
        return True

    def _cancel_pending(self):
        """Drop a settling fetch that a newer request has overtaken. Without
        this its closure would land minutes later holding a superseded product
        (and a rebuilt panel), and rewrite the caption from under the map."""
        self._img_pending = None
        t = getattr(self, "_debounce_timer", None)
        if t is not None:
            t.stop()
        # Playback pauses over the gap -- the frames it is stepping through are
        # about to be replaced -- but the INTENT survives it. Every fetch comes
        # through here, the ten-minute auto-reload included, and an animation
        # that stops itself while you are watching it reads as a crash. See
        # _on_imagery_ready, which starts it again once the new loop lands.
        at = getattr(self, "_anim_timer", None)
        bar = getattr(self, "player_bar", None)
        if bar is not None and getattr(bar, "_playing", False):
            self._resume_play = True
        if at is not None:
            at.stop()
        if bar is not None:
            bar.set_playing(False)

    # -- animation player handlers -----------------------------------------
    # The caption's note line has two independent authors (see _set_caption):
    # this one and the selection. Naming the string lets the arming note be
    # taken back without stepping on a note the selection put there -- e.g.
    # "this floater has no box", which is still true after the loop lands.
    _ARMED_NOTE = "▶ armed — playing as soon as the loop lands."

    def _on_player_play_toggled(self, playing):
        """▶ / ❚❚.

        PRESSED BEFORE THE LOOP HAS LANDED, IT ARMS. The panel drapes a
        single still first and fetches the animation behind it (see
        _refresh_imagery), so for the first stretch after a pick there is
        exactly one frame. The old test here was `_anim_frames` truthy,
        which a one-frame list satisfies -- so ▶ started the timer, every
        tick stepped (idx + stride) % 1 back to the same frame, and the
        button sat there reading ❚❚ over a picture that never moved.
        Evan: "clicking play here, it doesn't work immediately. it takes a
        while for it to work and nothing is going on in the terminal
        either." It was not slow to react; it had already reacted, to
        nothing.

        So a press with no loop yet sets the same _resume_play latch a
        fetch-interrupted playback uses, and _on_imagery_ready starts the
        animation the moment real frames arrive. Pressing again before
        that disarms it, because a button that cannot be un-pressed is its
        own bug."""
        frames = getattr(self, "_anim_frames", None) or []
        if not playing:
            if self._resume_play and \
                    getattr(self, "_cap_note", "") == self._ARMED_NOTE:
                self._set_caption(note="")
            self._resume_play = False       # cancels an armed play too
            self._anim_timer.stop()
            return
        if len(frames) > 1:
            self._anim_timer.start()
            return
        # Nothing to run yet: arm, and say so where the reader is looking.
        self._resume_play = True
        self._anim_timer.stop()
        # The note slot has one line and two authors. The SELECTION's note
        # ("this floater has no box") outranks this one -- it explains why
        # there may be nothing to play at all -- so the arming message only
        # takes the slot when it is free. The base line is saying "loading
        # the loop… n/m" either way, which is the part that answers "is
        # anything happening".
        if not getattr(self, "_cap_note", ""):
            self._set_caption(note=self._ARMED_NOTE)

    def _on_player_frame_changed(self, idx):
        frames = getattr(self, "_anim_frames", None)
        if not frames:
            return
        idx = max(0, min(len(frames) - 1, idx))
        self._anim_idx = idx
        self._show_anim_frame(idx)

    def _on_player_speed_changed(self, interval_ms):
        self._anim_timer.setInterval(interval_ms)

    def _on_player_fps_changed(self, fps):
        """The bar's − / + moved. Tell whoever else is showing this setting.

        The Satellite & Radar tab keeps the same speed on its rail and on the
        globe (see WeatherLauncherApp._set_satrad_loop), and it is ONE setting
        -- so a nudge on the player bar has to move all three and be written
        down, or the rail would sit there reading 10 under a loop playing at
        4. The owner hands the callback over when it embeds the panel; a
        standalone picker has nobody to tell and does not set one.

        It comes back through set_loop_shape, which only shows the number --
        no signal, so this cannot feed itself.
        """
        cb = getattr(self, "loop_fps_cb", None)
        if cb is None:
            return
        try:
            cb(int(fps))
        except Exception as e:                               # noqa: BLE001
            print(f"[sector_map] loop speed not taken by the owner: "
                  f"{type(e).__name__}: {e}", file=sys.stderr)

    def _on_player_frames_count_changed(self, count):
        # Debounced like the product combo, and for the same reason only more
        # so: every step of this one is a whole loop off a shared public
        # service, and 12 -> 24 -> 48 on the way to 96 would fetch 84 frames
        # nobody asked to see.
        self._num_frames = count
        self._refresh_imagery(force=True, debounce_ms=self._DEBOUNCE_MS)

    def _on_player_stride_changed(self, stride):
        self._anim_stride = stride

    # -- somebody else's dials ----------------------------------------------
    def set_loop_shape(self, frames=None, stride=None, fps=None):
        """Take the loop's depth, interval and speed from outside this pane.

        The Satellite & Radar tab keeps one set of loop dials on its rail,
        because the flat map and the globe take turns fronting the same slot
        and a dial that vanishes with its instrument is a dial you cannot
        trust. This is the flat map's end of that: the rail moves, both
        instruments hear about it.

        DEPTH IS THE ONLY ONE THAT COSTS ANYTHING. Interval and speed change
        how the frames already held are played, so they land instantly;
        depth changes what the bundle has to CONTAIN, so it buys a fetch --
        and only for a panel somebody can see. A hidden one records the ask
        and settles it on its next show, which is the same deal showEvent
        already makes with a stale loop.
        """
        self._imagery_init()
        bar = getattr(self, "player_bar", None)
        interval = None
        if fps is not None:
            interval = max(20, int(round(1000.0 / max(1, min(60, int(fps))))))
            self._anim_timer.setInterval(interval)
        if stride is not None:
            self._anim_stride = max(1, int(stride))
        if bar is not None:
            bar.set_loop_shape(frames=frames, stride=stride,
                               interval_ms=interval)
        if frames is None or int(frames) == int(self._num_frames):
            return
        self._num_frames = int(frames)
        if self.isVisible():
            self._refresh_imagery(force=True, debounce_ms=self._DEBOUNCE_MS)
        else:
            # Deeper than what is held: the next show has to go get it, and
            # staleness alone would not notice for five minutes.
            self._loop_dirty = True

    # -- taking it with you ------------------------------------------------
    def _save_stem(self):
        """A filename that says what the picture IS, without punctuation a
        filesystem will argue about: bird, product and the frame's own slot
        time, which is the only part that makes two saves of the same view
        different files."""
        bits = []
        try:
            bits.append(self.bird_combo.currentText())
        except Exception:                                    # noqa: BLE001
            pass
        try:
            bits.append(preview_product_label(
                self._imagery_ids_for_bird(bits[0])[0], self._product_code))
        except Exception:                                    # noqa: BLE001
            pass
        frames = getattr(self, "_anim_frames", None) or []
        idx = min(getattr(self, "_anim_idx", 0), max(0, len(frames) - 1))
        ts = _anim_frame_ts(frames[idx]) if frames else ""
        bits.append(ts or time.strftime("%Y%m%d%H%M"))
        stem = "_".join(b for b in bits if b)
        keep = []
        for ch in stem:
            keep.append(ch if (ch.isalnum() or ch in "-_") else
                        ("_" if ch in " ·/\\:" else ""))
        return "".join(keep).strip("_") or "sector_map"

    def _frame_images(self):
        """The player's frames, oldest first -- the MAIN map's image from
        each. A frame carries one pair per panel (the radar insets ride
        along); the first is the map this window is about.

        The FALLBACK for the save (see _render_panel), for the one case that
        cannot render the scene: a rebuild has taken the panels, so there is
        no rectangle left that matches the frames the player is still
        holding. It used to hand back the bare drape -- a picture of weather
        with no bird, no channel, no minute and no mark on it, which is
        exactly what the save was changed to stop writing. The identity is
        painted into the raster instead (stamp_frame_furniture). The degrees
        are the one thing it still cannot have: they are laid out against a
        panel's extent, and the extent is what has gone.

        A COPY every time -- the player is still showing these.
        """
        out = []
        for fr in (getattr(self, "_anim_frames", None) or []):
            pairs = fr[0] if isinstance(fr, tuple) else None
            if not pairs:
                continue
            img = pairs[0][1] if isinstance(pairs[0], tuple) else None
            if img is None or img.isNull():
                continue
            strip = fr[2] if len(fr) > 2 else None
            line = _databar_line(*strip) if strip else ""
            out.append(self._stamp_legend(stamp_frame_furniture(img, line)))
        return out

    # -- what a saved frame is made of -------------------------------------
    # A SAVED FRAME IS THE FRAME ON THE SCREEN, FURNITURE AND ALL.
    #
    # The drape alone is a picture of weather with nothing to read it by:
    # no bird, no channel, no minute, and no degrees down the margins. That
    # is fine while it is on the screen, where the data bar and the
    # graticule are scene items drawn OVER it and the caption line sits
    # under the pane -- and it was exactly what left the building, because
    # the save reached past all of that for the QImage the fetch handed in.
    # A loop mailed to somebody else arrived as an anonymous animation of
    # clouds.
    #
    # So the save renders the SCENE instead, through the panel's own
    # rectangle: basemap, drape, geography, graticule, data bar, in one
    # pass, at the panel's native pixel grid (which is the grid the drape
    # was fetched on, so nothing is resampled to get here). The furniture is
    # vector, so it comes out crisper than burning it into the raster would
    # have -- the degrees and the bar's monospace line are drawn at write
    # size, not scaled up from the screen.
    #
    # What does NOT ride along is the aiming furniture: the sector boxes and
    # the meso footprints are how you PICK a view, not part of the view, and
    # they are already hidden on screen whenever the cursor is off the map.
    def _aiming_items(self):
        """The pick furniture currently up, hidden for the length of a save."""
        try:
            items = self.scene.items()
        except (RuntimeError, AttributeError):
            return []
        hideable = getattr(self, "_HOVER_HIDEABLE", ())
        out = []
        for it in items:
            try:
                if isinstance(it, hideable) and it.isVisible():
                    it.setVisible(False)
                    out.append(it)
            except RuntimeError:
                continue                # torn down by a rebuild mid-walk
        return out

    # The ceiling the drape itself is fetched under (fetch_slider_map), so a
    # render past it buys sharper furniture over the same imagery -- and a
    # deep loop is this many pixels a frame, held all at once on the way
    # into a GIF.
    _SAVE_MAX_PX = 2_400_000

    # How big the stamped key is against the frame it goes on, and how far
    # it sits off the edge. The divisor is the height a 1.0 scale suits, so
    # a screen-sized frame gets the legend at screen size and a 2400 px
    # export gets one drawn for 2400 px.
    _SAVE_LEGEND_DIV = 760.0
    _SAVE_LEGEND_MAX_SCALE = 3.2
    _SAVE_LEGEND_PAD = 14.0

    def _stamp_legend(self, img):
        """Put the legend on a frame on its way out of the building.

        A SAVED FRAME IS THE FRAME ON THE SCREEN, FURNITURE AND ALL (see
        _render_panel): the key is READING furniture, like the graticule and
        the data bar, not the aiming furniture that is deliberately left
        out. A colored map mailed to somebody with no scale beside it is
        the same anonymous picture that comment is about.

        Over the imagery on its own plate rather than in a margin, because
        the frame has to keep the pixel grid it was fetched on -- the loop
        writers hold one size across every frame, and widening the raster
        for a legend would be a second thing that can disagree with it.

        Never fatal: a frame that cannot be captioned is still the frame."""
        strip = getattr(self, "colorbar_strip", None)
        if img is None or strip is None or not strip.has_key():
            return img
        try:
            pad = self._SAVE_LEGEND_PAD
            scale = max(1.0, min(self._SAVE_LEGEND_MAX_SCALE,
                                 img.height() / self._SAVE_LEGEND_DIV))
            for _ in range(5):
                w_px, h_px = strip.natural_size(scale)
                if h_px <= img.height() - 2 * pad * scale or scale <= 0.45:
                    break
                scale *= 0.8
            if w_px >= img.width() or h_px >= img.height():
                return img
            plate = QRectF(img.width() - w_px - pad * scale,
                           (img.height() - h_px) / 2.0, w_px, h_px)
            p = QPainter(img)
            try:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
                back = QColor(PAL["bg"])
                back.setAlpha(214)      # legible over cloud top AND night ocean
                p.setBrush(QBrush(back))
                p.setPen(QPen(QColor(PAL["border"])))
                p.drawRoundedRect(plate, 5 * scale, 5 * scale)
                p.setBrush(Qt.BrushStyle.NoBrush)
                strip.paint_into(p, plate, scale)
            finally:
                p.end()
        except Exception as e:                                 # noqa: BLE001
            print("[sector_map] legend stamp failed:", e, file=sys.stderr)
        return img

    def _render_panel(self, panel):
        """`panel`'s own rectangle as a QImage, everything in it.

        1:1 with the panel's pixel grid, which is the grid the drape was
        fetched on -- so the imagery is not resampled to get here -- down to
        _SAVE_MAX_PX, past which the panel is bigger than anything the fetch
        put in it.
        """
        w, h = int(panel.width), int(panel.height)
        if w < 2 or h < 2:
            return None
        if w * h > self._SAVE_MAX_PX:
            s = math.sqrt(float(self._SAVE_MAX_PX) / (w * h))
            w, h = max(2, int(w * s)), max(2, int(h * s))
        img = QImage(w, h, QImage.Format.Format_RGB32)
        if img.isNull():
            return None
        img.fill(QColor(PAL["m_ocean"]))
        hidden = self._aiming_items()
        p = QPainter(img)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            self.scene.render(p, QRectF(0, 0, w, h), panel.scene_rect(),
                              Qt.AspectRatioMode.IgnoreAspectRatio)
        finally:
            p.end()
            for it in hidden:
                try:
                    it.setVisible(True)
                except RuntimeError:
                    pass
        return self._stamp_legend(img)

    def _save_panel(self):
        """The map a save is about: the first panel the newest frame names,
        or None when there is nothing to render through."""
        for fr in reversed(getattr(self, "_anim_frames", None) or []):
            pairs = fr[0] if isinstance(fr, tuple) else None
            if pairs and isinstance(pairs[0], tuple):
                panel = pairs[0][0]
                if panel is not None and not getattr(panel, "_cancelled",
                                                     False):
                    return panel
        return None

    def _iter_save_images(self, panel, indices):
        """The frames at `indices`, in order, rendered ONE AT A TIME.

        A generator rather than a list because the render doubles what the
        player is already holding: 96 frames of a drilled-in sector is half
        a gigabyte of QImage, and the MP4 writer only ever needs the frame
        it is piping. The GIF writer still has to hold them all -- that is
        PIL's append_images, not this.

        The panels are left showing the last frame walked; the caller puts
        the reader's own frame back (see _on_player_save_requested).
        """
        frames = getattr(self, "_anim_frames", None) or []
        for i in indices:
            if 0 <= i < len(frames):
                self._paint_frame(frames[i])
                img = self._render_panel(panel)
                if img is not None:
                    yield img

    def _on_player_save_requested(self, kind):
        """⤓ — write the current frame, or the loop, where the reader says.

        Deliberately a FILE DIALOG rather than a silent drop into the output
        tree. The rest of the suite auto-saves what it renders because the
        render was the point; this button is the reader deciding to keep
        something they were already looking at, and where it goes is part of
        that decision. The dialog opens on the output tree anyway, so
        agreeing with the house scheme is one keypress.

        What gets written is the frame AS IT IS ON SCREEN -- graticule, data
        bar and all. See _render_panel for why, and for what is left out.
        """
        panel = self._save_panel()
        raw = None if panel is not None else self._frame_images()
        frames = getattr(self, "_anim_frames", None) or []
        keep = [i for i, fr in enumerate(frames)
                if isinstance(fr, tuple) and fr[0]
                and isinstance(fr[0][0], tuple)]
        total = len(raw) if raw is not None else len(keep)
        if not total:
            self._set_caption(note="Nothing to save yet — the map is still "
                                   "loading.")
            return
        at = int(getattr(self, "_anim_idx", 0))
        idx = keep.index(at) if at in keep else min(at, total - 1)
        try:
            import fb_paths
            start = fb_paths.output_dir("sector_map")
        except Exception:                                    # noqa: BLE001
            start = os.path.expanduser("~")
        stem = self._save_stem()

        def _images():
            """Every frame, in order, ready to write."""
            return iter(raw) if raw is not None \
                else self._iter_save_images(panel, keep)

        def _one(i):
            """Frame `i` alone, rendered the same way."""
            if raw is not None:
                return raw[i]
            self._paint_frame(frames[keep[i]])
            return self._render_panel(panel)

        # The walk paints every frame onto the live panels on its way past,
        # so whatever the reader was looking at goes back afterwards -- and
        # the player is held still while it happens, or a loop playing
        # through its own export would fight it for the panels.
        timer = getattr(self, "_anim_timer", None)
        was_playing = bool(timer is not None and timer.isActive())
        if was_playing:
            timer.stop()

        def _restore():
            if was_playing and timer is not None:
                timer.start()
            self._show_anim_frame(at)

        if kind == "frame":
            path, _f = QFileDialog.getSaveFileName(
                self, "Save this frame", os.path.join(start, stem + ".png"),
                "PNG image (*.png)")
            if not path:
                _restore()
                return
            try:
                img = _one(idx)
                ok = bool(img is not None and img.save(path, "PNG"))
            except Exception as e:                           # noqa: BLE001
                print("[sector_map] frame save failed:", e, file=sys.stderr)
                ok = False
            finally:
                _restore()
            self._set_caption(note=(f"Saved {os.path.basename(path)}" if ok
                                    else "Could not write that file."))
            return

        if total < 2:
            _restore()
            self._set_caption(note="Only one frame has landed — there is no "
                                   "loop to save yet.")
            return
        # The animation is written at the speed it is being WATCHED at, so
        # what lands on disk is the thing the reader was looking at rather
        # than a default cadence they then have to re-find.
        try:
            per_ms = max(20, int(self._anim_timer.interval()))
        except Exception:                                    # noqa: BLE001
            per_ms = 250

        if kind == "gif":
            path, _f = QFileDialog.getSaveFileName(
                self, "Save the loop", os.path.join(start, stem + ".gif"),
                "Animated GIF (*.gif)")
            if not path:
                _restore()
                return
            self._set_caption(note=f"Writing {total} frames…")
            QApplication.processEvents()
            try:
                _write_gif(_images(), path, per_ms)
            except Exception as e:                           # noqa: BLE001
                print("[sector_map] gif save failed:", e, file=sys.stderr)
                self._set_caption(note=f"Could not write the GIF ({type(e).__name__}).")
                return
            finally:
                _restore()
            self._set_caption(note=f"Saved {os.path.basename(path)} "
                                   f"({total} frames)")
            return

        if kind == "mp4":
            exe = _ffmpeg_exe()
            if not exe:
                # Said plainly, with the fix, rather than a dead menu item:
                # the GIF path needs nothing extra and is right there.
                _restore()
                self._set_caption(
                    note="MP4 needs ffmpeg — `pip install imageio-ffmpeg`. "
                         "The GIF option works without it.")
                return
            path, _f = QFileDialog.getSaveFileName(
                self, "Save the loop", os.path.join(start, stem + ".mp4"),
                "MP4 video (*.mp4)")
            if not path:
                _restore()
                return
            self._set_caption(note=f"Encoding {total} frames…")
            QApplication.processEvents()
            try:
                _write_mp4(_images(), path, per_ms, exe)
            except Exception as e:                           # noqa: BLE001
                print("[sector_map] mp4 save failed:", e, file=sys.stderr)
                self._set_caption(note=f"Could not write the MP4 ({type(e).__name__}).")
                return
            finally:
                _restore()
            self._set_caption(note=f"Saved {os.path.basename(path)} "
                                   f"({total} frames)")
        else:
            _restore()

    def _anim_step(self):
        frames = getattr(self, "_anim_frames", None)
        if not frames:
            self._anim_timer.stop()
            return
        bar = getattr(self, "player_bar", None)
        rocker = getattr(bar, "rocker_mode", False) if bar else False
        stride = getattr(self, "_anim_stride", 1)
        if rocker:
            if self._anim_idx >= len(frames) - 1:
                self._anim_dir = -1
            elif self._anim_idx <= 0:
                self._anim_dir = 1
            self._anim_idx = max(0, min(len(frames) - 1, self._anim_idx + self._anim_dir * stride))
        else:
            self._anim_idx = (self._anim_idx + stride) % len(frames)
        self._show_anim_frame(self._anim_idx)

    def _paint_frame(self, frame):
        """Put one player frame on the panels -- the drape, and the data bar
        that names it. Split out of _show_anim_frame because the save walks
        every frame through the scene (see _render_frame) and must NOT drag
        the caption and the scrubber along for the ride."""
        if not isinstance(frame, tuple) or len(frame) < 2:
            return
        pairs = frame[0]
        # (ident, valid) for the data bar when the producer supplied one.
        # A cached still and the radar insets hand back plain 2-tuples and
        # simply get no strip, rather than one parsed out of a caption.
        strip = frame[2] if len(frame) > 2 else None
        for panel, qimg in (pairs or []):
            if panel is None or getattr(panel, "_cancelled", False):
                continue
            try:
                panel.set_imagery(qimg)
                if strip:
                    panel.set_databar(*strip)
            except RuntimeError:
                pass

    def _show_anim_frame(self, idx):
        frames = getattr(self, "_anim_frames", None)
        if not frames or idx < 0 or idx >= len(frames):
            return
        frame = frames[idx]
        if isinstance(frame, tuple) and len(frame) >= 2:
            caption = frame[1]
            self._paint_frame(frame)
            if caption:
                self._set_caption(base=caption)
            bar = getattr(self, "player_bar", None)
            if bar is not None:
                # The frame's TIME, found by what it is rather than where it
                # sits: parts[1] is the product ("Clean IR Window (10.3 µm)")
                # on the satellite caption, and the bar repeated the caption
                # line directly under it instead of saying when the frame was.
                ts = ""
                if caption:
                    parts = caption.split(" · ")
                    ts = next((p.strip() for p in parts[1:]
                               if re.search(r"\d{2}:\d{2}", p)), "")
                bar.update_state(idx, len(frames), ts_str=ts)
            # a still cursor over a moving loop: the marker follows the frame
            self._hover_value_show()

    def _fetch_soon(self, worker, loading, debounce_ms=0):
        """_start_imagery, optionally after `debounce_ms` of quiet. Only the
        latest request survives the wait — see _DEBOUNCE_MS."""
        self._imagery_init()
        self._cancel_pending()
        if not debounce_ms:
            self._start_imagery(worker, loading)
            return
        self._img_pending = (worker, loading)
        self._set_caption(base=loading)     # say so now, not in 300 ms
        self._debounce_timer.start(int(debounce_ms))

    def _fire_pending(self):
        pend, self._img_pending = self._img_pending, None
        if pend is not None:
            self._start_imagery(*pend)

    def _start_imagery(self, worker, loading="Loading current imagery…"):
        """Run `worker(token)` off-thread; it returns (pairs, caption) where
        `pairs` is [(MapPanel, QImage), …] to drape. Deferred until the panel is
        first shown (_EmbeddedMixin._gate), and superseded results are dropped.

        SUPERSEDED BUILDS MUST ALSO STOP, not just go undelivered. Every change
        of product, bird, region or drilled-in sector starts a build here, and
        the token only ever gated what a build DELIVERED: an old one kept
        fetching its whole loop to the end and was thrown away on arrival.
        Arrowing through the product menu or resting on a few sector boxes
        stacked eight 48-frame builds at once -- nine were caught in one
        session's memory dump at 15.6 GB -- all sharing one connection ceiling,
        so the loop the reader was actually waiting on crawled. So a worker
        checks, between every stage, frame and tile block, that its token is
        still the newest and the panel still open (the same test
        RadarMapDialog._mrms_loop makes), and gives up the moment it is not;
        and what a superseded worker returns is not even emitted."""
        self._imagery_init()

        def _go():
            self._img_token += 1
            token = self._img_token
            self._last_preview_at = time.monotonic()
            # This build reads _num_frames when its worker runs, so it IS the
            # deeper loop set_loop_shape banked while the panel was hidden.
            # Left set, the banked ask outlived the build that answered it:
            # warm() started the loop at the saved depth during boot, and the
            # first show started the same loop again beside it -- two 48-frame
            # builds on every launch with a saved depth other than 12.
            self._loop_dirty = False
            self._set_caption(base=loading)
            sig = self._img_sig

            def _work():
                try:
                    out = worker(token)
                except Exception as e:          # never take the panel down
                    # Closing the app mid-fetch is not a failure: the thread
                    # pools these fetches use refuse new work from the moment
                    # concurrent.futures' atexit hook runs ("cannot schedule
                    # new futures after interpreter shutdown"), which is before
                    # sys.is_finalizing() flips — so both are checked. Printing
                    # that traceback made every exit that caught a loop
                    # mid-flight look like a crash.
                    if sys.is_finalizing() or "interpreter shutdown" in str(e):
                        return
                    # ...but otherwise say WHY on stderr: the caption can only
                    # afford the exception's name, and a bare "unavailable"
                    # hides real bugs behind what looks like an upstream outage.
                    import traceback
                    print("[sector_map] imagery fetch failed:", file=sys.stderr)
                    traceback.print_exc()
                    out = ([], f"Live imagery unavailable ({type(e).__name__}).")
                if not (getattr(self, "_alive", True)
                        and token == getattr(self, "_img_token", None)):
                    return          # superseded or closed: nobody to hand it to
                if isinstance(out, list) and out and isinstance(out[0], tuple) and len(out[0]) >= 2:
                    pairs, cap = out, ""
                elif isinstance(out, tuple) and len(out) == 2:
                    pairs, cap = out
                else:
                    pairs, cap = [], "Live imagery unavailable."
                try:
                    sig.ready.emit(pairs, cap, token)
                except Exception:
                    pass                        # panel already torn down
            thread = threading.Thread(target=_work, daemon=True)
            # Which build is running, for _auto_refresh to wait on. Set here on
            # the GUI thread only, so it never races a worker.
            self._img_flight = (token, thread)
            thread.start()
        self._gate("imagery", _go)

    def _settle_imagery(self, caption):
        """Nothing to fetch: say why on the caption and count as landed.

        Some selections have no live imagery at all (the NRL microwave
        floaters are polar orbiters; a bird can have no fixed-geography map).
        Those paths never reach _start_imagery, so without this the boot
        window would wait out its whole satellite budget on a fetch that was
        never going to happen.
        """
        self._img_landed = True
        self._set_caption(base=caption)

    def _on_imagery_note(self, text, token):
        """A progress line from a fetch that is still running.

        Caption only -- it must never touch _anim_frames, so a loop landing
        a millisecond later is not competing with it."""
        if token != getattr(self, "_img_token", -1):
            return
        try:
            self._set_caption(base=text)
        except RuntimeError:
            pass                            # the panel went away mid-fetch

    def _emit_note(self, text, token):
        try:
            self._img_sig.note.emit(text, token)
        except Exception:                                    # noqa: BLE001
            pass

    def _emit_imagery(self, pairs, caption, token):
        """Worker-thread helper for multi-map fetches (the radar insets): drape
        what has landed so far without waiting for the rest."""
        try:
            self._img_sig.ready.emit(pairs, caption, token)
        except Exception:
            pass

    def _on_imagery_ready(self, pairs, caption, token):
        if token != getattr(self, "_img_token", -1):
            return                              # a newer fetch supersedes this
        # A fetch that came back at all — imagery or an "unavailable" caption —
        # is what the boot splash is waiting on (see imagery_landed()). Set it
        # before the deleted-panel checks below: a torn-down panel is not a
        # reason to hold the launcher window back.
        self._img_landed = True
        try:
            self.readout.isVisible()            # touch: raises if deleted
        except RuntimeError:
            return
        was = _anim_frame_ts(
            (getattr(self, "_anim_frames", None) or [None])[
                min(getattr(self, "_anim_idx", 0),
                    len(getattr(self, "_anim_frames", None) or [1]) - 1)])
        if isinstance(pairs, list) and pairs and isinstance(pairs[0], tuple) and len(pairs[0]) >= 2 and isinstance(pairs[0][0], list):
            self._anim_frames = pairs
        else:
            self._anim_frames = [(pairs, caption)]
        # STAY ON THE FRAME, NOT THE INDEX. The loop now drapes while it is
        # still arriving, and every partial drape is a LONGER list with the
        # new slots sorted into it -- so the frame the reader is watching
        # slides to a different index through no action of theirs. Pinning
        # the index would walk the animation backwards under them; pinning
        # the newest (which is what this did) would yank a paused reader to
        # the end of the loop every time another frame landed.
        #
        # Matched on the slot's own timestamp, so it survives the frame
        # being rebuilt with overlays at the end. A first drape, or a fetch
        # for a different product, matches nothing and falls back to the
        # newest frame -- which is what a fresh look should show.
        self._anim_idx = len(self._anim_frames) - 1
        if was:
            for i, fr in enumerate(self._anim_frames):
                if _anim_frame_ts(fr) == was:
                    self._anim_idx = i
                    break
        self._show_anim_frame(self._anim_idx)
        self._update_colorbar()
        # Pick playback back up if a fetch interrupted it (_cancel_pending).
        # Only once there is a loop to run: a cached single frame is the bridge
        # to one, not one, and starting on it would just tick in place.
        if getattr(self, "_resume_play", False) and len(self._anim_frames) > 1:
            self._resume_play = False
            bar = getattr(self, "player_bar", None)
            if bar is not None:
                bar.set_playing(True)
            self._anim_timer.start()
            if getattr(self, "_cap_note", "") == self._ARMED_NOTE:
                self._set_caption(note="")  # the promise has been kept

    # -- caption line under the map ----------------------------------------
    # Two independent authors: the imagery fetch (source + timestamp) and the
    # selection (anything the map can't show, e.g. a floater with no box).
    def _set_caption(self, base=None, note=None):
        if base is not None:
            self._cap_base = base
        if note is not None:
            self._cap_note = note
        parts = [p for p in (getattr(self, "_cap_base", ""),
                             getattr(self, "_cap_note", "")) if p]
        try:
            self.preview_cap.setText("\n".join(parts))
        except RuntimeError:
            pass

    # -- selection: the box the GUI's combos currently point at -------------
    def _highlight(self, key):
        """Mark `key` as the selection, on its map box AND its list row — the
        side-list-only sectors (full disk, floaters) have no box at all, so the
        row is the only place their selection can show.

        On the region index the sector itself isn't drawn, so the region that
        holds it is marked instead: the selection stays visible as the way in
        rather than vanishing a level up."""
        self._sel_key = key
        region = None
        if hasattr(self, "region_of"):
            region = self.region_of(key)
        for item in self.scene.items():
            if isinstance(item, SectorBoxItem):
                item.set_selected(item.key == key)
            elif isinstance(item, RegionBoxItem):
                item.set_selected(item.name == region)
        self._mark_side_selected(key)
        if region is not None:
            self._mark_side_selected(f"region:{region}", keep=True)

    def _rehighlight(self):
        self._highlight(getattr(self, "_sel_key", None))


def bird_preview_is_slow(bird):
    """True when this bird's map preview comes from EUMETView.

    The SLIDER birds (GOES, Himawari) answer in a second or two; the EUMETView
    ones walk back through WMS time slots for a populated frame and were
    measured sitting past two minutes without answering at all. That is a
    tolerable wait for a map you asked to look at and an intolerable one for a
    launch, so the GUI uses this to keep a EUMETView bird from being the one
    the app opens on (see _reset_slow_startup_bird). The composites count as
    slow too — their fetch delivers both disks or neither.
    """
    return any(sid in _EUMETVIEW_LAYERS
               for sid in SatSectorMapDialog._imagery_ids_for_bird(bird))


# ---------------------------------------------------------------------------
# Satellite picker
# ---------------------------------------------------------------------------
# NRL tcweb's own age buckets and colors -- the ones on its Platforms /
# Sensors / Products buttons: fresh under 3 h, recent 3-6 h, older past that.
_MW_AGE_BUCKETS = ((3.0, "#2FB86A"), (6.0, "#E7B34D"), (float("inf"), "#E0525E"))


def mw_age_color(hrs):
    """NRL's stoplight for a pass `hrs` old. Public: the Satellite rail's
    product and platform menus wear the same dots as the gallery's cards."""
    if hrs is None:
        return PAL["muted"]
    return next(c for top, c in _MW_AGE_BUCKETS if hrs < top)


def _mw_age_words(hrs):
    """'42 min ago' / '5.3 h ago' / '3 days ago', or '' when unknown."""
    if hrs is None:
        return ""
    if hrs < 1.0:
        return f"{max(0.0, hrs) * 60:.0f} min ago"
    if hrs < 48.0:
        return f"{hrs:.1f} h ago"
    return f"{hrs / 24:.0f} days ago"


def _mw_pass_age_h(p):
    """Hours since pass `p` (a PassPanel pass dict), or None."""
    when = p.get("when")
    if when is None:
        return None
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    return (now - when).total_seconds() / 3600.0


class _MwPassSet(list):
    """The microwave floater's one player frame: every pass of the product
    over the storm, NEWEST FIRST, and what they are passes of. A list of its
    own type so PassPanel.set_imagery can tell it from a note."""

    def __init__(self, passes=(), sid="", product=""):
        super().__init__(passes)
        self.sid, self.product = sid, product
        self.want = None      # the (storm, product, platform) it answers


def _mw_text(parent, text, pt, color, bold=False):
    it = QGraphicsSimpleTextItem(text, parent)
    f = QFont()
    f.setPointSizeF(pt)
    f.setBold(bold)
    it.setFont(f)
    it.setBrush(QBrush(QColor(color)))
    return it


class _PassTile(QGraphicsRectItem):
    """One pass as a card: NRL's thumbnail, who flew it and when, and an age
    chip in NRL's colors. A click opens it. `compact` is the same card with
    no words, for the strip under an open pass."""

    def __init__(self, panel, idx, rect, p, compact=False, current=False):
        super().__init__(rect)
        self._panel, self._idx, self._p = panel, idx, p
        self._current = current
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setBrush(QBrush(QColor(PAL["surface"])))
        self._edge(False)
        pad = 3.0 if compact else 6.0
        text_h = 0.0 if compact else 50.0
        area = rect.adjusted(pad, pad, -pad, -pad - text_h)
        thumb = p.get("thumb")
        if thumb is None and p.get("pending"):
            t = _mw_text(self, "…" if compact else "loading…",
                         9.5 if compact else 11, PAL["muted"])
            r = t.boundingRect()
            t.setPos(area.x() + (area.width() - r.width()) / 2,
                     area.y() + (area.height() - r.height()) / 2)
        elif thumb is not None and not thumb.isNull():
            # Drawn at twice the scene size and halved: the view sits a little
            # past 1:1 on a wide pane, and a pixmap cut at exactly its scene
            # size goes soft the moment it is magnified at all.
            pm = QPixmap.fromImage(thumb).scaled(
                int(area.width() * 2), int(area.height() * 2),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            pi = QGraphicsPixmapItem(pm, self)
            pi.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            pi.setScale(0.5)
            pi.setPos(area.x() + (area.width() - pm.width() / 2) / 2,
                      area.y() + (area.height() - pm.height() / 2) / 2)
        hrs = _mw_pass_age_h(p)
        ident = f"{p.get('platform', '').upper()} · {p.get('sensor', '').upper()}"
        self._readout = "  ·  ".join(x for x in (
            ident, p.get("product", ""), p.get("ts", ""), _mw_age_words(hrs),
            (f"coverage {p['coverage']:.0f}%" if p.get("coverage") is not None
             else "")) if x) + "  —  click to open"
        if compact:
            return
        x0, y0 = rect.x() + 8, rect.bottom() - text_h
        _mw_text(self, ident, 10.5, PAL["text"], bold=True).setPos(x0, y0 + 2)
        when = p.get("when")
        _mw_text(self, when.strftime("%m-%d %H:%MZ") if when else p.get("ts", ""),
                 10, PAL["muted"]).setPos(x0, y0 + 24)
        if hrs is not None:
            label = f"{hrs:.1f} h" if hrs < 48 else f"{hrs / 24:.0f} d"
            chip = QGraphicsRectItem(0, 0, 58, 20, self)
            chip.setBrush(QBrush(QColor(mw_age_color(hrs))))
            chip.setPen(QPen(Qt.PenStyle.NoPen))
            chip.setPos(rect.right() - 8 - 58, y0 + 24)
            t = _mw_text(chip, label, 9.5, "#0B0D12", bold=True)
            r = t.boundingRect()
            t.setPos((58 - r.width()) / 2, (20 - r.height()) / 2)

    def _edge(self, lit):
        if self._current:
            pen = QPen(QColor(PAL["cyan_hi"]), 3.0)
        elif lit:
            pen = QPen(QColor(PAL["cyan"]), 2.0)
        else:
            pen = QPen(QColor(PAL["border"]), 1.0)
        self.setPen(pen)

    def activate(self, _scene_pos=None):
        self._panel.open(self._idx)

    def readout_text(self):
        return self._readout

    def hoverEnterEvent(self, ev):
        self._edge(True)
        self._panel._hover(self)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self._edge(False)
        self._panel._hover(None)
        super().hoverLeaveEvent(ev)


class _PassButton(QGraphicsRectItem):
    """A key drawn on the canvas (◄ ► and ▦ All passes): the page's controls
    live on the page, beside what they move, the way NRL's viewer has them."""

    def __init__(self, rect, text, action, tip="", pt=13.0, enabled=True):
        super().__init__(rect)
        self._action, self._tip, self._enabled = action, tip, enabled
        self.setAcceptHoverEvents(True)
        if enabled:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._paint(False)
        t = _mw_text(self, text, pt,
                     PAL["cyan"] if enabled else PAL["border"], bold=True)
        r = t.boundingRect()
        t.setPos(rect.x() + (rect.width() - r.width()) / 2,
                 rect.y() + (rect.height() - r.height()) / 2)

    def _paint(self, lit):
        self.setBrush(QBrush(QColor(PAL["hover"] if lit else PAL["surface"])))
        self.setPen(QPen(QColor(PAL["cyan"] if lit else PAL["border"]), 1.2))

    def activate(self, _scene_pos=None):
        if self._enabled:
            self._action()

    def readout_text(self):
        return self._tip

    def hoverEnterEvent(self, ev):
        if self._enabled:
            self._paint(True)
        super().hoverEnterEvent(ev)

    def hoverLeaveEvent(self, ev):
        self._paint(False)
        super().hoverLeaveEvent(ev)


class PassPanel:
    """The microwave floater's page, laid out the way the Navy lays it out.

    Passive microwave is not a movie. Each pass is a different satellite on
    its own swath and resolution, hours from the one before it, so playing
    them as a loop just strobes the storm between sensors -- and nobody who
    shows this imagery does that. NRL's Tropical Cyclone Web
    (science.nrlmry.navy.mil/geoips/tcweb) shows a storm's passes as a
    newest-first gallery of stills, each tagged with its age in the site's
    fresh / recent / older colors; click one and it opens large, with ◄ ►
    to step and a strip of the others under it. This is that page.

    The player still hands it ONE frame (a _MwPassSet holding every pass),
    so there is nothing for the loop machinery to animate; the dialog puts
    the bar in still mode while this panel is up. Each pass is shown as NRL
    drew it -- its own storm-centered projection, colorbar and all -- scaled,
    never warped. The canvas is 1000 tall and as wide as the pane's shape
    (fit_to_view), so the gallery fills a wide pane with more columns rather
    than shrinking to fit a fixed box, and the fit does not move between the
    gallery and an open pass."""

    W, H = 1400, 1000
    COLS, ROWS = 6, 3            # NRL's default page is 18 images
    _TILE_W = 218.0              # a card's width; the columns follow the pane
    _M, _G = 14.0, 12.0          # canvas margin, card gap
    _SIDE = 200.0                # open pass: the info column either side
    _KEEP_DECODED = 3            # full-size passes held decoded at once

    def __init__(self, scene, owner=None):
        self.scene, self.owner = scene, owner
        self.extent = [0.0, 0.0, 0.0, 0.0]
        self.width, self.height = self.W, self.H
        self._cancelled = False
        self._passes = _MwPassSet()
        self._sel = None          # index of the open pass; None = the gallery
        self._sel_url = None      # ...and which pass it is, across a refresh
        self._items = []
        self._decoded = OrderedDict()     # url -> full-size QImage
        self._bg = scene.addRect(QRectF(0, 0, self.W, self.H),
                                 QPen(Qt.PenStyle.NoPen),
                                 QBrush(QColor(PAL["m_ocean"])))
        self._bg.setZValue(-1.1e9)
        self._note = QGraphicsSimpleTextItem("")
        self._note.setBrush(QBrush(QColor(PAL["muted"])))
        f = QFont(); f.setPointSizeF(22); self._note.setFont(f)
        scene.addItem(self._note)
        self.fit_to_view(redraw=False)

    def fit_to_view(self, redraw=True):
        """Match the canvas to the view's shape. Returns whether it changed.

        Called on build and on every view resize (SatSectorMapDialog.
        on_view_resized); a nudge under 4% is ignored so dragging a splitter
        does not rebuild the page on every pixel."""
        view = getattr(self.owner, "view", None)
        vp = view.viewport().size() if view is not None else None
        if vp is None or vp.width() < 50 or vp.height() < 50:
            return False
        w = max(1000.0, min(2600.0, self.H * vp.width() / vp.height()))
        if abs(w - self.W) / self.W < 0.04:
            return False
        self.W = self.width = w
        self.COLS = max(3, int((w - 2 * self._M + self._G)
                               // (self._TILE_W + self._G)))
        try:
            self._bg.setRect(QRectF(0, 0, self.W, self.H))
        except RuntimeError:
            return False
        if redraw:
            if self._passes:
                self._draw()
            else:
                self.set_note(self._note.text())
        return True

    # -- what the dialog asks ------------------------------------------------
    def has_passes(self):
        return bool(self._passes)

    def current_pass(self):
        """The open pass, or the newest when the gallery is up (None if
        there are none) -- what ⤓ saves."""
        if not self._passes:
            return None
        return self._passes[self._sel if self._sel is not None else 0]

    def full_image(self, p):
        """Pass `p` at NRL's full size, decoded on demand from the bytes the
        fetch kept. The last few are held so stepping back is instant."""
        url = p.get("url")
        img = self._decoded.get(url)
        if img is not None:
            self._decoded.move_to_end(url)
            return img
        raw = p.get("raw")
        if raw:
            try:
                from PIL import Image as _PIL
                import numpy as _np
                img = _qimage_from_array(_np.asarray(
                    _PIL.open(BytesIO(raw)).convert("RGB")))
            except Exception as e:                           # noqa: BLE001
                print(f"[sector_map] microwave pass decode failed: {e}",
                      file=sys.stderr)
                img = None
        if img is None:
            return p.get("thumb")
        self._decoded[url] = img
        while len(self._decoded) > self._KEEP_DECODED:
            self._decoded.popitem(last=False)
        return img

    # -- the player's contract (set_imagery / set_databar) -------------------
    def set_note(self, text):
        """Centered text on the canvas (the gallery clears it)."""
        try:
            self._note.setText(text or "")
            r = self._note.boundingRect()
            self._note.setPos((self.W - r.width()) / 2,
                              (self.H - r.height()) / 2)
        except RuntimeError:
            pass                          # scene.clear() got there first

    def set_imagery(self, payload):
        """Every pass (a _MwPassSet), or a line of text in place of them."""
        if self._cancelled or payload is None:
            return
        if isinstance(payload, str):
            self._passes, self._sel, self._sel_url = _MwPassSet(), None, None
            self._clear_items()
            self.set_note(payload)
            self._announce()
            return
        if not isinstance(payload, _MwPassSet):
            return
        self._passes = payload
        # The five-minute refresh brings the list back with any new pass on
        # the front: whoever was reading pass 4 stays on THAT pass, wherever
        # it now sits, rather than being thrown back to the gallery.
        self._sel = next((i for i, p in enumerate(payload)
                          if self._sel_url and p.get("url") == self._sel_url),
                         None)
        if self._sel is None:
            self._sel_url = None
        live = {p.get("url") for p in payload}
        for url in [u for u in self._decoded if u not in live]:
            del self._decoded[url]
        self._draw()

    def set_databar(self, *_a, **_k):
        """Each pass carries NRL's own title; the caption names it too."""

    # -- moving around -------------------------------------------------------
    def open(self, idx):
        if not self._passes:
            return
        idx = max(0, min(len(self._passes) - 1, int(idx)))
        self._sel, self._sel_url = idx, self._passes[idx].get("url")
        self._draw()
        view = getattr(self.owner, "view", None)
        if view is not None:
            view.setFocus()               # so ← → work straight after a click

    def back(self):
        self._sel = self._sel_url = None
        self._draw()

    def step(self, d):
        """Along the strip: -1 is toward the newest (left), +1 older."""
        if self._sel is None:
            self.open(0)
        else:
            self.open(self._sel + d)

    def key(self, k):
        """A key pressed on the view. True when it was ours."""
        if not self._passes or self._cancelled:
            return False
        K = Qt.Key
        if k in (K.Key_Left, K.Key_Up):
            self.step(-1)
        elif k in (K.Key_Right, K.Key_Down):
            self.step(1)
        elif k == K.Key_Home:
            self.open(0)
        elif k == K.Key_End:
            self.open(len(self._passes) - 1)
        elif k in (K.Key_Return, K.Key_Enter) and self._sel is None:
            self.open(0)
        elif k in (K.Key_Escape, K.Key_Backspace) and self._sel is not None:
            self.back()
        else:
            return False
        return True

    # -- drawing -------------------------------------------------------------
    def _clear_items(self):
        for it in self._items:
            try:
                self.scene.removeItem(it)
            except RuntimeError:
                pass
        self._items = []

    def _add(self, it):
        self.scene.addItem(it)
        self._items.append(it)
        return it

    def _hover(self, item):
        cb = getattr(self.owner, "on_hover", None)
        if cb is not None:
            try:
                cb(item)
            except RuntimeError:
                pass

    def _announce(self):
        cb = getattr(self.owner, "_mw_announce", None)
        if cb is not None:
            cb(self)

    def _draw(self):
        if self._cancelled:
            return
        self._hover(None)                 # the card under the cursor may go
        self._clear_items()
        try:
            self.set_note("")
            if self._sel is None:
                self._draw_gallery()
            else:
                self._draw_open()
        except RuntimeError:
            self._items = []              # scene.clear() got there first
        self._announce()

    def _draw_gallery(self):
        m, g, cols = self._M, self._G, self.COLS
        tw = (self.W - 2 * m - (cols - 1) * g) / cols
        th = min((self.H - 2 * m - (self.ROWS - 1) * g) / self.ROWS,
                 tw * 1.12 + 58)
        for i, p in enumerate(self._passes[:PassPanel.COLS * self.ROWS]):
            r, c = divmod(i, cols)
            self._add(_PassTile(self, i, QRectF(m + c * (tw + g),
                                                m + r * (th + g), tw, th), p))

    def _draw_open(self):
        n, i = len(self._passes), self._sel
        p = self._passes[i]
        m = self._M
        # The strip along the bottom, newest on the left like the gallery,
        # centered the way NRL's viewer centers its own.
        g = 6.0
        per = min(84.0, (self.W - 2 * m - (n - 1) * g) / max(1, n))
        sh = per * 1.12
        sy = self.H - m - sh
        sx = (self.W - (n * per + (n - 1) * g)) / 2
        for k, q in enumerate(self._passes):
            self._add(_PassTile(self, k, QRectF(sx + k * (per + g), sy, per, sh),
                                q, compact=True, current=(k == i)))
        # The pass itself, at full size and scaled down on the canvas, so a
        # wheel zoom reads NRL's own pixels rather than a resampled copy.
        area = QRectF(m + self._SIDE, m, self.W - 2 * (m + self._SIDE),
                      sy - 12 - m)
        img = self.full_image(p)
        if img is not None and not img.isNull():
            it = QGraphicsPixmapItem(QPixmap.fromImage(img))
            it.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            s = min(area.width() / img.width(), area.height() / img.height())
            it.setScale(s)
            iw, ih = img.width() * s, img.height() * s
            left = area.x() + (area.width() - iw) / 2
            it.setPos(left, area.y() + (area.height() - ih) / 2)
            self._add(it)
        else:
            iw, left = area.width() * 0.8, area.x() + area.width() * 0.1
        mid = area.y() + area.height() / 2
        self._add(_PassButton(QRectF(left - 58, mid - 48, 46, 96), "◄",
                              lambda: self.step(-1), "Newer pass  (←)",
                              pt=18, enabled=i > 0))
        self._add(_PassButton(QRectF(left + iw + 12, mid - 48, 46, 96), "►",
                              lambda: self.step(1), "Older pass  (→)",
                              pt=18, enabled=i < n - 1))
        # The left column: back to the gallery, then what this pass is.
        self._add(_PassButton(QRectF(m, m, self._SIDE - 16, 40),
                              "▦  All passes", self.back,
                              "Back to the gallery  (Esc)", pt=11))
        hrs = _mw_pass_age_h(p)
        y = m + 60
        for text, pt, color, bold in (
                (f"{p.get('platform', '').upper()} · "
                 f"{p.get('sensor', '').upper()}", 13, PAL["text"], True),
                (p.get("product", ""), 12, PAL["cyan"], True),
                ((p["when"].strftime("%Y-%m-%d") if p.get("when") else ""),
                 11, PAL["text"], False),
                ((p["when"].strftime("%H:%M:%S UTC") if p.get("when")
                  else p.get("ts", "")), 11, PAL["text"], False),
                (_mw_age_words(hrs), 11, mw_age_color(hrs), True),
                ((f"Coverage {p['coverage']:.0f}%"
                  if p.get("coverage") is not None else ""),
                 10, PAL["muted"], False),
                ("", 6, PAL["muted"], False),
                (f"Pass {i + 1} of {n}", 11, PAL["text"], True),
                ("newest first", 10, PAL["muted"], False)):
            if text:
                t = _mw_text(None, text, pt, color, bold)
                t.setPos(m, y)
                self._add(t)
            y += pt * 2.1
        keys = _mw_text(None, "← →  step\nHome / End\n   newest / oldest\n"
                              "Esc  all passes", 9.5, PAL["muted"])
        keys.setPos(m, sy - 12 - keys.boundingRect().height())
        self._add(keys)


class SatSectorMapDialog(_MapImageryMixin, _BaseMapDialog):
    """Pick (bird, sector) on a map. `satellites` is the GUI's SATELLITES dict
    ({bird: {'pos':…, 'sectors': {label: key}}}); picked_bird/picked_label
    match the Bird/Sector combo texts so the GUI can setCurrentText() them."""

    hover_boxes = True    # the sky is the point; the boxes are the instrument
    # The card's two overlay switches, mirrored onto the live map. Off by
    # default and off for every standalone use of this dialog: they cost a
    # fetch each, and nothing but the GUI panel has a switch to turn them on.
    _overlay_glm = False
    _overlay_radar = False
    # How many MRMS sweeps a loop is worth matching against. A 48-frame ABI
    # loop spans four hours; fetching 48 mosaics to decorate it would cost more
    # than the imagery it is decorating, and the sweeps are 2 minutes apart, so
    # a dozen covers the recent end where the echoes are worth looking at.
    _RADAR_OVERLAY_FRAMES = 12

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
        self._meso_inflight = None    # bird whose floaters are being located
        self._geo_panel = None
        self._region = None           # None = the region index, else its name
        self._drawn_keys = set()      # sector boxes actually on the map now
        self._regions, self._loose = OrderedDict(), {}
        self._meso_data, self._meso_at, self._meso_bird = None, 0.0, None
        # Storm floaters: located worldwide in one read, so one answer serves
        # every bird until it goes stale.
        self._storm_sig = _MesoSignals()
        self._storm_sig.ready.connect(self._on_storms_ready)
        self._storm_inflight = False
        self._storm_data, self._storm_at = None, 0.0
        self._storm_floater = None    # (sector key, label) this bird carries
        self._storm_boxes = {}        # '<sector>@<id>' -> (box, storm, title)
        self._storm_sel = None        # the storm the card is aimed at
        self._mw_panel = None         # PassPanel on the microwave floater
        self._mw_platform = None      # pinned NRL platform, None = freshest
        self.picked_storm = None
        self._install_caption()
        self._rebuild()

    def on_pick(self, key, label):
        self.picked_bird = self.bird_combo.currentText()
        super().on_pick(key, label)

    def on_pick_storm(self, key):
        """A storm footprint (or its row) was clicked: pick the floater SECTOR,
        and carry the storm along so the card can aim at it. picked_key stays
        the real sector key -- a caller that knows nothing about storms still
        gets a sector it can render."""
        hit = getattr(self, "_storm_boxes", {}).get(key)
        if not hit or not self._storm_floater:
            return
        self.picked_storm = dict(hit[1])
        self._storm_sel = hit[1]["id"]
        self.on_pick(*self._storm_floater)

    @classmethod
    def _index_extent(cls, bird, geo):
        """Framing for the bird index: the whole disk this bird can see.

        The sector boxes alone made a poor frame. Padded 2.5 deg around their
        union, Himawari-9 came out 85.5E-182.5E -- a tall crop through the
        middle of its own disk, letterboxed in a wide pane, with the western
        Pacific east of 182.5E simply not on the map even though the bird
        watches it. Every geostationary picker cropped its disk this way.

        So the disk sets the frame and the boxes ride on it. The union is still
        folded in (max/min against it) so a sector can never fall off the map,
        which matters for a box that runs past the limb: the frame grows to
        hold it rather than the box vanishing.

        Only for a bird with ONE disk. The composites are drawn from two, and
        their sectors deliberately reach past either limb (see
        _imagery_ids_for_bird) -- framing to both disks would be ~220 deg of
        mostly-empty map for three boxes.
        """
        auto = cls._auto_extent(geo)
        ids = cls._imagery_ids_for_bird(bird)
        disk = geo_disk_extent(ids[0]) if len(ids) == 1 else None
        if disk is None:
            return auto
        return [min(disk[0], auto[0]), max(disk[1], auto[1]),
                max(-85.0, min(disk[2], auto[2])),
                min(85.0, max(disk[3], auto[3]))]

    def closeEvent(self, ev):
        self._alive = False
        super().closeEvent(ev)

    def _rebuild(self):
        bird = self.bird_combo.currentText()
        info = self.satellites.get(bird, {})
        self.pos_lbl.setText(f"⌖ {info.get('pos', '')}")
        self._meso_live_boxes = {}   # region -> (box, valid) once located
        self._storm_boxes = {}
        self._storm_row_widgets = []     # _clear_side below takes the rows
        self._storm_floater = next(
            ((key, label) for label, key in info.get("sectors", {}).items()
             if storm_floater_key(key)), None)
        # Cancel superseded panels FIRST: a cold-cache basemap render still in
        # flight for the old bird must not paint into the fresh scene (the
        # embedded panel rebuilds on bird switches for the app's whole life).
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self._live_map_panels = []
        self._capture_bridge()       # before the drape goes with the scene
        self.scene.clear()
        self._clear_side()
        self._side_buttons = {}
        self._geo_panel = None
        if getattr(self, "_mw_panel", None) is not None:
            self._mw_panel._cancelled = True
        self._mw_panel = None
        self._mw_want = None

        geo, side = {}, []
        for label, key in info.get("sectors", {}).items():
            box = self.extents.get(key)
            if box is not None and not _is_side_sector(key):
                geo[key] = (label, box)
            else:
                side.append((key, label))
        self._regions, self._loose = group_sectors_by_region(geo)
        self._all_geo = geo
        # A region the previous bird had may not exist on this one.
        if self._region not in self._regions:
            self._region = None
        # An index of one tile is a click that tells you nothing (the Atlantic
        # composite's three sectors are all Atlantic) — open it outright.
        if self._region is None and len(self._regions) == 1 and not self._loose:
            self._region = next(iter(self._regions))
        # A sector the new bird doesn't carry can't be the drilled-in frame.
        # A FLOATER's frame is not in `geo` by construction (it has no catalog
        # box — see enter_zoom), so the bird's own sector list is what decides:
        # dropping it here would bounce every product change on a drilled-in
        # meso straight back out to the region.
        # ...and a STORM's frame is keyed '<floater sector>@<storm>', so it is
        # the sector half that has to be on this bird.
        if self._zoom is not None and self._zoom[0] not in geo \
                and self._zoom[0].split("@")[0] not in {k for k, _ in side}:
            self._zoom = None

        boxes = {}
        if self._zoom is not None:
            extent = zoom_frame(self._zoom[2])
            # Only what fits ENTIRELY in this frame rides on it, and never
            # the sector the frame IS — its edge is the frame's own edge, give
            # or take the padding. A neighbor hanging over that edge would drag
            # the scene bounds — and the fit with them — back out past the
            # sector you drilled into; the side list still carries the whole
            # level, so the one next door is one click away either way.
            boxes = {k: v for k, v in geo.items()
                     if k != self._zoom[0]
                     and _box_frac_inside(v[1], extent) >= 0.999}
        elif self._region:
            members = self._regions[self._region]
            extent = region_extent(members)
            boxes = dict(members)
        elif geo:
            extent = self._index_extent(bird, geo)
            boxes = dict(self._loose)     # region tiles are added after the map
        if geo:
            ppd = (zoom_ppd(extent) if self._zoom is not None else
                   max(4.0, min(24.0, 1500.0 / (extent[1] - extent[0]))))
            self._geo_panel = MapPanel(self.scene, self, extent, boxes, ppd)
            # The drilled-into sector counts as drawn even with no box of its
            # own: this page is the one that shows it, which is what the panel
            # asks _drawn_keys (see SatSectorMapPanel.show_sector).
            self._drawn_keys = set(boxes) | (
                {self._zoom[0], self._zoom[0].split("@")[0]}
                if self._zoom is not None else set())
            if not self._region and self._zoom is None:
                for name, members in self._regions.items():
                    rext = region_extent(members, pad=0.0)
                    self.scene.addItem(
                        RegionBoxItem(name, len(members), rext,
                                      self._geo_panel.rect_for(rext), self))
        elif self._is_mw_bird(info):
            # The polar orbiters: no disk, no sectors, one storm-centered pass
            # at a time. The canvas is NRL's pass gallery, not a loop.
            self._mw_panel = PassPanel(self.scene, self)
            self._mw_source = self._mw_source_of(info)
        else:
            note = QGraphicsSimpleTextItem(
                "No fixed-geography sectors for this bird —\n"
                "pick from the sector list.")
            note.setBrush(QBrush(QColor(PAL["muted"])))
            f = QFont(); f.setPointSizeF(12); note.setFont(f)
            self.scene.addItem(note)
        self._set_still_page(self._mw_panel is not None)

        # Which meso floaters does this bird carry? (east_meso1/2 or west_meso1/2)
        self._meso_labels = {key: label
                             for label, key in info.get("sectors", {}).items()
                             if "meso" in key and self.extents.get(key) is None}

        # Every box on the map also gets a row (see SideButton): the sectors
        # overlap so heavily that hunting a buried one with the cursor means
        # knowing it is there and right-clicking the stack.
        if self._region:
            self._add_side_header(self._region.upper())
            for key, (label, _box) in self._regions[self._region].items():
                self._add_side_button(key, label)
        else:
            if self._regions:
                self._add_side_header("REGIONS")
                for name, members in self._regions.items():
                    self._add_region_button(name, len(members))
            if self._loose:
                self._add_side_header("SECTORS")
                for key, (label, _box) in self._loose.items():
                    self._add_side_button(key, label)
        if side:
            # A REGION view takes the floater rows only. The whole-disk and
            # hemisphere entries stay on the index, where they read as a level
            # up rather than a sideways step out of the page you are on.
            rows = side if not self._region else [
                (k, l) for k, l in side if "floater" in k or "meso" in k]
            if rows:
                self._add_side_header("FULL DISK / FLOATERS" if not self._region
                                      else "FLOATERS")
                for key, label in rows:
                    self._add_side_button(key, label)
        self._set_side_visible(bool(geo or side))
        self.side_box.addStretch(1)
        self._update_crumb(bird)
        self.view.fit_all()

        # Drilling in and back out rebuilds the scene each time; the floaters
        # have not moved in those few seconds, so re-locate only what's stale.
        meso_fresh = (time.monotonic() - getattr(self, "_meso_at", 0.0)
                      <= self._STALE_S and self._meso_bird == bird)
        # The floaters ride the index AND the region views, for the same reason
        # the storm footprints below do: a mesoscale sector parked over the
        # Plains is exactly what you opened the Plains page to aim at, and
        # making you back out to the index to find it is the long way round.
        # _draw_meso_boxes already declines to draw one that falls outside the
        # panel, so a meso over the Pacific costs a Canada page nothing.
        if self._meso_labels and self._geo_panel is not None \
                and self._zoom is None:
            if meso_fresh:
                self._draw_meso_boxes(bird)
            else:
                self._start_meso_fetch(bird)
        # Storm footprints ride the index AND the region views: a typhoon in
        # the middle of the W. Pacific page is the thing you came to aim at.
        if self._storm_floater and self._geo_panel is not None \
                and self._zoom is None:
            if (self._storm_data is not None and time.monotonic()
                    - self._storm_at <= self._STALE_S):
                self._draw_storm_boxes()
            else:
                self._start_storm_fetch()

        self._start_bird_preview(bird)
        # Last, so the fetch it stands in for has already named itself in the
        # caption: whatever was on screen, cropped to the new frame.
        self._drape_bridge(self._geo_panel)

    # -- region drill-down -------------------------------------------------
    def enter_region(self, name):
        """Open `name`'s own view, or return to the index when None. The rebuild
        reframes the map, refetches imagery at the region's extent and refills
        the side list; the bird's own combos are untouched.

        A drilled-in frame is a level BELOW this one, so it always goes: asking
        for the region you are already drilled inside means the region view."""
        if name is not None and name not in getattr(self, "_regions", {}):
            return
        if name == self._region and self._zoom is None:
            return
        self._zoom = None
        self._region = name
        self._rebuild()

    # -- the level under the regions: one sector's own frame ----------------
    def enter_zoom(self, key, label=None, extent=None):
        """Drill into ONE sector: reframe on its own box and refetch the loop
        there, at a resolution the feeds can actually feel (see zoom_ppd).

        Declines — returns False, and the caller magnifies what is drawn instead
        — for a sector with no box to aim at (the full disks, the hemispheres)
        and for one that is most of the current frame already.

        A FLOATER has no catalog box and drills in anyway, on the footprint it
        is scanning right now (_meso_live_boxes, filled once the locator lands).
        It used to be refused on the grounds that a moving target would fight a
        fixed frame — which is true, and is the whole reason the caption carries
        the footprint's valid time: the frame is that scan, not a standing
        domain. Refusing it left the one sector class you most want a closer
        look at as the only one you could not get closer to.

        `extent` is still ignored: a sector's box is the catalog's or the
        locator's, never a drawn one.
        """
        geo = getattr(self, "_all_geo", {})
        if key in geo:
            box, lbl = list(geo[key][1]), label or geo[key][0]
        elif key in getattr(self, "_storm_boxes", {}):
            hit = self._storm_boxes[key]
            box, lbl = list(hit[0]), label or hit[2]
        else:
            live = getattr(self, "_meso_live_boxes", {}).get(key)
            if not live:
                return False
            box = list(live[0])
            lbl = label or getattr(self, "_meso_labels", {}).get(key) or key
        # Keyed on the BOX as well as the sector: a floater that has moved since
        # you drilled into it is a different frame under the same name.
        if self._zoom is not None and self._zoom[0] == key \
                and self._zoom[2] == box:
            return True                    # already drilled into this one
        panel = self._geo_panel
        if panel is not None and not zoom_is_worth_it(box, list(panel.extent)):
            return False
        self._zoom = (key, lbl, box)
        self._rebuild()
        return True

    def exit_zoom(self):
        """Back out to the level the drilled-in frame was opened from."""
        if self._zoom is None:
            return
        self._zoom = None
        self._rebuild()

    def _update_crumb(self, bird):
        self.back_btn.setVisible(bool(self._region) or self._zoom is not None)
        if self._zoom is not None:
            # Back goes to the level this frame was opened from, and says so.
            self.back_btn.setText(f"← {self._region}" if self._region
                                  else "← Regions")
            trail = f"{self._region}  ▸  " if self._region else ""
            self.crumb.setText(
                f"{bird}  ▸  {trail}{self._zoom[1]}   (drilled in — the loop is "
                f"fetched at this sector's own extent)")
        elif self._region:
            self.back_btn.setText("← Regions")
            n = len(self._regions[self._region])
            self.crumb.setText(f"{bird}  ▸  {self._region}   ({n} sectors)")
        elif getattr(self, "_regions", None):
            self.crumb.setText(
                f"{bird}  ·  {len(self._regions)} regions — click one to open it")
        else:
            self.crumb.setText(bird)

    def _view_label(self, bird):
        """Which piece of the sky the map is showing, for the captions: the
        drilled-in sector, the open region, or the bird's whole disk -- and a
        storm floater by the storm alone ('POLO', 'TD 17E', 'Invest 97E'),
        since "floater" is already what the crumb says it is."""
        if self._zoom is not None:
            # Off the storm list, not _storm_boxes: a drilled-in frame draws
            # no footprints, so the rebuild that opened it emptied that map.
            sid = self._zoom[0].partition("@")[2]
            for st in (getattr(self, "_storm_data", None) or [] if sid
                       else []):
                if str(st.get("id")) == sid:
                    return storm_short_label(st)
            lbl = self._zoom[1]
            return lbl[:-len(" floater")] if sid and lbl.endswith(
                " floater") else lbl
        if self._region:
            return self._region
        if len(self._imagery_ids_for_bird(bird)) == 1:
            return "Full Disk"
        return ""

    def region_of(self, key):
        """Which region view holds `key`, or None if it's a top-level pick."""
        for name, members in getattr(self, "_regions", {}).items():
            if key in members:
                return name
        return None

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

    @staticmethod
    def _imagery_ids_for_bird(bird):
        """Satellites to draw for `bird`, primary first (fetch_map_imagery then
        routes each to SLIDER or EUMETView). The composite birds get both of
        their disks: their sector maps reach past either satellite's limb on
        their own (North America from 75°W, the Atlantic from 75°W+0°), so a
        single disk would leave half the map bare."""
        b = (bird or "").lower()
        if "composite" in b:
            if "meteosat" in b:
                return ["goes-19", "meteosat-0deg"]
            if "east" in b and "west" in b:
                return ["goes-19", "goes-18"]
        one = SatSectorMapDialog._slider_id_for_bird(bird)
        return [one] if one else []

    def _start_bird_preview(self, bird):
        """Called at the end of every _rebuild: drape this bird's live disk over
        the sector map that was just built."""
        self._rehighlight()
        self._refresh_imagery()

    # The satellite card's product pick (visible / IR / WV / an RGB), or None
    # for the bird's default view. The map is draped in it, so choosing a
    # channel in the card shows that channel here instead of GeoColor under
    # every choice.
    _product_code = None

    def _bridge_identity(self):
        """Which sky the remembered frame is of: this bird's disks and the
        product draped on them. A bird or product switch rebuilds too, and the
        old frame must not stand in for the new one."""
        bird = self.bird_combo.currentText()
        return tuple(self._imagery_ids_for_bird(bird)), self._product_code

    # -- the microwave floater: NRL passes instead of a map -----------------
    # One page of NRL's gallery (18 is its default). A pass is a whole
    # download (a few hundred kB) and a storm gets one every few hours, so
    # a page reaches back a day or two. Fixed rather than read off the rail's
    # loop depth: there is no loop here, and the rail hides those dials.
    _MW_MAX_PASSES = PassPanel.COLS * PassPanel.ROWS
    # Passes already downloaded, by NRL URL (the URL names one image for
    # good). The five-minute refresh re-asks NRL for the list and only
    # downloads what is new -- usually nothing -- instead of the whole page.
    _MW_CACHE_KEEP = 96

    _MW_HINT = ("Click a pass to open it · ◄ ► or ← → step through the passes"
                " · Esc back to all passes · scroll to zoom, drag to pan")

    @staticmethod
    def _is_mw_bird(info):
        keys = set((info or {}).get("sectors", {}).values())
        return bool(keys & {"tcweb_floater", "fbmw_floater"})

    @staticmethod
    def _mw_source_of(info):
        """'fb' for FrostByte's own passes (mw_raw), 'nrl' for NRL's."""
        return ("fb" if "fbmw_floater" in (info or {}).get("sectors", {}).values()
                else "nrl")

    def set_mw_platform(self, platform):
        """The card's platform pin (an NRL platform id, or None for whichever
        bird passed most recently). Refetches only when it moved."""
        platform = (platform or "").strip() or None
        if platform == self._mw_platform:
            return
        self._mw_platform = platform
        self._refresh_mw()

    def _set_still_page(self, on):
        """The pass page up (or down): the player bar drops its transport, and
        the line over the map says how this page is worked. Stops a loop that
        was playing on the page before -- there is nothing here to play."""
        on = bool(on)
        if on:
            self._resume_play = False
            t = getattr(self, "_anim_timer", None)
            if t is not None:
                t.stop()
        bar = getattr(self, "player_bar", None)
        if bar is not None:
            bar.set_still_mode(on)
        want = self._MW_HINT if on else _HINT
        if self._hint != want:
            self._hint = want
            self.readout.setText(want)

    def _save_mw_pass(self, panel):
        """⤓ on the pass page: the pass itself, at NRL's full size, as NRL
        drew it -- not a screenshot of the gallery around it."""
        p = panel.current_pass()
        if p is None:
            self._set_caption(note="Nothing to save yet — no pass has landed.")
            return
        try:
            import fb_paths
            start = fb_paths.output_dir("sector_map")
        except Exception:                                    # noqa: BLE001
            start = os.path.expanduser("~")
        when = p.get("when")
        stem = "_".join(re.sub(r"[^A-Za-z0-9]", "", x) for x in (
            getattr(panel._passes, "sid", "") or "mw", p.get("product", ""),
            p.get("platform", ""), p.get("sensor", ""),
            when.strftime("%Y%m%d_%H%M") if when else "") if x)
        path, _f = QFileDialog.getSaveFileName(
            self, "Save this pass", os.path.join(start, stem + ".png"),
            "PNG image (*.png)")
        if not path:
            return
        img = panel.full_image(p)
        ok = bool(img is not None and img.save(path, "PNG"))
        self._set_caption(note=(f"Saved {os.path.basename(path)}" if ok
                                else "Could not write that file."))

    def _on_player_save_requested(self, kind):
        panel = getattr(self, "_mw_panel", None)
        if panel is not None and not panel._cancelled:
            self._save_mw_pass(panel)
            return
        super()._on_player_save_requested(kind)

    def on_view_resized(self):
        """The pass page takes the pane's shape (PassPanel.fit_to_view)."""
        panel = getattr(self, "_mw_panel", None)
        if panel is not None and not panel._cancelled:
            panel.fit_to_view()

    def on_view_key(self, key):
        """The view's key channel: ← → Home End Esc drive the pass gallery."""
        panel = getattr(self, "_mw_panel", None)
        if panel is None or panel._cancelled:
            return False
        return panel.key(key)

    def _mw_announce(self, panel):
        """Caption and bar readout for what the pass page is showing."""
        passes = panel._passes
        bar = getattr(self, "player_bar", None)
        n = len(passes)
        if not n:
            if bar is not None:
                bar.set_still_readout("")
            return
        sid = (passes.sid or "").upper()
        if panel._sel is None:
            p = passes[0]
            base = (f"{sid} · {passes.product} · {n} pass"
                    f"{'es' if n != 1 else ''}, newest first · newest "
                    f"{p.get('ts', '')}")
            readout = f"{n} pass{'es' if n != 1 else ''}"
        else:
            i = panel._sel
            p = passes[i]
            base = (f"{sid} · {p.get('platform', '').upper()} "
                    f"{p.get('sensor', '').upper()} · {passes.product} · "
                    f"{p.get('ts', '')} · pass {i + 1} of {n}")
            readout = f"Pass {i + 1} / {n}"
        src = ("FrostByte · NOAA ATMS"
               if getattr(self, "_mw_source", "nrl") == "fb" else "NRL tcweb")
        self._set_caption(base=base + _frame_age_note(p.get("ts", ""),
                                                      stale_h=6.0)
                          + "  ·  " + src)
        if bar is not None:
            bar.set_still_readout(readout)

    # A storm's pass LIST for one product, by (storm, product, platform).
    # NRL answers a list query in about 4 s, which was most of the wait on a
    # product switch, so lists are kept this long -- and warmed in the
    # background for every product the storm has (_mw_prefetch). The page's
    # own 5-minute refresh always outlives an entry, so it always asks NRL.
    _MW_LIST_TTL_S = 240.0
    # Pass downloads at once. NRL serves one in 1-2 s, so eight fill a page
    # of 18 in three rounds -- and the cards are up before the first lands.
    _MW_DOWNLOADS = 8
    _MW_PREFETCH_LISTS = 2            # list queries at once while warming
    # Warming order: NRL answers one query at a time per client in practice
    # (a foreground list took 4 s alone and 7-8 s beside a warm-up), so the
    # products worth having ready go first and the geostationary
    # passthroughs, which the GOES / Himawari pages already show, go last.
    _MW_PREFETCH_ORDER = ("mw_imager", "mw_sounder", "scat", "rain", "geo")

    def _mw_fg(self):
        """Set while no page fetch is running: the warm-up waits on it, so it
        never slows the product somebody actually picked."""
        ev = self.__dict__.get("_mw_fg_idle")
        if ev is None:
            ev = self.__dict__.setdefault("_mw_fg_idle", threading.Event())
            ev.set()
        return ev

    def _mw_list(self, T, sid, product, platform):
        """recent_products for the page, through the list cache."""
        cache = self.__dict__.setdefault("_mw_list_cache", {})
        key = (sid.lower(), product, platform)
        hit = cache.get(key)
        if hit is not None and time.monotonic() - hit[0] < self._MW_LIST_TTL_S:
            return hit[1]
        recs = T.recent_products(sid, product, platform=platform,
                                 limit=self._MW_MAX_PASSES,
                                 skip_frostbyte=True)
        if recs:                          # a failed query is not an answer
            cache[key] = (time.monotonic(), recs)
        return recs

    def _mw_prefetch(self, T, sid, platform, storm):
        """Warm the list cache for every product this storm has, freshest
        first, a few queries at a time, so the NEXT product picked shows its
        cards at once instead of after NRL's 4 s. Lists only -- the images
        wait for the product to be picked. Once per TTL window per storm, and
        it stops the moment the storm changes or the page goes away."""
        stamps = self.__dict__.setdefault("_mw_prefetch_at", {})
        key = (sid.lower(), platform)
        now = time.monotonic()
        if now - stamps.get(key, -1e9) < self._MW_LIST_TTL_S * 0.8:
            return
        stamps[key] = now

        def _still():
            return (getattr(self, "_alive", True)
                    and getattr(self, "_storm_sel", None) == storm)

        def _run():
            try:
                rows = T.available_products(sid, skip_frostbyte=True)
            except Exception:                                # noqa: BLE001
                return
            prods = []
            for r in rows:                # newest first already
                if platform and r.get("platform") != platform:
                    continue
                if r.get("product") and r["product"] not in prods:
                    prods.append(r["product"])
            order = self._MW_PREFETCH_ORDER
            prods.sort(key=lambda p: (
                order.index(T.PRODUCT_CATALOG.get(p, {}).get("group"))
                if T.PRODUCT_CATALOG.get(p, {}).get("group") in order
                else len(order)))
            from concurrent.futures import ThreadPoolExecutor
            idle = self._mw_fg()

            def _one(prod):
                # Behind any page fetch: wait for it (bounded, so a wedged
                # fetch cannot park the warm-up for good), then re-check.
                idle.wait(60.0)
                if _still():
                    self._mw_list(T, sid, prod, platform)
            with ThreadPoolExecutor(max_workers=self._MW_PREFETCH_LISTS) as pool:
                list(pool.map(_one, prods))
        threading.Thread(target=_run, daemon=True).start()

    def _refresh_mw(self, force=False, debounce_ms=0):
        """Fetch the newest passes of the picked product over the picked storm
        and hand them to the pass page as ONE frame, newest first. Nothing to
        fetch without a storm: the canvas says so instead.

        The page comes up in two steps: the cards (satellite, time, age) as
        soon as the list is known, then each thumbnail as it downloads."""
        panel = getattr(self, "_mw_panel", None)
        if panel is None:
            return
        storm = getattr(self, "_storm_sel", None)
        product = self._product_code
        fb = getattr(self, "_mw_source", "nrl") == "fb"
        # The platform pin is NRL's (its row only shows on that bird).
        platform = None if fb else self._mw_platform
        want = (storm, product, platform, "fb" if fb else "nrl")
        if not force and want == getattr(self, "_mw_want", None):
            return
        self._mw_want = want
        if not storm or not product:
            self._cancel_pending()
            self._imagery_init()
            self._img_token += 1              # drops a fetch still in flight
            self._anim_frames = []
            panel.set_imagery("Pick a storm on the rail (⟳ Storms)\n"
                              "to see its microwave passes.")
            self._settle_imagery("Passive microwave — no storm picked.")
            return
        loading = f"Fetching {product} passes over {storm}…"
        cur = panel._passes
        if not (cur and getattr(cur, "want", None) == want):
            # A different product (or bird, or storm): the old passes must not
            # stand in for the new ones while they load. Only the refresh of
            # the page already up keeps it on screen.
            panel.set_imagery(loading)
        cache = self.__dict__.setdefault("_mw_pass_cache", OrderedDict())
        lock = self.__dict__.setdefault("_mw_pass_lock", threading.Lock())

        def _worker(token):
            def _live():
                return (getattr(self, "_alive", True)
                        and token == getattr(self, "_img_token", None))

            def _said(text):
                """A one-frame answer that writes `text` on the canvas."""
                cap = "Passive microwave — " + text.replace("\n", " ")
                return [([(panel, text)], cap)]
            if fb:
                return _fb_page(token, _live, _said)
            idle = self._mw_fg()
            idle.clear()                  # the warm-up stands aside
            try:
                return _page(token, _live, _said)
            finally:
                idle.set()

        def _fb_page(token, _live, _said):
            """FrostByte's own passes: `mw_raw.py build` in a child process
            (matplotlib is not the GUI thread's to share), read line by line.
            Its plan puts the cards up; each finished render fills one in."""
            import datetime as _dt
            import importlib.util
            import subprocess
            import numpy as _np
            from PIL import Image as _PIL
            spec = importlib.util.find_spec("mw_raw")
            if spec is None or not spec.origin:
                return _said("FrostByte's microwave engine (mw_raw.py) "
                             "is missing from this install.")
            cmd = [sys.executable, spec.origin, "build", "--storm", str(storm),
                   "--product", product, "--hours", "36",
                   "--max-passes", str(self._MW_MAX_PASSES),
                   "--look", "minimal", "--nice", "10"]
            # The child lowers its own priority (--nice): a preexec_fn runs
            # Python between fork and exec, which can deadlock a process with
            # this many threads.
            env = dict(os.environ, OMP_NUM_THREADS="1",
                       OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1")
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True,
                                        env=env)
            except OSError as e:
                return _said(f"Couldn't start the microwave engine ({e}).")
            order, cards, sid = [], {}, str(storm).lower()
            why = ""

            def _key(platform_, when):
                return f"{platform_}@{str(when)[:16]}"

            def _meta(platform_label, when_s, sensor="ATMS", **extra):
                try:
                    when = _dt.datetime.fromisoformat(str(when_s)[:19])
                    ts = when.strftime("%Y-%m-%d %H:%M UTC")
                except ValueError:
                    when, ts = None, str(when_s)
                return dict({"url": None, "raw": None, "thumb": None,
                             "pending": True, "platform": platform_label,
                             "sensor": sensor or "ATMS", "product": product,
                             "when": when, "ts": ts, "coverage": None}, **extra)

            def _frame(final=False):
                ps = [cards[k] for k in order if k in cards
                      and not (final and cards[k].get("pending"))]
                out = _MwPassSet(ps, sid, product)
                out.want = want
                return [([(panel, out)], "")]
            last = 0.0
            try:
                for line in proc.stdout:
                    if not _live():
                        proc.terminate()
                        return []
                    kind, _, body = line.strip().partition(" ")
                    if kind not in ("MWPLAN", "MWPASS", "MWSKIP", "MWDONE"):
                        continue
                    try:
                        obj = json.loads(body)
                    except ValueError:
                        continue
                    if kind == "MWDONE":
                        why = obj.get("why") or why
                        continue
                    if kind == "MWPLAN":
                        for p in obj:
                            k = _key(p["platform"], p["time"])
                            order.append(k)
                            cards[k] = _meta(p.get("label") or p["platform"],
                                             p["time"], p.get("sensor"))
                        self._emit_imagery(_frame(), "", token)
                        continue
                    # The plan's own instant: a cached render may carry one a
                    # propagation step away from this run's prediction.
                    k = _key(obj.get("platform", ""),
                             obj.get("plan_time") or obj.get("time", ""))
                    if kind == "MWSKIP":
                        cards.pop(k, None)
                    else:
                        png = obj.get("png")
                        with lock:
                            hit = cache.get(png)
                        if hit is None:
                            try:
                                with open(png, "rb") as fh:
                                    raw = fh.read()
                                im = _PIL.open(BytesIO(raw)).convert("RGB")
                                im.thumbnail((440, 500))
                                thumb = _qimage_from_array(_np.asarray(im))
                            except Exception:                # noqa: BLE001
                                cards.pop(k, None)
                                continue
                            cov = obj.get("coverage")
                            hit = _meta(obj.get("platform_label")
                                        or obj.get("platform", ""),
                                        obj.get("time", ""),
                                        obj.get("sensor"), url=png, raw=raw,
                                        thumb=thumb, pending=False,
                                        coverage=(None if cov is None
                                                  else 100.0 * float(cov)))
                            with lock:
                                cache[png] = hit
                                while len(cache) > self._MW_CACHE_KEEP:
                                    cache.popitem(last=False)
                        if k not in order:
                            order.append(k)
                        cards[k] = hit
                    if time.monotonic() - last >= 0.35:
                        self._emit_imagery(_frame(), "", token)
                        last = time.monotonic()
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:                            # noqa: BLE001
                    pass
            if not _live():
                return []
            out = _frame(final=True)
            if not out[0][0][0][1]:
                if why:
                    return _said(f"No {product} passes over "
                                 f"{str(storm).upper()}:\n{why}.")
                return _said(f"No pass over {str(storm).upper()} in the "
                             f"last 36 h saw the storm\n(or the data has "
                             f"not been posted yet).")
            return out

        def _page(token, _live, _said):
            import datetime as _dt
            import numpy as _np
            from PIL import Image as _PIL
            from concurrent.futures import ThreadPoolExecutor, as_completed
            import sat_tcweb as T
            sid = str(storm).strip()
            if not re.match(r"^[a-z]{2}\d{6}", sid.lower()):
                hit = T.resolve_storm(sid)
                if hit is None:
                    return _said(f"NRL has no live storm matching {storm}.")
                sid = hit["id"]
            recs = self._mw_list(T, sid, product, platform)
            if not _live():
                return []
            if not recs:
                plat = f" from {platform.upper()}" if platform else ""
                return _said(f"No {product} pass{plat} for {sid.upper()}\n"
                             f"in the NRL tcweb archive.")

            def _meta(rec):
                when = None
                try:
                    when = _dt.datetime.fromisoformat(
                        str(rec.get("product_date", "")).replace("Z", ""))
                    ts = when.strftime("%Y-%m-%d %H:%M UTC")
                except ValueError:
                    ts = str(rec.get("product_date") or "")
                try:
                    cov = float(rec.get("coverage"))
                    cov = cov * 100.0 if cov <= 1.0 else cov
                except (TypeError, ValueError):
                    cov = None
                return {"url": rec["product_url"], "raw": None, "thumb": None,
                        "pending": True,
                        "platform": str(rec.get("platform") or ""),
                        "sensor": str(rec.get("sensor") or ""),
                        "product": str(rec.get("product") or product),
                        "when": when, "ts": ts, "coverage": cov}

            def _fetch(rec):
                if not _live():
                    return None
                raw = T.download_bytes(rec)
                if not raw or not _live():
                    return None
                try:
                    im = _PIL.open(BytesIO(raw)).convert("RGB")
                    im.thumbnail((440, 500))
                    thumb = _qimage_from_array(_np.asarray(im))
                except Exception:                            # noqa: BLE001
                    return None
                return dict(_meta(rec), raw=raw, thumb=thumb, pending=False)

            pending = {r["product_url"]: _meta(r) for r in recs}
            failed = set()

            def _frame(final=False):
                with lock:
                    ps = [cache.get(r["product_url"])
                          or (None if final or r["product_url"] in failed
                              else pending[r["product_url"]])
                          for r in recs]
                ps = _MwPassSet([p for p in ps if p is not None], sid, product)
                ps.want = want
                return [([(panel, ps)], "")]

            with lock:
                todo = [r for r in recs if r["product_url"] not in cache]
            if todo:
                # The cards first, then each thumbnail as it lands (newest
                # first: they are submitted in page order).
                self._emit_imagery(_frame(), "", token)
                last = time.monotonic()
                with ThreadPoolExecutor(max_workers=self._MW_DOWNLOADS) as pool:
                    futs = {pool.submit(_fetch, r): r for r in todo}
                    for f in as_completed(futs):
                        g = f.result()
                        if g is None:
                            failed.add(futs[f]["product_url"])
                        else:
                            with lock:
                                cache[g["url"]] = g
                                cache.move_to_end(g["url"])
                        if not _live():
                            return []
                        if time.monotonic() - last >= 0.35:
                            self._emit_imagery(_frame(), "", token)
                            last = time.monotonic()
                with lock:
                    while len(cache) > self._MW_CACHE_KEEP:
                        cache.popitem(last=False)
            out = _frame(final=True)
            if not out[0][0][0][1]:
                return _said(f"Couldn't download the {product} passes for "
                             f"{sid.upper()} from NRL.")
            self._mw_prefetch(T, sid, platform, storm)
            # ONE frame, caption left to the page (_mw_announce): it knows
            # whether the gallery or a single pass is up.
            return out

        self._fetch_soon(_worker, loading, debounce_ms=debounce_ms)

    def _update_colorbar(self):
        """The flat map's legend for whatever `_img_want` says is draped: a
        scale for the channels and the Sandwich, a scene key for the RGB
        recipes and GeoColor (see _flat_colorbar_spec). `_img_want` is set
        in _refresh_imagery alongside the fetch this callback is answering,
        so by the time _on_imagery_ready calls this it names the frame just
        drawn.

        Never fatal: this runs on every landed frame, and a legend that
        cannot be built is a legend not shown, not a frame the reader
        loses."""
        strip = getattr(self, "colorbar_strip", None)
        if strip is None:
            return
        # Microwave floater passes (_refresh_mw) never touch _img_want -- it
        # is only _refresh_imagery's, for the fixed-geography panel -- so a
        # stale value from the last fixed-geography look must not paint a
        # leftover legend over an NRL pass it has nothing to do with.
        if getattr(self, "_geo_panel", None) is None:
            strip.clear()
            return
        want = getattr(self, "_img_want", None)
        if not want:
            strip.clear()
            return
        sat_id, product = want[0][0], want[2]
        try:
            if sat_id in _EUMETVIEW_LAYERS:
                # A EUMETView bird is draped in WMS layers, not SLIDER
                # tiles, and asking _slider_product_for about its codes
                # would answer GeoColor for every one of them.
                hit = _EUMETVIEW_BY_CODE.get(sat_id, {}).get(
                    (product or "").strip())
                pid, label = hit if hit else ("", _EUMETVIEW_LAYERS[sat_id][2])
            else:
                pid, label, unavail = _slider_product_for(sat_id, product)
                if unavail:
                    # The ask could not be served and GeoColor is up in its
                    # place; the key must describe what is DRAWN.
                    label = "GeoColor"
            spec = _flat_colorbar_spec(pid, label)
        except Exception:                                      # noqa: BLE001
            spec = None
        if spec is None:
            strip.clear()
            return
        if spec[0] == "chips":
            strip.set_chips(spec[1], spec[2])
        else:
            strip.set_scale(*spec[1:])
        strip.setVisible(True)
        self._hover_value_show()        # a new ladder: put the marker back on it

    def _hover_value_at(self, scene_pos):
        """The number the legend's marker stands at, under the cursor.

        A thermal band or the Sandwich reads the COUNTS behind the frame on
        screen (fetch_map_values) -- never the color, which the IR table
        repeats and the Sandwich multiplies into GeoColor. A reflective band
        reads its own grey, which is exactly what its ladder ("relative
        brightness") claims. A Meteosat off EUMETView is EUMETSAT's picture
        on EUMETSAT's palette, with nothing behind it to read, and a product
        that fell back to GeoColor has no ladder of its own: both say
        nothing rather than something wrong."""
        panel = getattr(self, "_geo_panel", None)
        want = getattr(self, "_img_want", None)
        hit = self._hover_pixel(scene_pos)
        if panel is None or not want or hit is None or hit[0] is not panel:
            return None
        _p, qimg, ix, iy = hit
        sat_id, product = want[0][0], want[2]
        if sat_id in _EUMETVIEW_LAYERS:
            return None
        pid, _label, missing = _slider_product_for(sat_id, product)
        if missing:
            return None
        if _value_product(sat_id, pid) is not None:
            plane = self._value_plane(panel, qimg, self._shown_frame_ts())
            if plane is None:
                return None
            counts, ok = plane
            if counts.shape != (qimg.height(), qimg.width()) or not ok[iy, ix]:
                return None
            t = float(_ir_bt_from_counts(counts[iy, ix])) - 273.15
            return t, f"{t:.1f}\u00b0C"
        c = qimg.pixelColor(ix, iy)
        if c.alpha() == 0:
            return None
        r, g, b = c.red(), c.green(), c.blue()
        if max(r, g, b) - min(r, g, b) > 6:
            return None                 # an echo or a flash over it, not the band
        v = (r + g + b) / 765.0
        return v, f"{v:.2f}"

    def set_product(self, code, refresh=True):
        """Drape the map in `code` (a satellite-card product code). Returns
        whether it changed; `refresh=False` adopts it without fetching, for a
        caller about to trigger a rebuild that fetches anyway.

        The fetch settles first (_DEBOUNCE_MS): this is the one path a user can
        fire a dozen times a second, by holding an arrow key on the menu."""
        code = (code or "").strip() or None
        if code == self._product_code:
            return False
        self._product_code = code
        if refresh:
            self._refresh_imagery(force=True, debounce_ms=self._DEBOUNCE_MS)
        return True

    def _refresh_imagery(self, force=False, debounce_ms=0):
        bird = self.bird_combo.currentText()
        panel = self._geo_panel
        if panel is None and getattr(self, "_mw_panel", None) is not None:
            self._refresh_mw(force=force, debounce_ms=debounce_ms)
            return
        if panel is None:
            self._settle_imagery(
                "This bird has no fixed-geography sectors \u2014 pick a "
                "full-disk or floater view from the list.")
            return
        ids = self._imagery_ids_for_bird(bird)
        if not ids:
            self._settle_imagery(
                "No live imagery for this bird \u2014 the NRL microwave "
                "floaters are polar orbiters.")
            return
        product = self._product_code
        # The overlays are part of WHAT IS SHOWING, so they belong in the key:
        # flipping GLM or Radar has to refetch rather than leave the last bare
        # frame up, and the still cache must not answer an overlaid request
        # with the plain frame it stored earlier.
        glm_on = bool(getattr(self, "_overlay_glm", False))
        radar_on = bool(getattr(self, "_overlay_radar", False))
        want = (tuple(ids), tuple(round(v, 3) for v in panel.extent), product,
                glm_on, radar_on)
        fresh = (time.monotonic() - getattr(self, "_last_preview_at", 0.0)
                 <= self._STALE_S)
        # The panel identity is part of "already showing this": Himawari-9 and
        # Himawari-9 (SLIDER) carry the same sector boxes, so a switch between
        # them rebuilds the scene without changing the bird's ids or extent --
        # and the FRESH MapPanel would otherwise be left bare.
        if (not force and want == getattr(self, "_img_want", None) and fresh
                and getattr(self, "_img_panel", None) is panel):
            return
        self._img_want, self._img_panel = want, panel
        # Seen this one recently? Put that frame straight back up, so stepping
        # through the product menu and back never leaves the LAST channel on
        # screen while the new one loads.
        #
        # It does not end there any more: what the cache holds is one still,
        # and what the player holds is a loop. Returning early would quietly
        # drop the animation to a single frame -- play would do nothing and the
        # scrubber would read "1 / 1" -- so the still is a bridge and the loop
        # is fetched behind it. That also keeps the two honest with each other:
        # the frames the player scrubs always came from one fetch.
        hit = self._cached_frame(want)
        # The piece of sky this is, riding right behind the bird on both the
        # caption and the data bar ('GOES-West (GOES-18) · POLO · Sandwich').
        # (Looked up, not called outright: the preview tests borrow this
        # method onto stand-in hosts that carry no sector list.)
        label_of = getattr(self, "_view_label", None)
        where = label_of(bird) if callable(label_of) else ""
        who = f"{bird} \u00b7 {where}" if where else bird
        loading = (f"Loading {who} · "
                   f"{preview_product_label(ids[0], product)}…")
        if hit is not None:
            self._drape_cached([(panel, hit[0])], hit[1], hit[2])
            loading = f"{hit[1]}  ·  loading the loop…"
        ext = list(panel.extent)
        out_w, out_h = panel.width, panel.height
        # The share of the drape the latitude column and the data bar (with
        # the longitudes over it) cover; the GLM strike clock is set inside
        # them (MapPanel.corner_inset).
        inset = ((0.0, 0.0) if not hasattr(panel, "corner_inset") else
                 tuple(float(v) / max(1.0, float(d)) for v, d in
                       zip(panel.corner_inset(), (panel.width, panel.height))))

        def _frame(arr, ts, source, no_prod, radar=(), glm=None,
                   glm_window=GLM_PANEL_WINDOW_S):
            """One fetched frame -> ([(panel, QImage)], caption, data bar).

            `radar` and `glm` are the overlay sets for the whole loop; each
            frame takes the radar sweep nearest ITS time and the flashes that
            fell in `glm_window` ending at it (see the overlay helpers).

            The bar is built here rather than parsed back out of the caption:
            the caption grows notes ("night side", "+ 12 GLM flashes", "loading
            the loop") and a second line for the EUMETSAT credit, and none of
            that belongs on a strip whose whole job is what and when."""
            cap = f"{who} \u00b7 {source} \u00b7 {ts}{_frame_age_note(ts)}"
            if no_prod:
                cap += f"  \u00b7  no live {no_prod} on {ids[0]}"
            elif _mostly_dark(arr):
                cap += "  \u00b7  night side \u2014 this channel is dark now"
            when = _ts_to_dt(ts)
            if radar:
                arr = _alpha_over(arr, nearest_overlay(radar, when))
                cap += "  \u00b7  + MRMS reflectivity"
            img = _qimage_from_array(arr)
            if glm:
                n = paint_glm_on_image(img, glm, ext, when,
                                       window_s=glm_window,
                                       left_frac=inset[0],
                                       floor_frac=inset[1])
                cap += (f"  \u00b7  + {n} GLM flash{'es' if n != 1 else ''} "
                        f"({int(glm_window)}s)" if n else
                        "  \u00b7  no GLM flashes in this window")
            if ids[0] in _EUMETVIEW_LAYERS:
                cap += "\n" + _eumetsat_credit()
            # The raster's own width, not the panel's: the fetches clamp what
            # they warp (_MAP_MAX_PX, and a deep loop's _LOOP_BYTES), and the
            # strip's number is what the drape was actually sampled at.
            return ([(panel, img)], cap,
                    (f"{who} \u00b7 {source}", ts,
                     _res_note(ext, arr.shape[1])))

        def _overlays(loop, grid=None, keep_going=None, need=None,
                      span_n=None):
            """The overlay sets for a loop, fetched ONCE and handed to every
            frame in it.

            `need` is the frames that are actually going to be DRAWN -- on a
            refresh most of a loop comes back from the bank with its overlays
            already on it, and re-reading four hours of lightning to decorate
            frames that are finished would cost a minute every few minutes for
            nothing. The window is still taken off the whole loop, so one
            animation samples one span from end to end however many of its
            frames a given build happens to redraw.

            BOTH SIDES COVER THE WHOLE LOOP, which they did not before. The
            echoes were the newest dozen MRMS sweeps -- twenty-four minutes of
            them under four hours of cloud -- and the flashes were a single
            300 s window ending at the newest frame, which is why lightning
            appeared on the last picture and nowhere else. Now the sweeps are
            chosen nearest the frames' own times and the flashes are fetched
            across the span, so each frame still draws only what fell in the
            window ending at IT (a flash drawn at a time it did not happen is
            worse than no flash) -- but every frame has one.

            `span_n` sizes the GLM window for a loop of that many frames when
            only its newest is in hand (the early pass in _work), so the
            newest frame wears the same window before the loop lands as after.
            """
            frames = list(loop or ()) if need is None else list(need)
            got = {"radar": (), "glm": None,
                   "glm_window": GLM_PANEL_WINDOW_S}
            when = [t for t in (_ts_to_dt(f[1]) for f in frames)
                    if t is not None]
            span = [t for t in (_ts_to_dt(f[1]) for f in loop or ())
                    if t is not None] or when
            got["glm_window"] = glm_window_for(
                span if span_n is None else [None] * int(span_n))
            if radar_on and when:
                # On the grid the frames LANDED on: _alpha_over skips an
                # overlay whose shape is not the frame's, and a clamped or
                # budgeted loop is smaller than the panel. `grid` is that
                # shape from the caller -- a loop whose newest slot was held
                # (its raster already dropped) has none to read, and falling
                # back to the PANEL's size there silently dropped the echoes
                # off every frame of a refresh.
                shaped = [f[0].shape[:2] for f in frames
                          if hasattr(f[0], "shape")]
                oh, ow = (shaped[-1] if shaped else
                          (grid or (out_h, out_w)))
                got["radar"] = tuple(fetch_mrms_overlay(
                    ext, ow, oh,
                    min(len(when), self._RADAR_OVERLAY_FRAMES), times=when))
            if glm_on and when:
                got["glm"], got["glm_window"] = fetch_glm_flashes_loop(
                    bird, when, extent=ext, window_s=got["glm_window"],
                    keep_going=keep_going)
            return got

        def _work(token):
            n_frames = getattr(self, "_num_frames", 12)
            # A deep loop is warped smaller (see _LOOP_BYTES). The cache pass
            # and the still come in at the same size, so every frame the
            # player holds is on one grid.
            lw, lh = _loop_raster(out_w, out_h, n_frames)
            # Everything that decides what a frame LOOKS like: `want` carries
            # the bird, the product, the extent and the two overlays, and
            # these carry the grid it was warped onto and the panel it was
            # drawn for. NOT the frame count -- a loop that just got deeper
            # keeps the frames it already had, and the fetch goes for the
            # rest; a raster that moved with it fails the key on its own.
            bank_key = (want, lw, lh, panel)

            def _wanted():
                """Still the newest build of an open panel? Asked between
                every stage below and handed down to every frame and tile
                block, so a build that was superseded stops fetching instead
                of running its loop to the end for nothing (see
                _start_imagery). None back from here means exactly that."""
                return (getattr(self, "_alive", True)
                        and token == getattr(self, "_img_token", None))

            # EACH FRAME IS HELD ONCE. The panel only needs the finished
            # picture, and until now every frame was held twice for the whole
            # build -- the loop kept its raster until the last frame landed
            # while _tick had already made the QImage from it -- and a
            # composite built a third set at the end. With no overlay to add
            # (MRMS and GLM are pulled once the loop is known, and need the
            # rasters), a frame becomes its picture as it lands and the raster
            # goes. Measured on 48 frames at the 2.3 Mpx index view: the build
            # peaked 930 MB over where it started, and now 540, of which 445 is
            # the loop the player keeps.
            plain = not radar_on and not glm_on

            def _hold(f):
                return (_frame(*f), f[1], f[2], f[3])

            if not _wanted():
                return None
            # THE CACHE ANSWERS FIRST, AND IT ANSWERS IN MILLISECONDS.
            #
            # This is the whole of what makes a tile website feel instant: the
            # browser paints what its cache holds the moment the page opens and
            # only then asks the server whether anything moved. FrostByte has
            # had the same cache on disk for a while (_slider_disk_*) but no
            # door that would read it WITHOUT also being willing to download --
            # so a panel opening onto sky it fetched ten minutes ago still sat
            # through a full round of network before drawing anything.
            #
            # Measured on a 15-degree Southeast box: 4.05 s live against 0.16 s
            # out of the cache, same frame. So: paint the cached frame, hand
            # the player its cached loop, and only then go and see what is new.
            # Built ONCE per frame and keyed by timestamp; the partial drapes
            # below re-emit this dict. Seeded from the cached loop, so a
            # refresh for one new scan keeps every frame already on screen
            # instead of collapsing to a still and counting back up from 1.
            #
            # A SEED IS A STAND-IN UNTIL THE LIVE PASS SAYS OTHERWISE, which
            # is what `seeded` tracks (timestamp -> the cache-pass frame).
            # Matched on the timestamp alone, a cached frame used to win over
            # the live one for good: a product whose tiles were not on disk
            # seeds GeoColor under "no live <product>" at the same stamp the
            # real channel then lands at, and the live frame was skipped
            # because its slot was "already built". So the live still and
            # every live frame REPLACE their seed; only a seed the loop hands
            # back itself (a held slot, see fetch_map_imagery_loop's `reuse`)
            # is kept as it stands.
            built, warm_loop, seeded = {}, [], {}
            # ...AND THE BANK ANSWERS BEFORE THE CACHE DOES. The frames from
            # the last build of this same view are already decoded, already
            # warped and already on screen; the disk pass below would only
            # spend tens of seconds making them again. So they go straight
            # back into `built` and into the reuse list, and the pass that
            # reads the cache is skipped entirely -- a refresh for one new
            # scan now costs one frame. See _bank_loop.
            #
            # NOT `seeded`: a banked frame is not a stand-in for anything.
            # It IS the live frame, drawn by the pass that fetched it, so
            # the live loop must hand it back rather than draw over it.
            bank = self._banked_loop(bank_key)
            if len(bank) > 1:
                for ts in sorted(bank):
                    seed, made = bank[ts]
                    built[ts] = made
                    warm_loop.append(seed)
                if _wanted():
                    out = [built[k] for k in sorted(built)][-n_frames:]
                    pairs, cap, strip = out[-1]
                    out[-1] = (pairs, f"{cap}  ·  refreshing…", strip)
                    self._emit_imagery(out, "", token)
            # A banked frame is a FINISHED one -- its fill bird was fetched
            # live and blended in when it was drawn -- so it may be reused on
            # a composite, which a cache-pass seed may not (see
            # fetch_map_imagery_loop_multi's `reuse_blended`). The two never
            # mix: a bank deep enough to use skips the cache pass entirely.
            blended = bool(warm_loop)
            # ONE PLAN PER PASS, still and loop alike (see loop_plan): a
            # still off the 5-minute scan in front of a full-disk loop would
            # be a frame from another clock, and the loop would step back in
            # time when it landed.
            cache_ids, cache_sector = (
                (ids, None) if blended else
                loop_plan(ids, ext, product, cache_only=True))
            warm = (None if blended else
                    fetch_map_imagery_multi(cache_ids, ext, lw, lh, product,
                                            cache_only=True,
                                            keep_going=_wanted,
                                            sector=cache_sector))
            if warm is not None:
                if hit is None:
                    pairs, cap, strip = _frame(*warm)
                    self._emit_imagery(
                        [(pairs, f"{cap}  \u00b7  refreshing\u2026", strip)],
                        "", token)
                warm = None
                cached = fetch_map_imagery_loop_multi(
                    cache_ids, ext, lw, lh, product, num_frames=n_frames,
                    cache_only=True, keep_going=_wanted,
                    sector=cache_sector)
                if len(cached) > 1 and _wanted():
                    # Bare, like the still below: MRMS and GLM are network, and
                    # this is the pass that promised not to be.
                    for f in cached:
                        built[f[1]] = _frame(*f)
                        # A plain build keeps the seed's picture only: the
                        # loop matches a held slot on its stamp, and the
                        # finish reuses `built` (see `plain`).
                        seed = (None,) + tuple(f[1:]) if plain else f
                        seeded[f[1]] = seed
                        warm_loop.append(seed)
                    out = [built[k] for k in sorted(built)]
                    pairs, cap, strip = out[-1]
                    out[-1] = (pairs, f"{cap}  \u00b7  refreshing\u2026", strip)
                    self._emit_imagery(out, "", token)
                cached = out = None     # nothing here may pin the rasters
            # THE NEWEST FRAME FIRST, then the loop behind it. A 12-frame loop
            # is a dozen tile blocks off a shared public service -- half a
            # minute cold -- and waiting for all of them meant the map sat
            # empty for that whole time, launch included: the boot window gives
            # the satellite panel ten seconds and then opens on "Loading\u2026".
            # One still lands in about five, which is inside that budget, so
            # the app now opens with the sky on the map and the loop fills in
            # underneath. Skipped when a cached still is already draped as the
            # bridge (above) -- that frame is doing this job already.
            if not _wanted():
                return None
            live_ids, live_sector = loop_plan(ids, ext, product)
            first, first_bare = None, False
            if hit is None:
                first = fetch_map_imagery_multi(live_ids, ext, lw, lh, product,
                                                keep_going=_wanted,
                                                sector=live_sector)
                if first is not None and _wanted():
                    # Deliberately BARE. This still exists to get something on
                    # screen inside the boot window's ten seconds, and an MRMS
                    # decode plus a GLM pull in front of it would spend that
                    # budget on a frame the loop replaces moments later.
                    if len(built) > 1:
                        # A loop is already up: the new scan JOINS it, the
                        # oldest slot drops off the far end, and nothing the
                        # reader was watching goes away. A slot the cache pass
                        # drew is replaced rather than kept (see `seeded`).
                        if first[1] not in built or first[1] in seeded:
                            built[first[1]] = _frame(*first)
                            seeded.pop(first[1], None)
                            out = [built[k]
                                   for k in sorted(built)][-n_frames:]
                            pairs, cap, strip = out[-1]
                            out[-1] = (pairs,
                                       f"{cap}  ·  refreshing…", strip)
                            self._emit_imagery(out, "", token)
                    else:
                        pairs, cap, strip = _frame(*first)
                        first_bare = True
                        # Say the animation is still coming. Play works off
                        # the frames that have landed, so pressing it on the
                        # still looks like a dead button unless the caption
                        # owns up.
                        self._emit_imagery(
                            [(pairs, f"{cap}  ·  loading the loop…", strip)],
                            "", token)
            # THE LOOP FILLS IN AS IT ARRIVES. n_frames is whatever the
            # player's count combo says -- 48 and 96 are on that menu -- and
            # every one of them is a tile block off CIRA, so this is the
            # stretch where the panel used to go quiet with a single still
            # up and a play button that did nothing. Frames are decoded by
            # the time the callback sees them; holding all 48 back until the
            # last one lands was throwing away a minute of watchable
            # animation for nothing.
            #
            # Each frame is built ONCE, into `built`, and every partial
            # drape re-emits that dict's values in slot order. Rebuilding
            # the whole list per tick would be quadratic in a loop this
            # long, and the QImage copy is the expensive half.
            base_cap = (f"{who} · "
                        f"{preview_product_label(ids[0], product)}")
            last_emit = [0.0]
            # ONE TICK AT A TIME. _tick is the loop's progress callback and
            # runs on its worker threads, up to four at once when their frames
            # land together -- which they do, the first slots of a loop finish
            # within milliseconds of each other. Unlocked, each worker saw the
            # others' frames in `landed` before they were in `built` and built
            # the same slot's QImage again (9 MB apiece at the index view, the
            # extra copies thrown away), and each read `last_emit` before any
            # of them wrote it, so several whole-loop drapes reached the GUI
            # thread inside one _PARTIAL_EMIT_S. Held for a dict walk and at
            # most a frame's QImage; the workers' wait is on the network.
            tick_lock = threading.Lock()

            def _tick(done_n, total_n, landed):
                if not _wanted():
                    return      # a superseded build builds no more pictures
                with tick_lock:
                    _tick_one(done_n, total_n, landed)

            def _tick_one(done_n, total_n, landed):
                if not _wanted():
                    return
                note = f"{base_cap}  ·  loading the loop… {done_n}/{total_n}"
                if done_n == 1 or done_n == total_n:
                    print(f"[sector_map] loop {ids[0]} {product or 'default'}: "
                          f"{done_n}/{total_n} frames", file=sys.stderr)
                for f in landed:
                    seed = seeded.get(f[1])
                    if seed is None and f[1] in built:
                        continue            # a live frame, built already
                    if seed is not f:
                        # BARE, like the cached and still passes above: MRMS
                        # and GLM are network and are pulled once for the
                        # whole loop (see _overlays), which cannot be done
                        # until the newest frame is known. The final drape
                        # below replaces these with the overlaid versions --
                        # or reuses them verbatim when no overlay is on. A
                        # plain build's frame arrives as its picture already
                        # (see `plain`).
                        built[f[1]] = (f[0] if isinstance(f[0], tuple)
                                       else _frame(*f))
                    # Either the live frame replaced its seed, or the loop
                    # held the seed itself and so vouched for it.
                    seeded.pop(f[1], None)
                # The last tick is the loop finishing; the real drape is one
                # statement away and carries the overlays, so let it do it.
                now = time.monotonic()
                if done_n >= total_n or len(built) < 2:
                    self._emit_note(note, token)
                    return
                if now - last_emit[0] < self._PARTIAL_EMIT_S:
                    self._emit_note(note, token)
                    return
                last_emit[0] = now
                # Trimmed to the loop length: seeded from the cached loop,
                # `built` can hold the slot the new scan pushed off the end.
                out = [built[k] for k in sorted(built)][-n_frames:]
                # Say how far along ON THE FRAME, not only in the note: the
                # caption the reader sees is whichever frame is showing, so
                # a count parked in the note alone disappears the moment the
                # animation steps off the newest one.
                pairs_l, cap_l, strip_l = out[-1]
                out[-1] = (pairs_l,
                           f"{cap_l}  ·  loading the loop… {done_n}/{total_n}",
                           strip_l)
                self._emit_imagery(out, "", token)

            # THE NEWEST FRAME GETS ITS LIGHTNING FIRST. The loop's overlays
            # can only be pulled once the whole loop has landed (they are
            # chosen by the frames' own times), and on a deep loop that is a
            # minute of tile blocks and then another of GLM granules -- two
            # minutes of a lightning switch that visibly did nothing. The
            # newest frame's time is known now, and its sweep and its one
            # window of flashes are a few granules, so they are fetched
            # alongside the loop and that frame is redrawn the moment they
            # land. The window is the LOOP's (span_n), so the frame does not
            # change look when the full pass redraws it; that pass still
            # redraws it, off the same fetch as every other frame.
            done = [False]

            def _early():
                try:
                    ov = _overlays([first], (lh, lw), _wanted,
                                   span_n=n_frames)
                    if not _wanted():
                        return
                    made = _frame(*first, **ov)
                except Exception as e:                       # noqa: BLE001
                    print(f"[sector_map] early overlays skipped "
                          f"({type(e).__name__}: {e})", file=sys.stderr)
                    return
                with tick_lock:
                    # Never over the finished loop: the final drape carries
                    # every frame's overlays, this only the newest one's.
                    if done[0] or not _wanted():
                        return
                    built[first[1]] = made
                    out = [built[k] for k in sorted(built)][-n_frames:]
                    if out[-1] is made:
                        pairs_l, cap_l, strip_l = made
                        out[-1] = (pairs_l, f"{cap_l}  ·  loading the loop…",
                                   strip_l)
                    self._emit_imagery(out, "", token)

            if (first_bare and not plain
                    and getattr(first[0], "shape", None) is not None):
                threading.Thread(target=_early, daemon=True,
                                 name="sat-early-overlays").start()

            raw_loop = fetch_map_imagery_loop_multi(live_ids, ext, lw, lh,
                                                    product, num_frames=n_frames,
                                                    progress=_tick,
                                                    reuse=warm_loop,
                                                    reuse_blended=blended,
                                                    keep_going=_wanted,
                                                    hold=_hold if plain else None,
                                                    sector=live_sector)
            if not _wanted():
                return None     # before the overlays, which are network too
            if not raw_loop:
                # The still may already be up; don't paint over it with an
                # error the map has just disproved.
                if hit is not None or first is None:
                    return ([], "Live imagery unavailable right now.")
                return [_frame(*first, **_overlays([first], (lh, lw),
                                                    _wanted))]
            # REUSE ONLY WHAT IS STILL TRUE.
            #
            # A frame that came back as its picture (`_hold`) was made from
            # the finished raster: after its SLIDER mate was blended in, with
            # no overlay to add. It is the final frame as it stands, one bird
            # or two -- which is what spares an East+West loop the third full
            # set of QImages it used to be rebuilt into here.
            #
            # A seed the loop held (its raster already dropped) was vouched
            # for by the loop itself, and its picture is in `built`.
            #
            # A frame still carrying its raster needs drawing unless a plain
            # single-bird pass already drew exactly it: never a seed the live
            # pass did not vouch for (see `seeded`), and never with a second
            # bird, because a Meteosat fill bird is only blended IN PLACE
            # after the whole loop lands, while _qimage_from_array COPIES, so
            # a partial-pass picture would ship the primary's unblended limb.
            # Decided BEFORE the overlays are fetched, not after: a frame
            # that is already finished needs no sweep and no flashes, and on a
            # refresh that is almost the whole loop (see _overlays' `need`).
            plan, todo = [], []
            for f in raw_loop:
                if isinstance(f[0], tuple):
                    plan.append((f, f[0]))
                elif f[0] is None and f[1] in built:
                    plan.append((f, built[f[1]]))
                elif (plain and len(ids) == 1 and f[1] in built
                      and f[1] not in seeded):
                    plan.append((f, built[f[1]]))
                elif f[0] is not None:
                    plan.append((f, None))
                    todo.append(f)
            ov = (_overlays(raw_loop, (lh, lw), _wanted, need=todo)
                  if todo else {})
            if not _wanted():
                return None     # the overlays are network; the build moved on
            frames_out, bank_new = [], {}
            for f, made in plan:
                if made is None:
                    made = _frame(*f, **ov)
                frames_out.append(made)
                # BANKED FOR THE NEXT BUILD, as the picture it finished as --
                # overlays and all, which is right: a frame's MRMS sweep is
                # the one nearest ITS time and its flashes fell in the window
                # ending at it, and neither of those moves once the frame is
                # no longer the newest.
                #
                # Except a fallback frame (f[3]: the product had not rendered
                # that slot yet, so this is GeoColor wearing a note). Its slot
                # may have the real channel by now, and fetch_map_imagery_loop
                # will not reuse it either -- so it is not banked, and the next
                # build goes and looks.
                if not f[3]:
                    bank_new[f[1]] = ((None, f[1], f[2], f[3]), made)
            if frames_out:
                last = frames_out[-1]
                self._cache_frame(want, last[0][0][1], last[1], last[2])
            # Under the live token only: a build that has been superseded must
            # not hand its older frames to the one that replaced it.
            if _wanted():
                self._bank_loop(bank_key, bank_new)
            with tick_lock:
                done[0] = True
            return frames_out

        # Name the channel while it loads, not just the bird: with the product
        # combo driving the map, "Loading GOES-East imagery" under a map that
        # still shows the LAST product doesn't say which one you're waiting on.
        self._fetch_soon(_work, debounce_ms=debounce_ms, loading=loading)

    # -- live mesoscale-floater positions (fetched off-thread from S3) -----
    def _start_meso_fetch(self, bird):
        side = "east" if "east" in bird.lower() else \
               "west" if "west" in bird.lower() else None
        if side is None or self._meso_inflight == bird:
            return                          # already walking S3 for this bird
        for key, btn in self._side_buttons.items():
            if "meso" in key:
                btn.setText(btn._full_label + "  · locating…")
        self._meso_inflight = bird
        import threading

        def _work():
            try:
                import sat
                data = sat.live_meso_sectors(side)
            except Exception as e:          # network/S3/import failure -> silent
                data = {"_error": str(e)}
            try:
                if getattr(self, "_alive", False):
                    sig = getattr(self, "_meso_sig", None)
                    if sig is not None:
                        sig.ready.emit(bird, data)
            except (RuntimeError, AttributeError):
                pass

        threading.Thread(target=_work, daemon=True).start()

    def _on_meso_ready(self, bird, data):
        if not self._alive:
            return
        if self._meso_inflight == bird:
            self._meso_inflight = None
        # Matched on the BIRD, not on a per-rebuild token: the region drill-down
        # rebuilds the scene constantly, and a token would throw away a perfectly
        # good fetch every time the user stepped in or out of a region.
        if bird != self.bird_combo.currentText() or self._geo_panel is None:
            return
        self._meso_data = data
        self._meso_at = time.monotonic()
        self._meso_bird = bird
        self._draw_meso_boxes(bird)

    def _draw_meso_boxes(self, bird):
        """Label the floater rows and draw their footprints from the located
        positions. Split out of _on_meso_ready so a rebuild that already has
        fresh positions (drilling into a region and back) redraws them instead
        of walking S3 again."""
        data = getattr(self, "_meso_data", None)
        if data is None or self._geo_panel is None:
            return
        # Clear whatever was drawn last. A rebuild has already emptied the
        # scene, so this is a no-op on that path -- but a second locate without
        # one (a refresh while the same page is up) would otherwise leave the
        # old footprint sitting beside the new one, which is the one thing a
        # box saying where a sector is scanning must never do.
        for old_item in [it for it in self.scene.items()
                         if isinstance(it, MesoFootprintItem)]:
            try:
                self.scene.removeItem(old_item)
            except RuntimeError:
                pass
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
            # remember the live box so the preview can crop imagery to where
            # this meso is actually scanning (combo selection + hover)
            box = info.get("box")
            if box and len(box) == 4:
                self._meso_live_boxes[region] = (list(box), valid)
            # draw the true footprint when it falls on the visible basemap
            corners = info.get("corners") or []
            in_view = (pe[0] - 1 <= clon <= pe[1] + 1
                       and pe[2] - 1 <= clat <= pe[3] + 1)
            if label and in_view and len(corners) == 4:
                pts = [panel.pos_for(lo, la) for lo, la in corners]
                self.scene.addItem(
                    MesoFootprintItem(region, label, (clat, clon),
                                      valid, pts, self, box=box))
                drew = True
        # A footprint can reach past the basemap edge (off-nadir mesos tilt into
        # Canada); refit so it's fully visible — but only if the user hasn't
        # already zoomed/panned during the fetch.
        if drew and getattr(self.view, "_fitted", False):
            self.view.fit_all()


    # -- live storm-floater positions (b-decks, fetched off-thread) --------
    def _start_storm_fetch(self):
        if self._storm_inflight:
            return
        self._storm_inflight = True
        key = self._storm_floater[0] if self._storm_floater else None
        btn = self._side_buttons.get(key)
        if btn is not None:
            btn.setText(btn._full_label + "  · locating storms…")
        import threading

        def _work():
            try:
                import sat
                data = sat.live_storm_sectors()
            except Exception as e:          # network/import failure -> silent
                data = {"_error": str(e)}
            # Guarded like the meso fetch: a b-deck read can outlive the
            # panel (and the app), and an emit on a deleted _MesoSignals at
            # interpreter shutdown took test_satrad_rail down with exit 139.
            try:
                if getattr(self, "_alive", False):
                    sig = getattr(self, "_storm_sig", None)
                    if sig is not None:
                        sig.ready.emit("", data)
            except (RuntimeError, AttributeError):
                pass

        threading.Thread(target=_work, daemon=True).start()

    def _on_storms_ready(self, _tag, data):
        if not self._alive:
            return
        self._storm_inflight = False
        self._storm_error = (data.get("_error", "unreachable")
                             if isinstance(data, dict) else "")
        if self._storm_error:               # nothing to draw; next rebuild retries
            self._storm_data, self._storm_at = None, 0.0
        else:
            self._storm_data, self._storm_at = list(data or []), time.monotonic()
        cb = getattr(self, "storms_located_cb", None)
        if callable(cb):
            try:
                cb(not self._storm_error)
            except Exception:
                pass
        if self._storm_floater and self._geo_panel is not None \
                and self._zoom is None:
            self._draw_storm_boxes()     # with no data: clears, recaptions

    def storms_in_view(self):
        """(storm, lon) for every located system whose CENTER is on the map
        now, `lon` shifted into the panel's own frame -- Himawari's runs
        80..200, so a storm at 170W is 190 here."""
        panel = self._geo_panel
        if panel is None:
            return []
        pe, out = panel.extent, []
        for st in (self._storm_data or []):
            lat = float(st["lat"])
            for lon in (st["lon180"], st["lon180"] + 360.0,
                        st["lon180"] - 360.0):
                if pe[0] <= lon <= pe[1] and pe[2] <= lat <= pe[3]:
                    out.append((st, lon))
                    break
        return out

    def _draw_storm_boxes(self):
        """One footprint and one list row per storm on this map."""
        if not self._storm_floater or self._geo_panel is None:
            return
        panel = self._geo_panel
        skey, slabel = self._storm_floater
        for it in list(self.scene.items()):      # a refetch redraws in place
            if isinstance(it, StormFootprintItem):
                self.scene.removeItem(it)
        self._clear_storm_rows()
        self._storm_boxes = {}
        seen = self.storms_in_view()
        btn = self._side_buttons.get(skey)
        if btn is not None:
            n = len(seen)
            btn.setText(btn._full_label + (
                "  · (storm list unreachable)"
                if getattr(self, "_storm_error", "") else
                f"  · {n} storm{'s' if n != 1 else ''} on this map" if n
                else "  · (no active storms here)"))
        rows = []
        for st, lon in seen:
            lat = float(st["lat"])
            half = (st["box"][1] - st["box"][0]) / 2.0
            box = [lon - half, lon + half, lat - half, lat + half]
            desig = st.get("desig") or ""
            name = st.get("name") or st["id"]
            title = (name if not desig or name.upper() == desig.upper()
                     else f"{name} ({desig})") + " floater"
            # Drawn only where the map is. A storm near the frame's edge --
            # Rachel at 19N under the CONUS page -- has a 15-degree box that
            # hangs well past it, and the fit measures every item on the
            # scene: the next refit (any resize; the rail re-laying out after
            # a sector pick is one) shrank the whole map to make room for a
            # box that is hidden until hovered and off the imagery anyway.
            # The floater still fetches the whole `box`; only the drawing is
            # cut, at the frame's own edge.
            rect = panel.rect_for(box).intersected(panel.scene_rect())
            item = StormFootprintItem(skey, st, title, rect,
                                      panel.pos_for(lon, lat), self, box=box,
                                      on_top=not self._region)
            self._storm_boxes[item.key] = (box, st, title)
            self.scene.addItem(item)
            rows.append((item.key, title))
        self._add_storm_rows(rows)
        # Born hidden unless the cursor is already on this map, like every
        # other piece of aiming furniture.
        refresh = getattr(self, "_hover_boxes_refresh", None)
        if callable(refresh):
            refresh()
        self._rehighlight()

    def _clear_storm_rows(self):
        for w in getattr(self, "_storm_row_widgets", []):
            try:
                self.side_box.removeWidget(w)
                w.hide()                 # see _clear_side: a merely-removed
                w.setParent(None)        # child keeps painting until deleted
                w.deleteLater()
            except RuntimeError:
                pass                     # already gone with a rebuilt list
        for k in [k for k in self._side_buttons if "@" in k]:
            self._side_buttons.pop(k, None)
        self._storm_row_widgets = []

    def _add_storm_rows(self, rows):
        """'ACTIVE STORMS' rows, slotted in above the list's trailing stretch
        (the fetch lands after _rebuild has finished the list)."""
        self._storm_row_widgets = []
        if not rows:
            return
        at = max(0, self.side_box.count() - 1)
        h = QLabel("ACTIVE STORMS")
        h.setStyleSheet(f"color:{PAL['muted']}; font-weight:bold; "
                        f"font-size:11px; margin-top:4px;")
        self.side_box.insertWidget(at, h)
        self._storm_row_widgets.append(h)
        for i, (key, title) in enumerate(rows, 1):
            b = SideButton(key, title, self)
            b.setText(b.fontMetrics().elidedText(
                title, Qt.TextElideMode.ElideRight,
                getattr(self, "_side_elide_px", 186)))
            b.clicked.connect(lambda _c, k=key: self.on_pick_storm(k))
            self.side_box.insertWidget(at + i, b)
            self._side_buttons[key] = b
            self._storm_row_widgets.append(b)

    def set_storm(self, arg):
        """The storm the card is aimed at ('WP242026', '24W', a name, or
        None): its footprint and row wear the selection."""
        self._storm_sel = str(arg).strip() if arg else None
        self._rehighlight()

    def _highlight(self, key):
        super()._highlight(key)
        sel = getattr(self, "_storm_sel", None)
        on_floater = storm_floater_key(key)
        for k, (_box, st, _t) in getattr(self, "_storm_boxes", {}).items():
            hit = bool(on_floater and sel and storm_matches(st, sel))
            item = self._box_item(k)
            if item is not None:
                item.set_selected(hit)
            if hit:
                self._mark_side_selected(k, keep=True)


# ---------------------------------------------------------------------------
# Radar picker (NOAA MRMS + the RainViewer worldwide composite)
# ---------------------------------------------------------------------------
# Radar regions -- the drill-down groups. TWO catalogs, grouped separately and
# never against each other: the MRMS mosaics and the RainViewer worldwide
# regions overlap on the ground (Guam sits inside any sane Asia box), and a
# group that claimed across them would strand a US domain on a page the US
# index doesn't draw.
#
# MRMS is the awkward one: every bit of US radar clutter is INSIDE CONUS --
# eleven SPC sectors plus chase alley stacked over the lower 48 -- so the split
# has to be within it. The SPC boxes are ~25 deg wide and overlap by design, so
# these are drawn generously: a sector joins the first region holding 60% of
# it, which puts the Midwest with the Plains and the Great Lakes with the East,
# the way the mesoanalysis sectors actually read. CONUS itself is claimed by
# nothing and stays a direct pick, which is right -- it's the whole mosaic, not
# a member of anything.
RADAR_REGIONS = OrderedDict((
    ("Western US",  [-130.0, -99.0, 27.0, 52.0]),
    ("Central US",  [-111.0, -88.0, 24.0, 52.0]),
    ("Eastern US",  [-93.0, -64.0, 24.0, 52.0]),
    ("Alaska",      [-173.0, -128.0, 50.0, 73.0]),
))

# The worldwide half has the opposite problem: the regions are spread over the
# globe, and at world scale a 25-deg box is 100 px. So they group by continent
# and get a view of their own, and the ones no group claims -- Canada, Mexico,
# South America, Southern Africa, the Middle East -- are big enough to stay
# direct picks on the world map itself.
RADAR_WORLD_REGIONS = OrderedDict((
    ("Europe",         [-13.0, 34.0, 33.0, 73.0]),
    ("Asia",           [64.0, 150.0, -10.0, 55.0]),
    ("Australia / NZ", [105.0, 180.0, -50.0, 0.0]),
))

# Frame for the world index when radar_world.py can't be read for its own
# 'world' extent. -179.9/179.9 rather than -180/180 on purpose: the RainViewer
# tile grid has no column past the dateline, and asking for one 404s.
_WORLD_FRAME = [-179.9, 179.9, -60.0, 72.0]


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


class RadarMapDialog(_MapImageryMixin, _BaseMapDialog):
    """Pick a radar region on a map that reaches past the US.

    Four levels, coarsest first: the WORLD index (the RainViewer regions as
    boxes, their continents as tiles, and the United States as one tile), the
    US index (today's CONUS map with the SPC sector boxes + chase alley and the
    OCONUS domains — Alaska/Hawaii/PR/Guam — as COD-style insets below), a
    single region's own view, and (embedded panel) one box's own drilled-in
    frame with the echoes fetched at ITS extent — a sub-sector cell included. It opens on the US index, because that is what
    the GUI's own combo opens on; Back steps out one level at a time.

    picked_key is the radar_mrms.py / radar_world.py region key (== the GUI
    combo's itemData) — OR, for the quadrant sub-sectors and shift-drawn boxes,
    picked_key is '__custom__', picked_extent carries the box, and picked_world
    says which renderer can reach it (--extent works on both scripts, but MRMS
    only has grids over its own mosaics)."""

    hover_boxes = True    # the echoes are the point; the boxes are the instrument

    # The world index's way into the US. Short on purpose: a region tile's tag
    # is drawn inside its own box, and this one sits over the busiest, brightest
    # part of the map -- the whole MRMS mosaic lit up with echoes. "NOAA MRMS"
    # is already on the header row, the crumb and the tile's tooltip.
    _US_SCOPE = "United States"

    def __init__(self, parent=None):
        super().__init__(parent, "Select radar region on map")
        self.allow_custom_drag = True
        self.picked_world = False
        self._hint = ("Hover a sector · click to select · right-click for "
                      "overlapping sectors · SHIFT-drag draws a custom box · "
                      "scroll to zoom, drag to pan")
        self.readout.setText(self._hint)
        regions = load_radar_regions()
        world = load_world_radar_regions()
        wtitles = load_world_radar_titles()
        self.top_row.addWidget(QLabel(
            "NOAA MRMS mosaics (US) + RainViewer worldwide composite"))
        self.back_btn.setToolTip("Back out one level")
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

        self._frame_extent = [self._conus_extent[0] - 2, self._conus_extent[1] + 2,
                              self._conus_extent[2] - 2, self._conus_extent[3] + 2]
        # CONUS itself is a pickable box too (the full mosaic).
        conus_boxes["conus"] = ("CONUS", self._conus_extent)
        self._mrms_count = len(conus_boxes) + len(insets)
        self._mrms_keys = set(conus_boxes) | {k for k, _l, _b in insets}
        # Where a --extent MRMS render has a grid to crop: the CONUS frame plus
        # every OCONUS domain box. The ak_* sub-boxes ride along harmlessly --
        # they sit inside the Alaska mosaic either way. A box drawn anywhere
        # else is RainViewer's (see on_pick_custom).
        self._mrms_domains = ([self._conus_extent]
                              + [box for _k, _l, box in insets])

        # The worldwide half. The global composite is deliberately NOT a box:
        # it covers the entire frame, so on the map it would swallow every
        # hover, and back when a pick could carry a render order with it, a
        # stray click on open ocean meant a global one. It rides the side
        # list instead.
        self._world_boxes = {k: (wtitles.get(k, k), list(v))
                             for k, v in world.items() if k != "world"}
        self._world_side = ({"world": wtitles.get("world", "Global Composite")}
                            if "world" in world else {})
        self._world_frame = list(world.get("world") or _WORLD_FRAME)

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
        self._conus_boxes = conus_boxes
        self._inset_parents, self._inset_children = parents, children
        # Every catalog box by key, for the drill-in (a pick can come off the
        # map, an inset, or a side row at any level). The quadrant cells are
        # not in here -- they only exist while the grid is switched on, and
        # enter_zoom reads them off _quads.
        self._all_boxes = {k: list(b) for k, (_l, b) in conus_boxes.items()}
        for key, _label, box in insets:
            self._all_boxes[key] = list(box)
        for key, (_label, box) in self._world_boxes.items():
            self._all_boxes.setdefault(key, list(box))

        # Same drill-down as the satellite pickers, with the twist that all the
        # radar clutter lives INSIDE CONUS: the regions split the lower 48 (see
        # RADAR_REGIONS), the Alaska sub-domains become their own region, and
        # CONUS / Hawaii / PR / Guam are whole-domain picks that belong to no
        # region and stay on the index.
        allboxes = dict(conus_boxes)
        for key, label, box in insets:
            allboxes[key] = (label, list(box))
        us_regions, self._loose_us = group_sectors_by_region(allboxes,
                                                             RADAR_REGIONS)
        world_regions, self._loose_world = group_sectors_by_region(
            self._world_boxes, RADAR_WORLD_REGIONS)
        self._us_regions = list(us_regions)
        self._world_regions = list(world_regions)
        self._regions = OrderedDict(list(us_regions.items())
                                    + list(world_regions.items()))
        self._loose = dict(self._loose_us, **self._loose_world)
        self._labels = dict(_RADAR_LABELS)
        self._labels.update({k: lb for k, (lb, _b) in self._world_boxes.items()})
        self._labels.update(self._world_side)
        # Open on the US index: the GUI's own region combo opens on CONUS, and
        # the world is one Back away.
        self._scope = "us"
        self._region = None
        self._install_caption()
        self._build_scene()
        self._start_radar_preview()

    # -- scene construction (index level, or one region's own view) ---------
    @staticmethod
    def _region_frame(members, pad=1.0):
        """region_extent, clamped off the dateline: a frame reaching past
        ±180 (Australia/NZ pads to 180.5) asks the RainViewer tile grid for a
        column that doesn't exist."""
        e = region_extent(members, pad=pad)
        return [max(-179.9, e[0]), min(179.9, e[1]), e[2], e[3]]

    def _build_scene(self):
        """(Re)draw for the current level. The world index is one global map
        carrying the RainViewer domains as boxes and the continents (plus the
        United States) as tiles; the US index keeps the COD layout — the CONUS
        map with the OCONUS domains as insets under it — and shows region tiles
        instead of the sectors themselves; a region view is one map framed on
        that region, its sectors only, with no insets; a drilled-in frame is one
        box's own extent, alone, with no insets and no sub-sector grid."""
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self._live_map_panels = []
        self._capture_bridge()       # before the drape goes with the scene
        self.scene.clear()
        self._quad_items, self._quads, self._quad_labels = [], {}, {}
        self._inset_panels = []

        if self._zoom is not None:
            extent = zoom_frame(self._zoom[2])
            # Same rule as the satellite side: only boxes that fit ENTIRELY in
            # the frame ride on it, so the fit stays on the box drilled into,
            # and never the box the frame IS — it is the frame, give or take
            # the padding, and the graticule says where its edges are.
            boxes = {k: (self._labels.get(k, k), list(b))
                     for k, b in self._all_boxes.items()
                     if k != self._zoom[0]
                     and _box_frac_inside(b, extent) >= 0.999}
            self._main = MapPanel(self.scene, self, extent, boxes,
                                  zoom_ppd(extent))
        elif self._region:
            members = self._regions[self._region]
            extent = self._region_frame(members)
            ppd = max(3.0, min(24.0, 1500.0 / (extent[1] - extent[0])))
            self._main = MapPanel(self.scene, self, extent, dict(members), ppd)
        elif self._scope == "world":
            extent = self._world_frame
            ppd = 1500.0 / (extent[1] - extent[0])
            self._main = MapPanel(self.scene, self, extent,
                                  dict(self._loose_world), ppd)
            # The US is ONE tile out here. Its sectors are ~25 deg boxes: at
            # world scale they'd be a 100-px pile over North America, and the
            # AK/HI/PR/Guam insets have nowhere to go. A level down they're the
            # map they always were.
            self.scene.addItem(
                RegionBoxItem(self._US_SCOPE, self._mrms_count,
                              self._conus_extent,
                              self._main.rect_for(self._conus_extent), self))
            for name in self._world_regions:
                members = self._regions[name]
                rext = region_extent(members, pad=0.0)
                self.scene.addItem(
                    RegionBoxItem(name, len(members), rext,
                                  self._main.rect_for(rext), self))
        else:
            extent = self._frame_extent
            ppd = 1500.0 / (extent[1] - extent[0])
            on_map = {k: v for k, v in self._loose_us.items()
                      if k in self._conus_boxes}
            self._main = MapPanel(self.scene, self, extent, on_map, ppd)
            for name in self._us_regions:
                members = self._regions[name]
                rext = region_extent(members, pad=0.0)
                if _box_frac_inside(rext, self._frame_extent) < 0.6:
                    continue              # Alaska: tiled on its inset instead
                self.scene.addItem(
                    RegionBoxItem(name, len(members), rext,
                                  self._main.rect_for(rext), self))

            x, y = 0.0, self._main.height + 26.0
            for key, label, box in self._inset_parents:
                ippd = 240.0 / max(box[1] - box[0], 3.0)
                kids = self._inset_children.get(key, [])
                # A domain that became a region (Alaska) is a way in, not a
                # pick; the rest are picked straight off their inset.
                region = next((n for n, m in self._regions.items() if key in m),
                              None)
                boxes = {} if region else {key: (label, box)}
                panel = MapPanel(self.scene, self, box, boxes, ippd,
                                 origin=(x, y), title=label)
                if region:
                    self.scene.addItem(
                        RegionBoxItem(region, len(self._regions[region]), box,
                                      panel.rect_for(box), self))
                self._inset_panels.append((key, label, list(box), panel))
                x += panel.width + 18.0

        # SPC parents feed the quadrant toggle (not chase/conus, and only what
        # this view actually draws -- the world index draws none of them, and
        # 48 quadrant cells over a 250-px CONUS would be unaimable anyway).
        # A drilled-in frame draws none either: a 3x3 of a 3x3 cell is not a
        # view anybody asked for, and the cells it came from are one Back away.
        if self._zoom is not None:
            drawn = {}
        elif self._region:
            drawn = dict(self._regions[self._region])
        elif self._scope == "us":
            drawn = dict(self._conus_boxes)
        else:
            drawn = {}
        self._spc_boxes = {k: v for k, v in drawn.items()
                           if k not in ("conus", "chase") and k in self._conus_boxes}
        self.grid_combo.setEnabled(bool(self._spc_boxes))
        # Re-lay the grid the combo still says is on. Without this, changing
        # level silently dropped every cell -- drill into one and back out and
        # the cells you were working through were gone while the combo still
        # read "3x3 grid". _set_subgrid refills the side list itself.
        dims = self._GRID_LEVELS[self.grid_combo.currentIndex()][1] \
            if self._spc_boxes else None
        if dims:
            self._set_subgrid(dims)
        else:
            self._rebuild_side_list()
        self._update_crumb()
        self.view.fit_all()

    def enter_region(self, name):
        """Open `name`'s own view. None steps out one level — a region view to
        the index it belongs to, the US index to the world."""
        if name == self._US_SCOPE:
            self._goto("us", None)
        elif name is None:
            self._goto(self._scope if self._region is not None else "world",
                       None)
        elif name in getattr(self, "_regions", {}):
            self._goto("world" if name in self._world_regions else "us", name)

    def _goto(self, scope, region):
        if (scope, region) == (self._scope, self._region) \
                and self._zoom is None:
            return
        self._scope, self._region = scope, region
        self._zoom = None                 # a level above the drilled-in frame
        self._relevel()

    def _relevel(self):
        """Redraw for the current (scope, region, drill-in) and refetch there,
        with whatever was on screen bridging the fetch."""
        self._build_scene()
        self._refresh_imagery(force=True)
        self._drape_bridge(self._main)

    # -- the level under the regions: one box's own frame -------------------
    def enter_zoom(self, key, label=None, extent=None):
        """Drill into ONE box — a catalog region, an OCONUS domain, or a drawn /
        quadrant box carried in `extent` — and refetch the echoes at its own
        extent, which is where the finer RainViewer tiles come in (see
        _refresh_imagery). Returns whether it drilled in; a box that is most of
        the current frame already is declined."""
        box = list(extent[:4]) if extent else None
        if box is None:
            box = (self._all_boxes.get(key)
                   or getattr(self, "_quads", {}).get(key))
            box = list(box) if box else None
        if box is None:
            return False
        # The key is '__custom__' for every drawn and quadrant box, so the box
        # itself has to settle whether this is the frame we are already in.
        if self._zoom is not None and self._zoom[0] == key \
                and self._zoom[2] == box:
            return True
        main = getattr(self, "_main", None)
        if main is not None and not zoom_is_worth_it(box, list(main.extent)):
            return False
        label = label or self._labels.get(key, key)
        self._zoom = (key, label, box)
        self._relevel()
        self._set_caption(
            note=f"{label} — drilled in: echoes are fetched at this box's own "
                 f"extent. ← steps back out.")
        return True

    def exit_zoom(self):
        """Back out to the level the drilled-in frame was opened from."""
        if self._zoom is None:
            return
        self._zoom = None
        self._relevel()
        self._set_caption(note="")

    def _update_crumb(self):
        self.back_btn.setVisible(bool(self._region) or self._scope == "us"
                                 or self._zoom is not None)
        if self._zoom is not None:
            world = (self._region in self._world_regions if self._region
                     else self._scope == "world")
            self.back_btn.setText(f"← {self._region}" if self._region else
                                  "← United States" if self._scope == "us"
                                  else "← World")
            trail = f"{self._region}  ▸  " if self._region else ""
            self.crumb.setText(
                f"{'RainViewer' if world else 'NOAA MRMS'}  ▸  {trail}"
                f"{self._zoom[1]}   (drilled in — echoes fetched at this box's "
                f"own extent)")
        elif self._region:
            world = self._region in self._world_regions
            n = len(self._regions[self._region])
            self.back_btn.setText("← World" if world else "← United States")
            self.crumb.setText(f"{'RainViewer' if world else 'NOAA MRMS'}"
                               f"  ▸  {self._region}   ({n} sectors)")
        elif self._scope == "us":
            self.back_btn.setText("← World")
            self.crumb.setText(
                f"NOAA MRMS  ·  {len(self._us_regions)} regions — click one to "
                f"open it")
        else:
            self.crumb.setText(
                f"Worldwide  ·  {len(self._world_regions)} regions + the "
                f"United States — click one to open it")

    def region_of(self, key):
        for name, members in getattr(self, "_regions", {}).items():
            if key in members:
                return name
        return None

    def _start_radar_preview(self):
        """Called at the end of __init__: the newest scan drawn as the CONUS
        map itself, the loop filled in behind it, and the OCONUS insets behind
        that.

        NOAA MRMS over the US, RainViewer everywhere else (_mrms_loop picks).
        It used to be RainViewer here too, because rendering MRMS meant a
        cartopy figure per frame and cfgrib's 5.8 s decode on top -- far too
        heavy for a panel that refetches every five minutes. radar_mrms grew a
        no-matplotlib path and a fast reader for exactly this; the mosaic now
        costs about as much as the tiles did.

        The insets stay on RainViewer. They are 240-px thumbnails of four more
        MRMS domains, and fetching four more mosaics to fill them would cost
        more than the map they sit under."""
        self._rv_cache = None
        self._rv_time = 0.0
        self._rv_extra = []
        self._rv_lock = threading.Lock()
        self._refresh_imagery()

    # -- the legend -------------------------------------------------------
    # The mosaics had none: every frame, MRMS or RainViewer, is painted in
    # the NWS 5 dBZ bins (radar_mrms._DBZ_COLORS, frozen here as
    # _NWS_DBZ_RGB), black past 75, nothing under 5 -- one table, so one
    # ladder describes the whole map, insets included. Binned, pointed at
    # the top only: under 5 dBZ nothing is drawn at all, so the low end IS
    # the end, the way the rendered products' colorbars say it.
    def _update_colorbar(self):
        strip = getattr(self, "colorbar_strip", None)
        if strip is None:
            return
        drawn = False
        for p in getattr(self, "_live_map_panels", ()):
            try:
                q = getattr(p, "_img_qimg", None)
                drawn = drawn or (not p._cancelled and q is not None
                                  and not q.isNull())
            except RuntimeError:
                continue
        if not drawn:
            strip.clear()
            return
        try:
            from matplotlib.colors import BoundaryNorm, ListedColormap
            cmap = ListedColormap([tuple(c / 255.0 for c in rgb)
                                   for rgb in _NWS_DBZ_RGB[:-1]])
            cmap.set_over(tuple(c / 255.0 for c in _NWS_DBZ_RGB[-1]))
            bounds = list(range(5, 80, 5))
            ticks = bounds[::2]
            strip.set_scale(cmap, BoundaryNorm(bounds, cmap.N), ticks,
                            [str(t) for t in ticks], "Reflectivity (dBZ)",
                            extend="max")
        except Exception:                                      # noqa: BLE001
            strip.clear()
            return
        strip.setVisible(True)
        self._hover_value_show()

    def _hover_value_at(self, scene_pos):
        """The 5 dBZ bin under the cursor, read off the frame's own color: the
        frames hold nothing else, and the table is one color per bin, so the
        color IS the bin exactly. The marker stands mid-bin and the tag names
        the bin's span; black is past the top of the table."""
        hit = self._hover_pixel(scene_pos)
        if hit is None:
            return None
        _p, qimg, ix, iy = hit
        c = qimg.pixelColor(ix, iy)
        if c.alpha() == 0:
            return None                 # under 5 dBZ, or no radar there
        try:
            i = _NWS_DBZ_RGB.index((c.red(), c.green(), c.blue()))
        except ValueError:
            return None
        if i == len(_NWS_DBZ_RGB) - 1:
            return 80.0, "75+"
        lo = 5 + 5 * i
        return lo + 2.5, f"{lo}–{lo + 5}"

    def _refresh_imagery(self, force=False, debounce_ms=0):
        main = getattr(self, "_main", None)
        if main is None:
            self._img_landed = True     # no map to drape; nothing to wait for
            return
        ext = list(main.extent)
        want = tuple(round(v, 3) for v in ext)
        fresh = (time.monotonic() - getattr(self, "_last_preview_at", 0.0)
                 <= self._STALE_S)
        if not force and want == getattr(self, "_img_want", None) and fresh:
            return
        # THE LOOP ON SCREEN, when this fetch is for the same map. A refresh
        # for one new scan then keeps it: the newest scan joins it instead of
        # replacing it with a one-frame still, and frames already drawn are
        # not resampled again. Keyed (ident, valid) off the data bar, so an
        # MRMS frame never stands in for a RainViewer one at the same minute.
        prior = {}
        if (want == getattr(self, "_img_want", None)
                and getattr(self, "_rv_loop_panel", None) is main):
            for fr in getattr(self, "_anim_frames", None) or []:
                ts = _anim_frame_ts(fr)
                if ts:
                    prior[(str(fr[2][0]), ts)] = fr
            if len(prior) < 2:
                prior = {}
        self._img_want = want
        self._rv_loop_panel = main
        out_w, out_h = main.width, main.height

        region = self._region
        # zoom 4 = ~23 px/deg, which lands the 63-deg CONUS map at ~1450 px --
        # the map panel's own width. Zoom 5 would quadruple the tile count
        # against RainViewer's published ceiling for no visible gain THERE;
        # inside a region the span is a third of that, so the finer grid costs
        # a handful of tiles and is the point of drilling in. The world index
        # goes the other way: zoom 3 is 40 tiles for the whole globe, which is
        # exactly the budget radar_world.py renders its own global frame on.
        if self._zoom is not None:
            # The whole point of drilling in. One more level than a region view
            # takes -- about 1 km a pixel, which is RainViewer's own resolution
            # -- and it costs FEWER tiles than the region did, because the frame
            # it replaced was several times wider.
            zoom = min(6, self._rv_zoom_for(ext, out_w))
        elif region:
            zoom = min(5, self._rv_zoom_for(ext, out_w))
        else:
            zoom = 4 if self._scope == "us" else 3
        # Nothing about picking regions while drilled into one box: the note
        # under a frame that IS a pick would be talking about the level above.
        tail = ("" if self._zoom is not None else
                "\nPicking a region renders the full NOAA MRMS mosaic."
                if not region and self._scope == "us" else
                "\nPicking a region renders it in full \u2014 NOAA MRMS over the "
                "US, RainViewer elsewhere." if not region else "")

        def _work(token):
            n_frames = getattr(self, "_num_frames", 12)

            def _wanted():
                """Still the newest build of an open panel? The same question
                _mrms_loop and the satellite map ask (see _start_imagery),
                handed down to every RainViewer frame and tile."""
                return (getattr(self, "_alive", True)
                        and token == getattr(self, "_img_token", None))

            # NOAA MRMS wherever the frame sits inside one of its mosaics --
            # the real 1 km composite on its own ~2-minute cadence. Everywhere
            # else (and on any failure) the worldwide RainViewer composite
            # below, which is the only radar there is outside the US anyway.
            mrms = self._mrms_loop(main, ext, out_w, out_h, n_frames, tail,
                                   token, prior=prior)
            if mrms:
                self._fill_insets(token)
                return mrms
            # An MRMS loop that was abandoned also comes back empty, and that
            # is not a reason to go and fetch the whole world's instead.
            if not _wanted():
                return None
            rv_ident = "RainViewer Composite"
            have = {ts for ident, ts in prior if ident == rv_ident}
            mosaics = self._fetch_rv_mosaic_loop(ext, zoom, num_frames=n_frames,
                                                 have=have, keep_going=_wanted)
            if not _wanted():
                return None
            if not mosaics:
                return ([], "RainViewer returned no recent frames.")
            self._fill_insets(token)
            # A loop the rate ceiling shortened says so, or a two-frame globe
            # looks like a broken fetch rather than the published limit.
            short = ("" if len(mosaics) >= n_frames else
                     f" ({len(mosaics)} of {n_frames} frames \u2014 RainViewer's "
                     f"rate ceiling at this width; drill in for the full loop)")
            frames_loop = []
            for lon_c, lat_c, rgba, ts in mosaics:
                if not _wanted():
                    return None     # no resample or QImage for a dead build
                if rgba is None:
                    # Already on screen (see `have`); the caption is rebuilt
                    # so the short-loop note matches this fetch.
                    old = prior[(rv_ident, ts)]
                    cap = (f"RainViewer composite \u00b7 {ts}{short} \u2014 live echoes "
                           f"under the sector boxes.{tail}")
                    frames_loop.append((old[0], cap, old[2]))
                    continue
                arr = resample_rgba_to_extent(_recolor_rainviewer(rgba),
                                              lon_c, lat_c, ext, out_w, out_h)
                if arr is not None:
                    cap = (f"RainViewer composite \u00b7 {ts}{short} \u2014 live echoes "
                           f"under the sector boxes.{tail}")
                    frames_loop.append(([(main, _qimage_from_array(arr))], cap,
                                        ("RainViewer Composite", ts,
                                         _res_note(ext, out_w))))
            if not frames_loop:
                return ([], "Live echoes unavailable right now.")
            return frames_loop

        # Debounced on the same terms as the satellite side, and RainViewer is
        # the one that publishes a hard ceiling \u2014 walking the frame-count combo
        # would spend a whole mosaic loop per step on the way past.
        self._fetch_soon(_work, debounce_ms=debounce_ms,
                         loading="Loading current echoes\u2026")

    # The MRMS mosaic the panel previews. Reflectivity, not one of the QPE
    # accumulations the card also offers: a loop of 24- or 72-hour totals is
    # twelve near-identical pictures, and the thing an animating map is for is
    # watching echoes move.
    _MRMS_PANEL_PRODUCT = "MergedReflectivityQCComposite"

    def _mrms_loop(self, main, ext, out_w, out_h, n_frames, tail, token,
                   prior=None):
        """The US frames, drawn from the same NOAA MRMS grids the rendered
        radar products come off. Returns the player's frame list, or [] to send
        the caller to the worldwide composite instead.

        This is what the panel always said it was showing -- the crumb has read
        "NOAA MRMS" over the US since the picker was built -- and until now it
        was RainViewer tiles recolored to look like it. The blocker was decode
        cost, and it was cfgrib's, not MRMS's: 5.8 s a scan through xarray
        against 0.24 s through eccodes for byte-identical numbers (see
        radar_mrms.read_mrms_field). At the fast rate a whole loop is a few
        seconds, so the panel shows real 1 km composite reflectivity, on its
        own ~2-minute cadence, with the scan times to prove it.

        [] on anything at all going wrong. The worldwide composite covers this
        map too, and a panel with someone else's echoes on it beats a panel
        with an error where the weather should be.

        `prior` is the loop already on screen for this map, keyed (ident,
        valid) -- see _refresh_imagery. Its frames are reused as they stand,
        and the newest scan is added to it rather than shown alone.
        """
        prior = prior or {}
        try:
            import radar_mrms as _rm
        except Exception:
            return []
        domain = _rm.domain_for_extent(ext)
        if domain is None:
            return []                  # outside the mosaics -> RainViewer

        product = self._MRMS_PANEL_PRODUCT
        label = _rm.PRODUCT_TITLE.get(product, "Reflectivity")
        dom_name = domain or "CONUS"

        def _alive():
            return self._alive and token == getattr(self, "_img_token", 0)

        ident = f"NOAA MRMS {dom_name} · {label}"

        drawn = {}                     # the still, so the loop doesn't redraw it

        def _frame(lon_c, lat_c, rgba, ts):
            old = prior.get((ident, ts)) or drawn.get(ts)
            if old is not None:
                return old
            arr = resample_rgba_to_extent(rgba, lon_c, lat_c, ext, out_w, out_h)
            if arr is None:
                return None
            cap = (f"NOAA MRMS {dom_name} · {label} · {ts} — live echoes "
                   f"under the sector boxes.{tail}")
            # The strip takes the identity and the scan time only; the caption's
            # tail ("live echoes under the sector boxes", the hazard note) is
            # instruction, not what the picture is.
            drawn[ts] = ([(main, _qimage_from_array(arr))], cap,
                         (ident, ts, _res_note(ext, out_w)))
            return drawn[ts]

        def _still(lon_c, lat_c, rgba, ts):
            """The newest scan, painted the moment it decodes -- the loop
            behind it takes several more seconds, and this is what the boot
            window is waiting on (see _on_imagery_ready)."""
            got = _frame(lon_c, lat_c, rgba, ts)
            mine = sorted((fr for (i, _t), fr in prior.items() if i == ident),
                          key=_anim_frame_ts)
            if got is not None and len(mine) > 1:
                # A loop of this map is up: the new scan joins its newest end
                # and the oldest drops off, so a refresh never collapses the
                # animation to one frame while the rest are checked.
                if (ident, ts) in prior or not _alive():
                    return
                out = (mine + [got])[-n_frames:]
                pairs, cap, strip = out[-1]
                out[-1] = (pairs, f"{cap}  ·  refreshing…", strip)
                self._emit_imagery(out, "", token)
                return
            if got is not None and _alive():
                # Emitted as a ONE-FRAME LOOP rather than as bare pairs: that
                # is the shape that carries a data bar (see _on_imagery_ready),
                # and the still is on screen for the several seconds the rest
                # of the loop takes to decode.
                self._emit_imagery([got], "", token)

        try:
            grids = _rm.panel_frames(ext, n_frames=n_frames, product=product,
                                     domain=domain, on_frame=_still,
                                     keep_going=_alive)
        except Exception as e:
            print(f"[sector_map] MRMS panel loop unavailable "
                  f"({type(e).__name__}: {e}); using RainViewer.", file=sys.stderr)
            return []

        frames_loop = [f for f in (_frame(*g) for g in grids) if f is not None]
        return frames_loop

    @staticmethod
    def _fetch_rv_mosaic_loop(extent, zoom=4, num_frames=6, have=(),
                              keep_going=None):
        """Worker-thread helper: fetch recent `num_frames` RainViewer mosaics covering `extent` at `zoom`.
        Returns list of (lon_centres, lat_centres, rgba, ts_str) or [].

        The loop is sized to RainViewer's 100/IP/min ceiling before anything is
        fetched (radar_world.loop_budget). Twelve frames of a globe is 384 tile
        requests -- nearly four minutes of paced fetching for a map that
        refetches itself every five -- so a wide frame comes back as a short
        loop rather than a long wait. Drilling in buys the frames back.

        A frame whose timestamp is in `have` is already on screen: it comes
        back as (None, None, None, ts) without a stitch.

        `keep_going()` is asked before every frame and handed to every tile,
        including the wait on radar_world's pacer. Once it says no, no tile is
        requested and the loop comes back [] -- a loop cut short is not a
        loop. Without it a superseded loop, sized to fill the minute's whole
        budget by itself, went on spending that budget while the region the
        reader clicked through to sat on "Loading" behind it for up to a
        minute.
        """
        import datetime as _dt
        import numpy as _np
        import radar_world as _rw
        if _cancelled(keep_going):
            return []
        zoom, num_frames = _rw.loop_budget(extent, zoom, num_frames)
        man = _rw.fetch_manifest()
        host = man.get("host", "")
        frames = ((man.get("radar") or {}).get("past") or [])
        if not host or not frames:
            return []
        recent = frames[-num_frames:]
        out = []
        for fr in recent:
            if _cancelled(keep_going):
                return []
            ts = _dt.datetime.fromtimestamp(
                fr.get("time", 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if ts in have:
                out.append((None, None, None, ts))
                continue
            try:
                lon_c, lat_c, rgba = _rw._stitch_tiles(host, fr["path"], extent,
                                                       zoom, keep_going=keep_going)
                out.append((_np.asarray(lon_c, dtype=float),
                            _np.asarray(lat_c, dtype=float), rgba, ts))
            except Exception:
                pass
        return [] if _cancelled(keep_going) else out

    def _fill_insets(self, token):
        """Drape the OCONUS insets (Alaska / Hawaii / PR / Guam), each from its
        own one-shot RainViewer grid and drawn as it lands. Worker-thread only,
        and bounded by _grid_for's per-dialog cap."""
        for _key, _label, box, panel in list(getattr(self, "_inset_panels", [])):
            if not self._alive or token != getattr(self, "_img_token", 0):
                return                    # dialog gone, or a newer refresh won
            if getattr(panel, "_cancelled", False):
                continue
            try:
                got = self._grid_for(box,
                                     zoom=self._rv_zoom_for(box, panel.width),
                                     max_age=self._STALE_S)
                if got is None:
                    continue
                lo, la, rgba, _ts = got
                arr = resample_rgba_to_extent(_recolor_rainviewer(rgba),
                                              lo, la, box,
                                              panel.width, panel.height)
                if arr is None:
                    continue
                self._emit_imagery([(panel, _qimage_from_array(arr))], "", token)
            except Exception:
                continue                  # one dead inset never blocks the rest

    @staticmethod
    def _rv_zoom_for(extent, target_px=440):
        """Slippy zoom that renders `extent` near target_px wide (512-px
        RainViewer tiles, 2^z across 360 deg), clamped to radar_world's 3..7."""
        span = max(0.5, float(extent[1]) - float(extent[0]))
        z = math.ceil(math.log2(max(1.0, target_px * 360.0 / (512.0 * span))))
        return max(3, min(7, int(z)))

    def _rebuild_side_list(self):
        """One row per box on the map, plus whatever sub-sector grid is switched
        on. Rebuilt rather than patched because the Sub-sectors combo can add or
        drop a hundred cells at a time, and the drill-down swaps the whole set."""
        self._clear_side()
        self._side_buttons = {}
        if self._region:
            self._add_side_header(self._region.upper())
            for key, (label, _box) in self._regions[self._region].items():
                self._add_side_button(key, label)
        elif self._scope == "us":
            if self._us_regions:
                self._add_side_header("REGIONS")
                for name in self._us_regions:
                    self._add_region_button(name, len(self._regions[name]))
            if self._loose_us:
                self._add_side_header("WHOLE DOMAINS")
                for key, (label, _box) in self._loose_us.items():
                    self._add_side_button(key, label)
        else:
            self._add_side_header("REGIONS")
            self._add_region_button(self._US_SCOPE, self._mrms_count)
            for name in self._world_regions:
                self._add_region_button(name, len(self._regions[name]))
            if self._loose_world or self._world_side:
                self._add_side_header("WORLDWIDE DOMAINS")
                for key, (label, _box) in self._loose_world.items():
                    self._add_side_button(key, label)
                # The global composite has no box on the map (see __init__);
                # this row is the only place it can be picked.
                for key, label in self._world_side.items():
                    self._add_side_button(key, label)
        if getattr(self, "_quads", None):
            self._add_side_header(f"SUB-SECTORS ({len(self._quads)})")
            for key in self._quads:
                self._add_side_button(key, self._quad_labels.get(key, key))
        self.side_box.addStretch(1)
        self._set_side_visible(True)
        self._mark_side_selected(getattr(self, "_sel_key", None))

    @staticmethod
    def _fetch_rv_mosaic(extent, zoom=4):
        """Worker-thread helper: one RainViewer mosaic covering `extent` at
        `zoom`. Returns (lon_centres, lat_centres, rgba, ts_str) or None."""
        import datetime as _dt
        import numpy as _np
        import radar_world as _rw
        man = _rw.fetch_manifest()
        host = man.get("host", "")
        frames = ((man.get("radar") or {}).get("past") or [])
        if not host or not frames:
            return None
        last = frames[-1]
        ts = _dt.datetime.fromtimestamp(
            last.get("time", 0), _dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lon_c, lat_c, rgba = _rw._stitch_tiles(host, last["path"], extent, zoom)
        return (_np.asarray(lon_c, dtype=float),
                _np.asarray(lat_c, dtype=float), rgba, ts)

    _MAX_EXTRA_GRIDS = 5        # OCONUS domains: alaska / hawaii / pr / guam

    def _grid_for(self, extent, zoom=4, max_age=None):
        """Mosaic covering `extent`, fetched once and reused. Runs on the
        preview worker thread, never on the GUI thread. Returns
        (lon, lat, rgba, ts) or None.

        `zoom` is the minimum acceptable tile zoom (a finer cached grid always
        satisfies a coarser ask). `max_age` (seconds), when given, treats an
        older matching grid as a miss and refetches in its slot -- the
        embedded panel lives for the whole session, and 'CURRENT ECHOES' from
        three hours ago would be a lie. Hover paths pass no max_age so a sweep
        never touches the network."""
        pad = 0.5
        W, E, S, N = extent
        lock = getattr(self, "_rv_lock", None)

        def _hit():
            extra = getattr(self, "_rv_extra", [])
            for ent in list(extra):
                lo, la, _rgba, _ts, ezoom, at = ent
                if (lo.min() <= W + pad and lo.max() >= E - pad
                        and la.min() <= S + pad and la.max() >= N - pad
                        and ezoom >= zoom):
                    if max_age is not None and time.monotonic() - at > max_age:
                        try:
                            extra.remove(ent)   # free the slot for the refetch
                        except ValueError:
                            pass
                        continue
                    return ent[:4]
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
            box = [W - 1.0, E + 1.0, max(-84.0, S - 1.0), min(84.0, N + 1.0)]
            fetched = self._fetch_rv_mosaic(box, zoom)
            if fetched is None:
                return None
            ent = (*fetched, zoom, time.monotonic())
            if lock is not None:
                with lock:
                    if _hit() is None:
                        self._rv_extra.append(ent)
            else:
                self._rv_extra.append(ent)
            return ent[:4]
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
        self._quad_labels = {}
        if not dims:
            self._rebuild_side_list()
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
                    self._quad_labels[key] = label
                    item = SectorBoxItem(key, label, qbox,
                                         self._main.rect_for(qbox), self,
                                         dashed=True)
                    self.scene.addItem(item)
                    self._quad_items.append(item)
        self._rebuild_side_list()

    def on_pick(self, key, label):
        if key.startswith("q:"):
            self.on_pick_custom(self._quads[key], label)
        else:
            super().on_pick(key, label)

    def on_pick_custom(self, extent, label):
        """Route a drawn (or quadrant) box to the renderer that can actually
        cover it. Both scripts take --extent, but MRMS only has grids over its
        own five mosaics: a box over Japan handed to radar_mrms.py renders an
        empty frame, so anything not sitting inside a mosaic goes to
        RainViewer."""
        self.picked_world = not any(
            _box_frac_inside(list(extent), dom) >= 0.6
            for dom in self._mrms_domains)
        super().on_pick_custom(extent, label)

    def _highlight(self, key):
        super()._highlight(key)
        # On the world index the US sectors aren't drawn, so mark the tile that
        # leads to them: the selection stays visible as the way in rather than
        # vanishing a level up (same rule the mixin applies to regions).
        if self._region is None and self._scope == "world":
            for item in self.scene.items():
                if (isinstance(item, RegionBoxItem)
                        and item.name == self._US_SCOPE):
                    item.set_selected(key in self._mrms_keys)
            if key in self._mrms_keys:
                self._mark_side_selected(f"region:{self._US_SCOPE}", keep=True)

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
# Embedded panels -- the Satellite & Radar tab's always-on side maps.
#
# Same widgets as the dialogs above, re-plumbed to live inside a tab page
# instead of popping up from a 🗺 button.
# ---------------------------------------------------------------------------
class _EmbeddedMixin:
    """Turns a picker dialog into an always-on inline side panel.

    - A pick no longer closes anything: accept() hands a snapshot of the
      picked_* fields to the `on_picked` callback and resets them; reject()
      (Esc / Cancel) is neutralized and the Cancel button hidden.
    - ...and a pick is therefore always a LOOK, never a render order. The
      modal pickers offer "…immediately on pick" because the dialog is about
      to close and take the only Generate with it; here the map stays, with
      Generate on its own player bar (MapPlayerControls.enable_generate) a
      single click away on the picture itself. So there is no checkbox, and
      every pick drills into the zone that was clicked.
    - Every live fetch is deferred until the panel is first actually shown:
      the GUI builds all tabs at launch and Evan relaunches constantly, so a
      hidden panel must cost no network and no heavy imports. _start_imagery
      is the chokepoint every imagery path funnels through, so gating it (plus
      the meso locator) covers everything. The one caller that fires them
      early is the boot splash — see warm().
    - When the panel is shown again later and its imagery has gone stale
      (>_STALE_S), _show_selected refetches it.
    - The map is bigger than a tab: it can take a window of its own without
      being rebuilt as one. See enable_popout.
    """

    _STALE_S = 300.0
    # The map pane never goes below this, even on a short window -- the page it
    # sits on scrolls instead. Under it the imagery is a letterbox strip and
    # the sector boxes stack into each other.
    _MIN_MAP_H = 360
    # No "Generate immediately on pick" here -- see the class docstring.
    wants_generate_chk = False
    # ...and no loop dials on the player bar either: the tab's rail carries
    # ONE set that drives this map and the globe both (set_loop_shape).
    wants_loop_dials = False

    def _embed_init(self, on_picked):
        self._on_picked_cb = on_picked
        self.__dict__.setdefault("_pend", {})
        self.__dict__.setdefault("_live", False)
        self.__dict__.setdefault("_sel", None)
        self.__dict__.setdefault("_last_preview_at", 0.0)
        self.cancel_btn.hide()
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self.view.setMinimumHeight(self._MIN_MAP_H)
        # The zoom note below is only true while the view is zoomed in, so
        # ⤢ Fit (or anything else that refits) retires it.
        self._zoom_note = ""
        self.view.fitChanged.connect(self._on_fit_changed)

    # -- the sector list can live off the panel ----------------------------
    # COD puts every control in one fixed left rail and gives the whole rest of
    # the page to the picture (their #navigation is 250px; #display takes the
    # remaining ~80%). The tab does the same, which means the list of sectors
    # belongs in that rail next to the card, not in a second column on the far
    # side of the map -- a map with a rail on each side is the one layout that
    # is worse than either.
    #
    # The panel keeps OWNING the list either way. Only the widget moves, so
    # every path that fills, elides, highlights or tears down a row is
    # untouched, and a popped-out window (which has no rail) takes it back.
    # The rows move, not the scroller. A QScrollArea dropped inside the rail
    # (itself a QScrollArea) is two scrollbars fighting over one column, so the
    # list's CONTENT widget is what travels; side_scroll stays behind as the
    # container the popped-out window puts it back into.
    def rehome_side_list(self, layout=None, index=-1, elide_px=None):
        """Move the sector list into `layout`, or back beside the map (None)."""
        host = getattr(self, "_side_host", None)
        if host is layout:
            return
        if host is None:
            wrap = self.side_scroll.takeWidget()
            self._mid.removeWidget(self.side_scroll)
            self.side_scroll.hide()
        else:
            wrap = self._side_wrap
            host.removeWidget(wrap)
        self._side_wrap = wrap
        if layout is None:
            self.side_scroll.setWidget(wrap)
            self._mid.addWidget(self.side_scroll)
            self.side_scroll.show()
            self._side_host = self._side_index = None
        else:
            (layout.addWidget(wrap) if index < 0
             else layout.insertWidget(index, wrap))
            self._side_host, self._side_index = layout, index
        wrap.show()
        # Rows are elided to the column they were built for, and the rail is
        # wider than the scroller was. Re-elide in place rather than waiting for
        # the next rebuild, or the list opens truncated for no reason.
        self._re_elide_side(elide_px if elide_px is not None else 186)

    def _re_elide_side(self, px):
        self._side_elide_px = px
        for b in getattr(self, "_side_buttons", {}).values():
            try:
                b.setText(b.fontMetrics().elidedText(
                    b._full_label, Qt.TextElideMode.ElideRight, px))
            except RuntimeError:
                pass                    # row already torn down by a rebuild

    # -- pop out into a window --------------------------------------------
    # Every pixel above the map is a pixel of weather you can't see, and on a
    # 1080p window the card, the breadcrumb and the Jobs dock between them
    # leave the map about a third of the tab. There used to be a ⛶ Full pane
    # toggle for that, which hid the card and folded the Jobs dock away; it is
    # gone, because it could only ever hand back the height the tab already
    # had. The map is the widest thing in the app and a tab is not -- a full
    # disk in a maximized window still stops at the tab's width -- and hiding
    # the card took the Bird, Sector and Generate controls with it.
    #
    # A window has both axes, a second monitor if there is one, and leaves the
    # card sitting on the tab where you can still reach it.
    #
    # No new widget is built for this. The panels are QDialog subclasses that
    # _embed_init nails into a tab layout with Qt.WindowType.Widget; popping
    # out is that flag put back, and putting away is it taken off again. The
    # panel keeps its identity either way, so the card's combos, the live
    # imagery and the pick callback carry across untouched.
    _POPOUT_SIZE = (1360, 900)

    def enable_popout(self, title="Sector map", on_popout=None):
        """Add the pop-out toggle. `title` names the window; `on_popout(bool)`
        lets the owner react (the tab it left behind, mostly)."""
        self._popout_title = title
        self._popout_cb = on_popout
        self._popped = False
        self._popout_home = None        # (layout, index, stretch) to return to
        self._popout_stub = None
        self.popout_btn = QPushButton("⧉ Enlarge")
        self.popout_btn.setObjectName("Outline")
        self.popout_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.popout_btn.setToolTip(
            "Open the map as its own window — full width as well as full "
            "height, and it can go on another screen.\nClosing the window "
            "puts the map back on this tab.")
        self.popout_btn.clicked.connect(
            lambda: self.set_popped_out(not self._popped))
        self.crumb_row.addWidget(self.popout_btn)

    @property
    def popped_out(self):
        return bool(getattr(self, "_popped", False))

    def popout_state(self):
        """{"open": bool, "geo": [x, y, w, h]} for the GUI's config, or None if
        this panel has no pop-out wired.

        The geometry is reported whether the window is open right now or not --
        it is where the map WOULD open -- so a session that popped it out, sized
        it and put it back still restores that size next launch."""
        if not hasattr(self, "popout_btn"):
            return None
        geo = self.geometry() if self.popped_out else getattr(
            self, "_popout_geo", None)
        return {"open": self.popped_out,
                "geo": [geo.x(), geo.y(), geo.width(), geo.height()]
                       if geo is not None else None}

    def restore_popout(self, state):
        """Put back what popout_state() saved. Geometry is restored even when
        the window is not being reopened, so the first pop-out of the session
        lands where the last one was left."""
        if not isinstance(state, dict) or not hasattr(self, "popout_btn"):
            return
        geo = state.get("geo")
        if (isinstance(geo, (list, tuple)) and len(geo) == 4
                and all(isinstance(v, int) for v in geo)
                and geo[2] > 0 and geo[3] > 0):
            self._popout_geo = QRect(*geo)
        if state.get("open"):
            self.set_popped_out(True)

    def set_popped_out(self, on):
        if not hasattr(self, "popout_btn") or bool(on) == self.popped_out:
            return
        self._pop_out() if on else self._pop_in()

    def _pop_out(self):
        lay = self.parentWidget().layout() if self.parentWidget() else None
        idx = lay.indexOf(self) if lay is not None else -1
        if idx < 0:
            return                      # not in a layout we can put it back in
        # A window has no rail to borrow the list from, so it comes along.
        # AFTER the guard above: an aborted pop-out must not strip the tab.
        rail = getattr(self, "_side_host", None)
        if rail is not None:
            self._side_rail = rail
            self._side_rail_index = self._side_index
            self._side_rail_elide = getattr(self, "_side_elide_px", 186)
            self.rehome_side_list(None)
        owner = self.window()           # the main window, while still embedded
        was_fitted = bool(getattr(self.view, "_fitted", False))
        self._popout_home = (lay, idx, lay.stretch(idx))
        self._popout_stub = self._make_popout_stub()
        lay.removeWidget(self)
        lay.insertWidget(idx, self._popout_stub, self._popout_home[2])
        # Parented, so it dies with the main window -- but a real top-level
        # window with the full button set and its own taskbar entry, the same
        # reasoning the GUI's HtmlWindow/ServedPageWindow panes spell out. A
        # bare parented QDialog gets no minimize button and sits pinned above
        # the app, which is the opposite of what a second-monitor map wants.
        self.setParent(owner, Qt.WindowType.Window
                       | Qt.WindowType.WindowMinimizeButtonHint
                       | Qt.WindowType.WindowMaximizeButtonHint
                       | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(self._popout_title)
        # Where the user last left it wins over the default. Popping out is
        # something you do repeatedly through a shift, and dragging the map
        # back onto the second monitor every time is the kind of small tax
        # that stops people using a control at all.
        geo = getattr(self, "_popout_geo", None)
        if geo is not None:
            self.setGeometry(geo)
        else:
            self.resize(*self._POPOUT_SIZE)
        self.popout_btn.setText("⧉ Put back")
        self.popout_btn.setToolTip(
            "Put the map back on its tab.\nClosing this window does the same.")
        self._popped = True
        self.show()
        self.raise_()
        self.activateWindow()
        if was_fitted:
            QTimer.singleShot(0, self.view.fit_all)
        self._notify_popout(True)

    def _pop_in(self):
        home = getattr(self, "_popout_home", None)
        if home is None:
            return
        lay, idx, stretch = home
        self._popout_geo = self.geometry()   # for the next pop-out
        was_fitted = bool(getattr(self.view, "_fitted", False))
        stub, self._popout_stub = self._popout_stub, None
        if stub is not None:
            lay.removeWidget(stub)
            # Hide + unparent before the deferred delete, or it keeps painting
            # under the returning map until the event loop catches up -- the
            # same trap _clear_side documents.
            stub.hide()
            stub.setParent(None)
            stub.deleteLater()
        self.setWindowFlags(Qt.WindowType.Widget)
        lay.insertWidget(idx, self, stretch)
        self._popout_home = None
        self._popped = False
        self.popout_btn.setText("⧉ Enlarge")
        self.popout_btn.setToolTip(
            "Open the map as its own window — full width as well as full "
            "height, and it can go on another screen.\nClosing the window "
            "puts the map back on this tab.")
        rail = getattr(self, "_side_rail", None)
        if rail is not None:
            # Back to the slot it left, which is BEFORE the rail's trailing
            # stretch -- appended, the list would sink to the bottom.
            self.rehome_side_list(rail, self._side_rail_index,
                                  self._side_rail_elide)
            self._side_rail = None
        self.show()
        if was_fitted:
            QTimer.singleShot(0, self.view.fit_all)
        self._notify_popout(False)

    def _notify_popout(self, on):
        cb = getattr(self, "_popout_cb", None)
        if cb is None:
            return
        try:
            cb(bool(on))
        except Exception:
            pass                        # the owner's chrome is best-effort

    def _make_popout_stub(self):
        """What the tab shows while the map is away. A blank gap reads as the
        panel having crashed, and the window can be buried behind the app —
        so say where it went and give it a way back that does not need it
        found first."""
        stub = QFrame()
        stub.setFrameShape(QFrame.Shape.StyledPanel)
        stub.setStyleSheet(f"QFrame {{ background:{PAL['inset']}; "
                           f"border:1px solid {PAL['border']}; "
                           f"border-radius:8px; }}")
        stub.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        v = QVBoxLayout(stub)
        v.addStretch(1)
        lab = QLabel(f"{self._popout_title} is open in its own window.")
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setStyleSheet(f"color:{PAL['muted']}; font-size:13px; border:none;")
        v.addWidget(lab)
        row = QHBoxLayout()
        row.addStretch(1)
        back = QPushButton("⧉ Put the map back here")
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.clicked.connect(lambda: self.set_popped_out(False))
        row.addWidget(back)
        raise_btn = QPushButton("Bring the window forward")
        raise_btn.setObjectName("Outline")   # secondary; see the GUI stylesheet
        raise_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        raise_btn.clicked.connect(self._raise_popout)
        row.addWidget(raise_btn)
        row.addStretch(1)
        v.addLayout(row)
        v.addStretch(1)
        return stub

    def _raise_popout(self):
        if not self.popped_out:
            return
        # show() on a minimized window leaves it minimized, so the button would
        # look broken; clear only that bit, which restores a maximized window
        # as maximized.
        if self.isMinimized():
            self.setWindowState(self.windowState()
                                & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    # -- dialog-close semantics removed ----------------------------------
    def accept(self):
        info = {"key": self.picked_key, "label": self.picked_label,
                "extent": self.picked_extent,
                "bird": getattr(self, "picked_bird", None),
                # satellite only: the storm a floater pick is aimed at
                "storm": getattr(self, "picked_storm", None),
                # radar only: which renderer reaches a custom box (see
                # RadarMapDialog.on_pick_custom)
                "world": bool(getattr(self, "picked_world", False))}
        self.picked_key = self.picked_label = self.picked_extent = None
        if hasattr(self, "picked_bird"):
            self.picked_bird = None
        if hasattr(self, "picked_storm"):
            self.picked_storm = None
        if hasattr(self, "picked_world"):
            self.picked_world = False
        if not info["key"]:
            return
        cb = getattr(self, "_on_picked_cb", None)
        # The cascade below drives the card's combos, which sync straight back
        # into this panel (show_sector / show_region) and walk it to whichever
        # page draws the pick. While a pick is in flight that walk is skipped:
        # this pick is about to reframe the map itself, and stepping out of a
        # drilled-in frame first would fetch a whole loop nobody would see.
        self._picking = True
        try:
            if cb is not None:
                cb(info)
        finally:
            self._picking = False
        # A pick is a LOOK: aim the controls, then drill into the zone that
        # was clicked. It used to be able to fire a render instead, which is
        # what the Generate-on-pick checkbox chose between; Generate lives on
        # this panel's own player bar now, so a click on the map is only ever
        # about where you want to be looking.
        if info["storm"]:
            # The frame to drill into is that storm's box, which the map keys
            # '<sector>@<storm>' (StormFootprintItem); the label names the
            # storm rather than the sector every storm shares.
            zkey = f"{info['key']}@{info['storm']['id']}"
            hit = getattr(self, "_storm_boxes", {}).get(zkey)
            self._zoom_to_pick(zkey, None, hit[2] if hit else None)
            return
        self._zoom_to_pick(info["key"], info["extent"], info["label"])

    def reject(self):
        # Esc. On the tab there is nothing to dismiss; popped out it means
        # "put it back", which is the only close this panel has.
        if self.popped_out:
            self._pop_in()

    def closeEvent(self, ev):
        """The X on the popped-out window puts the map back on its tab.

        Deliberately NOT the inherited close: the dialogs treat a close as the
        end of the picker's life (it drops _alive and invalidates in-flight
        imagery), and this panel is the one the Satellite & Radar tab is built
        around -- killing it would leave the tab with a dead map until the app
        was restarted.

        The close is IGNORED, which looks wrong and is not. QWidget::close()
        sends this event and then, if it was accepted and the widget is not
        already hidden, hides the widget. _pop_in has just put the map back on
        the tab and shown it -- accepting here hid it again, so the X button
        emptied the tab instead of refilling it. There is no window left to
        keep open either way: reparenting into the tab layout destroyed it.
        (Esc never had the bug; QDialog::reject is not on this path.)"""
        if self.popped_out:
            self._pop_in()
            ev.ignore()
            return
        super().closeEvent(ev)

    # -- a pick zooms the live loop into the zone ---------------------------
    def _zoom_to_pick(self, key, extent=None, label=None):
        """Frame the picked box in the running loop.

        A click on this map says "show me that", and it is the only thing it
        says -- a pick used to be able to carry a render order instead, which
        is what the Generate-on-pick checkbox chose between. Lighting a
        Florida-sized box inside a CONUS-wide frame left the zone you asked
        about a couple hundred pixels wide on a map that never moved.

        Two ways in, sharpest first:

        * DRILL IN (enter_zoom): reframe the map on the box and refetch the loop
          at its own extent. Real detail rather than magnification -- the region
          frames are coarser than the imagery draped on them (see zoom_ppd) --
          and it costs fewer tiles than the frame it replaces. The frame that
          was on screen bridges the fetch (_drape_bridge), so the map never goes
          blank, and the ← button steps back out.
        * MAGNIFY, when there is no frame to drill into: a sector with no box of
          its own, a live floater, a box that is most of the map already. A view
          transform over the frames already draped, so it is instant, asks the
          shared feeds for nothing, and keeps the animation stepping. ⤢ Fit
          zooms back out.
        """
        if self.enter_zoom(key, label, extent):
            return
        rect = self._pick_rect(key, extent)
        if rect is None or not self.view.zoom_to_rect(rect):
            self.view.fit_all()
            return
        self._zoom_note = (f"{label or key} — zoomed in on the map; "
                           f"⤢ Fit zooms back out.")
        self._set_caption(note=self._zoom_note)

    def _on_fit_changed(self, fitted):
        """Retire the zoom note once the view is back on the whole map — but
        only if it is still the note on screen. A boxless pick refits, and the
        selection has already written its own line by then ("no fixed box on
        this map"); clearing that would take away the one thing telling the
        user why the map didn't move."""
        if not fitted or not getattr(self, "_zoom_note", ""):
            return
        was, self._zoom_note = self._zoom_note, ""
        if getattr(self, "_cap_note", "") == was:
            self._set_caption(note="")

    def _pick_rect(self, key, extent=None):
        """Scene rect of the picked box on the page the map is currently on, or
        None when this page doesn't draw it (a full-disk pick, a floater that
        isn't scanning, a domain that lives on another level).

        The drawn item wins over the nominal box: a live meso footprint is a
        tilted quadrilateral, and what the user clicked is the shape on screen.
        """
        want = key if key and not key.startswith("__") else None
        if want:
            for item in self.scene.items():
                if (isinstance(item, (SectorBoxItem, MesoFootprintItem,
                                      StormFootprintItem))
                        and getattr(item, "key", None) == want):
                    return item.sceneBoundingRect()
        box = list(extent[:4]) if extent else self._pick_box(key)
        panel = (getattr(self, "_geo_panel", None)
                 or getattr(self, "_main", None))
        if not box or panel is None:
            return None
        # A box that isn't on this map has no rect worth showing — rect_for
        # would happily hand back one out in the margins.
        if _box_frac_inside(list(box), list(panel.extent)) < 0.6:
            return None
        return panel.rect_for(box)

    def _pick_box(self, key):
        """lat/lon box for a pick the map draws no item for; panels override."""
        return None

    # -- deferred live fetches --------------------------------------------
    def _gate(self, name, thunk):
        """Run `thunk` now if the panel has been shown; else queue it (one
        slot per name, latest wins) for the first showEvent."""
        if getattr(self, "_live", False):
            thunk()
        else:
            self.__dict__.setdefault("_pend", {})[name] = thunk

    def _flush_pending(self):
        """Run the queued fetches and go live. Idempotent."""
        if getattr(self, "_live", False):
            return False
        self._live = True
        pend = self.__dict__.setdefault("_pend", {})
        for thunk in list(pend.values()):
            try:
                thunk()
            except Exception:
                pass
        pend.clear()
        return True

    def warm(self):
        """Start the deferred fetches now, before the panel is ever shown.

        The boot splash calls this while the launcher window is still hidden,
        so the Satellite & Radar tab opens with live imagery already draped
        instead of loading in front of the user. Everything the fetch touches
        (the MapPanel's own extent and raster size) is fixed at build time, so
        a hidden panel warms exactly like a visible one — and because
        _last_preview_at is stamped when the fetch starts, the panel's first
        real showEvent sees fresh imagery and doesn't refetch.
        """
        self._flush_pending()

    def imagery_landed(self):
        """True once a fetch has come back — the boot splash's wait condition."""
        return bool(getattr(self, "_img_landed", False))

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._flush_pending():
            return                      # the first fetch covers everything
        # A loop dial moved on the rail while this panel was behind the
        # globe (or the other page). Settle it now rather than wait out the
        # staleness clock, which would leave a 96 on the rail over a
        # twelve-frame loop for five minutes.
        if getattr(self, "_loop_dirty", False):
            self._loop_dirty = False
            self._refresh_imagery(force=True)
            return
        if (time.monotonic() - getattr(self, "_last_preview_at", 0.0)
                > self._STALE_S):
            self._show_selected()

    def _show_selected(self):
        """Re-preview the current selection; panel subclasses implement."""


class SatSectorMapPanel(_EmbeddedMixin, SatSectorMapDialog):
    """SatSectorMapDialog as the Satellite tab's always-on side panel.

    The imagery-as-map behaviour lives on the dialog now; what the panel adds
    is the GUI wiring: the card's combos drive it (sync -- bird, product and
    sector together), picks fire a callback instead of closing, and fetches
    wait for first show. Only the bird and the product cost a fetch; a sector
    change just marks the selected box rather than re-cropping anything."""

    def __init__(self, parent=None, satellites=None, current_bird=None,
                 on_picked=None):
        super().__init__(parent, satellites, current_bird)
        self._embed_init(on_picked)
        # The card above already shows Bird + position; hide the panel's row.
        for i in range(self.top_row.count()):
            w = self.top_row.itemAt(i).widget()
            if w is not None:
                w.setVisible(False)

    # -- GUI-driven state --------------------------------------------------
    def set_overlays(self, glm=None, radar=None):
        """Mirror the card's GLM / Radar switches onto the live map.

        Returns whether anything changed, so sync() can decide whether this is
        the change that has to refetch (an overlay is baked into the frames --
        see _refresh_imagery -- so there is no cheaper way to add or remove
        one than to draw them again)."""
        changed = False
        for attr, val in (("_overlay_glm", glm), ("_overlay_radar", radar)):
            if val is None:
                continue
            if bool(val) != bool(getattr(self, attr, False)):
                setattr(self, attr, bool(val))
                changed = True
        return changed

    def sync(self, bird=None, product=None, key=None, label=None,
             glm=None, radar=None, storm=None, mw_platform=None):
        """The whole card state in one call — bird, product, sector, overlays.

        One entry point rather than three setters because a bird switch
        repopulates the product menu: called separately, the panel would fetch
        the old bird in the new product and then immediately supersede it. The
        product is adopted quietly first, so whichever change is going to
        rebuild does it once, already knowing which channel to ask for."""
        product_changed = self.set_product(product, refresh=False)
        overlay_changed = self.set_overlays(glm, radar)
        if bird and bird != self.bird_combo.currentText() \
                and self.bird_combo.findText(bird) >= 0:
            self.bird_combo.setCurrentText(bird)      # fires _rebuild -> fetch
        elif product_changed or overlay_changed:
            # Debounced, because this is the combo a held arrow key walks: a
            # bird or sector change is one deliberate act, a product change can
            # be fifteen on the way to the one you wanted.
            self._refresh_imagery(force=True, debounce_ms=self._DEBOUNCE_MS)
        # Before show_sector: its highlight and caption both read the storm.
        self._storm_sel = str(storm).strip() if storm else None
        # The microwave floater's frames ARE the storm's passes, so the storm
        # and the platform pin are what it fetches (a no-op when unchanged).
        self._mw_platform = (mw_platform or "").strip() or None
        self._refresh_mw()
        self.show_sector(key, label)

    def show_sector(self, key, label):
        """Mark the sector the GUI's combos have selected, walking the map to
        whichever level draws it — picking 'Florida' in the Sector combo should
        land you on the CONUS view with Florida lit, not on an index where the
        box isn't drawn.

        That walk goes BOTH ways. The continental views (North America, the
        E. Pacific basin) are too big for any region to claim, so they live on
        the index -- and picking one while the map was drilled into a region
        used to change nothing at all: pick CONUS, then North America, and the
        map sat there still showing CONUS with no box lit, because the NA box
        does not exist on that page. Stepping back out is the same move the
        radar panel already makes for its whole-domain picks.

        THREE levels now, so it also walks out of a drilled-in sector frame
        (enter_zoom) when the combo moves to something that frame doesn't draw
        -- otherwise selecting Texas while drilled into Florida lit a box the
        map wasn't showing."""
        self._sel = (key, label)
        region = self.region_of(key)
        # region None + a box on the index = a top-level sector: go back out to
        # it. region None + NO box anywhere (full disk, floaters, meso) = stay
        # put; _sel_note says why, and yanking the user out of a region view
        # would cost them the page they were working on for nothing.
        if getattr(self, "_picking", False):
            pass                          # mid-pick: the pick reframes the map
        elif region != self._region and (region is not None
                                         or key in getattr(self, "_loose", {})):
            self.enter_region(region)     # rebuild re-highlights on the way out
        elif self._zoom is not None \
                and key not in getattr(self, "_drawn_keys", ()):
            self.exit_zoom()              # the drilled-in frame can't show it
        self._highlight(key)
        self._set_caption(note=self._sel_note(key, label))

    def _sel_note(self, key, label):
        """Caption line for a selection the map itself can't show: the full-disk
        / hemisphere / floater sectors have no fixed box (they're the side-list
        rows), so without this the panel would look like nothing happened.

        Recomputed on every rebuild (via _start_bird_preview), which is what
        keeps the drilled-in line below in step with the frame."""
        if self._zoom is not None:
            # The FRAME, not the selection: "drilled in" has to name the
            # sector the loop is actually being fetched for.
            zkey, zlabel = self._zoom[0], self._zoom[1]
            # A floater's frame is ONE SCAN of a moving target. The footprint
            # item redraws where the meso is now, so the valid time here is the
            # one on the box you can see, and the drilled frame is where it was
            # when you went in.
            mb = getattr(self, "_meso_live_boxes", {}).get(zkey)
            when = f" · footprint valid {mb[1]}" if mb else ""
            if "@" in zkey:
                when = self._storm_when(zkey.split("@", 1)[1])
            return (f"{zlabel}{when} — drilled in: the loop is fetched at this "
                    f"sector's own extent. ← steps back out.")
        if not key or self.extents.get(key) is not None:
            return ""
        if key in ("tcweb_floater", "fbmw_floater"):
            # Its own canvas says what it is showing (or that it wants a
            # storm); the storm-box line below is about a map it does not have.
            return ""
        mb = getattr(self, "_meso_live_boxes", {}).get(key)
        if mb:
            return f"{label} · live meso footprint valid {mb[1]}"
        if storm_floater_key(key) and getattr(self, "_storm_floater", None):
            return self._storm_note(label)
        return f"{label} selected — no fixed box on this map; Generate renders it."

    def _storm_when(self, sid):
        """' · 18:00Z fix +2.4 h' for a located storm, '' when unknown."""
        for st in (getattr(self, "_storm_data", None) or []):
            if st["id"] == sid and st.get("valid"):
                dr = st.get("dr_h") or 0
                return (f" · box on the {st['valid']} fix"
                        + (f", run forward {dr:g} h" if dr else ""))
        return ""

    def _storm_note(self, label):
        """Caption for the storm-floater sector: which storm it is aimed at,
        or how to aim it. The footprints only come up under the cursor, so
        this line is what says they are there at all."""
        if getattr(self, "_storm_error", "") \
                and not getattr(self, "_storm_inflight", False):
            return (f"{label} — the active-storm list could not be reached, "
                    f"so no storm boxes are drawn; pick the storm on the rail.")
        if getattr(self, "_storm_inflight", False) \
                or getattr(self, "_storm_data", None) is None:
            return f"{label} — locating active storms…"
        sel = getattr(self, "_storm_sel", None)
        for _box, st, title in getattr(self, "_storm_boxes", {}).values():
            if sel and storm_matches(st, sel):
                return (f"{title}{self._storm_when(st['id'])} — click its box "
                        f"to drill in; Generate renders it.")
        n = len(getattr(self, "_storm_boxes", {}))
        if n:
            return (f"{label} — {n} active storm{'s' if n != 1 else ''} on "
                    f"this map: move the cursor over the map and click a "
                    f"storm's box to aim the floater at it.")
        return (f"{label} — no active storm on this map right now "
                f"(step ← out to the whole disk if you are inside a region).")

    def _show_selected(self):
        self._refresh_imagery(force=True)
        self._rehighlight()

    def enter_zoom(self, key, label=None, extent=None):
        """Drilling in also marks that sector as the panel's selection.

        The GUI's own cascade sets the same thing a moment earlier (the pick
        goes out to the Sector combo and syncs straight back), but the panel
        must not depend on it: the caption note is recomputed from the selection
        on every rebuild (see _sel_note), so a product change while drilled in
        would otherwise stop saying which frame you are in."""
        if not SatSectorMapDialog.enter_zoom(self, key, label, extent):
            return False
        # The dialog resolved the label on the way in (a floater's comes from
        # the side-list row, not from the catalog), so take its answer rather
        # than looking the key up again and coming back with the bare key.
        lbl = self._zoom[1]
        self._sel = (key, lbl)
        self._set_caption(note=self._sel_note(key, lbl))
        return True

    def _pick_box(self, key):
        """Box for a sector whose item isn't in the scene: the fixed catalog
        first, then a floater's live footprint (which has no fixed box at all —
        it's wherever the meso is scanning right now)."""
        box = self.extents.get(key)
        if box is None:
            live = (getattr(self, "_meso_live_boxes", {}).get(key)
                    or getattr(self, "_storm_boxes", {}).get(key))
            box = live[0] if live else None
        return list(box) if box else None

    def _start_bird_preview(self, bird):
        SatSectorMapDialog._start_bird_preview(self, bird)
        sel = getattr(self, "_sel", None)
        if sel:
            self._set_caption(note=self._sel_note(*sel))

    def _start_meso_fetch(self, bird):
        self._gate("meso",
                   lambda: SatSectorMapDialog._start_meso_fetch(self, bird))

    def _start_storm_fetch(self):
        self._gate("storm",
                   lambda: SatSectorMapDialog._start_storm_fetch(self))

    def _draw_storm_boxes(self):
        # The footprints land after the map is up (or come back with a
        # rebuild); the floater sector's caption counts them, so say it again.
        SatSectorMapDialog._draw_storm_boxes(self)
        sel = getattr(self, "_sel", None)
        if sel and storm_floater_key(sel[0]) and self._zoom is None:
            self._set_caption(note=self._sel_note(*sel))

    def set_storm(self, arg):
        SatSectorMapDialog.set_storm(self, arg)
        self._refresh_mw()
        sel = getattr(self, "_sel", None)
        if sel and storm_floater_key(sel[0]) and self._zoom is None:
            self._set_caption(note=self._sel_note(*sel))

    def _on_meso_ready(self, tagged, data):
        # The live footprints land after the map is up; refresh the caption in
        # case the selected sector is one of them.
        SatSectorMapDialog._on_meso_ready(self, tagged, data)
        sel = getattr(self, "_sel", None)
        if sel and sel[0] in getattr(self, "_meso_live_boxes", {}):
            self._set_caption(note=self._sel_note(*sel))


class RadarMapPanel(_EmbeddedMixin, RadarMapDialog):
    """RadarMapDialog as the Radar tab's always-on side panel.

    Drawing the echoes on the map is the dialog's job now; what the panel adds
    is the GUI wiring. show_region() -- which the GUI calls on every
    continent/region cascade -- walks the map to the level that draws the
    selection (its region view, the US index, or the world) and marks the box
    there, so picking Japan in the combo previews Japan rather than reporting
    that CONUS can't show it."""

    _MAX_EXTRA_GRIDS = 12     # panel lives all session; a few more one-shot grids

    def __init__(self, parent=None, on_picked=None):
        super().__init__(parent)
        self._embed_init(on_picked)
        self._mrms_extents = {k: list(spec[:4])
                              for k, spec in load_radar_regions().items()}
        self._world_extents = {k: list(v[:4])
                               for k, v in load_world_radar_regions().items()}

    # -- GUI-driven selection ----------------------------------------------
    def show_region(self, key, extent=None, label=None):
        self._sel = (key, extent, label)
        label = label or self._labels.get(key, key or "")
        region = self.region_of(key)
        if getattr(self, "_picking", False):
            pass                          # mid-pick: the pick reframes the map
        elif region is not None:
            self.enter_region(region)     # follow the combo into its region
        elif key and key != "__custom__":
            # A whole-domain pick (CONUS, Guam, Canada, the globe): step to the
            # index that draws it. A custom box stays wherever it was drawn.
            self._goto("us" if key in self._mrms_extents else "world", None)
        self._highlight(key)
        # Only what the map genuinely cannot show gets said in the caption.
        note = ""
        if key == "__custom__" and extent:
            note = f"{label} — {fmt_extent(list(extent[:4]))}"
        elif key in self._world_side:
            note = f"{label} — the whole map below."
        elif key and key not in self._mrms_extents \
                and key not in self._world_extents:
            note = f"{label} — off this map; Generate renders it."
        self._set_caption(note=note)

    def _show_selected(self):
        self._refresh_imagery(force=True)
        self._rehighlight()

    def _pick_box(self, key):
        """Box for a region whose own item isn't in the scene — either
        catalog, since a pick can come off the side list at any level."""
        box = self._mrms_extents.get(key) or self._world_extents.get(key)
        return list(box) if box else None


# ---------------------------------------------------------------------------
# Skew-T sounding-site picker
# ---------------------------------------------------------------------------
class _AvailSignals(QObject):
    """Carries the off-thread sounding-availability roster back to the GUI
    thread. Payload: (codes, source, cycle key) — the key lets the handler drop
    a roster for a cycle the user has already changed away from."""
    ready = pyqtSignal(object, str, str)


class StationMapDialog(_BaseMapDialog):
    """Pick a Skew-T sounding site (COD sounding-page style): each station a
    hoverable dot with its code tag, framed by a region combo. picked_key is
    the station code the GUI's ICAO box takes.

    `mode` gates which network is on offer, matching the GUI's Skew-T type
    combo. "observed" shows the radiosonde sites from skewt_raob_sites.py —
    the ones that can actually answer an observed request. Anything else
    ("forecast", "analysis") adds the ~1300 forecast-only BUFKIT sites from
    skewt_fcst_sites.py, dimmer and smaller. Observed is the special case, so
    the test is for IT — matching on "f" left Analysis silently showing the
    radiosonde network, which is the one network it cannot use.

    `cycle` is the synoptic hour the GUI's time combo is on (an int, '12Z', or
    a datetime). In observed mode the dots are then ranked by whether that site
    actually launched at that cycle: full brightness and a code tag for the
    ones that did, a dim untagged dot for the ones that didn't. That ranking is
    the whole point of passing it — the network stopped being uniformly
    00Z/12Z, and a map that ignores the hour sends you clicking on sites that
    have nothing to give. The roster comes from skewt_avail off-thread; until
    it lands (or if it never does), each site's surveyed timetable stands in."""

    def __init__(self, parent=None, mode="observed", cycle=None):
        super().__init__(parent, "Select Skew-T sounding site on map")
        self.mode = ("observed" if str(mode).lower().startswith("o")
                     else "forecast")
        self._hint = ("Hover a site for its station · click to select · "
                      "scroll to zoom (dots stay put), drag to pan")
        self.readout.setText(self._hint)
        self.generate_chk.setText("Plot immediately on pick")
        self._tags_on = True
        self._tag_scale_min = None     # zoom (px/deg) at which tags appear
        self._dots = []
        self._live_dots = {}           # code -> dot, for the availability pass
        self._avail = None             # live roster, once (and if) it lands
        self._flew = None              # the roster the dots are ranked against
        self._avail_src = "schedule"

        try:
            self._obs, obs_regions = load_skewt_raob_sites()
        except Exception as e:                              # noqa: BLE001
            print(f"[sector_map] radiosonde sites unavailable: {e}")
            self._obs, obs_regions = {}, {}

        if self.mode == "observed":
            self._all, self._regions = self._obs, obs_regions
            self._cycle = self._resolve_cycle(cycle)
            head = "Radiosonde sounding sites — region"
        else:
            try:
                self._fcst, self._regions = load_skewt_fcst_sites()
            except Exception as e:                          # noqa: BLE001
                print(f"[sector_map] forecast sites unavailable: {e}")
                self._fcst, self._regions = {}, obs_regions
            # Observed sites are forecast sites too (BUFKIT profiles exist for
            # most of the RAOB network), so they stay on the map — just
            # brighter and tagged. Pad the forecast rows out to the observed
            # shape; they have no launch schedule to carry.
            self._all = {c: (v[0], v[1], v[2], v[3], "")
                         for c, v in self._fcst.items()}
            self._all.update(self._obs)
            self._cycle = None
            head = "Forecast sounding sites — region"

        self.top_row.addWidget(QLabel(head))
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
        if self._cycle is not None:
            self._start_availability()

    # -- which sites flew at the selected cycle ------------------------------
    @staticmethod
    def _resolve_cycle(cycle):
        """Normalise the GUI's time selection to an aware UTC datetime. None
        stays None (forecast mode doesn't rank by cycle)."""
        if cycle is None:
            return None
        if hasattr(cycle, "hour") and hasattr(cycle, "year"):
            return cycle
        try:
            import skewt_avail
            return skewt_avail.resolve_cycle(cycle)
        except Exception:                                   # noqa: BLE001
            return None

    def _scheduled(self):
        """The offline roster: sites whose surveyed timetable includes this
        cycle's hour. Instant, so it's what the map opens with."""
        h = self._cycle.hour
        return {c: v for c, v in self._obs.items()
                if v[4] and h in {int(x) for x in v[4].split('/')}}

    def _start_availability(self):
        """Ask the live feeds who actually flew, off the GUI thread. SPC's
        cycle page is quick; IEM's is a fat response for a station list, and
        between them they can take a couple of seconds — too long to hold the
        dialog closed for, and unnecessary: the surveyed schedule already has
        the map close to right by the time the user's eyes reach it, and the
        live roster only corrects the handful of sites that missed a launch."""
        self._avail_sig = _AvailSignals(self)
        self._avail_sig.ready.connect(self._on_availability)
        sig, cycle = self._avail_sig, self._cycle
        key = f"{cycle:%Y%m%d%H}"

        def _work():
            try:
                import skewt_avail
                codes, source = skewt_avail.observed_availability(cycle)
            except Exception as e:                          # noqa: BLE001
                print(f"[sector_map] availability lookup failed: {e}")
                return
            try:
                sig.ready.emit(codes, source, key)
            except Exception:                               # noqa: BLE001
                pass                                      # dialog already closed

        threading.Thread(target=_work, daemon=True).start()

    def _on_availability(self, codes, source, key):
        """GUI-thread slot: re-rank the dots in place against the live roster.
        Restyling beats rebuilding — a rebuild would drop and re-add the
        basemap pixmap and blink the whole map."""
        if not self._alive or self._cycle is None:
            return
        if key != f"{self._cycle:%Y%m%d%H}":
            return                                          # cycle moved on
        self._avail = self._flew = set(codes)
        self._avail_src = source
        self._dots = []
        for code, dot in self._live_dots.items():
            quiet = code not in self._flew
            dot.set_secondary(quiet, self._grounded_note(code) if quiet else "")
            if quiet:
                self._dots.append(dot)      # the zoom-declutter list
        self._update_count(len(self._live_dots))

    def _grounded_note(self, code):
        """Why a dot is dim — and, when the surveyed timetable knows, when that
        site does go up, so the answer is "come back at 18Z" rather than a
        station that just looks broken."""
        if self._cycle is None:
            return ""
        sched = (self._obs.get(code) or (0, 0, "", "", ""))[4]
        return (f"no {self._cycle:%H}Z sounding"
                + (f" — this site launches {sched}Z" if sched else ""))

    def _update_count(self, shown):
        if self._cycle is None:
            n_obs = sum(1 for c in self._live_dots if c in self._obs)
            self.count_lbl.setText(
                f"· {shown} sites ({n_obs} with observed soundings)")
            return
        n = sum(1 for c in self._live_dots
                if self._flew is None or c in self._flew)
        src = "live" if self._avail_src == "live" else "typical schedule"
        self.count_lbl.setText(f"· {n} of {shown} launched at "
                               f"{self._cycle:%HZ %d %b} ({src})")

    # -- the network for the chosen region, reframed per region --------------
    def _rebuild(self):
        # Retire any prior panel so its in-flight basemap render can't repaint
        # into (or crash on) the scene we're about to clear.
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self.scene.clear()
        self._dots = []
        self._live_dots = {}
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
            self.readout.setText(
                f"No {'radiosonde' if self.mode == 'observed' else 'forecast'} "
                f"sites in {name}.")
            self.count_lbl.setText("")
            return

        # Ranking. Forecast mode dims the sites with no radiosonde; observed
        # mode dims the ones that didn't fly at the selected cycle, falling
        # back to their surveyed timetable until the live roster lands.
        if self._cycle is None:
            self._flew = None
        elif self._avail is not None:
            self._flew = self._avail
        else:
            self._flew = set(self._scheduled())
        flew = self._flew

        self.readout.setText(self._hint)
        panel = MapPanel(self.scene, self, ext, {},
                         1500.0 / (ext[1] - ext[0]))
        # Code tags stay hidden until a degree of longitude is ~35 screen px
        # wide — below that the labels of a 1000-site network just collide.
        self._tag_scale_min = 35.0 / panel.ppd
        for code, (lat, lon, city, icao, _cyc) in sorted(sub.items()):
            quiet = (code not in flew) if flew is not None else (code not in self._obs)
            dot = StationDotItem(code, city, icao, lat, lon,
                                 panel.pos_for(lon, lat), self,
                                 secondary=quiet,
                                 note=self._grounded_note(code) if quiet else "")
            self.scene.addItem(dot)
            self._live_dots[code] = dot
            if dot.secondary:
                self._dots.append(dot)
        self._update_count(len(sub))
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


class _RadarDotItem(StationDotItem):
    """A radar site dot: the ICAO is the key already, so the readout does not
    repeat it the way a sounding station's WMO-code-plus-ICAO line does."""

    def readout_text(self):
        ns = "S" if self.lat < 0 else "N"
        ew = "W" if self.lon < 0 else "E"
        return (f"{self.key} — {self.city}   ·   "
                f"{abs(self.lat):.2f}°{ns} {abs(self.lon):.2f}°{ew}"
                + (f"   ·   {self.note}" if self.note else ""))


class NexradSiteMapDialog(_BaseMapDialog):
    """Pick a WSR-88D on a map -- COD's "Dual-Pol Radar Site Selection" box,
    for the Radar page's NEXRAD pane. One dot per site the Level III feed
    carries (nexrad_sites), framed by COD's regions; the site on screen now
    is lit. picked_key is the ICAO."""

    wants_generate_chk = False
    wants_loop_dials = False

    # Every site in nexrad_sites has to sit inside one of these, or the map
    # cannot reach it: _region_of falls back to CONUS and the dot is never
    # drawn. Alaska runs east to -129 for the panhandle (PACG Sitka is at
    # -135.5), and the two USFK radars on the Level III feed need Korea.
    # Every site in nexrad_sites.SITES has to fall in exactly one of these, or
    # the dialog opens on CONUS with nothing lit and no entry in the combo can
    # draw that dot. The world radars (Australia's BOM network, Europe, Japan,
    # the rest) arrived with the site list and needed boxes of their own; the
    # edges below are cut against the real coordinates, which is why several
    # stop just short of a neighbour (Canada starts above CONUS's 50.5, Japan
    # starts east of Camp Humphreys so Korea keeps it). test_nexrad_site_map
    # holds both halves: no site homeless, no site claimed twice.
    REGIONS = {
        "CONUS": (-126.0, -65.0, 23.0, 50.5),
        "Alaska": (-170.0, -129.0, 53.0, 67.5),
        "Hawaii": (-161.5, -153.5, 18.0, 23.0),
        "Puerto Rico": (-69.0, -63.5, 16.5, 20.0),
        "Guam": (142.5, 147.0, 11.5, 15.5),
        "Korea": (124.0, 130.0, 33.0, 39.0),
        "Japan": (127.4, 149.0, 24.0, 46.0),
        "Canada": (-128.9, -52.0, 50.51, 72.0),
        "Atlantic Canada": (-60.0, -52.0, 43.0, 50.5),
        "Mexico & C. America": (-118.0, -70.0, 7.9, 22.9),
        "South America": (-82.0, -34.0, -56.0, 7.8),
        "Europe": (-11.0, 45.0, 34.95, 71.5),
        "Africa": (-18.0, 33.9, -35.0, 34.9),
        "Middle East": (34.0, 60.0, 12.0, 34.9),
        "South Asia": (66.0, 92.0, 5.0, 35.9),
        "Southeast Asia": (95.0, 126.9, -11.0, 23.0),
        "Australia": (110.0, 156.0, -45.0, -9.0),
        "New Zealand": (164.0, 179.9, -48.0, -28.5),
    }

    def __init__(self, parent=None, current=None):
        super().__init__(parent, "Select NEXRAD site on map")
        from nexrad_sites import SITES
        self._sites = SITES
        self._current = (current or "").upper()
        self._hint = ("Hover a radar for its site · click to load it · "
                      "scroll to zoom, drag to pan")
        self.readout.setText(self._hint)
        self._tags_on = True
        self.top_row.addWidget(QLabel("Dual-pol radar sites — region"))
        self.region_combo = QComboBox()
        self.region_combo.addItems(list(self.REGIONS))
        self.region_combo.setCurrentText(self._region_of(self._current))
        self.region_combo.currentTextChanged.connect(lambda _t: self._rebuild())
        self.top_row.addWidget(self.region_combo)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet(f"color:{PAL['muted']};")
        self.top_row.addWidget(self.count_lbl)
        self.top_row.addStretch(1)
        self.side_scroll.setVisible(False)
        self._rebuild()

    def _region_of(self, icao):
        v = self._sites.get(icao)
        if v:
            for name, (x0, x1, y0, y1) in self.REGIONS.items():
                if x0 <= v[3] <= x1 and y0 <= v[2] <= y1:
                    return name
        return "CONUS"

    def _rebuild(self):
        for p in getattr(self, "_live_map_panels", []):
            p._cancelled = True
        self.scene.clear()
        self.live_dots = {}
        name = self.region_combo.currentText()
        ext = list(self.REGIONS.get(name, self.REGIONS["CONUS"]))
        panel = MapPanel(self.scene, self, ext, {},
                         1500.0 / (ext[1] - ext[0]))
        for icao, (city, st, lat, lon) in sorted(self._sites.items()):
            if not (ext[0] <= lon <= ext[1] and ext[2] <= lat <= ext[3]):
                continue
            here = icao == self._current
            dot = _RadarDotItem(icao, f"{city}, {st}" if st else city, icao,
                                 lat, lon, panel.pos_for(lon, lat), self,
                                 note="on screen now" if here else "")
            self.scene.addItem(dot)
            self.live_dots[icao] = dot
            if here:
                dot.set_hot(True)
        self.count_lbl.setText(f"· {len(self.live_dots)} radars")
        self.view.fit_all()

    def on_hover(self, item):
        super().on_hover(item)
        # The site on screen stays lit after the mouse leaves it.
        cur = self.live_dots.get(self._current)
        if item is None and cur is not None:
            cur.set_hot(True)


# ---------------------------------------------------------------------------
# Airport catalog (airportsdata) — nearest-station lookups for the meteogram/
# windrose pickers and ICAO snapping in the cross-section route builder.
# ---------------------------------------------------------------------------
_AIRPORTS = {}


def fmt_lonlat(lat, lon):
    """'33.64°N 84.43°W' — hemispheres from the sign, both of them. The station
    pickers only ever looked at North America and hard-coded N/W; the route map
    is a world map, so half the planet would have been labeled wrong."""
    lon = ((lon + 180.0) % 360.0) - 180.0
    return (f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'} "
            f"{abs(lon):.2f}°{'E' if lon >= 0 else 'W'}")


def _airport_catalog(scope="usca"):
    """(codes, names, lats[np], lons[np]) for airports with an IATA code (a good
    proxy for METAR-reporting sites), loaded once per scope, lazily (~1 s).

    'usca' is the US/Canada network the meteogram and windrose pickers offer.
    'world' is every country, for the cross-section route map: that map spans
    the globe, and a US/CA-only catalog out there means a click on Perth snaps
    to nothing and the readout names an airport an ocean away."""
    cached = _AIRPORTS.get(scope)
    if cached is None:
        import numpy as np
        import airportsdata
        world = scope == "world"
        rows = [(a["icao"],
                 f"{a['name']}, {a['city']} {a['subd']}"
                 + (f" ({a['country']})" if world else ""),
                 a["lat"], a["lon"])
                for a in airportsdata.load("icao").values()
                if a["iata"] and (world or a["country"] in ("US", "CA"))]
        rows.sort()
        cached = _AIRPORTS[scope] = (
            [r[0] for r in rows], [r[1] for r in rows],
            np.array([r[2] for r in rows]),
            np.array([r[3] for r in rows]))
    return cached


def _nearest_airport(lat, lon, scope="usca"):
    """(icao, name, lat, lon, km) of the closest catalog airport.

    Equirectangular distance, but the longitude difference is WRAPPED: on a
    world map 179°E and 179°W are two degrees apart, not 358."""
    import numpy as np
    codes, names, lats, lons = _airport_catalog(scope)
    coslat = np.cos(np.radians(lat))
    dlon = (lons - lon + 180.0) % 360.0 - 180.0
    d2 = (lats - lat) ** 2 + (dlon * coslat) ** 2
    i = int(np.argmin(d2))
    return codes[i], names[i], float(lats[i]), float(lons[i]), \
        float(np.sqrt(d2[i]) * 111.2)


class _NearestAirportMixin:
    """Adds a full-map hover catcher: as the cursor moves, the closest airport
    lights up (marker + readout); a click hands it to _on_airport_click()."""

    def _init_nearest(self, panel, dot_layer=True, scope="usca",
                      far_km=float("inf")):
        self._panel = panel
        self._ap_scope = scope
        # Past this, the nearest airport is not what the cursor is pointing at:
        # the marker would be flung to the far side of an ocean. Hide it and let
        # the readout speak for the cursor instead.
        self._near_far_km = far_km
        if dot_layer:   # faint density layer so the network is visible
            _, _, lats, lons = _airport_catalog(scope)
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
        scope = getattr(self, "_ap_scope", "usca")
        icao, name, alat, alon, km = _nearest_airport(lat, lon, scope)
        self._near_icao = icao
        self._near_marker.setPos(self._panel.pos_for(alon, alat))
        self._near_marker.setVisible(km <= getattr(self, "_near_far_km",
                                                   float("inf")))
        self._near_tag.setText(icao)
        self.readout.setText(self._near_readout(icao, name, alat, alon, km,
                                                lon, lat))
        self._hover_lonlat = (lon, lat)

    def _near_readout(self, icao, name, alat, alon, km, lon, lat):
        """Readout line for the airport under the cursor. Overridden where a
        click does something other than select that airport."""
        return (f"{icao} — {name}   ·   {fmt_lonlat(alat, alon)}"
                f"   ({km:.0f} km from cursor)")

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

    def activate(self, scene_pos=None):
        """The click surface of the maps that pick a POINT rather than a box
        (the route builder, the nearest-station and river-gauge pickers).
        There is no target to hit here -- the catcher is the whole panel -- so
        the position is the entire answer, and it has to arrive from the view
        because the item itself never sees the press any more."""
        self.owner._on_catcher_click(scene_pos)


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
                      "click to select it · scroll to zoom, drag to pan")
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
def _great_circle(a, b, n=48):
    """(lon, lat) samples along the geodesic from waypoint a to b, endpoints
    included. WGS84 via pyproj — the same ellipsoid cross_section.py walks — so
    the drawn leg is the leg that gets plotted. Without pyproj the endpoints
    alone are returned, which is the straight line this used to draw."""
    (lon_a, lat_a), (lon_b, lat_b) = a, b
    try:
        from pyproj import Geod
        mid = Geod(ellps="WGS84").npts(lon_a, lat_a, lon_b, lat_b, n)
    except Exception:
        mid = []
    return [(lon_a, lat_a)] + [(lo, la) for lo, la in mid] + [(lon_b, lat_b)]


def _split_dateline(pts, edge=180.0):
    """Split a lon/lat track into runs wherever it crosses the antimeridian,
    carrying the crossing point out to the edge of each run so the two pieces
    meet the frame at the same latitude."""
    runs, cur = [], [pts[0]]
    for (lo0, la0), (lo1, la1) in zip(pts, pts[1:]):
        if abs(lo1 - lo0) > 180.0:                      # wrapped
            step = ((lo1 - lo0 + 180.0) % 360.0) - 180.0
            side = edge if step > 0 else -edge
            f = (side - lo0) / step if step else 0.0
            lat_x = la0 + f * (la1 - la0)
            cur.append((side, lat_x))
            runs.append(cur)
            cur = [(-side, lat_x)]
        cur.append((lo1, la1))
    runs.append(cur)
    return runs


class RouteMapDialog(_BaseMapDialog, _NearestAirportMixin):
    """Build a cross_section.py waypoint route by clicking the map. Clicks
    within ~15 km of a catalog airport snap to its ICAO; elsewhere they become
    lat,lon waypoints. picked_route is the ordered list of waypoint strings.

    The map is the whole world, because the product is. cross_section.py cuts
    great-circle legs through any waypoint GFS covers, and typing KATL YPPH into
    the card always worked — only the picker was North America, so any route
    that left that frame had to be entered by hand."""

    SNAP_KM = 15.0
    # Nearest-airport marker gives up past this — mid-Pacific there is nothing
    # under the cursor worth pointing at, and a click there is a lat,lon anyway.
    FAR_KM = 900.0

    def __init__(self, parent=None):
        super().__init__(parent, "Draw cross-section route on map")
        self.picked_route = []
        self._wp_items = []
        self._hint = ("Click to add waypoints (snaps to airports within "
                      "15 km) · ↶ removes the last · ✓ Use route when done"
                      " · scroll to zoom, drag to pan")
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

        # 3600 px wide, not the 1500 the framed pickers use: this sheet is 360°
        # across and still gets zoomed down to a terminal area, so at their
        # width the coastline would be a smear by the time you were picking an
        # airport. 10 px/deg is about what the old North America frame gave, and
        # it renders in ~1.3 s — once, then it's cached.
        extent = [-180.0, 180.0, -90.0, 90.0]
        panel = MapPanel(self.scene, self, extent, {},
                         3600.0 / (extent[1] - extent[0]))
        self._init_nearest(panel, dot_layer=True, scope="world",
                           far_km=self.FAR_KM)
        pen = QPen(QColor(PAL["cyan_hi"])); pen.setWidthF(2.0)
        pen.setCosmetic(True)
        self._route_pen = pen
        self._line_items = []
        self.view.fit_all()

    def _near_readout(self, icao, name, alat, alon, km, lon, lat):
        """Out here most of the map is nowhere near an airport, so say what the
        click will actually drop rather than only naming the nearest field."""
        if km <= self.SNAP_KM:
            return (f"{icao} — {name}   ·   {fmt_lonlat(alat, alon)}"
                    f"   · click snaps to {icao}")
        near = (f"   (nearest {icao}, {km:.0f} km)" if km <= self.FAR_KM
                else "")
        return f"Click adds waypoint {lat:.2f},{lon:.2f}" \
               f"   ·   {fmt_lonlat(lat, lon)}{near}"

    def _on_airport_click(self, scene_pos):
        lon, lat = self._lonlat_at(scene_pos)
        lon = ((lon + 180.0) % 360.0) - 180.0
        icao, name, alat, alon, km = _nearest_airport(lat, lon, "world")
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
        self._wp_items.append((dot, plon, plat))
        self._redraw_lines()
        self._show_route()

    def _redraw_lines(self):
        """Draw each leg as the great circle it is.

        A straight line in the scene is a straight line in plate carrée, which
        is not the path the plot cuts: across the Pacific the two are thousands
        of miles apart, and a leg that crosses the antimeridian would be drawn
        backwards across the entire map. Sample the geodesic (pyproj, the same
        one cross_section.py stitches with) and break the track at the dateline
        so it leaves one edge and returns on the other."""
        for it in self._line_items:
            self.scene.removeItem(it)
        self._line_items = []
        pts = [(lo, la) for _, lo, la in self._wp_items]
        for a, b in zip(pts, pts[1:]):
            for run in _split_dateline(_great_circle(a, b)):
                if len(run) < 2:
                    continue
                path = QPainterPath(self._panel.pos_for(*run[0]))
                for lo, la in run[1:]:
                    path.lineTo(self._panel.pos_for(lo, la))
                it = self.scene.addPath(path, self._route_pen)
                it.setZValue(6.5e6)
                self._line_items.append(it)

    def _show_route(self):
        self.readout.setText("Route:  " + "  →  ".join(self.picked_route)
                             if self.picked_route else self._hint)

    def _undo(self):
        if not self.picked_route:
            return
        self.picked_route.pop()
        dot = self._wp_items.pop()[0]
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

            def activate(s, scene_pos=None):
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


def hydro_cache_stamp():
    """mtime of the newest NWPS gauge cache, or 0.0 when there is none.

    What the river map compares against before it redraws: a Generate run,
    the rota, or this map's own refresh writes a new file, and the map wants
    to know it has something new to show without reading 12k gauges to find
    out."""
    import glob
    import hydro_maps
    best = 0.0
    for p in glob.glob(os.path.join(hydro_maps.CACHE_DIR, "nwps_*.json")):
        try:
            best = max(best, os.path.getmtime(p))
        except OSError:
            continue
    return best


class _GaugeSignals(QObject):
    """Carries the off-thread gauge-load result back to the GUI thread."""
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)
    done = pyqtSignal()


class HydroMapDialog(_BaseMapDialog):
    """Every NWPS river gauge on a CONUS map, colored the way the Hydrology
    row's product would draw it -- observed flood category, forecast
    category, or observed streamflow -- with hydro_maps' regions as boxes to
    drill into, the way the flat satellite picker drills into a sector.

    This IS the river flood / streamflow product, live, rather than a picture
    of where it would be drawn: the same gauges, the same categories and
    colors as hydro_maps.py, so what the map shows and what Generate files
    cannot disagree.

    Two things a click can mean, and which one is settled by where it lands:

      * on a region box (the CONUS frame only) -- frame that region; the
        owner is told (kind "region") so the rail's Region combo follows.
      * anywhere else -- pick the gauge nearest the cursor (kind "gauge"):
        its NWS id is what the Single River Gauge row takes verbatim.

    `boxes=False` is the gauge PICKER: no region boxes, every click a gauge,
    which is what the modal GaugeMapDialog and the panel's gauge mode are.

    The nearest gauge tracks the cursor whether or not a box is under it.
    Hover events stop at the topmost item that takes them, so the full-panel
    catcher never sees a move that lands on a box; the tracking rides the
    view's own move channel (_hover_boxes_update) instead, which fires for
    every move on the map regardless of what is under the pointer.
    """

    hover_boxes = False           # the markers ARE the content; never hide them
    FLOOD = ("major", "moderate", "minor", "action")
    # product code -> the gauge field it colors by (None = streamflow ramp)
    PRODUCTS = {"floodstatus": "obs_cat", "floodoutlook": "fcst_cat",
                "streamflow": None}
    PRODUCT_LABELS = {"floodstatus": "Observed flood status",
                      "floodoutlook": "Forecast flood outlook",
                      "streamflow": "Observed streamflow"}
    CONUS = "CONUS"
    _HINT_FLOOD = ("Click a region to frame it · the nearest gauge follows the "
                   "cursor, click off a box to pick it · scroll to zoom, drag "
                   "to pan")
    _HINT_GAUGE = ("Move the cursor — the nearest river gauge lights up · "
                   "click to select it · scroll to zoom, drag to pan")
    # A cache older than this is refreshed when the map asks for a fresh set
    # (hydro_maps' own hourly window).
    _FRESH_S = 3600.0

    def __init__(self, parent=None, title="River flood / streamflow",
                 product="floodstatus", boxes=True):
        super().__init__(parent, title)
        import numpy as np
        import hydro_maps
        self._np = np
        self._hm = hydro_maps
        self.regions = {v.get("name", k): list(v["extent"])
                        for k, v in hydro_maps.REGIONS.items()}
        self._region_key = {v.get("name", k): k
                            for k, v in hydro_maps.REGIONS.items()}
        try:
            self._catcol = dict(hydro_maps.CAT_COLOR)
            self._cats = list(hydro_maps.CATS)
        except Exception:                        # noqa: BLE001
            self._catcol, self._cats = {}, []
        self._product = product if product in self.PRODUCTS else "floodstatus"
        self._boxes_on = bool(boxes)
        self._pick_mode = "flood" if boxes else "gauge"
        self.picked_kind = None
        self._hint = self._HINT_FLOOD if boxes else self._HINT_GAUGE
        self.readout.setText("Loading river gauges…")
        self.side_scroll.setVisible(False)
        self.back_btn.setText("← CONUS")
        self.back_btn.setToolTip("Back out to the whole CONUS frame")

        self.top_row.addWidget(QLabel("Region"))
        self.region_combo = QComboBox()
        self.region_combo.addItems(list(self.regions.keys()))
        self.region_combo.currentTextChanged.connect(self._on_region_combo)
        self.top_row.addWidget(self.region_combo)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet(f"color:{PAL['muted']};")
        self.top_row.addWidget(self.count_lbl)
        self.top_row.addStretch(1)

        # The legend, under the readout: the product's categories with their
        # NATIONAL counts (what the rendered product's legend says too), or
        # the streamflow ramp.
        self.legend = QLabel("")
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        self.legend.setStyleSheet(f"color:{PAL['muted']}; font-size:12px;")
        self.legend.setMinimumWidth(1)
        outer = self.layout()
        outer.insertWidget(outer.indexOf(self.readout) + 1, self.legend)

        self._gauges = None          # full national set once the loader returns
        self._stamp = 0.0            # cache mtime the set came from
        self._loading = False
        self._syncing = False        # region combo being set from code
        self._panel = None
        self._sub = []               # gauges currently in the framed region
        self._lats = np.zeros(0)
        self._lons = np.zeros(0)
        self._near = None            # currently-highlighted gauge dict
        self._near_marker = None
        self._near_tag = None
        self._hover_box = None       # the SectorBoxItem under the cursor
        self._counts = {}

        self._sig = _GaugeSignals()
        self._sig.ready.connect(self._on_loaded)
        self._sig.failed.connect(self._on_load_failed)
        self._sig.done.connect(self._on_load_done)

    # -- data ---------------------------------------------------------------
    def load(self, fresh=False):
        """Read the gauges off-thread. A warm cache is an instant JSON read;
        a cold start hits the tiled NWPS fetch (~40 s), which must not freeze
        the GUI. `fresh` also refetches when the newest cache has aged past
        hydro_maps' hourly window, after showing what the cache has."""
        if self._loading:
            return
        self._loading = True
        if self._gauges is None:
            self.readout.setText("Loading river gauges…")
        threading.Thread(target=self._load_worker, args=(bool(fresh),),
                         daemon=True).start()

    def _emit(self, which, *args):
        """Signal the GUI thread unless the dialog is already gone -- the
        thread outlives a closed picker, and a deleted QObject raises."""
        try:
            getattr(self._sig, which).emit(*args)
        except RuntimeError:
            pass

    def _load_worker(self, fresh):
        try:
            stamp = hydro_cache_stamp()
            if self._gauges is None or stamp != self._stamp:
                self._emit("ready", (load_hydro_gauges(), stamp))
            if fresh and time.time() - stamp > self._FRESH_S:
                gauges = self._hm.fetch_gauges()
                stamp2 = hydro_cache_stamp()
                if stamp2 != stamp:
                    self._emit("ready", (gauges, stamp2))
        except Exception as e:                   # noqa: BLE001
            self._emit("failed", str(e))
        finally:
            self._emit("done")

    def _on_load_done(self):
        self._loading = False

    def _on_load_failed(self, msg):
        if self._gauges is None:
            self.readout.setText(f"Could not load gauges: {msg}")

    def _on_loaded(self, payload):
        gauges, stamp = payload
        self._gauges = gauges or []
        self._stamp = float(stamp or 0.0)
        self._last_preview_at = time.monotonic()
        self.readout.setText(self._hint)
        self._rebuild()

    # -- state the owner drives -------------------------------------------
    def frame_extent(self):
        """The lon/lat box on screen: the drilled-in region, else CONUS."""
        if self._zoom is not None:
            return list(self._zoom[2])
        return list(self.regions[self.CONUS])

    def frame_name(self):
        return self._zoom[1] if self._zoom is not None else self.CONUS

    def set_product(self, product):
        """Recolor for another product code (floodstatus / floodoutlook /
        streamflow). Returns whether it changed."""
        if product not in self.PRODUCTS or product == self._product:
            return False
        self._product = product
        self._rebuild()
        return True

    def set_pick_mode(self, mode):
        """'flood' (region boxes on the CONUS frame) or 'gauge' (no boxes,
        every click picks the nearest gauge)."""
        mode = "gauge" if mode == "gauge" else "flood"
        if mode == self._pick_mode:
            return False
        self._pick_mode = mode
        self._hint = self._HINT_GAUGE if mode == "gauge" else self._HINT_FLOOD
        if self._gauges is not None:
            self._rebuild()
        if self._hover_box is None and self._near is None:
            self.readout.setText(self._hint)
        return True

    def set_region(self, name):
        """Frame a region by its display name (CONUS steps back out)."""
        if getattr(self, "_picking", False):
            return                  # the pick in flight frames the map itself
        if name == self.CONUS or name not in self.regions:
            self.exit_zoom()
            return
        self.enter_zoom(self._region_key[name], name)

    def _on_region_combo(self, text):
        if not self._syncing:
            self.set_region(text)

    def _sync_region_combo(self, name):
        if self.region_combo.currentText() == name:
            return
        self._syncing = True
        try:
            self.region_combo.setCurrentText(name)
        finally:
            self._syncing = False

    def enter_zoom(self, key, label=None, extent=None):
        """Frame ONE region. `extent` is ignored: the frame is the catalog's
        box for that region, never a drawn one."""
        name = next((n for n, k in self._region_key.items() if k == key), None)
        if name is None or name == self.CONUS:
            return False
        if self._zoom is not None and self._zoom[0] == key:
            return True                    # already framed on it
        self._zoom = (key, name, list(self.regions[name]))
        self._sync_region_combo(name)
        if self._gauges is not None:
            self._rebuild()
        self._frame_changed()
        return True

    def exit_zoom(self):
        if self._zoom is None:
            return
        self._zoom = None
        self._sync_region_combo(self.CONUS)
        if self._gauges is not None:
            self._rebuild()
        self._frame_changed()

    def _frame_changed(self):
        """The frame moved, by whatever road (a click, ← CONUS, a hover
        drill, the combo). The panel says so; the owner keeps its own
        Region control in step."""

    # -- the scene ----------------------------------------------------------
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
        self._near_marker = self._near_tag = None
        self._hover_box = None
        self._refresh_readout()          # a gauge the old scene lit is gone
        ext = self.frame_extent()
        sub = [g for g in self._gauges
               if ext[0] <= g["lon"] <= ext[1] and ext[2] <= g["lat"] <= ext[3]]
        self._sub = sub
        cat_key = self.PRODUCTS[self._product]

        # The region boxes belong to the CONUS frame in flood mode only: a
        # framed region has nothing under it to drill into, and the picker
        # wants every click to be a gauge.
        boxes = {}
        if self._boxes_on and self._zoom is None and self._pick_mode == "flood":
            for name, box in self.regions.items():
                if name != self.CONUS:
                    boxes[self._region_key[name]] = (name, list(box))
        panel = MapPanel(self.scene, self, ext, boxes, 1500.0 / (ext[1] - ext[0]))
        self._panel = panel

        if cat_key:
            self._draw_category_dots(panel, sub, cat_key)
        else:
            self._draw_flow_dots(panel, sub)
        self._lats = np.array([g["lat"] for g in sub]) if sub else np.zeros(0)
        self._lons = np.array([g["lon"] for g in sub]) if sub else np.zeros(0)

        # Every gauge sits BELOW the hover catcher (zValue < -1e5) so the
        # catcher receives every click that misses a box.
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

        self._update_counts(sub, cat_key)
        self._update_legend(cat_key)
        self._update_crumb()
        try:
            valid = time.strftime("%Y-%m-%d %H:%M UTC",
                                  time.gmtime(self._stamp)) if self._stamp else ""
            panel.set_databar(
                f"NOAA NWPS · {self.PRODUCT_LABELS[self._product]} · "
                f"{len(sub)} gauges", valid)
        except Exception:                        # noqa: BLE001
            pass
        self.view.fit_all()

    def _dot(self, panel, g, r, color, z):
        d = QGraphicsEllipseItem(-r, -r, 2 * r, 2 * r)
        d.setPos(panel.pos_for(g["lon"], g["lat"]))
        d.setPen(QPen(Qt.PenStyle.NoPen))
        d.setBrush(QBrush(color))
        d.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        d.setZValue(z)
        self.scene.addItem(d)

    def _draw_category_dots(self, panel, sub, cat_key):
        """Dots by flood category: flooding gauges larger and on top, the
        quiet ones faint underneath, inactive ones a gray context dot -- the
        same layering hydro_maps._render_category draws."""
        for g in sub:
            cat = g.get(cat_key)
            if cat in self.FLOOD:
                c = QColor(self._catcol.get(cat, "#ff9800"))
                self._dot(panel, g, 3.0, c, -5e5)
            elif cat == "no_flooding":
                c = QColor(self._catcol.get(cat, "#26a69a")); c.setAlpha(150)
                self._dot(panel, g, 1.5, c, -1e6)
            else:
                c = QColor("#4b5563"); c.setAlpha(120)
                self._dot(panel, g, 1.2, c, -1.5e6)

    def _flow_scale(self, flows):
        """(lo, hi) kcfs bounds of the streamflow ramp -- the 2nd/98th
        percentiles hydro_maps.render_streamflow uses, floored the same."""
        np = self._np
        lo, hi = np.nanpercentile(flows, 2), np.nanpercentile(flows, 98)
        return max(float(lo), 0.01), max(float(hi), 1.0)

    def _flow_t(self, flow, lo, hi):
        np = self._np
        return float(np.clip((np.log10(flow + 0.1) - np.log10(lo))
                             / (np.log10(hi) - np.log10(lo) + 1e-6), 0, 1))

    def _draw_flow_dots(self, panel, sub):
        """Observed flow on hydro_maps' turbo log ramp; gauges without a flow
        reading are the gray context dots."""
        np = self._np
        have = [g for g in sub if isinstance(g.get("flow"), (int, float))
                and g["flow"] > 0]
        for g in sub:
            if g not in have:
                c = QColor("#4b5563"); c.setAlpha(120)
                self._dot(panel, g, 1.2, c, -1.5e6)
        if not have:
            self._flow_bounds = None
            return
        flows = np.array([g["flow"] for g in have])
        lo, hi = self._flow_scale(flows)
        self._flow_bounds = (lo, hi)
        cmap = self._turbo()
        for g in have:
            t = self._flow_t(g["flow"], lo, hi)
            r, gg, b, _a = cmap(t)
            self._dot(panel, g, 1.5 + 3.0 * t, QColor.fromRgbF(r, gg, b),
                      -1e6 + 5e5 * t)

    @staticmethod
    def _turbo():
        try:
            from matplotlib import colormaps
            return colormaps["turbo"]
        except Exception:                        # noqa: BLE001
            import matplotlib.pyplot as plt
            return plt.cm.turbo

    def _update_counts(self, sub, cat_key):
        key = cat_key or "obs_cat"
        self._counts = {}
        for g in self._gauges:
            self._counts[g.get(key)] = self._counts.get(g.get(key), 0) + 1
        nflood = sum(1 for g in sub if g.get(key) in self.FLOOD)
        what = ("forecast to flood" if key == "fcst_cat"
                else "at/above flood")
        self.count_lbl.setText(f"· {len(sub)} gauges ({nflood} {what})")

    def _update_legend(self, cat_key):
        if cat_key:
            bits = []
            for cat, col, label, _s, _z in self._cats:
                bits.append(f'<span style="color:{col}; font-size:14px;">●</span> '
                            f'{label} ({self._counts.get(cat, 0)})')
            bits.append('<span style="color:#6b7280; font-size:14px;">●</span> '
                        'inactive / not defined')
            head = ("Observed" if cat_key == "obs_cat" else "Forecast") \
                + " flood category (national gauge count)"
        else:
            bounds = getattr(self, "_flow_bounds", None)
            bits = []
            if bounds:
                lo, hi = bounds
                cmap = self._turbo()
                np = self._np
                for t in (0.0, 0.25, 0.5, 0.75, 1.0):
                    flow = 10 ** (np.log10(lo) + t * (np.log10(hi) - np.log10(lo)))
                    r, g, b, _a = cmap(t)
                    col = QColor.fromRgbF(r, g, b).name()
                    bits.append(f'<span style="color:{col}; font-size:14px;">●'
                                f'</span> {flow:.3g}')
            bits.append('<span style="color:#6b7280; font-size:14px;">●</span> '
                        'no flow reading')
            head = "Observed streamflow, kcfs (log scale)"
        self.legend.setText(f"{head}:&nbsp;&nbsp; " + "&nbsp;&nbsp;&nbsp;".join(bits))

    def _update_crumb(self):
        if self._zoom is not None:
            self.back_btn.show()
            self.crumb.setText(f"{self._zoom[1]}  ·  gauges framed on the "
                               "region — ← CONUS steps back out")
        else:
            self.back_btn.hide()
            self.crumb.setText("CONUS  ·  click a region box to frame it"
                               if self._pick_mode == "flood" and self._boxes_on
                               else "CONUS  ·  click the gauge nearest the cursor")

    # -- the cursor -----------------------------------------------------------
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

    def _gauge_line(self, g):
        la, lo = g["lat"], g["lon"]
        if self._product == "streamflow":
            flow = g.get("flow")
            what = (f"{flow:.1f} kcfs" if isinstance(flow, (int, float))
                    else "no flow reading")
        else:
            key = self.PRODUCTS[self._product]
            cat = (g.get(key) or "n/a").replace("_", " ")
            flow = g.get("flow")
            what = cat + (f"  ·  {flow:.1f} kcfs"
                          if isinstance(flow, (int, float)) else "")
        return (f"{g.get('lid')} — {g.get('name') or ''}   ·   {what}   ·   "
                f"{abs(la):.2f}°{'S' if la < 0 else 'N'} "
                f"{abs(lo):.2f}°{'W' if lo < 0 else 'E'}")

    def _refresh_readout(self):
        parts = []
        box = self._hover_box
        if box is not None:
            try:
                parts.append(f"{box.label} — click to frame the region")
            except RuntimeError:
                self._hover_box = None
        if self._near is not None:
            parts.append(self._gauge_line(self._near))
        self.readout.setText("   |   ".join(parts) if parts else self._hint)

    def _track_gauge(self, sp):
        """Light the gauge nearest scene point `sp` (None = off the map)."""
        if self._panel is None or self._near_marker is None:
            return
        g = None
        if sp is not None and self._panel.scene_rect().contains(sp):
            g = self._nearest(*self._lonlat_at(sp))
        try:
            if g is None:
                self._near = None
                self._near_marker.setVisible(False)
            else:
                self._near = g
                self._near_marker.setPos(self._panel.pos_for(g["lon"], g["lat"]))
                self._near_marker.setVisible(True)
                self._near_tag.setText(g.get("lid") or "")
        except RuntimeError:
            self._near_marker = self._near_tag = None
            return
        self._refresh_readout()

    def _hover_boxes_update(self, scene_pos):
        # The view's move channel: fires for every move on the map, with a
        # box under the cursor or not (see the class docstring).
        self._track_gauge(scene_pos)
        super()._hover_boxes_update(scene_pos)

    def on_hover(self, item):
        self._hover_box = item if isinstance(item, SectorBoxItem) else None
        self._refresh_readout()

    # -- _HoverCatcher callbacks ----------------------------------------
    def _on_catcher_move(self, sp):
        self._track_gauge(sp)

    def _on_catcher_leave(self):
        self._track_gauge(None)

    def _on_catcher_click(self, sp):
        if sp is not None:
            self._track_gauge(sp)
        if self._near:
            self.picked_kind = "gauge"
            self.on_pick(self._near.get("lid"),
                         self._near.get("name") or self._near.get("lid"))

    def on_pick(self, key, label):
        if key in self._region_key.values():
            self.picked_kind = "region"
        elif self.picked_kind != "gauge":
            self.picked_kind = "gauge"
        super().on_pick(key, label)


class GaugeMapDialog(HydroMapDialog):
    """Pick an NWPS river gauge on a map, modally: every gauge a dot colored by
    its observed flood category, the nearest to the cursor lit, a click picks
    it and closes. picked_key = the gauge's NWS id (lid), which the GUI's
    River-gauge box takes verbatim (hydro_maps.py gauge --loc <lid>).

    The fallback for the Single River Gauge row's 🗺 Map when the Hydrology
    tab's own river map is not up (no window yet); the tab's panel is the
    same map in gauge mode."""

    def __init__(self, parent=None):
        super().__init__(parent, "Select river gauge on map",
                         product="floodstatus", boxes=False)
        self.generate_chk.setText("Plot immediately on pick")
        self.load()


class HydroMapPanel(_EmbeddedMixin, HydroMapDialog):
    """HydroMapDialog as the Hydrology tab's always-on map.

    What the panel adds is the GUI wiring, the way SatSectorMapPanel does for
    the Satellite page: the rail's Product and Region combos drive it
    (set_product / set_region), picks fire a callback instead of closing --
    {"kind": "region"|"gauge", "key", "label"} -- and the gauge load waits
    for first show, so a launch that never opens the tab never reads 12k
    gauges, let alone fetches them."""

    def __init__(self, parent=None, on_picked=None, product="floodstatus"):
        super().__init__(parent, product=product, boxes=True)
        self._embed_init(on_picked)
        # The rail's Region combo is the one that counts; hide the panel's.
        for i in range(self.top_row.count()):
            w = self.top_row.itemAt(i).widget()
            if w is not None and w is not self.count_lbl:
                w.setVisible(False)
        self._gate("gauges", lambda: self.load(fresh=True))

    def accept(self):
        """A pick aims the rail (the callback) and, for a region, frames it.
        Never a render order: Generate is on the bar under the map.

        A region pick goes through enter_zoom, whose _frame_changed is what
        tells the owner -- the same road ← CONUS takes, so
        the rail's Region combo says what the map shows whichever way the
        map got there. Only a click on the region already framed has to
        speak for itself."""
        info = {"kind": self.picked_kind, "key": self.picked_key,
                "label": self.picked_label}
        self.picked_key = self.picked_label = self.picked_kind = None
        if not info["key"]:
            return
        if info["kind"] == "region":
            before = self._frame_seq
            self.enter_zoom(info["key"], info["label"])
            if self._frame_seq != before:
                return                     # _frame_changed told the owner
        self._tell_owner(info)

    _frame_seq = 0

    def _tell_owner(self, info):
        cb = getattr(self, "_on_picked_cb", None)
        if cb is None:
            return
        # The callback drives the rail's combos, which sync straight back
        # into this panel (set_region). While a pick is in flight that walk
        # is skipped: the frame it would set is the one already on screen.
        self._picking = True
        try:
            cb(info)
        finally:
            self._picking = False

    def _frame_changed(self):
        self._frame_seq += 1
        name = self.frame_name()
        self._tell_owner({"kind": "region",
                          "key": self._region_key.get(name, "conus"),
                          "label": name})

    def _show_selected(self):
        """Shown again after a while away: pick up a newer cache (a Generate
        run or the rota may have written one) and refetch past the hour."""
        self.load(fresh=True)


# ---------------------------------------------------------------------------
# Standalone demo
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    app = QApplication(sys.argv)
    mode = (sys.argv[1] if len(sys.argv) > 1 else "sat").lower()
    _CONUS_SECTORS = {"CONUS": None, "Pacific Northwest": "nw",
                      "Southwest": "sw", "Great Basin": "gb",
                      "Northern Plains": "nplains",
                      "Central Plains": "cplains",
                      "Southern Plains": "splains", "Midwest": "mw",
                      "Great Lakes": "gl", "Northeast": "ne",
                      "East Central": "ec", "Southeast": "se"}
    _STATES = ["Alabama (AL)", "California (CA)", "Florida (FL)",
               "Georgia (GA)", "Louisiana (LA)", "Minnesota (MN)",
               "Mississippi (MS)", "Montana (MT)", "North Carolina (NC)",
               "Oklahoma (OK)", "South Carolina (SC)", "Tennessee (TN)",
               "Texas (TX)", "Virginia (VA)", "West Virginia (WV)"]
    if mode.startswith("rad"):
        dlg = RadarMapDialog()
    elif mode.startswith("skew"):
        dlg = StationMapDialog(mode="forecast" if "fc" in mode else "observed",
                               cycle=12)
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
        print("canceled")
