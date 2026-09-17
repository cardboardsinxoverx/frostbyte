
#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone California (AL) Forecast Map Generator.
This script fetches forecast data from the NDFD
to generate High and Low temperature maps for California and neighboring regions.

*** V70 Update (HILLSHADE & AVIATION):
    1. THEME: Applied Hillshading (3D Terrain).
    2. AVIATION: Added VFR/IFR color-coded station dots.
    3. WIND: Attached Wind Barbs directly to station dots.
"""
# --- STATUS DASHBOARD TRACKER ---
STATUS_TRACKER = {
    "Cache Hits": 0,
    "Cache Misses": 0,
    "Downloads": {"Successful": 0, "Failed": 0},
    "Data Sources": {}
}

def log_status(source_name, hit=False, success=True):
    """
    Updates the global tracker for the final dashboard report.
    This resolves the 'log_status is not defined' error.
    """
    if hit:
        STATUS_TRACKER["Cache Hits"] += 1
    else:
        STATUS_TRACKER["Cache Misses"] += 1
        if success:
            STATUS_TRACKER["Downloads"]["Successful"] += 1
        else:
            STATUS_TRACKER["Downloads"]["Failed"] += 1
            
    if source_name not in STATUS_TRACKER["Data Sources"]:
        STATUS_TRACKER["Data Sources"][source_name] = {"Hits": 0, "Misses": 0}
    
    if hit:
        STATUS_TRACKER["Data Sources"][source_name]["Hits"] += 1
    else:
        STATUS_TRACKER["Data Sources"][source_name]["Misses"] += 1

import matplotlib
matplotlib.use('Agg') # Force headless mode

# FrostByte in-map watermark helper lives at the project root; append (not
# insert) so same-named modules in this folder keep winning. Guarded so a
# missing module never takes a render down.
try:
    import os as _fb_os, sys as _fb_sys
    _fb_root = _fb_os.path.abspath(_fb_os.path.join(
        _fb_os.path.dirname(_fb_os.path.abspath(__file__)), '..'))
    if _fb_root not in _fb_sys.path:
        _fb_sys.path.append(_fb_root)
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
from scipy.interpolate import griddata
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib.colors import Normalize, LightSource # <--- Added LightSource
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from datetime import datetime, timedelta, timezone
import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
# --- end FrostByte paths ---
try:
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root (parent of "state maps/")
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
from metpy.plots import USCOUNTIES
from metpy.units import units
from metpy.calc import wind_components
import logging
import xarray as xr
from siphon.catalog import TDSCatalog
import warnings
# Silence coordinate and metadata warnings
warnings.filterwarnings("ignore", message=".*attribute type uint not understood.*")
warnings.filterwarnings("ignore", message=".*Dataset has no geotransform.*")
warnings.filterwarnings("ignore", category=UserWarning, module='cartopy')
warnings.filterwarnings("ignore", message=".*Non-standard reference date.*")
import io
import pandas as pd
import requests.exceptions
import gzip 
import unlzw3
import concurrent.futures
from scipy.ndimage import gaussian_filter
import geopandas as gpd
from metpy.plots import ColdFront, WarmFront, StationaryFront, OccludedFront
import importlib.util
import zipfile
import shutil
import rasterio 
import requests 
from PIL import Image, ImageFilter, ImageEnhance # <--- Updated

# --- OFFSETBOX IMPORTS ---
from matplotlib.offsetbox import (
    AnnotationBbox, HPacker, OffsetImage, VPacker, TextArea, PaddedBox
)

# --- HERBIE IMPORT ---
try:
    from herbie import Herbie
    HERBIE_AVAILABLE = True
except ImportError:
    HERBIE_AVAILABLE = False

# --- IMPORTS FOR CLIPPING ---
from shapely.geometry import Polygon, LineString
from shapely.ops import unary_union
from matplotlib.path import Path
from matplotlib.patches import PathPatch
# Deterministic sat.py-style card slots: a pure function of the static
# station geometry and the frame, never of the day's data or the drawn
# card sizes -- so every run puts every card in the same place.
from city_cards import plan_card_slots, make_card_annotation
from cartopy.mpl.path import shapely_to_path

import pickle
import time
from xarray.backends import NetCDF4DataStore
from fb_pressure_centers import (mark_pressure_centers_from_da,
                                 artist_snapshot, added_in_frame)
import fb_statekey                    # the key band under the map
import fb_softfail            # records a layer this file draws but loses

# --- SCRIPT CONFIGURATION ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# --- CACHING CONFIGURATION ---
CACHE_DURATION_SECONDS = 3600
try:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:
    logging.warning("__file__ not defined. Using current working directory for cache.")
    SCRIPT_DIR = os.getcwd()
    
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "state_maps")

try:
    if not os.path.exists(CACHE_DIR):
        os.makedirs(CACHE_DIR)
        logging.info(f"Created cache directory: {CACHE_DIR}")
except Exception as e:
    logging.warning(f"Could not create cache directory: {e}. Caching will be disabled.")
    CACHE_DIR = None

# Try to load a local RTTOV helper if present (loads `rttov_helper.py` from script dir)
rttov_helper = None
try:
    helper_path = os.path.join(SCRIPT_DIR, "rttov_helper.py")
    if os.path.exists(helper_path):
        spec = importlib.util.spec_from_file_location("rttov_helper", helper_path)
        rttov_helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rttov_helper)
        logging.info("Loaded rttov_helper module.")
    else:
        rttov_helper = None
except Exception as _err:
    logging.info(f"rttov_helper load failed: {_err}")
    rttov_helper = None

# CRTM disabled - using HRRR surface temp as IR (works perfectly)
crtm_helper = None
logging.info("INFO - Using HRRR surface temp as IR (professional quality)")

# --- MAP CONFIGURATION ---
MAP_EXTENT = [-125.00, -113.60, 32.10, 42.50]

# The state's own clock (an IANA zone). The valid-time labels read in it, and
# the afternoon-high and overnight-low instants are picked in it. It used to be
# a fixed UTC-5 labeled "ET": an hour off all summer, and Eastern times on every
# Central, Mountain and Pacific state. A state split across zones reads in its
# capital's. scripts/state_port/inject_fcst.py sets it per state.
STATE_TZ = "America/Los_Angeles"

# --- CALIFORNIA CITY LIST (pos = station dot + label seed; lon/lat) ---
CITIES = {
    # --- NORTH COAST ---
    "Crescent City":    {'pos': (-124.2366, 41.7802), 'ha': 'center'},
    # --- REDWOOD COAST ---
    "Eureka":           {'pos': (-124.1086, 40.9781), 'ha': 'center'},
    # --- SHASTA CASCADE ---
    "Redding":          {'pos': (-122.2934, 40.5090), 'ha': 'center'},
    # --- SACRAMENTO VALLEY ---
    "Sacramento":       {'pos': (-121.5908, 38.6954), 'ha': 'center'},
    # --- SIERRA NEVADA ---
    "South Lake Tahoe": {'pos': (-119.9953, 38.8939), 'ha': 'center'},
    # --- BAY AREA ---
    "San Francisco":    {'pos': (-122.3750, 37.6189), 'ha': 'center'},
    # --- SOUTH BAY ---
    "San Jose":         {'pos': (-121.9291, 37.3626), 'ha': 'center'},
    # --- CENTRAL COAST ---
    "Monterey":         {'pos': (-121.8429, 36.5870), 'ha': 'center'},
    # --- SAN JOAQUIN VALLEY ---
    "Fresno":           {'pos': (-119.7181, 36.7762), 'ha': 'center'},
    # --- EASTERN SIERRA ---
    "Bishop":           {'pos': (-118.3636, 37.3731), 'ha': 'center'},
    # --- SOUTHERN SAN JOAQUIN ---
    "Bakersfield":      {'pos': (-119.0568, 35.4336), 'ha': 'center'},
    # --- CENTRAL COAST ---
    "Santa Maria":      {'pos': (-120.4569, 34.8989), 'ha': 'center'},
    # --- SOUTH COAST ---
    "Santa Barbara":    {'pos': (-119.8415, 34.4262), 'ha': 'center'},
    # --- LOS ANGELES BASIN ---
    "Los Angeles":      {'pos': (-118.3886, 33.9381), 'ha': 'center'},
    # --- ANTELOPE VALLEY ---
    "Palmdale":         {'pos': (-118.0847, 34.6294), 'ha': 'center'},
    # --- INLAND EMPIRE ---
    "Ontario":          {'pos': (-117.6012, 34.0560), 'ha': 'center'},
    # --- MOJAVE DESERT ---
    "Daggett":          {'pos': (-116.7866, 34.8536), 'ha': 'center'},
    # --- COACHELLA VALLEY ---
    "Palm Springs":     {'pos': (-116.5067, 33.8297), 'ha': 'center'},
    # --- SAN DIEGO ---
    "San Diego":        {'pos': (-117.1831, 32.7336), 'ha': 'center'},
    # --- IMPERIAL VALLEY ---
    "Imperial":         {'pos': (-115.5786, 32.8342), 'ha': 'center'},
    # --- NORTHERN SAN JOAQUIN ---
    "Stockton":         {'pos': (-121.2383, 37.8942), 'ha': 'center'},
    # --- NORTHEAST PLATEAU ---
    "Susanville":       {'pos': (-120.5727, 40.3757), 'ha': 'center'},
}


# --- STYLING CONFIGURATION (THEME APPLIED) ---
FIG_BG_COLOR = '#333333'       # Dark Gray background
LAND_COLOR = '#E6E6E6'         # Very Light Gray (High Contrast)
OCEAN_COLOR = "#2774DA"        # blue
STATE_BORDER_COLOR = 'black'   # Sharp Black
COUNTY_BORDER_COLOR = '#00158D'# Medium Gray
MAJOR_ROAD_COLOR = '#8B0000'   # *** DARK RED (Signature look) ***
SECONDARY_ROAD_COLOR = '#6D3A00' # Brown

# --- Rain reflectivity ramp -------------------------------------------------
# The stock NWS reflectivity table spans all four p-type hue families on its
# own: cyan/blue at 10-15 dBZ (#01a0f6 / #0000f6 -- snow's blue), magenta at
# 65 (freezing rain's pink), violet at 70 (ice/sleet's purple). So no choice
# of snow colour could ever be unambiguous while rain used it -- the clash
# was rain's, not snow's. Rain gives those hues up instead and keeps greens
# through reds, which is all it needs: the HRRR p-type split already routes
# frozen echo to the snow / ice / fzra ramps, so the rain layer never has to
# stand for anything but rain. Stops are positioned by dBZ over Normalize(5,
# 80), keeping the convention's green-heavy low end.
RAIN_DBZ_CMAP = mcolors.LinearSegmentedColormap.from_list("rain_dbz", [
    (0.00, '#B7F7B7'),   #  5 dBZ - barely-there echo
    (0.20, '#00FF00'),   # 20 dBZ - light rain
    (0.33, '#009000'),   # 30 dBZ - moderate
    (0.40, '#FFFF00'),   # 35 dBZ - heavy
    (0.53, '#FF9000'),   # 45 dBZ
    (0.60, '#FF0000'),   # 50 dBZ - core
    (0.73, '#C00000'),   # 60 dBZ
    (1.00, '#8B0000'),   # 80 dBZ
])


FONT_FAMILY = 'DejaVu Sans'
FONT_SIZE_CITY = 11
FONT_SIZE_TEMP = 14
FONT_SIZE_DATA = 10
FONT_SIZE_TITLE = 20
FONT_SIZE_LEGEND = 10

# Header Colors
HEADER_MAIN_BG = 'white'
HEADER_SUB_BG = 'black'
HEADER_ACCENT = '#00BFFF' # Cyan/Blue (FrostByte GLASS_ACCENT)

# The "City Badge" style (Black box, White text, Square corners)
CITY_BADGE_STYLE = dict(boxstyle="square,pad=0.3", facecolor='black', 
                        edgecolor='none', alpha=1.0) 
# The "Data Box" style (White box, Cyan border, Square corners)
DATA_BOX_STYLE = dict(boxstyle="square,pad=0.4", facecolor='white', 
                      edgecolor='#00BFFF', linewidth=2, alpha=0.9)

# --- AVIATION FLIGHT RULES COLORS ---
FLIGHT_CATEGORY_COLORS = {
    "VFR": "#00FF00",   # Green
    "MVFR": "#0000FF",  # Blue
    "IFR": "#FF0000",   # Red
    "LIFR": "#FF00FF"   # Magenta
}

plt.rcParams['font.family'] = FONT_FAMILY

# --- CATALOG URLs ---
NDFD_CATALOG_URL = "https://thredds.ucar.edu/thredds/catalog/grib/NCEP/NDFD/NWS/CONUS/CONDUIT/catalog.xml"

# --- BROADCAST HEADER FUNCTION ---

# ---------------------------------------------------------------------------
# FROSTBYTE EMBLEM BADGE (replaces the old boxlogo2.png header logo).
# The loader tries, in order: a same-named .png next to the SVG (no runtime
# deps), cairosvg, then ImageMagick `convert`. Each result is sanity-checked so
# a weak renderer's black-disc output is rejected; if none work, the header
# falls back to the drawn "GA / WX" text.
# ---------------------------------------------------------------------------
FROSTBYTE_ICON = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons', 'frostbyte_metoc_icon.svg')
_ICON_CACHE = {}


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
    """Rasterize the FrostByte emblem to an RGBA array (cached), suitable for
    imshow just like plt.imread(boxlogo2.png) was. Tries, in order: a same-named
    .png next to the SVG, cairosvg, then ImageMagick `convert`. Each result is
    sanity-checked, so a weak renderer's black-disc output is rejected and the
    caller falls back to the drawn text. Returns the array (float RGBA in [0,1])
    or None."""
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
            logging.debug(f"badge: {why} failed ({e}).")
            return
        if cand is None:
            return
        if _icon_looks_valid(cand):
            arr = cand
        else:
            logging.debug(f"badge: {why} produced a degenerate (likely all-dark) "
                          f"image; rejecting. Use librsvg/cairosvg for the emblem.")

    png_path = os.path.splitext(path)[0] + '.png'

    def _from_png():
        return np.asarray(Image.open(png_path).convert('RGBA')) if os.path.exists(png_path) else None

    def _from_cairosvg():
        if not os.path.exists(path):
            return None
        import cairosvg
        png = cairosvg.svg2png(url=path, output_width=px, output_height=px)
        return np.asarray(Image.open(io.BytesIO(png)).convert('RGBA'))

    def _from_convert():
        if not os.path.exists(path):
            return None
        import subprocess, tempfile
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tf:
            tmp = tf.name
        subprocess.run(['convert', '-background', 'none', '-density', '300',
                        path, '-resize', f'{px}x{px}', f'png32:{tmp}'],
                       check=True, capture_output=True, timeout=30)
        out = np.asarray(Image.open(tmp).convert('RGBA'))
        try: os.remove(tmp)
        except Exception: pass
        return out

    _try(_from_png, "PNG next to SVG")
    _try(_from_cairosvg, "cairosvg")
    _try(_from_convert, "ImageMagick convert")

    if arr is not None and np.issubdtype(arr.dtype, np.integer):
        arr = arr.astype(np.float32) / 255.0   # match plt.imread()'s [0,1] floats

    if arr is None:
        logging.info(f"Badge emblem unavailable/garbled for {path}; using the 'GA/WX' "
                     f"text fallback. For the emblem, install librsvg2-bin and run "
                     f"'rsvg-convert -w 1024 -h 1024 <svg> -o <samename>.png', or pip install cairosvg.")
    _ICON_CACHE[path] = arr
    return arr


def draw_broadcast_header(fig, main_title, sub_title, right_badge_text="LIVE",
                          title_bg_color=HEADER_ACCENT, title_text_color='white'):
    """
    Draws a TV-style header with AGGRESSIVE glossy effects (Hotdog Style).
    """
    # Define Coordinates. header_x = banner_h so the square logo bezel's left edge
    # lands exactly on the figure's left edge (x=0) -- no dead background strip
    # beside the ring -- while its right edge stays flush with the banner. Matches
    # ga_wx_old exactly so every FrostByte map's logo looks identical.
    # Width fractions are scaled by wf = fh/fw so the header keeps its physical
    # (inch) geometry — and the logo bezel stays square — on non-square
    # canvases (the portrait map refit narrows the figure below 16in).
    fw, fh = fig.get_size_inches()
    wf = fh / fw
    header_x = 0.12 * wf
    header_w = 1.0 - header_x
    title_y = 0.94
    title_h = 0.06
    sub_y = 0.88
    sub_h = 0.06

    banner_bottom = sub_y                       # 0.88
    banner_top    = title_y + title_h           # 1.00
    banner_h      = banner_top - banner_bottom  # 0.12

    # --- 1. The Logo Wrapper (Bezel) ---
    # Cyan bezel for the default (non-alert) banner; the alert color for an
    # active WWA banner.
    frame_color = (HEADER_ACCENT if title_bg_color in ('white', HEADER_MAIN_BG, HEADER_ACCENT)
                   else title_bg_color)

    # Square bezel: left edge flush with the image edge (x=0), top/bottom flush
    # with the banner, right edge butted against the banner's left edge.
    logo_box_w = banner_h * wf                   # square in inches (wf corrects aspect)
    logo_box_x = header_x - logo_box_w           # = 0.0 -> flush at the left edge
    logo_box = [logo_box_x, banner_bottom, logo_box_w, banner_h]

    logo_bg_rect = mpatches.FancyBboxPatch(
        (logo_box[0], logo_box[1]), logo_box[2], logo_box[3],
        boxstyle="round,pad=0,rounding_size=0.012",
        facecolor="black", edgecolor=frame_color, linewidth=3,
        transform=fig.transFigure, zorder=19, mutation_aspect=1.0
    )
    fig.add_artist(logo_bg_rect)

    # Logo Image (FrostByte emblem) — inset inside the bezel.
    icon_pad = 0.014
    logo_coords = [logo_box[0] + icon_pad * wf, logo_box[1] + icon_pad,
                   logo_box[2] - 2 * icon_pad * wf, logo_box[3] - 2 * icon_pad]
    logo_ax = fig.add_axes(logo_coords, zorder=20)
    logo_ax.axis('off')

    logo_img = load_badge_icon()
    if logo_img is not None:
        logo_ax.imshow(logo_img, interpolation='antialiased')
    else:
        logo_ax.remove()
        fig.text(logo_box[0] + logo_box[2] / 2, logo_box[1] + logo_box[3] / 2, "CA\nWX",
                 color='white', fontsize=16, fontweight='bold',
                 ha='center', va='center', transform=fig.transFigure, zorder=21)

    # --- 2. Main Title Bar (Hotdog Gloss) ---
    ax_title = fig.add_axes([header_x, title_y, header_w, title_h], zorder=9)
    ax_title.set_axis_off()
    
    gloss_grad = create_aggressive_gloss(title_bg_color)
    ax_title.imshow(gloss_grad, aspect='auto', extent=[0, 1, 0, 1])

    # Top "Shine" Line
    ax_title.plot([0, 1], [0.98, 0.98], color='white', alpha=0.6, linewidth=1, transform=ax_title.transAxes)

    # Title Text
    outline_color = 'white' if title_text_color == 'black' else 'black'
    title_txt = fig.text(header_x + 0.02 * wf, title_y + (title_h/2), main_title.upper(),
             color=title_text_color, fontsize=26, fontweight='bold',
             ha='left', va='center', transform=fig.transFigure, zorder=12,
             path_effects=[pe.withStroke(linewidth=2, foreground=outline_color)])
    # Auto-fit: the narrowed canvas leaves less physical banner width; shrink
    # the title just enough that it never runs off the right edge.
    try:
        renderer = fig.canvas.get_renderer()
        avail = (0.995 - (header_x + 0.02 * wf)) * fig.bbox.width
        t_w = title_txt.get_window_extent(renderer=renderer).width
        if t_w > avail:
            title_txt.set_fontsize(max(14, 26.0 * avail / t_w))
    except Exception:
        pass

    # --- 3. Sub-Title Bar (Black Gloss) ---
    ax_sub = fig.add_axes([header_x, sub_y, header_w, sub_h], zorder=9)
    ax_sub.set_axis_off()
    
    black_gloss = create_aggressive_gloss('black')
    ax_sub.imshow(black_gloss, aspect='auto', extent=[0, 1, 0, 1])
    ax_sub.plot([0, 1], [0.95, 0.95], color='white', alpha=0.3, linewidth=0.5, transform=ax_sub.transAxes)

    # Sub Text
    fig.text(header_x + 0.02 * wf, sub_y + (sub_h/2), sub_title.upper(),
             color='white', fontsize=14, fontweight='bold', 
             ha='left', va='center', transform=fig.transFigure, zorder=12)

    # --- 4. Right Badge ---
    # The plate is sized to its label, not to the canvas alone: on the shorter
    # landscape canvases 0.07*wf came out narrower than a long badge like
    # "FORECAST", which then ran past the right edge of the figure. The
    # aspect-scaled width stays the floor, so short badges look unchanged.
    badge_txt = fig.text(0.0, 0.91, right_badge_text, color='white', fontsize=12,
                         fontweight='bold', ha='center', va='center',
                         transform=fig.transFigure, zorder=14)
    badge_w = 0.07 * wf
    try:
        renderer = fig.canvas.get_renderer()
        t_w = badge_txt.get_window_extent(renderer=renderer).width / fig.bbox.width
        badge_w = max(badge_w, t_w + 0.020 * wf)
    except Exception:
        pass
    badge_x = 0.99 - badge_w
    badge_ax = fig.add_axes([badge_x, 0.89, badge_w, 0.04], zorder=13)
    badge_ax.set_axis_off()
    badge_gloss = create_aggressive_gloss(HEADER_ACCENT)
    badge_ax.imshow(badge_gloss, aspect='auto', extent=[0, 1, 0, 1])
    badge_txt.set_x(badge_x + badge_w / 2)

# --- CACHING & DATA HELPERS ---
def filter_outliers(data_array, variable_name="data"):
    if data_array is None: return None
    try:
        valid_data = data_array.values[~np.isnan(data_array.values)]
        if valid_data.size < 10: return data_array
        median = np.median(valid_data)
        std_dev = np.std(valid_data)
        min_limit = median - (5 * std_dev)
        max_limit = median + (5 * std_dev)
        filtered = data_array.where((data_array >= min_limit) & (data_array <= max_limit))
        filtered.attrs = data_array.attrs
        return filtered
    except: return data_array

def wind_dir_to_str(wind_dir_deg):
    if pd.isna(wind_dir_deg) or np.isnan(wind_dir_deg): return "N/A"
    try:
        idx = int((wind_dir_deg + 11.25) / 22.5) % 16
        return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][idx]
    except: return "N/A"

def get_closest_time(da, target_time, tolerance_hours=6):
    if da is None or len(da.metpy.time) == 0: return None
    times = da.metpy.time.values
    time_diff = np.abs((times - np.datetime64(target_time)).astype('timedelta64[h]')).astype(float)
    if time_diff.min() > tolerance_hours: return None
    idx = time_diff.argmin()
    return da.isel({da.metpy.time.dims[0]: idx})

# --- FETCH FUNCTIONS ---

# --- CACHING HELPER FUNCTIONS ---
def is_cache_valid(filepath, max_age_seconds):
    """Checks if a cached file exists and is not stale."""
    if not os.path.exists(filepath):
        return False
    try:
        file_mod_time = os.path.getmtime(filepath)
        age_seconds = time.time() - file_mod_time
        return age_seconds < max_age_seconds
    except Exception as e:
        logging.warning(f"Error checking cache validity for {filepath}: {e}")
        return False

def save_pickle_cache(filename, data):
    """
    Saves data as a pickle file in the .wx_cache directory.
    Optimized for Python 3.12 compatibility.
    """
    if not CACHE_DIR:
        return
    
    filepath = os.path.join(CACHE_DIR, filename)
    try:
        with open(filepath, 'wb') as f:
            # Use protocol 4 or higher for faster serialization of large GeoJSON sets
            pickle.dump(data, f, protocol=pickle.HIGHEST_PROTOCOL)
        logging.info(f"Saved pickle cache: {filename}")
    except Exception as e:
        logging.warning(f"Failed to save pickle cache to {filepath}: {e}")

def load_pickle_cache(filename, max_age_seconds):
    """
    Loads data from a pickle cache file if it exists and is within the age limit.
    Used for both GDOT Urban Areas and Model data.
    """
    if not CACHE_DIR:
        return None
        
    filepath = os.path.join(CACHE_DIR, filename)
    
    # Check if file exists and is not stale
    if os.path.exists(filepath):
        try:
            file_mod_time = os.path.getmtime(filepath)
            age_seconds = time.time() - file_mod_time
            
            if age_seconds < max_age_seconds:
                with open(filepath, 'rb') as f:
                    logging.info(f"Using cached data: {filename} ({int(age_seconds/60)}m old)")
                    return pickle.load(f)
            else:
                logging.info(f"Cache expired for {filename}. Fetching fresh data...")
        except Exception as e:
            logging.warning(f"Failed to read pickle cache from {filepath}: {e}")
            
    return None

def apply_glow_effect(icon_array, glow_color=(255, 255, 255, 150), blur_radius=10):
    """
    Takes a numpy image array, adds a soft glowing background, 
    and expands the canvas to ensure the glow isn't clipped.
    """
    # 1. Convert to PIL
    if isinstance(icon_array, np.ndarray):
        pil_img = Image.fromarray((icon_array * 255).astype(np.uint8)).convert('RGBA')
    else:
        pil_img = icon_array.convert('RGBA')

    # 2. Expand Canvas (Add padding for the glow)
    padding = int(blur_radius * 2.5)
    new_size = (pil_img.width + 2*padding, pil_img.height + 2*padding)
    
    # Create centered canvas
    expanded_img = Image.new("RGBA", new_size, (0, 0, 0, 0))
    paste_pos = (padding, padding)
    expanded_img.paste(pil_img, paste_pos, pil_img)

    # 3. Create Glow Layer
    alpha = expanded_img.split()[-1]
    glow_layer = Image.new("RGBA", new_size, glow_color)
    glow_layer.putalpha(alpha)
    
    # Dilate (make the shape chunkier) then Blur
    glow_layer = glow_layer.filter(ImageFilter.MaxFilter(5)) 
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    # 4. Composite
    final_img = Image.new("RGBA", new_size, (0,0,0,0))
    final_img.paste(glow_layer, (0, 0), glow_layer)
    final_img.paste(expanded_img, (0, 0), expanded_img)
    
    return np.array(final_img) / 255.0

def fetch_single_ndfd_var(var_name, time_start, time_end):
    # CHECK: Is this a "Heavy" variable?
    if any(x in var_name for x in ["Maximum_temperature", "Minimum_temperature", "Total_precipitation"]):
        use_all_times = True
    else:
        use_all_times = False
        
    strategy_name = "ALL_TIMES" if use_all_times else "TIME_RANGE"
    logging.info(f"    -> Downloading {var_name.split('_')[0]} via {strategy_name}...")
    
    def try_download(fmt):
        cat = TDSCatalog(NDFD_CATALOG_URL)
        ds_entry = cat.datasets['Best National Weather Service CONUS Forecast Grids (CONDUIT) Time Series']
        ncss = ds_entry.subset()
        query = ncss.query()
        
        if use_all_times:
            query.all_times()
        else:
            query.time_range(time_start, time_end)
            
        query.variables(var_name)
        
        pad = 4.0
        query.lonlat_box(
            west=MAP_EXTENT[0] - pad, 
            east=MAP_EXTENT[1] + pad, 
            south=MAP_EXTENT[2] - pad, 
            north=MAP_EXTENT[3] + pad
        )
        
        query.accept(fmt)
        data = ncss.get_data(query)
        ds = xr.open_dataset(xr.backends.NetCDF4DataStore(data)).metpy.parse_cf()
        ds.load() # <--- FIX: Forces data into memory so it can be pickled
        return ds

    try:
        ds = try_download('netcdf')
        logging.info(f"    -> FINISHED: {var_name.split('_')[0]}")
        return var_name, ds
    except Exception as e:
        logging.warning(f"NetCDF3 fetch failed for {var_name}. Retrying with NetCDF4...")
        try:
            ds = try_download('netcdf4')
            logging.info(f"    -> FINISHED (Backup): {var_name.split('_')[0]}")
            return var_name, ds
        except Exception as e2:
            logging.error(f"FINAL FAILURE for {var_name}: {e2}")
            return var_name, None

def determine_wpc_day_offset(target_time_utc):
    """
    Calculates whether the target time falls in WPC Day 1 or Day 2.
    """
    if target_time_utc is None: return 1
    
    if target_time_utc.tzinfo is None:
        target_time_utc = target_time_utc.replace(tzinfo=timezone.utc)
    
    now_utc = datetime.now(timezone.utc)
    diff_hours = (target_time_utc - now_utc).total_seconds() / 3600
    
    # CHANGE: Lower threshold from 12 to 8 hours
    # This ensures Tonight's Lows (approx 10 hours away) triggers Day 2
    is_day_1 = diff_hours < 8 
    
    logging.info(f"Target: {target_time_utc} | Hours away: {diff_hours:.1f} | Using WPC Day: {1 if is_day_1 else 2}")
    
    return 1 if is_day_1 else 2

def _state_clock():
    """tzinfo for STATE_TZ. zoneinfo reads the OS zone database, which a Windows
    Python only has through the tzdata package; pytz carries its own copy and is
    already a FrostByte dependency, so it is the fallback."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(STATE_TZ)
    except Exception:
        import pytz
        return pytz.timezone(STATE_TZ)


def _at_local_hour(day, hour, tz):
    """`hour`:00 on `day`'s calendar date in `tz`, as an aware datetime. A pytz
    zone needs localize(): replace(tzinfo=) would pin its first-ever offset (LMT)
    instead of the one in force that day."""
    naive = datetime(day.year, day.month, day.day, hour)
    localize = getattr(tz, "localize", None)
    return localize(naive) if localize else naive.replace(tzinfo=tz)


def forecast_instants(now_utc):
    """(afternoon, overnight) instants this map shows, as naive UTC datetimes.

    4 PM local for the highs and 7 AM local the next morning for the lows, on the
    state's own calendar day -- which rolls to tomorrow at 11 PM local, so a late
    run maps the day ahead rather than one that is already over."""
    tz = _state_clock()
    now_local = now_utc.astimezone(tz)
    target = now_local + timedelta(days=1) if now_local.hour >= 23 else now_local
    day_instant = _at_local_hour(target, 16, tz)
    night_instant = _at_local_hour(target + timedelta(days=1), 7, tz)
    return (day_instant.astimezone(timezone.utc).replace(tzinfo=None),
            night_instant.astimezone(timezone.utc).replace(tzinfo=None))


def valid_time_label(dt_utc):
    """'TUE AUG 04 5 AM PDT' for the map header: the state's own clock, with the
    zone named, so a daylight-time hour cannot pass for a standard-time one."""
    if dt_utc is None:
        return "N/A"
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    local = dt_utc.astimezone(_state_clock())
    return "%s %s %s" % (local.strftime('%a %b %d').upper(),
                         local.strftime('%I %p').lstrip('0'), local.strftime('%Z'))


def fetch_ndfd_data():
    # 1. TRY LOADING FROM CACHE FIRST (1 Hour TTL)
    cache_file = f"ndfd_cache_{'_'.join(str(v) for v in MAP_EXTENT)}.pkl"
    cached_data = load_pickle_cache(cache_file, 3600)
    if cached_data:
        return cached_data

    # 2. CONFIGURATION
    logging.info("Fetching NDFD Forecast Data (Hybrid Mode)...")
    
    target_vars = [
        "Maximum_temperature_height_above_ground_12_Hour_Maximum",
        "Minimum_temperature_height_above_ground_12_Hour_Minimum",
        "Total_precipitation_surface_12_Hour_Accumulation_probability_above_0p254",
        "Dewpoint_temperature_height_above_ground",
        "Total_cloud_cover_surface",
        "Wind_speed_height_above_ground",
        "Wind_direction_from_which_blowing_height_above_ground"
    ]
    
    # Split variables into "Heavy" (Must be sequential) and "Light" (Can be parallel)
    heavy_vars = [v for v in target_vars if any(x in v for x in ["Maximum", "Minimum", "Total_precipitation"])]
    light_vars = [v for v in target_vars if v not in heavy_vars]

    now = datetime.now(timezone.utc)
    time_start = now - timedelta(hours=12)
    time_end = now + timedelta(hours=60)
    datasets = {}

    # --- PHASE 1: HEAVY VARIABLES (Sequential) ---
    # We do these one-by-one to give the server full bandwidth for the massive files.
    logging.info(f"--- PHASE 1: Downloading {len(heavy_vars)} Large Files (Sequential) ---")
    for var in heavy_vars:
        try:
            var_name, ds = fetch_single_ndfd_var(var, time_start, time_end)
            if ds: datasets[var_name] = ds
        except Exception as e:
            logging.error(f"Failed to fetch {var}: {e}")

    # --- PHASE 2: LIGHT VARIABLES (Parallel) ---
    # These are small, so we can download them all at once to save time.
    logging.info(f"--- PHASE 2: Downloading {len(light_vars)} Small Files (Parallel) ---")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = {executor.submit(fetch_single_ndfd_var, var, time_start, time_end): var for var in light_vars}
        
        for future in concurrent.futures.as_completed(futures):
            try:
                var_name, ds = future.result(timeout=60) # 60s timeout for small files
                if ds: datasets[var_name] = ds
            except Exception as e:
                logging.error(f"Parallel fetch failed for a variable: {e}")

    # --- CHECK CRITICAL DATA ---
    if "Maximum_temperature_height_above_ground_12_Hour_Maximum" not in datasets:
        logging.error("Critical: Max Temp data failed to download.")
        return None, None, None, None
        
    # --- PROCESSING (Standard Logic) ---
    day_instant_utc, night_instant_utc = forecast_instants(now)
    
    day_period = day_instant_utc 
    night_period = night_instant_utc

    def safe_get(var, target, tol):
        short = var.split("_")[0]
        if var not in datasets:
            logging.warning(f"The {short} forecast grid didn't download, so that "
                                f"field will be blank on the map.")
            return None
        da = datasets[var][var]
        res = get_closest_time(da, target, tol)
        if res is None:
            try:
                times = da.metpy.time.values
                diffs = np.abs((times - np.datetime64(target)).astype("timedelta64[h]")).astype(float)
                logging.warning(f"No {short} forecast is available within {tol} h of "
                                f"the time being mapped (the closest is "
                                f"{diffs.min():.1f} h away, out of "
                                f"{len(times)} times), so that field will "
                                f"be blank.")
            except Exception as e:
                logging.warning(f"Couldn't match a forecast time for {short} "
                                f"({e}), so that field will be blank.")
            return None
        try:
            if float(np.isnan(np.asarray(res.values)).mean()) > 0.99:
                logging.warning(f"The {short} forecast grid has no values at this "
                                f"time, so that field will be blank.")
        except Exception:
            pass
        return res
    
    WIND_TOL = 12   # hours; wind grids are sparser than temp/sky, so allow a wider match
    maxt_raw = safe_get("Maximum_temperature_height_above_ground_12_Hour_Maximum", day_period, 12)
    maxt = ((maxt_raw - 273.15) * 1.8 + 32).squeeze() if maxt_raw is not None else None
    if maxt is not None: maxt = filter_outliers(maxt, "MaxT")
    
    dew_raw = safe_get("Dewpoint_temperature_height_above_ground", day_instant_utc, 6)
    dew = ((dew_raw - 273.15) * 1.8 + 32).squeeze() if dew_raw is not None else None
    
    wspd_raw = safe_get("Wind_speed_height_above_ground", day_instant_utc, WIND_TOL)
    wspd = (wspd_raw * 1.94384).squeeze() if wspd_raw is not None else None

    pop_day = safe_get("Total_precipitation_surface_12_Hour_Accumulation_probability_above_0p254", day_period, 12)
    if pop_day is not None: pop_day = pop_day.squeeze()
    
    sky_day = safe_get("Total_cloud_cover_surface", day_instant_utc, 6)
    if sky_day is not None: sky_day = sky_day.squeeze()
    
    wdir_day = safe_get("Wind_direction_from_which_blowing_height_above_ground", day_instant_utc, WIND_TOL)
    if wdir_day is not None: wdir_day = wdir_day.squeeze()

    highs = {'temp': maxt, 'pop': pop_day, 'dew': dew, 'sky': sky_day, 'wind_spd': wspd, 'wind_dir': wdir_day}
    
    mint_raw = safe_get("Minimum_temperature_height_above_ground_12_Hour_Minimum", night_period, 12)
    mint = ((mint_raw - 273.15) * 1.8 + 32).squeeze() if mint_raw is not None else None
    if mint is not None: mint = filter_outliers(mint, "MinT")
    
    dew_raw_n = safe_get("Dewpoint_temperature_height_above_ground", night_instant_utc, 6)
    dew_n = ((dew_raw_n - 273.15) * 1.8 + 32).squeeze() if dew_raw_n is not None else None

    wspd_raw_n = safe_get("Wind_speed_height_above_ground", night_instant_utc, WIND_TOL)
    wspd_n = (wspd_raw_n * 1.94384).squeeze() if wspd_raw_n is not None else None
    
    pop_night = safe_get("Total_precipitation_surface_12_Hour_Accumulation_probability_above_0p254", night_period, 12)
    if pop_night is not None: pop_night = pop_night.squeeze()
    
    sky_night = safe_get("Total_cloud_cover_surface", night_instant_utc, 6)
    if sky_night is not None: sky_night = sky_night.squeeze()
    
    wdir_night = safe_get("Wind_direction_from_which_blowing_height_above_ground", night_instant_utc, WIND_TOL)
    if wdir_night is not None: wdir_night = wdir_night.squeeze()

    lows = {'temp': mint, 'pop': pop_night, 'dew': dew_n, 'sky': sky_night, 'wind_spd': wspd_n, 'wind_dir': wdir_night}
    
    # 3. SAVE TO CACHE
    result_tuple = (highs, lows, day_instant_utc, night_instant_utc)
    save_pickle_cache(cache_file, result_tuple)
    
    return result_tuple

# --- NEW: GLOSS GENERATOR (HOTDOG STYLE) ---
def create_aggressive_gloss(base_color, n_points=256):
    """
    Creates a 'Hard Gel' / 'Glassy' button effect.
    Orientation: Horizontal (Hotdog Style) via Transpose.
    """
    import colorsys 
    
    # 1. Handle "White" (Silver Car Look)
    if base_color == 'white' or base_color == '#FFFFFF' or base_color == HEADER_MAIN_BG:
        c_top        = (1.0, 1.0, 1.0)    # Pure White
        c_mid_upper  = (0.9, 0.9, 0.9)    # Light Silver
        c_mid_lower  = (0.6, 0.6, 0.6)    # Dark Grey (Horizon)
        c_bot        = (0.85, 0.85, 0.85) # Reflective Grey

    # 1b. FrostByte cyan (the DEFAULT title bar) — glossy "icy glass" look.
    elif base_color == '#00AEEF':      # legacy state-maps cyan only
        c_top        = (0.82, 0.97, 1.00)  # icy white-cyan highlight
        c_mid_upper  = (0.00, 0.68, 0.94)  # HEADER_ACCENT cyan
        c_mid_lower  = (0.00, 0.39, 0.62)  # deep cyan (horizon)
        c_bot        = (0.13, 0.63, 0.88)  # reflective cyan

    # 2. Handle Black/Dark Grey (Sub-bar)
    elif base_color == 'black' or base_color == '#000000' or base_color == HEADER_SUB_BG:
        c_top        = (0.4, 0.4, 0.4)    
        c_mid_upper  = (0.1, 0.1, 0.1)    
        c_mid_lower  = (0.0, 0.0, 0.0)    
        c_bot        = (0.15, 0.15, 0.15)
        
    # 3. Handle Colored Alerts (Red, Yellow, Purple)
    else:
        rgb = mcolors.to_rgb(base_color)
        h, s, v = colorsys.rgb_to_hsv(*rgb)
        
        # Top: Brighter and less saturated (The reflection)
        c_top = colorsys.hsv_to_rgb(h, max(0, s-0.3), min(1.0, v*1.5))
        c_mid_upper = rgb
        c_mid_lower = colorsys.hsv_to_rgb(h, min(1.0, s+0.1), v*0.7)
        c_bot = colorsys.hsv_to_rgb(h, s, min(1.0, v*1.1))

    # --- Build the Gradient Array ---
    half_n = n_points // 2
    
    R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half_n),
                        np.linspace(c_mid_lower[0], c_bot[0], half_n)])
    G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half_n),
                        np.linspace(c_mid_lower[1], c_bot[1], half_n)])
    B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half_n),
                        np.linspace(c_mid_lower[2], c_bot[2], half_n)])
    
    # Stack and Transpose for Hotdog Style
    gradient = np.dstack((R, G, B))
    gradient = np.transpose(gradient, (1, 0, 2))
    
    return gradient

# --- NEW: INTERSTATE DATA (Expanded) ---
INTERSTATE_LOCS = {
    # --- CALIFORNIA MAINLINE ---
    "5": [(-117.05, 32.55), (-117.60, 33.42), (-118.05, 33.85), (-118.26, 34.07), (-118.62, 34.50), (-118.95, 35.05), (-119.70, 35.62), (-120.35, 36.20), (-121.05, 37.05), (-121.35, 37.80), (-121.50, 38.58), (-122.15, 39.15), (-122.25, 40.20), (-122.38, 40.90), (-122.60, 41.95)],  # San Diego->Los Angeles->Central Valley->Sacramento->Redding->OR
    "80": [(-122.40, 37.79), (-122.26, 37.87), (-122.24, 38.10), (-122.04, 38.25), (-121.74, 38.55), (-121.49, 38.58), (-121.29, 38.75), (-121.08, 38.90), (-120.95, 39.10), (-120.32, 39.32), (-120.18, 39.33), (-119.85, 39.50)],  # San Francisco->Sacramento->Donner Summit->Reno
    "10": [(-118.49, 34.02), (-118.25, 34.04), (-117.90, 34.07), (-117.30, 34.07), (-116.90, 33.92), (-116.45, 33.85), (-116.20, 33.72), (-115.40, 33.65), (-114.60, 33.60)],  # Santa Monica->San Bernardino->Palm Springs->Blythe->AZ
    "15": [(-117.15, 32.80), (-117.08, 33.12), (-117.15, 33.49), (-117.55, 33.87), (-117.55, 34.06), (-117.44, 34.30), (-117.29, 34.53), (-117.02, 34.90), (-116.08, 35.27), (-115.39, 35.61)],  # San Diego->Riverside->Cajon Pass->Barstow->Baker->NV
    "40": [(-117.02, 34.90), (-116.20, 34.85), (-115.40, 34.83), (-114.60, 34.76)],  # Barstow->Needles->AZ
    "8": [(-117.15, 32.72), (-116.90, 32.78), (-116.30, 32.72), (-115.85, 32.78), (-115.55, 32.79), (-114.70, 32.72)],  # San Diego->Pine Valley->El Centro->Yuma AZ
    "580": [(-122.30, 37.80), (-122.10, 37.70), (-121.85, 37.70), (-121.55, 37.72), (-121.28, 37.80)],  # Oakland->Livermore->Altamont Pass->Tracy
    "405": [(-117.83, 33.66), (-118.20, 33.82), (-118.40, 33.94), (-118.47, 34.10), (-118.47, 34.28)],  # Irvine->Long Beach->LAX->Sepulveda Pass->San Fernando
}

def generate_base_shield_image():
    """
    Generates a Red/Blue Interstate Shield icon in memory.
    Returns a numpy array representing the image.
    """
    # 1. Setup a tiny figure to draw the icon
    fig = plt.figure(figsize=(1, 1), dpi=150)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.axis('off')
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)

    # 2. Define the Geometry
    left_x, right_x = 0.1, 0.9
    mid_x = 0.5
    split_y = 0.65
    bottom_y = 0.05
    top_y = 0.95
    shoulder_y = 0.85 
    
    # --- A. Draw the Blue Body (Bottom) ---
    blue_verts = [
        (left_x, split_y), (right_x, split_y), (right_x, 0.55), 
        (mid_x, bottom_y), (left_x, 0.55), (left_x, split_y)
    ]
    blue_body = mpatches.Polygon(blue_verts, closed=True, color='#003399', ec='none')
    ax.add_patch(blue_body)

    # --- B. Draw the Red Crown (Top) ---
    red_verts = [
        (left_x, split_y), (left_x, shoulder_y), (0.2, top_y), (0.8, top_y), 
        (right_x, shoulder_y), (right_x, split_y), (left_x, split_y)
    ]
    red_crown = mpatches.Polygon(red_verts, closed=True, color='#CE2029', ec='none')
    ax.add_patch(red_crown)
    
    # --- C. Add the White Border ---
    full_perimeter = [
        (left_x, split_y), (left_x, 0.55), (mid_x, bottom_y), 
        (right_x, 0.55), (right_x, split_y), 
        (right_x, shoulder_y), (0.8, top_y), (0.2, top_y), (left_x, shoulder_y),
        (left_x, split_y)
    ]
    border = mpatches.Polygon(full_perimeter, closed=True, fill=False, edgecolor='white', linewidth=4)
    ax.add_patch(border)
    
    # --- D. Add Gloss ---
    gloss = mpatches.Ellipse((0.5, 0.85), 0.8, 0.3, color='white', alpha=0.2)
    ax.add_patch(gloss)

    # 3. Save to buffer and convert to array
    buf = io.BytesIO()
    plt.savefig(buf, format='png', transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    return img


# --- Interstate shield placement -------------------------------------------------
# Sized in INCHES -- what matplotlib actually draws in -- and converted to degrees
# per figure, so one set of numbers is right on the square 16x16 state maps and on
# the 18x10.5 SC landscape alike. The shield icon is a 150px array placed through
# OffsetImage at SHIELD_ZOOM, which matplotlib renders at zoom * px / 72 inches.
# The city-badge numbers are measured off the 10pt bold UPPERCASE style
# _plot_reference_cities draws (a round bbox with pad=0.25).
SHIELD_IMG_PX = 150              # generate_base_shield_image() renders 1in @ 150dpi
SHIELD_ZOOM = 0.15               # OffsetImage zoom -- "road sign" size
SHIELD_GAP = 1.3                 # min shield-to-shield spacing, in shield widths
CITY_BADGE_W_PER_CHAR_IN = 0.0965   # badge width per character
CITY_BADGE_PAD_IN = 0.155           # the round bbox's fixed padding
CITY_BADGE_H_IN = 0.208             # badge height
CITY_BADGE_DX_DEG = 0.06            # deg the badge sits off its star


def _deg_per_inch(ax, extent):
    """Degrees of map per drawn inch. PlateCarree holds a 1:1 aspect, so the scale
    is isotropic and set by whichever axis fills its side of the box first (the map
    is letterboxed in the other) -- hence the max()."""
    lon_min, lon_max, lat_min, lat_max = extent
    fig_w, fig_h = ax.figure.get_size_inches()
    pos = ax.get_position()
    return max((lon_max - lon_min) / max(fig_w * pos.width, 1e-6),
               (lat_max - lat_min) / max(fig_h * pos.height, 1e-6))


def draw_interstate_shields(ax, zorder=3.5, avoid_boxes=None, extent=None):
    """
    Draws highway route markers -- FHWA Standard Highway Signs artwork, stamped
    on the routes themselves.

    `zorder` is the shield icon's layer (the route number rides at zorder+0.1).
    The 3.5 default keeps it in the base-geography stack; the WWA map lifts it to
    5.5 so a hazard hatch can't bury the highway reference.

    TWO TIERS, both from the shared fb_shields index, which reads the TIGER
    primary-roads file this map already draws and interpolates each marker ONTO
    its own route line: Interstates (sign M1-1) always, and U.S. routes (M1-4)
    because a state box is exactly the zoom where "which highway is that" is
    worth answering. Interstates are placed first and the tiers share one
    collision set, so a U.S. marker only takes space the Interstate net didn't
    want. A marker can no longer float off its highway the way the hand-typed
    INTERSTATE_LOCS anchors did, and when a spot is blocked the shield slides
    ALONG the route rather than being nudged into open country -- a route whose
    whole visible run is crowded is dropped instead of stamped somewhere wrong,
    which is what keeps two routes off the same interchange (the "552" pile-up
    where I-55 meets I-12 at Hammond). INTERSTATE_LOCS stays wired in as the
    fallback for a bundle whose shapefile is missing, and generate_base_shield_
    image() below is the fallback icon if the artwork module can't be imported.
    sat.py's satellite/radar frames run the very same placer and artwork.

    `avoid_boxes` is an optional list of (cx, cy, half_w, half_h) rectangles in
    degrees a shield must not land inside -- the base map passes the city name
    badges there. Markers outside `extent` (default MAP_EXTENT) are dropped.
    """
    import fb_shields
    try:
        import fb_signs
    except Exception as _e:                                    # noqa: BLE001
        fb_signs = None
        logging.warning(f"FHWA sign artwork unavailable ({_e}); "
                        "falling back to the drawn shield.")

    lon_min, lon_max, lat_min, lat_max = extent if extent else MAP_EXTENT
    ext = (lon_min, lon_max, lat_min, lat_max)
    # Sized in DEGREES from the shield's real drawn size, so it tracks the icon
    # at any figure aspect or state box instead of being tuned per map.
    dpi_deg = _deg_per_inch(ax, ext)
    pts = SHIELD_IMG_PX * SHIELD_ZOOM              # shield height, in points
    sep = SHIELD_GAP * (pts / 72.0) * dpi_deg
    legacy_img = None if fb_signs else generate_base_shield_image()

    for kind, route_label, clon, clat in fb_shields.place_shields(
            ext, sep, avoid_boxes=avoid_boxes, fallback_locs=INTERSTATE_LOCS):

        if fb_signs is None:                        # drawn-shield fallback
            ax.add_artist(
                AnnotationBbox(OffsetImage(legacy_img, zoom=SHIELD_ZOOM),
                               (clon, clat), frameon=False, pad=0.0,
                               zorder=zorder))
            ax.text(clon, clat - 0.02, route_label, color='white', fontsize=7,
                    fontweight='bold', ha='center', va='center',
                    transform=ccrs.PlateCarree(), zorder=zorder + 0.1,
                    path_effects=[pe.withStroke(linewidth=1.0, foreground="#003399")])
            continue

        # U.S. markers ride a touch smaller than the Interstates they hang off,
        # which is the hierarchy a reader expects between the two classes.
        img, meta = fb_signs.shield_image(kind)
        k_pts = pts * (0.92 if kind == 'us' else 1.0)
        h_deg = (k_pts / 72.0) * dpi_deg            # icon height, in degrees
        ax.add_artist(AnnotationBbox(
            OffsetImage(img, zoom=fb_signs.zoom_for_points(k_pts)),
            (clon, clat), frameon=False, pad=0.0, zorder=zorder))
        # Number sized to the shield and dropped where the sign puts it; 3-digit
        # routes squeeze so the numerals still fit inside the shield.
        ax.text(clon, clat + meta['num_dy'] * h_deg, route_label,
                color=meta['num_color'], fontweight='bold',
                fontsize=k_pts * meta['num_frac'] * (0.72 if len(route_label) > 2 else 1.0),
                ha='center', va='center', transform=ccrs.PlateCarree(),
                zorder=zorder + 0.1,
                path_effects=[pe.withStroke(linewidth=1.0,
                                            foreground=meta['num_outline'])])


def fetch_and_plot_wpc_pressure_centers(ax):
    """
    Fetches NWS High/Low Pressure Centers via ArcGIS API.
    Adds ' hPa' to labels if they are inside the map bounds.
    """
    logging.info("Fetching WPC Pressure Centers...")
    
    # --- 1. Try Cache or Download ---
    # (Using a generic cache name compatible with both scripts)
    cache_file = "wpc_pressure_cache.pkl"
    cached_gdf = load_pickle_cache(cache_file, 3600)
    
    full_gdf = None
    
    if cached_gdf is not None:
        full_gdf = cached_gdf
    else:
        # Download Fresh
        base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
        layers_to_scan = [0, 1, 2, 3] 
        all_gdfs = []
        
        for layer_id in layers_to_scan:
            try:
                query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
                r = requests.get(query_url, timeout=5)
                if r.status_code == 200:
                    data = r.json()
                    if 'features' in data and data['features']:
                        gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                        points = gdf_layer[gdf_layer.geometry.type.isin(['Point', 'MultiPoint'])]
                        if not points.empty:
                            if points.crs is None: points.set_crs("EPSG:4326", allow_override=True)
                            all_gdfs.append(points)
            except Exception: continue

        if all_gdfs:
            full_gdf = pd.concat(all_gdfs, ignore_index=True)
            save_pickle_cache(cache_file, full_gdf)
    
    if full_gdf is None or full_gdf.empty: return

    # --- 2. Filter & Coordinate Repair ---
    xmin_d, ymin_d, xmax_d, ymax_d = full_gdf.total_bounds
    if abs(xmin_d) > 180 or abs(xmax_d) > 180:
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
        except: pass

    xmin, xmax, ymin, ymax = MAP_EXTENT
    # Large buffer for clamping
    buffer_deg = 15.0 
    bbox_poly = Polygon([(xmin-buffer_deg, ymin-buffer_deg), (xmin-buffer_deg, ymax+buffer_deg), 
                         (xmax+buffer_deg, ymax+buffer_deg), (xmax+buffer_deg, ymin-buffer_deg)])
    
    full_gdf = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
    
    # --- 3. Plotting Logic ---
    for _, row in full_gdf.iterrows():
        try:
            row_text = str(row.to_dict()).upper()
            sys_type = None
            color = 'black'
            if "HIGH" in row_text or "'TYPE': 'H'" in row_text:
                sys_type = 'H'; color = 'blue'
            elif "LOW" in row_text or "'TYPE': 'L'" in row_text:
                sys_type = 'L'; color = 'red'
            
            if not sys_type: continue

            pressure_val = "U"
            potential_cols = ['Pressure', 'PRESS', 'PMsl', 'Label', 'Text', 'Text_', 'Label_Txt']
            for key in potential_cols:
                if key in row and pd.notnull(row[key]):
                    try:
                        val_str = str(row[key])
                        digits = ''.join(filter(str.isdigit, val_str))
                        if digits and 900 <= int(digits) <= 1100:
                            pressure_val = int(digits); break
                    except: continue
            
            geom = row.geometry
            if geom.geom_type == 'MultiPoint': geom = geom.centroid
            lon_sys, lat_sys = geom.x, geom.y
            
            # Clamp logic
            plot_lon = max(xmin, min(lon_sys, xmax))
            plot_lat = max(ymin, min(lat_sys, ymax))
            
            # Alignment logic
            ha, va = 'center', 'center'
            if lon_sys <= xmin: ha = 'left'
            elif lon_sys >= xmax: ha = 'right'
            if lat_sys <= ymin: va = 'bottom'
            elif lat_sys >= ymax: va = 'top'

            # *** FIX: Check if strictly INSIDE map extent ***
            if (xmin <= lon_sys <= xmax) and (ymin <= lat_sys <= ymax):
                label_text = f'{sys_type}\n{pressure_val} hPa'
            else:
                label_text = f'{sys_type}\n{pressure_val}'

            ax.text(plot_lon, plot_lat, label_text, 
                    color=color, fontsize=14, fontweight='bold',
                    ha=ha, va=va, transform=ccrs.PlateCarree(),
                    bbox=dict(facecolor='white', alpha=0.7, edgecolor=color, pad=2), 
                    zorder=100, clip_on=False)
        except Exception: continue


def fetch_and_plot_wpc_fronts(ax):
    logging.info("Fetching WPC Fronts...")

    # --- 1. Try Cache ---
    cache_file = "wpc_fronts_cache.pkl"
    cached_gdf = load_pickle_cache(cache_file, 3600)
    
    full_gdf = None
    if cached_gdf is not None:
        full_gdf = cached_gdf
    else:
        # --- 2. Download Fresh ---
        base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
        layers_to_scan = [1, 2, 3, 4, 5, 6] 
        all_gdfs = []
        for layer_id in layers_to_scan:
            try:
                query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
                r = requests.get(query_url, timeout=5)
                if r.status_code == 200:
                    data = r.json()
                    if 'features' in data and data['features']:
                        gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                        if not gdf_layer.empty:
                            if gdf_layer.crs is None: gdf_layer.set_crs("EPSG:4326", allow_override=True)
                            all_gdfs.append(gdf_layer)
            except Exception: continue

        if all_gdfs:
            full_gdf = pd.concat(all_gdfs, ignore_index=True)
            save_pickle_cache(cache_file, full_gdf)

    if full_gdf is None or full_gdf.empty: return

    # --- 3. Plotting Logic (Same as before) ---
    xmin_d, ymin_d, xmax_d, ymax_d = full_gdf.total_bounds
    if abs(xmin_d) > 180 or abs(xmax_d) > 180:
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
        except: pass

    xmin, xmax, ymin, ymax = MAP_EXTENT
    bbox_poly = Polygon([(xmin-5, ymin-5), (xmin-5, ymax+5), (xmax+5, ymax+5), (xmax+5, ymin-5)])
    gdf_clipped = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
    
    if gdf_clipped.empty: return
    
    def get_style(feature_type):
        ft = str(feature_type).upper()
        if 'COLD' in ft: return {'color': 'blue', 'lw': 2.5, 'path_effects': [ColdFront(size=6, spacing=1.0)]}
        elif 'WARM' in ft: return {'color': 'red', 'lw': 2.5, 'path_effects': [WarmFront(size=6, spacing=1.0)]}
        elif 'STAT' in ft: return {'color': 'red', 'lw': 2.5, 'path_effects': [StationaryFront(size=6, spacing=1.0)]}
        elif 'OCCL' in ft: return {'color': 'purple', 'lw': 2.5, 'path_effects': [OccludedFront(size=6, spacing=1.0)]}
        elif 'TROF' in ft or 'TROUGH' in ft: return {'color': '#FF8C00', 'lw': 2.0, 'linestyle': '--', 'dashes': (5, 5)}
        elif 'DRY' in ft: return {'color': 'brown', 'lw': 2.0, 'linestyle': '-', 'dashes': (5, 5)}
        return None

    for _, row in gdf_clipped.iterrows():
        row_text = str(row.to_dict()).upper()
        ftype = "UNKNOWN"
        if "COLD" in row_text: ftype = "COLD"
        elif "WARM" in row_text: ftype = "WARM"
        elif "STATIONARY" in row_text: ftype = "STATIONARY"
        elif "OCCLUDED" in row_text: ftype = "OCCLUDED"
        elif "TROUGH" in row_text or "TROF" in row_text: ftype = "TROUGH"
        elif "DRY" in row_text: ftype = "DRY"
        
        style = get_style(ftype)
        if style:
            if row.geometry.geom_type == 'LineString': geoms = [row.geometry]
            elif row.geometry.geom_type == 'MultiLineString': geoms = row.geometry.geoms
            else: continue
            for line in geoms:
                x, y = line.xy
                ax.plot(x, y, transform=ccrs.PlateCarree(), zorder=50, **style)
    
def fetch_model_data(target_time_utc):
    """
    Fetches model data (HRRR/RAP/NAM).
    Updated V71: Fetches Categorical Precip Type (CRAIN, CSNOW, CICE, CFRZR)
    for accurate winter weather radar masking.
    """
    if not HERBIE_AVAILABLE:
        return None

    if target_time_utc.tzinfo is None:
        target_time_utc = target_time_utc.replace(tzinfo=timezone.utc)

    now_utc = datetime.now(timezone.utc)
    
    def try_fetch(model_name, product, run_dt, fxx):
        run_str = run_dt.strftime("%Y-%m-%d %H:00")
        print(f"--- DEBUG: Trying {model_name} {run_str} F{fxx:02d} ---")
        
        try:
            H = Herbie(run_str, model=model_name, product=product, fxx=fxx)
            
            # --- 1. REFLECTIVITY ---
            ds_refl = None
            try:
                ds_refl = H.xarray(":REFC:entire atmosphere", verbose=False)
                if isinstance(ds_refl, list): ds_refl = ds_refl[0]
            except: pass

            if ds_refl is None: return None # Abort if no radar

            # --- 2. TEMPERATURE ---
            ds_temp = None
            temp_var_name = None
            
            # Specific search patterns for 2m Temp
            temp_patterns = [
                ":TMP:2 m above ground",
                ":TMP:2 m",
                ":t2m:", 
                ":Temperature_height_above_ground:"
            ]
            
            for patt in temp_patterns:
                try:
                    tmp = H.xarray(patt, verbose=False)
                    if isinstance(tmp, list): tmp = tmp[0]
                    
                    if tmp is not None and len(tmp.data_vars) > 0:
                        for var in tmp.data_vars:
                            if len(tmp[var].dims) >= 2:
                                ds_temp = tmp
                                temp_var_name = var
                                break
                        if ds_temp: break
                except: continue

            # --- 3. WINTER PRECIPITATION TYPE (New for Winterization) ---
            # Fetches categorical Rain (CRAIN), Snow (CSNOW), Ice Pellets (CICE), Freezing Rain (CFRZR)
            # These are binary masks (1=Yes, 0=No) calculated by the model's microphysics
            ds_ptype = None
            try:
                # Regex to grab all 4 categories from surface level
                ds_ptype = H.xarray(":(?:CRAIN|CSNOW|CICE|CFRZR):surface", verbose=False)
                if isinstance(ds_ptype, list): ds_ptype = ds_ptype[0]
            except Exception as e: 
                print(f"--- DEBUG: PTYPE fetch failed: {e}")
                pass

            # --- 4. CLOUDS & MSLP ---
            ds_cld = None
            try:
                ds_cld = H.xarray(":TCDC:entire atmosphere", verbose=False)
                if isinstance(ds_cld, list): ds_cld = ds_cld[0]
            except: pass

            ds_mslp = None
            try:
                ds_mslp = H.xarray(":(?:MSLMA|PRMSL):mean sea level", verbose=False)
                if isinstance(ds_mslp, list): ds_mslp = ds_mslp[0]
            except: pass
            
            # --- CROP & EXTRACT ---
            def safe_crop(ds):
                if ds is None: return None
                if np.any(ds.longitude > 180):
                    ds = ds.assign_coords(longitude = (((ds.longitude + 180) % 360) - 180))
                return ds

            ds_refl  = safe_crop(ds_refl)
            ds_temp  = safe_crop(ds_temp)
            ds_ptype = safe_crop(ds_ptype)
            ds_cld   = safe_crop(ds_cld)
            ds_mslp  = safe_crop(ds_mslp)

            # Extract actual DataArrays
            refl = ds_refl['refc'] if 'refc' in ds_refl else (ds_refl['REFC'] if 'REFC' in ds_refl else None)
            
            temp_da = None
            if ds_temp and temp_var_name:
                temp_da = ds_temp[temp_var_name]
            
            # Extract P-Type Arrays
            cat_rain = ds_ptype['crain'] if ds_ptype and 'crain' in ds_ptype else None
            cat_snow = ds_ptype['csnow'] if ds_ptype and 'csnow' in ds_ptype else None
            cat_ice  = ds_ptype['cice']  if ds_ptype and 'cice'  in ds_ptype else None # Sleet
            cat_fzra = ds_ptype['cfrzr'] if ds_ptype and 'cfrzr' in ds_ptype else None
            
            mslp_da = None
            if ds_mslp:
                for v in ds_mslp.data_vars:
                    if 'msl' in v.lower() or 'prmsl' in v.lower():
                        mslp_da = ds_mslp[v]
                        break

            cld_da = None
            if ds_cld:
                for v in ds_cld.data_vars:
                    if 'tcdc' in v.lower():
                        cld_da = ds_cld[v]
                        break

            logging.info(f"SUCCESS: Fetched {model_name.upper()} data with Winter P-Types.")
            return {
                'refl': refl, 
                'clouds': cld_da, 
                'mslp': mslp_da, 
                'sfc_temp': temp_da, 
                'cat_rain': cat_rain, # NEW
                'cat_snow': cat_snow, # NEW
                'cat_ice':  cat_ice,  # NEW
                'cat_fzra': cat_fzra, # NEW
                'source': f"{model_name.upper()}"
            }
            
        except Exception as e:
            print(f"--- DEBUG: Error in fetch: {e}")
            pass
        return None

    # STRATEGY 1: HRRR (Primary)
    hrrr_attempts = []
    latest_hrrr_run = now_utc - timedelta(hours=1) 
    latest_hrrr_run = latest_hrrr_run.replace(minute=0, second=0, microsecond=0)
    fxx_latest = int((target_time_utc - latest_hrrr_run).total_seconds() / 3600)
    
    if 0 <= fxx_latest <= 18: hrrr_attempts.append((latest_hrrr_run, fxx_latest))
    for hb in range(0, 24):
        past = latest_hrrr_run - timedelta(hours=hb)
        if past.hour % 1 == 0:
            fx = int((target_time_utc - past).total_seconds() / 3600)
            if 0 <= fx <= 48: hrrr_attempts.append((past, fx))
                
    for run_time, fxx in hrrr_attempts:
        res = try_fetch('hrrr', 'sfc', run_time, fxx)
        if res: return res

    # STRATEGY 2: RAP (Secondary)
    try:
        latest_rap = now_utc - timedelta(hours=1)
        latest_rap = latest_rap.replace(minute=0, second=0, microsecond=0)
        fxx_rap = int((target_time_utc - latest_rap).total_seconds() / 3600)
        if 0 <= fxx_rap <= 21:
            res = try_fetch('rap', 'sfc', latest_rap, fxx_rap)
            if res: return res
    except: pass

    # STRATEGY 3: NAM (Backup - usually lacks categorical p-type in this specific product stream)
    try:
        latest_nam = now_utc - timedelta(hours=3)
        run_hour_nam = (latest_nam.hour // 6) * 6
        nam_run = latest_nam.replace(hour=run_hour_nam, minute=0, second=0, microsecond=0)
        fxx_nam = int((target_time_utc - nam_run).total_seconds() / 3600)
        if 0 <= fxx_nam <= 60:
            res = try_fetch('nam', 'conusnest.hiresf', nam_run, fxx_nam)
            if res: return res
    except: pass

    return None

# --- FEELS LIKE CALCULATOR ---
def calculate_feels_like(temp_f, dew_f, wind_speed_kts):
    """Calculates Heat Index or Wind Chill based on simplified NWS formulas."""
    if temp_f is None: return None, None
    
    wind_mph = wind_speed_kts * 1.15 if wind_speed_kts else 0
    
    # 1. Wind Chill (Temp < 50F, Wind > 3mph)
    if temp_f < 50 and wind_mph > 3:
        wc = 35.74 + (0.6215 * temp_f) - (35.75 * (wind_mph ** 0.16)) + (0.4275 * temp_f * (wind_mph ** 0.16))
        return "WC", int(wc)
        
    # 2. Heat Index (Temp > 80F) - Simplified NWS Regression
    if temp_f >= 80 and dew_f is not None:
        # Calculate RH approximation
        t_c = (temp_f - 32) * 5/9
        d_c = (dew_f - 32) * 5/9
        # Magnus formula for RH
        es = 6.112 * np.exp(17.67 * t_c / (t_c + 243.5))
        e = 6.112 * np.exp(17.67 * d_c / (d_c + 243.5))
        rh = (e / es) * 100
        
        if rh > 40: # HI only matters if humid
            hi_val = -42.379 + 2.04901523*temp_f + 10.14333127*rh \
                     - 0.22475541*temp_f*rh - 0.00683783*temp_f*temp_f \
                     - 0.05481717*rh*rh + 0.00122874*temp_f*temp_f*rh \
                     + 0.00085282*temp_f*rh*rh - 0.00000199*temp_f*temp_f*rh*rh
            if hi_val > temp_f:
                return "HI", int(hi_val)

    return None, None

# --- 2. FORECAST LOGIC (Converts NDFD data to Icons) ---
def get_forecast_icon_key(sky_cover, pop, temp_f, is_day=True):
    """Determines the correct icon key based on NDFD forecast variables."""
    # 1. Precip Logic (Priority)
    if pop is not None and pop >= 30:
        # Temperature-based precip type estimation
        if temp_f is not None:
            if temp_f <= 30:
                return 'Snow'
            elif 30 < temp_f <= 33:
                return 'Wintry Mix' # Mix/Ice Zone
            elif 33 < temp_f <= 35:
                return 'Ice Pellets' # Sleet Zone
        
        # High intensity logic
        if pop >= 60: return 'Storms' 
        return 'Rain'

    # 2. Sky Condition Logic
    if sky_cover is None: return 'Sunny' if is_day else 'Moonlight'
    
    if sky_cover < 10: return 'Sunny' if is_day else 'Moonlight'
    elif sky_cover < 30: return 'Mostly Sunny' if is_day else 'Moonlight'
    elif sky_cover < 60: return 'Partly Cloudy (Sun)' if is_day else 'Partly Cloudy (Moon)'
    elif sky_cover < 90: return 'Cloudy'
    else: return 'Overcast'

# --- 3. FLIGHT CATEGORY ESTIMATION ---
def calculate_flight_category(sky_cover_pct, precip_prob):
    """
    Estimates Flight Rules (VFR, MVFR, IFR, LIFR) based on NDFD Sky Cover and PoP.
    Since NDFD doesn't give ceiling/visibility directly in this feed, we approximate.
    
    Logic:
    - High Precip + High Clouds = Likely IFR
    - Moderate Precip + High Clouds = Likely MVFR
    - Clear/Low Clouds = VFR
    """
    if sky_cover_pct is None: return "VFR"
    
    # 1. Clear/Few Clouds -> VFR
    if sky_cover_pct < 50 and (precip_prob is None or precip_prob < 30):
        return "VFR"
        
    # 2. Cloudy but low precip chance -> MVFR/VFR Borderline (Assume VFR for simplicity unless overcast)
    if sky_cover_pct >= 50 and (precip_prob is None or precip_prob < 30):
        return "VFR" if sky_cover_pct < 80 else "MVFR"

    # 3. Cloudy + Rain Chance -> Lower categories
    if precip_prob >= 50:
        return "IFR"
    elif precip_prob >= 30:
        return "MVFR"
        
    return "VFR"

def fetch_and_plot_topography(ax, extent):
    """
    Fetches and plots Natural Earth High-Res (10m) Data.
    Applies HILLSHADING (3D Effect) using LightSource.
    """
    logging.info("Adding Topography/Terrain overlay with Hillshading...")

    # --- 1. CONFIG: Correct 10m URL ---
    SR_URL = "https://naturalearth.s3.amazonaws.com/10m_raster/NE1_HR_LC_SR_W_DR.zip"
    SR_FILENAME = "NE1_HR_LC_SR_W_DR.tif"
    
    if CACHE_DIR:
        zip_path = os.path.join(CACHE_DIR, "NE1_HR_LC_SR_W_DR.zip")
        tif_path = os.path.join(CACHE_DIR, SR_FILENAME)
    else:
        return 

    # --- 2. DOWNLOAD (If needed) ---
    if not os.path.exists(tif_path):
        logging.info("Downloading High-Res Terrain (160MB)... This may take 1-2 mins...")
        try:
            headers = {"User-Agent": "Mozilla/5.0"}
            r = requests.get(SR_URL, headers=headers, stream=True, timeout=120)
            if r.status_code == 200:
                with open(zip_path, 'wb') as f:
                    r.raw.decode_content = True
                    shutil.copyfileobj(r.raw, f)
                
                logging.info("Extracting High-Res data...")
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    for file in zip_ref.namelist():
                        if file.endswith(".tif"):
                            with open(tif_path, 'wb') as target, zip_ref.open(file) as source:
                                shutil.copyfileobj(source, target)
                            break
                logging.info("Topography ready.")
            else:
                logging.error(f"Download failed: {r.status_code}")
                return
        except Exception as e:
            logging.error(f"Error fetching topography: {e}")
            return

    # --- 3. PLOTTING WITH HILLSHADE ---
    try:
        if os.path.exists(tif_path):
            with rasterio.open(tif_path) as src:
                # Windowing to map extent
                west, east, south, north = extent
                window = src.window(west, south, east, north)
                
                # READ ALL 3 BANDS (R, G, B) to calculate grayscale "height" map
                data = src.read((1, 2, 3), window=window)
                win_transform = src.window_transform(window)
                
                if data.size == 0: return

                # --- A. RGB TO GRAYSCALE ("ELEVATION") ---
                r, g, b = data[0], data[1], data[2]
                grayscale = (0.299 * r + 0.587 * g + 0.114 * b)
                
                # --- B. CONTRAST STRETCH (Pre-processing) ---
                # We clip the data to 50-200 to crush blacks/whites for drama
                # before calculating shadows, so the "peaks" are sharper.
                grayscale = np.clip(grayscale, 50, 200)
                
                # Normalize to 0-1 for LightSource
                grayscale_norm = (grayscale - 50) / (200 - 50)

                # --- C. APPLY LIGHTSOURCE (HILLSHADE) ---
                # azdeg=315 (Northwest light), altdeg=45 (Standard afternoon sun angle)
                ls = LightSource(azdeg=315, altdeg=45)
                
                # blend_mode='soft' mixes the shading gently with the colormap
                # vert_exag=1.5 exaggerates the height for more 3D "pop"
                shaded_rgb = ls.shade(grayscale_norm, cmap=plt.cm.gray, vert_exag=1.5, blend_mode='soft')

                extent_img = (win_transform[2], win_transform[2] + win_transform[0] * grayscale.shape[1],
                              win_transform[5] + win_transform[4] * grayscale.shape[0], win_transform[5])
                
                # --- PLOT ---
                # Note: We do NOT pass cmap/vmin/vmax here because 'shaded_rgb' is already a fully colored image.
                ax.imshow(shaded_rgb, origin='upper', extent=extent_img, 
                          transform=ccrs.PlateCarree(), 
                          zorder=0.5, alpha=1.0, 
                          interpolation='lanczos')
                
                logging.info("Hillshaded Terrain plotted successfully.")
    except Exception as e:
        logging.warning(f"Failed to plot topography: {e}")

def add_rivers_and_lakes(ax, extent):
    """
    Adds Rivers and Lakes to the map.
    - plots 'ne_10m_lakes' (Polygons)
    - plots 'ne_10m_rivers_lake_centerlines' (Lines)
    - Labels major rivers dynamically.
    """
    logging.info("Adding Rivers and Lakes...")

    # --- 1. LAKES (Visual Only) ---
    # We plot lakes first so rivers can flow into/through them
    try:
        # Scale 10m is high res
        lakes_feature = cfeature.NaturalEarthFeature(
            category='physical', name='lakes', scale='10m',
            facecolor='#4682B4', edgecolor='none', alpha=0.6
        )
        # Zorder 1.6 puts it just above the Temperature Fill (1.5)
        ax.add_feature(lakes_feature, zorder=1.6)
    except Exception as e:
        logging.warning(f"Error adding lakes: {e}")

    # --- 2. RIVERS (Visual + Labels) ---
    try:
        shp_path = shpreader.natural_earth(resolution='10m', category='physical', name='rivers_lake_centerlines')
        reader = shpreader.Reader(shp_path)
        
        # Rivers to look for
        target_rivers = [
            "Sacramento", "San Joaquin", "Klamath", "Colorado", "Feather", "Kern", "Salinas", "Eel", "Pit", "Trinity"
        ]
        
        count = 0
        for record in reader.records():
            geo = record.geometry
            bounds = geo.bounds # (minx, miny, maxx, maxy)
            
            # Spatial Filter
            if (bounds[2] < extent[0] or bounds[0] > extent[1] or 
                bounds[3] < extent[2] or bounds[1] > extent[3]):
                continue

            name = record.attributes.get('name_en', record.attributes.get('name', ''))
            scalerank = record.attributes.get('scalerank', 10)
            
            # Filter tiny creeks
            if scalerank > 8: continue

            # Style: Major rivers thicker
            lw = 1.0 if scalerank <= 5 else 0.5
            color = '#4682B4' 
            
            # Plot Line
            ax.add_geometries([geo], ccrs.PlateCarree(), 
                              facecolor='none', edgecolor=color, linewidth=lw, 
                              zorder=1.7, alpha=0.8)

            # Label Logic
            should_label = (name and (name in target_rivers or scalerank <= 4))
            
            if should_label:
                # Find midpoint
                midpoint = geo.interpolate(0.5, normalized=True)
                
                # Check if visible
                if (extent[0] < midpoint.x < extent[1] and 
                    extent[2] < midpoint.y < extent[3]):
                    
                    # Add Text with Glow
                    ax.text(midpoint.x, midpoint.y, name.upper(),
                            transform=ccrs.PlateCarree(), 
                            fontsize=7, color='#0f3d6e', fontweight='bold',
                            ha='center', va='center', zorder=1.75, clip_on=True,
                            path_effects=[pe.withStroke(linewidth=2, foreground='white', alpha=0.7)])
            
            count += 1

        logging.info(f"Plotted {count} river segments.")

    except Exception as e:
        logging.warning(f"Error plotting rivers: {e}")

def fetch_and_plot_forecast_pressure(ax, model_data=None, day_offset=1):
    """
    Fetches WPC Forecast Pressure Centers.
    - Day 1: Layer 0
    - Day 2: Layer 3
    - Day 3: Layer 6
    """
    logging.info(f"Fetching WPC Forecast Pressure Centers (Day {day_offset})...")
    
    # --- CONFIG: ICON PATHS ---
    ICON_PATHS = {
        'H': _os.path.join(fb_paths.BASE_DIR, 'icons', 'high.png'),
        'L': _os.path.join(fb_paths.BASE_DIR, 'icons', 'low.png')
    }
    ICON_ZOOM = 0.15

    # --- CORRECT LAYER MATH ---
    # WPC MapServer Structure:
    # Day 1: 0=Press, 1=Fronts, 2=Troughs
    # Day 2: 3=Press, 4=Fronts, 5=Troughs
    # Day 3: 6=Press, 7=Fronts, 8=Troughs
    layer_id = (day_offset - 1) * 3
    
    base_url = f"https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer/{layer_id}"
    full_gdf = None

    try:
        query_url = f"{base_url}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
        r = requests.get(query_url, timeout=5)
        if r.status_code == 200:
            data = r.json()
            if 'features' in data and data['features']:
                full_gdf = gpd.GeoDataFrame.from_features(data['features'])
    except Exception as e:
        logging.warning(f"Error fetching forecast pressure: {e}")

    if full_gdf is None or full_gdf.empty: return

    # Filter bounds
    xmin, xmax, ymin, ymax = MAP_EXTENT
    buffer_deg = 5.0 
    bbox_poly = Polygon([(xmin-buffer_deg, ymin-buffer_deg), (xmin-buffer_deg, ymax+buffer_deg), 
                         (xmax+buffer_deg, ymax+buffer_deg), (xmax+buffer_deg, ymin-buffer_deg)])
    
    full_gdf = full_gdf[full_gdf.geometry.intersects(bbox_poly)]

    # --- BUILD MODEL LOOKUP TREE (NAM/HRRR MSLP) ---
    model_tree = None
    model_vals = None
    
    if model_data and 'mslp' in model_data and model_data['mslp'] is not None:
        try:
            mslp_da = model_data['mslp'].squeeze()
            
            # Extract coordinates safely
            try: lons, lats = mslp_da.longitude, mslp_da.latitude
            except: 
                try: lons, lats = mslp_da.grid_lon, mslp_da.grid_lat
                except: lons, lats = mslp_da.x, mslp_da.y
            
            # Flatten arrays
            if lons.ndim == 1:
                mx, my = np.meshgrid(lons, lats)
                pts = np.column_stack((mx.ravel(), my.ravel()))
            else:
                pts = np.column_stack((lons.values.ravel(), lats.values.ravel()))
            
            # Handle Units (Pa to hPa)
            vals = mslp_da.values.ravel()
            if np.nanmax(vals) > 2000: # Likely Pascals
                vals = vals / 100.0
                
            model_vals = vals
            
            from scipy.spatial import cKDTree
            model_tree = cKDTree(pts)
            logging.info("Built Model MSLP Lookup Tree.")
        except Exception as e:
            logging.warning(f"Failed to build MSLP tree: {e}")

    # --- PLOTTING LOOP ---
    count = 0
    for _, row in full_gdf.iterrows():
        try:
            row_text = str(row.to_dict()).upper()
            sys_type = None; color = 'black'
            
            if "HIGH" in row_text or "'TYPE': 'H'" in row_text: sys_type = 'H'; color = 'blue'
            elif "LOW" in row_text or "'TYPE': 'L'" in row_text: sys_type = 'L'; color = 'red'
            
            if not sys_type: continue

            geom = row.geometry
            if geom.geom_type == 'MultiPoint': geom = geom.centroid
            lon_sys, lat_sys = geom.x, geom.y
            
            # Clamp Logic
            plot_lon = max(xmin, min(lon_sys, xmax))
            plot_lat = max(ymin, min(lat_sys, ymax))

            pressure_val = "U"
            
            # 1. PRIORITY: Model Sampling
            if model_tree:
                dist, idx = model_tree.query([lon_sys, lat_sys])
                if dist < 1.0: # Within ~60 miles
                    pressure_val = int(round(model_vals[idx]))

            # 2. FALLBACK: Text Scan
            if pressure_val == "U":
                potential_cols = ['Pressure', 'PRESS', 'PMsl', 'Label']
                for key in potential_cols:
                    if key in row and pd.notnull(row[key]):
                        val_str = str(row[key])
                        import re
                        match = re.search(r'\b(9\d{2}|10\d{2}|1100)\b', val_str)
                        if match:
                            pressure_val = int(match.group(0))
                            break

            # --- PLOT (Icon + Text Stack - EXACT GA_WX STYLE) ---
            label_text = f"{pressure_val} hPa" if pressure_val != "U" else "U"
            
            # Define Text Area
            text_area = TextArea(label_text, textprops=dict(
                color='black', fontsize=11, fontweight='bold',
                path_effects=[pe.SimplePatchShadow(offset=(1.4, -1.4),
                                                   shadow_rgbFace='black', alpha=0.5),
                              pe.withStroke(linewidth=2.5, foreground='white'),
                              pe.Normal()]
            ))
            
            # Try to load Custom Icon
            icon_path = ICON_PATHS.get(sys_type)
            final_artist = None
            
            if icon_path and os.path.exists(icon_path):
                try:
                    img_arr = plt.imread(icon_path)
                    # Drop shadow, so the stamp sits ON the map like every other
                    # element instead of reading as flat pasted-on artwork. A path
                    # effect cannot shadow an image, so the shadow is a second copy
                    # of the glyph painted solid black at partial alpha, offset a
                    # couple of points and stamped underneath.
                    try:
                        _sh = np.array(img_arr, dtype=float)
                        if _sh.ndim == 3 and _sh.shape[2] == 4:
                            if _sh.max() > 1.0:
                                _sh = _sh / 255.0
                            _sh[..., :3] = 0.0
                            _sh[..., 3] = _sh[..., 3] * 0.45
                            ax.add_artist(AnnotationBbox(
                                VPacker(children=[
                                    OffsetImage(_sh, zoom=ICON_ZOOM),
                                    TextArea(" ", textprops=dict(alpha=0, fontsize=11))],
                                    align="center", pad=0, sep=2),
                                (plot_lon, plot_lat), xybox=(2.2, -2.2),
                                xycoords='data', boxcoords='offset points',
                                frameon=False, pad=0.0, zorder=15.9))
                    except Exception:
                        pass
                    image_box = OffsetImage(img_arr, zoom=ICON_ZOOM)
                    # Stack: Image Top, Text Bottom
                    packed_box = VPacker(children=[image_box, text_area], align="center", pad=0, sep=2)
                    final_artist = AnnotationBbox(packed_box, (plot_lon, plot_lat), frameon=False, pad=0.0, zorder=16)
                except: pass
            
            # Fallback
            if final_artist is None:
                # Align based on map edge
                ha, va = 'center', 'center'
                if lon_sys <= xmin: ha = 'left'
                elif lon_sys >= xmax: ha = 'right'
                if lat_sys <= ymin: va = 'bottom'
                elif lat_sys >= ymax: va = 'top'

                ax.text(plot_lon, plot_lat, f'{sys_type}\n{label_text}', 
                        color=color, fontsize=14, fontweight='bold',
                        ha=ha, va=va, transform=ccrs.PlateCarree(),
                        bbox=dict(facecolor='white', alpha=0.7, edgecolor=color, pad=2), 
                        zorder=16, clip_on=False)
            else:
                ax.add_artist(final_artist)
            
            count += 1

        except Exception as e: continue
    logging.info(f"Plotted {count} Pressure Centers.")

def fetch_and_plot_forecast_fronts(ax, day_offset=1):
    """
    Fetches WPC Forecast Fronts (Day 1, 2, or 3).
    """
    logging.info(f"Fetching WPC Forecast Fronts (Day {day_offset})...")
    
    # --- CORRECT LAYER LOGIC ---
    # Day 1: Fronts=1, Troughs=2
    # Day 2: Fronts=4, Troughs=5
    # Day 3: Fronts=7, Troughs=8
    start_layer = ((day_offset - 1) * 3) + 1
    layers_to_scan = [start_layer, start_layer + 1]

    base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
    all_gdfs = []
    
    for layer_id in layers_to_scan:
        try:
            query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
            r = requests.get(query_url, timeout=5)
            if r.status_code == 200:
                data = r.json()
                if 'features' in data and data['features']:
                    gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                    if not gdf_layer.empty:
                        if gdf_layer.crs is None: gdf_layer.set_crs("EPSG:4326", allow_override=True)
                        all_gdfs.append(gdf_layer)
        except Exception: continue

    if not all_gdfs: return

    full_gdf = pd.concat(all_gdfs, ignore_index=True)
    
    # Clip to Map
    xmin, xmax, ymin, ymax = MAP_EXTENT
    bbox_poly = Polygon([(xmin-10, ymin-10), (xmin-10, ymax+10), 
                         (xmax+10, ymax+10), (xmax+10, ymin-10)])
    gdf_clipped = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
    
    if gdf_clipped.empty: return
    
    def get_style(feature_type):
        ft = str(feature_type).upper()
        base = {'zorder': 15} # Match ga_wx zorder
        if 'COLD' in ft: return {**base, 'color': 'blue', 'lw': 2.5, 'path_effects': [ColdFront(size=6, spacing=1.0)]}
        elif 'WARM' in ft: return {**base, 'color': 'red', 'lw': 2.5, 'path_effects': [WarmFront(size=6, spacing=1.0)]}
        elif 'STAT' in ft: return {**base, 'color': 'red', 'lw': 2.5, 'path_effects': [StationaryFront(size=6, spacing=1.0)]}
        elif 'OCCL' in ft: return {**base, 'color': 'purple', 'lw': 2.5, 'path_effects': [OccludedFront(size=6, spacing=1.0)]}
        elif 'TROF' in ft or 'TROUGH' in ft: return {**base, 'color': '#FF8C00', 'lw': 2.0, 'linestyle': '--', 'dashes': (5, 5)}
        elif 'DRY' in ft: return {**base, 'color': 'brown', 'lw': 2.0, 'linestyle': '-', 'dashes': (5, 5)}
        return None

    for _, row in gdf_clipped.iterrows():
        row_text = str(row.to_dict()).upper()
        ftype = "UNKNOWN"
        if "COLD" in row_text: ftype = "COLD"
        elif "WARM" in row_text: ftype = "WARM"
        elif "STATIONARY" in row_text: ftype = "STATIONARY"
        elif "OCCLUDED" in row_text: ftype = "OCCLUDED"
        elif "TROUGH" in row_text or "TROF" in row_text: ftype = "TROUGH"
        elif "DRY" in row_text: ftype = "DRY"
        
        style = get_style(ftype)
        if style:
            if row.geometry.geom_type == 'LineString': geoms = [row.geometry]
            elif row.geometry.geom_type == 'MultiLineString': geoms = row.geometry.geoms
            else: continue
            for line in geoms:
                x, y = line.xy
                ax.plot(x, y, transform=ccrs.PlateCarree(), **style)

def fetch_and_plot_gdot_urban_areas(ax):
    # GDOT "Adjusted Urban Areas" is a Georgia-DOT-only feed; skip it on the
    # California map so no Georgia urban footprints tint the panhandle border.
    return
    cache_filename = "gdot_urban_areas_production.pkl"
    source_label = "GDOT Urban Areas"
    
    cached_features = load_pickle_cache(cache_filename, 2592000)
    
    if cached_features:
        logging.info(f"Using cached {source_label}.")
        features = cached_features
        log_status(source_label, hit=True)
    else:
        logging.info(f"Fetching live {source_label} from production server...")
        base_url = "https://rnhp.dot.ga.gov/hosting/rest/services/TPro/AdjustUrbanArea/MapServer/0/query"
        params = {'where': '1=1', 'outFields': 'NAME10', 'f': 'geojson', 'outSR': '4326'}
        
        try:
            r = requests.get(base_url, params=params, timeout=25)
            if r.status_code == 200:
                try:
                    features = r.json().get('features', [])
                except ValueError:
                    logging.warning(f"{source_label}: Server returned invalid JSON (HTML). Skipping.")
                    log_status(source_label, hit=False, success=False)
                    return
                
                if features:
                    save_pickle_cache(cache_filename, features)
                    log_status(source_label, hit=False, success=True)
                else:
                    return
            else:
                return
        except Exception:
            return

    face_color = '#111111'
    alpha_val = 0.35
    z_order = 0.6           
    
    count = 0
    for feat in features:
        geom = feat.get('geometry')
        if not geom: continue
        
        poly_type = geom.get('type')
        coords = geom.get('coordinates')
        polys = [coords] if poly_type == 'Polygon' else coords
            
        for poly_coords in polys:
            try:
                ring = poly_coords[0]
                poly_patch = mpatches.Polygon(ring, closed=True, transform=ccrs.PlateCarree(),
                                              facecolor=face_color, edgecolor='none', 
                                              alpha=alpha_val, zorder=z_order, gid=fb_statekey.URBAN_GID)
                ax.add_patch(poly_patch)
                count += 1
            except Exception: continue
            
    logging.info(f"Successfully plotted {count} production {source_label} segments.")

_CA_POLYGON_CACHE = [None]


def get_california_polygon():
    """California's state boundary as a shapely (Multi)Polygon in lon/lat (Natural
    Earth 10m admin-1), cached for the process. Used for the 'spotlight' veil."""
    if _CA_POLYGON_CACHE[0] is not None:
        return _CA_POLYGON_CACHE[0]
    poly = None
    try:
        shp = shpreader.natural_earth(resolution='10m', category='cultural',
                                      name='admin_1_states_provinces_lakes')
        geoms = []
        for rec in shpreader.Reader(shp).records():
            a = rec.attributes
            if a.get('iso_3166_2') == 'US-CA' or \
               (a.get('name') == 'California' and a.get('admin') == 'United States of America'):
                geoms.append(rec.geometry)
        if geoms:
            poly = unary_union(geoms)
    except Exception as e:
        logging.warning(f"Could not load California boundary: {e}")
    _CA_POLYGON_CACHE[0] = poly
    return poly


def add_non_ca_veil(ax, extent, clip_patch=None, facecolor=FIG_BG_COLOR,
                    alpha=0.45, zorder=6.5):
    """Gray 'spotlight' veil over everything OUTSIDE California so AL reads bright
    while the neighboring states (and forecast data over them) dim toward the
    background. Sits above the areal data but below the station cards / legends.
    No-op if the GA polygon can't load."""
    al_poly = get_california_polygon()
    if al_poly is None:
        return
    try:
        from shapely.geometry import box
        rect = box(extent[0], extent[2], extent[1], extent[3])
        veil = rect.difference(al_poly)
        if veil.is_empty:
            return
        feat = ax.add_geometries([veil], ccrs.PlateCarree(), facecolor=facecolor,
                                 edgecolor='none', alpha=alpha, zorder=zorder)
        if clip_patch:
            try:
                feat.set_clip_path(clip_patch)
            except Exception:
                pass
    except Exception as e:
        logging.warning(f"Non-GA veil failed: {e}")


def plot_forecast_map(title, forecast_data_dict, nam_overlays, radar_time_str, filename, target_dt=None):
    logging.info(f"Generating map: {title}...")
    warnings.filterwarnings("ignore")
    
    GLOW_CITIES = ["Los Angeles", "San Francisco", "San Diego", "Sacramento", "San Jose", "Fresno"]
    
    ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
    CONDITION_TO_FILENAME = {
        'Sunny': 'sunny@2x.png', 'Clear': 'clear@2x.png', 'Moonlight': 'clearn@2x.png',
        'mostly_sunny': 'fair@2x.png', 'Mostly Sunny': 'fair@2x.png',
        'Partly Cloudy (Sun)': 'pcloudy@2x.png', 'Partly Cloudy (Moon)': 'pcloudyn@2x.png',
        'Cloudy': 'cloudy@2x.png', 'Overcast': 'cloudy@2x.png', 'Overcast Night': 'cloudy@2x.png',
        'Rain': 'rain@2x.png', 'Heavy Rain': 'showers@2x.png', 
        'Storms': 'tstorm@2x.png', 'Severe Storms': 'tstormn@2x.png',
        'Hail': 'sleet@2x.png', 'Fog': 'fog@2x.png', 'Snow': 'snow@2x.png',
        'Wintry Mix': 'wintrymix@2x.png', 'Ice Pellets': 'sleet@2x.png',
        'Freezing Rain': 'freezingrain@2x.png', 'Tornado': 'tstorm@2x.png' 
    }
    loaded_icon_cache = {}
    
    # landscape canvas sized to hug the drawn map (CA extent is wide —
    # on the old square canvas ~1/3 of the width was dead #333 background).
    # The canvas buys the key band up front: the keys live UNDER the map now
    # (see fb_statekey), and their room is paid for in figure height so the map
    # keeps every inch it had.
    _fig_in, _map_rect = fb_statekey.plate((15.0, 15.35), (0.095, 0.06, 0.83, 0.74),
                                           fb_statekey.FCST_ROWS, extent=MAP_EXTENT)
    fig = plt.figure(figsize=_fig_in, facecolor=FIG_BG_COLOR)
    text_outline = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]
    model_src = nam_overlays.get('source', 'Model') if nam_overlays else "Model"
    
    draw_broadcast_header(fig, title.upper(), f"VALID: {radar_time_str} | SOURCE: {model_src}", "FORECAST")
    
    # Slot sized so the equal-aspect drawn map fills it exactly — see ca_wx.py.
    map_x, map_y, map_w, map_h = _map_rect
    ax = fig.add_axes([map_x, map_y, map_w, map_h], projection=ccrs.PlateCarree())
    ax.set_extent(MAP_EXTENT, crs=ccrs.PlateCarree())

    clip_patch = None
    try:
        shp = shpreader.natural_earth('50m', 'cultural', 'admin_1_states_provinces')
        geoms = [r.geometry for r in shpreader.Reader(shp).records() if r.attributes['name'] in ['California', 'North Carolina', 'Georgia']]
        if geoms:
            path = Path.make_compound_path(*shapely_to_path(unary_union(geoms).intersection(Polygon([(MAP_EXTENT[0], MAP_EXTENT[2]), (MAP_EXTENT[0], MAP_EXTENT[3]), (MAP_EXTENT[1], MAP_EXTENT[3]), (MAP_EXTENT[1], MAP_EXTENT[2])]))))
            clip_patch = PathPatch(path, transform=ccrs.PlateCarree(), facecolor='none', edgecolor='none')
            ax.add_patch(clip_patch)
    except: pass

    def safe_clip(artist):
        if not clip_patch: return
        try: artist.set_clip_path(clip_patch)
        except: 
            try: 
                for c in artist.collections: c.set_clip_path(clip_patch)
            except: pass

    ax.add_feature(cfeature.OCEAN, zorder=0, facecolor=OCEAN_COLOR)
    ax.add_feature(cfeature.LAND, zorder=0, facecolor=LAND_COLOR, alpha=0.0, edgecolor='none')
    fetch_and_plot_topography(ax, MAP_EXTENT)
    add_rivers_and_lakes(ax, MAP_EXTENT)
    fetch_and_plot_gdot_urban_areas(ax)

    color_stops = [
        (-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"), (-20, "#4180BB"), 
        (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"), (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"), 
        (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"), (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), 
        (60, "#FFD700"), (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"), (85, "#DC143C"), (90, "#B22222"), 
        (95, "#8B0000"), (100, "#A52A2A"), (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"), (125, "#FFDDC1"), (130, "#FFFFFF")
    ]
    stop_vals = [x[0] for x in color_stops]
    temp_cmap = mcolors.LinearSegmentedColormap.from_list('custom', [((v - min(stop_vals))/(max(stop_vals)-min(stop_vals)), c) for v, c in color_stops])
    temp_norm = Normalize(min(stop_vals), max(stop_vals))

    rain_cmap = RAIN_DBZ_CMAP
    
    if nam_overlays:
        if nam_overlays.get('clouds') is not None:
            cld = nam_overlays['clouds'].squeeze()
            try: x, y = cld.longitude, cld.latitude
            except: x, y = cld.x, cld.y
            safe_clip(ax.contourf(x, y, cld, levels=np.arange(10, 101, 10), cmap='gray', alpha=0.3, zorder=1.1, transform=ccrs.PlateCarree()))

        if nam_overlays.get('refl') is not None:
            refl = nam_overlays['refl'].squeeze()
            try: lons, lats = refl.longitude, refl.latitude
            except: lons, lats = refl.x, refl.y
            refl_vals = np.where(gaussian_filter(np.nan_to_num(refl.values), sigma=1.5) < 5, np.nan, gaussian_filter(np.nan_to_num(refl.values), sigma=1.5))
            safe_clip(ax.contourf(lons, lats, refl_vals, levels=np.arange(5, 80, 5), cmap=rain_cmap, alpha=0.6, zorder=2.0, transform=ccrs.PlateCarree(), extend='max'))

        # (MSLP isobar contours removed -- the field still feeds the H/L pressure centers.)

    if forecast_data_dict.get('temp') is not None:
        t_data = forecast_data_dict['temp'].squeeze()
        sfc_crs = t_data.metpy.cartopy_crs
        
        # Fill NaN holes (NDFD has no data over tidal water/marsh) with nearest
        # valid neighbor so contourf doesn't blank the cells; the land clip_patch
        # trims the filled grid back to shore.
        t_vals = t_data.values
        nan_mask = np.isnan(t_vals)
        if nan_mask.any() and (~nan_mask).any():
            from scipy.ndimage import distance_transform_edt
            nn_idx = distance_transform_edt(nan_mask, return_distances=False, return_indices=True)
            t_data = t_data.copy(data=t_vals[tuple(nn_idx)])

        # A 2 degF band interval over this field meant dozens of stacked
        # semi-transparent polygons; every shared band edge composited
        # twice and read as a thin darker seam, so the fill came out a mat
        # of squiggles instead of a gradient (neither antialiased=False nor
        # edgecolor='face' helps -- the seam IS the overlap). One gouraud
        # mesh paints the same cmap/norm as a continuous field: no band
        # polygons, so no seams.
        cf = ax.pcolormesh(t_data.x, t_data.y, t_data, cmap=temp_cmap, norm=temp_norm,
                           shading='gouraud', alpha=0.50, zorder=1.5, transform=sfc_crs)
        safe_clip(cf)
        
        temp_lines = ax.contour(t_data.x, t_data.y, t_data, levels=np.arange(-100, 130, 10), 
                                colors='white', linewidths=0.5, alpha=0.75, zorder=1.55, transform=sfc_crs)
        safe_clip(temp_lines)
        
        t_labels = ax.clabel(temp_lines, inline=True, fmt='%d', fontsize=10, colors='white', use_clabeltext=True, zorder=1.6)
        for l in t_labels: l.set_path_effects(text_outline)

    ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
    ax.add_feature(cfeature.STATES, edgecolor=STATE_BORDER_COLOR, linewidth=1.5, zorder=4)
    try: ax.add_feature(USCOUNTIES.with_scale('20m'), edgecolor=COUNTY_BORDER_COLOR, linewidth=0.8, linestyle='-.', zorder=2.5, alpha=0.8).set_clip_path(clip_patch)
    except: fb_softfail.note_current('county boundaries')
    try:
        # The road net has to be the SAME geometry draw_interstate_shields
        # marks, or the two disagree. Natural Earth's 10m net is Interstates
        # plus a scattering of arterials -- it does not carry the US routes,
        # so every US shield this map placed off the TIGER index was landing
        # on blank ground. draw_road_net draws the per-state TIGER
        # primary+secondary tier where that state's file is installed, and
        # falls back to the same Natural Earth roads where one isn't.
        import fb_shields as _fb_shields
        _fb_shields.draw_road_net(ax, MAP_EXTENT, MAJOR_ROAD_COLOR,
                                  SECONDARY_ROAD_COLOR, zorder=3,
                                  major_lw=0.5, secondary_lw=0.5,
                                  clip_patch=clip_patch, casing_extra=0.5)
    except Exception:
        pass
    draw_interstate_shields(ax)
    
    wpc_day_offset = determine_wpc_day_offset(target_dt)
    _hl_before = artist_snapshot(ax)
    fetch_and_plot_forecast_pressure(ax, model_data=nam_overlays, day_offset=wpc_day_offset)
    # Same national-product problem as the analysis charts, and worse here:
    # WPC's forecast centres are day-resolution, so a state frame on day 2 or 3
    # very often has none of its own -- and the ones it does stamp are clamped
    # to the frame edge from up to 15 degrees away. Ask whether one landed ON
    # THIS MAP, not whether the fetch drew anything.
    if not added_in_frame(ax, _hl_before, MAP_EXTENT) and nam_overlays:
        mark_pressure_centers_from_da(ax, nam_overlays.get('mslp'),
                                      extent=MAP_EXTENT)
    fetch_and_plot_forecast_fronts(ax, day_offset=wpc_day_offset)

    pos = ax.get_position()

    # (Satellite / IR grayscale colorbar removed per request.)

    rain_cmap = RAIN_DBZ_CMAP
    fzra_cmap = mcolors.LinearSegmentedColormap.from_list("fzra", ['#FFC0CB', '#FF69B4', '#FF1493', '#C71585', '#8B0000'])
    ice_cmap  = mcolors.LinearSegmentedColormap.from_list("ice", ['#E6E6FA', '#D8BFD8', '#BA55D3', '#9400D3', '#4B0082'])
    snow_cmap = mcolors.LinearSegmentedColormap.from_list("snow_map", ['#F0FFFF', '#E0FFFF', '#00BFFF', '#1E90FF', '#0000FF', '#00008B'])

    _wf = fig.get_size_inches()[1] / fig.get_size_inches()[0]   # keep bar inch-width on the narrowed canvas
    total_h = pos.height; gap = 0.01; bar_h = (total_h - (3 * gap)) / 4; bar_x = 0.02 * _wf; bar_w = 0.015 * _wf                
    def add_stacked_cbar(index, cmap_in, norm_in, label):
        y_pos = pos.y0 + (index * (bar_h + gap))
        cax = fig.add_axes([bar_x, y_pos, bar_w, bar_h])
        cb = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap_in, norm=norm_in), cax=cax, orientation='vertical', extend='max')
        cb.set_label(label, fontsize=8, color='#00BFFF', fontweight='bold', path_effects=text_outline)
        cax.yaxis.set_tick_params(color='white', labelcolor='white', labelsize=7)
        for l in cax.yaxis.get_ticklabels(): l.set_path_effects(text_outline)
    add_stacked_cbar(0, rain_cmap, Normalize(5,80), 'Rain')
    add_stacked_cbar(1, fzra_cmap, Normalize(10,60), 'Frz Rain')
    add_stacked_cbar(2, ice_cmap,  Normalize(10,60), 'Ice/Sleet')
    add_stacked_cbar(3, snow_cmap, Normalize(5,50), 'Snow')

    right_x = pos.x1 + 0.01
    cax_temp = fig.add_axes([right_x, pos.y0, 0.02 * _wf, pos.height])
    cbar = fig.colorbar(plt.cm.ScalarMappable(cmap=temp_cmap, norm=temp_norm), cax=cax_temp, orientation='vertical', extend='both')
    cbar.set_label('Temperature (°F)', fontsize=10, fontweight='bold', color='#00BFFF', path_effects=text_outline)
    cbar.set_ticks(np.arange(-100, 131, 10))
    cbar.ax.yaxis.set_tick_params(color='white', labelcolor='white')
    for l in cbar.ax.get_yticklabels(): l.set_path_effects(text_outline); l.set_color('white'); l.set_fontsize(9)

    def get_text_props(color_hex, fsize=10, is_bold=True):
        # Compact sizing so the town cards stay small and fit without colliding.
        return dict(
            color='black', fontsize=fsize, fontweight='bold' if is_bold else 'normal',
            path_effects=[
                pe.withStroke(linewidth=2.0, foreground=color_hex), pe.Normal()
            ],
            # Opaque fill + a soft drop shadow: the chip lifts off radar fill
            # and terrain on its own, so the card needs no backing panel (a
            # panel would just add a second outline around these rims).
            bbox=dict(boxstyle="round,pad=0.22,rounding_size=0.2", facecolor='white',
                      edgecolor=color_hex, linewidth=1.8, alpha=1.0,
                      path_effects=[pe.SimplePatchShadow(offset=(1.6, -1.6), shadow_rgbFace='black', alpha=0.55), pe.Normal()])
        )

    props_temp = get_text_props('#FF0000', 11)
    props_pop  = get_text_props('#1E90FF', 9.5)
    props_wind = get_text_props('goldenrod', 9.5)
    props_cond = get_text_props('#555555', 9.5, is_bold=False)
    props_footer = dict(
        color='white', fontsize=9, fontweight='bold',
        path_effects=[pe.withStroke(linewidth=2.0, foreground='black'), pe.Normal()],
        bbox=dict(boxstyle="round,pad=0.22,rounding_size=0.8", facecolor='#555555', edgecolor='none', alpha=0.9)
    )

    # Gray 'spotlight' veil: dim everything outside AL so California pops. Above the
    # forecast data, below the station cards/labels/legends (higher zorder).
    add_non_ca_veil(ax, MAP_EXTENT)

    if forecast_data_dict.get('temp') is not None:
        t_da = forecast_data_dict['temp'].squeeze()
        data_crs = t_da.metpy.cartopy_crs
        
        # Deterministic sat.py-style card slots: a pure function of the
        # static city geometry and the frame, so each card lands in the
        # same place on every run. No corner is reserved any more -- the keys
        # moved off the map into the band beneath it (fb_statekey).
        _card_slots = plan_card_slots(
            {c: tuple(ld['pos']) for c, ld in CITIES.items()},
            MAP_EXTENT, ax=ax, card_pt=(135.0, 80.0), gap_pt=12.0,
            priority=GLOW_CITIES,
        )

        # A missing wind grid fails EVERY city's barb. Keep the first failure and
        # record it once after the loop: one lost field is one lost layer, and
        # a ledger entry per city made the exit census read '17 layers lost'.
        _barbs_lost = None
        for city, layout_data in CITIES.items():
            lon, lat = layout_data['pos']
            if not (MAP_EXTENT[0]-0.5 < lon < MAP_EXTENT[1]+0.5 and MAP_EXTENT[2]-0.5 < lat < MAP_EXTENT[3]+0.5): 
                continue
            
            try:
                pt_x, pt_y = data_crs.transform_point(lon, lat, ccrs.PlateCarree())
                xi = (np.abs(t_da.x - pt_x)).argmin().item()
                yi = (np.abs(t_da.y - pt_y)).argmin().item()
            except: continue

            def get_val(k): 
                if forecast_data_dict.get(k) is not None: 
                    return forecast_data_dict[k].isel(y=yi, x=xi).item()
                return None
            
            t = get_val('temp')
            pop = get_val('pop')
            w_spd = get_val('wind_spd')
            w_dir = get_val('wind_dir')
            sky = get_val('sky')
            dew = get_val('dew')
            
            
            f_cat = calculate_flight_category(sky, pop)
            cat_color = FLIGHT_CATEGORY_COLORS.get(f_cat, "white")
            circle = ax.scatter(lon, lat, facecolor=cat_color, edgecolor='black', s=175, lw=1.5, zorder=20, transform=ccrs.PlateCarree())
            safe_clip(circle)
            
            try:
                u, v = wind_components(w_spd * units.knots, w_dir * units.degrees)
                safe_clip(ax.barbs(lon, lat, u.m, v.m, length=7, pivot='tip', zorder=21, color='#3500C7', linewidth=2.0, transform=ccrs.PlateCarree()))
            except:
                if _barbs_lost is None:
                    _barbs_lost = _sys.exc_info()[1]
            

            if city in GLOW_CITIES:
                name_props = dict(color='white', fontsize=10, fontweight='bold', path_effects=[pe.SimplePatchShadow(offset=(1.5, -1.5), shadow_rgbFace='black', alpha=0.5), pe.withStroke(linewidth=4, foreground="#FF0044", alpha=0.8), pe.withStroke(linewidth=1.2, foreground='black'), pe.Normal()], bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", facecolor='black', edgecolor='#FF0044', linewidth=2.0, alpha=1.0))
            else:
                name_props = dict(color='white', fontsize=10, fontweight='bold', path_effects=[pe.SimplePatchShadow(offset=(1.2, -1.2), shadow_rgbFace='black', alpha=0.5), pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()], bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", facecolor='black', edgecolor='none', linewidth=0, alpha=1.0))
            
            name_box = TextArea(city.upper(), textprops=name_props)
            temp_box = TextArea(f" {t:.0f}° " if t is not None else " M ", textprops=props_temp)
            pop_box  = TextArea(f" P:{pop:.0f}% " if pop is not None else " P:M ", textprops=props_pop)
            
            w_str = f" {wind_dir_to_str(w_dir)} {int(w_spd)}kt " if w_spd is not None and not pd.isna(w_spd) else " W M "
            wind_box = TextArea(w_str, textprops=props_wind)
            
            cond_key = get_forecast_icon_key(sky, pop, t, is_day="High" in title)
            cond_box = TextArea(f" {cond_key.replace('Mostly','Msly').replace('Partly','Ptly')} ", textprops=props_cond)

            # --- ICONS & PACKING ---
            icon_filename = CONDITION_TO_FILENAME.get(cond_key)
            icon_element = None
            
            if icon_filename:
                icon_path = os.path.join(ICON_DIR, icon_filename)
                if os.path.exists(icon_path):
                    if icon_path not in loaded_icon_cache:
                        try:
                            img_arr = plt.imread(icon_path)
                            glow_arr = apply_glow_effect(img_arr, glow_color=(255, 255, 255, 140), blur_radius=8)
                            loaded_icon_cache[icon_path] = glow_arr
                        except Exception as e:
                            logging.warning(f"Could not load icon {icon_path}: {e}")
                    
                    if icon_path in loaded_icon_cache:
                        icon_element = OffsetImage(loaded_icon_cache[icon_path], zoom=0.19)

            col_left = VPacker(children=[temp_box, cond_box], align="center", pad=1, sep=8)
            col_right = VPacker(children=[pop_box, wind_box], align="center", pad=1, sep=8)

            if icon_element is not None:
                grid_packer = HPacker(children=[col_left, icon_element, col_right], align="center", pad=1, sep=6)
            else:
                grid_packer = HPacker(children=[col_left, col_right], align="center", pad=1, sep=10)

            fl_lbl, fl_v = calculate_feels_like(t, dew, w_spd)
            if fl_lbl:
                footer_box = TextArea(f" {fl_lbl} {fl_v}° ", textprops=props_footer)
                data_assembly = VPacker(children=[grid_packer, footer_box], align="center", pad=1, sep=7)
            else:
                data_assembly = grid_packer

            master_packer = VPacker(children=[name_box, data_assembly], align="center", pad=0, sep=7)

            # Deterministic slot: the card hugs its own station dot, direction
            # chosen once from static geometry (see city_cards.plan_card_slots).
            grid_ab = make_card_annotation(master_packer, (lon, lat),
                                           _card_slots.get(city), zorder=26)
            ax.add_artist(grid_ab)
        if _barbs_lost is not None:
            fb_softfail.note('wind barbs (forecast map)', _barbs_lost)

    # --- KEYS: mirror ca_wx.py's layout -- both keys ride in the band
    #     under the map (fb_statekey) rather than on it, so no card can
    #     ever sit under one.
    legend_handles = [mlines.Line2D([], [], color='black', marker='o', mfc='white', mec='red', mew=2.0, ms=8, ls='None', label='Temperature'), mlines.Line2D([], [], color='black', marker='o', mfc='white', mec='#1E90FF', mew=2.0, ms=8, ls='None', label='Precip %'), mlines.Line2D([], [], color='blue', lw=2.5, label='Cold Front', path_effects=[ColdFront(size=6, spacing=1.0)]), mlines.Line2D([], [], color='red', lw=2.5, label='Warm Front', path_effects=[WarmFront(size=6, spacing=1.0)]), fb_statekey.urban_area_handle(ax)]
    # No urban footprint on this map (every state but Georgia today), no swatch.
    legend_handles = [h for h in legend_handles if h is not None]
    flight_handles = [mlines.Line2D([], [], color=c, marker='o', ls='None', ms=10, mec='black', mfc=c, label=l) for l, c in [('VFR (Clear)', '#00FF00'), ('MVFR (Marginal)', '#0000FF'), ('IFR (Low Clouds/Vis)', '#FF0000'), ('LIFR (Very Low)', '#FF00FF')]]

    flight_handles.append(mlines.Line2D([], [], color='black', marker='>', ls='None', ms=10, mec='black', mfc='black', label='Wind Direction'))

    # Both keys are PLATE furniture now, not map furniture: a strip under the
    # frame, map-wide, entries laid across it (see fb_statekey). The room was
    # bought from the canvas at figure creation, so the map lost nothing.
    fb_statekey.draw_key_bands(fig, ax, [
        fb_statekey.KeySpec(legend_handles, title="Map Key",
                            rows=fb_statekey.FCST_ROWS[0], fontsize=10.5,
                            labelcolor=HEADER_ACCENT),
        fb_statekey.KeySpec(flight_handles, title="Station Flight Rules",
                            rows=fb_statekey.FCST_ROWS[1], fontsize=10,
                            labelcolor=HEADER_ACCENT),
    ], accent=HEADER_ACCENT)



    # FrostByte watermark: top-right (same as ca_wx.py) -- the keys moved off the
    # map into the band beneath it, so both bottom corners are free.
    if draw_map_watermark:
        draw_map_watermark(ax, corner='tr')
    # Quiet creator credit, bottom-right corner (same as the other GA maps).
    fig.text(0.99, 0.006, "created by: Evan J. Lane",
             ha='right', va='bottom', fontsize=8, color='#9AA0A6', zorder=50)
    buf = io.BytesIO()
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(buf, format='png', dpi=300, facecolor=FIG_BG_COLOR)
    buf.seek(0); plt.close(fig)
    return buf

# --- EXECUTION BLOCK (Must be unindented to run!) ---
if __name__ == "__main__":
    try:
        logging.info("--- Starting Regional Forecast Map Gen (V70 - Hillshade & Aviation) ---")
        highs_data, lows_data, day_time, night_time = fetch_ndfd_data()
        
        radar_day_str = valid_time_label(day_time)
        radar_night_str = valid_time_label(night_time)
        
        nam_day, nam_night = None, None
        if highs_data and highs_data.get('temp') is not None:
            with concurrent.futures.ThreadPoolExecutor() as executor:
                f_day = executor.submit(fetch_model_data, day_time)
                f_night = executor.submit(fetch_model_data, night_time)
                nam_day = f_day.result()
                nam_night = f_night.result()
            
            ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
            try:
                SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
                PROJECT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..'))
            except: PROJECT_ROOT = os.getcwd()
            OUTPUT_DIR = fb_paths.output_dir()
            if not os.path.exists(OUTPUT_DIR): os.makedirs(OUTPUT_DIR)

            if highs_data.get('temp') is not None:
                # FIX: Removed the undefined hrrr_data argument
                buf = plot_forecast_map("Today's Highs", highs_data, nam_day, radar_day_str, "highs.png", target_dt=day_time)
                with open(os.path.join(OUTPUT_DIR, f"ca_forecast_highs_{ts}.png"), 'wb') as f: f.write(buf.getbuffer())
                _hi = os.path.join(os.path.dirname(OUTPUT_DIR), "ca_forecast_highs.png")
                with open(_hi, 'wb') as f: f.write(buf.getbuffer())
                print(f"✅ Saved: {_hi}", flush=True)
                logging.info("Highs map saved.")
                
            if lows_data.get('temp') is not None:
                # FIX: Removed the undefined hrrr_data argument
                buf = plot_forecast_map("Tonight's Lows", lows_data, nam_night, radar_night_str, "lows.png", target_dt=night_time)
                with open(os.path.join(OUTPUT_DIR, f"ca_forecast_lows_{ts}.png"), 'wb') as f: f.write(buf.getbuffer())
                _lo = os.path.join(os.path.dirname(OUTPUT_DIR), "ca_forecast_lows.png")
                with open(_lo, 'wb') as f: f.write(buf.getbuffer())
                logging.info("Lows map saved.")
        else:
            logging.error("NDFD Data Fetch failed. Maps not generated.")
            # No grids means no map; say so in the exit status (see below).
            raise SystemExit(1)
        logging.info("Done.")

    except KeyboardInterrupt:
        logging.info("Map generation canceled by user.")
        raise SystemExit(130)
    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}", exc_info=True)
        print(f"--- A CRITICAL UNEXPECTED ERROR OCCURRED ---")
        print(f"{e}")
        # Exit nonzero: the launcher reads 0 as "Completed successfully", and
        # the batch and rota lanes would log a map that was never drawn as a
        # clean run.
        raise SystemExit(1)