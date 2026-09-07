"""FrostByte tropical storm products -- Eastern & Central North Pacific (NHC / CPHC).

Twin of tropical_atl.py, which is itself the NHC port of tropical_wpac.py. The
engine, CLI contract and output dir are identical; this file carries the basin
identity. What actually differs (everything else is shared):

  * Domain -- NHC's Pacific outlook runs "east of 180 longitude", so the default
    basin window spans the dateline to the Americas. The reach is WEST here (EPac
    systems are born off Central America and track away), the mirror of the
    Atlantic's eastward reach toward African-wave genesis.
  * Cone radii -- NHC publishes a SEPARATE per-basin table and the EPac one is much
    tighter (138 nm at 120 h vs the Atlantic's 200). See TRACK_ERROR_NM.
  * Satellite -- the cyclone products background on single-bird GOES-West (137W)
    Ch14 IR (fetch_goes_west_ir); GeoColor is the fallback. The two-bird
    GOES-West/East IR composite (fetch_composite_ir) is retained for reference and
    still used by the outlook/shear maps, but not by these storm plots.
  * Geography -- EPAC_LOCATIONS / GEO_LABELS are Pacific-facing.
  * CPHC -- CP-basin storms are handled here too (tropycal folds them into
    'east_pacific'); their advisories are issued by CPHC Honolulu, not NHC Miami.

The pressure-wind relation is NOT a difference: NHC applies Dvorak's Atlantic
table in this basin as well, so _DVORAK_ATL_* is intentionally identical to the
Atlantic twin's.

CLI:  tropical_epac.py spaghetti_epac <EP##YYYY|CP##YYYY> [sat]
      tropical_epac.py marine_key_messages_epac <EP##YYYY|CP##YYYY>
"""

import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
import fb_banner        # broadcast banner (shared house header)
# --- end FrostByte paths ---
import logging
import re
import textwrap
import aiohttp
import asyncio
import gzip
from io import BytesIO, StringIO
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')  # Headless backend
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
import matplotlib.colors as mcolors

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
# Shared Marine Key Messages helpers (framing + track drawers), used by the ATL/EPAC/WPAC
# twins. Guarded so a missing file never breaks module load (only the marine product).
try:
    from marine_common import (frame_marine_window, draw_observed_track, draw_forecast_track,
                               category_legend_entries, style_category_header,
                               graticule_lon_locator, light_up_land_under)
except Exception:
    frame_marine_window = draw_observed_track = draw_forecast_track = None
    graticule_lon_locator = light_up_land_under = None
    category_legend_entries = style_category_header = None
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from scipy.spatial import ConvexHull
from scipy.spatial import QhullError
from datetime import datetime, timedelta, timezone
import requests
from matplotlib.patches import Patch, Rectangle, FancyBboxPatch
from matplotlib.lines import Line2D
from matplotlib.collections import LineCollection
from scipy.optimize import brentq
import re
from PIL import Image as PILImage
import math
import xarray as xr
import netCDF4 as nc
from typing import Optional
import warnings
import tempfile 
import ssl
import zipfile
import xml.etree.ElementTree as ET

# --- SSL Patch for DoD Servers & Tropycal ---
def create_unverified_context():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx
ssl._create_default_https_context = create_unverified_context

# Suppress warnings
warnings.filterwarnings('ignore', category=pd.errors.DtypeWarning)
warnings.filterwarnings("ignore", category=FutureWarning, module="xarray")
logging.getLogger('matplotlib.font_manager').setLevel(logging.ERROR)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

# Output directory & Theme Constants
OUTPUT_DIR = fb_paths.output_dir()
BG_COLOR = '#333333'
GLASS_ACCENT = '#00BFFF'
GLASS_FILL = '#222A35'
AX_COLOR = '#2B2B2B'
TEXT_COLOR = 'white'

# --- Export density ---------------------------------------------------------------
# Map geometry is DEFINED at MAP_DPI (the fixed JTWC-style px canvas) and every
# element on it is sized in points or figure fractions, so rasterizing at a denser
# dpi reproduces the identical picture -- same shape, same relative text weight and
# line width -- on a finer pixel grid. Raise this one number for sharper exports;
# pixel count (and PNG size) grows with its square.
MAP_EXPORT_DPI = 220

# --- Base-map palette (used when there's no satellite/SST layer over the map) ---
# Deep desaturated navy sea + cool slate land reads as a real dark cartographic
# map and pops off the grey figure border, instead of the near-flat grey-on-grey
# fallback. Cyan coasts (GLASS_ACCENT) glow against the navy.
LAND_COLOR = '#39434F'   # cool slate — clearly lighter than the sea, not muddy
OCEAN_COLOR = '#0E2130'  # deep navy-slate sea
LAND_EDGE = '#4A5765'    # soft steel rim on land (mostly under the cyan coastline)
COAST_HALO = '#0A141D'   # near-black under-stroke that crisps up the cyan coast

# Run-wide satellite toggle. Set once from argv in __main__; when False the map
# skips the CIRA/GOES fetch entirely and draws the styled base map instead.
USE_SATELLITE = True


# ============================================================================
# FrostByte interactive capture. Used ONLY when render_interactive drives a run
# (the GUI's "Interactive" toggle). For every normal CLI / subprocess run
# _FB_CAPTURE["on"] is False, so none of this executes and behavior is unchanged
# -- interactive_viewer / PyQt6 are imported lazily and never touched otherwise.
# ============================================================================
_FB_CAPTURE = {"on": False, "figs": []}


def _fb_pos(lat, lon):
    """Compact '18.4N 129.7E' label from lat/lon (any longitude frame)."""
    try:
        la = float(lat)
        lo = ((float(lon) + 180.0) % 360.0) - 180.0
        return f"{abs(la):.1f}{'N' if la >= 0 else 'S'} {abs(lo):.1f}{'E' if lo >= 0 else 'W'}"
    except Exception:
        return ""


def _fb_aslist(v):
    """Coerce a value (list, tuple, numpy array, or None) to a plain list WITHOUT
    ever triggering numpy's ambiguous-truth-value error. `array or []` raises for
    multi-element arrays -- which silently killed the forecast-point hover -- so we
    never use `or` on a possibly-array value."""
    if v is None:
        return []
    try:
        return list(v)
    except Exception:
        return []


def _fb_build_track_points(official_forecast, lat, lon, initial_vmax, mslp,
                           storm_name, storm_id):
    """Hover targets for the map: the current fix + each official forecast point,
    in GEOGRAPHIC lon/lat (projected into the axes frame by _fb_capture_fig)."""
    pts = []
    try:
        if lat is not None and lon is not None and not (np.isnan(float(lat)) or np.isnan(float(lon))):
            lines = ["Current fix"]
            try:
                if initial_vmax:
                    lines.append(f"{int(round(float(initial_vmax)))} kt")
            except Exception:
                pass
            try:
                if mslp not in (None, 'N/A') and float(mslp) == float(mslp):
                    lines.append(f"{int(round(float(mslp)))} mb")
            except Exception:
                pass
            lines.append(_fb_pos(lat, lon))
            pts.append({"lon": float(lon), "lat": float(lat),
                        "title": f"{storm_id} {storm_name}".strip(),
                        "lines": lines, "color": "#FF4D4D"})
    except Exception:
        pass
    try:
        of = official_forecast if isinstance(official_forecast, dict) else {}
        flon = _fb_aslist(of.get('lon'))
        flat = _fb_aslist(of.get('lat'))
        ffhr = _fb_aslist(of.get('fhr'))
        fvmx = _fb_aslist(of.get('vmax'))
        fmsl = _fb_aslist(of.get('mslp'))
        for i in range(min(len(flon), len(flat))):
            la, lo = float(flat[i]), float(flon[i])
            lines = []
            if i < len(ffhr):
                try:
                    lines.append(f"Tau {int(round(float(ffhr[i])))}h")
                except Exception:
                    pass
            if i < len(fvmx):
                try:
                    v = float(fvmx[i])
                    if v == v:
                        lines.append(f"{int(round(v))} kt")
                except Exception:
                    pass
            if i < len(fmsl):
                try:
                    p = float(fmsl[i])
                    if p == p:
                        lines.append(f"{int(round(p))} mb")
                except Exception:
                    pass
            lines.append(_fb_pos(la, lo))
            pts.append({"lon": lo, "lat": la, "title": f"{storm_id} forecast",
                        "lines": lines, "color": GLASS_ACCENT})
    except Exception:
        pass
    return pts


def _fb_dest(lat, lon, bearing_deg, dist_nm):
    """Great-circle destination point from (lat,lon) along a bearing for a given
    distance in nautical miles -- used to place hover targets on the wind-radii
    rings' quadrant tips."""
    R = 3440.065   # Earth radius in nautical miles
    br = math.radians(float(bearing_deg))
    la1 = math.radians(float(lat))
    lo1 = math.radians(float(lon))
    dr = float(dist_nm) / R
    la2 = math.asin(math.sin(la1) * math.cos(dr) +
                    math.cos(la1) * math.sin(dr) * math.cos(br))
    lo2 = lo1 + math.atan2(math.sin(br) * math.sin(dr) * math.cos(la1),
                           math.cos(dr) - math.sin(la1) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)


def _fb_build_radii_points(lat, lon, radii_34, radii_64):
    """Hover targets sampled ALONG the current fix's wind-radii rings (every ~15°
    across each quadrant's arc, not just the tips), so hovering anywhere on a ring
    reports its wind threshold, quadrant, and radius (nm) from center."""
    pts = []
    try:
        if lat is None or lon is None or np.isnan(float(lat)) or np.isnan(float(lon)):
            return pts
    except Exception:
        return pts
    # quadrant -> (label, bearing range)
    quads = [("NE", 0, 90), ("SE", 90, 180), ("SW", 180, 270), ("NW", 270, 360)]
    rings = [("34-kt", radii_34, "#FFD400"), ("64-kt", radii_64, "#FF3B3B")]
    for label, radii, color in rings:
        try:
            q = radii.get(0) if isinstance(radii, dict) else None
        except Exception:
            q = None
        if q is None or len(q) < 4:       # avoid `not array` (ambiguous truth)
            continue
        for i, (qn, b0, b1) in enumerate(quads):
            try:
                r = float(q[i])
            except Exception:
                continue
            if r <= 0 or r != r:
                continue
            brg = b0
            while brg <= b1 + 0.001:
                try:
                    la, lo = _fb_dest(lat, lon, brg, r)
                    pts.append({"lon": lo, "lat": la,
                                "title": f"{label} wind radius",
                                "lines": [f"{qn} quadrant", f"{int(round(r))} nm from center"],
                                "color": color})
                except Exception:
                    pass
                brg += 15.0
    return pts


def _fb_build_obs_points(obs_lats, obs_lons):
    """Hover targets on the observed-track fixes (position readout)."""
    pts = []
    try:
        la = list(obs_lats)
        lo = list(obs_lons)
    except Exception:
        return pts
    for i in range(min(len(la), len(lo))):
        try:
            a, o = float(la[i]), float(lo[i])
            if a != a or o != o:
                continue
            pts.append({"lon": o, "lat": a, "title": "Observed fix",
                        "lines": [_fb_pos(a, o)], "color": "#FFFFFF"})
        except Exception:
            continue
    return pts


def _fb_build_line_points(ax, max_points=4000):
    """Hover targets read from an axes' own labeled Line2D artists -- used for the
    intensity chart so each model curve becomes hoverable (model name + forecast
    hour + wind). Reads the finished figure's artists, so it needs no knowledge of
    how the chart was built. Points are already in axes DATA coordinates."""
    bodies = []
    try:
        lines = ax.get_lines()
    except Exception:
        return bodies
    for ln in lines:
        try:
            label = ln.get_label() or ""
            if not label or label.startswith("_"):   # skip auto/hidden labels
                continue
            xd = list(ln.get_xdata())
            yd = list(ln.get_ydata())
            try:
                color = ln.get_color()
                if not isinstance(color, str):
                    color = mcolors.to_hex(color)
            except Exception:
                color = GLASS_ACCENT
            for x, y in zip(xd, yd):
                xf, yf = float(x), float(y)
                if xf != xf or yf != yf:
                    continue
                bodies.append({"x": xf, "y": yf, "title": label,
                               "lines": [f"F{int(round(xf)):03d}", f"{int(round(yf))} kt"],
                               "color": color})
                if len(bodies) >= max_points:
                    return bodies
        except Exception:
            continue
    return bodies


def _fb_capture_fig(fig, title, ax=None, hover_points=None, data_bodies=None):
    """Stash a live figure (as an interactive_viewer Page) instead of closing it.
    `hover_points` are GEOGRAPHIC lon/lat and get projected into `ax`'s data frame
    (the map uses PlateCarree with a non-zero central_longitude); `data_bodies` are
    already in axes data coordinates (e.g. the intensity chart's hour/wind)."""
    try:
        from interactive_viewer import Page
    except Exception:
        return
    panels = []
    if ax is not None and (hover_points or data_bodies):
        bodies = []
        for b in (data_bodies or []):
            try:
                bodies.append({"x": float(b["x"]), "y": float(b["y"]),
                               "title": b.get("title", ""),
                               "lines": b.get("lines", []),
                               "color": b.get("color", GLASS_ACCENT)})
            except Exception:
                continue
        if hover_points:
            proj = getattr(ax, "projection", None)
            for hp in hover_points:
                try:
                    lo, la = float(hp["lon"]), float(hp["lat"])
                    if proj is not None:
                        x, y = proj.transform_point(lo, la, ccrs.PlateCarree())
                    else:
                        x, y = lo, la
                    if x != x or y != y:      # NaN guard (point off the projection)
                        continue
                    bodies.append({"x": x, "y": y, "title": hp.get("title", ""),
                                   "lines": hp.get("lines", []),
                                   "color": hp.get("color", GLASS_ACCENT)})
                except Exception:
                    continue
        if bodies:
            panels.append({"ax": ax, "bodies": bodies})
    _FB_CAPTURE["figs"].append(Page(fig, title=title, panels=panels))


def render_interactive(argv):
    """FrostByte interactive hook. Runs the SAME pipeline as the CLI but captures
    the live figures (PNGs are still written) and returns them as
    interactive_viewer Pages for the GUI's one-window viewer.
    argv mirrors the CLI positional args: [subcommand, storm_id, sat]."""
    command = argv[0] if argv else ""
    storm_id = argv[1] if len(argv) > 1 else None
    global USE_SATELLITE
    if len(argv) > 2:
        USE_SATELLITE = str(argv[2]).strip().lower() in ('true', '1', 'yes', 'on')
    _FB_CAPTURE["on"] = True
    _FB_CAPTURE["figs"] = []
    try:
        if command == "spaghetti_epac":
            asyncio.run(spaghetti_EPAC(storm_id))
        elif command == "marine_key_messages_epac":
            asyncio.run(marine_key_messages_EPAC(storm_id))
    finally:
        _FB_CAPTURE["on"] = False
    return list(_FB_CAPTURE["figs"])
# Natural Earth resolution for coastlines/borders/land. '10m' is the crispest
# (best island & coast detail); drop to '50m' if first-time downloads or render
# time become an issue.
COAST_RES = '10m'


def _draw_base_features(ax, ocean_alpha=1.0):
    """Styled dark base map for when there's no satellite/imagery underlay:
    navy sea, cool-slate land, filled lakes, and a soft steel land rim. The cyan
    coastline (added later, over this) provides the crisp outline on top.

    `ocean_alpha` lets the ocean product punch through to the SST fill beneath
    (zorder 0.5) exactly like the satellite fallback does (same 0.82), so a
    failed satellite fetch doesn't leave the fill fully opaque-covered while a
    successful one shows it translucently."""
    ax.add_feature(cfeature.OCEAN.with_scale(COAST_RES), facecolor=OCEAN_COLOR, alpha=ocean_alpha, zorder=1.0)
    ax.add_feature(cfeature.LAND.with_scale(COAST_RES),
                   facecolor=LAND_COLOR, edgecolor=LAND_EDGE, linewidth=0.4, zorder=1.05)
    try:
        ax.add_feature(cfeature.LAKES.with_scale(COAST_RES),
                       facecolor=OCEAN_COLOR, edgecolor=GLASS_ACCENT, linewidth=0.5, zorder=1.1)
    except Exception:
        pass

# Cone rendering. Two independent layers are drawn on the cone product:
#   1) NHC's official TRACK-uncertainty cone: preferably straight from the NHC CONE KMZ
#      polygon (white fill), else synthesized from the NHC cone-circle radii below.
#   2) A self-drawn 34-kt DANGER SWATH -- built from the same centerline, so it always wraps
#      every forecast point, and sized wider (track error PLUS the storm's wind field). NHC has
#      no direct equivalent product (it's a JTWC-style ship-avoidance layer), but it is kept as
#      a FrostByte layer, drawn on top of the official cone rather than replacing it.
# Set DRAW_DANGER_SWATH = False to show only NHC's official cone.
DRAW_DANGER_SWATH = True

# Wind-radii source. NHC publishes real 34/50/64-kt quadrant radii in its Forecast/Advisory
# (TCM); those are used verbatim for the wedges. Beyond NHC's radii horizon (72 h) it issues
# none, so with this True the Holland synthetic solver fills those gaps to keep a wind field on
# the long-range points. Set False to draw ONLY what NHC actually issued (bare long-range points).
SYNTH_RADII_FALLBACK = True
DANGER_SWATH_COLOR = '#00E5FF'   # cyan edge for the danger-swath polygon (distinct from the cone)
# 34-kt DANGER SWATH sizing. At each forecast point the swath radius is
#     furthest 34-kt wind radius (from the same q34 drawn as the yellow wedges)
#   + SWATH_BASE_BUFFER_NM (a fixed standoff so it always clears the wedge)
#   + track-forecast error at that lead time (interpolated from TRACK_ERROR_NM).
# So the swath hugs the wind field near the storm and fans out with time like the cone.
# TRACK_ERROR_NM are NHC's official 2026 EASTERN/CENTRAL NORTH PACIFIC cone-circle radii
# (2/3-probability circles, nm, from nhc.noaa.gov/aboutcone.shtml, 2021-2025 error stats);
# 144/168 h extrapolate the last published increment (+32 nm/24 h) since NHC forecasts end
# at 120 h. NHC publishes a SEPARATE table per basin and the EPac one is materially tighter
# than the Atlantic's -- EPac tracks are steadier/more zonal, so the 120-h circle is 138 nm
# against the Atlantic's 200. Do not reuse the Atlantic numbers here: they would draw a cone
# ~45% too wide at day 5. Update annually.
SWATH_BASE_BUFFER_NM = 15.0
TRACK_ERROR_NM = {0: 0, 12: 25, 24: 37, 36: 48, 48: 56, 60: 66, 72: 78, 96: 106, 120: 138, 144: 170, 168: 202}
# The shaded 34-kt WIND DANGER AREA (a JTWC-style ship-avoidance layer) is padded well beyond
# the mean-error cone: its position-uncertainty term runs ~1.6-1.7x the cone's local radius.
# The swath's error term -- the LARGER of the official cone's local radius (this advisory's
# actual uncertainty) and the TRACK_ERROR_NM table -- is scaled by this factor.
DANGER_ERROR_SCALE = 1.65

# --- Zoomed-in reference detail: county lines + interstates -------------------------------------
# US-only layers (metpy counties + TIGER primary roads), so on the East Pacific they light up only
# for Baja / SoCal / Southwest systems where US land is in frame; a Mexican-coast cone simply has
# nothing to draw. Both are gated to storm-scale zooms (<= this many deg lon) so basin / ensemble
# maps stay clean, and kept faint (low alpha, thin) to read as reference under the forecast graphics.
COUNTY_ROAD_MAX_SPAN = 22.0        # deg lon; above this the layers are skipped entirely
COUNTY_LINE_COLOR = '#00BFFF'      # same accent as the state lines, but fainter (see alpha below)
ROAD_COLOR = '#E8A33D'             # muted amber for interstates -- visible on land, not garish
_US_ROAD_GEOMS = None              # lazy cache: None = untried, [] = tried & unavailable
def _get_us_road_geoms():
    """TIGER 2023 US primary roads (Interstates + US/state highways) as a cached geometry list,
    loaded once on first zoomed-in draw. Most products never zoom in far enough to need it, so it
    is NOT read at import. Returns [] (and warns once) if the shapefile is missing."""
    global _US_ROAD_GEOMS
    if _US_ROAD_GEOMS is None:
        try:
            _shp = os.path.join(fb_paths.BASE_DIR, 'shapefiles', 'tl_2023_us_primaryroads.shp')
            _US_ROAD_GEOMS = list(shpreader.Reader(_shp).geometries())
            print(f"[DEBUG] Loaded {len(_US_ROAD_GEOMS)} US primary-road geometries "
                  f"(interstates) for zoomed maps.")
        except Exception as _re:
            print(f"[DEBUG] US primary-roads shapefile unavailable ({type(_re).__name__}: {_re}); "
                  f"interstates off.")
            _US_ROAD_GEOMS = []
    return _US_ROAD_GEOMS

def draw_zoom_detail(ax):
    """County lines + interstates for storm-zoomed maps. No-op when the view is wider than
    COUNTY_ROAD_MAX_SPAN. Layered as base reference (just above states, under the gridlines and
    cone fills) so the forecast graphics always sit on top. Both are wrapped: metpy's county
    shapefile downloads on first use, and either layer is optional."""
    try:
        _x0, _x1, _y0, _y1 = ax.get_extent(crs=ccrs.PlateCarree())
    except Exception:
        return
    if abs(_x1 - _x0) > COUNTY_ROAD_MAX_SPAN:
        return
    # Counties -- the faintest layer: thin dotted, low alpha, just above the state lines.
    try:
        from metpy.plots import USCOUNTIES
        ax.add_feature(USCOUNTIES.with_scale('20m'), facecolor='none', edgecolor=COUNTY_LINE_COLOR,
                       linestyle=':', linewidth=0.3, zorder=1.97, alpha=0.28)
    except Exception as _ce:
        print(f"[DEBUG] county lines unavailable ({type(_ce).__name__}); skipping.")
    # Interstates -- bbox-filtered to the view for speed, then a thin black halo under a muted
    # amber line so they stay legible over land without competing with the cone.
    _roads = _get_us_road_geoms()
    if _roads:
        _vis = [g for g in _roads if g.bounds[2] >= _x0 and g.bounds[0] <= _x1
                and g.bounds[3] >= _y0 and g.bounds[1] <= _y1]
        if _vis:
            ax.add_geometries(_vis, ccrs.PlateCarree(), edgecolor='black', facecolor='none',
                              linewidth=1.1, zorder=2.04, alpha=0.35)
            ax.add_geometries(_vis, ccrs.PlateCarree(), edgecolor=ROAD_COLOR, facecolor='none',
                              linewidth=0.6, zorder=2.05, alpha=0.6)

# On the cone product, after the 34-kt danger swath is drawn the map is refit tightly around it:
# this is the MINIMUM breathing buffer (degrees) added on the snug side; the other axis is then
# expanded as needed to keep the rendered image a perfect square.
CONE_SWATH_BUFFER_DEG = 1.5
# CYCLE-RECONCILE. The forecast track (a-deck OFCL) and the labels/cone (public advisory +
# cone KMZ) come from independent NHC feeds that update minutes apart: at cycle roll-over the
# OFCL can land in aid_public many minutes AFTER the advisory + cone are already posted, so a
# run in that window plots a track one 6-h cycle behind the "Advisory #N" header -- and the stale
# track then fails the cone-coverage gate, forcing the lumpy self-drawn envelope. When we detect
# that lag (a-deck OFCL cycle older than the advisory's driving synoptic cycle) the missing OFCL
# rows are synthesized straight from the TCM (issued in the same package as the advisory -- see
# ofcl_atcf_from_tcm); only if the TCM can't supply the cycle do we fall back to re-fetching
# aid_public with these knobs. Env-overridable; set retries to 0 to disable the re-fetches.
# FB_SIM_OFCL_LAG=1 drops the current cycle's OFCL rows after fetch to test the TCM fallback.
FB_ADECK_RETRIES = int(os.environ.get('FB_ADECK_RETRIES', '3'))
FB_ADECK_RETRY_WAIT_S = float(os.environ.get('FB_ADECK_RETRY_WAIT_S', '25'))

# FrostByte emblem badge (replaces the old drawn FROSTBYTE banner). Point this at
# your SVG; the loader will also use a same-named .png if present, or fall back to
# the drawn banner if neither the icon nor an SVG rasterizer is available.
ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
FROSTBYTE_ICON = os.path.join(ICON_DIR, 'frostbyte_metoc_icon.svg')
BADGE_SIZE_TRACK = 0.082      # square badge height (figure fraction) on the track maps
BADGE_SIZE_INTENSITY = 0.090  # square badge height on the intensity chart
# Title band above the map: gap below the band, and band height (both figure fractions).
# The band height is locked to the track badge so the plate and emblem stay the same height,
# and the top margin is sized from these so the band never overflows the top edge.
TITLE_BAND_GAP = 0.006
TITLE_BAND_H = BADGE_SIZE_TRACK
_ICON_CACHE = {}

# Reference points for the "nearest locations" bearing/distance table on the track
# products. Ordered coast-down-the-basin, then the offshore islands that are often
# the ONLY land near an EPac storm (Socorro/Clarion/Clipperton), then the Central
# Pacific for CPHC systems. Pacific-facing only -- a Gulf/Caribbean port is never
# the nearest meaningful landfall reference for an EP storm even when it is close
# in great-circle terms across the isthmus.
EPAC_LOCATIONS = [
    # US West Coast
    {"name": "San Diego, CA", "lat": 32.72, "lon": -117.16},
    {"name": "Los Angeles, CA", "lat": 33.74, "lon": -118.27},
    # Baja California
    {"name": "Ensenada, Mexico", "lat": 31.87, "lon": -116.60},
    {"name": "Isla Guadalupe", "lat": 29.03, "lon": -118.28},
    {"name": "Isla Cedros", "lat": 28.20, "lon": -115.22},
    {"name": "Bahia Asuncion", "lat": 27.14, "lon": -114.29},
    {"name": "Cabo San Lucas", "lat": 22.89, "lon": -109.91},
    {"name": "San Jose del Cabo", "lat": 23.06, "lon": -109.70},
    {"name": "La Paz, Mexico", "lat": 24.14, "lon": -110.31},
    {"name": "Loreto, Mexico", "lat": 26.01, "lon": -111.35},
    # Mainland Mexico Pacific coast
    {"name": "Guaymas, Mexico", "lat": 27.92, "lon": -110.90},
    {"name": "Topolobampo, Mexico", "lat": 25.60, "lon": -109.05},
    {"name": "Mazatlan, Mexico", "lat": 23.22, "lon": -106.42},
    {"name": "San Blas, Mexico", "lat": 21.54, "lon": -105.29},
    {"name": "Puerto Vallarta, Mexico", "lat": 20.65, "lon": -105.22},
    {"name": "Manzanillo, Mexico", "lat": 19.05, "lon": -104.32},
    {"name": "Lazaro Cardenas, Mexico", "lat": 17.96, "lon": -102.20},
    {"name": "Zihuatanejo, Mexico", "lat": 17.64, "lon": -101.55},
    {"name": "Acapulco, Mexico", "lat": 16.86, "lon": -99.88},
    {"name": "Puerto Escondido, Mexico", "lat": 15.86, "lon": -97.07},
    {"name": "Huatulco, Mexico", "lat": 15.77, "lon": -96.13},
    {"name": "Salina Cruz, Mexico", "lat": 16.17, "lon": -95.20},
    {"name": "Puerto Madero, Mexico", "lat": 14.72, "lon": -92.41},
    # Central America Pacific coast
    {"name": "Puerto San Jose, Guatemala", "lat": 13.93, "lon": -90.82},
    {"name": "Acajutla, El Salvador", "lat": 13.59, "lon": -89.83},
    {"name": "La Union, El Salvador", "lat": 13.34, "lon": -87.84},
    {"name": "Corinto, Nicaragua", "lat": 12.48, "lon": -87.17},
    {"name": "San Juan del Sur, Nicaragua", "lat": 11.25, "lon": -85.87},
    {"name": "Puntarenas, Costa Rica", "lat": 9.98, "lon": -84.83},
    {"name": "Golfito, Costa Rica", "lat": 8.64, "lon": -83.16},
    {"name": "Panama City, Panama", "lat": 8.98, "lon": -79.52},
    {"name": "Buenaventura, Colombia", "lat": 3.88, "lon": -77.03},
    # Offshore EPac islands -- usually the only land within hundreds of nm
    {"name": "Isla Socorro", "lat": 18.79, "lon": -110.98},
    {"name": "Isla San Benedicto", "lat": 19.30, "lon": -110.82},
    {"name": "Isla Clarion", "lat": 18.35, "lon": -114.73},
    {"name": "Clipperton Island", "lat": 10.30, "lon": -109.22},
    # Central Pacific (CPHC systems)
    {"name": "Hilo, HI", "lat": 19.72, "lon": -155.09},
    {"name": "Honolulu, HI", "lat": 21.31, "lon": -157.86},
    {"name": "Kahului, HI", "lat": 20.89, "lon": -156.47},
    {"name": "Lihue, HI", "lat": 21.98, "lon": -159.36},
    {"name": "French Frigate Shoals", "lat": 23.87, "lon": -166.28},
    {"name": "Midway Atoll", "lat": 28.20, "lon": -177.38},
    {"name": "Johnston Atoll", "lat": 16.73, "lon": -169.53},
    {"name": "Palmyra Atoll", "lat": 5.88, "lon": -162.08},
    {"name": "Kiritimati", "lat": 1.87, "lon": -157.40},
]

# --- Geographic reference labels for the map products --------------------------------------
# Countries, cities and small islands drawn as a THIN base-map text layer (same idea as the
# sat.py city overlay, but lighter weight so it reads as reference, not data). Categories:
#   'country' -> spaced capitals, no marker      'region' -> italic gray, no marker
#   'city'    -> small gold dot + name           'island' -> tiny cyan dot + italic name
# The draw function filters by the axes' FINAL extent and greedily declutters, countries
# first, so dense chains (the Hawaiian islands, the Revillagigedos) thin themselves out
# automatically.
SHOW_GEO_LABELS = True
GEO_LABELS = [
    ('country', 'United States', 33.80, -112.50), ('country', 'Mexico',      23.50, -102.00),
    ('country', 'Guatemala',     15.60, -90.40),  ('country', 'El Salvador', 13.70, -88.90),
    ('country', 'Honduras',      14.80, -86.80),  ('country', 'Nicaragua',   12.80, -85.20),
    ('country', 'Costa Rica',     9.90, -84.10),  ('country', 'Panama',       8.60, -80.30),
    ('country', 'Colombia',       4.60, -76.20),
    ('region',  'California',    35.00, -119.60), ('region',  'Baja California', 29.60, -115.20),
    ('region',  'Baja Sur',      25.20, -111.90), ('region',  'Sea of Cortez',   27.60, -111.30),
    ('region',  'Sonora',        29.30, -110.50), ('region',  'Sinaloa',        25.00, -107.40),
    ('region',  'Jalisco',       20.60, -103.60), ('region',  'Guerrero',       17.70, -100.20),
    ('region',  'Oaxaca',        16.80, -96.70),  ('region',  'Gulf of Tehuantepec', 14.60, -94.60),
    ('region',  'Gulf of Papagayo', 10.90, -86.60), ('region', 'Hawaii',        20.40, -157.20),
    ('city', 'Los Angeles',  33.74, -118.27), ('city', 'San Diego',    32.72, -117.16),
    ('city', 'Ensenada',     31.87, -116.60), ('city', 'Guaymas',      27.92, -110.90),
    ('city', 'La Paz',       24.14, -110.31), ('city', 'Cabo San Lucas', 22.89, -109.91),
    ('city', 'Mazatlan',     23.22, -106.42), ('city', 'Puerto Vallarta', 20.65, -105.22),
    ('city', 'Manzanillo',   19.05, -104.32), ('city', 'Lazaro Cardenas', 17.96, -102.20),
    ('city', 'Zihuatanejo',  17.64, -101.55), ('city', 'Acapulco',     16.86, -99.88),
    ('city', 'Puerto Escondido', 15.86, -97.07), ('city', 'Salina Cruz', 16.17, -95.20),
    ('city', 'Puerto San Jose', 13.93, -90.82), ('city', 'Acajutla',    13.59, -89.83),
    ('city', 'Corinto',      12.48, -87.17), ('city', 'Puntarenas',   9.98, -84.83),
    ('city', 'Panama City',   8.98, -79.52), ('city', 'Honolulu',     21.31, -157.86),
    ('city', 'Hilo',         19.72, -155.09),
    ('island', 'Isla Guadalupe', 29.03, -118.28), ('island', 'Isla Cedros',  28.20, -115.22),
    ('island', 'Isla Socorro',   18.79, -110.98), ('island', 'San Benedicto', 19.30, -110.82),
    ('island', 'Isla Clarion',   18.35, -114.73), ('island', 'Clipperton',   10.30, -109.22),
    ('island', 'Isla Marias',    21.53, -106.55), ('island', 'Cocos I.',      5.53, -87.06),
    ('island', 'Malpelo',         4.00, -81.61),  ('island', 'Kauai',        22.08, -159.50),
    ('island', 'Oahu',           21.47, -157.98), ('island', 'Maui',         20.80, -156.33),
    ('island', "Hawai'i",        19.60, -155.50), ('island', 'Johnston Atoll', 16.73, -169.53),
    ('island', 'French Frigate', 23.87, -166.28), ('island', 'Midway',       28.20, -177.38),
    ('island', 'Palmyra Atoll',   5.88, -162.08), ('island', 'Kiritimati',    1.87, -157.40),
]

# Secondary (mid-size) cities for the East Pacific basin, revealed PROGRESSIVELY as the map zooms
# in. Each carries a coarse population TIER (thousands) used as a draw priority and a zoom gate:
# _city_pop_floor() raises the minimum tier as the view widens, so a basin-wide map stays clean
# (majors only) while a storm-zoomed cone fills in the local geography (western Mexico + Central
# America, plus the US Southwest / Hawaii for Baja / SoCal / CPac systems). NOT census figures.
MINOR_CITIES = [
    # -- Mexican Pacific mainland + near-coast inland --
    ('Tijuana', 32.51, -117.04, 1900),  ('Mexicali', 32.63, -115.45, 1000),
    ('Culiacan', 24.81, -107.39, 900),  ('Los Mochis', 25.79, -108.99, 260),
    ('Hermosillo', 29.07, -110.96, 880), ('Cd. Obregon', 27.49, -109.93, 430),
    ('Tepic', 21.51, -104.89, 430),     ('Guadalajara', 20.68, -103.35, 5000),
    ('Colima', 19.24, -103.72, 340),    ('Morelia', 19.70, -101.19, 850),
    ('Chilpancingo', 17.55, -99.50, 280), ('Oaxaca', 17.06, -96.72, 300),
    ('Tapachula', 14.90, -92.26, 350),  ('Tuxtla Gtz.', 16.75, -93.12, 600),
    ('Mexico City', 19.43, -99.13, 21000), ('Uruapan', 19.41, -102.06, 340),
    # -- US Southwest (Baja / SoCal recurves + remnant-moisture threats) --
    ('Phoenix', 33.45, -112.07, 4900),  ('Tucson', 32.22, -110.97, 1000),
    ('Yuma', 32.69, -114.63, 200),      ('Las Vegas', 36.17, -115.14, 2300),
    ('Palm Springs', 33.83, -116.55, 470), ('Santa Barbara', 34.42, -119.70, 450),
    ('Bakersfield', 35.37, -119.02, 900), ('Riverside', 33.95, -117.40, 1600),
    ('Oxnard', 34.20, -119.18, 210),
    # -- Hawaii (CPac reaches to the dateline) --
    ('Kahului', 20.89, -156.47, 170),   ('Kona', 19.64, -155.99, 40),
    ('Lihue', 21.98, -159.37, 70),
    # -- Central America Pacific --
    ('Guatemala City', 14.63, -90.51, 3000), ('San Salvador', 13.69, -89.19, 1800),
    ('Managua', 12.11, -86.24, 1900),   ('San Jose CR', 9.93, -84.08, 1500),
    ('Liberia', 10.63, -85.44, 60),     ('David', 8.43, -82.43, 145),
]

def _city_pop_floor(span_x):
    """Minimum secondary-city TIER (thousands) to show at this view width (deg lon). Wider view
    -> higher floor -> fewer, bigger cities; a tight storm zoom shows the local towns too. Mirrors
    the zoom ladder used by sat.py's populated-place overlay, tuned a touch conservative here so
    the cone stays readable under its callouts."""
    if span_x >= 45:  return 10_000_000   # basin / continental view: majors only, no minors
    if span_x >= 28:  return 900
    if span_x >= 18:  return 450
    if span_x >= 11:  return 250
    if span_x >= 6:   return 90
    return 0                              # tight zoom: every secondary city in view

def draw_geo_labels(ax, zorder=6.2, fence=True):
    """Thin base-map reference layer: country/region names and city/island points, filtered
    to the axes' CURRENT (final) extent and greedily decluttered in axes-fraction space so
    labels never pile up regardless of zoom. Layering: above every GRAPHIC (cone fills
    4.x, tracks 5.x, markers 6.0-6.1) but just UNDER the data text layers (value stamps
    6.3+, callouts 7.0), so forecast info always wins the top of the stack. Additionally,
    COLLISION FENCES are measured from every text artist already on the axes (callouts,
    value stamps, timestamps) and any place name that would land inside one is skipped --
    names dodge the data rather than hiding beneath it."""
    if not SHOW_GEO_LABELS:
        return
    try:
        x0, x1, y0, y1 = ax.get_extent(crs=ccrs.PlateCarree())
    except Exception:
        return
    spanx, spany = (x1 - x0) or 1.0, (y1 - y0) or 1.0
    thin = [pe.withStroke(linewidth=1.6, foreground='black'), pe.Normal()]
    placed = []
    # --- collision fences from the data text already on the map ---------------------------
    # fence=False lets a very busy chart (e.g. the meso storm-core view, where isobar
    # labels blanket the frame) place the geography anyway instead of dodging it away.
    fences = []
    if fence:
        try:
            _fig = ax.figure
            _rend = _fig.canvas.get_renderer()
            _inv = ax.transAxes.inverted()
            for _t in list(ax.texts):
                if not _t.get_visible() or not str(_t.get_text()).strip():
                    continue
                try:
                    _bb = _t.get_window_extent(renderer=_rend)
                except Exception:
                    continue
                (_bx0, _by0), (_bx1, _by1) = _inv.transform([(_bb.x0, _bb.y0), (_bb.x1, _bb.y1)])
                fences.append((min(_bx0, _bx1) - 0.006, min(_by0, _by1) - 0.008,
                               max(_bx0, _bx1) + 0.006, max(_by0, _by1) + 0.008))
        except Exception:
            fences = []

    # --- what actually DECIDES: the drawn label's own box --------------------------------
    # The separation test below compares ANCHOR POINTS. A place name is wide and short --
    # 'W. Palm Beach' runs about a tenth of the frame -- so two anchors a legal 0.048 apart
    # still put one name straight through the other, and a country label (spaced caps, a
    # third of the frame wide) counts for no more than its centre dot. That is 'W. Palm
    # Beach' over 'Great Abaco', and 'Birmingham' over UNITED STATES.
    #
    # The radius stays, as a cheap pre-filter. What decides is the label as drawn: measured,
    # compared against everything already down, and against the FRAME -- an anchor a legal
    # 0.012 inside the right edge still hangs its name over the edge to be clipped, which
    # is what truncated 'Great Abaco'.
    from matplotlib.transforms import Bbox as _Bbox
    try:
        _rendg = ax.figure.canvas.get_renderer()
        _axpx = ax.get_window_extent(_rendg)
    except Exception:
        _rendg, _axpx = None, None
    _boxes = []
    if _rendg is not None and fence:
        for _t in list(ax.texts):
            if not _t.get_visible() or not str(_t.get_text()).strip():
                continue
            try:
                _boxes.append(_t.get_window_extent(renderer=_rendg))
            except Exception:
                pass

    def _keep(_t):
        """Keep a just-drawn label only if it stays inside the frame and clear of every
        label already placed; otherwise take it straight back off the axes."""
        if _rendg is None:
            return True
        try:
            _b = _t.get_window_extent(renderer=_rendg)
        except Exception:
            return True
        _b = _Bbox.from_extents(_b.x0 - 2.0, _b.y0 - 1.5, _b.x1 + 2.0, _b.y1 + 1.5)
        _bad = any(_b.overlaps(_o) for _o in _boxes)
        if not _bad and _axpx is not None:
            _bad = (_b.x0 < _axpx.x0 or _b.x1 > _axpx.x1
                    or _b.y0 < _axpx.y0 or _b.y1 > _axpx.y1)
        if _bad:
            _t.remove()
            return False
        _boxes.append(_b)
        return True

    def _fenced(fx, fy, name):
        # probe the anchor plus the estimated middle/end of the label's own extent, so a
        # name can't START clear of a stamp and still run into it.
        _cw = 0.0060  # ~one 9-pt character in axes fraction on this canvas
        for _k in (0.0, 0.5, 1.0):
            _px = fx + _k * _cw * len(name)
            if any(f0 <= _px <= f2 and f1 <= fy <= f3 for f0, f1, f2, f3 in fences):
                return True
        return False
    MIN_SEP = {'country': 0.085, 'city': 0.048, 'region': 0.065, 'island': 0.044}
    ORDER = {'country': 0, 'city': 1, 'region': 2, 'island': 3}
    pad = 0.012
    for kind, name, la, lo in sorted(GEO_LABELS, key=lambda t: ORDER[t[0]]):
        fx, fy = (lo - x0) / spanx, (la - y0) / spany
        if not (pad < fx < 1 - pad and pad < fy < 1 - pad):
            continue
        sep = MIN_SEP[kind]
        if any((fx - px) ** 2 + (fy - py) ** 2 < sep * sep for px, py in placed):
            continue
        if _fenced(fx, fy, name):
            continue          # would sit under a forecast stamp/callout -> skip this name
        if kind == 'country':
            if not _keep(ax.text(lo, la, ' '.join(name.upper()), transform=ccrs.PlateCarree(),
                    color=GLASS_ACCENT, fontsize=12, fontweight='bold', alpha=0.9,
                    ha='center', va='center', zorder=zorder, path_effects=thin, clip_on=True)):
                continue
        elif kind == 'region':
            # major landmass/region names (Luzon, Mindanao, Palawan, Hainan, Kyushu...):
            # kept THIN and italic with no marker, just recolored to the accent cyan.
            if not _keep(ax.text(lo, la, name, transform=ccrs.PlateCarree(), color=GLASS_ACCENT,
                    fontsize=8.5, style='italic', alpha=0.85, ha='center', va='center',
                    zorder=zorder, path_effects=thin, clip_on=True)):
                continue
        else:
            _city = (kind == 'city')
            # Name FIRST, then its dot: a name that loses the collision test takes its
            # marker off with it, instead of leaving a naked dot on the map.
            if not _keep(ax.text(lo + 0.006 * spanx, la + 0.004 * spany, name,
                    transform=ccrs.PlateCarree(),
                    color=GLASS_ACCENT,
                    fontsize=(9.0 if _city else 8.2),
                    fontweight='bold',
                    style=('normal' if _city else 'italic'),
                    ha='left', va='bottom', zorder=zorder,
                    path_effects=thin, clip_on=True)):
                continue
            ax.scatter([lo], [la], s=(11 if _city else 8),
                       facecolors=('#FFD966' if _city else GLASS_ACCENT),
                       edgecolors='black', linewidths=0.5,
                       transform=ccrs.PlateCarree(), zorder=zorder, clip_on=True)
        placed.append((fx, fy))

    # Secondary cities: a progressive zoom-in fill layered on the SAME declutter surface
    # (placed / fences), so they can never collide with the major cities, the country/island
    # names, or the forecast callouts. The pop floor thins them out as the view widens, and they
    # draw a touch smaller than the majors so the hierarchy still reads.
    _floor = _city_pop_floor(spanx)
    _msep = MIN_SEP['city']
    for _name, _la, _lo, _pop in sorted((c for c in MINOR_CITIES if c[3] >= _floor),
                                        key=lambda c: -c[3]):
        fx, fy = (_lo - x0) / spanx, (_la - y0) / spany
        if not (pad < fx < 1 - pad and pad < fy < 1 - pad):
            continue
        if any((fx - px) ** 2 + (fy - py) ** 2 < _msep * _msep for px, py in placed):
            continue
        if _fenced(fx, fy, _name):
            continue
        if not _keep(ax.text(_lo + 0.006 * spanx, _la + 0.004 * spany, _name,
                transform=ccrs.PlateCarree(),
                color=GLASS_ACCENT, fontsize=8.0, fontweight='bold', ha='left', va='bottom',
                zorder=zorder, path_effects=thin, clip_on=True)):
            continue
        placed.append((fx, fy))
        ax.scatter([_lo], [_la], s=8, facecolors='#FFD966', edgecolors='black', linewidths=0.5,
                   transform=ccrs.PlateCarree(), zorder=zorder, clip_on=True)

# --- PROJECTION SETUP (GOES-West / GOES-18 @ 137W) ---
# sweep_axis stays 'x': that is the GOES/ABI convention on both birds (only
# Himawari/AHI uses 'y' -- see tropical_wpac.py).
map_proj = ccrs.PlateCarree()
goes_proj = ccrs.Geostationary(central_longitude=-137.0, satellite_height=35786023.0, sweep_axis='x')
# Full-disk limb extent for placing the GeoColor image in the geostationary frame.
# cartopy's Geostationary plane is metres = scan-angle(rad) * satellite_height
# (LINEAR); height*tan(angle) over-sized the disk ~0.77% and slid the warped
# coastlines radially outward from nadir. Must be H*half, not H*tan(half).
_SAT_H = 35786023.0
_HALF_ANGLE = 0.151844          # GOES-West ABI fixed-grid x half-extent (rad); was 0.151872
SAT_X_MAX = _SAT_H * _HALF_ANGLE
SAT_EXTENT = (-SAT_X_MAX, SAT_X_MAX, -SAT_X_MAX, SAT_X_MAX)
sat_height = 35786023.0
half_angle = 0.151844          # matters at the western EPac limb (near the dateline)
x_max = sat_height * half_angle
y_max = x_max
y_min = -x_max
x_min = -x_max
pe_stroke = [pe.withStroke(linewidth=2, foreground='black')]

# Spaghetti / ensemble per-point stamps along each track. Each stamp shows the
# forecast hour plus the value(s) at that point, colored to match its line.
SPAGHETTI_LABEL_INTERVAL_H = 24            # hours between stamps (24 keeps it readable)
SPAGHETTI_LABEL_FONTSIZE = 6
SPAGHETTI_LABEL_DIV = " · "                # divider between hour / pressure / wind
# Model-track-guidance stamps: pull each off its track with a short vertical leader that grows
# with lead time (mirrors the cone callouts) instead of sitting on the converged track corridor.
# Each model is assigned a side (up/down) to keep models apart. Set False for the old inline stamps.
DET_STAMP_LEADERS = True

# Deterministic Model Track Guidance: draw the per-point hour/mslp/wind stamps + leader
# lines on the map (True = old cluttered look), or move the numbers into the legend as a
# compact per-model MSLP series like the intensity chart (False). Dots stay either way.
DET_STAMPS_ON_MAP = False
# Forecast hours sampled for the legend MSLP series (matches JTWC's 5-day window).
SPAGHETTI_LEGEND_TAUS = (24, 48, 72, 96, 120)


def label_track_intervals(ax, fhrs, lons, lats, label_fn, color_fn,
                          interval_h=24, fontsize=6, start_h=None, stroke_lw=2.2,
                          leader=False, leader_sign=1, max_h=168.0, sink=None):
    """Place colored, black-outlined value stamps at `interval_h`-hour points
    along a track (hour 0 / the clustered common origin is skipped). label_fn(k)
    builds the stamp text (or returns None to skip); color_fn(k) returns the text
    color, so each stamp matches its line — a fixed model color for deterministic
    tracks, or the MSLP color at that point for ensemble members. No box: the
    text alone (with a halo) reads cleanly and avoids the box pile-up.

    With leader=True, each stamp is pulled off the track by a thin VERTICAL leader whose
    length grows with lead time (mirrors the cone callouts), on the side given by leader_sign
    (+1 above / -1 below) so different models separate. This unstacks the stamps in the
    converged near-storm corridor instead of piling them on the track."""
    if start_h is None:
        start_h = interval_h
    stroke = [pe.withStroke(linewidth=stroke_lw, foreground='black')]
    fhrs = np.asarray(fhrs, dtype=float)
    lons = np.asarray(lons, dtype=float)
    lats = np.asarray(lats, dtype=float)
    _mh = max(float(max_h), 1.0)
    for k in range(len(fhrs)):
        f, lo, la = fhrs[k], lons[k], lats[k]
        if not (np.isfinite(f) and np.isfinite(lo) and np.isfinite(la)):
            continue
        fi = int(round(f))
        if fi >= start_h and fi % interval_h == 0:
            txt = label_fn(k)
            if not txt:
                continue
            if sink is not None:
                # defer to the collision-aware placer: record the request instead of drawing.
                _length = 14 + (min(fi, _mh) / _mh) * 50
                sink.append({'xy': (lo, la), 'text': txt, 'color': color_fn(k),
                             'fontsize': fontsize, 'sign': (1 if leader_sign >= 0 else -1),
                             'base': _length, 'leader': True})
            elif leader:
                # vertical leader, length grows with lead time; side fixed per track so the
                # model's stamps fan out along one side instead of stacking on the corridor.
                _length = 14 + (min(fi, _mh) / _mh) * 62      # points of offset (grows with tau)
                _dy = (1 if leader_sign >= 0 else -1) * _length
                ax.annotate(txt, xy=(lo, la), xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                            xytext=(0, _dy), textcoords='offset points',
                            fontsize=fontsize, color=color_fn(k), fontweight='bold',
                            ha='center', va=('bottom' if _dy > 0 else 'top'),
                            zorder=6.3, clip_on=True, path_effects=stroke,
                            arrowprops=dict(arrowstyle='-', color=color_fn(k), lw=0.8,
                                            alpha=0.65, shrinkA=0.5, shrinkB=2.0),
                            annotation_clip=True)
            else:
                ax.text(lo, la, txt, transform=ccrs.PlateCarree(), fontsize=fontsize,
                        color=color_fn(k), fontweight='bold', ha='center', va='center',
                        zorder=6.3, clip_on=True, path_effects=stroke)


def declutter_leader_labels(ax, fig, requests, pad_px=2.0, text_pe=None):
    """Place value callouts so none overlaps another label already on the axes, each tethered
    to its data point by a thin leader. For every request we try, in order: the preferred
    vertical side at growing lengths, the opposite vertical side, then diagonals both ways --
    keeping the first placement whose text box clears every box already down. Requests are
    processed in order, so earlier ones get first pick of the free space. Leaders start vertical
    and only go diagonal when a point is genuinely boxed in, which is what keeps them legible.

    request keys: xy=(lon,lat), text, color, fontsize; optional sign(+1 up/-1 down preferred),
                  base(starting leader length in pts), leader(bool), zorder."""
    if not requests:
        return
    from matplotlib.transforms import Bbox
    def _pad(bb, px=pad_px):
        return Bbox.from_extents(bb.x0 - px, bb.y0 - px, bb.x1 + px, bb.y1 + px)
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception as e:
        renderer = None
        print(f"[DEBUG] declutter: renderer unavailable ({e}); placing at preferred offsets.")
    occupied = []
    if renderer is not None:
        for t in ax.texts:
            try:
                bb = t.get_window_extent(renderer)
                # A framed label (the consensus note) fences off its FRAME, not just its
                # glyphs: Text.get_window_extent stops at the text, so a callout was free
                # to tuck under the note's rim and padding.
                _fp = t.get_bbox_patch()
                if _fp is not None:
                    try:
                        bb = Bbox.union([bb, _fp.get_window_extent(renderer)])
                    except Exception:
                        pass
                if bb.width > 1 and bb.height > 1:
                    occupied.append(_pad(bb))
            except Exception:
                pass
    tr = ccrs.PlateCarree()._as_mpl_transform(ax)

    # KEEP EVERY LABEL ON THE MAP.
    #
    # The candidate ladder below reaches 250 pt -- three and a half inches -- and a
    # placement past the frame was never rejected: the axes CLIPS the text, but
    # get_window_extent still reports the full, unclipped box. So the placer booked
    # space the reader never sees, the visible half of the label was free to sit on
    # top of the next callout, and the ones that ran off the top edge were sliced in
    # two. Bounding the search to the frame's inside is what makes the overlap test
    # mean what it says.
    try:
        _ax_bb = ax.get_window_extent(renderer) if renderer is not None else None
    except Exception:
        _ax_bb = None
    if _ax_bb is not None:
        _in = 3.0                       # hold the label off the frame's own rim
        _ax_bb = Bbox.from_extents(_ax_bb.x0 + _in, _ax_bb.y0 + _in,
                                   _ax_bb.x1 - _in, _ax_bb.y1 - _in)

    def _inside(bb):
        return _ax_bb is None or (bb.x0 >= _ax_bb.x0 and bb.x1 <= _ax_bb.x1
                                  and bb.y0 >= _ax_bb.y0 and bb.y1 <= _ax_bb.y1)

    def _overlap_area(bb):
        """Total area `bb` shares with what is already down -- the tie-break when no
        placement is completely clear, so the least-bad one wins instead of the
        first one tried."""
        _tot = 0.0
        for o in occupied:
            _w = min(bb.x1, o.x1) - max(bb.x0, o.x0)
            _h = min(bb.y1, o.y1) - max(bb.y0, o.y0)
            if _w > 0 and _h > 0:
                _tot += _w * _h
        return _tot

    def _lengths(base):
        """Leader lengths to try, nearest-the-preferred first: the requested length,
        then alternately longer and SHORTER.

        The old ladder only ever grew -- `range(b, b + 250)`. `base` reaches 150 pt so
        the long-range points fan out, and on a map barely twice that tall EVERY
        candidate for a mid-track point was a throw clean past the frame. It had
        nowhere legal to go, so it went off the top edge and the axes sliced it in
        half. Being allowed to pull IN is what gives it somewhere to land."""
        b = int(base)
        out = [b]
        for d in range(20, 252, 20):
            out.append(b + d)
            if b - d >= 12:                 # never let the label sit on its own marker
                out.append(b - d)
        return out

    def _cands(sign, base):
        c = []
        # vertical, preferred side then the other
        for L in _lengths(base):
            c.append((0, sign * L, 'center'))
            c.append((0, -sign * L, 'center'))
        # diagonals at widening horizontal offsets
        for dx in (28, -28, 52, -52, 84, -84, 120, -120):
            ha = 'left' if dx > 0 else 'right'
            for L in _lengths(base):
                c.append((dx, sign * L, ha))
                c.append((dx, -sign * L, ha))
        return c

    for r in requests:
        lon, lat = r['xy']
        sign = 1 if r.get('sign', 1) >= 0 else -1
        base = float(r.get('base', 30))
        leader = r.get('leader', True)
        zo = r.get('zorder', 6.3)
        # Text ONLY (no arrow): an annotation's window extent otherwise swallows the whole leader
        # line, inflating every box and causing false overlaps. We add the leader separately once
        # the text has found a clear spot.
        ann = ax.annotate(
            r['text'], xy=(lon, lat), xycoords=tr,
            xytext=(0, sign * base), textcoords='offset points',
            fontsize=r['fontsize'], color=r['color'], fontweight='bold',
            ha='center', va=('bottom' if sign > 0 else 'top'), multialignment='center',
            zorder=zo, clip_on=True, path_effects=text_pe, annotation_clip=True)
        final = (0, sign * base)
        if renderer is not None:
            placed = False
            best = None      # (overlap_area, (dx, dy, ha), bb) -- least-bad on-map spot
            for (dx, dy, ha) in _cands(sign, base):
                ann.set_position((dx, dy))
                ann.set_ha(ha)
                ann.set_va('bottom' if dy > 0 else 'top')
                try:
                    bb = _pad(ann.get_window_extent(renderer))
                except Exception:
                    placed = True
                    final = (dx, dy)
                    break
                if not _inside(bb):
                    continue          # off the map: it would only be clipped
                _ov = _overlap_area(bb)
                if _ov <= 0.0:
                    occupied.append(bb)
                    placed = True
                    final = (dx, dy)
                    break
                if best is None or _ov < best[0]:
                    best = (_ov, (dx, dy, ha), bb)
            if not placed:
                # Nothing was completely clear. Take the least-overlapping spot that is
                # still ON the map. The old fallback shoved the label a flat 250 pt to the
                # preferred side, which on a crowded map put it through the frame -- a
                # collision AND a truncation, which is what the top-edge callouts were.
                if best is not None:
                    _ov, (dx, dy, ha), bb = best
                    final = (dx, dy)
                    ann.set_position(final)
                    ann.set_ha(ha)
                    ann.set_va('bottom' if dy > 0 else 'top')
                    occupied.append(bb)
                else:
                    final = (0, sign * base)      # label taller than the frame: leave it home
                    ann.set_position(final)
                    ann.set_ha('center')
                    ann.set_va('bottom' if final[1] > 0 else 'top')
                    try:
                        occupied.append(_pad(ann.get_window_extent(renderer)))
                    except Exception:
                        pass
        # draw the leader from the data point to wherever the label ended up
        if leader:
            if r.get('leader_dashed_blue'):
                # Cone-callout style: dashed blue leader wrapped in a thin black outline.
                # Made deliberately BOLD (1.9-px blue in a 3.2-px black stroke) -- at map
                # scale a 1.1-px line was swamped by its own outline and read as a faint
                # gray hair, which is why the dashes weren't visible.
                _lkw = dict(arrowstyle='-', color='#33B5FF', lw=1.9, alpha=1.0,
                            linestyle=(0, (5, 3)), shrinkA=1.0, shrinkB=3.0,
                            path_effects=[pe.withStroke(linewidth=3.2, foreground='black'),
                                          pe.Normal()])
            else:
                _lkw = dict(arrowstyle='-', color=r['color'], lw=0.9,
                            alpha=0.75, shrinkA=1.0, shrinkB=3.0)
            ax.annotate('', xy=(lon, lat), xycoords=tr,
                        xytext=final, textcoords='offset points',
                        arrowprops=_lkw,
                        zorder=zo - 0.05, annotation_clip=True)



def _icon_looks_valid(arr):
    """Reject a degenerate rasterization (the 'black circle' a weak SVG renderer
    produces when it drops the clipped/filtered/gradient interior). A correct
    emblem spans navy/cyan/white/silver, so it has real color spread and a
    meaningful fraction of bright pixels; a flattened dark disc has neither."""
    if arr is None or getattr(arr, 'ndim', 0) != 3 or arr.shape[2] < 3:
        return False
    opaque = arr[..., 3] > 30 if arr.shape[2] == 4 else np.ones(arr.shape[:2], bool)
    if opaque.sum() < 0.05 * opaque.size:
        return False
    rgb = arr[..., :3].astype(np.float32)[opaque]
    spread = float(rgb.std())
    lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
    bright_frac = float((lum > 120).mean())
    return spread > 22.0 and bright_frac > 0.03


def load_badge_icon(path=FROSTBYTE_ICON, px=512):
    """Rasterize the FrostByte emblem to an RGBA array (cached). Tries, in order:
    a same-named .png next to the SVG (no runtime deps), cairosvg, then ImageMagick
    `convert`. Each result is sanity-checked, so a weak renderer's black-disc output
    is rejected and the caller falls back to the drawn banner instead. Returns the
    array or None."""
    if path in _ICON_CACHE:
        return _ICON_CACHE[path]
    arr = None

    def _try(loader, why):
        nonlocal arr
        if arr is not None:
            return
        try:
            cand = loader()
        except Exception as e:
            print(f"[DEBUG] badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand
        else:
            print(f"[DEBUG] badge: {why} produced a degenerate (likely all-dark) "
                  f"image; rejecting. Use librsvg/cairosvg for the emblem.")

    png_path = os.path.splitext(path)[0] + '.png'

    def _from_png():
        return np.asarray(PILImage.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(PILImage.open(BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp = tf.name
        subprocess.run(['convert', '-background', 'none', '-density', '300',
                        path, '-resize', f'{px}x{px}', f'png32:{tmp}'],
                       check=True, capture_output=True, timeout=30)
        out = np.asarray(PILImage.open(tmp).convert('RGBA'))
        try: os.remove(tmp)
        except Exception: pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is None:
        print(f"[DEBUG] Badge emblem unavailable/garbled for {path}; using the drawn "
              f"FROSTBYTE banner. For the emblem, install librsvg2-bin and run "
              f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_frostbyte_icon(fig, x_right, y_bottom, size_frac, icon=None):
    """Place the square FrostByte emblem with its right edge at x_right and its
    bottom at y_bottom (figure fractions), kept square in inches and sized to
    `size_frac` of the figure height. Returns the badge's left x for layout, or
    None if the icon couldn't be loaded."""
    if fb_banner.banner_enabled():
        # The banner carries the emblem in its bezel; draw nothing here, but
        # return the x the caller's layout math expects so the title plate's
        # width cap (and the legacy-fallback branch) behave unchanged.
        fig_w_in, fig_h_in = fig.get_size_inches()
        return x_right - (size_frac * fig_h_in) / fig_w_in

    if icon is None:
        icon = load_badge_icon()
    if icon is None:
        return None
    fig_w_in, fig_h_in = fig.get_size_inches()
    w_frac = (size_frac * fig_h_in) / fig_w_in        # square in inches
    x0 = x_right - w_frac
    iax = fig.add_axes([x0, y_bottom, w_frac, size_frac], zorder=13)
    iax.imshow(icon, interpolation='antialiased')
    iax.axis('off')
    iax.patch.set_alpha(0.0)
    # Tiny, unobtrusive credit just LEFT of the badge, vertically centered on it.
    # Plain gray, no box/outline, so it reads as a quiet byline on every chart.
    try:
        fig.text(x0 - 0.006, y_bottom + size_frac / 2.0, "created by: Evan J. Lane",
                 ha='right', va='center', fontsize=7, color='#9AA0A6', zorder=13)
    except Exception:
        pass
    return x0


def draw_frostbyte_banner(fig, x0, y0, w, h, fontsize=12):
    """Draw the FrostByte gradient banner with a white rounded rim. The blue
    gradient is clipped to the rim so there's no blue border around the white
    line; everything outside the rim is transparent (shows the map underneath)."""
    bx = fig.add_axes([x0, y0, w, h], zorder=12)
    bx.set_xlim(0, 1); bx.set_ylim(0, 1); bx.axis('off')
    bx.patch.set_alpha(0.0)  # transparent outside the rim
    base = np.array(mcolors.to_rgb(GLASS_ACCENT))
    grad = np.empty((128, 1, 3))
    for i in range(128):
        grad[i, 0] = np.clip(base * (0.55 + 0.75 * (1 - i / 127.0)), 0, 1)
    rim = FancyBboxPatch((0.02, 0.10), 0.96, 0.80,
                         boxstyle="round,pad=0,rounding_size=0.16", transform=bx.transAxes,
                         facecolor='none', edgecolor='white', lw=1.8, zorder=2)
    bx.add_patch(rim)
    im = bx.imshow(grad, extent=[0.02, 0.98, 0.10, 0.90], aspect='auto',
                   origin='lower', zorder=1)
    im.set_clip_path(rim)  # gradient only inside the rounded rim
    bx.text(0.5, 0.5, "FROSTBYTE", transform=bx.transAxes, ha='center', va='center',
            color='white', fontsize=fontsize, fontweight='bold', path_effects=pe_stroke, zorder=3)
    return bx


def draw_title_plate(fig, x0, y0, h, main_text, accent_text=None,
                     main_fontsize=12.0, accent_fontsize=10.0, max_w=None, pad_x=0.011):
    """FrostByte blue-theme title plate: dark glass fill with a cyan rim. Main
    text in white, with an optional cyan accent line pinned to the bottom. The
    box's bottom edge sits at y0 and its width auto-fits the text (capped at
    max_w if given) so the wrap always contains the title."""
    if fb_banner.banner_enabled():
        # House header: the two-tier banner replaces the plate. main_text's last
        # line and `accent_text` are the qualifier/valid-time rows the plate used
        # to stack, so they become the banner's sub-bar.
        _lines = [l for l in str(main_text).split('\n') if l.strip()]
        _title = _lines[0] if _lines else str(main_text)
        _sub = '  ·  '.join([l for l in _lines[1:]] + ([accent_text] if accent_text else []))
        fb_banner.draw_top_banner(fig, _title, _sub or None, split=not _sub)
        return

    renderer = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    texts = []
    if accent_text is not None:
        texts.append(fig.text(x0 + pad_x, y0 + h - 0.012, main_text, fontsize=main_fontsize, fontweight='bold',
                              color='white', va='top', ha='left', linespacing=1.4, path_effects=pe_stroke, zorder=9))
        texts.append(fig.text(x0 + pad_x, y0 + 0.011, accent_text, fontsize=accent_fontsize, fontweight='bold',
                              color=GLASS_ACCENT, va='bottom', ha='left', path_effects=pe_stroke, zorder=9))
    else:
        texts.append(fig.text(x0 + pad_x, y0 + h / 2.0, main_text, fontsize=main_fontsize, fontweight='bold',
                              color='white', va='center', ha='left', linespacing=1.4, path_effects=pe_stroke, zorder=9))
    right = x0
    for t in texts:
        bb = t.get_window_extent(renderer)
        right = max(right, inv.transform((bb.x1, bb.y0))[0])
    w = (right - x0) + pad_x
    if max_w is not None:
        w = min(w, max_w)
    fig.add_artist(FancyBboxPatch((x0, y0), w, h,
                   boxstyle="round,pad=0,rounding_size=0.010", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.80, edgecolor=GLASS_ACCENT, linewidth=2.0,
                   zorder=8, mutation_aspect=0.5))
    return w


def style_glass_legend(legend, alpha=0.85):
    """Give a legend the FrostByte blue-glass theme: dark GLASS_FILL fill + cyan
    GLASS_ACCENT rim at 2pt, matching the title plate. Keeps matplotlib's rounded
    (fancybox) corners. Call after the legend is created."""
    if legend is None:
        return legend
    fr = legend.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_linewidth(2.0)
    fr.set_alpha(alpha)
    return legend


def synoptic_floor(dt):
    """Floor a UTC datetime to the most recent 6-hourly synoptic cycle (00/06/12/18Z).
    Models and JTWC warnings initialize on that schedule, so this turns a wall-clock or
    slightly-off timestamp into the actual init hour the product was built from."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    return dt.replace(hour=(dt.hour // 6) * 6, minute=0, second=0, microsecond=0)


# NHC/CPHC reference their advisory times to the storm's REGIONAL zone (Atlantic ->
# Eastern, E-Pac -> Pacific, Central-Pac -> Hawaii), while JTWC (WPac) is Zulu-native.
# NHC issues the full advisory package every 6 h at 0300/0900/1500/2100 UTC (intermediate
# advisories every 3 h at 0000/0600/1200/1800 UTC when US coastal watches/warnings are up).
_ADVISORY_TZ = {'AL': 'America/New_York', 'EP': 'America/Los_Angeles',
                'CP': 'Pacific/Honolulu'}

# ...but the ATCF prefix is only a GUESS at the region, and a wrong one for any storm that
# crosses 140W: the id stays 'EP' for life while the advisory itself moves to Hawaii time
# (Lowell, EP122026, went from '200 AM PDT' to '500 AM HST' at the CPHC handoff). So when
# the bulletin stamped its own zone, that abbreviation wins -- and it is used with the fixed
# offset in _TCP_TZ_TO_UTC rather than looked up as a zone NAME, because re-deriving DST
# would contradict the very bulletin being quoted: NHC stamps a storm off western Mexico
# 'MST' year-round (Mexico dropped DST in 2022), which America/Denver would relabel 'MDT'.

# The same 140W blind spot in the BYLINE: CPHC Honolulu takes over issuing for a storm that
# crosses into its area, but the storm keeps its 'EP' id, so a prefix test credits Miami for
# a Honolulu bulletin. Read the office off the advisory's own header line instead. When
# CPHC's office is down NHC issues FOR them and a second 'Issued by NWS National Hurricane
# Center' line appears, so the FIRST match is the responsible office, not the typist.
_OFFICE_RE = re.compile(r'NWS\s+(CENTRAL PACIFIC|NATIONAL)\s+HURRICANE CENTER', re.I)
_OFFICE_NAME = {'CPHC': 'Central Pacific Hurricane Center  Honolulu, HI',
                'NHC': 'National Hurricane Center  Miami, FL'}
_OFFICE_AGENCY = {'CPHC': 'NWS CPHC HONOLULU', 'NHC': 'NWS NHC MIAMI'}


def _advisory_office(storm_id, pub_adv=None):
    """'CPHC' or 'NHC' -- who is responsible for this storm's advisories RIGHT NOW.

    Prefers what the bulletin said about itself (parse_nhc_tcp -> 'office'); falls back to
    the ATCF prefix, which is right for every storm that never changes hands."""
    off = (pub_adv or {}).get('office')
    return off if off in _OFFICE_NAME else ('CPHC' if str(storm_id)[:2].upper() == 'CP' else 'NHC')


def _advisory_valid_str(disp_utc, storm_id, tz_abbr=None):
    """The advisory's OWN valid time as a display string, for the cone title/footer -- NOT
    the render wall-clock. `tz_abbr` is the zone the bulletin stamped itself with (from
    parse_nhc_tcp); given one, the time is shown in exactly that zone. Without one the
    storm's basin picks the zone and zoneinfo supplies the DST abbreviation (EDT/EST,
    PDT/PST, HST-no-DST) for that date; JTWC (WPac) stays UTC/Zulu. `disp_utc` is the parsed
    advisory DTG (UTC datetime); '' if None.
    e.g. 0300Z -> '8:00 PM PDT Fri Jul 17 2026 (0300 UTC)' for an E-Pac storm."""
    if disp_utc is None:
        return ''
    if disp_utc.tzinfo is None:
        disp_utc = disp_utc.replace(tzinfo=timezone.utc)
    _utc = disp_utc.strftime('%H%M UTC %a %b %d %Y')
    _abbr = str(tz_abbr or '').upper()
    _off = _TCP_TZ_TO_UTC.get(_abbr)
    if _off:                                                 # the advisory's own zone
        _loc = disp_utc - timedelta(hours=_off)
        _h = _loc.strftime('%I').lstrip('0') or '12'
        return (f"{_h}:{_loc.strftime('%M %p')} {_abbr} {_loc.strftime('%a %b %d %Y')} "
                f"({disp_utc.strftime('%H%M UTC')})")
    if _off == 0:                                            # advisory stamped in UTC/Zulu
        return _utc
    _zone = _ADVISORY_TZ.get(str(storm_id)[:2].upper())       # no stamp -> fall back to basin
    if not _zone:
        return _utc                                          # JTWC / WPac -> Zulu only
    try:
        from zoneinfo import ZoneInfo
        loc = disp_utc.astimezone(ZoneInfo(_zone))
        _h = loc.strftime('%I').lstrip('0') or '12'          # 12-hour, no leading zero
        return f"{_h}:{loc.strftime('%M %p %Z %a %b %d %Y')} ({disp_utc.strftime('%H%M UTC')})"
    except Exception:
        return _utc                                          # zoneinfo/tzdata missing -> UTC


# Which advisory a finished product was actually BUILT from, recorded beside it.
#
# The background rota (fb_trop_auto) judges freshness by file mtime, and an mtime cannot
# see content. While Lowell was frozen on advisory 11 the tracker was faithfully rebuilt
# every three hours and the Tropical panel reported "all current" every time -- truthfully,
# about the FILE. A product quoting a superseded bulletin is stale however new its mtime
# is, so the cone drops a one-line stamp naming the advisory it drew and the rota compares
# that against the advisory NHC/CPHC currently has out.
#
# Written next to the image so it travels with the product and a wiped output tree takes
# its stamps with it. One file per storm per basin folder, overwritten each run: the
# question is only ever "what does the newest one say". Never fatal -- the picture is saved
# and reported before this runs, and a rota that cannot read a stamp simply falls back to
# the mtime rule it used before.
def write_advisory_stamp(output_dir, storm_id, adv_nr, office=None, adv_time=None):
    """Record the advisory this product was built from. Returns the path, or None.

    The format belongs to fb_trop_auto, which is what reads it back -- one definition,
    so a stamp this writes and a stamp the planner expects cannot drift apart. A tree
    without that module still renders; it just gets no stamp, which is the same
    fall-back-to-mtime the planner already handles."""
    try:
        import fb_trop_auto
    except ImportError:
        return None
    path = fb_trop_auto.write_advisory_stamp(output_dir, storm_id, adv_nr,
                                             office=office, adv_time=adv_time)
    print(f"[DEBUG] Advisory stamp: {storm_id} built from advisory {adv_nr}"
          f"{' (' + office + ')' if office else ''}." if path
          else f"[DEBUG] Advisory stamp not written for {storm_id}.")
    return path


def _dtg_to_dt(ddhhmm, ref=None):
    """Parse a JTWC 'DDHHMM' day-hour-minute group into the UTC datetime closest to ref
    (handles month/year rollover without needing them in the string)."""
    ref = ref or datetime.now(timezone.utc)
    try:
        dd, hh, mm = int(ddhhmm[0:2]), int(ddhhmm[2:4]), int(ddhhmm[4:6])
    except Exception:
        return None
    best = None
    for dmo in (0, -1, 1):
        yr, mo = ref.year, ref.month + dmo
        if mo < 1: mo += 12; yr -= 1
        elif mo > 12: mo -= 12; yr += 1
        try:
            cand = datetime(yr, mo, dd, hh % 24, mm % 60, tzinfo=timezone.utc)
        except ValueError:
            continue
        if best is None or abs((cand - ref).total_seconds()) < abs((best - ref).total_seconds()):
            best = cand
    return best


# NHC/CPHC rotate each basin's advisory text through five fixed product slots, and a slot
# KEEPS serving its last bulletin until a new storm claims it -- so a storm's DEAD page can
# sit in one slot for weeks while its live advisory is issued from another. Two rules follow:
#
#   * SCAN EVERY SLOT AND TAKE THE FRESHEST. Returning the first slot whose body carried the
#     storm id froze Lowell (EP122026) on advisory 11 -- MIATCPEP2, 30 Aug, the last bulletin
#     NHC issued before handing the storm off -- while advisory 29 sat live in slot 4. Four
#     days of every title, cone gate and freshness oracle quoting a dead bulletin.
#   * SCAN BOTH PACIFIC OFFICES' PREFIXES. A storm keeps its ATCF id when it crosses 140W,
#     but CPHC (HFO...CP...) takes over issuing for it -- so an 'EP' id is served from the CP
#     slots for the rest of its life, and a CP id can appear in the EP slots.
#
# Freshness = the advisory number, which only ever climbs for a given storm; an intermediate
# advisory's letter ('11A') sorts after its parent ('11'). A matching page whose number won't
# parse sorts last, but is still returned if nothing better matched.
# The intermediate/special letter is written flush against the number ('ADVISORY NUMBER
# 11A'); allowing space between them would swallow the 'N' of the 'NWS ...' line that
# follows a plain number, and sort a real '11A' BEHIND its own parent advisory.
_ADV_NR_RE = re.compile(r'ADVISORY\s+NUMBER\s+(\d+)([A-Z]?)\b')

# Both fetchers below are called several times per plot (reconcile oracle, TCM->OFCL
# synthesis, header stamp, current-conditions stamp) and each call now sweeps up to ten
# slots. Memoize the sweep for far less than one advisory cycle so the extra breadth costs
# one scan per run, not one per call site.
_NHC_TEXT_MEMO = {}          # (kind, storm_id) -> (fetched_utc, text|None)
_NHC_TEXT_TTL = 180.0        # seconds; the advisory cycle is 6 h (3 h with intermediates)


def _adv_sort_key(text):
    """(number, letter) of the advisory a product page is serving, for picking the freshest.

    (-1, '') when the number can't be read, so any page we CAN date beats one we can't."""
    m = _ADV_NR_RE.search((text or '').upper())
    return (int(m.group(1)), m.group(2)) if m else (-1, '')


def _fetch_nhc_product(storm_id, kind, timeout=10):
    """Freshest NHC/CPHC text product of `kind` ('TCM' or 'TCP') for this storm, or None.

    Slots are named {office}TC{M|P}{basin}{1..5}; a page counts as this storm's only if its
    body carries the full ATCF id (e.g. 'EP122026'), which is printed on the bulletin's
    header line. See the block comment above for why every slot is swept."""
    b = storm_id[:2].upper()
    offices = {
        'AL': (('MIA', 'AT'),),
        'EP': (('MIA', 'EP'), ('HFO', 'CP')),
        'CP': (('MIA', 'CP'), ('HFO', 'CP'), ('MIA', 'EP')),
    }.get(b)
    if not offices:
        return None

    memo_key = (kind, storm_id.upper())
    _now = datetime.now(timezone.utc)
    _hit = _NHC_TEXT_MEMO.get(memo_key)
    if _hit and (_now - _hit[0]).total_seconds() < _NHC_TEXT_TTL:
        return _hit[1]

    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 FrostByte/1.0'})
    cb = int(_now.timestamp())   # cache-buster (NHC pages cache hard)
    want = storm_id.upper()
    best = best_key = best_slot = None
    seen = []
    for office, basin in offices:
        for i in range(1, 6):
            slot = f"{office}{kind}{basin}{i}"
            try:
                r = sess.get(f"https://www.nhc.noaa.gov/text/{slot}.shtml?v={cb}", timeout=timeout)
            except Exception:
                continue
            if r.status_code != 200 or want not in r.text.upper():
                continue
            key = _adv_sort_key(r.text)
            seen.append((slot, key))
            if best_key is None or key > best_key:
                best, best_key, best_slot = r.text, key, slot

    label = 'TCM (forecast/advisory)' if kind == 'TCM' else 'TCP (public advisory)'
    if best is None:
        print(f"[DEBUG] No NHC/CPHC {label} slot is serving {storm_id}.")
    else:
        # Name the slots left holding an OLDER bulletin -- the exact trap this scan exists to
        # clear. A slot repeating the WINNING number is just the other office's copy, not stale.
        stale = [f"{s}#{k[0]}{k[1]}" for s, k in seen if k < best_key]
        note = f" (older copies still posted in {', '.join(stale)})" if stale else ""
        print(f"[DEBUG] NHC/CPHC {label} for {storm_id}: slot {best_slot}, "
              f"advisory #{best_key[0]}{best_key[1]}{note}.")
    _NHC_TEXT_MEMO[memo_key] = (_now, best)
    return best


def fetch_nhc_tcm(storm_id, timeout=10):
    """Fetch the latest NHC/CPHC Forecast/Advisory (TCM) TEXT for this storm, or None.

    The TCM is the 6-hourly product the cone track is built from; it only ever updates on
    the 0300/0900/1500/2100 UTC synoptic cycle."""
    return _fetch_nhc_product(storm_id, 'TCM', timeout=timeout)


def fetch_nhc_tcp(storm_id, timeout=10):
    """Fetch the latest NHC/CPHC Public Advisory (TCP) TEXT for this storm, or None.

    The TCP is the product that carries INTERMEDIATE and SPECIAL advisories -- the
    2 AM / 8 AM (etc.) bulletins issued between the 6-hourly Forecast/Advisories when
    watches/warnings are in effect. Its number carries a letter ('5A') and its issuance
    time is the intermediate time, so it is the freshest official statement available."""
    return _fetch_nhc_product(storm_id, 'TCP', timeout=timeout)


# Local-time -> UTC offsets for the timezones NHC/CPHC stamp on public advisories. The
# advisory text prints its LOCAL issuance time ('200 AM EDT Mon Jul 20 2026'); the number is
# how many hours to ADD to that local time to get UTC (EDT is UTC-4, so +4).
_TCP_TZ_TO_UTC = {
    'AST': 4, 'ADT': 3, 'EST': 5, 'EDT': 4, 'CST': 6, 'CDT': 5,
    'MST': 7, 'MDT': 6, 'PST': 8, 'PDT': 7, 'HST': 10, 'HDT': 9,
    'GMT': 0, 'UTC': 0, 'ZULU': 0, 'Z': 0,
}
_TCP_MON = {m: i for i, m in enumerate(
    ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN',
     'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'), start=1)}


def parse_nhc_tcp(text):
    """Pull the advisory NUMBER (with any intermediate/special letter, e.g. '5A') and the
    issuance time (as UTC) out of an NHC/CPHC Public Advisory (TCP). Returns
    {'adv_nr': '5A', 'time': <UTC datetime|None>, 'intermediate': bool} or None.

    Time is read from the advisory's own local-time line ('...200 AM EDT Mon Jul 20 2026')
    and converted with `_TCP_TZ_TO_UTC` -- fully deterministic, no DST guesswork. If that
    line can't be parsed the number is still returned (time=None) so the caller can degrade."""
    if not text:
        return None
    up = text.upper()
    mnum = re.search(r'(INTERMEDIATE\s+|SPECIAL\s+)?ADVISORY\s+NUMBER\s+(\d+[A-Z]?)', up)
    if not mnum:
        return None
    adv_nr = mnum.group(2)
    intermediate = bool(mnum.group(1)) or not adv_nr[-1].isdigit()
    diss = None
    mt = re.search(r'(\d{3,4})\s+(AM|PM)\s+([A-Z]{2,4})\s+[A-Z]{3}\s+'
                   r'([A-Z]{3})\s+(\d{1,2})\s+(\d{4})', up)
    if mt:
        try:
            _hm = int(mt.group(1)); hh, mm = _hm // 100, _hm % 100
            if mt.group(2) == 'PM' and hh != 12: hh += 12
            if mt.group(2) == 'AM' and hh == 12: hh = 0
            _off = _TCP_TZ_TO_UTC.get(mt.group(3))
            _mo = _TCP_MON.get(mt.group(4))
            if _off is not None and _mo is not None:
                _loc = datetime(int(mt.group(6)), _mo, int(mt.group(5)), hh, mm)
                diss = (_loc + timedelta(hours=_off)).replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            diss = None

    # --- CURRENT conditions: the headline classification + the "SUMMARY OF ...
    #     INFORMATION" block. The public advisory is the freshest official
    #     statement -- it updates at intermediate times, ahead of the 6-hourly
    #     Forecast/Advisory (TCM) the cone track is built from -- so this lets the
    #     caller stamp the real class/intensity/position between synoptic cycles
    #     (fixes a just-named storm still reading 'Tropical Depression <Name>,
    #     30 kt'). Winds/movement are printed in MPH in the TCP; convert to kt. ---
    cls = vmax_kt = clat = clon = cmslp = mv_dir = mv_deg = mv_kt = None
    mcls = re.search(r'(MAJOR HURRICANE|HURRICANE|TROPICAL STORM|TROPICAL DEPRESSION|'
                     r'SUBTROPICAL STORM|SUBTROPICAL DEPRESSION|POTENTIAL TROPICAL CYCLONE|'
                     r'POST-TROPICAL CYCLONE|REMNANTS OF)\s+[A-Z0-9\-]+\s+'
                     r'(?:INTERMEDIATE\s+|SPECIAL\s+)?ADVISORY\s+NUMBER', up)
    if mcls:
        cls = mcls.group(1)
    mw = re.search(r'MAXIMUM SUSTAINED WINDS[.\s]+(\d+)\s*MPH', up)
    if mw:
        vmax_kt = int(round((int(mw.group(1)) / 1.15078) / 5.0) * 5)   # NHC winds are 5-kt steps
    mloc = re.search(r'LOCATION[.\s]+(\d+\.\d+)\s*([NS])\s+(\d+\.\d+)\s*([EW])', up)
    if mloc:
        clat = float(mloc.group(1)) * (1 if mloc.group(2) == 'N' else -1)
        clon = float(mloc.group(3)) * (1 if mloc.group(4) == 'E' else -1)
    mpr = re.search(r'MINIMUM CENTRAL PRESSURE[.\s]+(\d+)\s*MB', up)
    if mpr:
        cmslp = int(mpr.group(1))
    mmv = re.search(r'PRESENT MOVEMENT[.\s]+([NSEW]{1,3})\s+OR\s+(\d+)\s+DEGREES?\s+AT\s+(\d+)\s+MPH', up)
    if mmv:
        mv_dir, mv_deg = mmv.group(1), int(mmv.group(2))
        mv_kt = int(round(int(mmv.group(3)) / 1.15078))
    elif re.search(r'PRESENT MOVEMENT[.\s]+STATIONARY', up):
        mv_dir, mv_deg, mv_kt = 'STATIONARY', None, 0
    # The office and zone this bulletin was issued under -- both follow the storm across
    # 140W while its ATCF id does not, so the byline/valid-time read them, not the prefix.
    _mo = _OFFICE_RE.search(text)
    office = ('CPHC' if _mo.group(1).upper().startswith('CENTRAL') else 'NHC') if _mo else None
    return {'adv_nr': adv_nr, 'time': diss, 'intermediate': intermediate,
            'cls': cls, 'vmax_kt': vmax_kt, 'lat': clat, 'lon': clon,
            'mslp': cmslp, 'move_dir': mv_dir, 'move_deg': mv_deg, 'move_kt': mv_kt,
            'tz': mt.group(3) if mt else None, 'office': office}


# --- HELPER FUNCTIONS ---
_KML_NUM = r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?'
_KML_PAIR_RE = re.compile(rf'({_KML_NUM})\s*,\s*({_KML_NUM})(?:\s*,\s*{_KML_NUM})?')

def _kmz_coords(text):
    """Parse a KML <coordinates> blob into [(lon,lat),...]. Regex tuple extraction, so it
    survives every layout advisory generators emit: packed 'lon,lat,alt lon,lat,alt',
    comma-space 'lon, lat, alt', newline-separated tuples, pairs without altitude, etc.
    The old whitespace-split parser shattered comma-space tuples into fragments, producing
    a PARTIAL ring that matplotlib closed with a straight chord -- the mangled-cone bug."""
    out = []
    if not text:
        return out
    for m in _KML_PAIR_RE.finditer(text):
        try:
            out.append((float(m.group(1)), float(m.group(2))))
        except ValueError:
            pass
    return out


def parse_nhc_kmz(kmz_path):
    """Open an NHC cone/track KMZ (storm_graphics API) and pull out the cone polygon(s), the
    forecast track line, and the forecast point placemarks (with their label text; NHC packs
    an HTML table with 'Valid at:'/'Maximum Wind:' rows into each description). Prints a full inventory
    of what the KMZ actually contains, so an empty / HTML / oddly-structured file is obvious
    in the logs (this is how we diagnose 'the KMZ downloaded but nothing was drawn'). Returns
    {'polys','lines','points'} or None when nothing geometric is found."""
    try:
        with zipfile.ZipFile(kmz_path, 'r') as kmz:
            names = kmz.namelist()
            kml_files = [f for f in names if f.lower().endswith('.kml')]
            print(f"[DEBUG] KMZ contains {len(names)} file(s): {names}")
            if not kml_files:
                print("[DEBUG] KMZ has no .kml member -> unusable.")
                return None
            raw = kmz.read(kml_files[0]).decode('utf-8', errors='replace')
    except Exception as e:
        print(f"[DEBUG] Could not open KMZ zip: {e}")
        return None

    head = raw.lstrip()[:160].replace('\n', ' ')
    print(f"[DEBUG] KML '{kml_files[0]}': {len(raw)} bytes, starts {head!r}")
    # advisory number embedded in the filename ('wp092026_011adv_CONE.kml') -- used to
    # reject a CONE_latest.kmz that still serves the PREVIOUS advisory's polygon.
    # optional letter = INTERMEDIATE advisory ('ep062026_011Aadv_CONE.kml'); matching it keeps
    # the stale-cone gate from silently disengaging (number would parse None) at advisory roll.
    _advm = re.search(r'_(\d{2,3})[A-Za-z]?adv', kml_files[0], re.I)
    adv_nr = int(_advm.group(1)) if _advm else None
    low = raw[:600].lower()
    if '<html' in low or '<!doctype html' in low:
        print("[DEBUG] KMZ payload is HTML (an error page), not a real cone KML.")
        return None

    kml = re.sub(r'''\sxmlns[^=]*=(["'])[^"']*\1''', '', raw)   # drop namespace decls (either quote style)
    kml = re.sub(r'<([/]?)[A-Za-z0-9_-]+:', r'<\1', kml)         # drop element prefixes (gx:, kml:)
    try:
        root = ET.fromstring(kml)
    except Exception as e:
        print(f"[DEBUG] KML did not parse as XML: {e}")
        return None

    inv = {}
    for el in root.iter():
        t = el.tag.split('}')[-1]
        inv[t] = inv.get(t, 0) + 1
    want = ('Placemark', 'Polygon', 'LinearRing', 'LineString', 'Point', 'MultiGeometry', 'Track', 'coordinates', 'coord')
    print("[DEBUG] KMZ tag inventory: " + (", ".join(f"{k}={inv[k]}" for k in want if k in inv) or "no geometry tags present"))

    polys, lines, points = [], [], []
    for poly in root.findall('.//Polygon'):
        ct = poly.find('.//coordinates')
        c = _kmz_coords(ct.text if ct is not None else None)
        if len(c) >= 3:
            polys.append(c)
    for trk in root.findall('.//Track'):     # gx:Track -> 'Track', gx:coord -> 'coord'
        c = []
        for cd in trk.findall('.//coord'):
            if cd.text:
                p = cd.text.split()
                if len(p) >= 2:
                    try:
                        c.append((float(p[0]), float(p[1])))
                    except ValueError:
                        pass
        if len(c) >= 2:
            lines.append(c)
    for ls in root.findall('.//LineString'):
        ct = ls.find('.//coordinates')
        c = _kmz_coords(ct.text if ct is not None else None)
        if len(c) >= 2:
            lines.append(c)
    for pm in root.findall('.//Placemark'):
        pt = pm.find('.//Point')
        if pt is None:
            continue
        ct = pt.find('.//coordinates')
        c = _kmz_coords(ct.text if ct is not None else None)
        if not c:
            continue
        nm = pm.find('.//name'); ds = pm.find('.//description')
        label = ' '.join(x.strip() for x in [
            (nm.text if nm is not None and nm.text else ''),
            (ds.text if ds is not None and ds.text else '')] if x).strip()
        points.append((c[0][0], c[0][1], label))

    print(f"[DEBUG] KMZ geometry extracted: {len(polys)} polygon(s), {len(lines)} track line(s), {len(points)} point(s).")
    if points:
        print(f"[DEBUG] first point labels: {[p[2][:48] for p in points[:5]]}")
    if not (polys or lines or points):
        return None
    return {'polys': polys, 'lines': lines, 'points': points, 'adv_nr': adv_nr}


# Local-time zone abbreviations NHC prints in its KMZ point labels / public advisories.
_NHC_TZ_OFFSETS = {'AST': -4, 'EDT': -4, 'EST': -5, 'CDT': -5, 'CST': -6,
                   'MDT': -6, 'MST': -7, 'PDT': -7, 'PST': -8,
                   'GMT': 0, 'UTC': 0, 'CVT': -1, 'HST': -10, 'HDT': -9}
_NHC_MONTHS = {'JANUARY': 1, 'FEBRUARY': 2, 'MARCH': 3, 'APRIL': 4, 'MAY': 5, 'JUNE': 6,
               'JULY': 7, 'AUGUST': 8, 'SEPTEMBER': 9, 'OCTOBER': 10, 'NOVEMBER': 11,
               'DECEMBER': 12}

def _parse_kmz_time(label, ref):
    """Parse a KMZ point label's valid time into a UTC datetime near ref, handling
    month/year rollover. Understands both the terse 'DD/HHZ' style and NHC's verbose
    'Valid at: 5:00 PM AST August 22, 2025' style (the TRACK KMZ placemark tables).
    Returns None if no time token is present."""
    up = (label or '').upper()
    # NHC 'Valid at: H:MM AM/PM TZ Month D, YYYY' -- full date, no rollover ambiguity.
    mn = re.search(r'VALID\s+AT:?\s*(\d{1,2}):(\d{2})\s*(AM|PM)\s+([A-Z]{3,4})\s+'
                   r'([A-Z]+)\s+(\d{1,2}),?\s+(\d{4})', up)
    if mn:
        try:
            hh12 = int(mn.group(1)) % 12 + (12 if mn.group(3) == 'PM' else 0)
            mo = _NHC_MONTHS.get(mn.group(5))
            off = _NHC_TZ_OFFSETS.get(mn.group(4))
            if mo is not None and off is not None:
                loc = datetime(int(mn.group(7)), mo, int(mn.group(6)), hh12,
                               int(mn.group(2)), tzinfo=timezone.utc)
                return loc - timedelta(hours=off)
        except Exception:
            pass
    m = re.search(r'(\d{2})/(\d{2})\s*Z', up)
    if not m:
        return None
    dd, hh = int(m.group(1)), int(m.group(2))
    for mo_off in (0, 1, -1):
        yr, mo = ref.year, ref.month + mo_off
        if mo < 1:
            mo += 12; yr -= 1
        elif mo > 12:
            mo -= 12; yr += 1
        try:
            cand = datetime(yr, mo, dd, hh, tzinfo=timezone.utc)
        except ValueError:
            continue
        if abs((cand - ref).days) <= 10:
            return cand
    return None


def _clean_forecast_track(lat, lon, fhr, vmax):
    """Order a forecast track by fhr and strip stray vertices a KMZ sometimes carries (a
    mis-placed or duplicated point). Two passes: (1) iteratively remove whichever point makes
    the sharpest kink (>120 deg turn) — a backward/stray point does exactly that; (2) drop any
    remaining step that is a gross outlier vs the median step (catches a stray first/last point)."""
    lat = np.asarray(lat, float); lon = np.asarray(lon, float)
    fhr = np.asarray(fhr, float); vmax = np.asarray(vmax, float)
    if len(lat) < 3:
        return lat, lon, fhr, vmax
    o = np.argsort(fhr, kind='stable'); lat, lon, fhr, vmax = lat[o], lon[o], fhr[o], vmax[o]
    keep = np.concatenate(([True], np.diff(fhr) > 0)); lat, lon, fhr, vmax = lat[keep], lon[keep], fhr[keep], vmax[keep]

    def _brg(la1, lo1, la2, lo2):
        dLon = math.radians(lo2 - lo1)
        y = math.sin(dLon) * math.cos(math.radians(la2))
        x = math.cos(math.radians(la1)) * math.sin(math.radians(la2)) - math.sin(math.radians(la1)) * math.cos(math.radians(la2)) * math.cos(dLon)
        return (math.degrees(math.atan2(y, x)) + 360) % 360

    idx = list(range(len(lat)))
    while len(idx) >= 3:
        worst, wt = None, 120.0
        for j in range(1, len(idx) - 1):
            a, b, c = idx[j - 1], idx[j], idx[j + 1]
            t = abs((_brg(lat[b], lon[b], lat[c], lon[c]) - _brg(lat[a], lon[a], lat[b], lon[b]) + 180) % 360 - 180)
            if t > wt:
                wt, worst = t, j
        if worst is None:
            break
        print(f"[DEBUG] Dropping KMZ track kink ({lat[idx[worst]]:.1f}N/{lon[idx[worst]]:.1f}E, {wt:.0f}deg turn).")
        idx.pop(worst)
    idx = np.array(idx, dtype=int); lat, lon, fhr, vmax = lat[idx], lon[idx], fhr[idx], vmax[idx]

    if len(lat) >= 4:
        steps = np.array([haversine(lat[i - 1], lon[i - 1], lat[i], lon[i]) for i in range(1, len(lat))])
        med = float(np.median(steps))
        keep = [0]
        for i in range(1, len(lat)):
            if haversine(lat[keep[-1]], lon[keep[-1]], lat[i], lon[i]) > max(3.0 * med, 300.0):
                print(f"[DEBUG] Dropping KMZ track step-outlier ({lat[i]:.1f}N/{lon[i]:.1f}E).")
                continue
            keep.append(i)
        idx = np.array(keep, dtype=int); lat, lon, fhr, vmax = lat[idx], lon[idx], fhr[idx], vmax[idx]
    return lat, lon, fhr, vmax


def kmz_official_forecast(parsed, initial_vmax, init_dt=None):
    """Turn a parsed JTWC cone KMZ into an official_forecast dict (lat/lon/fhr/vmax/mslp/init)
    so the cone chart is built from JTWC's own track rather than the model consensus. Track
    geometry comes from the forecast POINTS when present (their labels carry intensity AND the
    valid time), else from the longest LineString. Forecast hour is read from the labels'
    'DD/HHZ' when available (exact), otherwise assigned on JTWC's 12-hourly schedule; intensity
    is read from labels ('... 35 KT ...') when available, otherwise interpolated/held."""
    STD = [0, 12, 24, 36, 48, 72, 96, 120, 144, 168]
    pts = parsed.get('points', [])
    lines = parsed.get('lines', [])
    labels = None
    if len(pts) >= 3:
        lons = [p[0] for p in pts]; lats = [p[1] for p in pts]
        labels = [p[2] for p in pts]
        vmax = []
        for lab in labels:
            m = re.search(r'(\d{2,3})\s*(?:KTS?|KNOTS?)', (lab or '').upper())
            vmax.append(float(m.group(1)) if m else np.nan)
        vmax = np.asarray(vmax, dtype=float)
    elif lines:
        c = max(lines, key=len)
        lons = [p[0] for p in c]; lats = [p[1] for p in c]
        vmax = np.full(len(lons), np.nan)
    else:
        return None

    n = len(lons)
    if n < 2:
        return None

    # Forecast hour: prefer the exact DD/HHZ stamps in the point labels; the first stamped
    # time becomes tau=0 (init). Fall back to JTWC's synoptic schedule if labels lack times.
    fhr = None
    ref = init_dt or datetime.now(timezone.utc)
    if labels is not None:
        times = [_parse_kmz_time(lab, ref) for lab in labels]
        if sum(t is not None for t in times) >= max(3, n // 2):
            t0 = next(t for t in times if t is not None)
            raw = np.array([((t - t0).total_seconds() / 3600.0) if t is not None else np.nan for t in times])
            idx = np.arange(n); good = np.isfinite(raw)
            fhr = np.interp(idx, idx[good], raw[good])
            init_dt = t0
    if fhr is None:
        fhr = np.array([STD[i] if i < len(STD) else STD[-1] + 24 * (i - len(STD) + 1) for i in range(n)], dtype=float)
        if init_dt is None:
            init_dt = ref.replace(hour=(12 if ref.hour >= 12 else 0), minute=0, second=0, microsecond=0)

    if not np.any(np.isfinite(vmax)):
        vmax = np.full(n, float(initial_vmax))
    else:
        idx = np.arange(n); good = np.isfinite(vmax)
        vmax = np.interp(idx, idx[good], vmax[good])

    lat_a = np.asarray(lats, dtype=float); lon_a = np.asarray(lons, dtype=float)
    fhr_a = np.asarray(fhr, dtype=float); vmax_a = np.asarray(vmax, dtype=float)

    # Order by forecast hour and remove stray/mis-ordered vertices (the kink + step-outlier
    # cleaner) — a single bad KMZ vertex was what drew that long line across the map.
    lat_a, lon_a, fhr_a, vmax_a = _clean_forecast_track(lat_a, lon_a, fhr_a, vmax_a)

    of = {'lat': lat_a, 'lon': lon_a, 'fhr': fhr_a, 'vmax': vmax_a,
          'mslp': np.full(len(lat_a), np.nan), 'init': init_dt, 'source': 'kmz'}
    print(f"[DEBUG] KMZ official forecast: {len(lat_a)} pts, init {init_dt.strftime('%d %Hz')}, "
          f"fhr {np.round(fhr_a).astype(int).tolist()}, vmax {np.round(vmax_a).astype(int).tolist()}")
    print(f"[DEBUG] KMZ track lat/lon: " +
          ", ".join(f"({la:.1f},{lo:.1f})" for la, lo in zip(lat_a, lon_a)))
    return of

def fetch_ocean_currents(extent):
    print("\n[DEBUG] --- MARINE DATA FETCH (RTOFS Direct Download with Cache) ---")
    import time
    cache_dir = fb_paths.CACHE_DIR
    os.makedirs(cache_dir, exist_ok=True)
    temp_file = os.path.join(cache_dir, "rtofs_today.nc")
    download_needed = True

    if os.path.exists(temp_file):
        file_age = time.time() - os.path.getmtime(temp_file)
        file_size = os.path.getsize(temp_file)
        if file_age < 43200 and file_size > 10000000:
            print(f"[DEBUG] Found valid cached RTOFS data ({int(file_age/60)} mins old). Skipping download.", flush=True)
            download_needed = False
        else:
            print("[DEBUG] Cached file is old or corrupted. Redownloading...", flush=True)
            try: os.remove(temp_file)
            except: pass

    if download_needed:
        print("[DEBUG] Attempting to fetch RTOFS data via direct HTTPS...")
        today = datetime.now(timezone.utc)
        dates_to_try = [today, today - timedelta(days=1), today - timedelta(days=2)]
        session = requests.Session()
        session.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})
        files_to_try = ["rtofs_glo_2ds_f000_prog.nc", "rtofs_glo_2ds_f024_prog.nc", "rtofs_glo_2ds.f000.nc", "rtofs_glo_2ds.f024.nc"]

        success = False
        for date_obj in dates_to_try:
            if success: break
            date_str = date_obj.strftime('%Y%m%d')
            base_url = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod/rtofs.{date_str}"

            for filename in files_to_try:
                url = f"{base_url}/{filename}"
                print(f"[DEBUG] Trying {url}", flush=True)
                try:
                    head = session.head(url, timeout=10)
                    if head.status_code != 200:
                        print(f"[DEBUG] Not found (Status: {head.status_code}).", flush=True)
                        continue
                    total = int(head.headers.get('Content-Length', 0) or 0)
                    print(f"[DEBUG] Downloading RTOFS ({total/1e6:.0f} MB)...", flush=True)
                    r = session.get(url, stream=True, timeout=30)
                    if r.status_code == 200:
                        done = 0
                        next_mark = 16 * 1024 * 1024
                        t0 = time.time()
                        with open(temp_file, 'wb') as f:
                            for chunk in r.iter_content(chunk_size=8192):
                                if not chunk: continue
                                f.write(chunk)
                                done += len(chunk)
                                if done >= next_mark:
                                    next_mark += 16 * 1024 * 1024
                                    rate = done / max(time.time() - t0, 1e-6) / 1024
                                    pct = f" ({100*done/total:.0f}%)" if total else ""
                                    print(f"[DEBUG] RTOFS: {done/1e6:.0f}/{total/1e6:.0f} MB{pct} at {rate:.0f} KB/s", flush=True)
                        success = True
                        print(f"[DEBUG] RTOFS download done ({done/1e6:.0f} MB in {time.time()-t0:.0f}s).", flush=True)
                        break
                    else:
                        print(f"[DEBUG] Failed (Status: {r.status_code}).", flush=True)
                except Exception as e:
                    print(f"[DEBUG] Error ({e}).", flush=True)
                    if os.path.exists(temp_file):
                        try: os.remove(temp_file)
                        except: pass
                    continue
        
        if not success:
            print("[DEBUG] All direct RTOFS downloads failed.")
            return None, None, None, None, None, None

    print("[DEBUG] Extracting RTOFS data...", end=" ", flush=True)
    try:
        ds = nc.Dataset(temp_file, 'r')
        lat_var = next((v for v in ['lat', 'Latitude', 'latitude'] if v in ds.variables), None)
        lon_var = next((v for v in ['lon', 'Longitude', 'longitude'] if v in ds.variables), None)

        lats_raw = ds.variables[lat_var][:]
        lons_raw = ds.variables[lon_var][:]
        
        # Safe fallback if extent crosses 180 (antimeridian)
        lon_min, lon_max = extent[0] - 2, extent[1] + 2
        if lon_max < lon_min: lon_min, lon_max = -180, 180

        lons_raw = np.where(lons_raw > 180, lons_raw - 360, lons_raw)
        lat_min, lat_max = extent[2] - 2, extent[3] + 2

        if lats_raw.ndim == 2:
            mask = (lats_raw >= lat_min) & (lats_raw <= lat_max) & (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs, x_idxs = np.where(mask)
        else:
            y_mask = (lats_raw >= lat_min) & (lats_raw <= lat_max)
            x_mask = (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs = np.where(y_mask)[0]
            x_idxs = np.where(x_mask)[0]

        if len(y_idxs) == 0 or len(x_idxs) == 0:
            print("[DEBUG] Extent not in grid.")
            ds.close()
            return None, None, None, None, None, None

        y_min_idx, y_max_idx = y_idxs.min(), y_idxs.max()
        x_min_idx, x_max_idx = x_idxs.min(), x_idxs.max()

        if lats_raw.ndim == 2:
            lats = lats_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            lons = lons_raw[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
        else:
            lats = lats_raw[y_min_idx:y_max_idx+1]
            lons = lons_raw[x_min_idx:x_max_idx+1]

        sst_var = next((v for v in ['sst', 'SST', 'temperature', 'temp', 'sea_surface_temperature'] if v in ds.variables), None)
        u_var   = next((v for v in ['u_velocity', 'u', 'water_u', 'U', 'u_comp', 'velocity_u', 'surf_u'] if v in ds.variables), None)
        v_var   = next((v for v in ['v_velocity', 'v', 'water_v', 'V', 'v_comp', 'velocity_v', 'surf_v'] if v in ds.variables), None)
        sal_var = next((v for v in ['sss', 'SSS', 'salinity', 'salt', 'Salinity'] if v in ds.variables), None)

        def safe_slice(vname):
            if not vname: return None
            var_obj = ds.variables[vname]
            ndim = len(var_obj.shape)
            if ndim == 2: return var_obj[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 3: return var_obj[0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 4: return var_obj[0, 0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            return None

        w_temp = safe_slice(sst_var)
        w_temp = np.asarray(w_temp, dtype=np.float32) if w_temp is not None else np.full(lats.shape, np.nan, dtype=np.float32)
        w_u = safe_slice(u_var)
        w_u = np.asarray(w_u, dtype=np.float32) if w_u is not None else np.full_like(w_temp, np.nan)
        w_v = safe_slice(v_var)
        w_v = np.asarray(w_v, dtype=np.float32) if w_v is not None else np.full_like(w_temp, np.nan)
        salinity = safe_slice(sal_var)
        salinity = np.asarray(salinity, dtype=np.float32) if salinity is not None else np.full_like(w_temp, np.nan)

        valid_temp = w_temp[np.isfinite(w_temp) & (w_temp > -50) & (w_temp < 100)]
        if len(valid_temp) > 10 and np.nanmax(valid_temp) < 100:
            w_temp = np.where(np.isfinite(w_temp), w_temp + 273.15, w_temp)

        ocean_mask = (np.isfinite(w_temp) & (w_temp > 270) & (w_temp < 310) & np.isfinite(w_u) & np.isfinite(w_v)) 
        w_temp = np.where(ocean_mask, w_temp, np.nan)
        w_u    = np.where(ocean_mask, w_u,    np.nan)
        w_v    = np.where(ocean_mask, w_v,    np.nan)
        salinity = np.where(ocean_mask, salinity, np.nan)

        print("Success! ✅ (ocean masked)")
        ds.close()
        return lats, lons, w_temp, w_u, w_v, salinity

    except Exception as e:
        print(f"Error ({e}).")
        if 'ds' in locals():
            try: ds.close()
            except: pass
        return None, None, None, None, None, None

# --- GOES-WEST (GOES-18) GEOCOLOR via CIRA SLIDER (vis day / IR night "white clouds") ---
SLIDER_BASE = "https://slider.cira.colostate.edu/data"
SLIDER_SAT = "goes-18"

def fetch_goes_geocolor(zoom=2, timeout=20):
    """Latest GOES-West (GOES-18) GeoColor full disk from CIRA SLIDER, stitched to one
    RGB numpy image (disk inscribed, geostationary @137W). Returns array or None.
    Same CIRA SLIDER tile logic as tropical_wpac.py, retargeted to GOES-West.
        zoom 0 -> 1 tile   zoom 2 -> 4x4 (~good detail)   zoom 3 -> 8x8 (crisper)
    """
    sess = requests.Session()
    sess.headers.update({'User-Agent': 'Mozilla/5.0 Frostbyte/1.0'})
    try:
        j = sess.get(f"{SLIDER_BASE}/json/{SLIDER_SAT}/full_disk/geocolor/latest_times.json",
                     timeout=timeout).json()
        times = sorted({int(t) for t in j.get("timestamps_int", []) if int(t) > 20150000000000},
                       reverse=True)
    except Exception as e:
        print(f"[DEBUG] SLIDER latest_times fetch failed: {e}")
        return None, None
    if not times:
        print("[DEBUG] SLIDER returned no GOES-West GeoColor timestamps.")
        return None, None

    n = 2 ** zoom
    total = n * n
    for ts in times[:4]:
        tsS = str(ts)
        base = (f"{SLIDER_BASE}/imagery/{tsS[0:4]}/{tsS[4:6]}/{tsS[6:8]}/"
                f"{SLIDER_SAT}---full_disk/geocolor/{tsS}/{zoom:02d}")
        tiles, tile_px, ok = {}, None, 0
        for ty in range(n):
            for tx in range(n):
                url = f"{base}/{ty:03d}_{tx:03d}.png"
                try:
                    r = sess.get(url, timeout=timeout)
                    if r.status_code == 200 and r.headers.get('Content-Type', '').startswith('image'):
                        im = PILImage.open(BytesIO(r.content)).convert('RGB')
                        tiles[(ty, tx)] = im
                        tile_px = im.size[0]
                        ok += 1
                except Exception:
                    pass
        if tile_px and ok >= 0.9 * total:
            canvas = PILImage.new('RGB', (n * tile_px, n * tile_px), (0, 0, 0))
            for (ty, tx), im in tiles.items():
                canvas.paste(im, (tx * tile_px, ty * tile_px))
            print(f"[DEBUG] GOES GeoColor {tsS} z{zoom}: stitched {ok}/{total} tiles "
                  f"({n * tile_px}px disk).")
            _sat_dt = _dtg_to_dt(tsS[6:12]) if len(tsS) >= 12 else None
            return np.asarray(canvas), _sat_dt
        print(f"[DEBUG] GeoColor timeslot {tsS}: only {ok}/{total} tiles ready; trying older.")
    print("[DEBUG] No complete GOES GeoColor tile set found in recent timeslots.")
    return None, None


# --- GOES-WEST + GOES-EAST IR COMPOSITE via sat.py (preferred background) ---
# Neither bird images this basin alone. GOES-West's 137W nadir sits mid-basin but
# degrades to ~67° off-nadir at the Central American coast -- which is exactly
# where EPac genesis happens -- while GOES-East is at nadir there but drops past
# its limb west of ~156W. sat.py's composite (seam at the sub-lon midpoint, -106)
# hands each half to its better bird, which is what lets this map span the
# dateline to the Americas.
COMPOSITE_IR_TTL_MIN = 20   # reuse a fetched grid this long (GOES FD cadence is 10 min)


def fetch_composite_ir(extent, timeout=420):
    """GOES-West + GOES-East blended Ch14 IR (°C) over `extent`, reusing sat.py's
    composite. NOTE: the cyclone products now background on single-bird GOES-West
    IR (fetch_goes_west_ir); this composite is retained because the outlook/shear
    maps still build the same grid and share its cache key.
    Returns (lon_1d, lat_1d, ir_degC_2d, valid_dt_or_None) with lat
    ascending (imshow origin='lower'), or None -> caller falls back to CIRA
    GeoColor. Only bails on a degenerate/antimeridian-crossing window (the
    composite target grid is a plain -180..180 arange and cannot wrap).

    Both birds are GOES on public S3, so -- unlike the Atlantic twin -- there is
    no EUMETSAT credential gate, no Data Tailor 403 throttle memo, and no
    "all-GOES east of the seam" bail-out. Those exist only because the Atlantic
    composite's eastern half is Meteosat, and porting them here would have left
    the composite permanently disabled on a box with no EUMETSAT creds. It just
    fetches: ~16 s cold for the full basin.

    Runs sat.build_composite_grid in a SUBPROCESS on purpose (same rationale as
    weather_maps.fetch_composite_wv): this process imports netCDF4, sat.py reads
    S3 with the h5netcdf/h5py engine, and the two bundle different libhdf5 copies
    -- mixing them in one process corrupts HDF5 state ("H5DSget_num_scales").

    Grid cache: the blended grid is deterministic per (extent, satellite slot), so
    it's persisted as an .npz in the temp dir keyed by the extent and reused while
    younger than COMPOSITE_IR_TTL_MIN. A hit skips the subprocess (2 S3 fetches +
    2 resamples + blend) entirely. The key is kept in sync with
    tropical_outlook_epac.py so the outlook and the storm products share one
    cached grid per satellite slot.
    """
    import sys as _sys, time as _time, subprocess, json, hashlib
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    if lon0 < -180.0 or lon1 > 180.0 or lon1 <= lon0:
        return None

    # Pad the FETCH window: cartopy pads the VIEW out to the axes box's aspect,
    # and (unlike the full-disk GeoColor image) this grid covers only what was
    # asked for -- without margin, aspect padding exposes bare ocean-color strips
    # at the frame edges. Padding is applied after the gates and before the cache
    # key (so every caller with the same base extent shares one cached grid).
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-70.0, lat0 - _PAD), min(70.0, lat1 + _PAD)

    def _ts_dt(s):
        for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC"):
            try:
                return datetime.strptime(str(s), fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    temp_dir = tempfile.gettempdir()
    # NB: no fb_comp_ir_throttled memo read here -- that marker means "EUMETSAT
    # 403'd", which says nothing about GOES on S3. Honouring it would disable this
    # basin's composite because of an unrelated Atlantic throttle.
    _key = hashlib.sha1(f"ir14|composite_epac|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
                        .encode()).hexdigest()[:12]
    cache_path = os.path.join(temp_dir, f"fb_comp_ir_{_key}.npz")
    try:
        if os.path.exists(cache_path) and (_time.time() - os.path.getmtime(cache_path)
                                           < COMPOSITE_IR_TTL_MIN * 60):
            d = np.load(cache_path)
            res = (d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), _ts_dt(str(d['ts'])))
            d.close()
            print(f"[DEBUG] Composite IR: grid cache hit ({os.path.basename(cache_path)}).")
            return res
    except Exception as e:
        print(f"[DEBUG] Composite IR: unreadable grid cache ({e}); refetching.")

    # wts = bird1's stamp = the WEST-of-seam bird = GOES-West for this sector. The
    # pair order is the inverse of the Atlantic sectors' (where bird1 is GOES-East),
    # so this stamp is West's time, not East's.
    prog = (
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2];"
        "lon, lat, ir, chn, wts, ets, e = sat.build_composite_grid(14, 'composite_epac', extent=ext);"
        "np.savez_compressed(out, lon=lon, lat=lat, ir=ir.astype(np.float32), ts=np.array(str(wts)))"
    )
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        proj_dir = os.path.dirname(os.path.abspath(__file__))
        print("[DEBUG] Composite IR: building GOES-West + GOES-East grid (isolated subprocess)...")
        r = subprocess.run([_sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path],
                           cwd=proj_dir, timeout=timeout, capture_output=True, text=True)
        if r.returncode != 0:
            # Last non-empty stderr line: a fixed tail slice starts mid-traceback on
            # 3.12's caret lines and reads as garbage.
            _tail = [ln for ln in (r.stderr or '').strip().splitlines() if ln.strip()]
            print(f"[DEBUG] Composite IR subprocess failed: {_tail[-1] if _tail else 'no stderr'}")
            return None
        d = np.load(out_path)
        lon, lat, ir, ts = d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), str(d['ts'])
        d.close()
        try:
            os.replace(out_path, cache_path)
            out_path = None
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_comp_ir_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        print(f"[DEBUG] Composite IR fetched (valid {ts}).")
        return lon, lat, ir, _ts_dt(ts)
    except Exception as e:
        print(f"[DEBUG] Composite IR fetch failed: {e}")
        return None
    finally:
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass


# --- GOES-WEST IR (single bird, NOT the composite) --------------------------
# The cyclone products background on single-bird GOES-West Ch14 longwave IR
# (11.2 µm) rather than the two-bird GOES-West+East IR composite. This basin
# lives under GOES-West's disk (137W nadir sits mid-EPac), so ONE bird covers it:
# no GOES-East half, no seam, no blend. The eastern edge toward Central America
# turns oblique (that is the coverage the composite bought with GOES-East), an
# accepted trade for a single clean GOES-West field basin-wide. CPac storms
# (CP##, folded into this basin) sit well within the GOES-West disk too.
GW_IR_GRID_TTL_MIN = 20   # reuse a fetched grid this long (GOES FD cadence is 10 min)
GW_IR_CHANNEL = '14'      # ABI Ch14 = clean longwave IR window (11.2 µm)


def fetch_goes_west_ir(extent, timeout=300):
    """Latest GOES-West (GOES-18) Ch14 IR brightness temperature (°C) over `extent`,
    resampled to a plain lon/lat grid. Returns
    (lon_1d, lat_1d, ir_degC_2d, valid_dt_or_None) with lat ascending (imshow
    origin='lower'), or None -> caller falls back to CIRA GeoColor. Bails on a
    degenerate/antimeridian-crossing window (the target grid is a plain -180..180
    arange and cannot wrap; a re-centred window keeps GeoColor).

    Single-bird by design: reuses sat.py's per-side fetch + geostationary->lonlat
    resample (sat._composite_fetch_side / _resample_geos_to_lonlat) for JUST
    GOES-West -- no second bird, no seam gain, no EUMETSAT. GOES on public S3, so
    there is no credential gate and no throttle memo. ~10 s cold for the basin.

    Runs in a SUBPROCESS for the same reason as fetch_composite_ir: this process
    imports netCDF4 while sat.py reads S3 with h5netcdf/h5py, and the two bundle
    different libhdf5 copies -- mixing them in one process corrupts HDF5 state.

    Grid cache: deterministic per (extent, satellite slot), persisted as an .npz in
    the temp dir and reused while younger than GW_IR_GRID_TTL_MIN. Its own key
    namespace (ir14|goes_west) so it never collides with the composite-IR cache the
    outlook/shear maps still write."""
    import sys as _sys, time as _time, subprocess, json, hashlib
    lon0, lon1, lat0, lat1 = (float(v) for v in extent)
    if lon0 < -180.0 or lon1 > 180.0 or lon1 <= lon0:
        return None

    # Pad the FETCH window (cartopy pads the VIEW to the axes aspect; without margin
    # that exposes bare ocean-color strips at the frame edges). Applied before the
    # cache key so every caller with the same base extent shares one grid. Matches
    # the composite's _PAD so the two backgrounds frame identically.
    _PAD = 4.0
    lon0, lon1 = max(-180.0, lon0 - _PAD), min(180.0, lon1 + _PAD)
    lat0, lat1 = max(-70.0, lat0 - _PAD), min(70.0, lat1 + _PAD)
    _RES = 0.05          # match composite_epac's grid resolution

    def _ts_dt(s):
        for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC"):
            try:
                return datetime.strptime(str(s), fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    temp_dir = tempfile.gettempdir()
    _key = hashlib.sha1(f"ir14|goes_west|{lon0:.2f},{lon1:.2f},{lat0:.2f},{lat1:.2f}"
                        .encode()).hexdigest()[:12]
    cache_path = os.path.join(temp_dir, f"fb_gw_ir_{_key}.npz")
    try:
        if os.path.exists(cache_path) and (_time.time() - os.path.getmtime(cache_path)
                                           < GW_IR_GRID_TTL_MIN * 60):
            d = np.load(cache_path)
            res = (d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), _ts_dt(str(d['ts'])))
            d.close()
            print(f"[DEBUG] GOES-West IR: grid cache hit ({os.path.basename(cache_path)}).")
            return res
    except Exception as e:
        print(f"[DEBUG] GOES-West IR: unreadable grid cache ({e}); refetching.")

    # Single GOES-West full-disk Ch14 slice -> resample to the lon/lat target grid.
    # skip=3 matches the composite's full-disk decimation for a >6 (emissive) band.
    prog = (
        "import sys, json, logging; logging.disable(logging.CRITICAL);"
        "import numpy as np, sat;"
        "ext = json.loads(sys.argv[1]); out = sys.argv[2];"
        "lon0, lon1, lat0, lat1 = ext;"
        f"x, y, proj, val, ts, chn = sat._composite_fetch_side('18', 'noaa-goes18', '{GW_IR_CHANNEL}',"
        " 'FullDisk', ext, 0, 3);"
        f"tlon = np.arange(lon0, lon1, {_RES}); tlat = np.arange(lat0, lat1, {_RES});"
        "ir = sat._resample_geos_to_lonlat(x, y, val, proj, tlon, tlat);"
        "np.savez_compressed(out, lon=tlon, lat=tlat, ir=ir.astype(np.float32), ts=np.array(str(ts)))"
    )
    out_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.npz', delete=False) as tf:
            out_path = tf.name
        proj_dir = os.path.dirname(os.path.abspath(__file__))
        print("[DEBUG] GOES-West IR: building single-bird Ch14 grid (isolated subprocess)...")
        r = subprocess.run([_sys.executable, '-c', prog,
                            json.dumps([lon0, lon1, lat0, lat1]), out_path],
                           cwd=proj_dir, timeout=timeout, capture_output=True, text=True)
        if r.returncode != 0:
            _tail = [ln for ln in (r.stderr or '').strip().splitlines() if ln.strip()]
            print(f"[DEBUG] GOES-West IR subprocess failed: {_tail[-1] if _tail else 'no stderr'}")
            return None
        d = np.load(out_path)
        lon, lat, ir, ts = d['lon'].copy(), d['lat'].copy(), d['ir'].copy(), str(d['ts'])
        d.close()
        try:
            os.replace(out_path, cache_path)
            out_path = None
            _now = _time.time()
            for _fn in os.listdir(temp_dir):
                if _fn.startswith("fb_gw_ir_") and _fn.endswith(".npz"):
                    _p = os.path.join(temp_dir, _fn)
                    if _now - os.path.getmtime(_p) > 6 * 3600:
                        os.remove(_p)
        except OSError:
            pass
        print(f"[DEBUG] GOES-West IR fetched (valid {ts}).")
        return lon, lat, ir, _ts_dt(ts)
    except Exception as e:
        print(f"[DEBUG] GOES-West IR fetch failed: {e}")
        return None
    finally:
        if out_path and os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass


def haversine(lat1, lon1, lat2, lon2):
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return (R * c) / 1.852

def calculate_bearing_and_speed(lat1, lon1, lat2, lon2, hours=6):
    if np.isnan(lat1) or np.isnan(lat2): return 0, 0
    dLon = math.radians(lon2 - lon1)
    y = math.sin(dLon) * math.cos(math.radians(lat2))
    x = math.cos(math.radians(lat1)) * math.sin(math.radians(lat2)) - \
        math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dLon)
    bearing = (math.degrees(math.atan2(y, x)) + 360) % 360
    dist_nm = haversine(lat1, lon1, lat2, lon2)
    speed_kt = dist_nm / hours if hours > 0 else 0
    return bearing, speed_kt

def get_category_color(vmax_kt):
    if vmax_kt < 34: return '#00BFFF', '^' 
    elif vmax_kt < 64: return '#00FA9A', 'o' 
    elif vmax_kt < 83: return '#FFD700', 'o' 
    elif vmax_kt < 96: return '#FFA500', 'o' 
    elif vmax_kt < 113: return '#FF4500', 'o' 
    elif vmax_kt < 137: return '#DA70D6', 'o'   # Cat 4 (113-136 kt)
    else: return '#000000', 'o'                 # Cat 5 (>= 137 kt) -- black fill, white number

def get_category_text_color(vmax_kt):
    """Contrast color for the category number drawn INSIDE the marker. Cat 5 markers
    are filled black, so their number is white; every lighter category keeps a black
    number against its bright fill."""
    return 'white' if vmax_kt >= 137 else 'black'

def estimate_wind_radii(V_th_kt, vmax_kt, mslp_mb, lat_deg, motion_dir_deg, motion_speed_kt):
    """Per-quadrant radius (nm) of the V_th-kt wind: NE, SE, SW, NW. Solves a Holland-style
    symmetric radius, then applies the storm-motion asymmetry PER QUADRANT by subtracting the
    motion component from the threshold — so the right-of-track quadrant runs much longer than
    the left (the lopsided 'pac-man' shape) and the radius scales freely with intensity (NO
    fixed cap: a 125-kt point is much larger than a 45-kt one). This is the original FrostByte
    logic — the intensity-scaling and asymmetry the earlier smoothed/capped rewrite lost."""
    V_th_ms = V_th_kt * 0.514444
    vmax_ms = vmax_kt * 0.514444
    rho = 1.15
    Pn_mb = 1010.0
    # No closed radius for a wind stronger than the storm's own peak.
    if (not np.isfinite(vmax_kt)) or vmax_kt <= V_th_kt:
        return [0.0, 0.0, 0.0, 0.0]
    if np.isnan(mslp_mb) or mslp_mb >= Pn_mb or mslp_mb <= 0:
        deltaP_mb = (vmax_ms ** 2 * rho * np.e) / 100.0
        mslp_mb = Pn_mb - deltaP_mb
    deltaP_mb = Pn_mb - mslp_mb
    # Consistency guard: the wind field is sized from vmax, but a supplied MSLP that is too
    # shallow for that vmax forces the Holland B (below) to saturate at its 2.5 cap, so the
    # modeled peak wind falls short of vmax and the 50/64-kt radii collapse to a thin ring
    # (or vanish). This only bites the INITIAL fix -- the sole point given a real analyzed
    # MSLP; forecast points carry MSLP=0 and already derive deltaP from vmax. If the supplied
    # deltaP is below the floor that keeps B at/under the cap, fall back to the same
    # vmax-consistent deltaP the missing-MSLP branch uses, so the initial point matches the
    # forecast wedges. Genuinely deep storms clear the floor and pass through untouched.
    B_MAX = 2.5  # must match the upper clip on B below
    deltaP_floor_mb = (vmax_ms ** 2 * rho * np.e) / B_MAX / 100.0
    if deltaP_mb < deltaP_floor_mb:
        deltaP_mb = (vmax_ms ** 2 * rho * np.e) / 100.0
    deltaP_Pa = deltaP_mb * 100.0
    f = 2 * 7.292e-5 * np.sin(np.deg2rad(abs(lat_deg)))

    deltaP_mb_safe = max(deltaP_mb, 1.0)
    rmw_km = np.exp(2.635 - 0.00005086 * deltaP_mb_safe ** 2 + 0.0394899 * abs(lat_deg))
    rmw_nm = float(np.clip(rmw_km / 1.852, 5.0, 200.0))
    rmw_m = rmw_nm * 1.852 * 1000.0
    B = np.clip((vmax_ms ** 2 * rho * np.e) / deltaP_Pa, 0.8, 2.5)

    def dP_dr(r):
        if r <= 0: return 0.0
        A = (rmw_m / r) ** B
        return deltaP_Pa * (B / r) * A * np.exp(-A)

    def V_sym_ms(r):
        if r <= 0: return 0.0
        term1 = (r * dP_dr(r)) / rho
        term2 = (f * r / 2) ** 2
        return - (f * r / 2) + np.sqrt(max(term1 + term2, 0.0))

    # Per-quadrant: subtract the storm-motion component from the threshold. Right-of-motion
    # quadrant -> lower effective threshold -> larger radius; left -> higher -> smaller.
    quad_azims = [45, 135, 225, 315]   # NE, SE, SW, NW
    has_motion = (motion_dir_deg is not None) and (motion_speed_kt is not None) and (motion_speed_kt > 0)
    motion_speed_ms = motion_speed_kt * 0.514444 if has_motion else 0.0

    quad_radii_nm = []
    for azim_deg in quad_azims:
        asym_ms = motion_speed_ms * np.sin(np.deg2rad(azim_deg - motion_dir_deg)) if has_motion else 0.0
        V_th_eff_ms = V_th_ms - asym_ms
        if V_th_eff_ms <= 0:
            r_nm = 300.0
        else:
            try:
                r_sol_m = brentq(lambda r: V_sym_ms(r) - V_th_eff_ms, rmw_m * 1.01, 2000e3, rtol=1e-4)
                r_nm = (r_sol_m / 1000.0) / 1.852
            except ValueError:
                r_nm = 0.0
        quad_radii_nm.append(max(r_nm, 0.0))
    return quad_radii_nm

def estimate_wind_radii_climo(V_th_kt, vmax_kt, mslp_mb, lat_deg, motion_dir_deg, motion_speed_kt):
    """Climatological first-guess quadrant wind radii (nm; NE, SE, SW, NW).

    A modified-Rankine wind profile V(r) = Vmax*(Rmw/r)^x anchored on the Knaff et al. (2016)
    climatological radius-of-maximum-wind, with a wavenumber-1 storm-motion asymmetry laid on
    top. This is the class of statistical model NHC/JTWC first-guess a wind field with before
    aircraft/scatterometer fixes exist. It is the fallback used ONLY where the multi-model
    radii consensus (real HAFS/HWRF/HMON/COAMPS-TC radii) leaves a tau/threshold empty.

    Chosen over the Holland gradient-wind solver (estimate_wind_radii, still used to size the
    cone swath) because that solver's B saturates when only vmax is known and collapses the
    50/64-kt rings to a thin sliver -- exactly the void this fills. Like the Holland version it
    keeps FREE intensity scaling (no radius cap) and runs longer to the right of motion.

    mslp_mb is accepted for a drop-in signature match with estimate_wind_radii but unused: the
    climatology is keyed on vmax + latitude, which is all a consensus point reliably carries."""
    if (not np.isfinite(vmax_kt)) or vmax_kt <= V_th_kt:
        return [0.0, 0.0, 0.0, 0.0]
    V_th_kt = float(V_th_kt)
    lat = abs(float(lat_deg)) if np.isfinite(lat_deg) else 15.0
    # Knaff et al. (2016) climatological RMW (km) from vmax (kt) and latitude, clipped to a
    # sane 6-150 nm so a degenerate fit at the extremes can't produce a zero/huge eye.
    rmw_km = (218.3784 - 1.2014 * vmax_kt + (vmax_kt / 10.9844) ** 2
              - (vmax_kt / 35.3052) ** 3 - 145.509 * np.cos(np.deg2rad(lat)))
    rmw_nm = float(np.clip(rmw_km / 1.852, 6.0, 150.0))
    x = 0.5   # canonical modified-Rankine outer-wind decay exponent
    # Symmetric radius where the mean wind falls to the threshold: r = Rmw*(Vmax/Vth)^(1/x).
    r_sym_nm = rmw_nm * (vmax_kt / V_th_kt) ** (1.0 / x)
    has_motion = (motion_dir_deg is not None) and (motion_speed_kt is not None) and (motion_speed_kt > 0)
    # ~0.6 of the translation speed projects onto the surface wind (Schwerdt-style), added
    # vectorially -> largest to the RIGHT of motion, smallest to the left.
    asym_kt = 0.6 * float(motion_speed_kt) if has_motion else 0.0
    quad_azims = [45, 135, 225, 315]   # NE, SE, SW, NW
    out = []
    for az in quad_azims:
        shift = asym_kt * np.sin(np.deg2rad(az - motion_dir_deg)) if has_motion else 0.0
        V_eff = V_th_kt - shift
        if V_eff <= 1.0:
            r_nm = r_sym_nm * 1.6
        else:
            r_nm = rmw_nm * (vmax_kt / V_eff) ** (1.0 / x)
        out.append(max(float(r_nm), 0.0))
    return out

def _nest_quads(outer, inner):
    """Clamp an inner (stronger-wind) quad-radius list so it never exceeds the outer
    (weaker-wind) one, per quadrant. Physically R64 <= R50 <= R34; the multi-model radii
    consensus can mix a model-mean outer radius with a climatological inner one (or vice
    versa) at a given point, which would otherwise draw a stronger-wind ring poking OUTSIDE a
    weaker-wind ring. No-ops on None/empty (plot_wind_field then skips it)."""
    if not inner or not outer:
        return inner
    return [min(float(i), float(o)) if (o and o > 0) else float(i)
            for i, o in zip(inner, outer)]

def _wind_field_outline(center_lon, center_lat, quad_radii):
    """The hard-quadrant 'pac-man' outline (NE/SE/SW/NW each at its own radius) as closed
    lon/lat arrays. Split out of plot_wind_field so the dimming pass can rebuild geometry."""
    angles = np.linspace(0, 360, 361)
    lons, lats = [], []
    for angle in angles:
        quad = int(angle // 90) % 4
        rad = quad_radii[quad]
        dlat = (rad / 60.0) * np.cos(np.deg2rad(angle))
        dlon = (rad / 60.0) * np.sin(np.deg2rad(angle)) / np.cos(np.deg2rad(center_lat))
        lons.append(center_lon + dlon)
        lats.append(center_lat + dlat)
    lons.append(lons[0]); lats.append(lats[0])
    return lons, lats

def plot_wind_field(ax, center_lon, center_lat, quad_radii, color, label=None, alpha=0.4, transform=ccrs.PlateCarree(), zorder=4.7):
    """DEFERRED registration: stores the wedge outline on the axes; flush_wind_fields(ax)
    then draws the whole set with SAME-COLOR intersection dimming -- any segment of a ring
    that lies INSIDE a sibling ring of the same color renders as a dim (alpha) version of
    itself, so where rings pile up point-on-point only the outer union edge stays bright.
    (The old fill-alpha argument is accepted but intentionally unused.)"""
    if not quad_radii or all(r == 0 for r in quad_radii): return
    ring_lons, ring_lats = _wind_field_outline(center_lon, center_lat, quad_radii)
    reg = getattr(ax, '_fb_wedges', None)
    if reg is None:
        reg = []
        ax._fb_wedges = reg
    reg.append({'lons': ring_lons, 'lats': ring_lats, 'color': color,
                'transform': transform, 'zorder': zorder, 'label': label})

def flush_wind_fields(ax, dim_alpha=0.30):
    """Draw every registered wedge. Rings are grouped BY COLOR (34/50/64-kt families); for
    each ring, the parts of its boundary inside the union of its same-color siblings draw
    as the color alone at dim_alpha (no black core), while the parts outside keep the full
    bright black-core + color-wrap ring style. Falls back to plain full-bright rings if
    shapely is unavailable or the geometry misbehaves. Idempotent: clears the registry."""
    reg = getattr(ax, '_fb_wedges', None)
    if not reg:
        return
    ax._fb_wedges = []
    by_color = {}
    for w in reg:
        by_color.setdefault(w['color'], []).append(w)
    try:
        from shapely.geometry import Polygon as _SPoly, LineString as _SLine
        from shapely.ops import unary_union as _sunion
        _shp_ok = True
    except Exception:
        _shp_ok = False

    def _bright(xs, ys, w):
        ax.plot(xs, ys, color='black', linewidth=1.6,
                path_effects=[pe.withStroke(linewidth=4.0, foreground=w['color']), pe.Normal()],
                transform=w['transform'], clip_on=True, zorder=w['zorder'] + 0.1,
                label=w.pop('label', None), solid_capstyle='round')

    for color, ws in by_color.items():
        polys = [None] * len(ws)
        if _shp_ok and len(ws) > 1:
            for i, w in enumerate(ws):
                try:
                    _p = _SPoly(zip(w['lons'], w['lats'])).buffer(0)
                    polys[i] = _p if not _p.is_empty else None
                except Exception:
                    polys[i] = None
        for i, w in enumerate(ws):
            _done = False
            others = [p for j, p in enumerate(polys) if j != i and p is not None]
            if others and polys[i] is not None:
                try:
                    U = _sunion(others)
                    line = _SLine(list(zip(w['lons'], w['lats'])))
                    for part, is_dim in ((line.difference(U), False), (line.intersection(U), True)):
                        for g in getattr(part, 'geoms', [part]):
                            if g.is_empty or g.geom_type != 'LineString' or len(g.coords) < 2:
                                continue
                            xs, ys = zip(*g.coords)
                            if is_dim:
                                ax.plot(xs, ys, color=color, alpha=dim_alpha, linewidth=2.0,
                                        transform=w['transform'], clip_on=True,
                                        zorder=w['zorder'], solid_capstyle='round')
                            else:
                                _bright(xs, ys, w)
                    _done = True
                except Exception:
                    _done = False
            if not _done:
                _bright(w['lons'], w['lats'], w)

def _last_finite(seq):
    """Return the last finite value in a Tropycal track array. Realtime feeds often carry
    a NaN placeholder at the newest synoptic slot, so a bare [-1] can hand back NaN even
    when a valid fix sits one row back. Scalars pass through; None/all-NaN inputs -> None.
    (Same helper the outlook script uses, so both tools read intensity the same way.)"""
    if seq is None:
        return None
    if not isinstance(seq, (list, tuple, np.ndarray)):
        try:
            return seq if (isinstance(seq, str) or np.isfinite(seq)) else None
        except TypeError:
            return seq
    for v in reversed(list(seq)):
        if v is None:
            continue
        try:
            if np.isfinite(v):
                return v
        except TypeError:
            return v
    return None


def parse_nhc_tcm_text(text):
    """Parse an NHC Forecast/Advisory (TCM, the MIATCMxxN product) into an
    official-forecast dict, or None.

    Handles NHC's real block layout: an hour-0 block
        'HURRICANE CENTER LOCATED NEAR 40.0N  59.7W AT 22/2100Z'
        'ESTIMATED MINIMUM CENTRAL PRESSURE  968 MB'
        'MAX SUSTAINED WINDS  80 KT WITH GUSTS  95 KT.'
        '64 KT....... 40NE  40SE  30SW  40NW.'  (+ 50/34 KT and '4 M SEAS....' lines)
    followed by forecast blocks
        'FORECAST VALID 23/1800Z 43.9N  50.0W...POST-TROP/EXTRATROP'
        'MAX WIND  70 KT...GUSTS  85 KT.'  (+ radii lines)
    and long-range 'OUTLOOK VALID' blocks. Positions are signed (W negative).
    'REPEAT...CENTER LOCATED' echo lines re-select the hour-0 block harmlessly.
    Dissipated/absorbed outlook points carry no position and are skipped.
    This is the universal NHC fallback: a TCM exists for every active NHC storm
    (including Potential Tropical Cyclones), whereas the a-deck OFCL rows can lag."""
    if not text or 'FORECAST/ADVISORY' not in text.upper():
        return None
    up = text.upper()
    ctr_re  = re.compile(r'CENTER\s+(?:WAS\s+)?LOCATED\s+NEAR\s+(\d+(?:\.\d+)?)\s*([NS])\s+'
                         r'(\d+(?:\.\d+)?)\s*([EW])\s+AT\s+(\d{2})/(\d{4})Z')
    fc_re   = re.compile(r'(?:FORECAST|OUTLOOK)\s+VALID\s+(\d{2})/(\d{4})Z\s+'
                         r'(\d+(?:\.\d+)?)\s*([NS])\s+(\d+(?:\.\d+)?)\s*([EW])')
    wind0_re = re.compile(r'MAX\s+SUSTAINED\s+WINDS\s+(\d+)\s*KT')
    windf_re = re.compile(r'MAX\s+WIND\s+(\d+)\s*KT')
    rad_re  = re.compile(r'^\s*(34|50|64)\s*KT\.*\s*(\d+)NE\s+(\d+)SE\s+(\d+)SW\s+(\d+)NW')
    # Seas line: NHC now writes the same 12-ft threshold metrically ('4 M SEAS....'),
    # with the legacy '12 FT SEAS..' still turning up on older/archived advisories.
    seas_re = re.compile(r'^\s*(?:12\s*FT|4\s*M)\s+SEAS\.*\s*(\d+)NE\s+(\d+)SE\s+'
                         r'(\d+)SW\s+(\d+)NW')
    mslp_re = re.compile(r'MINIMUM\s+CENTRAL\s+PRESSURE\s+(\d+)\s*MB')

    # Header: classification + name + advisory number, and the issuance timestamp.
    cls = name = None; adv_nr = None
    mh = re.search(r'(TROPICAL DEPRESSION|TROPICAL STORM|HURRICANE|SUBTROPICAL DEPRESSION|'
                   r'SUBTROPICAL STORM|POTENTIAL TROPICAL CYCLONE|POST-TROPICAL CYCLONE|'
                   r'REMNANTS OF)\s+([A-Z0-9\- ]+?)\s+(?:SPECIAL\s+)?FORECAST/ADVISORY'
                   r'\s+NUMBER\s+(\d+)', up)
    if mh:
        cls, name, adv_nr = mh.group(1), mh.group(2).strip(), int(mh.group(3))
    diss = None
    md = re.search(r'(\d{4})\s+UTC\s+[A-Z]{3}\s+([A-Z]{3})\s+(\d{1,2})\s+(\d{4})', up)
    if md:
        try:
            diss = datetime.strptime(f"{md.group(4)} {md.group(2)} {int(md.group(3)):02d} "
                                     f"{md.group(1)}", '%Y %b %d %H%M').replace(tzinfo=timezone.utc)
        except ValueError:
            pass

    def _near(dd, hhmm, ref):
        """DD/HHMMZ -> full UTC datetime nearest ref (month/year rollover-safe)."""
        for mo_off in (0, 1, -1):
            yr, mo = ref.year, ref.month + mo_off
            if mo < 1: mo += 12; yr -= 1
            elif mo > 12: mo -= 12; yr += 1
            try:
                cand = datetime(yr, mo, dd, hhmm // 100, hhmm % 100, tzinfo=timezone.utc)
            except ValueError:
                continue
            if abs((cand - ref).days) <= 12:
                return cand
        return None

    ref = diss or datetime.now(timezone.utc)
    pts, radii, seas12 = {}, {}, None
    init_dt, cur, mslp0 = None, None, None
    for line in up.splitlines():
        mc = ctr_re.search(line)
        if mc:
            # hour-0 analysis (the 'REPEAT...' echo and the 'AT xx/xxxxZ CENTER WAS LOCATED'
            # history line both re-match; only the FIRST fix sets init/position).
            if init_dt is None:
                la = float(mc.group(1)) * (1 if mc.group(2) == 'N' else -1)
                lo = float(mc.group(3)) * (1 if mc.group(4) == 'E' else -1)
                init_dt = _near(int(mc.group(5)), int(mc.group(6)), ref) or ref
                pts[0] = [la, lo, None]
            cur = 0
            continue
        mf = fc_re.search(line)
        if mf:
            vt = _near(int(mf.group(1)), int(mf.group(2)), init_dt or ref)
            if vt is None or init_dt is None:
                cur = None
                continue
            fh = round((vt - init_dt).total_seconds() / 3600.0)
            if fh <= 0:
                cur = None
                continue
            la = float(mf.group(3)) * (1 if mf.group(4) == 'N' else -1)
            lo = float(mf.group(5)) * (1 if mf.group(6) == 'E' else -1)
            pts[int(fh)] = [la, lo, None]
            cur = int(fh)
            continue
        if cur is not None:
            mw = wind0_re.search(line) if cur == 0 else windf_re.search(line)
            if mw and pts.get(cur) is not None and pts[cur][2] is None:
                pts[cur][2] = float(mw.group(1))
                continue
            mr = rad_re.search(line)
            if mr:
                radii.setdefault(cur, {})[int(mr.group(1))] = [float(mr.group(2)), float(mr.group(3)),
                                                               float(mr.group(4)), float(mr.group(5))]
                continue
            ms = seas_re.search(line)
            if ms and cur == 0:
                seas12 = [float(ms.group(1)), float(ms.group(2)), float(ms.group(3)), float(ms.group(4))]
                continue
        if mslp0 is None:
            mp = mslp_re.search(line)
            if mp:
                mslp0 = float(mp.group(1))

    valid = sorted((f, v) for f, v in pts.items() if v[0] is not None and v[1] is not None)
    if len(valid) < 2:
        return None
    fhr  = np.array([f for f, _ in valid], dtype=float)
    lat  = np.array([v[0] for _, v in valid], dtype=float)
    lon  = np.array([v[1] for _, v in valid], dtype=float)
    vmax = np.array([(v[2] if v[2] is not None else np.nan) for _, v in valid], dtype=float)
    mslp = np.full(len(fhr), np.nan)
    if mslp0 is not None and fhr[0] == 0:
        mslp[0] = mslp0
    # Clean radii: keep only thresholds with a real (>0) value somewhere.
    radii_out = {}
    for tau, thr_map in radii.items():
        clean = {thr: qq for thr, qq in thr_map.items() if any(q > 0 for q in qq)}
        if clean:
            radii_out[int(tau)] = clean
    return {'lat': lat, 'lon': lon, 'fhr': fhr, 'vmax': vmax, 'mslp': mslp,
            'init': (init_dt or ref), 'disseminated': diss, 'radii': radii_out,
            'seas12': seas12, 'wave_ft': None, 'adv_nr': adv_nr,
            'name': (name.title() if name else None), 'cls': cls, 'source': 'tcm'}


def ofcl_atcf_from_tcm(tcm_text, storm_id, expected_cycle):
    """Synthesize a-deck OFCL rows (list of ATCF lines) for the current advisory's
    cycle from the NHC Forecast/Advisory (TCM) text, or None.

    CYCLE-RECONCILE FALLBACK: the TCM ships in the SAME issuance package as the
    public advisory, so the instant a TCP exists its official forecast exists too --
    only the aid_public a-deck mirror lags, sometimes well past the retry window
    (observed 10+ min on AL022026 adv #10). Splicing these rows into the raw deck
    lets the whole pipeline "catch up" in one place: track extraction, the OFCL
    radii harvest, the KMZ cone-coverage gate and the header all advance to the
    current advisory together, instead of the guard pinning the chart to the
    previous cycle with a self-drawn envelope.

    Rows mirror NHC's real OFCL block: tau 0 = the synoptic fix (the TCM's
    'AT DD/HHMMZ CENTER WAS LOCATED' history line), tau ~3 = the advisory-time
    fix, then the FORECAST/OUTLOOK taus -- one row per 34/50/64-kt threshold where
    the TCM carries radii (NEQ quadrant order), a single bare row elsewhere. The
    current-fix radii are written at BOTH tau 0 and the advisory tau, exactly as
    NHC writes them, so hour-0 wedge lookups (radii[thr][0]) keep resolving.
    Returns None when the TCM slot is still serving an older advisory (its own
    driving cycle is compared against `expected_cycle`) or parses thin."""
    parsed = parse_nhc_tcm_text(tcm_text) if tcm_text else None
    if parsed is None or len(parsed.get('fhr', [])) < 2:
        return None
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', str(storm_id or ''))
    if m is None:
        return None
    init_dt = parsed.get('init')
    if init_dt is None:
        return None
    # The TCM's own driving cycle, via the same time-3h synoptic floor the TCP-side
    # oracle uses -- a NEWER advisory than expected is fine (rows are emitted for the
    # TCM's cycle and still satisfy the freshness check); an older one is the stale
    # slot of a previous/killed advisory and is rejected.
    tcm_cycle = synoptic_floor(init_dt - timedelta(hours=3))
    if tcm_cycle < expected_cycle:
        return None
    init_off_h = int(round((init_dt - tcm_cycle).total_seconds() / 3600.0))
    if not (0 <= init_off_h <= 9):
        return None

    def _near_dt(dd, hhmm, ref):
        for mo_off in (0, 1, -1):
            yr, mo = ref.year, ref.month + mo_off
            if mo < 1: mo += 12; yr -= 1
            elif mo > 12: mo -= 12; yr += 1
            try:
                cand = datetime(yr, mo, dd, hhmm // 100, hhmm % 100, tzinfo=timezone.utc)
            except ValueError:
                continue
            if abs((cand - ref).days) <= 12:
                return cand
        return None

    vmax0 = parsed['vmax'][0] if np.isfinite(parsed['vmax'][0]) else 0.0
    mslp0 = parsed['mslp'][0] if np.isfinite(parsed['mslp'][0]) else 0.0
    radii = parsed.get('radii') or {}
    pts = []   # (tau, lat, lon, vmax_kt, mslp_mb, radii_map_or_None)
    # Synoptic tau-0 fix from the history line (only when it lands exactly on the cycle).
    if init_off_h > 0:
        mh = re.search(r'AT\s+(\d{2})/(\d{4})Z\s+CENTER\s+WAS\s+LOCATED\s+NEAR\s+'
                       r'(\d+(?:\.\d+)?)\s*([NS])\s+(\d+(?:\.\d+)?)\s*([EW])',
                       tcm_text.upper())
        if mh:
            h_dt = _near_dt(int(mh.group(1)), int(mh.group(2)), init_dt)
            if h_dt == tcm_cycle:
                h_la = float(mh.group(3)) * (1 if mh.group(4) == 'N' else -1)
                h_lo = float(mh.group(5)) * (1 if mh.group(6) == 'E' else -1)
                pts.append((0, h_la, h_lo, vmax0, mslp0, radii.get(0)))
    for i, fh in enumerate(parsed['fhr']):
        fh = int(round(fh))
        vm = parsed['vmax'][i]
        pts.append((fh + init_off_h, float(parsed['lat'][i]), float(parsed['lon'][i]),
                    (vm if np.isfinite(vm) else 0.0),
                    (mslp0 if fh == 0 else 0.0), radii.get(fh)))

    basin2, num = m.group(1).upper(), m.group(2)
    dtg = f"{tcm_cycle:%Y%m%d%H}"
    lines = []
    for tau, la, lo, vm, mp, rd in pts:
        lat_s = f"{abs(la) * 10:.0f}{'N' if la >= 0 else 'S'}"
        lon_e = lo % 360.0
        lon_s = f"{lon_e * 10:.0f}E" if lon_e <= 180 else f"{(360 - lon_e) * 10:.0f}W"
        base = (f"{basin2}, {num}, {dtg}, 03, OFCL, {tau:3d}, "
                f"{lat_s}, {lon_s}, {int(round(vm)):3d}, {int(round(mp)):4d}, XX")
        emitted = 0
        for thr in (34, 50, 64):
            qq = (rd or {}).get(thr)
            if qq and any(q > 0 for q in qq):
                lines.append(base + f", {thr:2d}, NEQ, "
                             + ", ".join(f"{int(round(q)):4d}" for q in qq))
                emitted += 1
        if not emitted:
            lines.append(base)
    return lines or None


async def fetch_and_plot_wwa(ax, storm_id, adv_num, session, transform):
    """NHC coastal watches/warnings, drawn under the track (z 3.5-3.8). Two sources:
      1) NWS Alerts API, ZONE-RESOLVED -- the feed attaches a ~20-vertex courtesy sketch
         to these zone products (Niihau as a lump), so wwa_overlay.fetch_tc_zone_geoms
         rebuilds each alert from its zones and the fill hugs the actual coastline.
         Land zones only; US territory (the NHC 5-day ZIP only carries coastal
         breakpoints, and the marine watches are that layer's job).
      2) NHC GIS 5-day forecast ZIP -- the coastal breakpoint lines/polygons, keyed by the
         TCWW code (HWR/HWA/TWR/TWA). This is what covers international coastlines
         (Mexico, Cuba, the Bahamas...) that the NWS API doesn't.
    Watches draw first (underneath), warnings on top. Returns (drew, hazards):
    whether anything was PAINTED, plus every zone-resolved area (marine included)
    for the interactive viewer's toggleable WWA layer.
    Ported from the legacy tropical_atl.py -- this is NHC-specific and has no JTWC analog."""
    from shapely.geometry import shape   # ships with cartopy
    drew = False
    hazards = []          # every zone-resolved area, land AND marine, for the viewer

    try:
        import wwa_overlay
        _zone_geoms = await asyncio.to_thread(
            wwa_overlay.fetch_tc_zone_geoms,
            ('Hurricane Warning', 'Hurricane Watch',
             'Tropical Storm Warning', 'Tropical Storm Watch'), 20, False)
    except Exception as e:
        print(f"[DEBUG] WWA: NWS zone geometry skipped ({e}).")
        _zone_geoms = []
    # Drawn OPAQUE (alpha=1.0) so they carry the same visual weight as NHC's
    # bold coastal WWA breakpoints below -- the old alpha=0.4 left them
    # looking washed-out and secondary. The MARINE side is fetched but NOT
    # painted here -- an ocean-sized opaque fill would bury the chart -- it
    # rides `hazards` into the interactive viewer, whose fills are
    # translucent and toggleable.
    _zstyles = {'Hurricane Warning': ('red', 3.7),
                'Tropical Storm Warning': ('blue', 3.8),
                'Hurricane Watch': ('magenta', 3.5),
                'Tropical Storm Watch': ('yellow', 3.6)}
    _n = 0
    for _event, _zgeom, _marine in _zone_geoms:
        _fc, _zo = _zstyles.get(_event, (None, None))
        if _fc is None:
            continue
        hazards.append({'event': _event, 'color': _fc, 'marine': _marine,
                        'geom': _zgeom})
        if _marine:
            continue
        ax.add_geometries([_zgeom], transform, facecolor=_fc, edgecolor='black',
                          linewidth=0.5, alpha=1.0, zorder=_zo)
        drew = True; _n += 1
    if hazards:
        print(f"[DEBUG] WWA: {_n} zone-resolved land fill(s) drawn, "
              f"{len(hazards) - _n} marine area(s) for the viewer.")

    # NHC GIS coastal breakpoints (the [storm]_5day_[adv].zip 'ww' shapefile).
    urls_to_try = []
    if adv_num:
        urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_{adv_num}.zip")
        if not str(adv_num).isdigit():
            base_adv = ''.join(filter(str.isdigit, str(adv_num))).zfill(3)
            urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_{base_adv}.zip")
    urls_to_try.append(f"https://www.nhc.noaa.gov/gis/forecast/archive/{storm_id.lower()}_5day_latest.zip")

    for url in urls_to_try:
        try:
            async with session.get(url) as response:
                if response.status != 200:
                    continue
                content = await response.read()
                with tempfile.TemporaryDirectory() as tmpdir:
                    with zipfile.ZipFile(BytesIO(content)) as z:
                        z.extractall(tmpdir)
                    all_files = os.listdir(tmpdir)
                    ww_candidates = [f for f in all_files if 'ww' in f.lower() and f.endswith('.shp')]
                    if not ww_candidates:
                        continue
                    shp_path = None
                    # prefer polygon geometry; fall back to breakpoint lines
                    for f in ww_candidates:
                        test_path = os.path.join(tmpdir, f)
                        try:
                            geoms = list(shpreader.Reader(test_path).geometries())
                            if geoms and geoms[0].geom_type in ('Polygon', 'MultiPolygon'):
                                shp_path = test_path
                                break
                        except Exception:
                            continue
                    if not shp_path:
                        lin_files = [f for f in ww_candidates if 'lin' in f.lower()]
                        shp_path = os.path.join(tmpdir, lin_files[0]) if lin_files else os.path.join(tmpdir, ww_candidates[0])

                    reader = shpreader.Reader(shp_path)
                    records_geoms = list(zip(reader.records(), reader.geometries()))
                    thick_outline = [pe.Stroke(linewidth=8.0, foreground='black'), pe.Normal()]
                    thin_outline = [pe.Stroke(linewidth=5.5, foreground='black'), pe.Normal()]

                    _nn = 0
                    # One pass per code, watches under warnings. A breakpoint
                    # LINE has no area of its own -- over the NWHI it reads as
                    # a bar over open water -- so the land it warns is lit up
                    # (light_up_land_under) and the connector slims down to
                    # let the islets carry the message. The plain heavy
                    # segment stays for coasts where nothing lit (Mexico,
                    # Cuba: the line hugs a real coastline there).
                    _ww_codes = (('HWA', 'Hurricane Watch', 'magenta', 6.0, thick_outline, 3.5),
                                 ('TWA', 'Tropical Storm Watch', 'yellow', 3.5, thin_outline, 3.6),
                                 ('HWR', 'Hurricane Warning', 'red', 6.0, thick_outline, 3.7),
                                 ('TWR', 'Tropical Storm Warning', 'blue', 3.5, thin_outline, 3.8))
                    for _code, _evname, _color, _lw, _pe_out, _zo in _ww_codes:
                        for record, geom in records_geoms:
                            tcww = record.attributes.get('TCWW') or record.attributes.get('WARN')
                            if tcww != _code:
                                continue
                            if geom.geom_type in ('Polygon', 'MultiPolygon'):
                                ax.add_geometries([geom], transform, facecolor=_color,
                                                  edgecolor='black', linewidth=0.5,
                                                  alpha=0.4, zorder=_zo)
                            else:
                                _lit = (light_up_land_under(ax, geom, _color,
                                                            transform, _zo)
                                        if light_up_land_under else 0)
                                _use_lw = 3.0 if _lit else _lw
                                _use_pe = ([pe.Stroke(linewidth=_use_lw + 1.8,
                                                      foreground='black'), pe.Normal()]
                                           if _lit else _pe_out)
                                ax.add_geometries([geom], transform, facecolor='none',
                                                  edgecolor=_color, linewidth=_use_lw,
                                                  path_effects=_use_pe, zorder=_zo)
                                if _lit:
                                    print(f"[DEBUG] WWA: lit {_lit} islet(s) under a "
                                          f"{_evname} breakpoint segment.")
                            hazards.append({'event': _evname, 'color': _color,
                                            'marine': True, 'geom': geom})
                            drew = True; _nn += 1
                    print(f"[DEBUG] WWA: drew {_nn} coastal breakpoint feature(s) from {url.rsplit('/', 1)[-1]}.")
                return drew, hazards
        except Exception as _cbe:
            print(f"[DEBUG] WWA: coastal breakpoint source {url.rsplit('/', 1)[-1]} failed ({type(_cbe).__name__}: {_cbe}); trying next.")
            continue
    return drew, hazards


def _official_fhr0(off):
    """The hour-0 analysis (lat, lon in [-180,180], vmax_kt, mslp_mb) from an official
    forecast dict, or None. This is NHC's authoritative CURRENT position + intensity as
    published in the warning/KMZ, and is preferred over A-deck CARQ / b-deck aids for the
    current fix -- it doesn't depend on the (sometimes slow/timed-out) b-deck read, and it
    keeps the current-position marker on the official track instead of at an offset aid fix."""
    if not off:
        return None
    try:
        fhrs = np.asarray(off.get('fhr', []), dtype=float)
        if fhrs.size == 0 or fhrs[0] != 0:
            return None
        lat0 = float(np.asarray(off['lat'], dtype=float)[0])
        lon0 = float(np.asarray(off['lon'], dtype=float)[0])
        lon0 = ((lon0 + 180.0) % 360.0) - 180.0          # KMZ stores E-lon as (E-360); fold back
        _v = np.asarray(off.get('vmax', [np.nan]), dtype=float)
        _m = np.asarray(off.get('mslp', [np.nan]), dtype=float)
        v0 = float(_v[0]) if _v.size else float('nan')
        m0 = float(_m[0]) if _m.size else float('nan')
        if not (np.isfinite(lat0) and np.isfinite(lon0)):
            return None
        return (lat0, lon0, v0, m0)
    except Exception:
        return None


def _derive_motion(obs_lats, obs_lons, official_forecast):
    """Return (motion_dir_deg, speed_kt, dir_str, speed_mph). Prefer the last observed leg;
    if there's no usable observed track (e.g. the b-deck timed out), fall back to the first
    leg of JTWC's official forecast so 'present movement' isn't left blank."""
    _dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    d = s = 0.0
    if len(obs_lats) >= 2:
        d, s = calculate_bearing_and_speed(obs_lats[-2], obs_lons[-2], obs_lats[-1], obs_lons[-1], 6)
    elif official_forecast and len(np.asarray(official_forecast.get('lat', []))) >= 2:
        _fl = np.asarray(official_forecast['lat'], dtype=float)
        _fo = np.asarray(official_forecast['lon'], dtype=float)
        _ff = np.asarray(official_forecast['fhr'], dtype=float)
        d, s = calculate_bearing_and_speed(_fl[0], _fo[0], _fl[1], _fo[1], max(1.0, float(_ff[1] - _ff[0])))
    else:
        return 0.0, 0.0, 'N/A', 0.0
    return d, s, _dirs[int((d / 22.5) + 0.5) % 16], s * 1.15078


# ATCF single-letter basin codes used in NOMADS/HAFS storm ids (e.g. WP09 -> '09w').
_ATCF_BASIN_LETTER = {'WP': 'w', 'EP': 'e', 'CP': 'c', 'AL': 'l', 'SH': 's', 'IO': 'b'}

def _fetch_hafs_nomads(storm_id, max_cycles=4):
    """Fetch HAFS-A/-B ATCF track files ('atcfunix', a-deck format) from NOMADS for one storm.

    The public UCAR a-deck omits the vortex-resolving hurricane models for WPac; NOAA publishes
    HAFS tracks per active storm on NOMADS. We DISCOVER the exact filename from the Apache
    directory listing (rather than guessing), across a few plausible path layouts, newest cycle
    first, for hfsa and hfsb. Returns the concatenated raw atcfunix text (HFSA/HFSB lines) to be
    appended to the main a-deck. Any failure returns '' -- the caller then falls back to the
    Atkinson-Holliday pressure relationship, so this can never break the run.

    NOTE: NOMADS' directory layout has shifted across HAFS versions. If the debug shows nothing
    found, grab a working listing URL from a browser and adjust `bases` / the dir templates."""
    import requests, urllib3, time, re as _re
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    m = _re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    sid = f"{num}{_ATCF_BASIN_LETTER.get(basin2, basin2[0].lower())}"   # e.g. '09w'

    # Per-model NOMADS trees. HWRF and HMON were slated for decommissioning in 2023 but the
    # retirement has been repeatedly postponed -- both are STILL RUNNING operationally in
    # 2026, under their own /com trees. CONFIRMED live via curl 2026-07-04: their prod
    # trees hold DATE-ONLY cycle dirs (hwrf.YYYYMMDD/) with hour and/or per-storm subdirs
    # ('18/', 'bavi09w/') below, which the two-level descent handles. Also note NOMADS
    # fronts everything with Akamai, which answers 403 for NONEXISTENT paths (not 404)
    # and sometimes emits redirects with whitespace-padded Location values.
    model_bases = {
        'hfsa': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/para',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.0',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.1'],
        'hfsb': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/para',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.0',
                 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/v2.1'],
        'hwrf': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hwrf/prod'],
        'hmon': ['https://nomads.ncep.noaa.gov/pub/data/nccf/com/hmon/prod'],
    }
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html,text/plain,*/*'}

    def _get(url, timeout=8):
        r = requests.get(url, headers=headers, verify=False, timeout=timeout)
        if 300 <= r.status_code < 400:
            # requests follows well-formed redirects itself; ending on a 3xx means the
            # Location was missing or malformed (Akamai pads header values with
            # whitespace) -- strip and follow once ourselves.
            from urllib.parse import urljoin as _uj
            loc = (r.headers.get('Location') or '').strip()
            if loc:
                r = requests.get(_uj(url, loc), headers=headers, verify=False,
                                 timeout=timeout)
        return r

    def _dir_candidates(base, sub, ymd, hh):
        # HAFS uses date/hour dirs; HWRF/HMON use DATE-ONLY dirs (confirmed live
        # 2026-07-04) -- probe that shape FIRST for the legacy pair, keeping the
        # older split/combined shapes as cheap fallbacks.
        if sub in ('hwrf', 'hmon'):
            return [f"{base}/{sub}.{ymd}/",
                    f"{base}/{sub}.{ymd}/{hh}/",
                    f"{base}/{sub}.{ymd}{hh}/"]
        return [f"{base}/{sub}.{ymd}/{hh}/",
                f"{base}/{sub}.{ymd}{hh}/",
                f"{base}/{sub}.{ymd}/{hh}/{sid}/"]

    now = datetime.now(timezone.utc)
    # newest synoptic cycles, most recent first
    cyc0 = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // 6) * 6)
    cycles = [cyc0 - timedelta(hours=6 * k) for k in range(max_cycles)]

    # Hard wall-clock budget so a slow/unreachable NOMADS can't stall the whole run; on any
    # timeout we abandon the HAFS attempt and let Atkinson-Holliday take over.
    _deadline = time.monotonic() + 55.0
    merged, tried = [], []
    for sub in ('hfsa', 'hfsb', 'hwrf', 'hmon'):
        got = False
        for cyc in cycles:
            if got or time.monotonic() > _deadline:
                break
            ymd, hh = cyc.strftime('%Y%m%d'), cyc.strftime('%H')
            for base in model_bases[sub]:
                if got or time.monotonic() > _deadline:
                    break
                for dir_url in _dir_candidates(base, sub, ymd, hh):
                    if time.monotonic() > _deadline:
                        break
                    tried.append(dir_url)
                    try:
                        r = _get(dir_url)
                    except Exception:
                        continue
                    if r.status_code != 200 or '<html' not in r.text.lower():
                        continue   # incl. Akamai's 403-for-nonexistent-path answers
                    # Apache autoindex: find atcfunix links for this storm's track
                    # Accept BOTH '*.trak.atcfunix' and '*.trak.atcfunix.all' -- some cycles
                    # publish only the .all (3-hourly) variant, which the old ending-anchored
                    # pattern walked right past. Prefer the plain 6-hourly file when both exist.
                    _link_pat = r'href="([^"?][^"]*\.atcfunix(?:\.all)?)"'
                    links = _re.findall(_link_pat, r.text)
                    if not links:
                        # Descend up to TWO levels: date-only dirs hold hour dirs ('18/'),
                        # cycle-tagged dirs, and/or per-storm dirs ('bavi09w/') above the
                        # track files -- follow whichever of those are present.
                        def _kids(txt, here):
                            out = []
                            for d in _re.findall(r'href="([^"?][^"]+/)"', txt):
                                leaf = d.rstrip('/').rsplit('/', 1)[-1].lower()
                                if sid in leaf or leaf == hh or (ymd + hh) in leaf:
                                    out.append(d if d.startswith('http')
                                               else here + d.lstrip('/'))
                            return out[:3]
                        frontier = _kids(r.text, dir_url)
                        for _depth in range(2):
                            nxt = []
                            for _sd_url in frontier:
                                if time.monotonic() > _deadline:
                                    break
                                try:
                                    r2 = _get(_sd_url)
                                except Exception:
                                    continue
                                if r2.status_code != 200:
                                    continue
                                links = _re.findall(_link_pat, r2.text)
                                if links:
                                    dir_url = _sd_url
                                    break
                                nxt += _kids(r2.text, _sd_url)
                            if links:
                                break
                            frontier = nxt[:4]
                    # Prefer THIS cycle's file first: date-only dirs hold several cycles,
                    # and splicing a stale cycle's track in would silently skew the merge.
                    cand = [l for l in links
                            if sid in l.lower() and 'trak' in l.lower() and (ymd + hh) in l]
                    if not cand:
                        cand = [l for l in links
                                if sid in l.lower() and 'trak' in l.lower() and sub in l.lower()]
                    if not cand:
                        cand = [l for l in links if sid in l.lower() and 'trak' in l.lower()]
                    if not cand:
                        continue
                    cand.sort(key=lambda l: l.lower().endswith('.all'))
                    file_url = cand[0] if cand[0].startswith('http') else dir_url + cand[0].lstrip('/')
                    try:
                        fr = _get(file_url, timeout=10)
                    except Exception:
                        continue
                    if fr.status_code == 200 and fr.text.count(',') > 10 and '<html' not in fr.text.lower():
                        merged.append(fr.text)
                        print(f"[DEBUG] Hurricane-model merge: {sub.upper()} {ymd}{hh} <- {file_url}")
                        got = True
                        break
        if not got:
            print(f"[DEBUG] Hurricane-model merge: no {sub.upper()} atcfunix on NOMADS "
                  f"(tried {len({t for t in tried})} dir URLs; newest cycle {cycles[0]:%Y%m%d%H}).")
    return '\n'.join(merged)


def _fetch_gfs_tracker_nomads(storm_id, max_cycles=4):
    """Operational GFS cyclone-tracker output (AVNO lines, atcfunix) from NOMADS' ens_tracker
    product: ens_tracker/prod/gfs.YYYYMMDD/HH/tctrack/avno.tHHz.cyclone.trackatcfunix -- NOT
    gfs/prod/.../atmos/, which carries no tracker files at all. The public UCAR a-deck omits
    AVNO for WPac, and AVNO is the raw material for AVNI, the interpolated GFS aid on
    Burg/NHC-style intensity charts. The tctrack file already labels the tech ID as AVNO (the
    GFSO->AVNO rename happens upstream) and holds EVERY tracked storm globally, so only this
    storm's lines are returned. Fail-soft: any problem returns ''."""
    import requests, urllib3, time as _time
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin2, num = m.group(1).upper(), m.group(2)
    headers = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/plain,*/*'}
    now = datetime.now(timezone.utc)
    # Most recent 6-hourly cycle boundary...
    cyc0 = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // 6) * 6)
    # ...but tctrack lags its model run by ~4-5 h (GFS post + GFDL vortex tracker), so the
    # freshest boundary usually isn't on the server yet. Inside that lag window, start one
    # cycle back to skip a guaranteed 404 on the newest cycle.
    if (now - cyc0) < timedelta(hours=4):
        cyc0 -= timedelta(hours=6)
    _deadline = _time.monotonic() + 25.0
    for k in range(max_cycles):
        if _time.monotonic() > _deadline:
            break
        cyc = cyc0 - timedelta(hours=6 * k)
        url = ("https://nomads.ncep.noaa.gov/pub/data/nccf/com/ens_tracker/prod/"
               f"gfs.{cyc:%Y%m%d}/{cyc:%H}/tctrack/avno.t{cyc:%H}z.cyclone.trackatcfunix")
        try:
            r = requests.get(url, headers=headers, verify=False, timeout=10)
        except Exception:
            continue
        if r.status_code != 200 or '<html' in r.text[:200].lower():
            continue
        keep = []
        for ln in r.text.splitlines():
            p = [c.strip() for c in ln.split(',')]
            if len(p) > 5 and p[0].upper() == basin2 and p[1] == num:
                keep.append(ln)
        if keep:
            print(f"[DEBUG] GFS tracker: AVNO {cyc:%Y%m%d%H} <- {url}")
            return chr(10).join(keep)
    return ''


# COAMPS-TC tech IDs as they appear in ATCF decks. CTCX = the operational GFS-initialized
# COAMPS-TC run; CTCI = its 6-h interpolated 'early' aid (the pair DETERMINISTIC_MODEL_IDS
# already displays as 'COAMPS-TC'). COTC/COTI are the retired NAVGEM-initialized runs, kept
# so retrospective decks (2021 and earlier) still light up when replaying old storms.
_COAMPS_TECH_IDS = ('CTCX', 'CTCI', 'COTC', 'COTI')


def _fetch_coamps_tc_adeck(storm_id, existing_deck_text=''):
    """COAMPS-TC (CTCX/CTCI) tracker lines for one storm, to be spliced into the a-deck
    exactly like the HAFS/GFS NOMADS merges above.

    WHY THIS EXISTS: the Navy pulled its aids from the public a-deck feeds years ago, so the
    open UCAR/NHC WPac decks almost never carry CTCX -- which is why the 'COAMPS-TC' slot in
    DETERMINISTIC_MODEL_IDS has sat empty on every plot. FNMOC does, however, push full
    COAMPS-TC decks to UCAR's Tropical Cyclone Guidance Project under an explicit
    public-dissemination agreement (hurricanes.ral.ucar.edu/repository/contributors/ --
    "FNMOC has granted TCGP permission to publicly disseminate"), landing in
    repository/data/fnmoc/ (plus NRL-side contributions in .../nrlmry/). That feed flaps:
    verified populated through the 2025 season, silent for 2026 storms as of 2026-07-08
    (fnmoc/2026/ empty, newest top-level per-storm decks from 2024). Hence a chain:

      0. the main deck we already fetched -- if the Navy ever resumes publishing into the
         open decks, this returns immediately with nothing to do;
      1. TCGP fnmoc/ and nrlmry/ per-storm decks: top level first (where an ACTIVE feed
         drops current storms), then the YYYY/ archive dirs (note the SHEM season-vs-
         calendar quirk: a 2027-season deck can be filed under 2026/);
      2. the Navy's own servers: NRL ATCF current_storms and the JTWC metoc path. These are
         DoD-hosted -- they refuse robots, 403 many datacenter IPs, and drop python TLS
         handshakes while accepting curl -k, so failures here fall through to a curl retry
         (same trick _fetch_adeck already relies on). From a residential connection they
         frequently answer even when cloud probes cannot.

    Only lines whose TECH field is in _COAMPS_TECH_IDS are returned, deduped against the
    existing deck text, so the splice can never duplicate the AVNO/EGRR/JTWC lines the main
    deck already carries. Any OTHER COAMPS-looking techs found (say, a future COAMPS-TC
    ensemble) are reported in the debug output but not spliced, so new Navy aids surface in
    the logs instead of vanishing. Fail-soft: every problem returns ''."""
    import requests, urllib3, subprocess
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return ''
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)

    def _tech(ln):
        p = ln.split(',')
        return p[4].strip().upper() if len(p) > 5 else ''

    have = {ln.strip() for ln in (existing_deck_text or '').splitlines() if ln.strip()}
    if any(_tech(ln) in _COAMPS_TECH_IDS for ln in have):
        print("[DEBUG] COAMPS-TC: CTCX/CTCI already present in the main a-deck feed "
              "(Navy aids restored upstream?) -- no splice needed.")
        return ''

    stem = f"a{basin}{num}{year}.dat"
    ral = "https://hurricanes.ral.ucar.edu/repository/data"
    urls = [
        # TCGP Navy side-channels (public by explicit FNMOC/NRL arrangement)
        f"{ral}/fnmoc/{stem}",
        f"{ral}/fnmoc/{year}/{stem}",
        f"{ral}/fnmoc/{int(year)-1}/{stem}",     # SHEM/season-vs-calendar filing quirk
        f"{ral}/nrlmry/{stem}",
        f"{ral}/nrlmry/{year}/{stem}",
        # The Navy's own ATCF mirrors (DoD: expect 403/TLS refusals from some networks)
        f"https://www.nrlmry.navy.mil/atcf_web/docs/current_storms/{stem}",
        f"https://www.metoc.navy.mil/jtwc/products/atcf/{basin}/{stem}",
    ]
    headers = {'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                              '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'),
               'Accept': 'text/plain,text/html,*/*'}

    def _looks_like_deck(txt):
        return txt and '<html' not in txt[:400].lower() and txt.count(',') > 10

    for url in urls:
        text = None
        try:
            r = requests.get(url, headers=headers, verify=False, timeout=12)
            if r.status_code == 200 and _looks_like_deck(r.text):
                text = r.text
        except Exception:
            pass
        if text is None and 'navy.mil' in url:
            # DoD fallback: python TLS often refused where curl -k succeeds.
            try:
                res = subprocess.run(['curl', '-s', '-A', headers['User-Agent'], '-k',
                                      '--max-time', '12', url],
                                     capture_output=True, text=True, timeout=15)
                if res.returncode == 0 and _looks_like_deck(res.stdout):
                    text = res.stdout
            except Exception:
                pass
        if text is None:
            continue

        keep, other_navy = [], set()
        for ln in text.splitlines():
            t = _tech(ln)
            if t in _COAMPS_TECH_IDS:
                s = ln.strip()
                if s and s not in have:
                    keep.append(s)
                    have.add(s)          # also dedupes literal repeats within THIS deck
            elif t.startswith('CTC') or t.startswith('COT') or t in ('COAL', 'COEM', 'CTEM'):
                other_navy.add(t)
        if other_navy:
            print(f"[DEBUG] COAMPS-TC: unrecognized COAMPS-family techs in {url}: "
                  f"{sorted(other_navy)} (not spliced -- add to _COAMPS_TECH_IDS/registry "
                  f"if wanted).")
        if keep:
            # Freshness note: the TCGP mirror can lag a cycle, and the deterministic plot's
            # MAX_MODEL_AGE_H staleness gate will silently drop anything >12 h behind the
            # freshest deck cycle -- surface the newest CTCX init here so that's diagnosable.
            try:
                newest = max(int(ln.split(',')[2]) for ln in keep)
                age_h = (datetime.now(timezone.utc)
                         - datetime.strptime(str(newest), '%Y%m%d%H').replace(
                             tzinfo=timezone.utc)).total_seconds() / 3600.0
                print(f"[DEBUG] COAMPS-TC merge: +{len(keep)} lines "
                      f"({'/'.join(sorted({_tech(l) for l in keep}))}) <- {url} "
                      f"(newest cycle {newest}, {age_h:.0f}h old).")
            except Exception:
                print(f"[DEBUG] COAMPS-TC merge: +{len(keep)} lines <- {url}")
            return chr(10).join(keep)
        # A deck answered but held no COAMPS lines -- keep walking the chain.
        print(f"[DEBUG] COAMPS-TC: deck answered but carried no CTCX/CTCI: {url}")
    return ''


def _fetch_ral_bdeck(storm_id, timeout=12, max_age_h=18):
    """Observed track (BEST lines) from NHC's live best-track dir (ftp.nhc.noaa.gov/atcf/btk/,
    the authoritative Atlantic/EPac b-deck, updated every 6 h) with UCAR/RAL's open b-deck
    repository as fallback -- ONE ~3 KB HTTP GET instead of Tropycal's 30-40 s whole-basin
    realtime read. Returns dict(time, lat, lon, vmax, mslp, name) sorted by time, or None
    when unavailable or STALE (newest fix older than max_age_h -> likely an ended/recycled
    system; the caller then falls back to Tropycal)."""
    import requests, urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)
    urls = [
        f"https://ftp.nhc.noaa.gov/atcf/btk/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/{year}/b{basin}{num}{year}.dat",
        f"http://hurricanes.ral.ucar.edu/repository/data/bdecks_open/b{basin}{num}{year}.dat",
        # NHC's per-season archive covers ended storms (out-of-season testing).
        f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/b{basin}{num}{year}.dat.gz",
    ]
    headers = {'User-Agent': 'Mozilla/5.0'}
    txt = None
    for u in urls:
        try:
            r = requests.get(u, headers=headers, verify=False, timeout=timeout)
            if r.status_code != 200:
                continue
            _t = r.text
            if u.endswith('.gz'):
                try:
                    _t = gzip.GzipFile(fileobj=BytesIO(r.content)).read().decode('utf-8', errors='ignore')
                except Exception:
                    continue
            if _t.count(',') > 10 and '<html' not in _t[:200].lower():
                txt = _t
                print(f"[DEBUG] B-deck fetched: {u}", flush=True)
                break
        except Exception:
            continue
    if not txt:
        print(f"[DEBUG] B-deck: no deck found for {storm_id} (tried {len(urls)} URLs).", flush=True)
        return None

    def _coord(s):
        s = str(s).strip()
        try:
            v = float(s[:-1]) / 10.0
            return -v if s[-1] in ('S', 'W') else v
        except Exception:
            return np.nan

    rows, name = {}, None
    for ln in txt.splitlines():
        p = [c.strip() for c in ln.split(',')]
        if len(p) < 10 or p[4].upper() != 'BEST':
            continue
        try:
            dt = datetime.strptime(p[2], '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        try:
            pp = float(p[9])
        except Exception:
            pp = np.nan
        # one line per wind-radii threshold at each time -- keep the first (same vmax/mslp)
        if dt not in rows and np.isfinite(la) and np.isfinite(lo):
            rows[dt] = (la, lo, vv, pp)
        if len(p) > 27 and p[27] and not p[27].isdigit():
            name = p[27]
    if not rows:
        return None
    times = sorted(rows)
    if (datetime.now(timezone.utc) - times[-1]).total_seconds() > max_age_h * 3600.0 \
            and os.environ.get('FB_ALLOW_STALE', '') != '1':
        print(f"[DEBUG] B-deck stale (newest fix {times[-1]:%d/%HZ}); "
              f"falling back to Tropycal (FB_ALLOW_STALE=1 accepts it).", flush=True)
        return None
    return {'time': times,
            'lat': np.array([rows[t][0] for t in times]),
            'lon': np.array([rows[t][1] for t in times]),
            'vmax': np.array([rows[t][2] for t in times]),
            'mslp': np.array([rows[t][3] for t in times]),
            'name': name}



def _fetch_ral_tcvitals(storm_id, timeout=10, max_age_h=18):
    """INSTANT existence probe + current fix from UCAR/RAL's open tcvitals: one small GET
    answers 'does JTWC/NHC actively track this system?' without the multi-minute Tropycal
    whole-globe read. Works for INVESTS (9x). Returns dict(lat, lon, vmax, mslp, name,
    time) from the newest matching vitals line, or None (missing / stale / unparseable).
    Vitals winds are m/s -> converted to kt."""
    import requests, urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        return None
    basin2, num, year = m.group(1).upper(), m.group(2), m.group(3)
    _letters = {'WP': ('W',), 'AL': ('L',), 'EP': ('E',), 'CP': ('C',),
                'SH': ('S', 'P'), 'IO': ('A', 'B')}.get(basin2, ())
    _ydirs = [year] if basin2 != 'SH' else [year, str(int(year) - 1)]
    # SEASON WINDOW: invest numbers (9x) recycle, so '97S' lines from LAST season are
    # ghosts of a different system. Only vitals dated within this storm's season count:
    # SHEM season YYYY runs Jul 1 (YYYY-1) .. Jun 30 (YYYY); NH basins use calendar year.
    if basin2 == 'SH':
        _season_start = datetime(int(year) - 1, 7, 1, tzinfo=timezone.utc)
    else:
        _season_start = datetime(int(year), 1, 1, tzinfo=timezone.utc)
    headers = {'User-Agent': 'Mozilla/5.0'}
    base = "https://hurricanes.ral.ucar.edu/repository/data/tcvitals_open"
    _cal = str(datetime.now(timezone.utc).year)
    urls = ([f"{base}/{_yd}/{storm_id.lower()}-tcvitals.dat" for _yd in _ydirs]
            + [f"{base}/{storm_id.lower()}-tcvitals.dat",              # flat top level
               f"{base}/combined_tcvitals.dat"]                         # flat combined
            + [f"{base}/combined_tcvitals.{_yd}.dat" for _yd in _ydirs]
            # NCEP's LIVE rolling vitals (what modeling centers seed from): the fastest
            # public appearance of a brand-new invest, hours before mirrors catch up.
            + [f"https://ftpprd.ncep.noaa.gov/data/nccf/com/obsproc/prod/syndat/syndat_tcvitals.{_cal}",
               f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/obsproc/prod/syndat/syndat_tcvitals.{_cal}",
               f"https://ftpprd.ncep.noaa.gov/data/nccf/com/gfs/prod/syndat/syndat_tcvitals.{_cal}"])
    texts = []
    for u in urls:
        try:
            r = requests.get(u, headers=headers, verify=False, timeout=timeout)
            if r.status_code == 200 and '<html' not in r.text[:200].lower() and r.text.strip():
                texts.append(r.text)
                if len(texts) >= 2:      # a per-storm/combined hit + one live source is plenty
                    break
        except Exception:
            continue
    if not texts:
        print(f"[DEBUG] RAL/NCEP tcvitals: no source reachable for {storm_id}.", flush=True)
        return None
    best = None
    for ln in "\n".join(texts).splitlines():
        p = ln.split()
        if len(p) < 13:
            continue
        sid = p[1].upper()
        if not (sid[:2] == num and sid[2:3] in _letters):
            continue
        try:
            dt = datetime.strptime(p[3] + p[4], '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            la = float(p[5][:-1]) / 10.0 * (-1 if p[5][-1] in 'S' else 1)
            lo = float(p[6][:-1]) / 10.0 * (-1 if p[6][-1] in 'W' else 1)
            pc = float(p[9])
            vk = float(p[12]) * 1.94384          # m/s -> kt
        except Exception:
            continue
        if not (0 < vk < 220 and 850 < pc < 1030):
            continue
        if dt < _season_start:
            continue          # recycled invest number from a previous season -> ghost
        if best is None or dt > best[0]:
            best = (dt, la, lo, vk, pc, p[2])
    if best is None:
        return None
    dt, la, lo, vk, pc, nm = best
    if (datetime.now(timezone.utc) - dt).total_seconds() > max_age_h * 3600.0:
        print(f"[DEBUG] tcvitals stale for {storm_id} (newest in-season fix {dt:%d/%H%MZ}).", flush=True)
        return None
    print(f"[DEBUG] RAL tcvitals: {storm_id} tracked -- {la:.1f}N {lo:.1f}E "
          f"{vk:.0f}kt {pc:.0f}mb ({dt:%d/%H%MZ}).", flush=True)
    return {'lat': la, 'lon': lo, 'vmax': round(vk), 'mslp': pc, 'name': nm, 'time': dt}


FROSTBYTE_FEATURES = ('flat-haze-alpha', 'SHIPS/LGEM/ICON', 'FBYT+FBY2', 'FBYT-ens(FEMN)',
                      'DeepMind-FGN', 'GenCast+whitelist', 'COAMPS-splice', 'swath-cal',
                      'per-tech-grace')

# aids=True merges every supplementary model aid into the returned deck (what the cone,
# spaghetti and intensity charts need). aids=False stops after the official sources -- RAL
# b-deck, aid_public a-deck for OFCL + wind radii, TCM/TCP, cone/track KMZ -- for products
# that draw no model guidance.
async def fetch_nhc_atcf(storm_id, session, aids=True):
    print(f"\n[DEBUG] --- ATCF PARSING INITIATED FOR {storm_id} ---")
    print(f"[DEBUG] FrostByte features wired: {', '.join(FROSTBYTE_FEATURES)}")
    obs_lats, obs_lons, lat, lon, vmax, mslp, storm_name = [], [], np.nan, np.nan, 'N/A', 'N/A', 'INVEST'
    obs_vmax = np.array([])   # per-point winds along the observed track (for category markers)
    kmz_file = None

    import threading, time

    # 0. RAL OPEN B-DECK (observed track) -- PRIMARY source ---------------------------------
    # The repository's bdecks_open/<year>/b<sid>.dat is the same JTWC BEST track Tropycal
    # ultimately serves, updated every few hours, as one small HTTP GET. Tropycal (below)
    # now runs only as the FALLBACK when this is unavailable or stale.
    class _RalBdeckHit(Exception):
        pass
    try:
        _bd = await asyncio.to_thread(_fetch_ral_bdeck, storm_id)
    except Exception as _be:
        _bd = None
        print(f"[DEBUG] RAL b-deck fetch failed ({_be}); falling back to Tropycal.", flush=True)
    if _bd is not None:
        obs_lats, obs_lons, obs_vmax = _bd['lat'], _bd['lon'], _bd['vmax']
        lat = _last_finite(obs_lats); lon = _last_finite(obs_lons)
        if lat is None: lat = np.nan
        if lon is None: lon = np.nan
        _bv = _last_finite(_bd['vmax']); _bp = _last_finite(_bd['mslp'])
        vmax = _bv if _bv is not None else 'N/A'
        mslp = _bp if _bp is not None else 'N/A'
        if _bd.get('name'):
            storm_name = _bd['name'].upper() if _bd['name'].upper() != 'UNNAMED' else 'INVEST'
        try:
            _vtxt = f"{float(vmax):.0f}kt"
        except Exception:
            _vtxt = f"{vmax}"
        print(f"[DEBUG] B-deck: {len(obs_lats)} fixes, newest {abs(lat):.1f}{'N' if lat >= 0 else 'S'} "
              f"{abs(lon):.1f}{'E' if lon >= 0 else 'W'} "
              f"{_vtxt} ({_bd['time'][-1]:%d/%HZ}).", flush=True)

    # 0.5 RAL TCVITALS (instant probe) -- when no b-deck exists yet (fresh invests), one
    # small GET tells us whether JTWC actively tracks the system and hands us the current
    # fix. A vitals hit supplies a single-point observed 'track' and SKIPS Tropycal.
    if len(obs_lats) == 0:
        try:
            _vt = await asyncio.to_thread(_fetch_ral_tcvitals, storm_id)
        except Exception as _ve:
            _vt = None
            print(f"[DEBUG] RAL tcvitals probe failed ({_ve}).", flush=True)
        if _vt is not None:
            lat, lon = _vt['lat'], _vt['lon']
            vmax, mslp = _vt['vmax'], _vt['mslp']
            obs_lats = np.array([lat]); obs_lons = np.array([lon])
            obs_vmax = np.array([float(vmax)])
            if _vt.get('name') and _vt['name'].upper() not in ('NONAME', 'UNKNOWN'):
                storm_name = _vt['name'].upper()

    # 1. TROPYCAL B-DECK FETCH (observed track) -- LAST RESORT, bounded + heartbeat.
    # Reached only when BOTH RAL probes (b-deck + tcvitals) came up empty, which usually
    # means nobody is tracking the ID -- so the leash is short.
    #
    # The Realtime read runs in a *daemon* thread so a slow/stalled source can never
    # block the run (or interpreter exit). It's capped at TROPYCAL_TIMEOUT_S, and a
    # heartbeat prints every few seconds so it is obvious the run is alive and counting
    # down rather than frozen. flush=True guarantees the lines stream live even when
    # this script's stdout is a pipe (e.g. captured by the GUI).
    #
    # NOTE: the JTWC realtime feed loads the *whole* active-storm set and routinely takes
    # ~25-30s, so the cap must sit comfortably above that or a good fetch gets thrown away
    # (that's what made 09W fall back to CARQ 30 kt / TD when the read finished at 27.15s).
    TROPYCAL_TIMEOUT_S = 90    # last-resort only; RAL probes answer the common cases
    HEARTBEAT_EVERY_S = 5
    _t0 = time.monotonic()
    try:
        if len(obs_lats) > 0:
            raise _RalBdeckHit()   # RAL b-deck already supplied the observed track
        from tropycal import realtime
        print("[DEBUG] Using Tropycal to fetch observations...", flush=True)

        def _load_tropycal():
            # NHC storms live in Tropycal's DEFAULT realtime feed (NHC's own data); no
            # jtwc= source switch is needed for the Atlantic/EPac. Resolve via the
            # active-storm list if a direct id lookup comes up empty.
            last_err = None
            try:
                ds = realtime.Realtime()
                storm = None
                try:
                    storm = ds.get_storm(storm_id)
                except Exception:
                    storm = None
                if storm is None:
                    try:
                        # tropycal folds CPHC's CP storms into 'east_pacific'; without
                        # the CP entry a Central Pacific id falls through to 'all',
                        # which scans every basin to find what one lookup would have.
                        _tb = {'AL': 'north_atlantic', 'EP': 'east_pacific',
                               'CP': 'east_pacific'}.get(storm_id.upper()[:2], 'all')
                        for sid in ds.list_active_storms(basin=_tb):
                            s = str(sid).upper()
                            if s == storm_id.upper() or s.startswith(storm_id[:4].upper()):
                                storm = ds.get_storm(sid)
                                break
                    except Exception:
                        pass
                if storm is not None:
                    return ds, storm
            except Exception as e:
                last_err = e
            if last_err:
                raise last_err
            return None, None

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        def _runner():
            # NB: these lambdas run later on the loop thread via call_soon_threadsafe, so
            # bind res/ex by value with default args. Python 3 deletes the `except ... as ex`
            # name when the block exits, so a bare closure over `ex` raises NameError by the
            # time the lambda actually runs (and the future then never resolves -> full timeout).
            try:
                res = _load_tropycal()
                loop.call_soon_threadsafe(lambda r=res: not fut.done() and fut.set_result(r))
            except Exception as ex:
                loop.call_soon_threadsafe(lambda e=ex: not fut.done() and fut.set_exception(e))
        threading.Thread(target=_runner, daemon=True).start()

        async def _heartbeat():
            waited = 0
            while not fut.done() and waited < TROPYCAL_TIMEOUT_S:
                await asyncio.sleep(HEARTBEAT_EVERY_S)
                waited += HEARTBEAT_EVERY_S
                if not fut.done():
                    print(f"[DEBUG]   …still reading Tropycal (NHC realtime) data "
                          f"({waited}/{TROPYCAL_TIMEOUT_S}s)", flush=True)
        hb = asyncio.create_task(_heartbeat())
        try:
            dataset, storm = await asyncio.wait_for(fut, timeout=TROPYCAL_TIMEOUT_S)
        finally:
            hb.cancel()

        if storm:
            obs_lats = np.array(storm.lat)
            obs_lons = np.array(storm.lon)
            try:
                obs_vmax = np.asarray(getattr(storm, 'vmax', []), dtype=float)
            except Exception:
                obs_vmax = np.array([])
            lat = _last_finite(obs_lats)
            lon = _last_finite(obs_lons)
            if lat is None: lat = np.nan
            if lon is None: lon = np.nan
            _bv = _last_finite(getattr(storm, 'vmax', None))
            _bp = _last_finite(getattr(storm, 'mslp', None))
            vmax = _bv if _bv is not None else 'N/A'
            mslp = _bp if _bp is not None else 'N/A'
            storm_name = storm.name.upper() if storm.name and storm.name.upper() != 'UNNAMED' else 'INVEST'
            print(f"[DEBUG] Tropycal fetch successful: {storm_name} at {lat}N, {lon}E ({vmax}kt)", flush=True)
    except _RalBdeckHit:
        print("[DEBUG] Skipping Tropycal: RAL b-deck already supplied the observed track.", flush=True)
    except asyncio.TimeoutError:
        print(f"[DEBUG] Tropycal fetch timed out ({TROPYCAL_TIMEOUT_S}s); "
              f"continuing with manual A-deck data only.", flush=True)
    except Exception as e:
        print(f"[DEBUG] Tropycal fetch failed or storm not active: {e}", flush=True)
    print(f"[DEBUG] B-deck phase took {time.monotonic() - _t0:.1f}s", flush=True)

    # 2. MANUAL A-DECK FETCH (model guidance)
    print(f"\n[DEBUG] Starting Model A-Deck Fetch...")
    def _fetch_adeck(s_id):
        import requests, gzip, urllib3, subprocess
        from io import BytesIO
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        basin, num, year = s_id[:2].lower(), s_id[2:4], s_id[4:]
        
        # NHC's own aid_public deck is the authoritative Atlantic/EPac source (it also
        # carries the aids gated on JTWC's public WPac mirror: SHIPS/DSHP/LGEM, DeepMind
        # GDMN...), so it leads; the RAL mirrors are fallbacks, and the NHC archive covers
        # past-season storms (out-of-season testing).
        urls = [
            f"https://ftp.nhc.noaa.gov/atcf/aid_public/a{basin}{num}{year}.dat.gz",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_active/a{basin}{num}{year}.dat",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/a{basin}{num}{year}.dat",
            f"http://hurricanes.ral.ucar.edu/repository/data/adecks_open/{year}/a{basin}{num}{year}.dat",
            f"https://ftp.nhc.noaa.gov/atcf/archive/{year}/a{basin}{num}{year}.dat.gz"
        ]
        
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36',
            'Accept': 'text/plain,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Connection': 'keep-alive'
        }
        
        for url in urls:
            print(f"[DEBUG] Requesting A-Deck: {url}")
            try:
                r = requests.get(url, headers=headers, verify=False, timeout=15)
                if r.status_code == 403 and 'navy.mil' in url:
                    try:
                        res = subprocess.run(['curl', '-s', '-A', headers['User-Agent'], '-k', url], capture_output=True, text=True, timeout=15)
                        if res.returncode == 0 and res.stdout and '<html' not in res.stdout.lower() and res.stdout.count(',') > 10:
                            return res.stdout
                    except: pass
                
                if r.status_code == 200:
                    if url.endswith('.gz'):
                        with gzip.GzipFile(fileobj=BytesIO(r.content)) as gz: text_data = gz.read().decode('utf-8', errors='ignore')
                    else:
                        text_data = r.text
                    if '<html' not in text_data.lower() and text_data.count(',') > 10:
                        return text_data
            except: continue
        return None

    # --- Public-advisory freshness oracle for the cycle-reconcile guard -------------------
    # Probe the NHC Public Advisory ONCE up front: its issuance time tells us which 6-h OFCL
    # cycle the CURRENT advisory is built from (advisory time - 3 h, floored to synoptic), so
    # we can tell whether aid_public's newest OFCL has caught up to it. Skipped for archived-
    # storm testing (FB_ALLOW_STALE=1), where the "current advisory" is intentionally old/gone.
    _pub_adv = None
    _expected_ofcl = None
    if storm_id[:2].upper() in ('AL', 'EP', 'CP') and os.environ.get('FB_ALLOW_STALE', '') != '1':
        try:
            _tcp0 = await asyncio.to_thread(fetch_nhc_tcp, storm_id)
            _pub_adv = parse_nhc_tcp(_tcp0) if _tcp0 else None
            if _pub_adv and _pub_adv.get('time'):
                _expected_ofcl = synoptic_floor(_pub_adv['time'] - timedelta(hours=3))
                print(f"[DEBUG] Public advisory #{_pub_adv.get('adv_nr')} "
                      f"({_pub_adv['time']:%d%H%MZ}) -> expects OFCL cycle {_expected_ofcl:%Y%m%d%H}.")
        except Exception as _pe:
            print(f"[DEBUG] Reconcile: public-advisory probe skipped ({_pe}).")

    def _latest_ofcl_dtg(_raw):
        # Cheap raw-text peek at the newest OFCL cycle present, before the full ATCF parse.
        _d = re.findall(r'(\d{10})\s*,[^,]*,\s*OFCL\s*,', _raw or '')
        return max(_d) if _d else None

    _t0 = time.monotonic()
    atcf_a_data = await asyncio.to_thread(_fetch_adeck, storm_id)
    # Test hook: pretend aid_public hasn't posted the current advisory's OFCL yet by
    # dropping those rows from the fetched deck -- exercises the TCM fallback below
    # against live data. (One-shot filter; a retry re-fetch would restore the rows.)
    if os.environ.get('FB_SIM_OFCL_LAG', '') == '1' and _expected_ofcl is not None and atcf_a_data:
        _cyc_s = f"{_expected_ofcl:%Y%m%d%H}"
        _pre = atcf_a_data.splitlines()
        _kept = [l for l in _pre if not (re.search(r',\s*OFCL\s*,', l) and _cyc_s in l)]
        if len(_kept) != len(_pre):
            atcf_a_data = "\n".join(_kept)
            print(f"[DEBUG] FB_SIM_OFCL_LAG: dropped {len(_pre) - len(_kept)} OFCL rows at "
                  f"cycle {_cyc_s} to simulate a trailing aid_public feed.")
    # RECONCILE: if the freshest OFCL trails the advisory's driving cycle, aid_public simply
    # hasn't posted the new OFCL yet. The TCM (Forecast/Advisory) is issued in the SAME
    # package as the public advisory, so first try synthesizing the missing OFCL rows from
    # it (ofcl_atcf_from_tcm) -- that catches the deck up instantly, with NHC's real
    # positions/winds/radii. Only when the TCM can't supply the cycle do we fall back to
    # re-fetching aid_public a few times; _ofcl_lags_advisory records a persistent lag so
    # the labels get pinned to the cycle we actually plot (see create_plot).
    _ofcl_lags_advisory = False
    if _expected_ofcl is not None:
        _tcm_probed = False
        for _try in range(FB_ADECK_RETRIES + 1):
            _have = _latest_ofcl_dtg(atcf_a_data)
            _have_dt = None
            if _have:
                try:
                    _have_dt = datetime.strptime(_have, '%Y%m%d%H').replace(tzinfo=timezone.utc)
                except ValueError:
                    _have_dt = None
            if _have_dt is not None and _have_dt >= _expected_ofcl:
                if _try:
                    print(f"[DEBUG] A-deck OFCL caught up to cycle {_have} after {_try} retr"
                          f"{'y' if _try == 1 else 'ies'}.")
                break
            if not _tcm_probed:
                _tcm_probed = True
                _syn = None
                try:
                    _tcm_txt0 = await asyncio.to_thread(fetch_nhc_tcm, storm_id)
                    _syn = ofcl_atcf_from_tcm(_tcm_txt0, storm_id, _expected_ofcl) if _tcm_txt0 else None
                except Exception as _se:
                    print(f"[DEBUG] Reconcile: TCM->OFCL synthesis failed "
                          f"({type(_se).__name__}: {_se}).")
                if _syn:
                    atcf_a_data = ((atcf_a_data or '') + '\n' + '\n'.join(_syn)).strip()
                    print(f"[DEBUG] A-deck OFCL cycle {_have or 'n/a'} trails advisory "
                          f"#{_pub_adv.get('adv_nr')} (wants {_expected_ofcl:%Y%m%d%H}) -> "
                          f"spliced {len(_syn)} OFCL rows synthesized from the TCM "
                          f"(issued with the advisory); skipping aid_public retries.")
                    break
                print("[DEBUG] Reconcile: TCM doesn't carry the expected cycle either; "
                      "falling back to aid_public retries.")
            if _try >= FB_ADECK_RETRIES:
                _ofcl_lags_advisory = True
                print(f"[WARN] A-deck OFCL cycle {_have or 'n/a'} still trails advisory "
                      f"#{_pub_adv.get('adv_nr')} (wants {_expected_ofcl:%Y%m%d%H}) after "
                      f"{FB_ADECK_RETRIES} retr{'y' if FB_ADECK_RETRIES == 1 else 'ies'}; "
                      f"labeling the plotted cycle so the header can't outrun the track.")
                break
            print(f"[DEBUG] A-deck OFCL cycle {_have or 'n/a'} trails advisory "
                  f"#{_pub_adv.get('adv_nr')} (wants {_expected_ofcl:%Y%m%d%H}); re-fetching "
                  f"aid_public in {FB_ADECK_RETRY_WAIT_S:.0f}s (try {_try + 1}/{FB_ADECK_RETRIES})...")
            await asyncio.sleep(FB_ADECK_RETRY_WAIT_S)
            _refetched = await asyncio.to_thread(_fetch_adeck, storm_id)
            if _refetched:
                atcf_a_data = _refetched
    print(f"[DEBUG] A-deck phase took {time.monotonic() - _t0:.1f}s")

    # Supplementary model-aid merges: HAFS/HWRF/HMON, the GFS tracker, COAMPS-TC, the whole
    # FBYT family (GFS-driven, ECMWF-driven, GEFS ensemble), ECMWF open-data HRES+ENS, and
    # DeepMind FGN. Every one of them exists to populate df_a for the spaghetti / consensus /
    # intensity products -- nothing below this block reads them for the observed track, the
    # official forecast or the wind radii. Products that draw only those (marine key
    # messages) pass aids=False and skip ~8 minutes of network here, most of it FBYT-e's
    # ECMWF HRES GRIB pull, for guidance that would never reach their canvas.
    if aids:
        # Public UCAR a-deck omits the hurricane models for WPac; pull HAFS-A/-B straight from
        # NOMADS and splice the atcfunix lines into the raw a-deck so they flow through the same
        # parser/registry. Best-effort: empty result just leaves the Atkinson-Holliday fallback.
        _th = time.monotonic()
        hafs_txt = await asyncio.to_thread(_fetch_hafs_nomads, storm_id)
        if hafs_txt:
            atcf_a_data = ((atcf_a_data or '') + '\n' + hafs_txt).strip()
            print(f"[DEBUG] HAFS merge: +{len(hafs_txt.splitlines())} atcfunix lines from NOMADS "
                  f"({time.monotonic() - _th:.1f}s).")
        else:
            print(f"[DEBUG] HAFS merge: nothing from NOMADS ({time.monotonic() - _th:.1f}s).")

        _tg = time.monotonic()
        gfs_txt = await asyncio.to_thread(_fetch_gfs_tracker_nomads, storm_id)
        if gfs_txt:
            atcf_a_data = ((atcf_a_data or '') + '\n' + gfs_txt).strip()
            print(f"[DEBUG] GFS tracker merge: +{len(gfs_txt.splitlines())} AVNO lines from NOMADS "
                  f"({time.monotonic() - _tg:.1f}s).")
        else:
            print(f"[DEBUG] GFS tracker merge: nothing from NOMADS ({time.monotonic() - _tg:.1f}s).")

        # Navy COAMPS-TC (CTCX/CTCI): absent from the public feeds, present in TCGP's fnmoc/ +
        # nrlmry/ side-channels (and the Navy's own ATCF dirs). Splice like HAFS/AVNO above; the
        # existing 'COAMPS-TC' entry in DETERMINISTIC_MODEL_IDS then lights up with no other change.
        _tc = time.monotonic()
        coamps_txt = await asyncio.to_thread(_fetch_coamps_tc_adeck, storm_id, atcf_a_data or '')
        if coamps_txt:
            atcf_a_data = ((atcf_a_data or '') + '\n' + coamps_txt).strip()
            print(f"[DEBUG] COAMPS-TC merge complete: +{len(coamps_txt.splitlines())} CTCX/CTCI "
                  f"lines ({time.monotonic() - _tc:.1f}s).")
        else:
            print(f"[DEBUG] COAMPS-TC merge: no Navy tracker lines from any source "
                  f"({time.monotonic() - _tc:.1f}s).")

        # FBYT -- the FrostByte HOUSE aid (fbyt.py): beta-advection track on GFS deep-layer
        # steering + LGEM-style intensity, initialized from the b-deck fix parsed above. Emits
        # standard ATCF lines spliced like every merge above; the 'FBYT' registry entry, the
        # intensity-chart color, and the a-deck audit then treat it as a first-class aid.
        # Best-effort like the rest: any failure just means no purple line this cycle.
        _tf = time.monotonic()
        try:
            from fbyt import fetch_fbyt_atcf as _fbyt_fetch
            _fb_init = None
            if np.isfinite(lat) and np.isfinite(lon) and vmax != 'N/A':
                try:
                    _fb_dtg = (_bd['time'][-1].strftime('%Y%m%d%H')
                               if (_bd is not None and len(_bd.get('time', [])))
                               else datetime.now(timezone.utc).replace(
                                   minute=0, second=0, microsecond=0).strftime('%Y%m%d%H'))
                except Exception:
                    _fb_dtg = datetime.now(timezone.utc).strftime('%Y%m%d%H')
                _fb_init = {'dtg': _fb_dtg, 'lat': float(lat), 'lon': float(lon),
                            'vmax': float(vmax), 'mslp': (float(mslp) if mslp != 'N/A' else None)}
            if _fb_init:
                fbyt_txt = await asyncio.to_thread(_fbyt_fetch, storm_id, _fb_init)
                if fbyt_txt:
                    atcf_a_data = ((atcf_a_data or '') + '\n' + fbyt_txt).strip()
                    print(f"[DEBUG] FBYT merge: +{len(fbyt_txt.splitlines())} house-aid lines "
                          f"({time.monotonic() - _tf:.1f}s).")
                else:
                    print(f"[DEBUG] FBYT merge: house aid produced nothing "
                          f"({time.monotonic() - _tf:.1f}s).")
                # FBYT-e: the SAME house model, but its steering/intensity environment is the
                # ECMWF HRES (open-data) instead of GFS -- a genuinely independent deterministic
                # house aid (fbyt_e.py -> tech FBYE). Best-effort like every merge here.
                _tfE = time.monotonic()
                try:
                    from fbyt_e import fetch_fbyt_e_atcf as _fbyt_e_fetch
                    fbyt_e_txt = await asyncio.to_thread(_fbyt_e_fetch, storm_id, _fb_init)
                    if fbyt_e_txt:
                        atcf_a_data = ((atcf_a_data or '') + '\n' + fbyt_e_txt).strip()
                        print(f"[DEBUG] FBYT-e merge: +{len(fbyt_e_txt.splitlines())} ECMWF-driven "
                              f"house-aid lines ({time.monotonic() - _tfE:.0f}s).")
                    else:
                        print(f"[DEBUG] FBYT-e merge: nothing this cycle "
                              f"({time.monotonic() - _tfE:.0f}s).")
                except ImportError:
                    print("[DEBUG] FBYT-e merge: fbyt_e.py not present; skipping.")
                except Exception as _fee2:
                    print(f"[DEBUG] FBYT-e merge failed ({type(_fee2).__name__}: {_fee2}); continuing.")
                # FBYT-ens: the house aid re-run through each GEFS member's atmosphere.
                _tfe = time.monotonic()
                try:
                    from fbyt_ensemble import fetch_fbyt_ens_atcf as _fbyt_ens_fetch
                    fbyt_ens_txt = await asyncio.to_thread(_fbyt_ens_fetch, storm_id, _fb_init)
                    if fbyt_ens_txt:
                        atcf_a_data = ((atcf_a_data or '') + '\n' + fbyt_ens_txt).strip()
                        print(f"[DEBUG] FBYT-ens merge: +{len(fbyt_ens_txt.splitlines())} lines "
                              f"({time.monotonic() - _tfe:.0f}s).")
                    else:
                        print(f"[DEBUG] FBYT-ens merge: nothing this cycle "
                              f"({time.monotonic() - _tfe:.0f}s).")
                except ImportError:
                    print("[DEBUG] FBYT-ens merge: fbyt_ensemble.py not present; skipping.")
                except Exception as _fee:
                    print(f"[DEBUG] FBYT-ens merge failed ({type(_fee).__name__}: {_fee}); continuing.")
            else:
                print("[DEBUG] FBYT merge: skipped (no usable initial fix).")
        except ImportError:
            print("[DEBUG] FBYT merge: fbyt.py not present alongside this script; skipping.")
        except Exception as _fe:
            print(f"[DEBUG] FBYT merge failed ({type(_fe).__name__}: {_fe}); continuing.")

        # ECMWF Open Data (IFS HRES + ENS) cyclone tracks -> ECMF deterministic (real oper-tf
        # HRES), EP01..EP50 perturbed + EE00 control (EPS family), EEMN mean. CC-BY-4.0 open
        # feed, ~4h lagged, 0.25 deg. Never raises; '' on any failure. Rows are stamped with
        # the ECMWF CYCLE dtg (so "@18z" labels + the freshness gate stay honest), and the
        # current deck text is passed so official EEMN/EP## rows (NCEP tracker, classified
        # storms) win over the open-data copy instead of interleaving into zigzag tracks.
        _te = time.monotonic()
        try:
            from ecmwf_od import fetch_ecmwf_od_atcf as _ecmwf_fetch
            _ec_init = None
            if np.isfinite(lat) and np.isfinite(lon) and vmax != 'N/A':
                try:
                    _ec_dtg = (_bd['time'][-1].strftime('%Y%m%d%H')
                               if (_bd is not None and len(_bd.get('time', [])))
                               else datetime.now(timezone.utc).replace(
                                   minute=0, second=0, microsecond=0).strftime('%Y%m%d%H'))
                except Exception:
                    _ec_dtg = datetime.now(timezone.utc).strftime('%Y%m%d%H')
                _ec_init = {'dtg': _ec_dtg, 'lat': float(lat), 'lon': float(lon),
                            'vmax': float(vmax), 'mslp': (float(mslp) if mslp != 'N/A' else None),
                            'name': storm_name}
            if _ec_init:
                ecmwf_txt = await asyncio.to_thread(
                    lambda: _ecmwf_fetch(storm_id, _ec_init, existing_deck=atcf_a_data or ''))
                if ecmwf_txt:
                    atcf_a_data = ((atcf_a_data or '') + '\n' + ecmwf_txt).strip()
                    print(f"[DEBUG] ECMWF-OD merge: +{len(ecmwf_txt.splitlines())} lines "
                          f"({time.monotonic() - _te:.1f}s).")
                else:
                    print(f"[DEBUG] ECMWF-OD merge: nothing this cycle "
                          f"({time.monotonic() - _te:.1f}s).")
            else:
                print("[DEBUG] ECMWF-OD merge: skipped (no usable initial fix).")
        except ImportError:
            print("[DEBUG] ECMWF-OD merge: ecmwf_od.py not present; skipping.")
        except Exception as _ee:
            print(f"[DEBUG] ECMWF-OD merge failed ({type(_ee).__name__}: {_ee}); continuing.")

        # Google DeepMind FGN (GDMN mean + F000-F049 members): NHC's public decks carry it for
        # AL/EP, but JTWC's WPac deck is gated, so it never reaches the open RAL feed. The
        # deepmind_fgn module pulls it from Weather Lab's public object storage (hint-URL
        # driven, one-time DevTools harvest -- see the module docstring) and converts whatever
        # format it finds (ATCF/CSV/JSON) into the GDMN/F0xx techs the registry already knows.
        _tg2 = time.monotonic()
        try:
            from deepmind_fgn import fetch_fgn_atcf as _fgn_fetch
            fgn_txt = await asyncio.to_thread(_fgn_fetch, storm_id, storm_name)
            if fgn_txt:
                atcf_a_data = ((atcf_a_data or '') + '\n' + fgn_txt).strip()
                print(f"[DEBUG] DeepMind FGN merge: +{len(fgn_txt.splitlines())} GDMN/F0xx lines "
                      f"({time.monotonic() - _tg2:.1f}s).")
            else:
                print(f"[DEBUG] DeepMind FGN merge: no Weather Lab data "
                      f"({time.monotonic() - _tg2:.1f}s).")
        except ImportError:
            print("[DEBUG] DeepMind FGN merge: deepmind_fgn.py not present; skipping.")
        except Exception as _ge:
            print(f"[DEBUG] DeepMind FGN merge failed ({type(_ge).__name__}: {_ge}); continuing.")

    df_a = pd.DataFrame()
    official_forecast = None
    radii_34, radii_50, radii_64 = {}, {}, {}
    
    if atcf_a_data:
        lines = atcf_a_data.splitlines()
        column_names = ['basin', 'number', 'date', 'technum', 'model', 'fhr', 'lat', 'lon', 'vmax', 'mslp', 'type', 'rad', 'windcode', 'rad1', 'rad2', 'rad3', 'rad4', 'pouter', 'router', 'rmw', 'gust', 'eye', 'subregion', 'maxseas', 'initials', 'dir', 'speed', 'stormname', 'depth', 'seas', 'seacode', 'seas1', 'seas2', 'seas3', 'seas4']
        max_fields = max(len(line.split(',')) for line in lines) if lines else len(column_names)
        if max_fields > len(column_names): column_names.extend([f'extra_{i}' for i in range(len(column_names), max_fields)])
        df_a = pd.read_csv(StringIO(atcf_a_data), header=None, names=column_names[:max_fields], skipinitialspace=True, low_memory=False)
        
        def parse_coord(x):
            try:
                s = str(x).strip()
                if not s or s == 'nan': return np.nan
                val = float(s[:-1]) / 10.0
                if s[-1] in ['S', 'W']: val = -val
                return val
            except: return np.nan
        
        df_a['lat'] = df_a['lat'].apply(parse_coord)
        df_a['lon'] = df_a['lon'].apply(parse_coord)
        df_a['fhr'] = pd.to_numeric(df_a['fhr'], errors='coerce')
        df_a['vmax'] = pd.to_numeric(df_a['vmax'], errors='coerce')
        df_a['mslp'] = pd.to_numeric(df_a['mslp'], errors='coerce')
        df_a['model'] = df_a['model'].astype(str).str.strip()

        # With aids=False the deck carries only the official forecast + radii, so writing
        # it out would leave a thin adeck_*.dat next to the outputs and -- worse -- bank a
        # guidance-free snapshot in the rolling archive that no verification pass can
        # compare against a full one. Skip the dump, the archive roll and the tech audit.
        if aids:
            # A-deck source audit. The a-deck is fetched into memory (never written to disk), so
            # there's nothing local to grep. Dump the raw feed next to the outputs and print every
            # tech ID it actually carries, flagging whether the hurricane models / NAVGEM that JTWC
            # cites are even present in THIS (public UCAR) mirror. If they're missing here, no
            # registry change will surface them -- the feed itself doesn't have them.
            try:
                os.makedirs(OUTPUT_DIR, exist_ok=True)
                _raw_path = os.path.join(OUTPUT_DIR, f'adeck_{storm_id.lower()}.dat')
                with open(_raw_path, 'w') as _fh:
                    _fh.write(atcf_a_data)
                # Roll a numbered snapshot into the per-storm archive under data/, so the
                # deck's whole evolution is kept (not just this run's latest) for verification
                # and replays. Best-effort; a full DATA_DIR must never break the render.
                try:
                    import fb_adeck_archive
                    _arch = fb_adeck_archive.archive_adeck(atcf_a_data, storm_id)
                    if _arch:
                        _apath, _created = _arch
                        print(f"[DEBUG] A-deck archive: "
                              f"{'+snapshot' if _created else 'unchanged since last run'} "
                              f"-> {_apath}")
                except Exception as _ae:
                    print(f"[DEBUG] A-deck archive skipped: {_ae}")
                _ids = sorted(df_a['model'].dropna().astype(str).str.strip().unique())
                _wanted = {'HFSA': 'HAFS-A', 'HFSB': 'HAFS-B', 'HFAI': 'HAFS-A(int)',
                           'HFBI': 'HAFS-B(int)', 'NVGM': 'NAVGEM', 'NVGI': 'NAVGEM(int)',
                           'AVNO': 'GFS', 'HWRF': 'HWRF', 'HMON': 'HMON', 'ECMF': 'ECMWF',
                           'CTCX': 'COAMPS-TC', 'CTCI': 'COAMPS-TC(int)',
                           'COTC': 'COAMPS-TC(NAVGEM)', 'FBYT': 'FBYT (house)',
                           'FBYE': 'FBYT-e',
                           'GDMN': 'DeepMind', 'GDMI': 'DeepMind(int)', 'GNCM': 'GenCast',
                           'FBY2': 'FBYT-dry', 'FEMN': 'FBYT ens mean',
                           'DSHP': 'Decay-SHIPS', 'SHIP': 'SHIPS', 'LGEM': 'LGEM',
                           'ICON': 'Int consensus', 'IVCN': 'Int consensus'}
                _found = {k: v for k, v in _wanted.items() if k in _ids}
                _missing = {k: v for k, v in _wanted.items() if k not in _ids}
                _has_fbyt = 'FBYT' in _ids
                print("\n" + "=" * 68)
                print(f"  A-DECK DATA FILE  ->  {_raw_path}")
                print(f"  Raw ATCF model guidance for {storm_id}: {len(_ids)} tech IDs"
                      f"{', including FBYT' if _has_fbyt else ''}. Open in any text editor.")
                print("=" * 68 + "\n")
                print(f"[DEBUG] A-deck tech IDs present: {_ids}")
                print(f"[DEBUG] Key aids FOUND in feed:   {sorted(set(_found.values()))}")
                print(f"[DEBUG] Key aids MISSING in feed: {sorted(set(_missing.values()))}")
            except Exception as _e:
                print(f"[DEBUG] A-deck audit skipped: {_e}")
        else:
            print("[DEBUG] A-deck dump / archive / audit skipped "
                  "(aids=False: official forecast + radii only).")

        df_a = df_a[(df_a['lat'].notna()) & (df_a['lon'].notna())]
        df_a = df_a[(df_a['lat'] != 0.0) | (df_a['lon'] != 0.0)]
        
        # STORMNAME -- but only from the cycles that belong to the system being plotted.
        # The aggregated a<basin><num><year>.dat holds EVERY system that wore an invest
        # number this season in ONE file (90-99 recycle all season), so scanning the whole
        # frame and taking the first hit returns the OLDEST system's name. Seen in the
        # WPac, where the August 97W came out titled HAISHEN off a single UKM row at
        # 2026071312 left behind by the July 97W that went on to be named; AL/EP recycle
        # 90-99 the same way. Walk back from the newest cycle, at most NAME_WINDOW_H hours,
        # newest cycle wins, and reject the ATCF placeholders -- including the bare
        # number+basin form ('96E', '97L'), which some aids write into the field.
        if 'stormname' in df_a.columns and storm_name == 'INVEST':
            NAME_WINDOW_H = 48
            _cyc = pd.to_datetime(
                pd.to_numeric(df_a['date'], errors='coerce').astype('Int64').astype(str),
                format='%Y%m%d%H', errors='coerce')
            _newest = _cyc.max()
            if pd.notna(_newest):
                _cand = pd.DataFrame({'cyc': _cyc, 'name': df_a['stormname']})
                _cand = _cand[_cand['cyc'] >= _newest - pd.Timedelta(hours=NAME_WINDOW_H)]
                _cand = _cand.sort_values('cyc', ascending=False, kind='mergesort')
                valid_names = _cand['name'].dropna().astype(str).str.strip().unique()
                for n in valid_names:
                    if n.upper() in ('INVEST', 'NONAME', 'NN', '', 'NAN'):
                        continue
                    if re.fullmatch(r'\d+[A-Z]?', n.upper()):
                        continue
                    storm_name = n.upper()
                    print(f"[DEBUG] A-deck STORMNAME within {NAME_WINDOW_H}h of "
                          f"{_newest:%Y%m%d%H}Z: {storm_name}", flush=True)
                    break

        jtwc_df = df_a[(df_a['model'].isin(['OFCL', 'JTWC'])) & (df_a['fhr'] >= 0)]
        if not jtwc_df.empty:
            latest_date = jtwc_df['date'].max()
            ofcl_all = jtwc_df[jtwc_df['date'] == latest_date].sort_values('fhr')
            # NHC's OFCL writes one row PER WIND THRESHOLD (rad = 34/50/64) at each tau, so
            # the raw frame carries every forecast hour up to three times. Collapse to one
            # row per hour for the track; the sibling rows are harvested for radii below.
            ofcl = ofcl_all.drop_duplicates(subset=['fhr'], keep='first')
            try: init_dt = datetime.strptime(str(int(latest_date)), '%Y%m%d%H').replace(tzinfo=timezone.utc)
            except: init_dt = datetime.now(timezone.utc)

            official_forecast = {
                'lat': ofcl['lat'].values, 'lon': ofcl['lon'].values,
                'fhr': ofcl['fhr'].values, 'vmax': ofcl['vmax'].values,
                'mslp': ofcl['mslp'].values, 'init': init_dt
            }
            # Carry the reconcile verdict + the up-front public advisory forward so create_plot
            # can (a) reuse the advisory it already fetched and (b) pin the header to THIS OFCL
            # cycle if aid_public never caught up (so the "Advisory #N" label can't outrun it).
            official_forecast['ofcl_lags_advisory'] = bool(_ofcl_lags_advisory)
            if _pub_adv is not None:
                official_forecast['pub_adv'] = _pub_adv
            print(f"[DEBUG] Successfully extracted Official NHC Forecast (OFCL) from A-Deck "
                  f"({len(ofcl)} taus).")
            # OFCL's per-threshold rows carry NHC's REAL quadrant wind radii (rad1..rad4 in
            # NE/SE/SW/NW order) -- the same data the TCM text publishes. Load them so the
            # wedges draw official values instead of the Holland synthetic fallback.
            try:
                _radii_ad = {}
                for _, _r in ofcl_all.iterrows():
                    _thr = pd.to_numeric(_r.get('rad'), errors='coerce')
                    if _thr not in (34.0, 50.0, 64.0):
                        continue
                    _quads = [pd.to_numeric(_r.get(_k), errors='coerce')
                              for _k in ('rad1', 'rad2', 'rad3', 'rad4')]
                    _quads = [float(_q) if np.isfinite(_q) else 0.0 for _q in _quads]
                    if any(_q > 0 for _q in _quads):
                        _radii_ad.setdefault(int(_r['fhr']), {})[int(_thr)] = _quads
                if _radii_ad:
                    official_forecast['radii'] = _radii_ad
                    print(f"[DEBUG] Official wind radii harvested from OFCL rows: "
                          f"{len(_radii_ad)} taus.")
            except Exception as _re:
                print(f"[DEBUG] OFCL radii harvest skipped: {_re}")
        else:
            print("[DEBUG] Official forecast not in A-Deck.")

        print(f"[DEBUG] Successfully parsed A-Deck models.")
    else:
        print("[DEBUG] Failed to fetch A-Deck. Models will not be plotted.")

    # --- OFFICIAL FORECAST: A-deck -> TCM text -> KMZ, each tried INDEPENDENTLY -----------
    # This chain used to live INSIDE `if atcf_a_data:`, so the fallback written for "the
    # a-deck exists but carries no OFCL rows" could never fire for "there is no a-deck at
    # all". That is not hypothetical: on 2026-08-04 every WPac a-deck mirror was down at
    # once (RAL served a 0-byte 200, metoc 403'd, NHC 404'd) and the marine chart drew
    # "No official forecast track issued yet" over a 110-kt typhoon whose warning was live
    # the whole time. NHC's aid_public mirror is far steadier than JTWC's, so this is the
    # rarer failure here -- but the forecast should not be hostage to the guidance deck.
    # Ported from tropical_wpac.py; see that file for the full write-up.
    if not _forecast_has_track(official_forecast):
        print("[DEBUG] No official forecast from the A-Deck. Attempting NHC Forecast/Advisory (TCM) fetch...")
        success_cone = False
        try:
            _tcm_text = await asyncio.to_thread(fetch_nhc_tcm, storm_id)
            parsed_tcm = parse_nhc_tcm_text(_tcm_text) if _tcm_text else None
            if parsed_tcm is not None and len(parsed_tcm['fhr']) >= 2:
                # Staleness gate: the TCM product slots keep serving a storm's FINAL
                # advisory long after it dies, so a match alone isn't proof of currency.
                # FB_ALLOW_STALE=1 bypasses this (testing against archived storms).
                _age_h = (datetime.now(timezone.utc) - parsed_tcm['init']).total_seconds() / 3600.0
                if _age_h > 36 and os.environ.get('FB_ALLOW_STALE', '') != '1':
                    print(f"[DEBUG] NHC TCM found but is {_age_h:.0f}h old -> treating as "
                          f"stale (set FB_ALLOW_STALE=1 to accept).")
                else:
                    official_forecast = parsed_tcm
                    print(f"[DEBUG] NHC official forecast parsed from TCM: "
                          f"{len(parsed_tcm['fhr'])} pts, fhr {parsed_tcm['fhr'].astype(int).tolist()}, "
                          f"vmax {np.nan_to_num(parsed_tcm['vmax']).astype(int).tolist()} "
                          f"(advisory {parsed_tcm.get('adv_nr')}).")
                    success_cone = True
        except Exception as _tce:
            print(f"[DEBUG] NHC TCM fetch/parse failed: {_tce}")

        if not success_cone:
            print("[DEBUG] Could not parse an official forecast from the A-Deck "
                  "or the NHC TCM text; will rely on KMZ geometry / consensus "
                  "centerline below.")

    # --- NHC official CONE polygon + TRACK line (KMZ), fetched INDEPENDENTLY --------
    # The cone map wants NHC's real uncertainty polygon and official centerline. Those
    # live in the storm_graphics API KMZ products -- never in the A-deck or the TCM text --
    # so they must be fetched on their own. We always try, and only ATTACH geometry: an
    # existing TCM/A-deck forecast (which carries per-tau winds) is kept as the
    # centerline/labels.
    if not (official_forecast and official_forecast.get('cone_polys')):
        try:
            _cone_polys, _kpts, _klines = [], [], []
            _cone_url = f"https://www.nhc.noaa.gov/storm_graphics/api/{storm_id.upper()}_CONE_latest.kmz"
            print(f"[DEBUG] Fetching NHC official cone KMZ: {_cone_url}")
            _cr = requests.get(_cone_url, timeout=15, headers={'User-Agent': 'Mozilla/5.0'})
            if _cr.status_code == 200 and len(_cr.content) > 1000 and _cr.content[:2] == b'PK':
                _cp = os.path.join(OUTPUT_DIR, f"{storm_id}_NHC_official_cone.kmz")
                with open(_cp, 'wb') as _f:
                    _f.write(_cr.content)
                kmz_file = _cp
                _pc = parse_nhc_kmz(_cp) or {}
                _cone_adv = _pc.get('adv_nr')
                _cone_polys = _pc.get('polys', []) or []
                _kpts = _pc.get('points', []) or []
                _klines = _pc.get('lines', []) or []
                print(f"[DEBUG] Cone KMZ: {len(_cone_polys)} polygon(s), {len(_kpts)} pt(s), {len(_klines)} line(s).")
            else:
                print(f"[DEBUG] Cone KMZ returned no usable ZIP (status={_cr.status_code}, {len(_cr.content)} bytes).")

            # Companion TRACK KMZ -> the official centerline ("the line") plus the
            # forecast-point placemarks (each carries 'Valid at:'/'Maximum Wind:' labels).
            # The CONE KMZ is polygon-only, so this is where the track comes from.
            if not _klines and not _kpts:
                for _turl in (
                    f"https://www.nhc.noaa.gov/storm_graphics/api/{storm_id.upper()}_TRACK_latest.kmz",
                ):
                    try:
                        print(f"[DEBUG] Fetching companion track KMZ: {_turl}")
                        _tr = requests.get(_turl, timeout=10, headers={'User-Agent': 'Mozilla/5.0'})
                        if _tr.status_code == 200 and len(_tr.content) > 500 and _tr.content[:2] == b'PK':
                            _tp = os.path.join(OUTPUT_DIR, f"{storm_id}_NHC_official_track.kmz")
                            with open(_tp, 'wb') as _tf:
                                _tf.write(_tr.content)
                            _tpar = parse_nhc_kmz(_tp) or {}
                            _kpts = _tpar.get('points', []) or _kpts
                            _klines = _tpar.get('lines', []) or _klines
                            _cone_polys = _cone_polys or (_tpar.get('polys', []) or [])
                            if _cone_adv is None:
                                _cone_adv = _tpar.get('adv_nr')
                            print(f"[DEBUG] Track KMZ: {len(_kpts)} pt(s), {len(_klines)} line(s).")
                            break
                    except Exception:
                        pass

            if _forecast_has_track(official_forecast):
                # Keep the warning/A-deck forecast (per-tau winds); only add the geometry.
                if _cone_polys:
                    official_forecast['cone_polys'] = _cone_polys
                    official_forecast['cone_adv_nr'] = _cone_adv
                    print(f"[DEBUG] Attached {len(_cone_polys)} official cone polygon(s) to existing forecast "
                          f"(KMZ advisory {official_forecast.get('cone_adv_nr')}).")
                if _klines:
                    official_forecast['official_line'] = _klines
                    print(f"[DEBUG] Stored {len(_klines)} official track line(s) from KMZ.")
            else:
                # No usable forecast points yet -> build one from the KMZ geometry.
                _iv = float(vmax) if ((not isinstance(vmax, str)) and np.isfinite(vmax)) else 35.0
                if _kpts or _klines:
                    _of_kmz = kmz_official_forecast({'points': _kpts, 'lines': _klines, 'polys': _cone_polys}, _iv, None)
                    if _of_kmz is not None:
                        _of_kmz['cone_polys'] = _cone_polys
                        _of_kmz['cone_adv_nr'] = _cone_adv
                        official_forecast = _of_kmz
                        print(f"[DEBUG] Full official forecast from KMZ: {len(_of_kmz['fhr'])} pt(s) + {len(_cone_polys)} polygon(s).")
                elif _cone_polys:
                    official_forecast = {'lat': np.array([]), 'lon': np.array([]), 'fhr': np.array([]),
                                         'vmax': np.array([]), 'mslp': np.array([]),
                                         'init': synoptic_floor(datetime.now(timezone.utc)),
                                         'cone_polys': _cone_polys, 'source': 'kmz-cone-only'}
                    print(f"[DEBUG] Official cone polygon(s) only ({len(_cone_polys)}); centerline stays consensus.")
                else:
                    print("[DEBUG] No official KMZ geometry available -> self-drawn cone will be used.")
        except Exception as _ke:
            print(f"[DEBUG] Official cone/track KMZ fetch skipped: {_ke}")

    # --- Fill in the advisory's issuance time, advisory number, 12-ft-seas radii and
    #     TCM wind radii for the advisory panel. The A-deck and KMZ paths don't carry
    #     these, so read them from the NHC Forecast/Advisory text (best-effort, guarded;
    #     skipped when the forecast itself already CAME from the TCM). ---
    if official_forecast is not None and official_forecast.get('source') != 'tcm' \
            and (not official_forecast.get('disseminated')
                 or official_forecast.get('seas12') is None
                 or not official_forecast.get('radii')):
        try:
            _tcm_text2 = await asyncio.to_thread(fetch_nhc_tcm, storm_id)
            _tcm2 = parse_nhc_tcm_text(_tcm_text2) if _tcm_text2 else None
            if _tcm2 is not None:
                # Only trust headers from the advisory matching this forecast's cycle
                # (the TCM slots serve a dead storm's final advisory indefinitely).
                _dt_gap_h = abs((_tcm2['init'] - official_forecast.get(
                    'init', _tcm2['init'])).total_seconds()) / 3600.0
                if _dt_gap_h <= 9 or os.environ.get('FB_ALLOW_STALE', '') == '1':
                    if _tcm2.get('disseminated') and not official_forecast.get('disseminated'):
                        official_forecast['disseminated'] = _tcm2['disseminated']
                        print(f"[DEBUG] NHC advisory issued: {_tcm2['disseminated'].strftime('%d%H%MZ %b %Y')}")
                    if _tcm2.get('adv_nr') is not None and official_forecast.get('adv_nr') is None:
                        official_forecast['adv_nr'] = _tcm2['adv_nr']
                    if _tcm2.get('seas12') and official_forecast.get('seas12') is None:
                        official_forecast['seas12'] = _tcm2['seas12']
                        print(f"[DEBUG] NHC 12-ft seas radii (hour 0): {_tcm2['seas12']} nm")
                    if _tcm2.get('radii') and not official_forecast.get('radii'):
                        official_forecast['radii'] = _tcm2['radii']
                        print(f"[DEBUG] NHC TCM wind radii attached ({len(_tcm2['radii'])} taus).")
                    if _tcm2['init'] and official_forecast.get('source') in ('kmz', 'kmz-cone-only'):
                        official_forecast['init'] = _tcm2['init']
                else:
                    print(f"[DEBUG] NHC TCM header cycle differs by {_dt_gap_h:.0f}h from "
                          f"the forecast init -> header fill skipped.")
        except Exception as _de:
            print(f"[DEBUG] advisory-header lookup skipped: {_de}")

    # --- Reconcile the initial fix against the A-deck (current & authoritative) ---
    # Model guidance initializes from the current analysis, so the A-deck fhr=0 rows
    # are the reliable "current position/intensity". Tropycal's b-deck can hand back a
    # STALE, recycled invest sharing the same ID (e.g. an old WP95 from months ago) —
    # that is what placed the marker ~25 deg from the guidance at the wrong intensity.
    # Prefer the A-deck fix outright; only keep Tropycal's values if there's no t=0 row.
    # fhr=0 rows exist at EVERY historical cycle in the deck (CARQ writes one per 6 h
    # since genesis), so a median across ALL of them lands mid-track -- e.g. 12.0N/158.5E
    # while the storm was really at 12.7N/152.2E -- and that phantom "current" fix then
    # discarded the REAL b-deck observations as stale. Restrict to the NEWEST cycle first
    # so a_lat/a_lon/a_vmax below are the actual current analysis.
    _fix_src = None
    if not df_a.empty:
        init_rows = df_a[df_a['fhr'] == 0]
        if not init_rows.empty:
            _d0 = pd.to_numeric(init_rows['date'].astype(str).str.strip(), errors='coerce')
            if _d0.notna().any():
                init_rows = init_rows[_d0 == _d0.max()]
        if not init_rows.empty:
            # CARQ is JTWC's official current analysis; prefer it, else use all t=0 aids.
            carq = init_rows[init_rows['model'].astype(str).str.strip() == 'CARQ']
            src = carq if not carq.empty else init_rows
            a_lat = src['lat'].median()
            a_lon = src['lon'].median()
            _v = src['vmax'][src['vmax'] > 0]
            _p = src['mslp'][src['mslp'] > 0]
            a_vmax = _v.median() if not _v.empty else np.nan
            a_mslp = _p.median() if not _p.empty else np.nan

            # If the Tropycal fix sits far from the A-deck consensus, its whole observed
            # track is the wrong/old storm -> discard it so we don't draw a stale track or
            # compute bogus motion from it.
            if len(obs_lats) > 0 and np.isfinite(a_lat) and np.isfinite(a_lon):
                d_deg = math.hypot(float(obs_lats[-1]) - a_lat, float(obs_lons[-1]) - a_lon)
                if d_deg > 3.0:   # ~330 km; a genuine current fix won't sit this far off
                    print(f"[DEBUG] Tropycal fix {float(obs_lats[-1]):.1f}N/{float(obs_lons[-1]):.1f}E "
                          f"disagrees with A-deck {a_lat:.1f}N/{a_lon:.1f}E by {d_deg:.1f} deg "
                          f"-> discarding stale b-deck observations.")
                    obs_lats, obs_lons = np.array([]), np.array([])
                    obs_vmax = np.array([])

            if np.isfinite(a_lat) and np.isfinite(a_lon):
                lat, lon = a_lat, a_lon
            # POSITION stays A-deck (guards against a stale/recycled b-deck fix). But the
            # official b-deck/warning wind (from Tropycal) is the authority for TD/TS/typhoon
            # classification, so keep it when the b-deck fix wasn't discarded as stale above;
            # only fall back to the CARQ objective analysis when Tropycal gave nothing usable.
            # (This is what made 09W read 30 kt / TD here while the outlook — reading the same
            # b-deck — correctly showed 35 kt / TS.)
            _bdeck_ok = (not isinstance(vmax, str)) and np.isfinite(vmax) and len(obs_lats) > 0
            if _bdeck_ok and np.isfinite(a_vmax) and abs(float(vmax) - float(a_vmax)) >= 1:
                print(f"[DEBUG] Preferring official b-deck intensity {float(vmax):.0f}kt "
                      f"over A-deck CARQ {float(a_vmax):.0f}kt for classification.")
            if np.isfinite(a_vmax) and not _bdeck_ok:
                vmax = a_vmax
            _bmslp_ok = (not isinstance(mslp, str)) and np.isfinite(mslp) and len(obs_lats) > 0
            if np.isfinite(a_mslp) and not _bmslp_ok:
                mslp = a_mslp
            _fix_src = 'b-deck/official' if _bdeck_ok else 'A-deck CARQ'
        elif np.isnan(lat):
            print("[DEBUG] No A-deck fhr=0 rows and no Tropycal fix; initial position unknown.")

    # NHC's official advisory analysis (hour 0) is the AUTHORITY for the current position
    # AND intensity: prefer it over the A-deck CARQ / b-deck. Anchoring here puts the
    # current-position marker ON the official track instead of ~1 deg behind it at the
    # offset aid fix. This sits OUTSIDE the A-deck guard above -- it must still apply when
    # there is no a-deck at all, which is the whole point of the fallback chain.
    _o0 = _official_fhr0(official_forecast)
    if _o0 is not None:
        _o_lat, _o_lon, _o_vmax, _o_mslp = _o0
        lat, lon = _o_lat, _o_lon
        if np.isfinite(_o_vmax) and _o_vmax > 0:
            vmax = _o_vmax
        if np.isfinite(_o_mslp) and _o_mslp > 0:
            mslp = _o_mslp
        _fix_src = 'NHC official advisory (hour-0)'
    if _fix_src is not None and np.isfinite(lat) and np.isfinite(lon):
        try:
            _vtxt = f"{int(round(float(vmax)))}kt"
        except Exception:
            _vtxt = f"{vmax}kt"
        print(f"[DEBUG] Initial fix: {lat:.1f}N {lon:.1f}E {_vtxt} "
              f"(position + intensity: {_fix_src})")


    print("[DEBUG] --- ATCF PARSING COMPLETE ---\n")

    # Load JTWC's ACTUAL wind radii (parsed from the warning) into the per-threshold dicts,
    # keyed by integer tau. These drive the wedges directly; the synthetic solver is only a
    # gap-filler beyond JTWC's radii horizon. Also stash them on the forecast so the 50-kt set
    # reaches create_plot without changing its signature.
    if official_forecast and isinstance(official_forecast.get('radii'), dict):
        _rc = {34: 0, 50: 0, 64: 0}
        for _tau, _thr_map in official_forecast['radii'].items():
            for _thr, _quad in _thr_map.items():
                _dst = {34: radii_34, 50: radii_50, 64: radii_64}.get(int(_thr))
                if _dst is not None:
                    _dst[int(_tau)] = list(_quad)
                    _rc[int(_thr)] = _rc.get(int(_thr), 0) + 1
        print(f"[DEBUG] NHC wind radii parsed: 34kt@{_rc[34]} taus, "
              f"50kt@{_rc[50]}, 64kt@{_rc[64]} (source: NHC TCM/OFCL).")
    if official_forecast is not None:
        official_forecast['radii'] = {34: radii_34, 50: radii_50, 64: radii_64}

    return np.array(obs_lats), np.array(obs_lons), lat, lon, vmax, mslp, storm_name, df_a, official_forecast, radii_34, radii_64, kmz_file, np.asarray(obs_vmax, dtype=float)

def get_category_label(vmax_kt):
    if vmax_kt < 34: return 'D'
    elif vmax_kt < 64: return 'S'
    elif vmax_kt < 83: return '1'
    elif vmax_kt < 96: return '2'
    elif vmax_kt < 113: return '3'
    elif vmax_kt < 137: return '4'   # Cat 4 (113-136 kt)
    else: return '5'                 # Cat 5 (>= 137 kt)


def _forecast_has_track(fc):
    """True if a forecast dict carries at least two points beyond hour 0 (i.e. a drawable cone)."""
    if not fc:
        return False
    try:
        fh = np.asarray(fc.get('fhr', []), dtype=float)
    except Exception:
        return False
    return int(np.count_nonzero(fh > 0)) >= 2


def build_consensus_forecast(member_tracks, lat, lon, initial_vmax, initial_mslp, init_dt=None):
    """Mean position/intensity of the available model members at standard forecast hours.

    Returns an official_forecast-shaped dict used as the cone centerline when JTWC's
    official forecast can't be retrieved from the public feeds. Returns None if too few
    members are available. Each member is interpolated only within its own valid range
    (no extrapolation) and combined with nan-aware means, so members that end early don't
    distort the later hours.
    """
    # Cap at 120h: JTWC's cone is a 5-day product, and beyond ~120h only a handful of
    # global-ensemble members still track the system, which produced a sparse, unmarked
    # cone lobe. Every retained hour here is also a key in the cone-radii marker table.
    std_hours = np.array([0, 12, 24, 36, 48, 60, 72, 96, 120], dtype=float)

    def _interp_masked(hours, fh_full, y_full):
        mm = np.isfinite(fh_full) & np.isfinite(y_full)
        if int(mm.sum()) < 2:
            return np.full(hours.shape, np.nan)
        o = np.argsort(fh_full[mm])
        return np.interp(hours, fh_full[mm][o], y_full[mm][o], left=np.nan, right=np.nan)

    # Reference longitude for dateline unwrapping (see the anchor in the loop below).
    try:
        _ref_lon_c = float(lon)
    except (TypeError, ValueError):
        _ref_lon_c = np.nan

    lat_stack, lon_stack, vmax_stack, mslp_stack = [], [], [], []
    for tr in member_tracks.values():
        fh = np.asarray(tr.get('fhr', []), dtype=float)
        la = np.asarray(tr.get('lat', []), dtype=float)
        lo = np.asarray(tr.get('lon', []), dtype=float)
        vm = np.asarray(tr.get('vmax', []), dtype=float)
        mp = np.asarray(tr.get('mslp', []), dtype=float)
        n = min(len(fh), len(la), len(lo))
        if n < 2:
            continue
        fh, la, lo = fh[:n], la[:n], lo[:n]
        # Anchor this member's longitudes to the current fix BEFORE interpolating or
        # averaging. Raw ATCF longitudes are discontinuous at the dateline: a member
        # stepping 179.9W -> 179.9E arrives as -179.9 -> +179.9, so _interp_masked
        # sweeps it 360 deg the WRONG WAY through 0, and the nanmean below averages
        # +179 and -179 to 0 -- the Gulf of Guinea. The post-hoc unwrap applied to
        # consensus_forecast['lon'] downstream cannot undo this: by then the mean has
        # already been taken in a broken frame.
        # Only reachable in a basin that touches 180. Observed on CP902026 (2026-07-17,
        # invest at 13.3N 165.8W tracking WNW): the consensus came out with points at
        # 156.2W and 230.1W on a track that never leaves 165-180W. The Atlantic twin
        # has the identical defect but can never trip it.
        if np.isfinite(_ref_lon_c):
            lo = _unwrap_lons_to_ref(lo, _ref_lon_c)
        vm = vm[:n] if len(vm) >= n else np.full(n, np.nan)
        mp = mp[:n] if len(mp) >= n else np.full(n, np.nan)
        # Sentinel intensity: many trackers report mslp=0 (and sometimes vmax=0) when they
        # carry a POSITION but no valid intensity. Those 0s are FINITE, so _interp_masked would
        # treat them as data and the nanmean below collapses the consensus MSLP to an absurd
        # ~800 hPa for a 30-40 kt system. Mask anything outside physical TC bounds to NaN.
        vm = np.where((vm > 0.0) & (vm < 250.0), vm, np.nan)
        mp = np.where((mp >= 870.0) & (mp <= 1030.0), mp, np.nan)
        if int((np.isfinite(fh) & np.isfinite(la) & np.isfinite(lo)).sum()) < 2:
            continue
        lat_stack.append(_interp_masked(std_hours, fh, la))
        lon_stack.append(_interp_masked(std_hours, fh, lo))
        vmax_stack.append(_interp_masked(std_hours, fh, vm))
        mslp_stack.append(_interp_masked(std_hours, fh, mp))

    if len(lat_stack) < 3:
        return None
    lat_arr, lon_arr = np.vstack(lat_stack), np.vstack(lon_stack)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mean_lat = np.nanmean(lat_arr, axis=0)
        mean_lon = np.nanmean(lon_arr, axis=0)
        mean_vmax = np.nanmean(np.vstack(vmax_stack), axis=0)
        mean_mslp = np.nanmean(np.vstack(mslp_stack), axis=0)

    # Require each retained hour to be backed by a solid share of the ensemble, so a couple
    # of far-running outliers can't drag the centerline into a thin, unreliable extension.
    counts = np.sum(np.isfinite(lat_arr) & np.isfinite(lon_arr), axis=0)
    min_members = max(3, int(round(0.25 * len(lat_stack))))
    keep = np.isfinite(mean_lat) & np.isfinite(mean_lon) & (counts >= min_members)
    if int(keep.sum()) < 2:
        return None
    fhr = std_hours[keep]
    mean_lat, mean_lon = mean_lat[keep], mean_lon[keep]
    mean_vmax, mean_mslp = mean_vmax[keep], mean_mslp[keep]

    # Anchor the start to the observed current fix when we have one. The tau=0 point is the
    # ANALYSIS: force position AND intensity to the observed JTWC values so no model data
    # bleeds into t=0 (only the tau>0 forecast points are the multi-model mean).
    if not np.isnan(lat) and not np.isnan(lon):
        if fhr[0] == 0:
            mean_lat[0], mean_lon[0] = lat, lon
            mean_vmax[0] = float(initial_vmax)
            try:
                if str(initial_mslp) not in ('N/A', 'nan', 'None'):
                    mean_mslp[0] = float(initial_mslp)
            except Exception:
                pass
        else:
            fhr = np.insert(fhr, 0, 0.0)
            mean_lat = np.insert(mean_lat, 0, lat)
            mean_lon = np.insert(mean_lon, 0, lon)
            mean_vmax = np.insert(mean_vmax, 0, float(initial_vmax))
            mean_mslp = np.insert(mean_mslp, 0, np.nan)

    try:
        fallback_mslp = float(initial_mslp) if str(initial_mslp) not in ('N/A', 'nan', 'None') else 1005.0
    except Exception:
        fallback_mslp = 1005.0
    mean_vmax = np.where(np.isfinite(mean_vmax), mean_vmax, float(initial_vmax))
    # Where the ensemble carried NO valid member pressure at an hour (all sentinels masked out),
    # derive a physical MSLP from the consensus WIND (Atkinson-Holliday) rather than a flat
    # fallback -- it stays consistent with the plotted vmax instead of showing a garbage value.
    _wind_mslp = pmin_from_vmax_ah(mean_vmax)
    mean_mslp = np.where(np.isfinite(mean_mslp), mean_mslp, _wind_mslp)
    mean_mslp = np.where(np.isfinite(mean_mslp), mean_mslp, fallback_mslp)
    # Time-stamp the consensus at a real synoptic hour (00Z/12Z), NOT wall-clock "now", so
    # the forecast points land on 00Z/12Z like JTWC's 12-hourly track (e.g. 01/12Z, 02/00Z,
    # ...). The global-ensemble members that feed the consensus are themselves initialized at
    # these synoptic cycles, so this is also the physically correct valid time.
    if init_dt is None:
        _now = datetime.now(timezone.utc)
        init_dt = _now.replace(hour=(12 if _now.hour >= 12 else 0), minute=0, second=0, microsecond=0)
    return {'lat': mean_lat, 'lon': mean_lon, 'fhr': fhr, 'vmax': mean_vmax,
            'mslp': mean_mslp, 'init': init_dt}


# A-deck tech IDs whose rows carry trustworthy vortex-scale quadrant wind radii. These are the
# same vortex-resolving hurricane models FrostByte already trusts for MSLP (MSLP_MODEL_DONORS):
# HAFS-A/-B, HWRF, HMON, COAMPS-TC -- and their 6-h interpolated 'early' siblings. The global
# and ensemble members (GFS/ECMWF/GEFS/EPS...) do not resolve an eyewall and either omit radii
# or report unreliable ones, so they are deliberately excluded from the radii mean.
RADII_DONOR_TECH_IDS = ('HFSA', 'HFAI', 'HFSB', 'HFBI', 'HWRF', 'HWFI',
                        'HMON', 'HMNI', 'CTCX', 'CTCI', 'COTC', 'COTI')

def build_consensus_radii(df_a, std_hours):
    """Multi-model quadrant wind-radii consensus (nm; NE, SE, SW, NW) at the cone's std taus.

    Averages the real rad1..rad4 the vortex-resolving hurricane models publish in the a-deck
    (see RADII_DONOR_TECH_IDS) per quadrant / tau / threshold, so the consensus cone's wedges
    are a genuine multi-model wind field rather than a single parametric guess. Returns a
    threshold-major dict {34:{tau:[NE,SE,SW,NW]}, 50:{...}, 64:{...}} shaped exactly like
    official_forecast['radii'], so it drops straight into the cone's _radii_at lookup. Taus /
    thresholds no donor model covers are simply absent -> the caller's climatological estimator
    (estimate_wind_radii_climo) fills them at draw time.

    Only each donor's freshest cycle is used, and a quadrant a model reports as 0 (no wind that
    far in that direction) is treated as missing rather than averaged in as a hard zero."""
    need = ('model', 'fhr', 'rad', 'rad1', 'rad2', 'rad3', 'rad4', 'date')
    if df_a is None or len(df_a) == 0 or any(c not in getattr(df_a, 'columns', []) for c in need):
        return {}
    d = df_a[df_a['model'].astype(str).str.strip().isin(RADII_DONOR_TECH_IDS)].copy()
    if d.empty:
        return {}
    for _c in ('fhr', 'rad', 'rad1', 'rad2', 'rad3', 'rad4', 'date'):
        d[_c] = pd.to_numeric(d[_c], errors='coerce')
    # Keep only each donor model's newest init so a stale earlier cycle can't skew the mean.
    d = d[d['date'] == d.groupby(d['model'].astype(str).str.strip())['date'].transform('max')]
    std = {int(round(float(h))) for h in np.asarray(std_hours, dtype=float) if np.isfinite(h)}
    accum = {34: {}, 50: {}, 64: {}}   # thr -> tau -> list of per-model [NE,SE,SW,NW]
    for _, r in d.iterrows():
        thr, tau = r['rad'], r['fhr']
        if thr not in (34.0, 50.0, 64.0) or not np.isfinite(tau):
            continue
        tau = int(round(float(tau)))
        if tau not in std:
            continue
        quads = [r['rad1'], r['rad2'], r['rad3'], r['rad4']]
        quads = [float(q) if np.isfinite(q) else 0.0 for q in quads]
        if any(q > 0 for q in quads):
            accum[int(thr)].setdefault(tau, []).append(quads)
    out = {34: {}, 50: {}, 64: {}}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        for thr, taus in accum.items():
            for tau, stack in taus.items():
                arr = np.asarray(stack, dtype=float)          # (n_models, 4)
                arr = np.where(arr > 0, arr, np.nan)          # 0 = quadrant not reported
                q = np.nanmean(arr, axis=0)
                out[thr][tau] = [float(v) if np.isfinite(v) else 0.0 for v in q]
    return {k: v for k, v in out.items() if v}


# Raw ensemble-member ATCF IDs -> excluded from the cone-intensity consensus. These are the
# faint spaghetti on the intensity chart, NOT the main model lines; averaging them would re-
# inject the coarse under-deepening bias. Mirrors the member patterns in the model-parsing block.
# Used as a safety net inside intensity_main_population; the primary scope gate is
# _intensity_chart_scope (defined by the intensity chart, near _intensity_family).
_ENS_MEMBER_ID_RE = re.compile(
    r'^(?:GE|AP|CP|CC|EP|EE|NP|NC)\d{2}$|^F0[0-4]\d$|^G0[0-4]\d$|^FE[0-3]\d$|^CHP\d$')


def intensity_main_population(intensity_tracks, fhr_targets):
    """Shared MAIN-model intensity population, aligned to fhr_targets. This is the SINGLE source of
    truth for both the consensus cone's intensity AND the intensity chart's Consensus(Mean)/IQR, so
    the two can never disagree -- both run the identical _intensity_chart_scope gate:
      * ensemble-member clouds are excluded (GEFS/GEPS/EPS/NAVGEM-ens + DeepMind FGN + GenCast +
        FBYT-ens members) -- they're the faint spaghetti, not guidance lines, and a 50-member
        ensemble (FGN) would otherwise outvote every deterministic model 50:1 and hijack the mean;
      * the coarse globals + their ensemble means are excluded (hurricane-scale scope), except the
        interp-set keepers (GFS/ECMWF), matching the bold lines actually drawn on the chart;
      * the FBYT family (baseline / -dry / -e / ens-mean) is COLLAPSED to ONE representative line
        (its per-hour mean) so frostbyte's own aid gets a single vote, not four.
    Returns (stack, names): stack is (n_aids, len(fhr_targets)) with NaN outside each aid's range;
    names is the aligned list of contributing labels. Returns (None, []) if the population is empty."""
    if not intensity_tracks:
        return None, []
    # SAME scope as the plotted chart lines -> the cone and the white dash are one population.
    scoped = _intensity_chart_scope(intensity_tracks, hurricane_only=True)
    if not scoped:
        return None, []
    fhr_targets = np.asarray(fhr_targets, dtype=float)

    def _interp_row(_tr):
        fh = np.asarray(_tr.get('fhr', []), dtype=float)
        vm = np.asarray(_tr.get('vmax', []), dtype=float)
        good = np.isfinite(fh) & np.isfinite(vm) & (vm > 0.0)
        if int(good.sum()) < 3:
            return None
        o = np.argsort(fh[good])
        return np.interp(fhr_targets, fh[good][o], vm[good][o], left=np.nan, right=np.nan)

    rows, used, fbyt_rows, fbyt_names = [], [], [], []
    for _name, _tr in scoped.items():
        _nm = str(_name).strip()
        if _ENS_MEMBER_ID_RE.match(_nm):    # safety net (any raw member the scope didn't drop)
            continue
        _row = _interp_row(_tr)
        if _row is None:
            continue
        if _nm.upper().startswith('FBYT'):   # collapse the whole FBYT family to one line
            fbyt_rows.append(_row)
            fbyt_names.append(_nm)
        else:
            rows.append(_row)
            used.append(_nm)
    if fbyt_rows:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            rows.append(np.nanmean(np.vstack(fbyt_rows), axis=0))
        used.append(f"FBYT*(mean of {len(fbyt_names)})")
    if not rows:
        return None, []
    return np.vstack(rows), used


def intensity_consensus_vmax(intensity_tracks, fhr_targets, min_support=2):
    """Consensus-cone INTENSITY (kt) at fhr_targets: the per-hour MEAN of the shared MAIN-model
    population (intensity_main_population). The cone's SHAPE/POSITION stays the TRACK-guidance mean
    (build_consensus_forecast); only its winds come from here, because the track-member vmax mean is
    dominated by coarse globals that under-deepen. Returns an array aligned to fhr_targets (NaN where
    fewer than min_support aids contribute), or None if the population is too thin.  (Swap
    nanmean->nanmedian if a lone hot hurricane run ever over-inflates the trace.)"""
    stack, used = intensity_main_population(intensity_tracks, fhr_targets)
    if stack is None or stack.shape[0] < min_support:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        mean = np.nanmean(stack, axis=0)
    support = np.sum(np.isfinite(stack), axis=0)
    print(f"[DEBUG] Cone intensity population ({len(used)} aids, FBYT collapsed): {sorted(used)}")
    return np.where(support >= min_support, mean, np.nan)


# Central-pressure sourcing. JTWC does not forecast MSLP (OFCL rows carry 0 at every tau),
# so we synthesize a trace. Global models (GFS/ECMWF/CMC/NAVGEM/UKMET) are DELIBERATELY not
# eligible: their ~15-25 km grids can't resolve a TC eyewall, so they chronically under-deepen
# -- CMC returned ~979 mb for a forecast 150-kt point (reality ~905). Only vortex-resolving
# hurricane models are trusted as donors; everything else falls back to a basin wind-pressure
# relationship tied to the forecast vmax (always available, consistent with the intensity we
# already plot). Names must match the DETERMINISTIC_MODEL_IDS display keys.
MSLP_MODEL_DONORS = ('HAFS-A', 'HAFS-B', 'HWRF', 'HMON', 'COAMPS-TC')   # vortex-resolving only
# COAMPS-TC qualifies: ~4-km storm-following inner nest, same class as HAFS/HWRF. Listed last
# so a present HAFS run stays the preferred donor and existing behavior is unchanged.
# Weight on the hurricane model when blending its pressure with Atkinson-Holliday(vmax).
# 0.5 = equal parts; AH anchors to the official intensity, the model adds dynamical structure,
# and the blend hedges the model's occasional erratic runs. Lower this to lean more on AH.
MSLP_BLEND_WEIGHT = 0.5

# Dvorak's ATLANTIC pressure-wind table (Dvorak 1984). The "ATL" here is NOT a
# leftover from the port: Dvorak published two tables -- Atlantic and NW Pacific --
# and the operational NHC conversion applies the ATLANTIC one in the eastern North
# Pacific as well. (Atkinson-Holliday, the NW Pacific relation, is what the WPac
# version of this script uses; it would run this basin's pressures too deep.) So the
# table below is deliberately identical to tropical_atl.py's. Winds in kt -> minimum
# central pressure in mb; interpolated linearly, extrapolated on the last segment's
# slope beyond 170 kt.
_DVORAK_ATL_V = np.array([30.,  35.,  45.,  55.,  65.,  77.,  90., 102., 115., 127., 140., 155., 170.])
_DVORAK_ATL_P = np.array([1009., 1005., 1000., 994., 987., 979., 970., 960., 948., 935., 921., 906., 890.])

def pmin_from_vmax_ah(vmax_kt, penv_mb=1010.0):
    """Dvorak wind-pressure relationship (table interpolation; see _DVORAK_ATL_* above
    for why the Atlantic table is the right one in this basin).
    (Function keeps its WPac-era name so the call sites match tropical_wpac.py; penv_mb
    caps the weak end.) Far better than any global model's under-deepened core, and it
    can never disagree with the plotted vmax."""
    v = np.clip(np.asarray(vmax_kt, dtype=float), 1.0, None)
    pc = np.interp(v, _DVORAK_ATL_V, _DVORAK_ATL_P)
    # extrapolate beyond the table on the last segment's slope (~-1.07 mb/kt)
    _slope = (_DVORAK_ATL_P[-1] - _DVORAK_ATL_P[-2]) / (_DVORAK_ATL_V[-1] - _DVORAK_ATL_V[-2])
    hi = v > _DVORAK_ATL_V[-1]
    if np.any(hi):
        pc = np.where(hi, _DVORAK_ATL_P[-1] + _slope * (v - _DVORAK_ATL_V[-1]), pc)
    return np.minimum(pc, penv_mb)

def derive_forecast_mslp(official_forecast, intensity_tracks, initial_mslp='N/A',
                         model_donors=MSLP_MODEL_DONORS, penv_mb=1010.0):
    """Fill the official forecast's central-pressure trace, decoupled entirely from the wind
    radii (which now come from JTWC directly). Method:
        - Atkinson-Holliday(vmax) is always computed -- it's basin-appropriate and anchored to
          the official intensity we actually plot.
        - If a vortex-resolving hurricane model (HAFS-A/-B, HWRF, HMON) is in the A-deck with a
          usable pressure trace, BLEND it with AH (MSLP_BLEND_WEIGHT on the model). This hedges
          the model's erratic runs while keeping the dynamical signal.
    Global models are never used. Returns (official_forecast, initial_mslp); the method is stashed
    in official_forecast['mslp_source']. Any real (>0) OFCL pressure at tau>0 is preserved."""
    if not official_forecast or 'fhr' not in official_forecast:
        return official_forecast, initial_mslp
    fhrs = np.asarray(official_forecast['fhr'], dtype=float)
    if fhrs.size == 0:
        return official_forecast, initial_mslp

    # AH baseline from the official vmax (always available)
    vmx = np.asarray(official_forecast.get('vmax', np.full(fhrs.size, np.nan)), dtype=float)
    ah = pmin_from_vmax_ah(vmx, penv_mb=penv_mb)

    # a vortex-resolving model, if present, to blend in
    donor = None
    for name in model_donors:
        tr = (intensity_tracks or {}).get(name)
        if not tr:
            continue
        d_mslp = np.asarray(tr.get('mslp', []), dtype=float)
        d_fhr  = np.asarray(tr.get('fhr',  []), dtype=float)
        good = np.isfinite(d_mslp) & (d_mslp > 0) & np.isfinite(d_fhr)
        if good.sum() >= 2:
            order = np.argsort(d_fhr[good])
            donor = (name, d_fhr[good][order], d_mslp[good][order])
            break

    if donor is not None:
        name, d_fhr, d_mslp = donor
        model_p = np.interp(fhrs, d_fhr, d_mslp, left=d_mslp[0], right=d_mslp[-1])
        w = float(np.clip(MSLP_BLEND_WEIGHT, 0.0, 1.0))
        derived = w * model_p + (1.0 - w) * ah
        source = f'blend {int(round(w*100))}% {name} / {int(round((1-w)*100))}% Dvorak'
    else:
        derived = ah
        source = 'Dvorak (vmax)'

    # Use the derived trace for display consistency with the plotted vmax. Preserve a real
    # forecast-hour pressure only when the feed actually provides one at tau>0 (some agencies
    # do; JTWC does not). The tau=0 slot is always taken from the derived method so the callout
    # trace never jumps -- JTWC's analyzed current pressure still lives in the footer scalar.
    cur = np.asarray(official_forecast.get('mslp', np.zeros(fhrs.size)), dtype=float)
    if cur.size != fhrs.size:
        cur = np.zeros(fhrs.size)
    keep_real = (cur > 0) & np.isfinite(cur) & (fhrs > 0)
    filled = np.where(keep_real, cur, derived)

    official_forecast = dict(official_forecast)
    official_forecast['mslp'] = filled
    official_forecast['mslp_source'] = source
    try:
        print(f"[DEBUG] Forecast MSLP: {source} -> min {np.nanmin(filled):.0f} mb, "
              f"end {filled[-1]:.0f} mb.")
    except Exception:
        pass

    # Leave JTWC's analyzed initial pressure alone if present (it feeds only the footer's
    # CURRENT-CENTER line; the wind-radii consistency guard handles any vmax/MSLP mismatch).
    # Supply one from the derived trace only when the analysis is missing.
    if str(initial_mslp) in ('N/A', 'nan', 'None'):
        initial_mslp = float(derived[0])

    return official_forecast, initial_mslp


def _unwrap_lons_to_ref(lons, ref):
    """Fold longitudes onto a single continuous frame within +/-180 deg of `ref`.

    JTWC / NWS-Guam cone KMZs store East longitudes in a 'continued' form (E - 360) so a
    dateline-hugging cone stays one un-split polygon -- e.g. 162E arrives as -198.1, 143E as
    -216.6. The current-fix `lon`, however, is a normal positive East value. Mixing the two
    (current fix at +163, forecast points at -198..-216) leaves a ~360 deg jump between the
    first centerline point and the rest, which is exactly what draws the stray horizontal
    forecast line and cone band across the map. Anchoring every longitude to within +/-180 of
    the current fix removes that jump; a real cyclone cone never spans 180 deg of longitude,
    so per-point anchoring also keeps consecutive points continuous. cartopy still wraps the
    result to the correct on-map position, so absolute offset does not matter -- only that the
    sequence is internally continuous."""
    a = np.asarray(lons, dtype=float)
    return ref + ((a - ref + 180.0) % 360.0) - 180.0



def _style_colorbar_frame(cbar, lw=2.0):
    """Rim a colorbar in the FrostByte cyan accent -- same treatment as the map frame,
    title plate and legend box -- instead of matplotlib's default black outline. Covers
    the bar body AND the 'extend' arrow caps (separate patches on some matplotlib
    versions), falling back gracefully across versions."""
    try:
        cbar.outline.set_edgecolor(GLASS_ACCENT)
        cbar.outline.set_linewidth(lw)
    except Exception:
        pass
    try:
        for _p in cbar.ax.patches:
            _p.set_edgecolor(GLASS_ACCENT)
            _p.set_linewidth(lw)
    except Exception:
        pass
    try:
        for _s in cbar.ax.spines.values():
            _s.set_edgecolor(GLASS_ACCENT)
            _s.set_linewidth(lw)
    except Exception:
        pass


def _plot_title(title_suffix, storm_name, storm_id):
    """Full plot title '<suffix> for <name> (<id>)', dropping the redundant
    'for <name>' when the suffix already carries the storm name. The model /
    ensemble / SST / intensity products build their suffix as
    '<type> <name> <product>' (so appending 'for <name>' doubled it into
    'ELIDA ... for ELIDA'); the cone / marine pass a bare product label and still
    get the 'for <name>' identity clause."""
    if storm_name and str(storm_name) in title_suffix:
        return f"{title_suffix} ({storm_id})"
    return f"{title_suffix} for {storm_name} ({storm_id})"


def _capture_label(title_suffix, storm_name):
    """GUI result-deck label '<name> — <suffix>', minus the '<name> —' prefix when
    the suffix already names the storm (same de-dupe as _plot_title)."""
    if storm_name and str(storm_name) in title_suffix:
        return title_suffix
    return f"{storm_name} — {title_suffix}"


async def create_plot(tracks, title_suffix, session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=False, show_cone_and_forecast=False, ensemble_name=None, output_dir=OUTPUT_DIR, kmz_file=None, consensus_forecast=None, ensemble_mean=None, obs_vmax=None, product_kind='standard'):
    os.makedirs(output_dir, exist_ok=True)
    # Forecast points get a category marker + wind-radii wedges + callout at every standard
    # synoptic tau (each 12 h out to 168). The old {0..120} whitelist silently dropped the
    # 144 h (and any 168 h) point, so the red centerline ran on to a tau with no marker -- the
    # "missing last data point" / "line extends past the last point". `_mark_fhr` also always
    # keeps the final point so an off-synoptic last tau is never left unmarked.
    def _mark_fhr(fh, is_last):
        return is_last or (int(round(fh)) % 12 == 0 and 0 <= fh <= 168)

    initial_vmax = float(vmax) if vmax != 'N/A' else 35.0
    # Snap all models onto the current analysis fix (the D/S/etc. marker) whenever we
    # have a valid initial position, so the spaghetti emanates from that single point
    # TRACK MAPS DO NOT SNAP: model track lines start at each model's OWN analyzed
    # center. The old behavior overwrote/prepended the official fix onto every track,
    # drawing an artificial jog from the official spot to the model's t=0 position.
    # (The INTENSITY chart intentionally keeps its single-point hour-0 pin -- that's a
    # separate mechanism, MEMBER_SNAP in create_intensity_plot.)
    motion_dir_deg = 0
    if storm_dir_str and storm_dir_str != 'N/A':
        dirs = {'N': 0, 'NNE': 22.5, 'NE': 45, 'ENE': 67.5, 'E': 90, 'ESE': 112.5, 'SE': 135, 'SSE': 157.5, 'S': 180, 'SSW': 202.5, 'SW': 225, 'WSW': 247.5, 'W': 270, 'WNW': 292.5, 'NW': 315, 'NNW': 337.5}
        motion_dir_deg = dirs.get(storm_dir_str.upper(), 0)
    storm_speed_kt = float(storm_speed_mph) * 0.868976 if storm_speed_mph else 0.0

    # --- Longitude frame normalization -------------------------------------------------
    # Put every cone longitude (official track, its cone polygon, and any consensus track)
    # in the SAME continuous frame as the current fix so there is no ~360 deg jump between
    # the +E current position and JTWC's KMZ track, which stores E-lon as (E-360). Without
    # this, the first centerline segment stretches a stray forecast line + cone band clear
    # across the map (the horizontal artifact near 10N). We copy the dicts first so the
    # caller's / intensity-plot's copies are left untouched.
    if not np.isnan(lon):
        _ref_lon = float(lon)
    elif official_forecast and len(official_forecast.get('lon', [])):
        _ref_lon = float((np.nanmedian(np.asarray(official_forecast['lon'], float)) + 180.0) % 360.0 - 180.0)
    else:
        _ref_lon = 0.0

    if official_forecast and len(official_forecast.get('lon', [])):
        official_forecast = dict(official_forecast)
        official_forecast['lon'] = _unwrap_lons_to_ref(official_forecast['lon'], _ref_lon)
        if official_forecast.get('cone_polys'):
            official_forecast['cone_polys'] = [
                [(float(_unwrap_lons_to_ref(px, _ref_lon)), py) for (px, py) in _poly]
                for _poly in official_forecast['cone_polys']
            ]
    if consensus_forecast and len(consensus_forecast.get('lon', [])):
        consensus_forecast = dict(consensus_forecast)
        consensus_forecast['lon'] = _unwrap_lons_to_ref(consensus_forecast['lon'], _ref_lon)
    # -----------------------------------------------------------------------------------

    # --- JTWC-style FIXED landscape canvas -------------------------------------------------
    # JTWC's ATCF warning graphics are always the SAME pixel canvas (~1994x1276); the map's
    # geographic window auto-zooms to the storm/cone, never the image size. Adopt the same
    # convention: every map product targets a 1994x1276 px canvas at MAP_DPI. That is the
    # LAYOUT reference only -- the file is rasterized at MAP_EXPORT_DPI, so the picture keeps
    # this shape on a denser pixel grid. The map box's aspect is derived from the margins,
    # and the EXTENT fit below matches it (span ratio ==
    # box ratio), so the map fills the box with no letterboxing. The cone product reuses the
    # identical map box but its canvas runs taller for the swatch strip + advisory panel.
    MAP_DPI = 150
    fig_width = 1994.0 / MAP_DPI                 # 13.29 in
    _target_fig_h = 1276.0 / MAP_DPI             # 8.51 in  (standard products land exactly here)
    left_margin_in = 1.55 if is_ensemble else 0.55   # ensembles host the left MSLP colorbar
    # Ocean-temp colorbar slot on the right exists ONLY on the ocean product now;
    # standard products (cone/ensemble/deterministic) reclaim that strip as map width.
    right_margin_in = 1.15 if product_kind == 'ocean' else 0.45
    # Bottom margins: the cone reserves room for its legend strip + the (now 5-line)
    # advisory panel. The legend now also carries the JTWC-style forecast-point table
    # (up to ~11 extra rows), so the cone strip grew 3.55" -> 4.55"; the advisory panel is
    # parked beneath the MEASURED legend bottom, so the extra inch is what keeps it from
    # being squeezed. The ensemble AND deterministic maps park their legend in a below-map
    # strip too (like the cone), so they reserve a modest strip of their own.
    if show_cone_and_forecast:
        bottom_margin_in = 4.55
    else:
        bottom_margin_in = 1.55
        if (not is_ensemble) and tracks:
            # Deterministic guidance draws ONE legend row PER AID, so this legend's height
            # scales with the model count -- which is upstream data that varies per storm and
            # per cycle. The ensembles are safe on a flat strip (they add only 2 product rows
            # no matter how many members plot), but the deterministic map ran off the page as
            # soon as the aid list got long: EP052026 with 20 aids lost its whole last legend
            # row (ECMWF / HAFS-B / 64-kt Wind Radii / Cat 5) under the bottom edge. Size the
            # strip from the rows actually about to be drawn. The fitter further down still
            # guarantees the fit; this is what keeps it from having to shrink the font to get
            # there.
            _n_leg = len(tracks) + 13   # observed track + 3 radii + 7 category + note + slack
            _leg_rows_est = max(3, -(-_n_leg // 4))    # the width fitter lands on ~4 columns
            # 0.42" gap under the map + rows at 8 pt/0.4 labelspacing + frame & page padding
            bottom_margin_in = max(1.55, 0.42 + 0.175 * _leg_rows_est + 0.42)
    ax_width_in = fig_width - left_margin_in - right_margin_in
    # Title band in fixed INCHES. The plate's fonts are fixed POINTS, so its box must be a
    # fixed physical size too -- the old figure-FRACTION band shrank with the new shorter
    # JTWC canvas and the 'Valid:' accent line collided with the title's second line.
    # 1.02" comfortably holds two 12-pt title lines (1.4 linespacing) + the 10-pt accent.
    TITLE_BAND_GAP_IN = 0.06
    TITLE_BAND_H_IN = 1.02
    top_margin_in = TITLE_BAND_GAP_IN + TITLE_BAND_H_IN + 0.14
    ax_height_in = _target_fig_h - top_margin_in - 0.55      # standard slim-bottom products
    map_aspect = ax_width_in / ax_height_in      # lon-span : lat-span ratio for the extent fit

    all_lons, all_lats = [], []
    if not np.isnan(lon) and not np.isnan(lat):
        all_lons.append(lon); all_lats.append(lat)
    if official_forecast:
        all_lons.extend(official_forecast['lon']); all_lats.extend(official_forecast['lat'])
    # On the cone product `tracks` is empty, so the extent would otherwise center on just the
    # current fix and clip the cone. Fold in the full cone envelope (each centerline point
    # expanded by its cone-of-uncertainty radius) of whichever forecast is actually drawn.
    if show_cone_and_forecast:
        # If JTWC's own cone polygon(s) came from the KMZ, frame to those directly so the real
        # danger area is never clipped; otherwise expand each centerline point by its radius.
        _kmz_polys = official_forecast.get('cone_polys') if official_forecast else None
        if _kmz_polys:
            for _poly in _kmz_polys:
                for _x, _y in _poly:
                    if np.isfinite(_x) and np.isfinite(_y):
                        all_lons.append(_x); all_lats.append(_y)
        _extent_fc = official_forecast if _forecast_has_track(official_forecast) else (consensus_forecast if (consensus_forecast is not None and _forecast_has_track(consensus_forecast)) else None)
        if _extent_fc is not None:
            from scipy.interpolate import interp1d as _interp1d
            _te = _interp1d(list(TRACK_ERROR_NM.keys()), list(TRACK_ERROR_NM.values()), fill_value="extrapolate")
            _ef_lat = np.asarray(_extent_fc['lat'], dtype=float)
            _ef_lon = np.asarray(_extent_fc['lon'], dtype=float)
            _ef_fhr = np.asarray(_extent_fc['fhr'], dtype=float)
            _ef_vmx = np.asarray(_extent_fc.get('vmax', np.full(len(_ef_fhr), initial_vmax)), dtype=float)
            _ef_msl = np.asarray(_extent_fc.get('mslp', np.full(len(_ef_fhr), np.nan)), dtype=float)
            for _k in range(len(_ef_fhr)):
                _y, _x, _h = _ef_lat[_k], _ef_lon[_k], _ef_fhr[_k]
                if not (np.isfinite(_y) and np.isfinite(_x)):
                    continue
                # Same swath radius the cone code draws: furthest 34-kt wind radius (with a
                # local-motion asymmetry) + fixed buffer + track error -> frame always fits it.
                _a, _b = max(0, _k - 1), min(len(_ef_fhr) - 1, _k + 1)
                if _a != _b and np.isfinite(_ef_lat[_a]) and np.isfinite(_ef_lat[_b]):
                    _dir, _spd = calculate_bearing_and_speed(_ef_lat[_a], _ef_lon[_a], _ef_lat[_b], _ef_lon[_b], max(1.0, _ef_fhr[_b] - _ef_fhr[_a]))
                else:
                    _dir, _spd = None, 0.0
                _q = estimate_wind_radii(34, _ef_vmx[_k], _ef_msl[_k], _y, _dir, _spd)
                _far = max(_q) if _q else 0.0
                # DANGER_ERROR_SCALE keeps this framing envelope in step with the calibrated swath.
                _r = (_far + SWATH_BASE_BUFFER_NM + DANGER_ERROR_SCALE * float(_te(_h))) / 60.0
                _coslat = max(0.2, np.cos(np.deg2rad(_y)))
                all_lats.extend([_y - _r, _y + _r])
                all_lons.extend([_x - _r / _coslat, _x + _r / _coslat])
    for track in tracks.values():
        all_lons.extend(track['lon']); all_lats.extend(track['lat'])

    # Anchor (lon, lat) used for (a) folding every ensemble longitude onto one continuous frame
    # via _unwrap_lons_to_ref, (b) the center clamp below, and (c) the hard basin backstop.
    # Priority: storm current fix -> official-forecast start -> member-position median, so a
    # single relocated/garbage member OR a non-finite center can't set the frame on its own.
    def _first_finite_val(*vals):
        for _v in vals:
            try:
                if np.isfinite(_v):
                    return float(_v)
            except Exception:
                pass
        return None
    _of_lon0 = _of_lat0 = None
    if isinstance(official_forecast, dict) and len(official_forecast.get('lon', [])):
        _of_lon0 = next((float(x) for x in official_forecast['lon'] if np.isfinite(x)), None)
        _of_lat0 = next((float(y) for y in official_forecast['lat'] if np.isfinite(y)), None)
    _mem_lon_all = [x for t in tracks.values() for x in np.asarray(t['lon'], float) if np.isfinite(x)]
    _mem_lat_all = [y for t in tracks.values() for y in np.asarray(t['lat'], float) if np.isfinite(y)]
    _ens_ref_lon = _first_finite_val(lon, _of_lon0,
                                     (np.median(_mem_lon_all) if _mem_lon_all else None)) or 140.0
    _ens_ref_lat = _first_finite_val(lat, _of_lat0,
                                     (np.median(_mem_lat_all) if _mem_lat_all else None)) or 20.0

    if all_lons and all_lats:
        # Clamp the frame to the bulk of the data around the anchor. Always run against the
        # anchor (center -> official fc -> member median), so a NaN/garbage center can no longer
        # disable the clamp and let one far member drag the extent out of the basin.
        _clamp_lon, _clamp_lat = _ens_ref_lon, _ens_ref_lat
        if np.isfinite(_clamp_lon) and np.isfinite(_clamp_lat):
            valid_lons, valid_lats = [], []
            for lo, la in zip(all_lons, all_lats):
                lon_diff = min(abs(lo - _clamp_lon), 360 - abs(lo - _clamp_lon))
                if lon_diff < 40 and abs(la - _clamp_lat) < 35:
                    valid_lons.append(lo)
                    valid_lats.append(la)
            if valid_lons:
                all_lons, all_lats = valid_lons, valid_lats

        # Fold every longitude to within +/-180 deg of the anchor, PER POINT. np.unwrap treated
        # the concatenation of center + forecast + all members as one continuous curve and
        # injected +/-360 offsets at each track boundary / dateline crossing, which is what blew
        # the GEFS extent out to a whole-earth strip.
        all_lons_unwrapped = _unwrap_lons_to_ref(np.asarray(all_lons, dtype=float), _ens_ref_lon)
        
        # The cone product already folds the full cone envelope into all_lons/all_lats,
        # so it only needs a small breathing margin. The spaghetti maps pad more --
        # but PROPORTIONALLY, not eight fixed degrees. A flat 8 was set for a plume
        # that spans a basin; on a tight one it was most of the picture. AL972026's
        # GEFS spread measured 8.5 x 9.0 deg and the pad alone added sixteen, so the
        # members drew as a knot near Houston inside a map reaching Baja. Scaled to
        # the spread, a tight plume gets a tight frame and a basin-wide one keeps the
        # margin it always had.
        _raw_w = float(max(all_lons_unwrapped) - min(all_lons_unwrapped))
        _raw_h = float(max(all_lats) - min(all_lats))
        pad = (2.5 if show_cone_and_forecast
               else min(8.0, max(2.0, 0.35 * max(_raw_w, _raw_h))))
        min_lon, max_lon = min(all_lons_unwrapped) - pad, max(all_lons_unwrapped) + pad
        min_lat, max_lat = min(all_lats) - pad, max(all_lats) + pad
        
        width = max_lon - min_lon
        height = max_lat - min_lat
        # Fit the window to the MAP BOX's aspect (wide, JTWC-style): grow whichever span is
        # short so lon-span / lat-span == map_aspect and everything still fits.
        lat_span = max(height, width / map_aspect)
        lon_span = lat_span * map_aspect
        
        center_lon = (max_lon + min_lon) / 2.0
        center_lat = (max_lat + min_lat) / 2.0
        
        # Keep the longitude window CONTINUOUS. Folding each edge into [-180,180] on its own
        # inverts the window when it crosses the antimeridian -- e.g. 96E..183.5E becomes
        # min=96.1, max=-176.5, and cartopy (centred on 0) then draws the whole globe. The
        # projection is re-centred on the window just before the axes is built (below), which
        # is what makes a >180 east edge representable.
        EXTENT_LON_MIN = center_lon - lon_span / 2.0
        EXTENT_LON_MAX = center_lon + lon_span / 2.0
        EXTENT_LAT_MIN = center_lat - lat_span / 2.0
        EXTENT_LAT_MAX = center_lat + lat_span / 2.0
    else:
        # NHC's Pacific outlook domain: "the eastern and central North Pacific east
        # of 180 longitude". Unlike the Atlantic (where the reach is EAST, toward
        # African-wave genesis), the reach here is WEST -- EPac systems are born off
        # Central America and track away toward the dateline, so a CP invest near
        # Johnston Atoll has to fit. Displayable because the composite-IR background
        # blends GOES-West in west of the seam; GOES-East is past its limb out there.
        EXTENT_LON_MIN, EXTENT_LON_MAX = -180, -75
        EXTENT_LAT_MIN, EXTENT_LAT_MAX = 0, 35

    extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]

    # --- Hard basin backstop + audit -----------------------------------------------------
    # A single-basin ensemble map must never span more than a basin-sized window. If the
    # auto-fit came back oversized (what puts the GEFS frame around the whole earth), discard
    # it and rebuild a frame centred on the anchor, sized to the map box. Guarantees a usable
    # map no matter what upstream member data does; the audit print says WHY it tripped.
    if is_ensemble:
        try:
            _span_lon, _span_lat = float(lon_span), float(lat_span)
        except Exception:
            _span_lon = _span_lat = 0.0
        # Basin caps. The EPac window is wide but SHORT -- systems live between the
        # ITCZ and ~30N and die in the cold water off Baja, so a member spread taller
        # than ~55° of latitude is garbage, not a real recurve. Longitude stays
        # generous: a CP-bound track legitimately runs from Central America to the
        # dateline.
        _MAX_LON_SPAN, _MAX_LAT_SPAN = 105.0, 55.0
        if _span_lon > _MAX_LON_SPAN or _span_lat > _MAX_LAT_SPAN:
            _lat_side = min(_MAX_LAT_SPAN, 36.0)
            _lon_side = min(_MAX_LON_SPAN, _lat_side * map_aspect)
            EXTENT_LON_MIN, EXTENT_LON_MAX = _ens_ref_lon - _lon_side / 2.0, _ens_ref_lon + _lon_side / 2.0
            EXTENT_LAT_MIN, EXTENT_LAT_MAX = _ens_ref_lat - _lat_side / 2.0, _ens_ref_lat + _lat_side / 2.0
            extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]
            print(f"[DEBUG] {ensemble_name} extent backstop tripped: auto-fit span "
                  f"{_span_lon:.0f}x{_span_lat:.0f} deg > basin cap -> reframed to anchor "
                  f"({_ens_ref_lon:.1f}, {_ens_ref_lat:.1f}).")
        try:
            _rl = [x for t in tracks.values() for x in np.asarray(t['lon'], float) if np.isfinite(x)]
            _ra = [y for t in tracks.values() for y in np.asarray(t['lat'], float) if np.isfinite(y)]
            if _rl and _ra:
                print(f"[DEBUG] {ensemble_name}: {len(tracks)} members, center=({lon},{lat}), "
                      f"raw lon {min(_rl):.1f}..{max(_rl):.1f}, lat {min(_ra):.1f}..{max(_ra):.1f}, "
                      f"final extent lon {EXTENT_LON_MIN:.1f}..{EXTENT_LON_MAX:.1f}")
            _bad = []
            for _m, _t in tracks.items():
                _tl = np.asarray(_t['lon'], float); _ta = np.asarray(_t['lat'], float)
                _dlon = np.abs(((_tl - _ens_ref_lon + 180.0) % 360.0) - 180.0)
                _dlat = np.abs(_ta - _ens_ref_lat)
                _inb = np.isfinite(_dlon) & np.isfinite(_dlat) & (_dlon < 60) & (_dlat < 45)
                if not np.any(_inb):
                    _bad.append(_m)
            if _bad:
                print(f"[DEBUG] {ensemble_name} members with NO in-basin point "
                      f"(likely relocated/garbage -- these are what break the frame): {_bad}")
        except Exception as _e:
            print(f"[DEBUG] {ensemble_name} member audit skipped: {_e}")
    # -------------------------------------------------------------------------------------

    # Pre-fit the extent to the 34-kt danger swath BEFORE fetching imagery, so the SST /
    # ocean-current layers are pulled for the FINAL (enlarged, squared) cone view rather than the
    # initial one. Without this, the later swath refit enlarges the map past the fetched SST and
    # leaves an uncovered strip. We estimate the swath bbox from the cone points + their 34-kt
    # radius + track error + buffer -- the same envelope the cone draws -- and keep it slightly
    # generous so the accurate refit below always lands inside the imagery we fetched.
    # `_extent_fc`, not `official_forecast`: an INVEST has no official forecast at
    # all -- the cone is the multi-model consensus, which _extent_fc already falls
    # back to just above. Testing the official one here meant every consensus cone
    # skipped the swath fit and kept the basin-wide default.
    _prefit_fc = _extent_fc if show_cone_and_forecast else None
    if _prefit_fc is not None and _forecast_has_track(_prefit_fc):
        try:
            _pl = np.asarray(_prefit_fc['lon'], dtype=float)
            _pa = np.asarray(_prefit_fc['lat'], dtype=float)
            _pf = np.asarray(_prefit_fc['fhr'], dtype=float)
            _tek = sorted(TRACK_ERROR_NM); _tev = [TRACK_ERROR_NM[k] for k in _tek]
            _rd_of = (_prefit_fc.get('radii', {}) or {}).get(34, radii_34) or radii_34
            _x0 = _x1 = _y0 = _y1 = None
            for _j in range(len(_pf)):
                if not (np.isfinite(_pl[_j]) and np.isfinite(_pa[_j])):
                    continue
                _q = _rd_of.get(int(round(_pf[_j])))
                _r34 = max(_q) if (_q and any(v > 0 for v in _q)) else 160.0
                _rnm = _r34 + SWATH_BASE_BUFFER_NM + DANGER_ERROR_SCALE * float(np.interp(_pf[_j], _tek, _tev))
                _rdg = _rnm / 60.0
                _dlon = _rdg / max(np.cos(np.deg2rad(_pa[_j])), 0.2)
                _x0 = _pl[_j] - _dlon if _x0 is None else min(_x0, _pl[_j] - _dlon)
                _x1 = _pl[_j] + _dlon if _x1 is None else max(_x1, _pl[_j] + _dlon)
                _y0 = _pa[_j] - _rdg if _y0 is None else min(_y0, _pa[_j] - _rdg)
                _y1 = _pa[_j] + _rdg if _y1 is None else max(_y1, _pa[_j] + _rdg)
            if _x0 is not None and (_x1 - _x0) < 120 and (_y1 - _y0) < 120:
                _b = CONE_SWATH_BUFFER_DEG + 3.0   # generous: the cone-calibrated final swath can
                                                   # run wider than this table-based pre-estimate
                _x0 -= _b; _x1 += _b; _y0 -= _b; _y1 += _b
                _latside = max(_y1 - _y0, (_x1 - _x0) / map_aspect)
                _lonside = _latside * map_aspect
                _cx, _cy = (_x0 + _x1) / 2.0, (_y0 + _y1) / 2.0
                EXTENT_LON_MIN, EXTENT_LON_MAX = _cx - _lonside / 2.0, _cx + _lonside / 2.0
                EXTENT_LAT_MIN, EXTENT_LAT_MAX = _cy - _latside / 2.0, _cy + _latside / 2.0
                extent_list = [EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX]
                print(f"[DEBUG] Cone extent pre-fit for imagery: "
                      f"lon {EXTENT_LON_MIN:.1f}..{EXTENT_LON_MAX:.1f}, "
                      f"lat {EXTENT_LAT_MIN:.1f}..{EXTENT_LAT_MAX:.1f}")
        except Exception as _e:
            print(f"[DEBUG] Cone extent pre-fit skipped: {_e}")

    # (fig_width, margins, ax dims, map_aspect, and the inch-based title band were all
    # derived in the fixed-canvas block ABOVE the extent fit; the top margin is now plain
    # inches -- band gap + band + pad -- so no self-referential fraction solve is needed.)
    fig_height = ax_height_in + top_margin_in + bottom_margin_in

    fig = plt.figure(figsize=(fig_width, fig_height), facecolor=BG_COLOR)
    
    ax_x0 = left_margin_in / fig_width
    ax_y0 = bottom_margin_in / fig_height
    ax_w = ax_width_in / fig_width
    ax_h = ax_height_in / fig_height
    
    cax_x0 = (left_margin_in + ax_width_in + 0.15) / fig_width
    cax_y0 = ax_y0
    cax_w = 0.15 / fig_width
    cax_h = ax_h
    # Left-edge colorbar slot (ensemble member MSLP). Fixed inches from the figure's left
    # edge; the widened ensemble left margin guarantees it clears the map's lat labels.
    lcax_x0 = 0.80 / fig_width
    lcax_w = 0.15 / fig_width
    
    # Re-centre the map projection on the window when it crosses the antimeridian, so a WPAC
    # extent like 96E..183.5E is representable with x0 < x1 instead of inverting into a global
    # strip. Default (0-centred) PlateCarree is kept for every window that stays within +/-180.
    _elon0, _elon1 = extent_list[0], extent_list[1]
    if _elon1 > 180.0 or _elon0 < -180.0 or _elon1 <= _elon0:
        _proj_clon = ((0.5 * (_elon0 + _elon1)) + 180.0) % 360.0 - 180.0
        _map_proj_local = ccrs.PlateCarree(central_longitude=_proj_clon)
        # Give the limits in the re-centred projection's OWN coords (window is symmetric about
        # its centre): sidesteps cartopy folding a >180 east edge back to a negative source lon.
        _half = 0.5 * (_elon1 - _elon0)
        _proj_extent = [-_half, _half, extent_list[2], extent_list[3]]
        print(f"[DEBUG] {ensemble_name or title_suffix}: window crosses antimeridian "
              f"({_elon0:.1f}..{_elon1:.1f}) -> projection re-centered on {_proj_clon:.1f}.")
    else:
        _map_proj_local = map_proj
        _proj_extent = None

    ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=_map_proj_local)
    ax.set_facecolor(OCEAN_COLOR)
    if _proj_extent is not None:
        ax.set_extent(_proj_extent, crs=_map_proj_local)
    else:
        ax.set_extent(extent_list, crs=ccrs.PlateCarree())
    # Blue-theme frame around the map (line only, no fill) to match the title/legend rims.
    try:
        ax.spines['geo'].set_edgecolor(GLASS_ACCENT); ax.spines['geo'].set_linewidth(2.0)
    except Exception:
        try:
            ax.outline_patch.set_edgecolor(GLASS_ACCENT); ax.outline_patch.set_linewidth(2.0)
        except Exception:
            pass

    text_outline = [pe.Stroke(linewidth=2.5, foreground='black'), pe.Normal()]

    # Background imagery: single-bird GOES-West Ch14 IR (NOT the GOES-West+East
    # composite), and only fetch CIRA GeoColor when the IR grid is unavailable
    # (S3 miss). Antimeridian-recentred windows keep GeoColor: the IR target grid
    # is -180..180 only.
    ir_bg = None
    if USE_SATELLITE and _proj_extent is None:
        ir_bg = await asyncio.to_thread(fetch_goes_west_ir, extent_list)
    sat_img, sat_dt = ((None, None) if ir_bg is not None else
                       (await asyncio.to_thread(fetch_goes_geocolor)
                        if USE_SATELLITE else (None, None)))
    if ir_bg is not None:
        sat_dt = ir_bg[3]   # corner stamp = imagery capture time, same as GeoColor
    if product_kind == 'ocean':
        lats_oc, lons_oc, w_temp, w_u, w_v, salinity = await asyncio.to_thread(fetch_ocean_currents, extent_list)
    else:
        # SST + ocean currents moved to their own dedicated product; standard maps skip
        # the RTOFS fetch entirely (faster runs) and draw no ocean layers.
        lats_oc = lons_oc = w_temp = w_u = w_v = salinity = None

    _sst_drawn = False
    try:
        if product_kind != 'ocean':
            raise RuntimeError('SST layers live on the ocean product only')
        color_stops_data = [(-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"), (-20, "#4180BB"), (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"), (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"), (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"), (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), (60, "#FFD700"), (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"), (85, "#DC143C"), (90, "#B22222"), (95, "#8B0000"), (100, "#A52A2A"), (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"), (125, "#FFDDC1"), (130, "#FFFFFF")]
        sst_cmap = mcolors.LinearSegmentedColormap.from_list('ga_temp_cmap', [((v - -100) / (130 - -100), c) for v, c in color_stops_data])
        sst_norm = mcolors.Normalize(vmin=-73.333, vmax=54.444)
        sst_url = f"https://psl.noaa.gov/thredds/dodsC/Datasets/noaa.oisst.v2.highres/sst.day.mean.{datetime.now(timezone.utc).year}.nc"
        with xr.open_dataset(sst_url) as ds:
            sst = ds['sst'].isel(time=-1).sortby('lat').sortby('lon')
            lon_slice_min = (EXTENT_LON_MIN - 5) % 360
            lon_slice_max = (EXTENT_LON_MAX + 5) % 360
            
            if lon_slice_max < lon_slice_min:
                sst1 = sst.sel(lat=slice(EXTENT_LAT_MIN - 5, EXTENT_LAT_MAX + 5), lon=slice(lon_slice_min, 360))
                sst2 = sst.sel(lat=slice(EXTENT_LAT_MIN - 5, EXTENT_LAT_MAX + 5), lon=slice(0, lon_slice_max))
                sst_region = xr.concat([sst1, sst2], dim='lon')
            else:
                sst_region = sst.sel(lat=slice(EXTENT_LAT_MIN - 5, EXTENT_LAT_MAX + 5), lon=slice(lon_slice_min, lon_slice_max))
                
            levels = np.arange(-10, 35, 1)
            ax.contourf(sst_region.lon, sst_region.lat, sst_region, transform=ccrs.PlateCarree(), levels=levels, cmap=sst_cmap, norm=sst_norm, alpha=1.0, zorder=0.5)
            sst_contours = ax.contour(sst_region.lon, sst_region.lat, sst_region, transform=ccrs.PlateCarree(), levels=levels, cmap=sst_cmap, norm=sst_norm, linewidths=1.5, alpha=0.9, zorder=2.5)
            for label in ax.clabel(sst_contours, inline=True, fontsize=9, fmt='%1.0f°C'):
                label.set_path_effects(text_outline)
                label.set_fontweight('bold')
            _sst_drawn = True
    except Exception as e: pass

    # --- SATELLITE BACKGROUND; sits over the SST fill, under the SST lines. ---
    # GOES-West IR: already a lon/lat grid -> plain PlateCarree imshow, grayscale
    # "white clouds" styling (cold tops white, warm surface near-black) so it reads
    # like GeoColor's night side and stays neutral under the colored track layers.
    # GeoColor: warped from its geostationary CRS onto the PlateCarree map.
    _bg_drawn = False
    if ir_bg is not None:
        try:
            _clon, _clat, _cir = ir_bg[0], ir_bg[1], ir_bg[2]
            _cmap = plt.cm.gray_r.copy()
            _cmap.set_bad(alpha=0.0)   # NaN (off the GOES-West disk) -> ocean color through
            ax.imshow(np.ma.masked_invalid(_cir), origin='lower',
                      extent=[_clon[0], _clon[-1], _clat[0], _clat[-1]],
                      transform=ccrs.PlateCarree(), cmap=_cmap, vmin=-90, vmax=35,
                      zorder=1.0, interpolation='bilinear',
                      alpha=(0.82 if _sst_drawn else 1.0))
            _bg_drawn = True
        except Exception as e:
            print(f"[DEBUG] Failed to plot GOES-West IR background: {e}")
    if not _bg_drawn and sat_img is not None:
        try:
            ax.imshow(sat_img, origin='upper', extent=SAT_EXTENT, transform=goes_proj,
                      zorder=1.0, interpolation='bilinear',
                      alpha=(0.82 if _sst_drawn else 1.0), regrid_shape=1600)
            _bg_drawn = True
        except Exception as e:
            print(f"[DEBUG] Failed to plot GOES GeoColor: {e}")
    if not _bg_drawn:
        _draw_base_features(ax, ocean_alpha=(0.82 if _sst_drawn else 1.0))

    if product_kind == 'ocean' and lats_oc is not None and w_temp is not None:
        try:
            # RTOFS surface temperature glazed OVER the imagery: the ocean takes the
            # temperature coloring while cloud reflectivity brightens through it (the
            # requested contour/reflectivity blend). Same jet 0-35C scale as the
            # streamlines, so the right colorbar reads BOTH layers.
            ax.pcolormesh(lons_oc, lats_oc, (w_temp - 273.15), cmap='jet',
                          norm=mcolors.Normalize(vmin=0, vmax=35), alpha=0.35,
                          shading='auto', transform=ccrs.PlateCarree(), zorder=1.4)
        except Exception:
            pass

    strm = None
    if lats_oc is not None and w_u is not None and w_temp is not None:
        try:
            stream_norm = mcolors.Normalize(vmin=0, vmax=35)
            strm = ax.streamplot(lons_oc[::4, ::4], lats_oc[::4, ::4], w_u[::4, ::4], w_v[::4, ::4], color=(w_temp - 273.15)[::4, ::4], cmap='jet', norm=stream_norm, density=1.2, linewidth=1.0, arrowsize=1.2, transform=ccrs.PlateCarree(), zorder=1.8)
            strm.lines.set_path_effects([pe.Stroke(linewidth=2.5, foreground='black'), pe.Normal()])
        except Exception: pass

    ax.add_feature(cfeature.COASTLINE.with_scale(COAST_RES), edgecolor=COAST_HALO, linewidth=3.0, zorder=1.9)
    ax.add_feature(cfeature.COASTLINE.with_scale(COAST_RES), edgecolor=GLASS_ACCENT, linewidth=1.4, zorder=2.0)
    ax.add_feature(cfeature.BORDERS.with_scale(COAST_RES), edgecolor=GLASS_ACCENT, linestyle=':', linewidth=0.9, zorder=2.0, alpha=0.85)
    # State / province boundaries (US + international admin_1: Mexican states, Canadian
    # provinces, etc.). Finer + fainter than the country borders so they read as a
    # secondary layer. facecolor='none' so only the lines draw over the imagery/ocean;
    # wrapped because the admin_1 shapefile downloads on first use.
    try:
        ax.add_feature(cfeature.STATES.with_scale(COAST_RES), facecolor='none',
                       edgecolor=GLASS_ACCENT, linestyle=':', linewidth=0.5, zorder=1.95, alpha=0.55)
    except Exception as _e:
        print(f"[DEBUG] state/province boundaries unavailable ({type(_e).__name__}); skipping.")

    gl = ax.gridlines(draw_labels=True, alpha=0.6, color='#3932A0', linestyle='--', zorder=3.0, path_effects=[pe.Stroke(linewidth=1.5, foreground='black'), pe.Normal()])
    gl.top_labels = False; gl.right_labels = False
    # Meridians from the RAW window (not the recentred axes coords): the
    # default locator reads a dateline-recentred frame as near-global and
    # draws almost none (see marine_common.graticule_lon_locator).
    if graticule_lon_locator is not None:
        gl.xlocator = graticule_lon_locator(_elon0, _elon1)
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': text_outline}

    # Initial-point radii: JTWC's warning gives the current wind field (tau 0), so radii_34[0]/
    # radii_64[0] are normally already JTWC's real values. Only synthesize if JTWC gave none AND
    # the fallback is enabled.
    # JTWC's warning radii (attached to the official forecast) are AUTHORITATIVE for the
    # hour-0 wind field on EVERY product -- including the ocean chart and the model maps,
    # which may arrive here with empty/partial radii dicts. Pull tau-0 straight off the
    # official forecast first; the Holland-style synthesizer below only fills a TRUE void.
    _oradii0 = (official_forecast or {}).get('radii', {}) if isinstance(official_forecast, dict) else {}
    for _thr, _dst in ((34, radii_34), (64, radii_64)):
        _q0 = (_oradii0.get(_thr, {}) or {}).get(0)
        if _q0 and any(v > 0 for v in _q0):
            _dst[0] = _q0
    if SYNTH_RADII_FALLBACK and 0 not in radii_34 and not np.isnan(lat): radii_34[0] = estimate_wind_radii_climo(34, initial_vmax, float(mslp) if mslp != 'N/A' else 1010, lat, motion_dir_deg, storm_speed_kt)
    if SYNTH_RADII_FALLBACK and 0 not in radii_64 and not np.isnan(lat): radii_64[0] = estimate_wind_radii_climo(64, initial_vmax, float(mslp) if mslp != 'N/A' else 1010, lat, motion_dir_deg, storm_speed_kt)

    if len(obs_lats) > 0 and len(obs_lons) > 0:
        # Extend the drawn track to the current position ONLY when that position is a genuine
        # forward step off the last observed fix. When the "current position" comes from an
        # advisory that predates the b-deck's newest fix -- e.g. testing against an archived
        # storm whose complete best track runs days past the advisory cycle the a-deck ends on
        # -- it can sit MID-track; blindly appending it then draws a long straight line from the
        # real track end all the way back to that point. Guard on a generous single-cycle
        # displacement (a fast ET storm covers ~250 nm in 6 h); anything larger is the mismatch.
        _fwd_nm = (haversine(float(obs_lats[-1]), float(obs_lons[-1]), float(lat), float(lon)) / 1.852
                   if not (np.isnan(lat) or np.isnan(lon)) else np.inf)
        if (not np.isnan(lat) and not np.isnan(lon)
                and (obs_lats[-1] != lat or obs_lons[-1] != lon) and _fwd_nm <= 500.0):
            plot_obs_lats, plot_obs_lons = np.append(obs_lats, lat), np.append(obs_lons, lon)
        else:
            if np.isfinite(_fwd_nm) and _fwd_nm > 500.0:
                print(f"[DEBUG] Current position {_fwd_nm:.0f} nm from last observed fix "
                      f"-> not a forward step (stale/archived advisory); drawing b-deck track "
                      f"as-is without the straight-line extension.")
            plot_obs_lats, plot_obs_lons = obs_lats, obs_lons

        ax.plot(plot_obs_lons, plot_obs_lats, color='white', linewidth=2.5, path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=4.0, clip_on=True)
        # Observed fixes as CATEGORY markers (same scheme as the forecast points: TD triangle,
        # TS green, Cat1-5 ramp) instead of anonymous white dots -- the track itself now shows
        # the storm's intensity history. Falls back to the old white dots when the b-deck's
        # per-point winds are missing or don't line up with the positions.
        _ov = np.asarray(obs_vmax, dtype=float) if obs_vmax is not None else np.array([])
        if _ov.size == len(obs_lats) and _ov.size > 0:
            _pv = _ov if len(plot_obs_lons) == len(_ov) else np.append(_ov, initial_vmax)
            for _olo, _ola, _ovm in zip(plot_obs_lons[:-1], plot_obs_lats[:-1], _pv[:-1]):
                if not (np.isfinite(_olo) and np.isfinite(_ola)):
                    continue
                _vv = float(_ovm) if np.isfinite(_ovm) else 0.0
                _cc, _mk = get_category_color(_vv)
                ax.scatter(_olo, _ola, color=_cc, marker=_mk, s=26, edgecolors='black',
                           linewidths=0.7, transform=ccrs.PlateCarree(), zorder=4.1, clip_on=True)
        else:
            ax.scatter(plot_obs_lons[:-1], plot_obs_lats[:-1], color='white', s=20, edgecolors='black', transform=ccrs.PlateCarree(), zorder=4.1, clip_on=True)

    if show_cone_and_forecast:
        cone_is_consensus = False
        drew_cone_from_kmz = False
        drew_danger_swath = False
        # One (color, marker, single-line label) per marked track point -- current fix first,
        # then each forecast tau -- harvested by the callout loop below and listed in the
        # bottom legend (JTWC-warning-style tabular point list: time / position / winds).
        cone_legend_points = []
        # Draw JTWC's official cone polygon(s) from the KMZ — but ONLY if the polygon actually
        # wraps the forecast track. A malformed/partial polygon (covering just one end) is worse
        # than self-drawing the envelope, so in that case we fall through to the self-drawn cone.
        if official_forecast and official_forecast.get('cone_polys'):
            _polys = official_forecast['cone_polys']
            _poly_ok = True
            # STALE-ADVISORY GATE: Guam's CONE_latest.kmz lags a fresh warning by up to an
            # hour or two, still serving the PREVIOUS advisory's polygon -- whose apex sits
            # at the OLD fix and whose end cap stops short of the new tau-120. Geometric
            # coverage checks can't catch that (the old cone contains most of the new track),
            # so the advisory numbers themselves are compared when both are known.
            def _adv_major(_x):
                # Advisory number as a comparable integer. Accepts an int (12), or a string
                # that may carry an intermediate letter ('11A' -> 11); None if unknown.
                if _x is None:
                    return None
                _m = re.match(r'\s*(\d+)', str(_x))
                return int(_m.group(1)) if _m else None
            _knr = _adv_major(official_forecast.get('cone_adv_nr'))
            # Current advisory: warn_nr is JTWC-only (None on the NHC/CPHC path). The freshest
            # number is the TCP public advisory on official_forecast['pub_adv']; fall back to the
            # TCM's adv_nr. Compare majors so an INTERMEDIATE current advisory (11A) correctly
            # keeps its own last full-advisory cone (11) instead of self-drawing.
            _wnr = _adv_major(official_forecast.get('warn_nr')
                              or (official_forecast.get('pub_adv') or {}).get('adv_nr')
                              or official_forecast.get('adv_nr'))
            if _knr is not None and _wnr is not None and _knr < _wnr:
                _poly_ok = False
                print(f"[DEBUG] KMZ cone is advisory {_knr:03d} but the current advisory is "
                      f"{_wnr:03d} -> stale polygon rejected; self-drawing the envelope.")
            _tlat = np.asarray(official_forecast.get('lat', []), dtype=float)
            _tlon = np.asarray(official_forecast.get('lon', []), dtype=float)
            if len(_tlat) >= 2:
                try:
                    from shapely.geometry import Polygon as _SPoly, Point as _SPt
                    _shp = None
                    for _pp in _polys:
                        _g = _SPoly(_pp).buffer(0)
                        _shp = _g if _shp is None else _shp.union(_g)
                    _shp0 = _shp                 # cleaned union (pre-grace) -> also drawn below
                    _shp = _shp.buffer(0.75)   # ~45 nm grace so track edges count as covered
                    _inside = sum(int(_shp.contains(_SPt(float(lo), float(la)))) for la, lo in zip(_tlat, _tlon))
                    _frac = _inside / len(_tlat)
                    _t0_ok = bool(_shp.contains(_SPt(float(_tlon[0]), float(_tlat[0]))))
                    print(f"[DEBUG] KMZ cone covers {_inside}/{len(_tlat)} official track pts "
                          f"({_frac:.0%}); tau-0 covered: {_t0_ok}.")
                    # A real JTWC cone wraps essentially the WHOLE track and always starts at
                    # the storm. Partial coverage or a missing tau-0 means a mangled/stale
                    # polygon -- the old 60% bar let a half-parsed ring through.
                    if _frac < 0.9 or not _t0_ok:
                        _poly_ok = False
                        print("[DEBUG] KMZ cone rejected -> self-drawing the envelope instead.")
                    else:
                        # draw shapely's CLEANED exterior(s) rather than the raw ring, so a
                        # self-intersecting ring can never fill as a chord artifact.
                        try:
                            _polys = [list(_g.exterior.coords)
                                      for _g in getattr(_shp0, 'geoms', [_shp0])
                                      if not _g.is_empty]
                        except Exception:
                            pass
                except Exception as _ce:
                    print(f"[DEBUG] cone-coverage check skipped ({_ce}); trusting KMZ polygon.")
            if _poly_ok:
                for _poly in _polys:
                    try:
                        _plx, _ply = zip(*_poly)
                        # NHC's official track-uncertainty cone (its own layer).
                        ax.fill(_plx, _ply, color='white', alpha=0.30, transform=ccrs.PlateCarree(),
                                zorder=4.2, edgecolor='white', linestyle='--', linewidth=1.6, clip_on=True)
                        drew_cone_from_kmz = True
                        print(f"[DEBUG] NHC cone polygon: {len(_poly)} pts, "
                              f"lon {min(_plx):.1f}..{max(_plx):.1f}, lat {min(_ply):.1f}..{max(_ply):.1f}N")
                    except Exception:
                        pass
            if drew_cone_from_kmz:
                print(f"[DEBUG] Drew NHC official cone polygon(s) from KMZ.")

        # Prefer JTWC's official track (including one parsed from the KMZ) for the centerline,
        # markers, wind radii and labels; fall back to the multi-model consensus only when no
        # official forecast is available at all.
        cone_fc = None
        if _forecast_has_track(official_forecast):
            cone_fc = official_forecast
        elif consensus_forecast is not None and _forecast_has_track(consensus_forecast):
            cone_fc = consensus_forecast
            cone_is_consensus = True

        if cone_fc is not None:
            fc_lats, fc_lons, fc_fhrs = np.asarray(cone_fc['lat'], dtype=float), np.asarray(cone_fc['lon'], dtype=float), np.asarray(cone_fc['fhr'], dtype=float)
            fc_vmaxs = np.asarray(cone_fc.get('vmax', np.full(len(fc_fhrs), initial_vmax)), dtype=float)
            fc_mslps = np.asarray(cone_fc.get('mslp', np.full(len(fc_fhrs), float(mslp) if mslp != 'N/A' else 1010)), dtype=float)
            
            # The current fix spliced as tau-0 below can be HOURS ahead of this forecast's
            # synoptic init: at an INTERMEDIATE advisory the storm sits ~6 h past the OFCL
            # cycle, so early OFCL taus (e.g. tau-3, valid before the current fix) are already
            # in the PAST. Splicing the current fix then plotting those points hooks the line
            # BACKWARD to a location the storm has passed. Trim any tau at/behind the fix's lead
            # time so the line runs cleanly forward. (Full advisory -> offset ~0, nothing extra.)
            _fix_off_h = 0.0
            _fv, _ci = cone_fc.get('fix_valid'), cone_fc.get('init')
            if _fv is not None and _ci is not None:
                try:
                    # Cap at 9 h: a real intermediate advisory is at most 6 h past its synoptic
                    # OFCL cycle, so anything larger is a bad timestamp -- never let it trim away
                    # the whole forecast.
                    _fix_off_h = min(9.0, max(0.0, (_fv - _ci).total_seconds() / 3600.0))
                except (TypeError, AttributeError):
                    _fix_off_h = 0.0
            valid_idx = fc_fhrs > _fix_off_h
            fc_lats, fc_lons, fc_fhrs, fc_vmaxs, fc_mslps = fc_lats[valid_idx], fc_lons[valid_idx], fc_fhrs[valid_idx], fc_vmaxs[valid_idx], fc_mslps[valid_idx]
            
            if not np.isnan(lat) and not np.isnan(lon):
                cone_lats, cone_lons, cone_fhrs = np.insert(fc_lats, 0, lat), np.insert(fc_lons, 0, lon), np.insert(fc_fhrs, 0, 0)
                cone_vmaxs = np.insert(fc_vmaxs, 0, initial_vmax)
                cone_mslps = np.insert(fc_mslps, 0, float(mslp) if mslp != 'N/A' else 1010.0)
            else:
                cone_lats, cone_lons, cone_fhrs = fc_lats, fc_lons, fc_fhrs
                cone_vmaxs, cone_mslps = fc_vmaxs, fc_mslps

            # Dashed centerline with a THIN BLACK WRAP around each dash. (The old effect used a
            # 2.5-px stroke under a 2.5-px line -- identical widths, so no rim ever showed.)
            ax.plot(cone_lons, cone_lats, color=('#00E5FF' if cone_is_consensus else 'red'), linestyle='--', linewidth=2.5,
                    path_effects=[pe.withStroke(linewidth=4.3, foreground='black'), pe.Normal()],
                    transform=ccrs.PlateCarree(), zorder=5.0, clip_on=True)

            # Storm-motion at each point (used for both the wind-radii asymmetry and the swath).
            # Feeding the local segment motion (not a static current value) makes each point's
            # wind field bulge on the right-of-motion side, growing as the storm accelerates.
            if (not np.isnan(lat)) and (not np.isnan(lon)):
                _mlats = np.concatenate(([lat], np.asarray(fc_lats, dtype=float)))
                _mlons = np.concatenate(([lon], np.asarray(fc_lons, dtype=float)))
                _mfhrs = np.concatenate(([0.0], np.asarray(fc_fhrs, dtype=float)))
                _moff = 1
            else:
                _mlats, _mlons, _mfhrs = np.asarray(fc_lats, dtype=float), np.asarray(fc_lons, dtype=float), np.asarray(fc_fhrs, dtype=float)
                _moff = 0

            def _motion_at(j):
                a, b = max(0, j - 1), min(len(_mlats) - 1, j + 1)
                if a == b or (_mlats[a] == _mlats[b] and _mlons[a] == _mlons[b]):
                    return motion_dir_deg, storm_speed_kt
                _dt = max(1.0, float(_mfhrs[b] - _mfhrs[a]))
                return calculate_bearing_and_speed(_mlats[a], _mlons[a], _mlats[b], _mlons[b], _dt)

            # The four 34-kt quadrant radii [NE,SE,SW,NW] (nm) at each centerline point, using the
            # SAME q34 that gets drawn as the yellow wedge there -> the swath tracks the wedges on
            # every side (not just the furthest one). Falls back to the motion-asymmetric synthetic
            # estimate when the deck carried no radii (e.g. a weak tau with none in the ATCF).
            def _quad_radii_34(j):
                fhr = float(cone_fhrs[j])
                # Same 34-kt source the yellow wedges use: the cone's OWN radii -- official
                # a-deck/TCM values, or the multi-model consensus harvested from the vortex
                # models -- then the climatological estimate. So the danger swath hugs the union
                # of the wedges instead of a divergent Holland envelope. (On a consensus cone
                # cone_fc['radii'][34] is build_consensus_radii's output; on an official cone it
                # is radii_34, so both branches collapse to the same dict when present.)
                _src34 = (cone_fc.get('radii', {}) if isinstance(cone_fc, dict) else {}).get(34) or radii_34
                q = _src34.get(fhr) or _src34.get(int(round(fhr)))
                if not q or not any(v > 0 for v in q):
                    _dir, _spd = _motion_at(j)
                    q = estimate_wind_radii_climo(34, cone_vmaxs[j], cone_mslps[j], cone_lats[j], _dir, _spd)
                q = list(q or [0.0, 0.0, 0.0, 0.0])[:4]
                q += [0.0] * (4 - len(q))
                return [max(float(v), 0.0) for v in q]

            from scipy.interpolate import interp1d

            # Track-forecast error (nm) by lead time -> the "how far the center might be off"
            # term. Interpolated so any tau in the forecast gets a value.
            interp_track_err = interp1d(list(TRACK_ERROR_NM.keys()), list(TRACK_ERROR_NM.values()),
                                        fill_value="extrapolate")

            # Radius-of-uncertainty circle at each centerline point. The ENVELOPE is then the
            # union of the capsules between consecutive points. A single global convex hull
            # (the old approach) can only be *convex*, so on a recurving track it bridges the
            # INSIDE of the bend with a straight line; a per-segment union follows the curve.
            #
            # Swath radius = furthest 34-kt wind radius at the point (ties it to the wedges)
            #              + a fixed standoff buffer
            #              + track-forecast error at that lead time (fans out with time).
            def _build_circles(radius_fn):
                _c, _cx, _cy, _cr = [], [], [], []
                for i, fhr in enumerate(cone_fhrs):
                    if fhr <= 168:
                        rd = radius_fn(i, float(fhr)) / 60.0
                        th = np.linspace(0, 2 * np.pi, 100)
                        lo = cone_lons[i] + rd * np.cos(th) / np.cos(np.deg2rad(cone_lats[i]))
                        la = cone_lats[i] + rd * np.sin(th)
                        _c.append(np.column_stack([lo, la]))
                        _cx.append(cone_lons[i]); _cy.append(cone_lats[i]); _cr.append(rd)
                return _c, _cx, _cy, _cr

            # ASYMMETRIC analogue of _build_circles for the 34-kt swath: each point's outline is
            # the per-quadrant wind field (NOT a circle of the single largest radius) grown by an
            # ISOTROPIC pad. So the low-radius (e.g. poleward) side no longer bulges as far as the
            # high-radius side that actually carries the wind -- fixing a swath that ballooned
            # symmetrically off max(q34). Position uncertainty is directionless, so pad is added
            # equally to every quadrant; where it dominates (far taus / tiny wind field) the shape
            # goes round on its own. Quadrant radii are blended smoothly around the compass (via a
            # periodic linear interp of the four values) so the edge doesn't step at 90-deg seams.
            _SWATH_TH = np.linspace(0, 2 * np.pi, 144)
            _SWATH_BEAR = (90.0 - np.degrees(_SWATH_TH)) % 360.0   # math angle (CCW/E) -> compass
            _SWATH_XP = np.array([-45.0, 45.0, 135.0, 225.0, 315.0, 405.0])   # wrapped quad centers
            def _build_shapes(pad_fn):
                _c, _cx, _cy, _cr = [], [], [], []
                for i, fhr in enumerate(cone_fhrs):
                    if fhr <= 168:
                        _q = _quad_radii_34(i)                                 # [NE, SE, SW, NW]
                        _fp = np.array([_q[3], _q[0], _q[1], _q[2], _q[3], _q[0]])   # periodic
                        r_nm = np.interp(_SWATH_BEAR, _SWATH_XP, _fp) + pad_fn(i, float(fhr))
                        rd = r_nm / 60.0
                        lo = cone_lons[i] + rd * np.cos(_SWATH_TH) / np.cos(np.deg2rad(cone_lats[i]))
                        la = cone_lats[i] + rd * np.sin(_SWATH_TH)
                        _c.append(np.column_stack([lo, la]))
                        _cx.append(cone_lons[i]); _cy.append(cone_lats[i]); _cr.append(float(np.mean(rd)))
                return _c, _cx, _cy, _cr

            def _envelope_polys(circles, ccx, ccy, crd):
                # Union the per-point uncertainty circles into boundary polygon(s). Prefer a true
                # shapely union (follows concave bends, never self-intersects); fall back to a
                # numpy offset-ribbon with rounded end caps if shapely is unavailable.
                if len(circles) == 1:
                    return [(circles[0][:, 0], circles[0][:, 1])]
                if len(circles) < 2:
                    return []
                try:
                    from shapely.geometry import Polygon as _SPoly
                    from shapely.ops import unary_union
                    caps = []
                    for a, b in zip(circles[:-1], circles[1:]):
                        pts = np.vstack([a, b])
                        caps.append(_SPoly(pts[ConvexHull(pts).vertices]))   # local hull = capsule
                    env = unary_union(caps).buffer(0)
                    geoms = list(env.geoms) if env.geom_type == 'MultiPolygon' else [env]
                    return [g.exterior.xy for g in geoms]
                except Exception as _e:
                    print(f"[DEBUG] shapely cone-union unavailable ({_e}); using offset-ribbon envelope.")
                try:
                    cxx, cyy, rdeg = np.asarray(ccx, float), np.asarray(ccy, float), np.asarray(crd, float)
                    coslat = np.cos(np.deg2rad(cyy))
                    dx = np.gradient(cxx * coslat); dy = np.gradient(cyy)
                    L = np.hypot(dx, dy); L[L == 0] = 1.0
                    tx, ty = dx / L, dy / L; nx, ny = -ty, tx           # left-hand normal
                    lxL = cxx + (nx * rdeg) / coslat; lyL = cyy + ny * rdeg
                    lxR = cxx - (nx * rdeg) / coslat; lyR = cyy - ny * rdeg
                    aE = np.arctan2(ty[-1], tx[-1]); capE = np.linspace(aE - np.pi/2, aE + np.pi/2, 24)
                    exC = cxx[-1] + rdeg[-1]*np.cos(capE)/coslat[-1]; eyC = cyy[-1] + rdeg[-1]*np.sin(capE)
                    aS = np.arctan2(ty[0], tx[0]); capS = np.linspace(aS + np.pi/2, aS + 3*np.pi/2, 24)
                    sxC = cxx[0] + rdeg[0]*np.cos(capS)/coslat[0]; syC = cyy[0] + rdeg[0]*np.sin(capS)
                    xs = np.concatenate([lxL, exC, lxR[::-1], sxC]); ys = np.concatenate([lyL, eyC, lyR[::-1], syC])
                    return [(xs, ys)]
                except Exception as _e2:
                    print(f"[DEBUG] cone envelope fallback failed ({_e2}); skipping envelope.")
                    return []

            # (1) FORECAST CONE (gray) -- the classic track-uncertainty cone: where the CENTER
            # could be, sized from track-forecast error + a small buffer (NO wind field). Self-
            # drawn ONLY when JTWC's official cone polygon wasn't available (e.g. the forecast came
            # from the warning TEXT, which carries a centerline but no polygon). When the official
            # KMZ polygon WAS drawn we skip this so the cone isn't doubled.
            if not drew_cone_from_kmz:
                _cc, _ccx, _ccy, _ccr = _build_circles(lambda i, fhr: SWATH_BASE_BUFFER_NM + float(interp_track_err(fhr)))
                _self_cone = _envelope_polys(_cc, _ccx, _ccy, _ccr)
                for xs, ys in _self_cone:
                    ax.fill(xs, ys, color='white', alpha=0.30, transform=ccrs.PlateCarree(), zorder=4.1, clip_on=True)
                    ax.plot(xs, ys, color='white', alpha=0.55, linewidth=1.3, linestyle='--',
                            path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=4.12, clip_on=True)
                if _self_cone:
                    print("[DEBUG] Drew self-drawn track-uncertainty Forecast Cone (no official KMZ polygon).")

            # (2) 34-kt DANGER SWATH (cyan) -- wind field + buffer + position uncertainty (wider
            # than the cone above; always drawn). Sized from the same q34 as the yellow wedges so
            # it clears them, plus the standoff buffer and an error term that fans out with lead
            # time. The error term is CALIBRATED TO THIS ADVISORY whenever the official KMZ cone
            # passed the gates above: the static TRACK_ERROR_NM table is climatology, but the cone
            # encodes the uncertainty JTWC actually assigned to this storm (wider in weak steering,
            # tighter when locked in). For a swept-circle cone, the local cone radius at a
            # centerline point is simply its distance to the cone boundary. The larger of
            # (cone-derived, table) is then scaled by DANGER_ERROR_SCALE to match the padding of
            # JTWC's shaded ship-avoidance area -- including through the final weak taus, where the
            # 34-kt radii are zero and the entire (huge) circle is position uncertainty.
            _cone_err_by_j = {}
            if drew_cone_from_kmz and official_forecast and official_forecast.get('cone_polys'):
                try:
                    _bx, _by = [], []
                    for _pp in official_forecast['cone_polys']:
                        for _px, _py in _pp:
                            if np.isfinite(_px) and np.isfinite(_py):
                                _bx.append(float(_px)); _by.append(float(_py))
                    _bx = np.asarray(_bx, dtype=float); _by = np.asarray(_by, dtype=float)
                    if _bx.size >= 8:
                        for _j in range(len(cone_fhrs)):
                            _cl = max(0.2, np.cos(np.deg2rad(cone_lats[_j])))
                            _dnm = 60.0 * np.hypot((_bx - cone_lons[_j]) * _cl, _by - cone_lats[_j])
                            _cone_err_by_j[_j] = float(np.min(_dnm))
                        print(f"[DEBUG] Danger swath calibrated to KMZ cone: local radius "
                              f"{min(_cone_err_by_j.values()):.0f}-{max(_cone_err_by_j.values()):.0f} nm "
                              f"over {len(_cone_err_by_j)} taus (x{DANGER_ERROR_SCALE:.2f} scale).")
                except Exception as _de:
                    _cone_err_by_j = {}
                    print(f"[DEBUG] KMZ cone calibration failed ({_de}); using table errors only.")

            def _pos_err_nm(i, fhr):
                return DANGER_ERROR_SCALE * max(float(interp_track_err(fhr)),
                                                _cone_err_by_j.get(i, 0.0))

            circles, ccx, ccy, crd = _build_shapes(
                lambda i, fhr: SWATH_BASE_BUFFER_NM + _pos_err_nm(i, float(fhr)))

            def _draw_envelope(xs, ys):
                if not DRAW_DANGER_SWATH:
                    return
                nonlocal drew_danger_swath
                drew_danger_swath = True
                ax.fill(xs, ys, color=DANGER_SWATH_COLOR, alpha=0.12, transform=ccrs.PlateCarree(),
                        zorder=4.15, clip_on=True)
                ax.plot(xs, ys, color=DANGER_SWATH_COLOR, linewidth=2.0, linestyle=(0, (6, 3)),
                        path_effects=text_outline, transform=ccrs.PlateCarree(), zorder=4.65, clip_on=True)

            _sw_xmin = _sw_xmax = _sw_ymin = _sw_ymax = None
            for xs, ys in _envelope_polys(circles, ccx, ccy, crd):
                _draw_envelope(xs, ys)
                _xa = np.asarray(xs, dtype=float); _ya = np.asarray(ys, dtype=float)
                if _xa.size and _ya.size:
                    _sw_xmin = np.nanmin(_xa) if _sw_xmin is None else min(_sw_xmin, float(np.nanmin(_xa)))
                    _sw_xmax = np.nanmax(_xa) if _sw_xmax is None else max(_sw_xmax, float(np.nanmax(_xa)))
                    _sw_ymin = np.nanmin(_ya) if _sw_ymin is None else min(_sw_ymin, float(np.nanmin(_ya)))
                    _sw_ymax = np.nanmax(_ya) if _sw_ymax is None else max(_sw_ymax, float(np.nanmax(_ya)))

            # Refit the map tightly around the 34-kt danger swath: a minimum buffer on the snug
            # axis, then expand the other axis so the extent is square (perfect-square image). The
            # satellite disk + SST margin already cover more than this, so shrinking/growing the
            # view here never leaves a gap.
            if drew_danger_swath and _sw_xmin is not None:
                _sx, _sy = _sw_xmax - _sw_xmin, _sw_ymax - _sw_ymin
                if 0 < _sx < 120 and 0 < _sy < 120:   # guard against any dateline-wrap blow-up
                    _b = CONE_SWATH_BUFFER_DEG
                    _lon0, _lon1 = _sw_xmin - _b, _sw_xmax + _b
                    _lat0, _lat1 = _sw_ymin - _b, _sw_ymax + _b
                    _latside = max(_lat1 - _lat0, (_lon1 - _lon0) / map_aspect)
                    _lonside = _latside * map_aspect
                    _clon, _clat = (_lon0 + _lon1) / 2.0, (_lat0 + _lat1) / 2.0
                    EXTENT_LON_MIN, EXTENT_LON_MAX = _clon - _lonside / 2.0, _clon + _lonside / 2.0
                    EXTENT_LAT_MIN, EXTENT_LAT_MAX = _clat - _latside / 2.0, _clat + _latside / 2.0
                    ax.set_extent([EXTENT_LON_MIN, EXTENT_LON_MAX, EXTENT_LAT_MIN, EXTENT_LAT_MAX],
                                  crs=ccrs.PlateCarree())
                    print(f"[DEBUG] Cone extent refit to 34-kt swath: "
                          f"lon {EXTENT_LON_MIN:.1f}..{EXTENT_LON_MAX:.1f}, "
                          f"lat {EXTENT_LAT_MIN:.1f}..{EXTENT_LAT_MAX:.1f} (buffer {_b}deg).")

            # JTWC's real 34/50/64-kt quadrant radii (attached to the official forecast), keyed
            # by integer tau. Synthetic solver only fills taus JTWC left blank, and only if
            # SYNTH_RADII_FALLBACK is on -- so the wedges are JTWC's actual wind field, not a
            # pressure-derived guess.
            _jr = (cone_fc.get('radii') if isinstance(cone_fc, dict) else None) \
                  or {34: radii_34, 50: {}, 64: radii_64}
            def _radii_at(thr, fhr, vmx, mslp_pt, ylat, mdir, mspd):
                # A T-kt wind radius cannot exist where the intensity is below T kt. Real NHC
                # decks never violate this, but at an intermediate advisory we re-stamp the fix
                # (and trim the forecast line) to the newer, often-lower public-advisory wind
                # while still carrying the last synoptic TCM's radii -- which would otherwise
                # paint a 50-kt ring around a downgraded 45-kt point. estimate_wind_radii already
                # self-guards (vmax <= threshold -> empty); gate the harvested radii the same way.
                if np.isfinite(vmx) and float(vmx) < float(thr):
                    return None
                q = (_jr.get(thr, {}) or {}).get(int(round(float(fhr))))
                if q and any(v > 0 for v in q):
                    return q
                if SYNTH_RADII_FALLBACK:
                    return estimate_wind_radii_climo(thr, vmx, mslp_pt, ylat, mdir, mspd)
                return None

            _last_fc_i = len(fc_fhrs) - 1
            _mk = 0   # counts only the points that actually get a marker+callout
            cone_label_reqs = []   # callouts, placed after the loop with collision avoidance
            for i, (f_lat, f_lon, f_vmax, f_fhr) in enumerate(zip(fc_lats, fc_lons, fc_vmaxs, fc_fhrs)):
                # The tau=0 point coincides with the current fix, which is drawn separately (big
                # marker, JTWC radii, and the 995-mb initial callout below). Skip it here so it
                # isn't doubled with a marker/wedge/derived-pressure callout.
                if int(round(f_fhr)) <= 0:
                    continue
                if _mark_fhr(f_fhr, i == _last_fc_i):
                    seg_dir, seg_spd = _motion_at(i + _moff)
                    q34 = _radii_at(34, f_fhr, f_vmax, fc_mslps[i], f_lat, seg_dir, seg_spd)
                    q50 = _radii_at(50, f_fhr, f_vmax, fc_mslps[i], f_lat, seg_dir, seg_spd)
                    q64 = _radii_at(64, f_fhr, f_vmax, fc_mslps[i], f_lat, seg_dir, seg_spd)
                    # A point can mix sources -- model-consensus R34 with a climatological R50/R64
                    # (or vice versa) -- so enforce R64 <= R50 <= R34 per quadrant before drawing.
                    q50 = _nest_quads(q34, q50)
                    q64 = _nest_quads(q50, q64)
                    # Three nested JTWC wind-radii boundaries at each point: 34 kt (yellow, outer),
                    # 50 kt (orange, middle), 64 kt (red, inner). Draw largest first so the tighter,
                    # stronger-wind envelopes stack on top. plot_wind_field no-ops on None/empty.
                    plot_wind_field(ax, f_lon, f_lat, q34, 'yellow', alpha=0.45, transform=ccrs.PlateCarree(), zorder=4.8)
                    plot_wind_field(ax, f_lon, f_lat, q50, 'orange', alpha=0.50, transform=ccrs.PlateCarree(), zorder=4.85)
                    plot_wind_field(ax, f_lon, f_lat, q64, 'red',    alpha=0.55, transform=ccrs.PlateCarree(), zorder=4.9)
                    
                    color, marker = get_category_color(f_vmax)
                    cat_label = get_category_label(f_vmax)
                    ax.scatter(f_lon, f_lat, color=color, marker=marker, s=140, edgecolors='black', linewidths=1, transform=ccrs.PlateCarree(), zorder=6.0, clip_on=True)
                    ax.text(f_lon, f_lat, cat_label, color=get_category_text_color(f_vmax), fontsize=7, fontweight='bold', ha='center', va='center', transform=ccrs.PlateCarree(), zorder=6.1, clip_on=True)
                    
                    # Per-point callout, stacked as a column in the requested order:
                    #   DD/HHZ
                    #   LL.LL°N  LLL.LL°E   (position to 0.01 deg)
                    #   NNN kt, G NNN kt    (sustained + JTWC over-water gusts = 1.2x -> 5 kt)
                    if 'init' in cone_fc:
                        valid_time = cone_fc['init'] + timedelta(hours=int(f_fhr))
                        _l1 = valid_time.strftime('%d/%HZ')
                    else:
                        _l1 = f'{int(f_fhr)}h'
                    _l2 = (f"{abs(f_lat):.2f}\u00b0{'N' if f_lat >= 0 else 'S'}  "
                           f"{abs(f_lon):.2f}\u00b0{'E' if f_lon >= 0 else 'W'}")
                    _lines = [_l1, _l2]
                    if np.isfinite(f_vmax):
                        _g = int(round(f_vmax * 1.2 / 5.0)) * 5
                        _lines.append(f"{int(round(f_vmax))} kt, G {_g} kt")
                        _leg_winds = f"  {int(round(f_vmax)):3d} kt, G {_g:3d} kt"
                    else:
                        _leg_winds = ""
                    # Derived forecast MSLP (HAFS/Atkinson-Holliday blend) in hPa: 4th callout
                    # line + a fixed-width legend column. hPa == mb, labeled per request.
                    try:
                        _mp = float(fc_mslps[i])
                    except Exception:
                        _mp = float('nan')
                    if np.isfinite(_mp) and 800 < _mp < 1050:
                        _lines.append(f"{int(round(_mp))} hPa")
                        _leg_winds += f"  {int(round(_mp)):4d} hPa"
                    label_str = "\n".join(_lines)
                    # Same data flattened to one fixed-width line for the bottom-legend
                    # point list (rendered monospace there so the columns line up).
                    cone_legend_points.append((color, marker,
                        f"{_l1}  {abs(f_lat):5.2f}\u00b0{'N' if f_lat >= 0 else 'S'} "
                        f"{abs(f_lon):6.2f}\u00b0{'E' if f_lon >= 0 else 'W'}{_leg_winds}"))
                    # Collect the callout; it's placed after the loop by the collision-aware
                    # leader placer (vertical first, longer / diagonal only if boxed in). Side
                    # alternates and the base length grows with lead time, so the placer starts
                    # from a good guess and mostly only has to nudge.
                    _side = 1 if (_mk % 2 == 0) else -1
                    _base = min(30 + _mk * 17, 150)
                    _mk += 1
                    cone_label_reqs.append({'xy': (f_lon, f_lat), 'text': label_str,
                                            'color': 'white', 'fontsize': 8.0,
                                            'sign': _side, 'base': _base, 'leader': True,
                                            'leader_dashed_blue': True, 'zorder': 7.0})

            # Initial-fix callout (current position): JTWC's ANALYZED values verbatim -- the
            # warning's vmax and MSLP (e.g. 105 kt / 995 mb), NOT the derived forecast pressure.
            # If JTWC says 995, the dot reads 995. Added to the same request pile so it's placed
            # collision-aware with the forecast callouts.
            if not np.isnan(lat) and not np.isnan(lon):
                if isinstance(cone_fc, dict) and cone_fc.get('init') is not None:
                    # Label the CURRENT fix with its own valid time, not the forecast's synoptic
                    # init. At an intermediate advisory the fix is ~6 h newer, so 'init' would
                    # misdate the current position (21/12Z on the 21/18Z fix). fix_valid is set
                    # when the public advisory stamped this fix (see the override in the caller).
                    _ifix_dt = cone_fc.get('fix_valid') or cone_fc['init']
                    _il1 = _ifix_dt.strftime('%d/%HZ')
                else:
                    _il1 = '0h'
                _il2 = (f"{abs(lat):.2f}\u00b0{'N' if lat >= 0 else 'S'}  "
                        f"{abs(lon):.2f}\u00b0{'E' if lon >= 0 else 'W'}")
                _ilines = [_il1, _il2]
                if np.isfinite(initial_vmax):
                    _ig = int(round(initial_vmax * 1.2 / 5.0)) * 5
                    _ilines.append(f"{int(round(initial_vmax))} kt, G {_ig} kt")
                    _ileg_winds = f"  {int(round(initial_vmax)):3d} kt, G {_ig:3d} kt"
                else:
                    _ileg_winds = ""
                try:
                    _mp0 = float(mslp)
                except Exception:
                    _mp0 = float('nan')
                if np.isfinite(_mp0) and 800 < _mp0 < 1050:
                    _ilines.append(f"{int(round(_mp0))} hPa")
                    _ileg_winds += f"  {int(round(_mp0)):4d} hPa"
                _init_lbl = "\n".join(_ilines)
                # Current fix leads the bottom-legend point list, exactly like the first
                # line of JTWC's warning-graphic point table.
                _ic, _im = get_category_color(initial_vmax)
                cone_legend_points.insert(0, (_ic, _im,
                    f"{_il1}  {abs(lat):5.2f}\u00b0{'N' if lat >= 0 else 'S'} "
                    f"{abs(lon):6.2f}\u00b0{'E' if lon >= 0 else 'W'}{_ileg_winds}"))
                cone_label_reqs.append({'xy': (lon, lat), 'text': _init_lbl, 'color': 'white',
                                        'fontsize': 8.0, 'sign': -1, 'base': 30,
                                        'leader': True, 'leader_dashed_blue': True,
                                        'zorder': 7.0})

        # The consensus note is drawn BEFORE the callouts, not after. The placer fences
        # off every text artist already on the axes, so a note added afterwards is
        # invisible to it -- which is how the bottom-left note ended up underneath a
        # forecast callout. Nothing about the note itself changes; it just goes down
        # first, so the callouts have to route around it.
        if cone_is_consensus:
            # Central-Pacific (CP-numbered) systems are advised by CPHC Honolulu; the rest
            # of the east Pacific by NHC Miami. JTWC never issues here.
            _cone_agency = 'CPHC' if str(storm_id)[:2].upper() == 'CP' else 'NHC'
            _note = (f'Cone = {_cone_agency} official (advisory KMZ)\nCenterline = multi-model consensus'
                     if drew_cone_from_kmz else
                     f'Cone centerline = multi-model consensus\n({_cone_agency} official forecast unavailable)')
            ax.text(0.02, 0.02, _note,
                    transform=ax.transAxes, color='#00E5FF', fontsize=8.5, fontweight='bold',
                    ha='left', va='bottom', path_effects=text_outline,
                    bbox=dict(facecolor=AX_COLOR, alpha=0.85, edgecolor='#00E5FF', pad=4),
                    zorder=13, clip_on=True)

        # Place all cone callouts at once with the collision-aware leader placer. Process the
        # crowded near-storm points (east) first so they claim the close-in slots and the
        # sparse long-range points fan outward around them.
        if cone_label_reqs:
            cone_label_reqs.sort(key=lambda r: -r['xy'][0])
            declutter_leader_labels(ax, fig, cone_label_reqs, text_pe=text_outline)

    # Physical gate on every hour-0 ring: a T-kt wind radius can't exist where the CURRENT
    # intensity is below T kt. This matters at an intermediate advisory, where the fix is
    # re-stamped to the newer public-advisory wind while the rings still come from the last
    # synoptic TCM/OFCL. Without the gate the tau-0 50-kt radius the TCM carried (valid when
    # the fix was analyzed at 50 kt) paints a 50-kt ring around a downgraded sub-50-kt center.
    # estimate_wind_radii self-guards; the harvested TCM/OFCL radii do not.
    _iv0 = initial_vmax if np.isfinite(initial_vmax) else 0.0
    if _iv0 >= 64 and 0 in radii_64:
        plot_wind_field(ax, lon, lat, radii_64[0], 'red', alpha=0.55, transform=ccrs.PlateCarree(), zorder=4.9)
    if _iv0 >= 34 and 0 in radii_34:
        plot_wind_field(ax, lon, lat, radii_34[0], 'yellow', alpha=0.55, transform=ccrs.PlateCarree(), zorder=4.8)
    # 50-kt initial wedge: prefer NHC's tau-0 50-kt radii (attached to the official forecast);
    # only synthesize when none were given and the fallback is enabled. Both are gated by the
    # >=50 kt check so a downgraded sub-50-kt fix draws no 50-kt ring.
    if _iv0 >= 50:
        _r50_0 = ((official_forecast or {}).get('radii', {}).get(50, {}) or {}).get(0) if isinstance(official_forecast, dict) else None
        if _r50_0 and any(v > 0 for v in _r50_0):
            plot_wind_field(ax, lon, lat, _r50_0, 'orange', alpha=0.55, transform=ccrs.PlateCarree(), zorder=4.85)
        elif SYNTH_RADII_FALLBACK and ((0 in radii_34) or (0 in radii_64)):
            _m0 = float(mslp) if str(mslp) not in ('N/A', 'nan', 'None') else float('nan')
            _q50_0 = estimate_wind_radii_climo(50, initial_vmax, _m0, lat, motion_dir_deg, storm_speed_kt)
            _q50_0 = _nest_quads(radii_34.get(0), _q50_0)   # keep the 50-kt ring inside the 34-kt one
            plot_wind_field(ax, lon, lat, _q50_0, 'orange', alpha=0.55, transform=ccrs.PlateCarree(), zorder=4.85)

    # All wedges are registered by this point (per-tau cone rings + the hour-0 rings above);
    # draw them now with same-color intersection dimming. On single-point maps (ensemble /
    # deterministic hour-0 only) there are no same-color siblings, so this is a plain draw.
    flush_wind_fields(ax)

    if not np.isnan(lat) and not np.isnan(lon):
        color, marker = get_category_color(initial_vmax)
        cat_label = get_category_label(initial_vmax)
        ax.scatter(lon, lat, color=color, marker=marker, s=200, edgecolors='black', linewidths=1.5, transform=ccrs.PlateCarree(), zorder=10.0, clip_on=True)
        ax.text(lon, lat, cat_label, color=get_category_text_color(initial_vmax), fontsize=9, fontweight='heavy', ha='center', va='center', transform=ccrs.PlateCarree(), zorder=10.1, clip_on=True)

    colors = plt.cm.tab20(np.linspace(0, 1, len(tracks)))
    det_name_requests = []  # (model, color, end_lon, end_lat) placed last with collision avoidance
    det_stamp_reqs = []     # along-track value stamps, placed with the collision-aware leader placer
    # If the plotted models span more than one init cycle, tag each model name with its cycle so
    # it's clear which run each track came from (same mixed-cycle issue as the intensity chart).
    def _track_cycle_dt(tr):
        d = tr.get('init') if isinstance(tr, dict) else None
        if d is None:
            return None
        try:
            return datetime.strptime(str(int(d)), '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except Exception:
            return None
    _det_cycle_dts = {_track_cycle_dt(_t) for _t in tracks.values()}
    _det_cycle_dts.discard(None)
    _det_mixed_cycles = (not is_ensemble) and len(_det_cycle_dts) > 1
    _init_cyc_dts = sorted(_det_cycle_dts)   # model cycles actually plotted (for the init labels)
    if is_ensemble:
        # MSLP track coloring: REVERSED nipy_spectral with the floor DEEPENED to 890 mb. The
        # old 940-mb floor clipped every sub-940 segment to one color right when a WPac cyclone
        # gets interesting (super typhoons bottom out ~890-910 mb); at 890 the deep end gets
        # real gradient resolution. In the _r orientation, nipy_spectral's pure-black ~8% sits
        # at the HIGH-pressure end -- which would make weak 1010+ mb members vanish against the
        # black halo drawn behind each line -- so the trim cuts the TOP of the reversed map:
        # weakest segments land in violet, deepest in warm red, nothing in invisible black.
        gefs_norm = mcolors.Normalize(vmin=890, vmax=1020)
        gefs_cmap = mcolors.LinearSegmentedColormap.from_list(
            'nipy_spectral_deep', plt.cm.nipy_spectral_r(np.linspace(0.05, 0.92, 256)))
        
    for i, (model, track) in enumerate(tracks.items()):
        color = colors[i % len(colors)]
        # Fold onto the ensemble frame BEFORE drawing: a member that crosses 180 deg (E<->W sign
        # flip from parse_coord) otherwise draws a straight segment clear across the map, since a
        # LineCollection never splits an antimeridian-crossing segment.
        plot_lon = _unwrap_lons_to_ref(np.asarray(track['lon'], dtype=float), _ens_ref_lon)
        plot_lat = np.asarray(track['lat'], dtype=float)
        # Drop points that teleport out of the basin (a relocated/garbage fix): NaN just lifts
        # the pen, so they can't draw a stray line even when the frame itself is correct. Legit
        # long recurvers stay well inside these bounds.
        _oob = (np.abs(((plot_lon - _ens_ref_lon + 180.0) % 360.0) - 180.0) > 75.0) \
             | (np.abs(plot_lat - _ens_ref_lat) > 55.0)
        plot_lon = np.where(_oob, np.nan, plot_lon)
        plot_lat = np.where(_oob, np.nan, plot_lat)
        # ATCF codes MISSING intensity as 0 (and junk rows can carry absurd values) --
        # mask outside the physical window to NaN BEFORE the interpolate below, or the
        # min-MSLP coloring norm(0 hPa) clamps whole members to the deep-red 890-mb end
        # of the bar (the "900-mb invest members" bug of 2026-07-19).
        plot_mslp = np.asarray(track['mslp'], dtype=float)
        plot_mslp = np.where((plot_mslp < 850.0) | (plot_mslp > 1060.0), np.nan, plot_mslp)
        
        if is_ensemble:
            s = pd.Series(plot_mslp).interpolate().bfill().ffill()
            plot_mslp_clean = s.values
            if np.isnan(plot_mslp_clean).all(): plot_mslp_clean = np.full_like(plot_mslp_clean, 1000.0)
            
            pts = np.array([plot_lon, plot_lat]).T.reshape(-1, 1, 2)
            segments = np.concatenate([pts[:-1], pts[1:]], axis=1)
            
            lc_bg = LineCollection(segments, colors='black', linewidths=3.0, transform=ccrs.PlateCarree(), zorder=4.9, clip_on=True)
            ax.add_collection(lc_bg)
            lc = LineCollection(segments, cmap=gefs_cmap, norm=gefs_norm, transform=ccrs.PlateCarree(), zorder=5.0, clip_on=True)
            lc.set_array(plot_mslp_clean[:-1])
            lc.set_linewidth(1.5)
            ax.add_collection(lc)
            # GEFS/GEPS intentionally carry no per-track text labels — the MSLP
            # coloring + colorbar tell the story and keep the ensemble readable.
        else:
            ax.plot(plot_lon, plot_lat, color=color, linewidth=1.5, path_effects=[pe.withStroke(linewidth=3.5, foreground='black'), pe.Normal()], transform=ccrs.PlateCarree(), label=model, zorder=5.0, clip_on=True)
            # Little dots at each forecast data point along the track: line color, black rim.
            if len(plot_lon) > 0:
                ax.scatter(plot_lon, plot_lat, s=13, facecolors=[color], edgecolors='black',
                           linewidths=0.6, transform=ccrs.PlateCarree(), zorder=5.15, clip_on=True)
                _name = model
                if _det_mixed_cycles:
                    _cdt = _track_cycle_dt(track)
                    if _cdt is not None:
                        _name = f"{model} @{_cdt:%Hz}"
                # Compact min-MSLP series for the legend (hPa at 24/48/.../120 h), built
                # the same way the intensity chart builds its wind series. '·' = no value.
                _lt = np.array(SPAGHETTI_LEGEND_TAUS, dtype=float)
                _lfh = np.asarray(track['fhr'], dtype=float)
                _lms = np.asarray(track['mslp'], dtype=float)
                _lok = np.isfinite(_lfh) & np.isfinite(_lms) & (_lms > 0)
                if int(_lok.sum()) >= 2:
                    _order = np.argsort(_lfh[_lok])
                    _sp = np.interp(_lt, _lfh[_lok][_order], _lms[_lok][_order],
                                    left=np.nan, right=np.nan)
                    _series = "/".join("\u00b7" if np.isnan(v) else str(int(round(v))) for v in _sp)
                else:
                    _series = ""
                det_name_requests.append((_name, color, float(plot_lon[-1]), float(plot_lat[-1]), _series))
            # Per-point "hour / mslp / wind" stamps + leader lines on the map. Off by default
            # now (DET_STAMPS_ON_MAP=False) -- the numbers live in the legend instead. Dots stay.
            if DET_STAMPS_ON_MAP:
                _mslp = np.asarray(track['mslp'], dtype=float)
                _vmax = np.asarray(track['vmax'], dtype=float)
                def _det_label(k, _ms=_mslp, _vm=_vmax, _fh=np.asarray(track['fhr'], dtype=float)):
                    parts = [f"{int(round(_fh[k]))}h"]
                    if np.isfinite(_ms[k]) and _ms[k] > 0: parts.append(f"{int(round(_ms[k]))}")
                    if np.isfinite(_vm[k]) and _vm[k] > 0: parts.append(f"{int(round(_vm[k]))}kt")
                    # Stacked COLUMN (hour / mslp / wind on separate lines) -- narrower than the
                    # old ' · '-joined one-liner, so the leader callouts pack tighter without
                    # elbowing each other in the converged corridor.
                    return "\n".join(parts) if len(parts) > 1 else None
                label_track_intervals(ax, track['fhr'], track['lon'], track['lat'],
                                      label_fn=_det_label, color_fn=lambda k, _c=color: _c,
                                      interval_h=SPAGHETTI_LABEL_INTERVAL_H, fontsize=SPAGHETTI_LABEL_FONTSIZE,
                                      leader_sign=(1 if (i % 2 == 0) else -1), max_h=240.0,
                                      sink=(det_stamp_reqs if DET_STAMP_LEADERS else None))
                if not DET_STAMP_LEADERS:
                    label_track_intervals(ax, track['fhr'], track['lon'], track['lat'],
                                          label_fn=_det_label, color_fn=lambda k, _c=color: _c,
                                          interval_h=SPAGHETTI_LABEL_INTERVAL_H, fontsize=SPAGHETTI_LABEL_FONTSIZE,
                                          max_h=240.0)

    # Bold BLACK mean line on the ensemble spaghetti plots: the ensemble-mean aid (AEMN / CEMN /
    # NEMN) laid over the members so the central tendency stands out. A white halo keeps it legible
    # on both the dark ocean and the bright cloud tops. This is the closest public stand-in for the
    # missing deterministic run (e.g. the GEFS mean for the absent GFS/AVNO).
    if is_ensemble and ensemble_mean:
        _mlon = np.asarray(ensemble_mean.get('lon', []), dtype=float)
        _mlat = np.asarray(ensemble_mean.get('lat', []), dtype=float)
        _ok = np.isfinite(_mlon) & np.isfinite(_mlat)
        if int(_ok.sum()) >= 2:
            _mlon, _mlat = _mlon[_ok], _mlat[_ok]
            _mlon = _unwrap_lons_to_ref(_mlon, _ens_ref_lon)   # same anchor as the members
            ax.plot(_mlon, _mlat, color='black', linewidth=3.2,
                    path_effects=[pe.withStroke(linewidth=5.2, foreground='white'), pe.Normal()],
                    transform=ccrs.PlateCarree(), zorder=5.6, clip_on=True,
                    label=f"{ensemble_name or 'ensemble'} mean")
            _mname = f"{ensemble_name or 'ensemble'} mean"
            ax.text(_mlon[-1], _mlat[-1], _mname, color='black', fontsize=9, fontweight='bold',
                    ha='left', va='center',
                    path_effects=[pe.withStroke(linewidth=3.2, foreground='white')],
                    transform=ccrs.PlateCarree(), zorder=6.4, clip_on=True)
            # Value stamps along the mean every 24 h out to 240 h, as a neat vertical COLUMN
            # (hour / mslp / wind stacked) hovering just above the line -- the mean is the one
            # line on the ensemble maps that deserves per-point numbers.
            _mfhr_a = np.asarray(ensemble_mean.get('fhr', []), dtype=float)
            _mvmx_a = np.asarray(ensemble_mean.get('vmax', []), dtype=float)
            _mmsl_a = np.asarray(ensemble_mean.get('mslp', []), dtype=float)
            _mlon_a = np.asarray(ensemble_mean.get('lon', []), dtype=float)
            _mlat_a = np.asarray(ensemble_mean.get('lat', []), dtype=float)
            for _k in range(min(len(_mfhr_a), len(_mlon_a), len(_mlat_a))):
                _f = _mfhr_a[_k]
                if not (np.isfinite(_f) and np.isfinite(_mlon_a[_k]) and np.isfinite(_mlat_a[_k])):
                    continue
                _fi = int(round(_f))
                if _fi < 24 or _fi > 240 or _fi % 24 != 0:
                    continue
                _col = [f"{_fi}h"]
                if _k < len(_mmsl_a) and np.isfinite(_mmsl_a[_k]) and _mmsl_a[_k] > 0:
                    _col.append(f"{int(round(_mmsl_a[_k]))}")
                if _k < len(_mvmx_a) and np.isfinite(_mvmx_a[_k]) and _mvmx_a[_k] > 0:
                    _col.append(f"{int(round(_mvmx_a[_k]))}kt")
                if len(_col) < 2:
                    continue
                ax.annotate("\n".join(_col), xy=(float(_mlon_a[_k]), float(_mlat_a[_k])),
                            xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                            xytext=(0, 11), textcoords='offset points',
                            fontsize=6.4, color='white', fontweight='bold',
                            ha='center', va='bottom', linespacing=1.05,
                            zorder=6.35, clip_on=True, annotation_clip=True,
                            path_effects=[pe.withStroke(linewidth=2.2, foreground='black')])

    # Place the along-track value stamps with the collision-aware leader placer FIRST (so the
    # model-name labels below can then route around them). Order stamps near-to-far so the
    # crowded near-storm ones claim space before the sparse long-range ones.
    if det_stamp_reqs:
        det_stamp_reqs.sort(key=lambda r: -r['xy'][0])   # east (near-storm, crowded) first
        declutter_leader_labels(ax, fig, det_stamp_reqs, text_pe=text_outline)

    # Place deterministic model-name labels last, nudging each one off any text it
    # would overlap (its own track's stamps, SST labels, the other models' names)
    # so the names stay legible instead of stacking on the end-of-track stamps.
    # Model names are NO LONGER drawn on the map (they crowded the converged track
    # corridor); det_name_requests instead feeds one colored legend row per aid below.

    # Corner stamp: on the cone product this is the SATELLITE IMAGE capture time (the imagery
    # it's laid over); on the model products it's the model INIT hour, snapped to the 6-hourly
    # synoptic cycle (00/06/12/18Z) the guidance actually initialized from.
    if (show_cone_and_forecast or product_kind == 'ocean') and sat_dt is not None:
        time_str_box = sat_dt.strftime("%H%M UTC %d %b %Y")
    else:
        # Model plots: stamp the freshest MODEL cycle actually plotted (which lags the warning),
        # not the JTWC warning init -- otherwise 00z/06z guidance gets stamped with the 12z warning.
        _mc = max(_init_cyc_dts) if _init_cyc_dts else None
        _init_src = _mc if _mc is not None else (official_forecast['init'] if (official_forecast and 'init' in official_forecast) else None)
        time_str_box = synoptic_floor(_init_src).strftime("%H00 UTC %d %b %Y")
    
    ax.text(0.02, 0.98, time_str_box, transform=ax.transAxes, fontsize=11, fontweight='bold', color='white', va='top', ha='left', path_effects=text_outline, bbox=dict(facecolor=AX_COLOR, alpha=0.8, edgecolor='black', pad=5), zorder=12)

    if is_ensemble:
        # Member-MSLP bar on the LEFT edge, ticks and label on its left side so the map's
        # latitude labels (to its right) stay clear.
        lcax = fig.add_axes([lcax_x0, cax_y0, lcax_w, cax_h])
        sm = plt.cm.ScalarMappable(cmap=gefs_cmap, norm=gefs_norm)
        sm.set_array([])
        cbar = fig.colorbar(sm, cax=lcax, orientation='vertical', extend='both')
        cbar.set_label('Minimum MSLP (mb)', color=GLASS_ACCENT, weight='bold', path_effects=text_outline)
        cbar.ax.yaxis.set_ticks_position('left')
        cbar.ax.yaxis.set_label_position('left')
        _style_colorbar_frame(cbar)
        cbar.ax.tick_params(labelcolor='white', labelsize=10)
        for t in cbar.ax.get_yticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')
    if strm is not None:
        # Ocean-temp streamline bar keeps the RIGHT slot on every product, ensemble included
        # (it used to be squeezed out of the ensemble maps by the MSLP bar living there).
        cax = fig.add_axes([cax_x0, cax_y0, cax_w, cax_h])
        cbar = fig.colorbar(strm.lines, cax=cax, orientation='vertical', extend='both')
        _style_colorbar_frame(cbar)
        cbar.set_label('Ocean Current Temp (°C)', color=GLASS_ACCENT, weight='bold', path_effects=text_outline)
        cbar.ax.tick_params(labelcolor='white', labelsize=10)
        for t in cbar.ax.get_yticklabels():
            t.set_path_effects(text_outline)
            t.set_fontweight('bold')

    # "Valid:" -- for the CONE/advisory product, the issuing office's OWN advisory valid
    # time in the storm's regional local zone + UTC (NOT the render wall-clock); model
    # guidance keeps the time the graphic was generated. Office byline follows CP -> CPHC.
    #
    # Prefer the latest PUBLIC ADVISORY (TCP): when watches/warnings are up, NHC/CPHC issue
    # INTERMEDIATE / SPECIAL bulletins (e.g. '5A' at 2 AM) between the 6-hourly Forecast/
    # Advisories. The cone TRACK is still the last synoptic Forecast/Advisory (there is no
    # intermediate TCM), but the current position + watches/warnings drawn here ARE the
    # intermediate ones -- so stamp the intermediate advisory's number + time, mirroring
    # the official cone graphic ('Advisory 5A'). Falls back to the Forecast/Advisory DTG.
    _pub_nr = _pub_time = None
    if show_cone_and_forecast and isinstance(official_forecast, dict) \
            and storm_id[:2].upper() in ('AL', 'EP', 'CP'):
        try:
            # Reuse the public advisory already fetched for the cycle-reconcile guard, so the
            # number/time stamped here is the SAME advisory the track was reconciled against;
            # only fetch afresh if that path didn't run (e.g. track came from TCM/KMZ).
            _pub = official_forecast.get('pub_adv')
            if _pub is None:
                _tcp_txt = await asyncio.to_thread(fetch_nhc_tcp, storm_id)
                _pub = parse_nhc_tcp(_tcp_txt) if _tcp_txt else None
            if _pub:
                _pub_nr, _pub_time = _pub.get('adv_nr'), _pub.get('time')
                if _pub.get('intermediate'):
                    print(f"[DEBUG] Latest public advisory is INTERMEDIATE #{_pub_nr} "
                          f"({_pub_time.strftime('%d%H%MZ') if _pub_time else 'time n/a'}); "
                          f"cone track stays the last synoptic Forecast/Advisory.")
            # RECONCILE: if the plotted OFCL track trails this advisory's driving cycle (the
            # retry guard couldn't get aid_public to catch up), do NOT stamp the newer advisory
            # -- pin the header/valid-time to the cycle we actually plotted. That keeps the
            # label from outrunning the track, which is exactly what makes the official cone get
            # rejected and self-drawn. Almost never fires (the retry usually wins).
            if official_forecast.get('ofcl_lags_advisory'):
                _init = official_forecast.get('init')
                if _init is not None and not official_forecast.get('disseminated'):
                    official_forecast['disseminated'] = _init + timedelta(hours=3)
                print(f"[WARN] Header reconcile: plotted OFCL cycle trails public advisory "
                      f"#{_pub_nr}; labeling the plotted cycle"
                      f"{_init.strftime(' (%d%HZ)') if _init is not None else ''} instead.")
                _pub_nr = _pub_time = None
        except Exception as _pe:
            print(f"[DEBUG] Public advisory (TCP) fetch/parse skipped: {_pe}")

    _adv_disp = ((_pub_time or official_forecast.get('disseminated'))
                 if (show_cone_and_forecast and isinstance(official_forecast, dict)) else None)
    # Office + zone come from the advisory itself; see _advisory_office. Reuses the TCP
    # already parsed upstream, so this costs no extra fetch.
    _pa = (official_forecast.get('pub_adv') or {}) if isinstance(official_forecast, dict) else {}
    _office = _advisory_office(storm_id, _pa)
    time_str = (_advisory_valid_str(_adv_disp, storm_id, tz_abbr=_pa.get('tz'))
                if _adv_disp is not None
                else datetime.now(timezone.utc).strftime("%H%M UTC %a %b %d %Y"))
    _office_line = _OFFICE_NAME[_office]
    title_str = f'{_plot_title(title_suffix, storm_name, storm_id)}\n{_office_line}\nValid: {time_str}'

    # "Initialized" cycle handling differs by product:
    #  - CONE: it's NHC's (or CPHC's) official forecast. NHC/CPHC issue the full advisory on
    #    the 0300/0900/1500/2100 UTC cycle (~3 h after the synoptic analysis), so flooring to
    #    00/06/12/18Z mislabels it. Show the actual advisory DTG straight from the TCM (the
    #    same DTG shown in the bottom panel), or drop the field if none was parsed.
    #  - MODEL guidance / ensemble: show the MODEL cycle (range), which lags the advisory.
    if show_cone_and_forecast:
        # Prefer the PUBLIC advisory number ('5A' when intermediate); else the Forecast/
        # Advisory DTG + number parsed from the TCM/KMZ.
        if _pub_nr is not None:
            title_str += f' | Advisory #{_pub_nr}'
        else:
            _disp = official_forecast.get('disseminated') if official_forecast else None
            if _disp is not None:
                title_str += f' | Advisory {_disp.strftime("%d%H%MZ")}'
            # Suppress the advisory NUMBER when the plotted cycle lags the current advisory: any
            # number on hand (adv_nr/cone_adv_nr) belongs to the NEWER advisory, not the cycle we
            # drew, so showing it would re-introduce the very mismatch we're reconciling away.
            if not (official_forecast and official_forecast.get('ofcl_lags_advisory')):
                _anr = official_forecast.get('adv_nr') if official_forecast else None
                if _anr is None and official_forecast:
                    _anr = official_forecast.get('cone_adv_nr')
                if _anr is not None:
                    title_str += f' #{int(_anr)}'
    elif _init_cyc_dts:
        _mn, _mx = _init_cyc_dts[0], _init_cyc_dts[-1]
        if _mn == _mx:
            title_str += f' | Initialized: {_mx.strftime("%Hz %b %d %Y")}'
        elif _mn.date() == _mx.date():
            title_str += f' | Initialized: {_mn:%Hz}\u2013{_mx:%Hz %b %d %Y}'
        else:
            title_str += f' | Initialized: {_mn:%d/%Hz}\u2013{_mx:%d/%Hz} {_mx:%b %Y}'
    elif official_forecast and 'init' in official_forecast:
        _it = synoptic_floor(official_forecast['init'])
        title_str += f' | Initialized: {_it.strftime("%Hz %b %d %Y")}'

    # --- NHC coastal watches/warnings (cone product only) ------------------------------
    # Drawn at z 3.5-3.8, i.e. UNDER the cone fill (4.x) and tracks (5.x), so the official
    # graphics stack reads like NHC's own cone page. This is the NHC-specific layer preserved
    # from the legacy tropical_atl.py -- JTWC has no analog product. (Peak Storm Surge
    # inundation is now its OWN bundled product; see tc_surge.render_storm_surge below.)
    _wwa_drawn = False
    if show_cone_and_forecast and storm_id[:2].upper() in ('AL', 'EP', 'CP'):
        _adv = None
        if official_forecast:
            _adv = official_forecast.get('cone_adv_nr') or official_forecast.get('adv_nr')
        _adv_s = f"{int(_adv):03d}" if _adv is not None else None
        try:
            _wwa_drawn, _wwa_hazards = await fetch_and_plot_wwa(ax, storm_id, _adv_s, session, ccrs.PlateCarree())
        except Exception as _we:
            print(f"[DEBUG] watches/warnings layer skipped: {_we}")

    # County lines + interstates, drawn here (not with the base features) so they see the FINAL
    # extent -- the cone refits its window to the 34-kt swath AFTER the base layer, and the span
    # gate inside must test the zoomed width, not the wider pre-fit. Self-skips on wide views.
    try:
        draw_zoom_detail(ax)
    except Exception as _zde:
        print(f"[DEBUG] zoom-detail (counties/interstates) skipped: {_zde}")

    # Geographic reference layer (countries / cities / small islands), drawn LAST so it
    # filters against the FINAL extent (the cone refits its window to the 34-kt swath), at a
    # TOP zorder so place names sit above the cone, wedges, tracks and callouts.
    flush_wind_fields(ax)   # safety: draw any wedge registered after the main flush
    try:
        draw_geo_labels(ax)
    except Exception as _gle:
        print(f"[DEBUG] geo-label layer skipped: {_gle}")

    # --- TOP BAND: blue-theme title plate (left) + FROSTBYTE emblem badge (right),
    # the badge's bottom aligned to the title plate's bottom. Band + badge are fixed
    # INCHES converted to this figure's fractions, so they render the same physical
    # size on the standard (1276 px) and taller cone canvases alike. ---
    map_top = ax_y0 + ax_h
    band_bottom = map_top + (TITLE_BAND_GAP_IN / fig_height)
    band_h = TITLE_BAND_H_IN / fig_height

    icon_left = draw_frostbyte_icon(fig, ax_x0 + ax_w, band_bottom, 0.80 / fig_height)
    if icon_left is None:  # emblem unavailable -> legacy gradient banner
        banner_w, banner_h = 0.125, 0.050
        icon_left = ax_x0 + ax_w - banner_w
        draw_frostbyte_banner(fig, icon_left, band_bottom - 0.10 * banner_h, banner_w, banner_h)

    title_lines = title_str.split('\n')
    draw_title_plate(fig, ax_x0 - 0.004, band_bottom, band_h,
                     '\n'.join(title_lines[:-1]), title_lines[-1],
                     main_fontsize=12.0, accent_fontsize=10.0,
                     max_w=icon_left - (ax_x0 - 0.004) - 0.012)

    # Legend on every map product so the storm marker (blue D, etc.) is always explained,
    # not just on the cone product. Cone-specific rows are added only for the cone product.
    custom_handles, custom_labels = [], []
    _cone_point_lbls = set()   # labels of the forecast-point rows -> styled monospace below
    _det_lbl_colors = {}       # deterministic aid legend rows -> text tinted to line color

    # Wind-radii legend entries mirror the ring style: black core, colored wrap.
    # (Defined up here because BOTH the cone and the ensemble legends use it.)
    def _ring_handle(_c):
        return Line2D([0], [0], color='black', linewidth=1.6,
                      path_effects=[pe.withStroke(linewidth=4.0, foreground=_c), pe.Normal()])

    if len(obs_lats) > 1:
        custom_handles.append(Line2D([0], [0], color='white', linewidth=2.5, path_effects=text_outline))
        custom_labels.append('Observed Track (category-colored fixes)')

    if is_ensemble:
        # Ensemble spaghetti + bold mean (product-specific rows).
        _ename = ensemble_name or 'Ensemble'
        custom_handles.append(Line2D([0], [0], color=gefs_cmap(0.55), linewidth=2.0,
                                     path_effects=[pe.withStroke(linewidth=3.4, foreground='black'), pe.Normal()]))
        custom_labels.append(f'{_ename} member (min-MSLP colored)')
        custom_handles.append(Line2D([0], [0], color='black', linewidth=3.2,
                                     path_effects=[pe.withStroke(linewidth=5.2, foreground='white'), pe.Normal()]))
        custom_labels.append(f'{_ename} mean (24-h value stamps)')

    if (not is_ensemble) and (not show_cone_and_forecast) and tracks:
        # Deterministic model-track guidance: ONE legend row per aid, in its own line color
        # (with cycle tag when cycles are mixed), replacing the old on-map name labels. The
        # stamps explainer keeps a note row of its own.
        for _nm, _c, _ex, _ey, _series in det_name_requests:
            _lbl = f"{_nm}  {_series}" if _series else _nm
            custom_handles.append(Line2D([0], [0], color=_c, linewidth=2.2,
                                         path_effects=[pe.withStroke(linewidth=3.8, foreground='black'), pe.Normal()]))
            custom_labels.append(_lbl)
            _det_lbl_colors[_lbl] = _c
        custom_handles.append(Patch(facecolor='none', edgecolor='none'))
        custom_labels.append('(values = min MSLP, hPa @ 24/48/72/96/120 h)')

    if show_cone_and_forecast:
        if cone_is_consensus:
            custom_handles.append(Line2D([0], [0], color='#00E5FF', linestyle='--', linewidth=2.5, path_effects=text_outline))
            custom_labels.append('Consensus Track')
        else:
            custom_handles.append(Line2D([0], [0], color='red', linestyle='--', linewidth=2.5, path_effects=[pe.withStroke(linewidth=4.3, foreground='black'), pe.Normal()]))
            custom_labels.append('Official Forecast')
        custom_handles.append(Patch(facecolor='white', alpha=0.4, edgecolor='black'))
        custom_labels.append('Consensus Cone' if cone_is_consensus else 'Forecast Cone')
        if drew_danger_swath:
            custom_handles.append(Patch(facecolor=DANGER_SWATH_COLOR, alpha=0.18,
                                        edgecolor=DANGER_SWATH_COLOR, linestyle='--', linewidth=1.5))
            custom_labels.append('34-kt Wind Danger Area (FrostByte swath)')
        if _wwa_drawn:
            # NHC's standard coastal watch/warning colors, drawn in the same order they
            # stack on the map (watches under warnings).
            for _c, _l in (('red', 'Hurricane Warning'), ('magenta', 'Hurricane Watch'),
                           ('blue', 'Tropical Storm Warning'), ('yellow', 'Tropical Storm Watch')):
                custom_handles.append(Patch(facecolor=_c, alpha=0.55, edgecolor='black'))
                custom_labels.append(_l)
        # Explain the per-point callouts (the "time points" legend item). The swatch is the
        # SAME small dashed blue / black-outlined line the leaders are drawn with on the map,
        # and the label divides the info up exactly like the callout column reads:
        #   DD/HHZ  ->  position (0.01 deg)  ->  sustained wind, gusts.
        custom_handles.append(Line2D([0], [0], color='#33B5FF', linewidth=1.9,
                                     linestyle=(0, (5, 3)),
                                     path_effects=[pe.withStroke(linewidth=3.2, foreground='black'),
                                                   pe.Normal()]))
        custom_labels.append('Point callout:  DD/HHZ\nLL.LL\u00b0N LLL.LL\u00b0E\nwind kt, G gusts kt')
        # --- JTWC-warning-style forecast-point table, folded into the legend ---
        # Every marked track point (current fix first, then each forecast tau) gets its own
        # legend row: valid time, position, sustained wind + gusts, fronted by the SAME
        # category-colored marker it wears on the map. These labels are rendered monospace
        # (see the text-styling loop below) so the columns align like JTWC's tabular list.
        if cone_legend_points:
            custom_handles.append(Patch(facecolor='none', edgecolor='none'))
            custom_labels.append('Forecast points (time / position / winds / mslp):')
            for _pc, _pm, _pl in cone_legend_points:
                # Black-filled Cat-5 points need a light edge to read on the dark legend panel.
                _pe_edge = 'white' if str(_pc).lower() in ('#000000', '#000', 'black', 'k') else 'black'
                custom_handles.append(Line2D([0], [0], marker=_pm, color='w',
                                             markerfacecolor=_pc, markeredgecolor=_pe_edge,
                                             markersize=8, linestyle='None'))
                custom_labels.append(_pl)
                _cone_point_lbls.add(_pl)

    # --- Field-layer + wind-radii rows shared by ALL map products ---
    # Wind-radii rings appear on the cone (per-tau) and, at hour 0, on the ensemble and
    # deterministic maps -- so name them everywhere. SST contour + ocean-current streamlines
    # are drawn on every product too; the colorbars give their scales, these rows name them.
    if product_kind != 'ocean':   # the ocean product draws no rings
        custom_handles.append(_ring_handle('yellow'));  custom_labels.append('34-kt Wind Radii')
        custom_handles.append(_ring_handle('orange'));  custom_labels.append('50-kt Wind Radii')
        custom_handles.append(_ring_handle('red'));     custom_labels.append('64-kt Wind Radii')
    if show_cone_and_forecast:
        custom_handles.append(Patch(facecolor='none', edgecolor='none'))
        custom_labels.append('(radii valid over open ocean only)')
    if _sst_drawn:
        custom_handles.append(Line2D([0], [0], color='#FF4D4D', linewidth=1.5))
        custom_labels.append('SST contour (labeled \u00b0C)')
    if strm is not None:
        custom_handles.append(Line2D([0], [0], color='#FF8C1A', linewidth=1.2, marker='>',
                                     markersize=6, markevery=[1], markerfacecolor='#FF8C1A',
                                     markeredgecolor='#FF8C1A'))
        custom_labels.append('Ocean current streamlines')

    # Category markers, with the JTWC wind-class ranges spelled out so the legend carries
    # the same classification data as JTWC's (<34 / 34-63 / >63 kt), just at finer bins.
    cat_legend_items = [
        ('TD (<34 kt)', '#00BFFF', '^'), ('TS (34\u201363 kt)', '#00FA9A', 'o'),
        ('Cat 1 (64\u201382 kt)', '#FFD700', 'o'), ('Cat 2 (83\u201395 kt)', '#FFA500', 'o'),
        ('Cat 3 (96\u2013112 kt)', '#FF4500', 'o'), ('Cat 4 (113\u2013136 kt)', '#DA70D6', 'o'),
        ('Cat 5 (\u2265137 kt)', '#000000', 'o')
    ]
    for label, color, marker in cat_legend_items:
        # Black-filled Cat-5 swatch needs a light edge to read on the dark legend panel.
        _edge = 'white' if str(color).lower() in ('#000000', '#000', 'black', 'k') else 'black'
        custom_handles.append(Line2D([0], [0], marker=marker, color='w', markerfacecolor=color, markeredgecolor=_edge, markersize=8, linestyle='None'))
        custom_labels.append(label)

    if custom_handles:
        # Every map product drops its legend OUT of the map into the reserved bottom strip
        # (just under the longitude labels; on the cone, above the advisory panel), so it
        # never floats over the map content. Blue rim to match the panels.
        _leg_top = ax_y0 - (0.42 / fig_height)
        _map_w_px = ax.get_window_extent(fig.canvas.get_renderer()).width
        _leg_kw = dict(loc='upper center', bbox_to_anchor=(ax_x0 + ax_w / 2.0, _leg_top),
                       bbox_transform=fig.transFigure, fontsize=8, facecolor=GLASS_FILL,
                       edgecolor=GLASS_ACCENT, framealpha=1.0, fancybox=True,
                       labelspacing=0.4, borderpad=0.6, handletextpad=0.5, handlelength=2.0)
        legend = None

        # --- CONE PRODUCT: curated 3-column layout instead of the generic row-fitter. ---
        # Col 1: track/cone symbology (observed track, forecast line, cone, danger area,
        #         callout explainer, SST, streamlines) -- the "what the lines mean" column.
        # Col 2: the JTWC-style forecast-point table (header + chronological rows).
        # Col 3: wind-radii rings + the category marker scale -- the "what the rings and
        #         dots mean" column.
        # Columns are padded to equal length with invisible spacers so matplotlib's
        # column-major fill reproduces exactly this grouping.
        if show_cone_and_forecast and _cone_point_lbls:
            _c1, _c2, _c3 = [], [], []
            for _h, _l in zip(custom_handles, custom_labels):
                if _l.startswith('Forecast points') or _l in _cone_point_lbls:
                    _c2.append((_h, _l))
                elif (_l.endswith('Wind Radii') or _l.startswith('(radii')
                      or _l.startswith(('TD ', 'TS ', 'Cat '))):
                    _c3.append((_h, _l))
                else:
                    _c1.append((_h, _l))
            _nrows = max(len(_c1), len(_c2), len(_c3))
            for _c in (_c1, _c2, _c3):
                while len(_c) < _nrows:
                    _c.append((Patch(facecolor='none', edgecolor='none'), ' '))
            _oh = [h for _c in (_c1, _c2, _c3) for h, _ in _c]
            _ol = [l for _c in (_c1, _c2, _c3) for _, l in _c]

            _cone_fs = 8.5
            # Tighter vertical rhythm for the cone legend only: the point table makes this the
            # tallest legend of any product, so trim the row spacing and frame padding to pull
            # the whole box (and the advisory panel that parks beneath it) up a bit.
            _cone_labelspacing = 0.22
            _cone_borderpad = 0.4
            def _cone_legend(_cs):
                """Draw the curated legend at a given columnspacing; monospace is applied to
                the point rows BEFORE measuring, since it's wider than the default font."""
                _g = ax.legend(handles=_oh, labels=_ol, ncol=3, columnspacing=_cs,
                               **{**_leg_kw, 'fontsize': _cone_fs,
                                  'labelspacing': _cone_labelspacing,
                                  'borderpad': _cone_borderpad})
                for _t in _g.get_texts():
                    if _t.get_text() in _cone_point_lbls:
                        _t.set_family('monospace')
                fig.canvas.draw()
                return _g, _g.get_window_extent(fig.canvas.get_renderer()).width

            # Two passes: measure the natural width, then widen the two column gaps so the
            # legend frame spans the FULL map width -- it then stacks flush with the map
            # above and the advisory panel below (matching full-width strips).
            _lg, _w0 = _cone_legend(2.4)
            if _w0 <= _map_w_px:
                _fs_px = _cone_fs * fig.dpi / 72.0
                _lg, _w1 = _cone_legend(2.4 + (_map_w_px - _w0) / 2.0 / _fs_px)
                legend = _lg
            # else: too wide (unusually long labels) -> fall through to the generic fitter.

        if legend is None:
            # Generic fitter (ensemble/deterministic products, or a cone whose curated
            # layout didn't fit): pick the FEWEST rows whose natural width fits the map box,
            # then make sure the result also FITS THE STRIP vertically.
            #
            # Width alone is not a sufficient test. Row count trades the two dimensions in
            # OPPOSITE directions -- fewer rows = more columns = wider but shorter -- so the
            # first width-fitting option is already the shortest layout available. If THAT
            # one overflows the strip, no row count can rescue it and the last row just falls
            # off the bottom of the page (silently: nothing errors, the legend is simply
            # clipped). Stepping the font down is the only knob that converges, because it
            # shrinks both dimensions at once and frees columns as it goes. The strip above is
            # sized to make this rare; this is the guarantee for an unusually long aid list.
            #
            # The cone keeps its width-only behaviour: there the strip is shared with the
            # advisory panel (parked beneath the measured legend bottom) and 4.55" is tuned
            # for that pair, so a height cap here would fight the panel for the same space.
            _avail_h_px = (max(1.0, (_leg_top - 0.10 / fig_height) * fig.bbox.height)
                           if not show_cone_and_forecast else float('inf'))

            def _fit_rows(_fs):
                """Fewest-rows layout at font size `_fs` -> (legend, height_px)."""
                _last, _last_h = None, 0.0
                for _rows in (3, 4, 5, 6, 7, 8, 9, 10, 12):
                    _ncol = max(1, -(-len(custom_handles) // _rows))
                    _lg = ax.legend(handles=custom_handles, labels=custom_labels,
                                    ncol=_ncol, columnspacing=1.4,
                                    **{**_leg_kw, 'fontsize': _fs})
                    fig.canvas.draw()
                    _bb = _lg.get_window_extent(fig.canvas.get_renderer())
                    _last, _last_h = _lg, _bb.height   # keep the narrowest as the fallback
                    if _bb.width <= _map_w_px:
                        break
                return _last, _last_h

            for _fs in (8, 7.4, 6.8, 6.2, 5.6):
                legend, _leg_h_px = _fit_rows(_fs)
                if _leg_h_px <= _avail_h_px:
                    if _fs < 8:
                        print(f"[DEBUG] Legend: {len(custom_handles)} entries overflowed the "
                              f"{_avail_h_px / fig.dpi:.2f}in strip at 8pt; fitted at {_fs}pt.")
                    break
            else:
                print(f"[DEBUG] Legend: {len(custom_handles)} entries still overflow at 5.6pt "
                      f"({_leg_h_px / fig.dpi:.2f}in vs {_avail_h_px / fig.dpi:.2f}in strip).")
        style_glass_legend(legend, alpha=1.0)
        legend.set_zorder(20)
        for text in legend.get_texts():
            text.set_color('white')
            text.set_path_effects(text_outline)
            if text.get_text() in _cone_point_lbls:
                text.set_family('monospace')   # tabular point rows line up column-to-column
            _dc = _det_lbl_colors.get(text.get_text())
            if _dc is not None:
                text.set_color(_dc)            # deterministic aid names match their lines
        # Record the legend's ACTUAL bottom in figure-fraction so the advisory panel can be
        # parked just beneath it. The 3-line callout entry makes the legend taller than a
        # fixed offset can safely assume -- measuring it is what prevents the panel from
        # touching the last legend row (the collision the fixed 1.38" offset produced).
        fig.canvas.draw()
        try:
            _lg_bb = legend.get_window_extent(fig.canvas.get_renderer())
            _legend_bottom_frac = _lg_bb.y0 / fig.bbox.height
        except Exception:
            _legend_bottom_frac = ax_y0 - (1.30 / fig_height)

    # --- NHC-advisory-style panel, tucked BELOW the map, spanning the full map width and
    #     wrapped in the FrostByte blue accent. Mirrors the "SUMMARY OF ... INFORMATION"
    #     block of NHC's public advisories; also renders on the consensus cone (no
    #     official NHC forecast required). ---
    if show_cone_and_forecast and (not np.isnan(lat)) and (not np.isnan(lon)):
        # NHC classification. The TCM header is the authority when we parsed one (it
        # distinguishes subtropical / potential / post-tropical systems); otherwise
        # classify by wind on the SSHWS convention.
        _cls = (official_forecast or {}).get('cls')
        if not _cls:
            if initial_vmax >= 96:   _cls = "MAJOR HURRICANE"
            elif initial_vmax >= 64: _cls = "HURRICANE"
            elif initial_vmax >= 34: _cls = "TROPICAL STORM"
            else:                    _cls = "TROPICAL DEPRESSION"
        _lat_s = f"{abs(lat):.1f}\u00b0{'N' if lat >= 0 else 'S'}"
        _lon_s = f"{abs(lon):.1f}\u00b0{'E' if lon >= 0 else 'W'}"
        _mslp_s = f"{int(float(mslp))} mb" if str(mslp) not in ('N/A', 'nan', 'None') else "N/A"
        _spd_kt = int(round(storm_speed_kt)) if storm_speed_kt else 0
        _mv = f"{storm_dir_str or 'N/A'} ({int(motion_dir_deg)}\u00b0) at {_spd_kt} kt"
        _mph = int(round(initial_vmax * 1.15078))

        def _cmp8(b):
            return ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][int((b % 360) / 45 + 0.5) % 8]
        _pts = []
        for _loc in EPAC_LOCATIONS:
            _d = haversine(lat, lon, _loc['lat'], _loc['lon'])
            _b, _ = calculate_bearing_and_speed(lat, lon, _loc['lat'], _loc['lon'])
            _pts.append((_d, _loc['name'], _cmp8(_b)))
        _pts.sort(key=lambda t: t[0])
        _cells = [f"{nm[:15]:<15} {cmp:>2} {int(round(d)):>5} nm" for d, nm, cmp in _pts[:8]]
        while len(_cells) % 4:
            _cells.append("")
        _rows = ["     ".join(_cells[r:r + 4]).rstrip() for r in range(0, len(_cells), 4)]
        _pts_block = "\n".join(_rows)

        _disp = _pub_time or (official_forecast.get('disseminated') if official_forecast else None)
        # Central Pacific advisories are issued by CPHC Honolulu, not NHC Miami, and an
        # 'EP' storm becomes one of those the moment it crosses 140W -- so the byline
        # follows the advisory's own header line, not the ATCF prefix.
        _agency = _OFFICE_AGENCY[_office]
        _disp_s = f"     ISSUED BY {_agency} {_disp.strftime('%d%H%MZ')}" if _disp else ""
        _hdr = f"{_cls}   {storm_name}  ({storm_id})          ADVISORY VALID {time_str}{_disp_s}"

        # --- 12-ft seas extent (from the NHC Forecast/Advisory's '4 M SEAS' quadrant
        #     radii, when harvested) -- the NHC analog of JTWC's max-wave-height line.
        #     Advisories that carry no seas line at all (remnants, some post-tropical
        #     stages) drop the whole field rather than printing a dead 'N/A'. ---
        _seas = official_forecast.get('seas12') if official_forecast else None
        _seas_s = (f"       12-FT SEAS EXTEND UP TO  {int(max(_seas))} NM"
                   if _seas and max(_seas) > 0 else "")

        # --- Forecast PEAK: the plotted point of maximum winds -> valid time, position to
        #     0.01 deg, max winds, and JTWC-style gusts (1.2x, rounded to 5 kt). Uses the
        #     same centerline arrays the cone was drawn from, so it always matches the map.
        _peak_s = None
        try:
            _pv = np.asarray(cone_vmaxs, dtype=float)   # NameError (no cone drawn) -> caught
            _pf = np.asarray(cone_fhrs, dtype=float)
            _pla = np.asarray(cone_lats, dtype=float)
            _plo = np.asarray(cone_lons, dtype=float)
            _okp = np.isfinite(_pv) & np.isfinite(_pf) & np.isfinite(_pla) & np.isfinite(_plo)
            if _okp.any():
                _pi = int(np.nanargmax(np.where(_okp, _pv, -np.inf)))
                _pkv = int(round(_pv[_pi]))
                _pkg = int(round(_pkv * 1.2 / 5.0)) * 5     # JTWC over-water gust factor
                _pos = (f"{abs(_pla[_pi]):.2f}\u00b0{'N' if _pla[_pi] >= 0 else 'S'} "
                        f"{abs(_plo[_pi]):.2f}\u00b0{'E' if _plo[_pi] >= 0 else 'W'}")
                _when = f"{int(round(_pf[_pi]))}h"
                _idt = synoptic_floor(official_forecast.get('init')) if official_forecast else None
                if _idt is not None:
                    _vdt = _idt + timedelta(hours=float(_pf[_pi]))
                    _when = f"{_vdt:%d/%HZ} (tau {int(round(_pf[_pi]))}h)"
                _peak_s = (f"FORECAST PEAK INTENSITY  {_pkv} kt, GUSTS {_pkg} kt"
                           f"   at {_when}   near {_pos}")
        except Exception:
            _peak_s = None

        _body = (
            f"CURRENT CENTER  {_lat_s}  {_lon_s}       "
            f"MAX SUSTAINED WINDS  {int(round(initial_vmax))} kt ({_mph} mph)       "
            f"MSLP  {_mslp_s}\n"
            f"PRESENT MOVEMENT  {_mv}{_seas_s}\n"
            + (f"{_peak_s}\n" if _peak_s else "")
            + f"NEAREST POINTS OF APPROACH (bearing / distance from present center):\n"
            f"{_pts_block}"
        )

        # Box axes below the longitude labels + legend strip, matching map left edge/width.
        # Top edge sits a fixed gap beneath the MEASURED legend bottom, so a taller legend
        # (the 3-line callout entry) pushes the panel down instead of overlapping it.
        try:
            _leg_bot = _legend_bottom_frac
        except NameError:
            _leg_bot = ax_y0 - 1.30 / fig_height
        _box_top = _leg_bot - (0.10 / fig_height)
        _box_bottom = 0.10 / fig_height
        _abox = fig.add_axes([ax_x0, _box_bottom, ax_w, _box_top - _box_bottom], zorder=11)
        _abox.set_xticks([]); _abox.set_yticks([])
        _abox.set_facecolor(GLASS_FILL)
        _abox.patch.set_alpha(0.94)
        for _sp in _abox.spines.values():
            _sp.set_edgecolor(GLASS_ACCENT)
            _sp.set_linewidth(1.6)
        _abox.text(0.006, 0.90, _hdr, transform=_abox.transAxes, color=GLASS_ACCENT,
                   fontsize=10.0, fontweight='bold', va='top', ha='left',
                   family='monospace', path_effects=text_outline)
        _abox.text(0.006, 0.66, _body, transform=_abox.transAxes, color='white',
                   fontsize=8.5, va='top', ha='left', family='monospace',
                   linespacing=1.35, path_effects=text_outline)

    # FrostByte watermark, bottom-left inside the map frame.
    if draw_map_watermark:
        draw_map_watermark(ax)
    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    map_image_path = os.path.join(output_dir, f'{storm_id}_{title_suffix.lower().replace(" ", "_")}_{timestamp_str}.png')
    plt.savefig(map_image_path, dpi=MAP_EXPORT_DPI, facecolor=fig.get_facecolor(), pad_inches=0)
    if _FB_CAPTURE["on"]:
        _fb_pts = _fb_build_track_points(official_forecast, lat, lon, initial_vmax,
                                         mslp, storm_name, storm_id)
        _fb_pts += _fb_build_radii_points(lat, lon, radii_34, radii_64)
        _fb_pts += _fb_build_obs_points(obs_lats, obs_lons)
        _fb_capture_fig(fig, _capture_label(title_suffix, storm_name), ax=ax,
                        hover_points=_fb_pts)
    else:
        plt.close()
    print(f"[DEBUG] {title_suffix} plot successfully generated. Saved to: {map_image_path}")
    print(f"✅ Generated {map_image_path}")   # house line the GUI scrapes: one slide per product

    # Stamp the advisory this cone drew, for the rota's staleness test (see
    # write_advisory_stamp). Cone product only: the guidance and ensemble panels plot
    # models, carry no advisory of their own, and must not speak for one.
    if show_cone_and_forecast:
        write_advisory_stamp(output_dir, storm_id,
                             _pub_nr or (official_forecast or {}).get('adv_nr'),
                             office=_advisory_office(storm_id, _pa), adv_time=_pub_time)

    # Interactive copy next to the PNG: the same tracks with a legend you can
    # switch models out of. Non-fatal — the figure is already saved and
    # reported, so a failure costs only the browser-side map.
    try:
        import fb_track_web
        fb_track_web.emit_from_product(
            tracks, colors, map_image_path, storm_id, storm_name, title_suffix,
            official_forecast=official_forecast, obs_lats=obs_lats,
            obs_lons=obs_lons, obs_vmax=obs_vmax, is_ensemble=is_ensemble,
            ensemble_name=ensemble_name,
            cone_lons=locals().get('cone_lons'),
            cone_lats=locals().get('cone_lats'),
            hazards=locals().get('_wwa_hazards'),
            stamp=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ"))
    except Exception as _e:                                   # noqa: BLE001
        print(f"[DEBUG] interactive track export skipped ({type(_e).__name__}): {_e}")


# ---- Model-intensity chart styling -------------------------------------------------------
# Declutter the spaghetti by grouping it: each ensemble FAMILY gets a hue and its raw members are
# drawn as dimmed shades of that hue, while the deterministic models and ensemble MEANS are lifted
# as bold, opaque, white-cored lines outlined in a distinct color. The eye then sees three faint
# colored member-clouds plus a handful of clear "main" lines instead of ~70 equal-weight lines.
INTENSITY_FAMILY_CMAP = {'CHIPS-ens': plt.cm.YlOrBr, 'GEFS': plt.cm.Blues, 'GEPS': plt.cm.Greens, 'NAVGEM-ens': plt.cm.Purples,
                         'EPS': plt.cm.Oranges, 'FGN-ens': plt.cm.RdPu}
# NHC/ATCF '-I' (interpolated / early-arriving) tech IDs for each late-cycle model. When
# the intensity chart's hour 0 is anchored to a newer JTWC warning, any lag-shifted main
# line IS the manufactured interpolated aid, and its legend entry is relabeled accordingly
# (GFS @12z under an 18z warning -> AVNI), matching Burg-style chart nomenclature.
INTERP_AID_IDS = {'GFS': 'AVNI', 'HAFS-A': 'HFAI', 'HAFS-B': 'HFBI', 'ECMWF': 'EMXI',
                  'UKMET': 'EGRI', 'CMC': 'CMCI', 'NAVGEM': 'NVGI', 'COAMPS-TC': 'CTCI',
                  'HWRF': 'HWFI', 'HMON': 'HMNI', 'DeepMind': 'GDMI', 'JMA-GSM': 'JGSI'}

INTENSITY_MAIN_COLORS = {
    'GFS ens mean': '#5AA9F0', 'CMC ens mean': '#3FD07A', 'NAVGEM ens mean': '#C08CF0',
    'ECMWF ens mean': '#FFD400',
    'HAFS-A': '#FF3B30', 'HAFS-B': '#FF7A00', 'CMC': '#FF9F1C', 'NAVGEM': '#FF3EA5',
    'UKMET': '#22D3EE', 'ECMWF': '#FFE14D', 'GFS': '#3B82F6', 'JMA-GSM': '#A0FF4D',
    'COAMPS-TC': '#FF6EC7',
    'FBYT': '#8B5CF6',                # FrostByte house aid (fbyt.py)
    'FBYT-e': '#F97316',              # ECMWF-driven FBYT (fbyt_e.py, FBYE)
    'FBYT-dry': '#C77DFF',            # dry-air-aware FBYT (FBY2)
    'FBYT ens mean': '#C4B5FD',       # GEFS-driven FBYT ensemble mean
    'GenCast': '#00C2A8',             # DeepMind GenCast ensemble mean (track-map only)
    'HWRF': '#2DD4BF', 'HMON': '#9AE600',
    'DeepMind': '#FF4DC4',            # GDMI -- Burg draws this dashed pink
    'CHIPS': '#FFB000',               # MIT CHIPS -- TC-intensity model (OFCL-track run)
    # Decay-SHIPS: bright green, NOT the old gold #F5C518 -- that sat right between the two
    # ECMWF yellows (ECMWF #FFE14D / ECMWF ens mean #FFD400) on the intensity chart and was
    # indistinguishable from them. Green is the only open hue here (yellower than HWRF's teal,
    # greener than HMON's lime); the black line-halo keeps it legible over the TS green band.
    'Decay-SHIPS': '#2ECC40', 'SHIPS': '#E8873A', 'LGEM': '#B49CFF', 'Int consensus': '#E8E8E8',
    'AIFS': '#00E5A0', 'GraphCast': '#FFB3C6', 'Pangu': '#C4B5FD', 'FourCastNet': '#93C5FD',
}
def _intensity_family(key):
    """Which dimmed member-cloud a track belongs to, or None if it's a main (bold) model."""
    k = str(key)
    if k.startswith('AP'):
        return 'GEFS'
    if k.startswith('CP') or k == 'CC00':
        return 'GEPS'
    if k.startswith('NP') or k == 'NC00':
        return 'NAVGEM-ens'
    if (k.startswith(('EP', 'EE')) and k != 'EEMN'):
        return 'EPS'
    if re.fullmatch(r'F0[0-4]\d', k):
        return 'FGN-ens'
    if re.fullmatch(r'CHP\d', k):
        return 'CHIPS-ens'   # CHIPS alternate-track variants (CHP2..CHP7)
    return None


# --- Intensity-chart SCOPE (shared) --------------------------------------------------------
# One definition of "which aids belong on the intensity chart", used for BOTH the plotted lines
# AND the Consensus(Mean)/IQR + cone intensity, so the white dash is exactly the mean of the bold
# lines shown and the cone can never disagree with the chart. Hurricane-scale intensity aids only:
# coarse globals + their ensembles get their own track products and mostly add noise here.
_INTENSITY_GLOBAL_NAMES = {'GFS', 'ECMWF', 'UKMET', 'CMC', 'NAVGEM', 'JMA-GSM',
                           'GFS ens mean', 'ECMWF ens mean', 'CMC ens mean', 'NAVGEM ens mean',
                           'AIFS', 'GraphCast', 'Pangu', 'FourCastNet'}
_INTENSITY_GLOBAL_FAMILIES = {'GEFS', 'GEPS', 'NAVGEM-ens', 'EPS'}
# AVNI/EMXI exception: the interpolated GFS/ECMWF are core members of the classic '-I' intensity
# set, so those deterministic lines stay even though the other coarse globals are dropped.
_INTENSITY_INTERP_KEEP = {'GFS', 'ECMWF', 'ECMWF ens mean'}
_INTENSITY_EXCLUDE_NAMES = {'GenCast'}   # track-only aid (weak intensity), mean line kept off
# Member-cloud IDs kept off the intensity chart entirely: GenCast G0xx, FBYT-ens FE3x, and the
# DeepMind FGN TC-ensemble members F0xx. The FGN members were previously shown here; Evan moved
# them to the TRACK product only (2026-07-22) -- the DeepMind MEAN line ('DeepMind') still stays.
_INTENSITY_MEMBER_EXCLUDE_RE = re.compile(r'(?:G0[0-4]|FE[0-3]|F0[0-4])\d')


def _intensity_chart_scope(tracks, hurricane_only=True):
    """Filter a track dict to the intensity chart's displayed aids. Drops GenCast + the member
    clouds kept off the panel (GenCast / FBYT-ens / DeepMind-FGN members), and -- when
    hurricane_only -- the coarse globals and their ensembles except the interp-set keepers."""
    out = {k: v for k, v in tracks.items()
           if str(k) not in _INTENSITY_EXCLUDE_NAMES
           and not _INTENSITY_MEMBER_EXCLUDE_RE.fullmatch(str(k).strip())}
    if hurricane_only:
        out = {k: v for k, v in out.items()
               if k in _INTENSITY_INTERP_KEEP
               or (k not in _INTENSITY_GLOBAL_NAMES
                   and _intensity_family(k) not in _INTENSITY_GLOBAL_FAMILIES)}
    return out


async def create_intensity_plot(tracks, title_suffix, storm_name, storm_id, vmax, mslp, official_forecast=None, output_dir=OUTPUT_DIR):
    os.makedirs(output_dir, exist_ok=True)
    # --- Chart scope: hurricane-scale intensity guidance only (shared _intensity_chart_scope) ---
    # Coarse global models and their ensembles structurally can't resolve an intense TC core and
    # get their own dedicated track products; the DeepMind FGN ensemble MEMBERS are track-only now.
    # The SAME scope drives the Consensus(Mean)/IQR + cone below, so they always agree.
    _before = len(tracks)
    tracks = _intensity_chart_scope(tracks, hurricane_only=True)
    if len(tracks) != _before:
        print(f"[DEBUG] Intensity chart: scope kept {len(tracks)}/{_before} aids "
              f"(globals/ensembles + FGN/GenCast/FBYT-ens members excluded).")
    fig = plt.figure(figsize=(12, 9), facecolor=BG_COLOR)
    ax = fig.add_subplot(1, 1, 1)
    ax.set_facecolor(AX_COLOR)
    
    initial_vmax = float(vmax) if vmax != 'N/A' else 35.0
    # --- Hour-0 handling, NHC-interpolation style -------------------------------------
    # The old behavior hard-snapped EVERY trace's hour-0 value to the observed intensity,
    # which produced a vertical cliff at t=6h for the coarse global members (their own
    # analysis of a 125-kt typhoon is often 40-60 kt). Replaced with the procedure NHC's
    # interpolator (and Tomer Burg's "early arriving" plots) actually uses:
    #   MAIN lines  -> the hour-0 intensity OFFSET (obs minus model) is applied in full at
    #                  t=0 and relaxed linearly to zero by OFFSET_DECAY_H, so the line
    #                  starts at the cyan dot but keeps the model's own evolution shape.
    #   MEMBER clouds -> no snap at all; they start at their own analysis value. Honest,
    #                  and it removes the artificial cliff entirely.
    # Additionally, any run lagging the newest plotted cycle is time-shifted onto current
    # valid times (a 00z run next to an 06z cycle has its fhr reduced by 6), which is the
    # essence of how the "I" aids (AVNI/EMXI/GDMI...) are manufactured.
    snap_to_official = True          # master switch for the offset correction on mains
    OFFSET_DECAY_H   = 48.0          # hours over which the hour-0 offset relaxes to zero
    INTERP_LAGGED    = True          # shift lagged runs onto the newest cycle's valid time
    # How MEMBER clouds attach to the single hour-0 intensity point (the cyan dot):
    #   'pin'    -> ORIGINAL FrostByte behavior: every member's hour-0 value IS the current
    #               official intensity, then its own raw values from the first real tau on.
    #               All lines emanate from the dot; weak global members (GEPS/NEPS) show a
    #               steep first-step drop -- that drop is the model's own weak analysis.
    #   'offset' -> NHC-interpolation style: the full (obs - model) hour-0 offset, decaying
    #               to zero by OFFSET_DECAY_H -- the same treatment the bold mains get.
    #               Smooth, but lifts weak member clouds for the first ~two days.
    #   'none'   -> members start at their own raw analysis values (honest clouds; this was
    #               the behavior that made GEPS look detached from the dot).
    MEMBER_SNAP = 'pin'
    # Where MEMBER wind values come from:
    #   'raw' -> the tracker's own 10-m vmax. Coarse global members read 60-100 kt too weak
    #            for an intense core EVEN WHEN their pressure deepens realistically -- which
    #            is why this chart was contradicting the ensemble track maps (those color by
    #            min-MSLP, which was screaming Cat 4-5 while raw winds said Cat 2-3).
    #   'ah'  -> winds derived from each member's OWN min pressure via the inverse
    #            Atlantic Dvorak pressure-wind table -- the same
    #            story the MSLP coloring on the track maps tells.
    #   'max' -> elementwise max(raw, AH-from-pressure): trusts whichever signal is stronger,
    #            falls back to raw wherever a member carries no pressure. RECOMMENDED.
    MEMBER_WIND_SOURCE = 'max'
    categories = {'Cat 5': (137, 1e4, '#FF00FF', 0.2), 'Cat 4': (113, 136, '#DA70D6', 0.2), 'Cat 3': (96, 112, '#FF4500', 0.2), 'Cat 2': (83, 95, '#FFA500', 0.2), 'Cat 1': (64, 82, '#FFD700', 0.2), 'TS': (34, 63, '#00FA9A', 0.2)}  # Cat 5 ymax effectively infinite (clipped to the axes top)
    for cat, (ymin, ymax, color, alpha) in categories.items(): ax.axhspan(ymin, ymax, facecolor=color, alpha=alpha)
    for b in [64, 83, 96, 113, 137]: ax.axhline(b, color='white', linestyle='--', linewidth=0.5, alpha=0.5)
    for cat, y_pos in {'Cat 5': 137, 'Cat 4': 113, 'Cat 3': 96, 'Cat 2': 83, 'Cat 1': 64, 'TS': 34}.items(): ax.text(2, y_pos + 1, cat, color='white', va='bottom', ha='left', fontsize=10, fontweight='bold', path_effects=pe_stroke, clip_on=True)
        
    ax.set_xlim(0, 168)
    ax.set_xlabel('Forecast Hour', fontsize=12, color=GLASS_ACCENT, fontweight='bold'); ax.xaxis.label.set_path_effects(pe_stroke)
    ax.set_ylabel('Wind Speed (kt)', fontsize=12, color=GLASS_ACCENT, fontweight='bold'); ax.yaxis.label.set_path_effects(pe_stroke)
    ax.tick_params(axis='both', colors='white')
    for label in ax.get_xticklabels() + ax.get_yticklabels(): label.set_color('white'); label.set_path_effects(pe_stroke)
    for spine in ax.spines.values(): spine.set_color(GLASS_ACCENT); spine.set_linewidth(2.0)
    ax.grid(True, linestyle='--', color='gray', alpha=0.4)
    
    intervals = [0, 24, 48, 72, 96, 120, 144, 168]
    colors = plt.cm.tab20(np.linspace(0, 1, len(tracks)))
    # Newest init across all plotted models -> lets each legend label stamp its own
    # cycle ("@18z"), with a day prefix ("@02/12z") for any model lagging onto an
    # earlier day so a stale run is visible instead of hidden by the hour-0 snap.
    _inits = [t.get('init') for t in tracks.values() if t.get('init') is not None]
    _ref_init = max(_inits) if _inits else None
    # --- Burg/NHC "early arriving" anchor ------------------------------------------------
    # NHC's interpolator (the '-I' aids -- AVNI/HFAI/CTCI/GDMI on polarwx-style charts)
    # anchors hour 0 to the CURRENT ADVISORY's synoptic time, not to the newest model
    # cycle: each model's latest available run is shifted forward by its lag (a 12z run
    # under an 18z warning plots with fhr-6, its first 6 h consumed) and its hour-0
    # intensity is pinned to the official value with the offset relaxing over
    # OFFSET_DECAY_H. Adopting the same anchor also fixes a real inconsistency here: the
    # OFCL line's forecast hours are relative to the WARNING time, so anchoring the models
    # to the model cycle was drawing the two families 6 h out of alignment on one axis.
    _interp_anchor = None
    try:
        _wsyn = synoptic_floor(official_forecast.get('init')) if official_forecast else None
        if _wsyn is not None:
            _w_int = int(_wsyn.strftime('%Y%m%d%H'))
            if _ref_init is None or _w_int > int(_ref_init):
                _ref_init = _w_int
                _interp_anchor = _wsyn
    except Exception:
        _interp_anchor = None
    def _cycle_str(tr):
        d = tr.get('init')
        if d is None:
            return ''
        try:
            dt = datetime.strptime(str(int(d)), '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except Exception:
            return ''
        same_day = False
        if _ref_init is not None:
            try:
                rdt = datetime.strptime(str(int(_ref_init)), '%Y%m%d%H').replace(tzinfo=timezone.utc)
                same_day = (dt.date() == rdt.date())
            except Exception:
                same_day = False
        return f"{dt:%Hz}" if same_day else f"{dt:%d/%Hz}"
    # Pre-classify: build each ensemble family's member list so members get ordered shades.
    _fam_members = {k: [] for k in INTENSITY_FAMILY_CMAP}
    for _k in tracks:
        _f = _intensity_family(_k)
        if _f is not None:
            _fam_members[_f].append(_k)
    for _f in _fam_members:
        _fam_members[_f].sort()
    _style = {}
    for _f, _mem in _fam_members.items():
        _cmap = INTENSITY_FAMILY_CMAP[_f]
        _den = max(len(_mem) - 1, 1)
        _n = len(_mem)
        # Small families (<=15): white-core+outline. Big swarms: drop core AND stroke
        # (stroke edges ignore alpha -> 50 ribbons paint a wall); thin flat low-alpha lines.
        _big = _n > 15
        _mem_alpha = (float(np.clip(3.0 / max(_n, 1), 0.16, 0.26)) if _big
                      else float(np.clip(2.6 / max(_n, 1), 0.28, 0.42)))
        _mem_lw = 0.7 if _big else 0.85
        for _j, _k in enumerate(_mem):
            _shade = _cmap(0.42 + 0.42 * (_j / _den))
            if _big:
                _style[_k] = {'color': _shade, 'lw': _mem_lw, 'alpha': _mem_alpha,
                              'main': False, 'pe': [pe.Normal()], 'zorder': 2.8, 'text': _shade}
            else:
                _style[_k] = {'color': 'white', 'lw': _mem_lw, 'alpha': _mem_alpha,
                              'main': False, 'zorder': 3.0, 'text': _shade,
                              'pe': [pe.withStroke(linewidth=2.2, foreground=_shade), pe.Normal()]}

    def _prep_trace(track, mode, member=False):
        """Align a track to the newest plotted cycle and return (fhr, vmax) ready to draw.
        1) member wind source: per MEMBER_WIND_SOURCE, member winds can be lifted by the
           inverse Atkinson-Holliday winds implied by the member's own min pressure --
           coarse global members deepen pressure far more realistically than they spin
           up 10-m wind, so this is what makes the chart agree with the MSLP-colored
           ensemble track maps;
        2) valid-time shift: a run lagging the reference cycle has its forecast hours
           reduced by the lag, so hour-0 on the chart is the SAME wall-clock moment for
           every line (this is the manufactured-interpolated-aid trick);
        3) hour-0 attachment per `mode`:
           'offset' -> add (obs - model) at hour 0, decaying linearly to zero by
                       OFFSET_DECAY_H (cliff-free; used for the bold mains);
           'pin'    -> overwrite/insert hour 0 with the official intensity, leave the
                       rest raw (the original single-point FrostByte look);
           'none'   -> raw."""
        f = np.asarray(track['fhr'], dtype=float)
        v = np.maximum(np.asarray(track['vmax'], dtype=float), 0.0)
        try:
            m = np.asarray(track.get('mslp', []), dtype=float)
        except Exception:
            m = np.array([])
        if m.shape != f.shape:
            m = np.full_like(f, np.nan)
        good = np.isfinite(f) & np.isfinite(v)
        f, v, m = f[good], v[good], m[good]
        if f.size == 0:
            return f, v
        order = np.argsort(f)
        f, v, m = f[order], v[order], m[order]
        if member and MEMBER_WIND_SOURCE in ('ah', 'max'):
            _penv = 1010.0
            with np.errstate(invalid='ignore'):
                # inverse Atlantic Dvorak table: winds implied by the member's own pressure
                v_ah = np.interp(m, _DVORAK_ATL_P[::-1], _DVORAK_ATL_V[::-1])
            v_ah = np.where(np.isfinite(m) & (m < _penv) & (m > 800), v_ah, np.nan)
            if MEMBER_WIND_SOURCE == 'ah':
                v = np.where(np.isfinite(v_ah), v_ah, v)
            else:
                v = np.where(np.isfinite(v_ah), np.maximum(v, v_ah), v)
        if INTERP_LAGGED and _ref_init is not None and track.get('init') is not None:
            try:
                _lag = (datetime.strptime(str(int(_ref_init)), '%Y%m%d%H')
                        - datetime.strptime(str(int(track['init'])), '%Y%m%d%H')).total_seconds() / 3600.0
            except Exception:
                _lag = 0.0
            if _lag > 0:
                f = f - _lag
                keep = f >= -1e-6
                f, v = f[keep], v[keep]
                if f.size == 0:
                    return f, v
        if snap_to_official and mode == 'offset':
            v0 = float(np.interp(0.0, f, v))
            off = initial_vmax - v0
            v = v + off * np.clip(1.0 - f / OFFSET_DECAY_H, 0.0, 1.0)
            if f[0] > 0:
                f = np.insert(f, 0, 0.0)
                v = np.insert(v, 0, initial_vmax)
        elif snap_to_official and mode == 'pin':
            if abs(f[0]) < 1e-6:
                v[0] = initial_vmax
            else:
                f = np.insert(f, 0, 0.0)
                v = np.insert(v, 0, initial_vmax)
        return f, v

    _legend_text_colors = []
    vbucket = [initial_vmax]   # feeds the y-axis zoom; only PLOTTED values go in

    # --- JTWC official forecast (OFCL) as its own bold reference line, like the black
    # OFCL trace on NHC/Burg-style guidance charts. White core + near-black outline so
    # it reads as "official" against the colored model lines on the dark background. ---
    if official_forecast:
        try:
            _of = np.asarray(official_forecast.get('fhr', []), dtype=float)
            _ov = np.asarray(official_forecast.get('vmax', []), dtype=float)
            _m = np.isfinite(_of) & np.isfinite(_ov) & (_ov > 0)
            if _m.sum() >= 2:
                _of, _ov = _of[_m], _ov[_m]
                ax.plot(_of, _ov, color='white', linewidth=2.6, alpha=1.0, zorder=7.5,
                        path_effects=[pe.withStroke(linewidth=6.0, foreground='#101010'), pe.Normal()],
                        label=f"NHC OFCL {'/'.join(str(int(round(x))) for x in _ov)}")
                _legend_text_colors.append('white')
                vbucket.extend(_ov.tolist())
        except Exception as _oe:
            print(f"[DEBUG] OFCL intensity line skipped: {_oe}")

    _skipped_no_vmax = []
    for i, (model, track) in enumerate(tracks.items()):
        st = _style.get(model)
        if st is None:   # main model: deterministic run or ensemble mean -> bold, on top.
            # BLACK core wrapped in the model's color (was white-core): reads crisper against
            # the bright category bands and can't be confused with the white consensus dash.
            _oc = INTENSITY_MAIN_COLORS.get(model, colors[i % len(colors)])
            st = {'color': 'black', 'lw': 2.3, 'alpha': 1.0, 'main': True,
                  'pe': [pe.withStroke(linewidth=5.5, foreground=_oc), pe.Normal()],
                  'zorder': 6.0, 'text': _oc,
                  'ls': '--' if model == 'DeepMind' else '-'}
        plot_fhr, plot_vmax = _prep_trace(track, 'offset' if st['main'] else MEMBER_SNAP, member=not st['main'])
        # An aid whose intensity column is empty/zero (many raw global tracks) draws as a
        # meaningless line along the floor -- skip it from the INTENSITY chart entirely.
        _raw_v = np.asarray(track['vmax'], dtype=float)
        if plot_vmax.size == 0 or not np.any(_raw_v[np.isfinite(_raw_v)] > 0):
            _skipped_no_vmax.append(str(model))
            continue
        vbucket.extend(plot_vmax[np.isfinite(plot_vmax)].tolist())
        # Legend label = model + winds at init and each 24 h (init/24/48/.../168)
        if len(plot_fhr) > 0:
            order = np.argsort(plot_fhr)
            fo = np.asarray(plot_fhr)[order]
            vo = np.asarray(plot_vmax)[order]
            sp = np.interp(intervals, fo, vo, left=np.nan, right=np.nan)
            sp_txt = "/".join("·" if np.isnan(s) else f"{int(round(s))}" for s in sp)
            _cyc = _cycle_str(track)
            # The hour-0 offset pin (+ valid-time shift when lagged) IS the NHC
            # interpolation, so ANY main receiving that treatment displays under its '-I'
            # tech ID -- HWRF -> HWFI, HAFS-A -> HFAI, HMON -> HMNI, GFS -> AVNI -- whether
            # or not the run happened to be same-cycle with the warning. This matches
            # Burg-style 'early arriving' nomenclature; the '@18z' tag still shows the
            # source cycle. Aids without an '-I' identity (CHIPS) keep their names.
            _dispname = model
            if snap_to_official and st['main']:
                _dispname = INTERP_AID_IDS.get(model, model)
            lbl = f"{_dispname} @{_cyc} {sp_txt}" if _cyc else f"{_dispname} {sp_txt}"
        else:
            lbl = model
        ax.plot(plot_fhr, plot_vmax, color=st['color'], linewidth=st['lw'], alpha=st['alpha'],
                linestyle=st.get('ls', '-'), path_effects=st['pe'], label=lbl, zorder=st['zorder'])
        _legend_text_colors.append(st['text'])
            
    if _skipped_no_vmax:
        print(f"[DEBUG] Intensity chart: skipped {len(_skipped_no_vmax)} aid(s) with no usable "
              f"vmax: {sorted(_skipped_no_vmax)}")

    if tracks:
        common_fhrs = np.arange(0, 169, 6)
        # Consensus/IQR over the SHARED MAIN-model population (intensity_main_population) -- the SAME
        # aids that drive the cone intensity, FBYT collapsed to one vote, so the white dash and the
        # cone can never disagree. `tracks` is already scope-filtered to the main lines above.
        _cstack, _cnames = intensity_main_population(tracks, common_fhrs)
        all_vmax = _cstack if _cstack is not None else np.full((1, len(common_fhrs)), np.nan)
            
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            mean_vmax, q25, q75 = np.nanmean(all_vmax, axis=0), np.nanpercentile(all_vmax, 25, axis=0), np.nanpercentile(all_vmax, 75, axis=0)
        # Consensus/IQR only where >= 2 aids actually contribute. When the shorter aids run
        # out (CHIPS ends ~114 h) the mean otherwise snaps onto whichever single line is
        # left -- the vertical-jump artifact -- so those hours are masked instead and the
        # dashed mean/IQR band end cleanly at the last multi-model hour.
        _nsup = np.sum(np.isfinite(all_vmax), axis=0)
        # ...and also end the mean when support COLLAPSES (not just when it hits 1): when
        # the CHIPS family runs out at ~114 h the population drops 9 -> 2 and the "mean"
        # snaps onto the two hurricane models -- the vertical-leap artifact. Require at
        # least half the chart's peak SUSTAINED support (floor 2) for the consensus to draw.
        # "Sustained" is the key word: dozens of GEFS members carry only an initial fix
        # (legend '20/·/·/·'), so they ALL pile onto the f0 column. Taking 0.5*raw-peak off
        # that f0/f6 spike drove _min_needed ABOVE the real multi-aid population, and the
        # mean/IQR blanked out everywhere past f0. Reference the peak at fhr >= 24 h, by
        # which the single-fix members have dropped out, so the threshold tracks forecasters.
        _ref = _nsup[common_fhrs >= 24]
        _peak_support = (float(np.max(_ref)) if _ref.size and np.max(_ref) >= 2
                         else float(np.nanmax(_nsup)) if _nsup.size else 2.0)
        _min_needed = max(2, int(np.ceil(0.5 * _peak_support)))
        mean_vmax = np.where(_nsup < _min_needed, np.nan, mean_vmax)
        q25 = np.where(_nsup < _min_needed, np.nan, q25)
        q75 = np.where(_nsup < _min_needed, np.nan, q75)
        ax.fill_between(common_fhrs, q25, q75, color='gray', alpha=0.4, label='IQR (25-75%)')
        ax.plot(common_fhrs, mean_vmax, color='white', linestyle='--', linewidth=3, path_effects=pe_stroke, label='Consensus (Mean)')
        _legend_text_colors += ['#BFBFBF', 'white']   # IQR, Consensus (match handle order)

    ax.scatter(0, initial_vmax, color='cyan', edgecolors='black', s=100, zorder=10, label='Initial Intensity')
    _legend_text_colors.append('cyan')               # Initial Intensity

    # Zoom the y-axis to the spread of the PLOTTED lines (incl. the initial dot and the
    # OFCL trace), leaving a ~8 kt buffer above the strongest and below the weakest.
    # vbucket was accumulated in the plot loop, so skipped zero-vmax aids can't drag the
    # floor to zero anymore.
    if len(vbucket) >= 2:
        pad = 8.0
        ax.set_ylim(max(0.0, min(vbucket) - pad), max(vbucket) + pad)
    else:
        ax.set_ylim(0, 210)

    # (Right-side per-model end stamps removed: they duplicated the value strings already
    # shown in the bottom legend and ran into it on the lower-right. The bottom legend is
    # now the single source for each model's init/24h/.../168h winds.)

    # Legend spans the FULL plot width (0-168 h). Pick the largest column count whose natural
    # width still fits the axes, then re-lay it with mode='expand' so it stretches edge-to-edge.
    renderer = fig.canvas.get_renderer()
    ax_w_px = ax.get_window_extent(renderer).width
    _leg_kw = dict(facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT, fontsize=6.5, fancybox=True,
                   columnspacing=1.0, handlelength=1.3, handletextpad=0.4, labelspacing=0.35)
    _best_nc = 2
    for nc in (6, 5, 4, 3, 2):
        legend = ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.30), ncol=nc, **_leg_kw)
        fig.canvas.draw()
        if legend.get_window_extent(renderer).width <= ax_w_px:
            _best_nc = nc
            break
    # Anchor the legend's TOP edge just below whatever the x-axis actually occupies (tick
    # numbers + 'Forecast Hour' label), measured in pixels and converted to axes fraction.
    # The old fixed anchor put the frame's top at y=-0.02, which ran the glass border straight
    # through the tick labels and buried the axis title.
    def _place_legend():
        fig.canvas.draw()
        _ax_bb = ax.get_window_extent(renderer)
        _low_px = _ax_bb.y0
        for _t in ax.get_xticklabels():
            try: _low_px = min(_low_px, _t.get_window_extent(renderer).y0)
            except Exception: pass
        try: _low_px = min(_low_px, ax.xaxis.label.get_window_extent(renderer).y0)
        except Exception: pass
        _gap_px = 6.0
        _leg_top = (_low_px - _gap_px - _ax_bb.y0) / _ax_bb.height   # axes-fraction y of legend top
        _leg = ax.legend(loc='upper left', bbox_to_anchor=(0.0, _leg_top - 0.10, 1.0, 0.10),
                         mode='expand', ncol=_best_nc, **_leg_kw)
        fig.canvas.draw()
        return _leg
    legend = _place_legend()
    # bbox_inches='tight' grows the exported canvas around anything hanging below the figure,
    # so a many-row legend was stretching the whole product taller. Instead of letting the
    # legend spill past the bottom, shrink the AXES upward until the legend's bottom edge
    # sits inside the figure, keeping the export at the standard product size.
    for _ in range(4):
        _overshoot = 0.010 * fig.bbox.height - legend.get_window_extent(renderer).y0
        if _overshoot <= 1.0:
            break
        _d = _overshoot / fig.bbox.height
        _pos = ax.get_position()
        ax.set_position([_pos.x0, _pos.y0 + _d, _pos.width, max(_pos.height - _d, 0.30)])
        legend.remove()
        legend = _place_legend()
    style_glass_legend(legend, alpha=0.9)
    # Color each legend label to match its line (model color; gray IQR, white
    # consensus, cyan initial keep their handle colors too).
    def _legend_handle_color(h):
        getter = getattr(h, 'get_color', None)
        if getter is not None:
            try:
                c = getter()
                if c is not None and not (isinstance(c, str) and c == 'none'):
                    return c
            except Exception:
                pass
        for name in ('get_facecolor', 'get_facecolors', 'get_edgecolor'):
            getter = getattr(h, name, None)
            if getter is None:
                continue
            try:
                c = np.asarray(getter())
            except Exception:
                continue
            if c.ndim == 2 and len(c):
                return c[0]
            if c.ndim == 1 and len(c) in (3, 4):
                return c
        return 'white'

    handles = getattr(legend, 'legend_handles', None)
    if handles is None:
        handles = getattr(legend, 'legendHandles', [])
    for idx, (h, text) in enumerate(zip(handles, legend.get_texts())):
        tc = _legend_text_colors[idx] if idx < len(_legend_text_colors) else _legend_handle_color(h)
        text.set_color(tc)
        text.set_path_effects(pe_stroke)
        
    # --- Blue-theme title plate (left) + FROSTBYTE banner (right), bottom-aligned
    # to the bottom of the banner's white rim. ---
    # --- Blue-theme title plate (left) + FROSTBYTE emblem badge (right), bottom-
    # aligned to the title plate's bottom. ---
    band_bottom = 0.905
    icon_left = draw_frostbyte_icon(fig, 0.90, band_bottom, BADGE_SIZE_INTENSITY)
    _band_top = band_bottom + BADGE_SIZE_INTENSITY          # top of the emblem badge
    if icon_left is None:  # emblem unavailable -> legacy gradient banner
        banner_w, banner_h = 0.135, 0.052
        icon_left = 0.90 - banner_w
        draw_frostbyte_banner(fig, icon_left, band_bottom - 0.10 * banner_h, banner_w, banner_h)
        _band_top = band_bottom + 0.80 * banner_h           # top of the banner rim
    # Title plate TOP-aligned with the top of the FrostByte badge (it's shorter than the
    # badge, so bottom-anchoring both left their tops visibly out of line).
    _plate_h = 0.052 * 0.80
    draw_title_plate(fig, 0.125, _band_top - _plate_h, _plate_h,
                     _plot_title(title_suffix, storm_name, storm_id), None, main_fontsize=12.0,
                     max_w=icon_left - 0.125 - 0.012)
    # Header init: this is a MODEL-guidance plot, so label it with the cycle the models
    # actually came from (the freshest A-deck run plotted, _ref_init), NOT the JTWC warning
    # time. The global models post a few hours late, so at a 21z run the newest complete
    # A-deck is often the 12z cycle while JTWC's current warning is already 18z -- labeling
    # the plot "18z" over 12z data is exactly the stale-looking mismatch. Show the model
    # cycle, and append the warning cycle only when it's a different synoptic time.
    # Header init: label the model cycle(s). Because the public feeds update at different rates,
    # this chart routinely mixes cycles (e.g. HAFS/GEFS 06z alongside 00z CMC/UKMET/GEPS). Show
    # the actual SPAN and flag it "(mixed cycles)" rather than pretending everything is the newest
    # run -- the per-model "@Hz" tags in the legend give the exact cycle for each line.
    _inits_dt = []
    for _v in _inits:
        try:
            _inits_dt.append(datetime.strptime(str(int(_v)), '%Y%m%d%H').replace(tzinfo=timezone.utc))
        except Exception:
            pass
    _hdr = None
    _sub = None
    if _inits_dt:
        _mn, _mx = min(_inits_dt), max(_inits_dt)
        if _mn == _mx:
            _hdr = f"Models initialized {_mx.strftime('%Hz %b %d %Y')}"
        elif _mn.date() == _mx.date():
            _hdr = f"Models initialized {_mn:%Hz}\u2013{_mx:%Hz %b %d %Y}  (mixed cycles)"
        else:
            _hdr = f"Models initialized {_mn:%d/%Hz}\u2013{_mx:%d/%Hz}  {_mx:%b %Y}  (mixed cycles)"
        # Burg-style relabel when hour 0 is anchored to a newer NHC advisory: these lines
        # are then manufactured interpolated ('-I') aids, and the header says so.
        if _interp_anchor is not None:
            _cyc_s = f"{_mx:%Hz}" if _mn == _mx else f"{_mn:%Hz}\u2013{_mx:%Hz}"
            _hdr = (f"Interpolated model data (early arriving)  \u2014  "
                    f"hour 0 = NHC advisory {_interp_anchor:%Hz %b %d %Y}")
            _sub = (f"{_cyc_s} runs time-shifted onto the advisory hour; hour-0 pinned to the "
                    f"official intensity, offset relaxed over {int(OFFSET_DECAY_H)} h "
                    f"(NHC interpolation procedure)")
    elif official_forecast:
        _wdt = synoptic_floor(official_forecast.get('init'))
        if _wdt is not None:
            _hdr = f"Models initialized {_wdt.strftime('%Hz %b %d %Y')}"
    if _hdr is not None:
        ax.text(0.02, 0.98, _hdr, color='white', transform=ax.transAxes,
                fontsize=12, va='top', path_effects=pe_stroke)
    if _sub is not None:
        ax.text(0.02, 0.945, _sub, color='#D9D9D9', transform=ax.transAxes,
                fontsize=8.8, va='top', path_effects=pe_stroke)
        
    # FrostByte watermark, bottom-left inside the chart panel.
    if draw_map_watermark:
        draw_map_watermark(ax)
    timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    image_path = os.path.join(output_dir, f'{storm_id}_{title_suffix.lower().replace(" ", "_")}_intensity_{timestamp_str}.png')
    # Same 12x9 shape, exported at the suite's MAP_EXPORT_DPI: text/lines render crisper
    # without changing any layout math, since bbox_inches='tight' scales with dpi.
    plt.savefig(image_path, bbox_inches='tight', pad_inches=0, dpi=MAP_EXPORT_DPI, facecolor=fig.get_facecolor())
    if _FB_CAPTURE["on"]:
        _fb_capture_fig(fig, f"{_capture_label(title_suffix, storm_name)} Intensity", ax=ax,
                        data_bodies=_fb_build_line_points(ax))
    else:
        plt.close()
    print(f"[DEBUG] {title_suffix} intensity plot successfully generated. Saved to: {image_path}")
    print(f"✅ Generated {image_path}")   # house line the GUI scrapes: one slide per product

async def spaghetti_EPAC(storm_id: str):
    try: os.makedirs(OUTPUT_DIR, exist_ok=True)
    except Exception as e: print(f"Error creating output directory: {e}"); return
        
    async with aiohttp.ClientSession() as session:
        try:
            print(f"\n[DEBUG] === STARTING SPAGHETTI PLOT ROUTINE FOR {storm_id} ===")
            storm_id = storm_id.upper()
            if not re.fullmatch(r'(?:EP|CP)\d{6}', storm_id):
                print("[DEBUG] Invalid storm ID. Use ATCF format like 'EP052026' or "
                      "'CP012026' (East/Central Pacific; 9x numbers = invests). "
                      "Atlantic storms belong to tropical_atl.py."); return
                
            obs_lats, obs_lons, lat, lon, vmax, mslp, storm_name, df, official_forecast, radii_34, radii_64, kmz_file, obs_vmax = await fetch_nhc_atcf(storm_id, session)

            motion_dir_deg, storm_speed_kt, storm_dir_str, storm_speed_mph = _derive_motion(obs_lats, obs_lons, official_forecast)

            # The a-/b-decks and the 6-hourly Forecast/Advisory can lag the latest
            # PUBLIC advisory (issued at intermediate times too), leaving a just-
            # named storm reading "Tropical Depression <Name>, 30 kt". When a public
            # advisory (TCP) that is at least as new carries a full current-conditions
            # summary, stamp its class/intensity/position/motion here so every
            # downstream title + the cone's current-conditions panel agree. The
            # forecast TRACK still comes from the TCM. Gated on BOTH class and wind so
            # the panel can never be left half-updated.
            try:
                _pub0 = parse_nhc_tcp(await asyncio.to_thread(fetch_nhc_tcp, storm_id))
            except Exception as _e:
                _pub0 = None
                print(f"[DEBUG] current-conditions TCP fetch failed ({_e}); using deck values.")
            if _pub0 and _pub0.get('cls') and _pub0.get('vmax_kt') is not None:
                _deck_t = (official_forecast or {}).get('init')
                _use = True
                if _deck_t is not None and _pub0.get('time') is not None:
                    try:
                        _use = _pub0['time'] >= _deck_t - timedelta(hours=1)
                    except TypeError:
                        _use = True   # tz-naive/aware mismatch -> trust the newer advisory
                if _use:
                    vmax = float(_pub0['vmax_kt'])
                    if _pub0.get('lat') is not None and _pub0.get('lon') is not None:
                        lat, lon = _pub0['lat'], _pub0['lon']
                        # Record THIS fix's valid time (the advisory time). At an intermediate
                        # advisory it runs ~6 h past the synoptic OFCL init, so the cone's
                        # forecast line can trim OFCL taus now sitting BEHIND the storm instead
                        # of hooking the line backward to a point it has already passed.
                        if official_forecast is not None and _pub0.get('time') is not None:
                            official_forecast['fix_valid'] = _pub0['time']
                    if _pub0.get('mslp') is not None:
                        mslp = _pub0['mslp']
                    if official_forecast is not None:
                        official_forecast['cls'] = _pub0['cls']
                    if _pub0.get('move_deg') is not None and _pub0.get('move_kt') is not None:
                        motion_dir_deg, storm_speed_kt = _pub0['move_deg'], _pub0['move_kt']
                        storm_dir_str = _pub0.get('move_dir') or storm_dir_str
                        storm_speed_mph = int(round(_pub0['move_kt'] * 1.15078))
                    print(f"[DEBUG] stamped current conditions from public advisory "
                          f"#{_pub0.get('adv_nr')}: {_pub0['cls']} {int(_pub0['vmax_kt'])} kt "
                          f"@ {_pub0.get('lat')},{_pub0.get('lon')}")

            storm_type = ("Major Hurricane" if (vmax != 'N/A' and float(vmax) >= 96)
                          else "Hurricane" if (vmax != 'N/A' and float(vmax) >= 64)
                          else "Tropical Storm" if (vmax != 'N/A' and float(vmax) >= 34)
                          else "Tropical Depression")
            
            deterministic_tracks, gefs_tracks, geps_tracks, eps_tracks, neps_tracks, fgn_tracks, gencast_tracks, fbyt_ens_tracks, intensity_tracks = {}, {}, {}, {}, {}, {}, {}, {}, {}
            
            if not df.empty and 'date' in df.columns:
                print("[DEBUG] Filtering ATCF data for models...")
                df['date'] = pd.to_numeric(df['date'].astype(str).str.strip(), errors='coerce')
                
                # --- Deterministic model registry --------------------------------------------
                # JTWC A-decks tag each aid with a 4-char ATCF tech ID. Every global model has a
                # RAW run (AVNO, ECMF, EGRR, NVGM, ...) AND a cyclone-relative INTERPOLATED aid
                # aligned to the current synoptic time (the 'I'/'2' variants: AVNI, EMXI, EGRI,
                # NVGI, ...). At warning time the raw current-cycle runs frequently haven't landed
                # yet, so the interpolated aid is usually what's actually present -- accept BOTH and
                # take whichever exists (interpolated listed first), keyed to a clean display name.
                # This is why UKMET/NAVGEM were missing before: the list asked for 'UKX' (UKMET is
                # EGRR/EGRI in JTWC A-decks) and only the raw 'NVGM', so neither matched at warning
                # time. Add or reorder IDs here to add more models.
                DETERMINISTIC_MODEL_IDS = {
                    'GFS':         ['AVNI', 'AVNO', 'GFSI', 'GFSO'],
                    'ECMWF':       ['EMXI', 'ECMF', 'EMX2', 'ECMO', 'ECMI'],
                    'UKMET':       ['EGRI', 'EGRR', 'EGR2', 'UKXI', 'UKX', 'UKMI', 'UKM'],
                    # NAVGEM: FNMOC took the deterministic run (NVGM/NVGI) off public feeds, so those
                    # rarely appear now. NGX is the Navy global track that DOES still show in the public
                    # a-deck -- accept it as the NAVGEM stand-in (verify against 'NAVGEM ens mean' below:
                    # if they sit together, NGX is the Navy deterministic).
                    'NAVGEM':      ['NVGI', 'NVGM', 'NGX', 'NGPI', 'NGPS'],
                    'CMC':         ['CMCI', 'CMC'],
                    'JMA-GSM':     ['JGSI', 'JGSM'],
                    'HWRF':        ['HWFI', 'HWRF'],
                    'HMON':        ['HMNI', 'HMON'],
                    'HAFS-A':      ['HFAI', 'HFSA'],
                    'HAFS-B':      ['HFBI', 'HFSB'],
                    'COAMPS-TC':   ['CTCI', 'CTCX'],
                    # FBYT: the FrostByte house aid (fbyt.py) -- beta-advection track on
                    # GFS steering + LGEM-style intensity. Spliced in fetch_nhc_atcf.
                    'FBYT':        ['FBYT'],
                    # FBYT-e: same house model on the ECMWF HRES environment (fbyt_e.py).
                    'FBYT-e':      ['FBYE'],
                    'FBYT ens mean': ['FEMN'],   # GEFS-driven FBYT ensemble mean
                    # FBY2: dry-air-aware FBYT (upshear-quadrant RH). Parallel candidate
                    # run beside FBYT so the b-deck grades the moisture upgrade head-to-head.
                    'FBYT-dry':    ['FBY2'],
                    'GFS ens mean':   ['AEMN'],
                    'ECMWF ens mean': ['EEMN'],
                    'CMC ens mean':   ['CEMN'],
                    'NAVGEM ens mean':['NEMN'],   # Navy (NAVGEM-based) global ensemble mean
                    'AIFS':        ['AIFS'],
                    'GraphCast':   ['GCAI', 'GCFS'],
                    'Pangu':       ['PANG'],
                    'FourCastNet': ['FOUR'],
                    # Google DeepMind FNV3/FGN cyclone ensemble: GDMI = 6-h interpolated mean,
                    # GDM2 = 12-h interp, GDMN = raw mean. Extracted from the public a-decks
                    # (experimental aid since 2025). Its 50 members are F000-F049, handled as
                    # a member cloud below. Track AND intensity are both usable -- this is the
                    # 'GDMI' line on Tomer Burg's intensity plots.
                    'DeepMind':    ['GDMI', 'GDM2', 'GDMN'],
                    # GenCast (DeepMind's older diffusion ensemble). Only its ENSEMBLE
                    # MEAN is carried, as a track-map line + its own ensemble chart; its
                    # members (G000-G049) form a member cloud handled below. Kept OFF the
                    # intensity panel (GenCast's weak suit) -- track guidance only.
                    'GenCast':     ['GNCM'],
                    # Statistical-dynamical / consensus INTENSITY aids. These are the workhorse
                    # intensity guidance (global models can't resolve a TC core); they only carry
                    # vmax, no meaningful track. Harmless if absent from the JTWC deck.
                    # MIT CHIPS (Emanuel): axisymmetric TC-intensity model. CHIP = run along the
                    # official track; CHP2-CHP7 = alternate-track variants, handled as a
                    # small member cloud below. INTENSITY ONLY (its track is prescribed).
                    'CHIPS':       ['CHIP'],
                    # SHIPS/DSHP/LGEM: public in NHC's aid_public deck (AL/EP/CP -> auto-
                    # populate); gated on JTWC's WPac deck (stay MISSING, like COAMPS-TC).
                    'Decay-SHIPS': ['DSHP'],
                    'SHIPS':       ['SHIP'],
                    'LGEM':        ['LGEM'],
                    'Int consensus': ['ICON', 'IVCN', 'HCCA', 'ICNW', 'IVCR'],
                }
                # These aids are INTENSITY guidance only -- they either carry no track or just
                # echo the interpolated position, so they belong on the intensity chart but NOT
                # the track map (where they'd draw junk/duplicate paths). Display-name keyed.
                INTENSITY_ONLY_NAMES = {'Decay-SHIPS', 'SHIPS', 'LGEM', 'Int consensus', 'CHIPS'}
                _present = set(df['model'].astype(str).str.strip().unique())
                # Take EVERY candidate ID that exists into the working frame; the best one per
                # display name is chosen AFTER the freshness filter below. Choosing here (old
                # behavior) could lock onto an aid whose only run later gets dropped as stale
                # while a sibling ID (raw vs interpolated) had a current run with usable winds.
                _cand_ids = [c for _ids in DETERMINISTIC_MODEL_IDS.values() for c in _ids if c in _present]

                # Diagnostic for hunting missing models (looking at you, GDMI): list every aid
                # present at the NEWEST cycle that the registry doesn't claim and that isn't an
                # ensemble member or housekeeping row. If DeepMind is in this deck under some
                # other tech ID, it will show up here.
                try:
                    _newest_cyc = df['date'].max()
                    _at_newest = set(df.loc[df['date'] == _newest_cyc, 'model'].astype(str).str.strip().unique())
                    _claimed = {c for _ids in DETERMINISTIC_MODEL_IDS.values() for c in _ids}
                    def _member_like(m):
                        return (m.startswith(('GE', 'AP', 'CP', 'CC', 'EP', 'EE', 'NP', 'NC'))
                                or re.fullmatch(r'F0[0-4]\d', m) is not None
                                or re.fullmatch(r'CHP\d', m) is not None)
                    _housekeeping = {'CARQ', 'OFCL', 'OFCI', 'JTWC', 'WRNG', 'BEST', 'XTRP'}
                    _unmatched = sorted(m for m in _at_newest
                                        if m not in _claimed and not _member_like(m) and m not in _housekeeping)
                    if _unmatched:
                        print(f"[DEBUG] Aids at newest cycle NOT in the registry (candidates to add): {_unmatched}")
                except Exception:
                    pass

                gefs_members = [m for m in df['model'].unique() if str(m).startswith(('GE', 'AP'))]
                geps_members = [m for m in df['model'].unique() if str(m).startswith(('CP', 'CC'))]
                eps_members  = [m for m in df['model'].unique() if str(m).startswith(('EP', 'EE'))]
                # Navy (NAVGEM-based) global ensemble: members NP01.., control NC00. The mean
                # (NEMN) and deterministic Navy track (NGX) are handled as named deterministic
                # aids above, so exclude them here -- this group is the raw member spaghetti.
                neps_members = [m for m in df['model'].unique()
                                if str(m).startswith(('NP', 'NC')) and str(m) not in ('NEMN', 'NGX')]
                # Google DeepMind FNV3/FGN ensemble members: F000-F049 exactly (regex-fenced so
                # nothing else starting with 'F' is swept in). These DO carry real intensity.
                fgn_members = [m for m in df['model'].unique()
                               if re.fullmatch(r'F0[0-4]\d', str(m).strip())]
                # GenCast ensemble members G000-G049 -> their own track chart (kept off the
                # intensity panel per design; GenCast's weak suit is intensity).
                gencast_members = [m for m in df['model'].unique()
                                   if re.fullmatch(r'G0[0-4]\d', str(m).strip())]
                fbyt_ens_members = [m for m in df['model'].unique()
                                    if re.fullmatch(r'FE[0-3]\d', str(m).strip())]
                # MIT CHIPS alternate-track variants (CHP2..CHP7): a small intensity-only
                # member cloud around the official-track CHIP run.
                chips_members = [m for m in df['model'].unique()
                                 if re.fullmatch(r'CHP\d', str(m).strip())]

                target_models = (_cand_ids + gefs_members + geps_members + eps_members
                                 + neps_members + fgn_members + gencast_members
                                 + fbyt_ens_members + chips_members)
                df = df[df['model'].isin(target_models)].copy()

                if not df.empty:
                    # Anchor to the newest synoptic cycle in the file, then keep each model's
                    # own latest run only if it's within MAX_MODEL_AGE_H of that cycle. Taking a
                    # per-model max alone silently backfills any model missing from the current
                    # cycle with its last (possibly day-old) run and plots it as if current; the
                    # 12z-cadence models (ECMWF/UKMET/GEPS) already lag a GFS 18z init by 6 h. The
                    # age gate keeps those normal laggards but drops genuinely stale/recycled runs.
                    # Bump MAX_MODEL_AGE_H to 18 to tolerate one missed cycle; drop to 6 for strict
                    # same-cycle-only guidance.
                    MAX_MODEL_AGE_H = 12
                    def _atcf_dt(d):
                        try:
                            return datetime.strptime(str(int(d)), '%Y%m%d%H').replace(tzinfo=timezone.utc)
                        except Exception:
                            return None

                    latest_cycle = df['date'].max()
                    latest_dt = _atcf_dt(latest_cycle)

                    # Anchor the freshness gate to the NEWER of (deck's newest cycle, JTWC
                    # warning cycle). Anchoring to the deck alone is self-referential: if the
                    # public mirror stops updating, everything is "fresh" relative to itself
                    # and day-old runs quietly plot as current guidance.
                    _anchor_dt = latest_dt
                    try:
                        _wdt = official_forecast.get('init') if official_forecast else None
                        if _wdt is not None:
                            _wdt = synoptic_floor(_wdt)
                            if _anchor_dt is None or _wdt > _anchor_dt:
                                _anchor_dt = _wdt
                                print(f"[DEBUG] Freshness anchor bumped to NHC advisory cycle "
                                      f"{_wdt:%Y%m%d%H} (deck newest is older: "
                                      f"{int(latest_cycle) if latest_dt else 'n/a'}).")
                    except Exception:
                        pass
                    if latest_dt is not None:
                        _deck_age = (datetime.now(timezone.utc) - latest_dt).total_seconds() / 3600.0
                        if _deck_age > 24:
                            print(f"[WARN] A-deck newest cycle {int(latest_cycle)} is "
                                  f"{_deck_age:.0f}h behind wall clock -- the guidance FEED "
                                  f"itself looks stale, not this script's cycle picking.")

                    per_model_latest = df.groupby('model')['date'].transform('max')
                    df = df[df['date'] == per_model_latest]   # each model at its own freshest run

                    if _anchor_dt is not None:
                        ages_h = df['date'].map(
                            lambda d: (_anchor_dt - _atcf_dt(d)).total_seconds() / 3600.0
                            if _atcf_dt(d) is not None else np.inf)
                        _AGE_GRACE_H = {'CTCX': 6, 'CTCI': 6, 'COTC': 6, 'COTI': 6, 'FEMN': 6}
                        _age_limit = MAX_MODEL_AGE_H + df['model'].map(
                            lambda m: _AGE_GRACE_H.get(str(m).strip(), 0.0))
                        stale = sorted(df.loc[ages_h > _age_limit, 'model'].unique().tolist())
                        if stale:
                            print(f"[DEBUG] Dropping stale runs (>{MAX_MODEL_AGE_H}h behind "
                                  f"anchor {_anchor_dt:%Y%m%d%H}): {stale}")
                        df = df[ages_h <= _age_limit]

                        # Per-aid cycle-lag report on what actually gets PLOTTED. This is THE
                        # diagnostic for "model X keeps drawing old data": if an aid sits in a
                        # lag bucket run after run, the public deck simply hasn't carried a
                        # newer run of it (upstream lag) -- the script isn't mis-picking cycles.
                        try:
                            def _fam_squash(models):
                                _f = {}
                                for _m in models:
                                    _s = str(_m)
                                    if re.fullmatch(r'F0[0-4]\d', _s):
                                        _k = 'F0'
                                    elif re.fullmatch(r'(AP|CP|NP|EP)\d\d', _s):
                                        _k = _s[:2]
                                    else:
                                        _k = _s
                                    _f.setdefault(_k, []).append(_s)
                                _out = []
                                for _k in sorted(_f):
                                    _v = _f[_k]
                                    _out.append(f"{_k}xx\u00d7{len(_v)}"
                                                if _k in ('AP', 'CP', 'NP', 'EP', 'F0') and len(_v) > 2
                                                else ", ".join(sorted(_v)))
                                return ", ".join(_out)
                            _age_now = df.groupby('model')['date'].max().map(
                                lambda d: (_anchor_dt - _atcf_dt(d)).total_seconds() / 3600.0
                                if _atcf_dt(d) is not None else np.nan)
                            _buk = {}
                            for _m, _a in _age_now.items():
                                if np.isfinite(_a):
                                    _buk.setdefault(int(round(_a)), []).append(_m)
                            if _buk:
                                _rep = ";  ".join(f"-{_k}h: {_fam_squash(_v)}"
                                                  for _k, _v in sorted(_buk.items()))
                                print(f"[DEBUG] Plotted-aid cycle lag vs anchor "
                                      f"{_anchor_dt:%Y%m%d%H}: {_rep}")
                        except Exception:
                            pass

                    df = df.sort_values(['model', 'fhr']).drop_duplicates(subset=['model', 'fhr'], keep='last')
                    # Guidance horizon: keep everything out to 240 h (10 days). NOTE there was
                    # never a 168-h code cap -- tracks always drew to whatever the deck held --
                    # so this line mostly guards against GEFS members' 384-h tails blowing up
                    # the map extent. If members still stop short of 240 h, the deck itself is
                    # the limit; the horizon report below shows exactly what arrived.
                    MAX_PLOT_TAU_H = 240
                    df = df[pd.to_numeric(df['fhr'], errors='coerce') <= MAX_PLOT_TAU_H]
                    try:
                        _hmax = df.groupby('model')['fhr'].max()
                        def _fam_h(_mm):
                            _v = [_hmax.get(m) for m in _mm if _hmax.get(m) is not None]
                            return int(max(_v)) if _v else 0
                        print(f"[DEBUG] Deck horizon (h): GEFS {_fam_h(gefs_members)}, "
                              f"GEPS {_fam_h(geps_members)}, EPS {_fam_h(eps_members)}, "
                              f"NAVGEM-ens {_fam_h(neps_members)}, FGN {_fam_h(fgn_members)}, "
                              f"GenCast {_fam_h(gencast_members)}, FBYT-ens {_fam_h(fbyt_ens_members)}")
                    except Exception:
                        pass
                    print(f"[DEBUG] Model cycles kept: "
                          f"{sorted(df['date'].dropna().astype(int).unique().tolist())}")

                    # --- Pick ONE aid per display name from whatever survived the freshness
                    # filter. Rank: newest init first, then the aid with the most nonzero vmax
                    # points (so an interpolated aid carrying real winds beats a raw sibling
                    # whose intensity column is all zeros), then registry order (interp first).
                    _kept = set(df['model'].astype(str).str.strip().unique())
                    name_for_id = {}
                    for _name, _ids in DETERMINISTIC_MODEL_IDS.items():
                        _c = [c for c in _ids if c in _kept]
                        if not _c:
                            continue
                        def _aid_rank(cid, _ids=_ids):
                            sub = df[df['model'] == cid]
                            nz = int((pd.to_numeric(sub['vmax'], errors='coerce').fillna(0) > 0).sum())
                            try: newest = int(sub['date'].max())
                            except Exception: newest = 0
                            return (newest, nz, -_ids.index(cid))
                        name_for_id[max(_c, key=_aid_rank)] = _name
                    det_ids = set(name_for_id.keys())
                    # Drop the losing sibling aids so they don't shadow the chosen one downstream.
                    _losers = [c for c in _cand_ids if c in _kept and c not in det_ids]
                    if _losers:
                        df = df[~df['model'].isin(_losers)]
                        print(f"[DEBUG] Sibling aids set aside (better variant kept): {sorted(_losers)}")

                    for model in df['model'].unique():
                        model_df = df[df['model'] == model]
                        # After the cycle filter each model carries a single init; stash it so
                        # the intensity legend can stamp each model's actual run time.
                        try:
                            _minit = int(model_df['date'].max())
                        except Exception:
                            _minit = None
                        track = {'lat': model_df['lat'].values, 'lon': model_df['lon'].values, 'fhr': model_df['fhr'].values, 'vmax': model_df['vmax'].values, 'mslp': model_df['mslp'].values, 'init': _minit}

                        _disp = name_for_id.get(model, model)
                        intensity_tracks[_disp] = track

                        # Track map gets deterministic aids that actually have a track; the
                        # intensity-only aids (SHIPS/LGEM/consensus) stay on the intensity chart.
                        if model in det_ids and _disp not in INTENSITY_ONLY_NAMES:
                            deterministic_tracks[_disp] = track
                        elif model in gefs_members: gefs_tracks[model] = track
                        elif model in geps_members: geps_tracks[model] = track
                        elif model in eps_members: eps_tracks[model] = track
                        elif model in neps_members: neps_tracks[model] = track
                        elif model in fgn_members: fgn_tracks[model] = track
                        elif model in gencast_members: gencast_tracks[model] = track
                        elif model in fbyt_ens_members: fbyt_ens_tracks[model] = track

                    _det_list = ', '.join(f"{n}({i})" for i, n in sorted(name_for_id.items(), key=lambda kv: kv[1])) or '(none)'
                    print(f"[DEBUG] Model Parsing Complete -> Deterministic: {len(deterministic_tracks)} [{_det_list}], "
                          f"GEFS: {len(gefs_tracks)}, GEPS: {len(geps_tracks)}, EPS: {len(eps_tracks)}, "
                          f"NAVGEM-ens: {len(neps_tracks)}, FGN members: {len(fgn_members)}, "
                          f"GenCast members: {len(gencast_members)}, FBYT-ens members: {len(fbyt_ens_members)}")

                    # Raw hour-0 intensity audit, straight from the deck BEFORE any plotting
                    # logic touches it. This settles "is the code injecting weak/old starts?":
                    # these are each tracker's OWN t=0 winds at its newest run. Coarse global
                    # ensembles (GEPS/NEPS) genuinely analyze intense TCs 60-100 kt too weak;
                    # GEFS relocates a strong vortex, so its members start near the observed
                    # intensity and then spin down over the first 6-24 h. Both are the feed's
                    # values, not this script's.
                    try:
                        _t0 = df[(pd.to_numeric(df['fhr'], errors='coerce') == 0)
                                 & (pd.to_numeric(df['vmax'], errors='coerce') > 0)]
                        def _fam_t0(_mm, _label):
                            _s = pd.to_numeric(_t0[_t0['model'].isin(list(_mm))]['vmax'],
                                               errors='coerce').dropna()
                            if not len(_s):
                                return None
                            return (f"{_label} med {int(_s.median())}kt "
                                    f"(n={len(_s)}, {int(_s.min())}\u2013{int(_s.max())})")
                        _parts = [p for p in (_fam_t0(gefs_members, 'GEFS'),
                                              _fam_t0(geps_members, 'GEPS'),
                                              _fam_t0(neps_members, 'NAVGEM-ens'),
                                              _fam_t0(fgn_members, 'FGN'),
                                              _fam_t0(gencast_members, 'GenCast')) if p]
                        try:
                            _ov = f"{int(round(float(vmax)))}kt"
                        except Exception:
                            _ov = 'N/A'
                        if _parts:
                            print("[DEBUG] Raw deck t=0 winds by family: "
                                  + ";  ".join(_parts) + f"  | NHC current {_ov}")
                    except Exception:
                        pass
                else:
                    print("[DEBUG] Targeted models were not found in the filtered data.")
            else:
                print("[DEBUG] The A-Deck DataFrame was empty or lacked the 'date' column. Cannot extract models.")

            # JTWC doesn't forecast central pressure. Fill the trace from a vortex-resolving
            # hurricane model if the A-deck has one, else the Atkinson-Holliday wind-pressure
            # relationship on the forecast vmax -- never a global model (they under-deepen).
            # Runs once here so every downstream product sees the same pressures.
            official_forecast, mslp = derive_forecast_mslp(official_forecast, intensity_tracks, mslp)

            if deterministic_tracks: 
                print("[DEBUG] Dispatching Deterministic Plot creation...")
                await create_plot(deterministic_tracks, f"{storm_type} {storm_name} Model Track Guidance", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=False, output_dir=OUTPUT_DIR, kmz_file=kmz_file, obs_vmax=obs_vmax)
            
            if gefs_tracks: 
                print("[DEBUG] Dispatching GEFS Plot creation...")
                await create_plot(gefs_tracks, f"{storm_type} {storm_name} GEFS Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='GEFS', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('GFS ens mean'), obs_vmax=obs_vmax)
            
            if geps_tracks: 
                print("[DEBUG] Dispatching GEPS Plot creation...")
                await create_plot(geps_tracks, f"{storm_type} {storm_name} GEPS Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='GEPS', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('CMC ens mean'), obs_vmax=obs_vmax)
            
            if eps_tracks: 
                print("[DEBUG] Dispatching EPS Plot creation...")
                await create_plot(eps_tracks, f"{storm_type} {storm_name} EPS Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='EPS', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('ECMWF ens mean'), obs_vmax=obs_vmax)

            if neps_tracks:
                print("[DEBUG] Dispatching NAVGEM Ensemble Plot creation...")
                await create_plot(neps_tracks, f"{storm_type} {storm_name} NAVGEM Ensemble Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='NAVGEM', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('NAVGEM ens mean'), obs_vmax=obs_vmax)

            if fgn_tracks:
                print("[DEBUG] Dispatching DeepMind FGN Ensemble Plot creation...")
                await create_plot(fgn_tracks, f"{storm_type} {storm_name} DeepMind FGN Ensemble Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='DeepMind FGN', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('DeepMind'), obs_vmax=obs_vmax)

            if gencast_tracks:
                print("[DEBUG] Dispatching GenCast Ensemble Plot creation...")
                await create_plot(gencast_tracks, f"{storm_type} {storm_name} GenCast Ensemble Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='GenCast', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('GenCast'), obs_vmax=obs_vmax)

            if fbyt_ens_tracks:
                print("[DEBUG] Dispatching FBYT Ensemble Plot creation...")
                await create_plot(fbyt_ens_tracks, f"{storm_type} {storm_name} FBYT Ensemble Tracks", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=True, ensemble_name='FBYT', output_dir=OUTPUT_DIR, kmz_file=kmz_file, ensemble_mean=intensity_tracks.get('FBYT ens mean'), obs_vmax=obs_vmax)
            
            # Build a multi-model consensus forecast track from the guidance we already
            # fetched. It's used as the cone centerline when NHC's official forecast can't
            # be retrieved (rare for NHC storms; mostly fresh invests with no advisories yet).
            consensus_forecast = None
            try:
                _all_members = {}
                for _d in (deterministic_tracks, gefs_tracks, geps_tracks, eps_tracks, neps_tracks, fgn_tracks, gencast_tracks, fbyt_ens_tracks):
                    _all_members.update(_d)
                _cone_init = official_forecast['init'] if (official_forecast and 'init' in official_forecast) else None
                consensus_forecast = build_consensus_forecast(_all_members, lat, lon, float(vmax) if vmax != 'N/A' else 35.0, mslp, init_dt=_cone_init)
                if consensus_forecast is not None and not _forecast_has_track(official_forecast):
                    _npts = int(np.count_nonzero(np.asarray(consensus_forecast['fhr']) > 0))
                    print(f"[DEBUG] NHC official forecast unavailable -> built {_npts}-pt multi-model consensus cone centerline from {len(_all_members)} members.")
                    # Re-source the cone's INTENSITY from the intensity guidance. The centerline
                    # POSITION stays the track-member mean, but its vmax would otherwise be the mean
                    # of coarse TRACK models that under-deepen -> the cone read far too weak. Overwrite
                    # vmax with the (mean) main-model intensity consensus where available, keep the
                    # observed t=0 analysis, and re-derive MSLP from the new winds so the centerline
                    # colors, wind-radii wedges, callouts and peak-intensity text stay self-consistent.
                    try:
                        _cf_fhr = np.asarray(consensus_forecast['fhr'], dtype=float)
                        _icv = intensity_consensus_vmax(intensity_tracks, _cf_fhr)
                        if _icv is not None:
                            _v = np.asarray(consensus_forecast['vmax'], dtype=float).copy()
                            _use = np.isfinite(_icv) & (_cf_fhr > 0)   # keep observed analysis at t=0
                            _v[_use] = _icv[_use]
                            consensus_forecast['vmax'] = _v
                            _p = pmin_from_vmax_ah(_v)                  # winds -> basin wind-pressure
                            if _cf_fhr.size and _cf_fhr[0] == 0:
                                _p0 = np.asarray(consensus_forecast['mslp'], dtype=float)[0]
                                if np.isfinite(_p0):
                                    _p[0] = _p0                        # preserve observed t=0 MSLP
                            consensus_forecast['mslp'] = _p
                            _fwd = _v[_cf_fhr > 0]
                            _pk = int(np.nanmax(_fwd)) if _fwd.size and np.any(np.isfinite(_fwd)) else 0
                            print(f"[DEBUG] Consensus cone intensity re-sourced from the intensity "
                                  f"guidance (mean of main intensity-chart aids): peak {_pk} kt.")
                    except Exception as _e:
                        print(f"[DEBUG] Cone intensity re-source failed ({_e}); keeping track-mean vmax.")
                    # Multi-model wind-radii consensus: average the REAL quadrant radii the
                    # vortex-resolving hurricane models (HAFS-A/-B, HWRF, HMON, COAMPS-TC) publish
                    # in the a-deck onto the cone, so the 34/50/64-kt wedges are a genuine model
                    # consensus. Taus/thresholds no donor covers fall through to the
                    # climatological estimator at draw time (estimate_wind_radii_climo).
                    try:
                        _cr = build_consensus_radii(df, np.asarray(consensus_forecast['fhr'], dtype=float))
                        if _cr:
                            consensus_forecast['radii'] = _cr
                            print(f"[DEBUG] Multi-model wind-radii consensus attached: "
                                  f"34kt@{len(_cr.get(34, {}))} taus, 50kt@{len(_cr.get(50, {}))}, "
                                  f"64kt@{len(_cr.get(64, {}))} (donor: HAFS/HWRF/HMON/COAMPS-TC).")
                        else:
                            print("[DEBUG] No donor-model wind radii in deck -> consensus wedges "
                                  "use the climatological estimator.")
                    except Exception as _e:
                        print(f"[DEBUG] Consensus wind-radii build failed ({_e}); using climatology.")
            except Exception as _e:
                print(f"[DEBUG] Consensus cone build failed: {_e}")
                consensus_forecast = None

            if official_forecast or kmz_file or consensus_forecast is not None: 
                print("[DEBUG] Dispatching Official Cone Plot creation...")
                _cone_title = ("NHC Cone Forecast" if _forecast_has_track(official_forecast)
                               else "Multi-Model Consensus Cone")
                try:
                    await create_plot({}, _cone_title, session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, radii_34, radii_64, storm_dir_str, storm_speed_mph, show_cone_and_forecast=True, output_dir=OUTPUT_DIR, kmz_file=kmz_file, consensus_forecast=consensus_forecast, obs_vmax=obs_vmax)
                except Exception as _e:
                    print(f"[DEBUG] Cone plot failed (continuing to remaining products): {_e}")

                print("[DEBUG] Dispatching Ocean Analysis (SST & Currents) Plot creation...")
                try:
                    await create_plot({}, f"{storm_type} {storm_name} SST and Ocean Currents", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, official_forecast, dict(radii_34), dict(radii_64), storm_dir_str, storm_speed_mph, show_cone_and_forecast=False, output_dir=OUTPUT_DIR, obs_vmax=obs_vmax, product_kind='ocean')
                except Exception as _e:
                    print(f"[DEBUG] Ocean analysis plot failed (continuing): {_e}")
            
            if intensity_tracks: 
                print("[DEBUG] Dispatching Intensity Plot creation...")
                await create_intensity_plot(intensity_tracks, f"{storm_type} {storm_name} Model Intensity Guidance", storm_name, storm_id, vmax, mslp, official_forecast=official_forecast, output_dir=OUTPUT_DIR)
            
            if not any([deterministic_tracks, gefs_tracks, geps_tracks, eps_tracks, neps_tracks, fgn_tracks, gencast_tracks, fbyt_ens_tracks, official_forecast, intensity_tracks, kmz_file]): 
                if len(obs_lats) > 0:
                    print(f"[DEBUG] No models found, but historical track exists. Dispatching Observed Track plot...")
                    await create_plot({}, f"{storm_type} {storm_name} Observed Track", session, storm_name, storm_id, vmax, mslp, obs_lats, obs_lons, lat, lon, None, radii_34, radii_64, storm_dir_str, storm_speed_mph, is_ensemble=False, show_cone_and_forecast=False, output_dir=OUTPUT_DIR, obs_vmax=obs_vmax)
                else:
                    print(f"[ERROR] No data available to plot for {storm_name} ({storm_id}). The lists were empty after parsing.")

            # --- Bundled Peak Storm Surge inundation (its OWN coastal-framed map) ------
            # NHC-basin only (EP/CP), always attempted, non-fatal. Renders a slide ONLY
            # when NHC has published a <storm>_inundation_latest.zip product (surge
            # watches/warnings in effect); otherwise silently no-ops. Framed on the
            # inundation footprint, not the basin -- readable, unlike the old cone overlay.
            try:
                print("[DEBUG] Dispatching Peak Storm Surge Inundation...")
                from tc_surge import render_storm_surge
                await render_storm_surge(
                    basin='epac', storm_id=storm_id, storm_name=storm_name,
                    storm_type=storm_type, lat=lat, lon=lon, vmax=vmax,
                    official_forecast=official_forecast,
                    obs_lons=obs_lons, obs_lats=obs_lats, output_dir=OUTPUT_DIR,
                    draw_base_features=_draw_base_features, session=session)
            except Exception as _e:
                print(f"[DEBUG] Storm-surge product failed (continuing): {_e}")

            # --- Bundled LANDFALL WIND IMPACTS board -----------------------------------
            # Who gets what when: populated places in the storm's path as stoplight
            # time-severity rows, wind timing derived offline from the SAME official
            # forecast (track + quadrant radii) the cone drew -- no extra fetches.
            # Always attempted, non-fatal, and silently no product for a fish storm
            # (no landfall and no charted place reaching 34 kt).
            try:
                print("[DEBUG] Dispatching Landfall Wind Impacts board...")
                from tc_impacts import render_tc_impacts
                await render_tc_impacts(
                    basin='epac', storm_id=storm_id, storm_name=storm_name,
                    storm_type=storm_type, lat=lat, lon=lon, vmax=vmax,
                    official_forecast=official_forecast,
                    obs_lons=obs_lons, obs_lats=obs_lats, output_dir=OUTPUT_DIR,
                    session=session)
            except Exception as _e:
                print(f"[DEBUG] Landfall-impacts product failed (continuing): {_e}")

            # --- Bundled deep-layer shear CLOSE-UP (storm-centered) --------------------
            # Rendered LAST so it lands as the previewed slide, and unconditionally so a
            # bare invest with a position but no model guidance still gets one. Non-fatal.
            # Shares the basin shear map's per-cycle GFS grid cache (cache_tag='epac'),
            # so bundling costs at most one GFS fetch per basin per cycle.
            try:
                print("[DEBUG] Dispatching Deep-Layer Shear Close-up...")
                from tc_shear_closeup import render_storm_shear_closeup
                await render_storm_shear_closeup(
                    basin='epac', storm_id=storm_id, storm_name=storm_name,
                    storm_type=storm_type, lat=lat, lon=lon, vmax=vmax,
                    official_forecast=official_forecast, consensus_forecast=consensus_forecast,
                    obs_lons=obs_lons, obs_lats=obs_lats, output_dir=OUTPUT_DIR,
                    draw_base_features=_draw_base_features, session=session)
            except Exception as _e:
                print(f"[DEBUG] Shear close-up failed (continuing): {_e}")
        except Exception as e:
            print(f"[CRITICAL] An error occurred while processing spaghetti maps for {storm_id}: {e}")


def fetch_ecmwf_wave(lon0, lon1, lat0, lat1, timeout=90):
    """Fallback seas field for the marine chart: ECMWF open-data WAM significant wave
    height (`swh`, CC-BY-4.0), used when the GFS-Wave fetch fails outright (NOMADS down
    or a persistent throttle the retries can't clear). Returns (hsig_ft_dataarray,
    cycle_dt) sliced to the basin box with lon/lat ascending, or (None, None) on any
    failure. SYNC (ecmwf-opendata + cfgrib block) -> call via asyncio.to_thread.

    The ECMWF wave grid is already on a -180..180 axis (no 0-360 fold, unlike GFS), and
    `swh` is metres (converted to feet here, same as the GFS path). Tries the ECMWF
    portal then the AWS mirror. NOTE this is the WAM SEAS field only; it carries no 10-m
    wind (that lives in ECMWF's separate 'oper' stream), so on the fallback the wind-barb
    layer -- if enabled -- has no data and is simply omitted."""
    try:
        from ecmwf.opendata import Client
    except Exception as e:                                # noqa: BLE001
        print(f"[DEBUG] ECMWF-Wave fallback: ecmwf-opendata not installed ({e}); skipping.")
        return None, None
    tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
    tf.close()
    try:
        for _src in ('ecmwf', 'aws'):
            try:
                _cl = Client(source=_src)
                _cl.retrieve(stream='wave', type='fc', param='swh', step=0, target=tf.name)
                ds = xr.open_dataset(tf.name, engine='cfgrib', backend_kwargs=dict(indexpath=''))
                h = (ds['swh'] * 3.28084).squeeze()       # m -> ft
                h = h.sortby('longitude').sortby('latitude')
                h = h.sel(longitude=slice(lon0, lon1), latitude=slice(lat0, lat1))
                _cyc = None
                try:
                    _cyc = pd.to_datetime(ds['time'].values).to_pydatetime()
                    if _cyc.tzinfo is None:
                        _cyc = _cyc.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
                ds.close()
                print(f"[DEBUG] ECMWF-Wave fallback via {_src}: seas field valid {_cyc}.")
                return h, _cyc
            except Exception as _e:                        # noqa: BLE001
                print(f"[DEBUG] ECMWF-Wave fallback via {_src} failed "
                      f"({type(_e).__name__}: {_e}); trying next source.")
        return None, None
    finally:
        try:
            os.unlink(tf.name)
        except Exception:
            pass


async def marine_key_messages_EPAC(storm_id: Optional[str] = None):
    if storm_id is None: print("Please provide a storm ID."); return
    try: os.makedirs(OUTPUT_DIR, exist_ok=True)
    except Exception as e: print(f"Error creating output directory: {e}"); return
        
    storm_id = storm_id.upper()
    if storm_id[:2] not in ('EP', 'CP') or len(storm_id) != 8 or not storm_id[-4:].isdigit(): print("Invalid storm ID (East/Central Pacific 'EPxxYYYY' or 'CPxxYYYY' expected)."); return
        
    async with aiohttp.ClientSession() as session:
        try:
            print(f"\n[DEBUG] === STARTING MARINE ROUTINE FOR {storm_id} ===")
            obs_lats, obs_lons, lat, lon, vmax, mslp, storm_name, df, official_forecast, r34, r64, kmz_file, obs_vmax = await fetch_nhc_atcf(storm_id, session, aids=False)
            
            if len(obs_lats) == 0:
                print(f"[DEBUG] No active storm found with ID {storm_id}. Exiting marine routine."); return
            
            motion_dir_deg, storm_speed_kt, storm_dir_str, storm_speed_mph = _derive_motion(obs_lats, obs_lons, official_forecast)
            
            # No forecast -> draw NO forecast. This used to substitute a SYNTHETIC track
            # (lat+5, lon-2, vmax ramped 50->80 kt, mslp 990) whenever NHC hadn't issued
            # one, and then drew it in the same red dashed style as the real thing -- there
            # was nothing on the chart to tell the two apart, and the key messages quoted
            # the invented peak intensity as if it were an advisory. That is fabricated data
            # presented as official guidance on a product mariners plan around. If there is
            # no forecast, the chart shows the observed track and the current-fix hazards
            # and says so.
            _has_fcst = _forecast_has_track(official_forecast)
            if _has_fcst:
                fc_lons = np.asarray(official_forecast['lon'], dtype=float)
                fc_lats = np.asarray(official_forecast['lat'], dtype=float)
                fc_fhrs = np.asarray(official_forecast['fhr'], dtype=float)
            else:
                fc_lons = fc_lats = fc_fhrs = np.array([], dtype=float)
                print("[DEBUG] No official forecast track for this storm -> observed track + "
                      "current-fix hazards only (no synthetic forecast).")

            current_winds_kt = int(vmax) if vmax != 'N/A' else 35

            now = datetime.now(timezone.utc)

            # NOMADS asks scripts to identify themselves (a bare/absent UA is throttled
            # first); reused for the HEAD probes and the GRIB download.
            _WAVE_HDRS = {'User-Agent': 'FrostByte-Marine/1.0 (NOMADS wave fetch)'}

            async def get_latest_gfswave_url(session):
                print("[DEBUG] Locating latest GFS wave model run...")
                # Walk back through the last 12 SYNOPTIC cycles. (The old loop stepped back
                # from the current wall-clock hour in 6-h jumps and required dt.hour to land
                # on 00/06/12/18 -- which only happens when the script itself runs at a
                # synoptic hour, so 20 hours a day it found nothing.)
                _base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
                _base = _base.replace(hour=(_base.hour // 6) * 6)
                for _k in range(12):
                    dt = _base - timedelta(hours=6 * _k)
                    # NOMADS moved wave output under gfs.{date}/{hh}/wave/gridded/ as
                    # per-forecast-hour files; grab the f000 ANALYSIS global 0.25-deg file
                    # (~10 MB) -- the current seas field that goes with the live fix, not a
                    # 5-day forecast. The old whole-run atlocn URL now 404s everywhere.
                    url = (f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod/"
                           f"gfs.{dt.strftime('%Y%m%d')}/{dt.hour:02d}/wave/gridded/"
                           f"gfswave.t{dt.hour:02d}z.global.0p25.f000.grib2")
                    # Retry THIS cycle before walking older: NOMADS under load answers a
                    # transient 429 / 302-holding-page / timeout, and the old single-shot HEAD
                    # walked straight past a file that DID exist -> the whole seas layer dropped
                    # ("Wave data unavailable" flicker). A clean 404 means the cycle just isn't
                    # posted yet, so break out and try the older cycle immediately (no retry).
                    # allow_redirects=False so a rate-limit 302 reads as 302 (retry), not a
                    # followed-through 200 holding page.
                    for _try in range(3):
                        try:
                            async with session.head(url, headers=_WAVE_HDRS,
                                                    allow_redirects=False,
                                                    timeout=aiohttp.ClientTimeout(total=20)) as resp:
                                if resp.status == 200:
                                    print(f"[DEBUG] Found GFS Wave run: {url}")
                                    return url, dt
                                if resp.status == 404:
                                    break                       # not posted -> older cycle
                                print(f"[DEBUG] GFS wave HEAD {dt:%Y%m%d/%Hz}: HTTP "
                                      f"{resp.status} (try {_try + 1}/3)")
                        except Exception as e:
                            print(f"[DEBUG] GFS wave HEAD {dt:%Y%m%d/%Hz} failed "
                                  f"({type(e).__name__}, try {_try + 1}/3)")
                        if _try < 2:
                            await asyncio.sleep(1.5 * (_try + 1))
                return None, None

            # Keep the run's cycle: the seas field is the f000 ANALYSIS at that cycle --
            # the current seas nowcast -- but the cycle can still trail the storm's latest
            # fix by a few hours (GFS runs 4x/day, posts ~3.5 h after cycle time), so the
            # cycle time is carried onto the chart rather than implying "valid exactly now".
            url, wave_cycle = await get_latest_gfswave_url(session)
            _wave_src = 'GFS-Wave'
            hsig_epac = None
            if url:
                try:
                    print(f"[DEBUG] Fetching GFS Wave Data from URL...")
                    # Retry the download too (a throttle can hit the GET even after the HEAD
                    # succeeded); raise into the outer handler if it never lands.
                    content = None
                    for _try in range(3):
                        try:
                            async with session.get(url, headers=_WAVE_HDRS, allow_redirects=False,
                                                   timeout=aiohttp.ClientTimeout(total=90)) as resp:
                                if resp.status == 200:
                                    content = await resp.read()
                                    break
                                print(f"[DEBUG] GFS wave GET: HTTP {resp.status} (try {_try + 1}/3)")
                        except Exception as _ge:
                            print(f"[DEBUG] GFS wave GET failed ({type(_ge).__name__}, try {_try + 1}/3)")
                        if _try < 2:
                            await asyncio.sleep(2.0 * (_try + 1))
                    if not content or len(content) < 5000:
                        raise RuntimeError("wave GRIB download failed after retries")
                    import cfgrib
                    with tempfile.NamedTemporaryFile(delete=False, suffix='.grib2') as tmp: tmp.write(content); tmp_path = tmp.name
                    try:
                        print(f"[DEBUG] Decoding GRIB2 file...")
                        ds = xr.open_dataset(tmp_path, engine='cfgrib')
                        # combined sig. wave height: 'swh' in the global 0.25 grid,
                        # 'htsgw' in the old regional grids -- accept either.
                        _wv_name = next((v for v in ('swh', 'htsgw') if v in ds), None)
                        if _wv_name is None:
                            raise KeyError(f"no wave-height var in {list(ds.data_vars)}")
                        _h = ds[_wv_name]
                        try:
                            _h = _h.sel(step=pd.Timedelta(hours=0))
                        except Exception:
                            pass   # single-step f000 file: the only step IS the analysis
                        hsig_epac = (_h * 3.28084).squeeze()
                        # GRIB longitudes come 0-360; fold to -180..180 so the basin
                        # slice below works. NOTE this cannot express a window that
                        # crosses the antimeridian -- fine while the marine map's box
                        # stops at -170, but a true dateline view would need the two
                        # halves selected separately and concatenated.
                        hsig_epac = hsig_epac.assign_coords(longitude=((hsig_epac.longitude + 180) % 360) - 180)
                        hsig_epac = hsig_epac.sortby('longitude').sortby('latitude')
                        # Basin-wide: -180 so a CP storm's re-centred window (which can reach
                        # the dateline) still has a wave field under it.
                        hsig_epac = hsig_epac.sel(longitude=slice(-180, -75), latitude=slice(0, 45))
                        print(f"[DEBUG] Successfully extracted significant wave height data.")
                    finally:
                        if os.path.exists(tmp_path): os.remove(tmp_path)
                except Exception as e:
                    print(f"[DEBUG] Failed to process wave data: {e}")
                    hsig_epac = None

            # GFS-Wave down or throttled past its retries -> ECMWF-Wave open-data fallback
            # (WAM swh, CC-BY-4.0) so the seas layer still draws. Same EP basin box, feet;
            # the title accent + colorbar switch to "ECMWF-Wave" via _wave_src.
            if hsig_epac is None:
                print("[DEBUG] GFS-Wave unavailable; trying ECMWF-Wave open-data fallback...")
                try:
                    _ew, _ewc = await asyncio.to_thread(fetch_ecmwf_wave, -180.0, -75.0, 0.0, 45.0)
                except Exception as _ee:                  # noqa: BLE001
                    _ew, _ewc = None, None
                    print(f"[DEBUG] ECMWF-Wave fallback errored ({type(_ee).__name__}: {_ee}).")
                if _ew is not None:
                    hsig_epac, wave_cycle, _wave_src = _ew, _ewc, 'ECMWF-Wave'

            # --- Derived marine quantities for the key messages ---------------------------
            # All optional: every one of these degrades to "not available" rather than
            # inventing a number, because this product is read by mariners.
            # Drawn window: FRAME ON THE CURRENT FIX + FORECAST TRACK rather than always
            # drawing the whole ~60x35-deg AOR box (a weak, near-stationary system used to
            # render as a lone dot in an ocean of empty water) -- and rather than on the full
            # observed history, which put a long-lived storm right back at the full box.
            # Bound the forecast track plus a ~24-h observed tail (the older track still draws,
            # it just runs off the edge), pad for the wind-radii / seas hazards,
            # hold a floor so a stalled storm
            # keeps context, and stretch to the AOR box's aspect so the figure + right-hand
            # panel geometry is unchanged. The EP AOR spans to the dateline for CP systems
            # (CP902026 at 165.8W); the box is SLID -- never squashed -- inside that footprint
            # since the wave field is a plain lon/lat slice that cannot wrap.
            _BASE_EXT = [-140.0, -80.0, 5.0, 40.0]     # whole-AOR fallback + aspect source
            _LON_CLAMP, _LAT_CLAMP = (-180.0, -80.0), (2.0, 48.0)
            _MAR_EXT = frame_marine_window(obs_lons, obs_lats, fc_lons, fc_lats,
                                           _BASE_EXT, _LON_CLAMP, _LAT_CLAMP)
            _mph = int(round(current_winds_kt * 1.15078))
            _gust = int(round(current_winds_kt * 1.2 / 5.0)) * 5     # JTWC over-water gust factor
            _q34 = (r34 or {}).get(0) or []
            _r34_max = int(max([v for v in _q34 if v and v > 0], default=0))
            # 50-kt quadrant radii aren't in fetch_nhc_atcf's return tuple (only 34/64),
            # but they ARE parsed and stashed on official_forecast['radii'][50] -- the same
            # place the cone reads its current-fix 50-kt wedge. Pull the tau-0 set so the
            # marine chart draws the inner 50-kt ring too (was silently missing: a 55-kt
            # storm like ELIDA has a 50-kt field but no 64-kt, so only the 34-kt showed).
            # Physical gate (same as the cone): a T-kt ring can't exist below T kt -- at an
            # intermediate advisory the fix is re-stamped to a lower public-advisory wind while
            # the radii still come from the last synoptic TCM, so a downgraded sub-50-kt fix
            # would otherwise carry a leftover 50-kt ring and a "50-kt winds extend..." line.
            _q50 = (((official_forecast or {}).get('radii', {}).get(50, {}) or {}).get(0) or []
                    if (isinstance(official_forecast, dict) and current_winds_kt >= 50) else [])
            _r50_max = int(max([v for v in _q50 if v and v > 0], default=0))
            _seas12 = official_forecast.get('seas12') if official_forecast else None
            _seas_max = int(max(_seas12)) if (_seas12 and max(_seas12) > 0) else 0
            # The seas layer is the GFS-Wave f000 ANALYSIS, valid at its cycle time -- the
            # current seas field that goes with the live fix (the chart used to overlay a
            # 120-h FORECAST on a live position). The cycle can trail the storm's latest fix
            # by a few hours, so the cycle time is quoted everywhere the layer is, rather
            # than implying the colours are valid at the exact advisory time.
            _wave_valid = wave_cycle
            _wave_max = None
            if hsig_epac is not None:
                try:
                    # Max over the DRAWN window, not the fetched slice (which runs to the
                    # dateline): quoting the slice maximum would report a peak that can sit
                    # well off the left edge of the map the reader is looking at.
                    _hv = hsig_epac.sel(longitude=slice(_MAR_EXT[0], _MAR_EXT[1]),
                                        latitude=slice(_MAR_EXT[2], _MAR_EXT[3]))
                    _wave_max = float(np.nanmax(np.asarray(_hv.values, dtype=float)))
                except Exception:
                    _wave_max = None
            # Forecast peak off the SAME arrays the map draws, so text and map agree.
            _pk_txt = None
            if _has_fcst:
                try:
                    _fv = np.asarray(official_forecast['vmax'], dtype=float)
                    _ok = np.isfinite(_fv)
                    if _ok.any():
                        _pi = int(np.nanargmax(np.where(_ok, _fv, -np.inf)))
                        _pk_kt = int(round(_fv[_pi]))
                        _idt = synoptic_floor(official_forecast.get('init'))
                        _when = (f"{(_idt + timedelta(hours=float(fc_fhrs[_pi]))):%a %d/%HZ}"
                                 if _idt is not None else f"tau {int(fc_fhrs[_pi])}h")
                        _pk_txt = f"Peak intensity forecast {_pk_kt} kt at {_when}."
                except Exception:
                    _pk_txt = None
            else:
                _pk_txt = "No official forecast track issued yet — observed position only."
            _near_txt = None
            try:
                _nl = min(EPAC_LOCATIONS, key=lambda L: haversine(lat, lon, L['lat'], L['lon']))
                _nd = haversine(lat, lon, _nl['lat'], _nl['lon'])
                _nb, _ = calculate_bearing_and_speed(lat, lon, _nl['lat'], _nl['lon'])
                _cmp = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][int((_nb % 360) / 45 + 0.5) % 8]
                _near_txt = f"Nearest land: {_nl['name']}, {int(round(_nd))} nm to the {_cmp}."
            except Exception:
                _near_txt = None

            _mv = (f"Moving {storm_dir_str} at {int(round(storm_speed_kt))} kt."
                   if storm_dir_str and storm_dir_str != 'N/A'
                   else f"Moving at {int(round(storm_speed_kt))} kt.")
            _office = "CPHC Honolulu" if storm_id[:2] == 'CP' else "NHC Miami"
            _agency_tag = _office.split()[0]   # 'NHC' / 'CPHC' / 'JTWC'
            key_messages = [
                f"Maximum sustained winds {current_winds_kt} kt ({_mph} mph), gusts to {_gust} kt.",
                _mv,
                _pk_txt,
                (f"34-kt winds extend up to {_r34_max} nm from the center."
                 if _r34_max else None),
                (f"50-kt winds extend up to {_r50_max} nm from the center."
                 if _r50_max else None),
                (f"12-ft seas extend up to {_seas_max} nm from the center."
                 if _seas_max else None),
                # Deliberately "in the plotted field", not "for this storm": the window can
                # hold another cyclone entirely (CP902026's chart carries Elida's core in the
                # corner). Analysis seas, valid at the GFS-Wave cycle time.
                (f"Peak seas in the plotted field: {_wave_max:.0f} ft"
                 + (f", {_wave_valid:%a %d/%HZ} analysis." if _wave_valid else " (analysis).")
                 if _wave_max and np.isfinite(_wave_max) else None),
                _near_txt,
                f"Consult the latest {_office} advisory at hurricanes.gov before sailing.",
            ]
            key_messages = [m for m in key_messages if m]

            print(f"[DEBUG] Rendering marine base map...")
            # --- FIXED CANVAS, FrostByte furniture ---------------------------------------
            # Was a bare 2-column gridspec saved with bbox_inches='tight': the canvas size
            # drifted with the text, and the product carried none of the suite's theme (no
            # title plate, no emblem, no credit, no graticule, black coastlines, and a
            # wave scale hand-drawn in DATA coordinates so it sat on the map and moved with
            # the extent). Rebuilt on the track products' idiom: inch-based margins, title
            # band across the top, map left / messages panel right, real colorbar below.
            fig_width = 17.0
            left_margin_in, right_margin_in = 0.62, 0.45
            TITLE_BAND_GAP_IN, TITLE_BAND_H_IN = 0.06, 1.02
            top_margin_in = TITLE_BAND_GAP_IN + TITLE_BAND_H_IN + 0.14
            bottom_margin_in = 1.02                     # seas colorbar + label + credit line
            usable_w_in = fig_width - left_margin_in - right_margin_in
            panel_w_in, gap_in = 5.10, 0.34
            map_w_in = usable_w_in - panel_w_in - gap_in
            _map_aspect = (_MAR_EXT[1] - _MAR_EXT[0]) / (_MAR_EXT[3] - _MAR_EXT[2])
            map_h_in = map_w_in / _map_aspect
            fig_height = map_h_in + top_margin_in + bottom_margin_in

            fig = plt.figure(figsize=(fig_width, fig_height), facecolor=BG_COLOR)
            ax_x0, ax_y0 = left_margin_in / fig_width, bottom_margin_in / fig_height
            ax_w, ax_h = map_w_in / fig_width, map_h_in / fig_height
            pnl_x0, pnl_w = (left_margin_in + map_w_in + gap_in) / fig_width, panel_w_in / fig_width
            _txt_pe = [pe.Stroke(linewidth=2.5, foreground='black'), pe.Normal()]

            ax_map = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=ccrs.PlateCarree())
            ax_map.set_facecolor(AX_COLOR)
            ax_map.set_extent(_MAR_EXT, crs=ccrs.PlateCarree())
            try:
                ax_map.spines['geo'].set_edgecolor(GLASS_ACCENT); ax_map.spines['geo'].set_linewidth(2.0)
            except Exception:
                try:
                    ax_map.outline_patch.set_edgecolor(GLASS_ACCENT); ax_map.outline_patch.set_linewidth(2.0)
                except Exception:
                    pass

            ax_map.add_feature(cfeature.OCEAN.with_scale(COAST_RES), facecolor=OCEAN_COLOR, zorder=0)
            ax_map.add_feature(cfeature.LAND.with_scale(COAST_RES), facecolor=LAND_COLOR, zorder=0.5)
            ax_map.add_feature(cfeature.COASTLINE.with_scale(COAST_RES), edgecolor=GLASS_ACCENT,
                               linewidth=1.2, zorder=3)
            ax_map.add_feature(cfeature.BORDERS.with_scale(COAST_RES), edgecolor=GLASS_ACCENT,
                               linewidth=0.8, alpha=0.9, zorder=3)
            # State / province boundaries (US + international), finer/fainter than the
            # country borders. facecolor='none' so the wave field shows through.
            try:
                ax_map.add_feature(cfeature.STATES.with_scale(COAST_RES), facecolor='none',
                                   edgecolor=GLASS_ACCENT, linestyle=':', linewidth=0.4,
                                   alpha=0.5, zorder=3)
            except Exception as _e:
                print(f"[DEBUG] marine: state/province boundaries unavailable "
                      f"({type(_e).__name__}); skipping.")

            _gl = ax_map.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                                   linestyle=(0, (4, 4)), linewidth=0.6, zorder=3.2,
                                   path_effects=[pe.Stroke(linewidth=1.5, foreground='black'),
                                                 pe.Normal()])
            _gl.top_labels = _gl.right_labels = False
            if graticule_lon_locator is not None:
                _gl.xlocator = graticule_lon_locator(_MAR_EXT[0], _MAR_EXT[1])
            _gl.xlabel_style = {'size': 9, 'color': 'white', 'path_effects': _txt_pe}
            _gl.ylabel_style = {'size': 9, 'color': 'white', 'path_effects': _txt_pe}

            _wave_levels = [0, 4, 8, 12, 16, 20, 24, 28, 32, 36]
            _wave_colors = ['#00FFFF', '#00CCFF', '#0099FF', '#0066FF', '#0033FF',
                            '#0000FF', '#9900FF', '#CC00FF', 'red']
            cf = None
            if hsig_epac is not None:
                cf = ax_map.contourf(hsig_epac.longitude, hsig_epac.latitude, hsig_epac,
                                     levels=_wave_levels, colors=_wave_colors, extend='max',
                                     transform=ccrs.PlateCarree(), alpha=0.72, zorder=1.5)

            _handles, _labels = [], []
            _ot = draw_observed_track(ax_map, obs_lons, obs_lats, pe_stroke)
            if _ot is not None:
                _handles.append(_ot[0]); _labels.append(_ot[1])
            if _has_fcst:
                _ft = draw_forecast_track(ax_map, fc_lons, fc_lats, official_forecast,
                                          current_winds_kt, get_category_color, pe_stroke,
                                          _agency_tag)
                if _ft is not None:
                    _handles.append(_ft[0]); _labels.append(_ft[1])

            # Wind radii + the 12-ft seas envelope: the two hazard extents a mariner
            # actually plans around, and both were missing from this chart even though the
            # advisory hands us the quadrant radii for free.
            def _ring(_c):
                return Line2D([0], [0], color='black', linewidth=1.6,
                              path_effects=[pe.withStroke(linewidth=4.0, foreground=_c), pe.Normal()])
            if _q34 and any(v > 0 for v in _q34):
                plot_wind_field(ax_map, lon, lat, _q34, 'yellow', zorder=4.7)
                _handles.append(_ring('yellow')); _labels.append('34-kt Wind Radii')
            if _q50 and any(v > 0 for v in _q50):
                # inner ring -> higher zorder than the 34-kt so it reads on top
                plot_wind_field(ax_map, lon, lat, _q50, 'orange', zorder=4.75)
                _handles.append(_ring('orange')); _labels.append('50-kt Wind Radii')
            _q64 = (r64 or {}).get(0) or []
            if _q64 and any(v > 0 for v in _q64):
                plot_wind_field(ax_map, lon, lat, _q64, 'red', zorder=4.8)
                _handles.append(_ring('red')); _labels.append('64-kt Wind Radii')
            if _seas12 and max(_seas12) > 0:
                plot_wind_field(ax_map, lon, lat, _seas12, '#00E5FF', zorder=4.6)
                _handles.append(_ring('#00E5FF')); _labels.append('12-ft Seas Envelope')
            try:
                flush_wind_fields(ax_map)
            except Exception as _e:
                print(f"[DEBUG] Marine wind-field flush skipped: {_e}")

            ax_map.scatter(lon, lat, marker='o', color='red', s=150, edgecolor='black',
                           linewidth=1.5, transform=ccrs.PlateCarree(), zorder=6)
            ax_map.text(lon + 0.6, lat + 0.6, f'{storm_name}\n{current_winds_kt} kt', color='white',
                        path_effects=_txt_pe, fontweight='bold', transform=ccrs.PlateCarree(),
                        fontsize=11, zorder=6, clip_on=True)

            if _has_fcst and len(fc_fhrs) > 4:
                idx_120 = int(np.argmin(np.abs(fc_fhrs - 120)))
                ax_map.scatter(fc_lons[idx_120], fc_lats[idx_120], marker='*', color='yellow',
                               s=300, edgecolor='black', linewidth=1.5,
                               transform=ccrs.PlateCarree(), zorder=6)
                ax_map.text(fc_lons[idx_120] + 0.6, fc_lats[idx_120], f'{int(fc_fhrs[idx_120])}h',
                            color='white', path_effects=_txt_pe, fontweight='bold',
                            transform=ccrs.PlateCarree(), fontsize=10, zorder=6, clip_on=True)
                _handles.append(Line2D([0], [0], marker='*', color='none', markerfacecolor='yellow',
                                       markeredgecolor='black', markersize=12, linestyle='None'))
                _labels.append(f'{int(fc_fhrs[idx_120])}-h Forecast Position')

            # Reference geography LAST, the way the track products order it. draw_geo_labels
            # fences against the text already on the axes, so anything drawn AFTER it is
            # invisible to it. Placed first, as it was here, the place names had no idea the
            # storm label and the forecast-hour stamp were still coming, and were free to sit
            # exactly where those would land.
            if SHOW_GEO_LABELS:
                try:
                    draw_geo_labels(ax_map, zorder=6.2)
                except Exception as _e:
                    print(f"[DEBUG] Marine geo labels skipped: {_e}")

            # --- Seas colorbar: a real axes under the map (was 9 Rectangles drawn in map
            #     data coords, which pinned the scale to a hard-coded lon/lat and put it on
            #     top of the ocean it was describing).
            if cf is not None:
                cax = fig.add_axes([ax_x0, (0.46 / fig_height), ax_w, 0.20 / fig_height])
                cb = fig.colorbar(cf, cax=cax, orientation='horizontal', ticks=_wave_levels)
                cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(1.4)
                cax.tick_params(colors='white', labelsize=9)
                for _t in cax.get_xticklabels():
                    _t.set_fontweight('bold'); _t.set_path_effects(_txt_pe)
                _cb_lbl = f'Significant Wave Height (ft) — {_wave_src} analysis'
                if _wave_valid is not None:
                    # Spell the valid time out on the bar: the analysis cycle can trail the
                    # storm's latest fix by a few hours.
                    _cb_lbl += f', valid {_wave_valid:%H%MZ %a %b %d}'
                cb.set_label(_cb_lbl, color=GLASS_ACCENT, fontsize=10, fontweight='bold', labelpad=6, path_effects=_txt_pe)
                cb.ax.xaxis.label.set_path_effects(_txt_pe)
            else:
                fig.text(ax_x0 + ax_w / 2.0, 0.60 / fig_height, 'Wave data unavailable',
                         color='#FF6B6B', ha='center', va='center', fontsize=11,
                         fontweight='bold', path_effects=_txt_pe)

            print(f"[DEBUG] Rendering marine text block...")
            # --- Key-messages panel: glass card, same rim/fill as every other FrostByte
            #     panel (was bare text on the figure background with grey bullet boxes).
            ax_text = fig.add_axes([pnl_x0, ax_y0, pnl_w, ax_h])
            ax_text.set_xticks([]); ax_text.set_yticks([])
            ax_text.set_facecolor(GLASS_FILL); ax_text.patch.set_alpha(0.94)
            for _sp in ax_text.spines.values():
                _sp.set_edgecolor(GLASS_ACCENT); _sp.set_linewidth(1.8)
            ax_text.text(0.5, 0.965, 'MARINE KEY MESSAGES', transform=ax_text.transAxes,
                         color=GLASS_ACCENT, ha='center', va='top', fontsize=14,
                         fontweight='bold', path_effects=_txt_pe)
            ax_text.text(0.5, 0.925, f'{storm_name} ({storm_id})   ·   {now:%H%M UTC %a %b %d %Y}',
                         transform=ax_text.transAxes, color='white', ha='center', va='top',
                         fontsize=9.5, fontweight='bold', path_effects=_txt_pe)
            _y = 0.855
            for _msg in key_messages:
                _wrapped = textwrap.fill(_msg, 48)
                ax_text.text(0.055, _y, '▸', transform=ax_text.transAxes, color=GLASS_ACCENT,
                             ha='left', va='top', fontsize=10.5, fontweight='bold')
                ax_text.text(0.105, _y, _wrapped, transform=ax_text.transAxes, color='white',
                             ha='left', va='top', fontsize=10, linespacing=1.35,
                             path_effects=[pe.Stroke(linewidth=1.2, foreground='black'), pe.Normal()])
                _y -= 0.042 + 0.034 * _wrapped.count('\n')

            # Map key lives HERE, not on the map. On the map its only uncluttered corner is
            # bottom-left, which is exactly where draw_map_watermark puts the ghost emblem --
            # the opaque legend panel sat straight on top of it and hid it completely. The
            # messages panel is the product's "what this means" side and has the room.
            #
            # BOTH ends of the gap it has to live in are variable: the message block's height
            # depends on how many hazards resolved and how each line wrapped, and the key's on
            # how many layers actually drew (a WPac typhoon lights up 34-kt + 64-kt + the seas
            # envelope + both tracks; an EPac invest lights up one). Pinning either end alone
            # collides -- anchored at the top it ran through the footer, anchored at the bottom
            # it ran into the last message. So measure the gap and step the font down into it.
            #
            # The category swatches ride at the BOTTOM of the key: the hazard layers answer
            # "what am I looking at", the color scale answers "how strong does it get", and
            # the fix dots it decodes are drawn by draw_forecast_track in the same colors.
            if category_legend_entries is not None:
                try:
                    _ch, _cl = category_legend_entries()
                    _handles.extend(_ch); _labels.extend(_cl)
                except Exception as _e:
                    print(f"[DEBUG] Marine category legend section skipped: {_e}")
            _gap_top, _gap_bot = max(0.16, _y - 0.02), 0.115
            _panel_h_px = max(1.0, ax_text.get_window_extent(fig.canvas.get_renderer()).height)
            _leg = None
            # Ladder runs two steps further down than it used to: the category section adds
            # eight fixed rows on top of the variable hazard rows, so a storm that lights up
            # every layer needs the smaller sizes to clear the last message.
            #
            # ...and when even 5.4 pt didn't fit, the old ladder just fell out of the loop and
            # drew the overlap anyway: a fully-populated storm (every hazard layer + a wrapped
            # 8-message block) put the key straight through the last message. So the ladder now
            # falls back to TWO COLUMNS -- half the rows at a legible size beats one column at
            # 5 pt on a chart mariners read -- and the fit is asserted at the end rather than
            # assumed. The panel is 5.10 in wide, so two columns fit comfortably.
            _fit = False
            for _lfs, _ncol in ((9, 1), (8.2, 1), (7.4, 1), (6.6, 1),
                                (8.2, 2), (7.4, 2), (6.6, 2), (6.0, 2), (5.4, 2)):
                _leg = ax_text.legend(handles=_handles, labels=_labels, loc='lower center',
                                      bbox_to_anchor=(0.5, _gap_bot), ncol=_ncol,
                                      fontsize=_lfs, facecolor=BG_COLOR, edgecolor=GLASS_ACCENT,
                                      framealpha=1.0, fancybox=True, labelspacing=0.45,
                                      borderpad=0.7, handlelength=2.2,
                                      columnspacing=1.4, title='Map key')
                fig.canvas.draw()
                _lh = _leg.get_window_extent(fig.canvas.get_renderer()).height / _panel_h_px
                if _gap_bot + _lh <= _gap_top:
                    _fit = True
                    print(f"[DEBUG] Marine map key: {len(_labels)} rows fit at {_lfs}pt "
                          f"x{_ncol} col ({_lh:.3f} of panel, gap {_gap_top - _gap_bot:.3f}).")
                    break
            if not _fit:
                print(f"[DEBUG] Marine map key: {len(_labels)} rows do NOT fit the "
                      f"{_gap_top - _gap_bot:.3f} gap even at 5.4pt x2 -- key may overlap the "
                      f"last message. Shorten the key messages or the map key.")
            style_glass_legend(_leg, alpha=1.0)
            _leg.set_zorder(20)
            _leg.get_title().set_color(GLASS_ACCENT)
            _leg.get_title().set_fontweight('bold')
            _leg.get_title().set_fontsize(9.5)
            for _t in _leg.get_texts():
                _t.set_color('white')
                _t.set_path_effects([pe.Stroke(linewidth=1.2, foreground='black'), pe.Normal()])
            if style_category_header is not None:
                style_category_header(_leg, GLASS_ACCENT)

            ax_text.text(0.5, 0.045,
                         'Wind radii and seas are valid over open ocean.\n'
                         'More marine information: nhc.noaa.gov/marine  ·  ocean.weather.gov',
                         transform=ax_text.transAxes, color='#9AA0A6', ha='center', va='bottom',
                         fontsize=8, style='italic', linespacing=1.4)

            # --- Title plate + emblem + credit, flush with the map/panel edges ------------
            _band_bottom = ax_y0 + ax_h + (TITLE_BAND_GAP_IN / fig_height)
            _icon_left = draw_frostbyte_icon(fig, pnl_x0 + pnl_w, _band_bottom,
                                             0.80 / fig_height)
            if _icon_left is None:
                _icon_left = pnl_x0 + pnl_w - 0.125
                draw_frostbyte_banner(fig, _icon_left, _band_bottom, 0.125, 0.050)
            _agency = _OFFICE_NAME[_advisory_office(
                storm_id, (official_forecast or {}).get('pub_adv'))]
            _acc = f'Storm data valid: {now:%H%M UTC %a %b %d %Y}'
            if wave_cycle is not None:
                _acc += f'  |  Seas: {_wave_src} {wave_cycle:%d/%H}z analysis'
            draw_title_plate(fig, ax_x0 - 0.004, _band_bottom, TITLE_BAND_H_IN / fig_height,
                             f'Marine Key Messages for {storm_name} ({storm_id})\n{_agency}',
                             _acc, main_fontsize=12.0, accent_fontsize=10.0,
                             max_w=_icon_left - (ax_x0 - 0.004) - 0.012)

            # FrostByte watermark, bottom-left inside the seas map.
            if draw_map_watermark:
                draw_map_watermark(ax_map)
            timestamp_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            map_image_path = os.path.join(OUTPUT_DIR, f'marine_{storm_id}_{timestamp_str}.png')
            plt.savefig(map_image_path, dpi=MAP_EXPORT_DPI, facecolor=fig.get_facecolor(), pad_inches=0)
            if _FB_CAPTURE["on"]:
                _fb_capture_fig(fig, f"{storm_name} — Marine Key Messages")
            else:
                plt.close()
            print(f"[DEBUG] Marine key messages plot generated for {storm_name} ({storm_id}). Saved to: {map_image_path}")
            print(f"✅ Generated {map_image_path}")   # house line the GUI scrapes
        except Exception as e: print(f"[CRITICAL] An error occurred in marine routine: {e}")

if __name__ == "__main__":
    async def main():
        print("Eastern & Central Pacific Tropical Command-Line Tool (NHC/CPHC)")
        import sys
        if len(sys.argv) < 2: print("No command provided."); return
        command, storm_id = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None
        # argv[3] = satellite toggle: "true"/"false" (default True when omitted, so
        # bare CLI runs are unchanged). GUI passes it. (Storm surge is no longer a
        # positional toggle -- it's a self-appearing bundled product; see tc_surge.)
        global USE_SATELLITE
        if len(sys.argv) > 3:
            USE_SATELLITE = sys.argv[3].strip().lower() in ('true', '1', 'yes', 'on')
        print(f"[DEBUG] Satellite underlay: {'ON' if USE_SATELLITE else 'OFF'}")
        if command == "spaghetti_epac": await spaghetti_EPAC(storm_id)
        elif command == "marine_key_messages_epac": await marine_key_messages_EPAC(storm_id)
        else: print(f"Unknown command: {command}")
    asyncio.run(main())
