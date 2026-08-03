#!/usr/bin/env python
import logging
# -*- coding: utf-8 -*-
"""
Standalone California (AL) Weather Map Generator.

This script fetches METAR data, NWS alerts, GOES satellite,
and a NEXRAD radar image to generate a detailed weather map.

*** V27 Update: DUAL LEGEND FIX & FIRE SUPPORT ***
    - Fixed Matplotlib behavior where creating the Alert legend
      deleted the Static legend. Now both appear simultaneously.
    - Removed all "nanny filters" on alerts. If NWS issues it,
      it appears on the map and in the top-right legend.
    - Added specific color logic for 'Fire' and 'Red Flag' events.
"""
import warnings
# Silence coordinate and metadata warnings from Rasterio and Cartopy
warnings.filterwarnings("ignore", message=".*attribute type uint not understood.*")
warnings.filterwarnings("ignore", message=".*Dataset has no geotransform.*")
warnings.filterwarnings("ignore", category=UserWarning, module='cartopy')
warnings.filterwarnings("ignore", message=".*Non-standard reference date.*")
import matplotlib
import pandas as pd
from scipy import ndimage
matplotlib.use('Agg')
import re
import requests
import json
import numpy as np
import matplotlib.pyplot as plt
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from matplotlib.colors import BoundaryNorm, Normalize
import matplotlib.cm
import matplotlib.colors as mcolors
import io
from datetime import datetime, timezone, timedelta
from astral import LocationInfo
from astral.sun import sun
# --- V17: Added PaddedBox
from matplotlib.offsetbox import (
    OffsetImage, AnnotationBbox, HPacker, VPacker, TextArea, PaddedBox
)
import os
try:
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # repo root (parent of "state maps/")
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
# --- end FrostByte paths ---
import sys
import tempfile
import matplotlib.lines as mlines

# FrostByte in-map watermark helper lives at the project root; append (not
# insert) so same-named modules in this folder keep winning. Guarded so a
# missing module never takes a GA render down.
try:
    _fb_root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
    if _fb_root not in sys.path:
        sys.path.append(_fb_root)
    from fb_watermark import draw_map_watermark, draw_fig_watermark
except Exception:
    draw_map_watermark = draw_fig_watermark = None
import matplotlib.patches as mpatches
import asyncio 
import aiohttp 
import ssl        # certifi CA bundle for aiohttp (Windows system store is sparse)
import certifi
import matplotlib.patheffects as pe 
from scipy.interpolate import griddata 
from scipy.ndimage import gaussian_filter
from descartes import PolygonPatch 
from metpy.plots import USCOUNTIES
from mpl_toolkits.axes_grid1 import make_axes_locatable
from matplotlib.colors import LightSource
from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union
from matplotlib.path import Path
from matplotlib.patches import PathPatch
from cartopy.mpl.path import shapely_to_path
import matplotlib.patches as patches
import metpy.plots as mpplots
import gzip
import unlzw3
import rasterio # <-- *** For GeoTIFF ***
import geopandas as gpd # 
from shapely.geometry import LineString, Point # <--- Add this
from scipy.ndimage import generate_binary_structure, binary_dilation
import tarfile
import shutil
from metpy.plots import ColdFront, WarmFront, StationaryFront, OccludedFront
from PIL import Image, ImageFilter, ImageEnhance # <--- Add ImageFilter, ImageEnhance
try:
    from herbie import Herbie
    HERBIE_AVAILABLE = True
except ImportError:
    HERBIE_AVAILABLE = False
    logging.warning("Herbie not found. RRFS data will be unavailable.")
import time
import xarray as xr
from siphon.catalog import TDSCatalog
from xarray.backends import NetCDF4DataStore
from datetime import datetime as dt 
import metpy
from netCDF4 import num2date
from metpy.plots import ctables 
from siphon.radarserver import TDSCatalog as RadarCatalog
# --- NEW IMPORTS FOR CACHING ---
import pickle
import zipfile
from scipy.interpolate import NearestNDInterpolator

from smart_placement import resolve_label_placement, place_city_labels
from fb_legend import attach_legend   # single-draw legend attach

# LOCAL

# --- SCRIPT CONFIGURATION ---
logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# --- NEW: Weather Icon File List (From Image) ---
WEATHER_ICON_FILES = [
    "blowingsnow@2x.png", "clear@2x.png", "clearn@2x.png", "cloudy@2x.png",
    "drizzle@2x.png", "drizzlen@2x.png", "dust@2x.png", "dustn@2x.png",
    "fair@2x.png", "fairn@2x.png", "fdrizzle@2x.png", "fdrizzlen@2x.png",
    "flurries@2x.png", "flurriesn@2x.png", "fog@2x.png", "fogn@2x.png",
    "freezingrain@2x.png", "hazy@2x.png", "hazyn@2x.png", "mcloudy@2x.png",
    "mcloudyn@2x.png", "mcloudyr@2x.png", "mcloudyrn@2x.png", "mcloudys@2x.png",
    "mcloudysf@2x.png", "mcloudysfn@2x.png", "mcloudysn@2x.png", "mcloudyt@2x.png",
    "mcloudytn@2x.png", "na@2x.png", "pcloudy@2x.png", "pcloudyn@2x.png",
    "pcloudyr@2x.png", "pcloudyrn@2x.png", "pcloudys@2x.png", "pcloudysf@2x.png",
    "pcloudysfn@2x.png", "pcloudysn@2x.png", "pcloudyt@2x.png", "pcloudytn@2x.png",
    "rain@2x.png", "rainandsnow@2x.png", "rainn@2x.png", "raintosnow@2x.png",
    "raintosnown@2x.png", "showers@2x.png", "showersn@2x.png", "sleet@2x.png",
    "sleetn@2x.png", "sleetsnow@2x.png", "sleetsnown@2x.png", "smoke@2x.png",
    "smoken@2x.png", "snow@2x.png", "snowflurries@2x.png", "snown@2x.png",
    "snowshowers@2x.png", "snowshowersn@2x.png", "snowtorain@2x.png", "snowtorainn@2x.png",
    "sunny@2x.png", "sunnyn@2x.png", "tstorm@2x.png", "tstormn@2x.png",
    "wintrymix@2x.png", "wintrymixn@2x.png"
]

# --- CACHING CONFIGURATION ---
CACHE_DURATION_SECONDS = 3600  # 60 minutes
try:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:
    logging.warning("__file__ not defined. Using current working directory for cache.")
    SCRIPT_DIR = os.getcwd()
    
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "state_maps")
ALERT_CACHE_DURATION = 120  # 2 minutes for alerts

# Create cache directory if it doesn't exist
try:
    if not os.path.exists(CACHE_DIR):
        os.makedirs(CACHE_DIR)
        logging.info(f"Created cache directory: {CACHE_DIR}")
except Exception as e:
    logging.warning(f"Could not create cache directory: {e}. Caching will be disabled.")
    CACHE_DIR = None

# --- Caching Helper Functions ---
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

def save_json_cache(filename, data):
    """Saves data as a JSON file in the cache directory."""
    if not CACHE_DIR: return
    filepath = os.path.join(CACHE_DIR, filename)
    try:
        with open(filepath, 'w') as f:
            json.dump(data, f)
        logging.info(f"Saved JSON cache: {filename}")
    except Exception as e:
        logging.warning(f"Failed to save JSON cache to {filepath}: {e}")

def load_json_cache(filename, max_age_seconds):
    """Loads data from a JSON cache file if it's valid."""
    if not CACHE_DIR: return None
    filepath = os.path.join(CACHE_DIR, filename)
    if is_cache_valid(filepath, max_age_seconds):
        try:
            with open(filepath, 'r') as f:
                logging.info(f"Using cached JSON: {filename}")
                return json.load(f)
        except Exception as e:
            logging.warning(f"Failed to read JSON cache from {filepath}: {e}")
    return None

def save_pickle_cache(filename, data):
    """Saves data as a pickle file in the cache directory."""
    if not CACHE_DIR: return
    filepath = os.path.join(CACHE_DIR, filename)
    try:
        with open(filepath, 'wb') as f:
            pickle.dump(data, f)
        logging.info(f"Saved pickle cache: {filename}")
    except Exception as e:
        logging.warning(f"Failed to save pickle cache to {filepath}: {e}")

def load_pickle_cache(filename, max_age_seconds):
    """Loads data from a pickle cache file if it's valid."""
    if not CACHE_DIR: return None
    filepath = os.path.join(CACHE_DIR, filename)
    if is_cache_valid(filepath, max_age_seconds):
        try:
            with open(filepath, 'rb') as f:
                logging.info(f"Using cached pickle: {filename}")
                return pickle.load(f)
        except Exception as e:
            logging.warning(f"Failed to read pickle cache from {filepath}: {e}")
    return None

# --- STATUS DASHBOARD TRACKER ---
STATUS_TRACKER = {
    "Cache Hits": 0,
    "Cache Misses": 0,
    "Downloads": {
        "Successful": 0,
        "Failed": 0
    },
    "Data Sources": {}
}

def log_status(source_name, hit=False, success=True):
    """Updates the global tracker for the final dashboard report."""
    if hit:
        STATUS_TRACKER["Cache Hits"] += 1
    else:
        STATUS_TRACKER["Cache Misses"] += 1
        if success:
            STATUS_TRACKER["Downloads"]["Successful"] += 1
        else:
            STATUS_TRACKER["Downloads"]["Failed"] += 1
            
    # Track specific source activity
    if source_name not in STATUS_TRACKER["Data Sources"]:
        STATUS_TRACKER["Data Sources"][source_name] = {"Hits": 0, "Misses": 0}
    
    if hit:
        STATUS_TRACKER["Data Sources"][source_name]["Hits"] += 1
    else:
        STATUS_TRACKER["Data Sources"][source_name]["Misses"] += 1

# --- REPLACEMENT CODE ---
# We are skipping the old matplotlib icon generation because we use PNGs now.
WEATHER_ICONS = {}
logging.info("Skipped legacy icon generation (Using local PNG icons instead).")

# --- BROADCAST THEME CONFIGURATION ---
FIG_BG_COLOR = '#333333'       # Dark Gray background for the "TV Screen"
LAND_COLOR = '#E6E6E6'         # Very Light Gray (High Contrast)
OCEAN_COLOR = '#B0C4DE'        # Muted Blue-Gray
STATE_BORDER_COLOR = 'black'   # Sharp Black
COUNTY_BORDER_COLOR = "#00158D"# Medium Gray
MAJOR_ROAD_COLOR = '#8B0000'   # *** DARK RED (The signature look) ***
SECONDARY_ROAD_COLOR = "#6D3A00" # Lighter Red/Brown

# Text & Box Styles
FONT_FAMILY = 'DejaVu Sans'
# The "City Badge" style (Black box, White text, Square corners)
CITY_BADGE_STYLE = dict(boxstyle="square,pad=0.3", facecolor='black', 
                        edgecolor='none', alpha=1.0) 
# The "Data Box" style (White box, Cyan border, Square corners)
DATA_BOX_STYLE = dict(boxstyle="square,pad=0.4", facecolor='white', 
                      edgecolor='#00BFFF', linewidth=2, alpha=0.9)

# Header Colors
HEADER_MAIN_BG = 'white'
HEADER_SUB_BG = 'black'
HEADER_ACCENT = '#00BFFF' # Cyan/Blue (FrostByte GLASS_ACCENT)

# ---------------------------------------------------------------------------
# FROSTBYTE "BLUE-LINE" OUTLINE HELPERS
# Mirror the styling used in weather_maps.py (style_axes_blue_border /
# glassify_colorbar / outline_legend): give the map frame, every legend, and
# every colorbar a consistent FrostByte cyan (HEADER_ACCENT) rim.
# ---------------------------------------------------------------------------
def style_axes_blue_border(ax, accent=HEADER_ACCENT, lw=2.2):
    """Recolor an axes' frame to the FrostByte cyan accent. Works for plain
    Matplotlib axes and for Cartopy GeoAxes, which expose the frame as the
    'geo' spine on modern cartopy or as outline_patch on older versions.
    Ticks/labels are left untouched."""
    if ax is None:
        return
    try:
        for spine in ax.spines.values():
            spine.set_visible(True)
            spine.set_edgecolor(accent)
            spine.set_linewidth(lw)
    except Exception:
        pass
    op = getattr(ax, 'outline_patch', None)     # cartopy < 0.18 fallback
    if op is not None:
        try:
            op.set_edgecolor(accent)
            op.set_linewidth(lw)
        except Exception:
            pass


def glassify_colorbar(cb, accent=HEADER_ACCENT, lw=1.6):
    """Give a colorbar just the FrostByte cyan rim (matches weather_maps.py)."""
    try:
        cb.outline.set_edgecolor(accent)
        cb.outline.set_linewidth(lw)
    except Exception as e:
        logging.warning(f"glassify_colorbar failed: {e}")


def outline_legend(leg, accent=HEADER_ACCENT, lw=1.6):
    """Give a legend's frame the FrostByte cyan rim. Keeps the legend's existing
    facecolor/alpha and text styling so only the border is affected."""
    if leg is None:
        return leg
    try:
        fr = leg.get_frame()
        fr.set_edgecolor(accent)
        fr.set_linewidth(lw)
    except Exception as e:
        logging.warning(f"outline_legend failed: {e}")
    return leg

BBOX_STYLE = dict(boxstyle="round,pad=0.4", facecolor='white', alpha=0.85, edgecolor='black', linewidth=0.5)
FONT_SIZE_CITY = 11
FONT_SIZE_TEMP = 14
FONT_SIZE_DATA = 10
FONT_SIZE_WEATHER = 10
FONT_SIZE_ICAO = 6 
FONT_SIZE_TITLE = 20
FONT_SIZE_LEGEND = 10
ALERT_COLORS = {
    "Extreme": "#9900FF",
    "Severe": "#A50000",
    "Moderate": "#C08300",
    "Minor": "#4776F5",
    "Unknown": "#808080"
}
ALERT_ALPHA = 0.25

WINTER_ALERT_COLORS = {
    "Warning": "#DE03E6",
    "Watch": "#617DFA",
    "Advisory": "#7EFFFF",
}

TEMP_ALERT_COLORS = {
    "Freeze Warning": "#00008B",
    "Freeze Watch": "#1E90FF",
    "Frost Advisory": "#B0E0E0",
    "Cold Weather Advisory": "#4C94C0", # Light Blue
    "Wind Chill Advisory": "#87CEFA",   # Added as a fallback/synonym
}

def decide_alert_color(event, severity, headline="", description=""):
    """Map an NWS alert to its display color.

    Kept standalone (rather than inline in get_nws_alerts) so colors can be
    recomputed on every render -- including for alerts loaded from the JSON
    cache -- which means color tweaks take effect immediately instead of being
    frozen into alerts_ca_cache.json for up to an hour.
    """
    event = event or ""; headline = headline or ""; description = description or ""
    is_fire_event = ("Fire" in event or "Red Flag" in event
                     or "Fire Danger" in headline or "Fire Danger" in description)

    if event in ["Tornado Warning", "Hurricane Warning", "Tsunami Warning"]:
        return ALERT_COLORS["Extreme"]
    elif "Severe" in event or "Hurricane" in event:
        return ALERT_COLORS["Severe"]
    elif "Flood" in event or "Winter Storm" in event:
        if "Warning" in event:   return WINTER_ALERT_COLORS["Warning"]  if "Winter" in event else ALERT_COLORS["Moderate"]
        elif "Watch" in event:   return WINTER_ALERT_COLORS["Watch"]    if "Winter" in event else ALERT_COLORS["Moderate"]
        else:                    return WINTER_ALERT_COLORS["Advisory"] if "Winter" in event else ALERT_COLORS["Minor"]
    elif event in TEMP_ALERT_COLORS:
        return TEMP_ALERT_COLORS[event]
    elif is_fire_event:
        return ALERT_COLORS["Moderate"]
    elif "Heat" in event:                       # heat gets its own palette so Heat
        if "Warning" in event: return "#C71585" # Advisory no longer collides with
        elif "Watch" in event: return "#800000" # Flood Warning's gold (#C08300)
        else:                  return "#FF7F50" # Heat Advisory (coral)
    elif "Freezing Fog" in event: return "#008080"
    elif "Fog" in event:          return "#808080"
    else:
        return ALERT_COLORS.get(severity, ALERT_COLORS["Unknown"])
plt.rcParams['font.family'] = FONT_FAMILY

# --- NEW HELPER: Highway Shield Data ---
# --- UPDATED: Full Regional Interstate Data ---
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
    # The shield shape is complex, we use specific vertices to approximate it.
    
    # Common Widths
    left_x, right_x = 0.1, 0.9
    mid_x = 0.5
    
    # The "Horizon" line where Red meets Blue
    split_y = 0.65
    
    # Bottom Tip
    bottom_y = 0.05
    
    # Top Peak
    top_y = 0.95
    shoulder_y = 0.85 # Where the curve starts
    
    # --- A. Draw the Blue Body (Bottom) ---
    # Triangle-ish shape from the split line down to the tip
    blue_verts = [
        (left_x, split_y),
        (right_x, split_y),
        (right_x, 0.55), # Slight vertical drop before curving
        (mid_x, bottom_y), # The Tip
        (left_x, 0.55),
        (left_x, split_y)
    ]
    blue_body = mpatches.Polygon(blue_verts, closed=True, color='#003399', ec='none')
    ax.add_patch(blue_body)

    # --- B. Draw the Red Crown (Top) ---
    red_verts = [
        (left_x, split_y),
        (left_x, shoulder_y),
        (0.2, top_y), # Curve in
        (0.8, top_y), # Curve in
        (right_x, shoulder_y),
        (right_x, split_y),
        (left_x, split_y)
    ]
    red_crown = mpatches.Polygon(red_verts, closed=True, color='#CE2029', ec='none')
    ax.add_patch(red_crown)
    
    # --- C. Add the White Border ---
    # We re-trace the entire outer perimeter with a thick white line
    full_perimeter = [
        (left_x, split_y), (left_x, 0.55), (mid_x, bottom_y), # Left side down
        (right_x, 0.55), (right_x, split_y), # Right side up
        (right_x, shoulder_y), (0.8, top_y), (0.2, top_y), (left_x, shoulder_y), # Top curve
        (left_x, split_y) # Close
    ]
    border = mpatches.Polygon(full_perimeter, closed=True, fill=False, edgecolor='white', linewidth=4)
    ax.add_patch(border)
    
    # --- D. Add Gloss (Horizontal Hotdog Shine) ---
    # A semi-transparent white ellipse across the top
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
CITY_STAR_IN = 0.132                # the s=90 pt^2 star marker, across


def _deg_per_inch(ax, extent):
    """Degrees of map per drawn inch. PlateCarree holds a 1:1 aspect, so the scale
    is isotropic and set by whichever axis fills its side of the box first (the map
    is letterboxed in the other) -- hence the max()."""
    lon_min, lon_max, lat_min, lat_max = extent
    fig_w, fig_h = ax.figure.get_size_inches()
    pos = ax.get_position()
    return max((lon_max - lon_min) / max(fig_w * pos.width, 1e-6),
               (lat_max - lat_min) / max(fig_h * pos.height, 1e-6))


def _shield_avoid_boxes(ax, extent=None, points=None,
                        point_half_in=0.08):
    """(cx, cy, half_w, half_h) rectangles, in degrees, around the city NAME badges
    that _plot_reference_cities draws -- handed to draw_interstate_shields so a
    shield never stamps on a place name.

    Mirrors that function's geometry (see the placement cases below), plus a second
    box on the reference STAR. Each box is padded by HALF a shield because the placer
    tests the shield's CENTER -- without that pad a shield centered just past the
    badge's edge would still overlap it by its own half-width."""
    ext = extent if extent else MAP_EXTENT
    dpi_deg = _deg_per_inch(ax, ext)
    half_shield = 0.5 * (SHIELD_IMG_PX * SHIELD_ZOOM / 72.0)
    layouts = globals().get('CUSTOM_LAYOUTS', {})
    boxes = []
    for city_name, entry in CITIES.items():
        try:
            lat, lon = entry[0], entry[1]          # CITIES is (lat, lon, icao)
        except Exception:
            continue
        ha = layouts.get(city_name, {}).get('ha', 'left')
        w_deg = (len(city_name) * CITY_BADGE_W_PER_CHAR_IN + CITY_BADGE_PAD_IN) * dpi_deg
        # Where the badge actually lands, following _plot_reference_cities to the
        # letter: its anchor sits CITY_BADGE_DX_DEG RIGHT of the star when
        # ha='left' and LEFT of it otherwise, then the text reads outward from
        # that anchor -- rightward when left-aligned, leftward when right-aligned,
        # and STRADDLING it when centered. 'center' is the common case on SC and
        # FL, so getting it wrong misplaces most of the boxes on those maps.
        if ha == 'left':
            cx = lon + CITY_BADGE_DX_DEG + 0.5 * w_deg
        elif ha == 'right':
            cx = lon - CITY_BADGE_DX_DEG - 0.5 * w_deg
        else:                                       # 'center'
            cx = lon - CITY_BADGE_DX_DEG
        boxes.append((cx, lat,
                      0.5 * w_deg + half_shield * dpi_deg,
                      (0.5 * CITY_BADGE_H_IN + half_shield) * dpi_deg))
        # ...and the reference STAR itself, so a shield doesn't come to rest on
        # the very marker the badge is naming.
        star_half = (0.5 * CITY_STAR_IN + half_shield) * dpi_deg
        boxes.append((lon, lat, star_half, star_half))
    # Plotted point markers -- the mesonet / DOT temperature icons. The placer
    # runs BEFORE those are drawn, so the caller hands their coordinates in;
    # `point_half_in` is the icon's own half-size in inches (the glossy square
    # plus its scatter marker), and half a shield is added like everywhere else
    # because the placer tests the shield's CENTRE.
    if points:
        half = (point_half_in + half_shield) * dpi_deg
        for lon, lat in points:
            boxes.append((lon, lat, half, half))
    return boxes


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
    # Every stamped shield is hung off the axes so the city-card placer can
    # treat them as fixed obstacles -- the cards are laid out at the very end
    # of the map, long after this runs, and would otherwise settle on top of
    # a marker that has nowhere left to slide.
    stamped = []
    ax._fb_shield_artists = stamped

    for kind, route_label, clon, clat in fb_shields.place_shields(
            ext, sep, avoid_boxes=avoid_boxes, fallback_locs=INTERSTATE_LOCS):

        if fb_signs is None:                        # drawn-shield fallback
            stamped.append(ax.add_artist(
                AnnotationBbox(OffsetImage(legacy_img, zoom=SHIELD_ZOOM),
                               (clon, clat), frameon=False, pad=0.0,
                               zorder=zorder)))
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
        stamped.append(ax.add_artist(AnnotationBbox(
            OffsetImage(img, zoom=fb_signs.zoom_for_points(k_pts)),
            (clon, clat), frameon=False, pad=0.0, zorder=zorder)))
        # Number sized to the shield and dropped where the sign puts it; 3-digit
        # routes squeeze so the numerals still fit inside the shield.
        ax.text(clon, clat + meta['num_dy'] * h_deg, route_label,
                color=meta['num_color'], fontweight='bold',
                fontsize=k_pts * meta['num_frac'] * (0.72 if len(route_label) > 2 else 1.0),
                ha='center', va='center', transform=ccrs.PlateCarree(),
                zorder=zorder + 0.1,
                path_effects=[pe.withStroke(linewidth=1.0,
                                            foreground=meta['num_outline'])])
    return stamped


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

# Active WWA hazard categories, most-severe -> least. Each entry:
#   (predicate(event_str), short label for the mixed banner, solo banner text,
#    background color, text color).  List position == severity rank.
# A card's banner reflects the MIX of posted categories, colored by the most
# severe one; a single category keeps its dedicated solo text.
_HAZARD_CATEGORIES = [
    (lambda e: "Tornado" in e,                                                          "TORNADO",   "TORNADO WARNING",      "#CC0000", "white"),
    (lambda e: any(x in e for x in ("Hurricane", "Tropical", "Storm Surge", "Typhoon")), "TROPICAL", "TROPICAL ALERT",       "#00198B", "white"),
    (lambda e: "Severe Thunderstorm" in e,                                              "SVR STORM", "SEVERE WEATHER ALERT", "#FFEE00", "black"),
    (lambda e: "Flood" in e,                                                            "FLOOD",     "FLOOD ALERT",          "#00A24B", "white"),
    (lambda e: any(x in e for x in ("Winter Storm", "Ice Storm", "Blizzard", "Winter Weather", "Freezing Rain", "Sleet")), "WINTER", "WINTER STORM MODE", "#8C00FF", "white"),
    (lambda e: "Wind" in e,                                                             "WIND",      "HIGH WIND ALERT",      "#A56A00", "white"),
    (lambda e: "Heat" in e,                                                             "HEAT",      "EXTREME HEAT ALERT",   "#FF7B00", "white"),
    (lambda e: any(x in e for x in ("Fire", "Red Flag")),                               "FIRE WX",   "FIRE WEATHER ALERT",   "#C0651A", "white"),
    (lambda e: "Fog" in e,                                                              "FOG",       "DENSE FOG ADVISORY",   "#708090", "white"),
    (lambda e: any(x in e for x in ("Freeze", "Frost", "Cold")),                        "COLD",      "COLD / FREEZE ALERT",  "#1E5AA8", "white"),
]


def determine_headline(alerts, atlanta_temp=None):
    """Broadcast banner title + colors from the active WWA hazards.

    When several hazard TYPES are posted at once the banner reflects the MIX
    (e.g. "HEAT · FLOOD · WIND") instead of collapsing to whichever one ranks
    first, and is colored by the most severe active category. A single active
    category keeps its dedicated full-text banner. No hazards -> the cyan
    default (the WWA maps swap in their own "Watches · Warnings · Advisories"
    title on that signal).
    """
    default_title = "California - RTMA - Mesonet Surface Analysis"

    events = [a.get('event', '') for a in alerts]
    active = [i for i, c in enumerate(_HAZARD_CATEGORIES) if any(c[0](e) for e in events)]
    if not active and atlanta_temp and atlanta_temp > 95:
        active = [next(i for i, c in enumerate(_HAZARD_CATEGORIES) if c[1] == "HEAT")]

    if not active:
        return default_title, HEADER_ACCENT, "white"   # cyan default

    top = _HAZARD_CATEGORIES[active[0]]
    if len(active) == 1:
        return top[2], top[3], top[4]                   # solo banner

    # Multiple hazard types active -> list the mix, colored by the most severe.
    labels = [_HAZARD_CATEGORIES[i][1] for i in active]
    MAX_SHOWN = 4
    if len(labels) > MAX_SHOWN:
        text = " · ".join(labels[:MAX_SHOWN]) + f" +{len(labels) - MAX_SHOWN}"
    else:
        text = " · ".join(labels)
    return text, top[3], top[4]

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

    # 1b. FrostByte cyan (the DEFAULT title bar) — glossy "icy glass" look. A
    #     bright near-white highlight up top, the HEADER_ACCENT cyan through the
    #     body, a deep-cyan horizon line, then a reflective cyan bottom, so it
    #     reads as polished glass rather than a flat fill.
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
        # We clamp using min(1.0, ...) to prevent the WARNING
        c_top = colorsys.hsv_to_rgb(h, max(0, s-0.3), min(1.0, v*1.5))
        
        # Mid Upper: The base color
        c_mid_upper = rgb
        
        # Horizon: Darker and more saturated
        c_mid_lower = colorsys.hsv_to_rgb(h, min(1.0, s+0.1), v*0.7)
        
        # Bottom: Slight reflection (Clamped to avoid 1.03 warning)
        c_bot = colorsys.hsv_to_rgb(h, s, min(1.0, v*1.1))

    # --- Build the Gradient Array ---
    half_n = n_points // 2
    
    R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half_n),
                        np.linspace(c_mid_lower[0], c_bot[0], half_n)])
    G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half_n),
                        np.linspace(c_mid_lower[1], c_bot[1], half_n)])
    B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half_n),
                        np.linspace(c_mid_lower[2], c_bot[2], half_n)])
    
    # Stack into an image (1 pixel wide, N pixels tall)
    gradient = np.dstack((R, G, B))
    
    # *** HOTDOG STYLE FIX ***
    # We transpose axes (1, 0, 2) to turn it sideways.
    # It creates a Wide, Short image (N pixels wide, 1 pixel tall).
    # Matplotlib stretches this vertically to fill the bar, creating horizontal bands.
    gradient = np.transpose(gradient, (1, 0, 2))
    
    return gradient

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
    # beside the ring -- while its right edge stays flush with the banner.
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

    # Banner vertical span (sub-bar bottom -> title-bar top). The logo bezel is
    # sized/positioned against this so its rim sits flush with the banner.
    banner_bottom = sub_y                       # 0.88
    banner_top    = title_y + title_h           # 1.00
    banner_h      = banner_top - banner_bottom  # 0.12

    # --- 1. The Logo Wrapper (Bezel) ---
    # Matches the alert color, or Silver if default
    # Cyan bezel for the default (non-alert) banner; the alert color for an
    # active WWA banner.
    frame_color = (HEADER_ACCENT if title_bg_color in ('white', HEADER_MAIN_BG, HEADER_ACCENT)
                   else title_bg_color)

    # Bezel box: a square badge whose top & bottom line up exactly with the
    # banner, with its right edge butted against the banner's left edge (flush).
    logo_box_w = banner_h * wf                   # square in inches (wf corrects aspect)
    logo_box_x = header_x - logo_box_w           # right edge flush at banner left
    logo_box = [logo_box_x, banner_bottom, logo_box_w, banner_h]

    # Outer Bezel Box — pad=0 so the visible rim IS the box (no overhang above /
    # below the banner); a small rounding keeps the soft corners.
    logo_bg_rect = mpatches.FancyBboxPatch(
        (logo_box[0], logo_box[1]), logo_box[2], logo_box[3],
        boxstyle="round,pad=0,rounding_size=0.012",
        facecolor="black", edgecolor=frame_color, linewidth=3,
        transform=fig.transFigure, zorder=19, mutation_aspect=1.0
    )
    fig.add_artist(logo_bg_rect)

    # Logo Image (FrostByte emblem) — inset inside the bezel so the ICON itself
    # is noticeably smaller than the orange rim around it.
    icon_pad = 0.014                             # margin between rim and emblem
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
    # aspect='auto' is CRITICAL here to stretch the 1-pixel-tall gradient to fill the box
    ax_title.imshow(gloss_grad, aspect='auto', extent=[0, 1, 0, 1])

    # Top "Shine" Line (Horizontal)
    ax_title.plot([0, 1], [0.98, 0.98], color='white', alpha=0.6, linewidth=1, transform=ax_title.transAxes)

    # Title Text
    # If using dark alert colors (Red/Purple), make text White with Black outline
    # If using light alert colors (Yellow/White), make text Black with White outline
    # (The logic passed in usually handles this, but outlining ensures readability)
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
    # Top shine
    ax_sub.plot([0, 1], [0.95, 0.95], color='white', alpha=0.3, linewidth=0.5, transform=ax_sub.transAxes)

    # Sub Text
    fig.text(header_x + 0.02 * wf, sub_y + (sub_h/2), sub_title.upper(),
             color='white', fontsize=14, fontweight='bold', 
             ha='left', va='center', transform=fig.transFigure, zorder=12)

    # --- 4. Right Badge ("LIVE") ---
    badge_w = 0.07 * wf
    badge_x = 0.99 - badge_w
    badge_ax = fig.add_axes([badge_x, 0.89, badge_w, 0.04], zorder=13)
    badge_ax.set_axis_off()
    badge_gloss = create_aggressive_gloss(HEADER_ACCENT) # Blue gloss
    badge_ax.imshow(badge_gloss, aspect='auto', extent=[0, 1, 0, 1])

    fig.text(badge_x + badge_w / 2, 0.91, right_badge_text, color='white', fontsize=12, fontweight='bold',
             ha='center', va='center', transform=fig.transFigure, zorder=14)

# --- Configuration (GEORGIA) ---
MAP_EXTENT = [-125.00, -113.60, 32.10, 42.50] # [lon_min, lon_max, lat_min, lat_max]
# --- CITIES is now used to identify which stations to plot with full details ---
# === MODIFICATION: Moved Peachtree City from SILENT to CITIES ===
CITIES = {
    "Crescent City":    (41.7802, -124.2366, "KCEC"),  # NORTH COAST
    "Eureka":           (40.9781, -124.1086, "KACV"),  # REDWOOD COAST
    "Redding":          (40.5090, -122.2934, "KRDD"),  # SHASTA CASCADE
    "Sacramento":       (38.6954, -121.5908, "KSMF"),  # SACRAMENTO VALLEY
    "South Lake Tahoe": (38.8939, -119.9953, "KTVL"),  # SIERRA NEVADA
    "San Francisco":    (37.6189, -122.3750, "KSFO"),  # BAY AREA
    "San Jose":         (37.3626, -121.9291, "KSJC"),  # SOUTH BAY
    "Monterey":         (36.5870, -121.8429, "KMRY"),  # CENTRAL COAST
    "Fresno":           (36.7762, -119.7181, "KFAT"),  # SAN JOAQUIN VALLEY
    "Bishop":           (37.3731, -118.3636, "KBIH"),  # EASTERN SIERRA
    "Bakersfield":      (35.4336, -119.0568, "KBFL"),  # SOUTHERN SAN JOAQUIN
    "Santa Maria":      (34.8989, -120.4569, "KSMX"),  # CENTRAL COAST
    "Santa Barbara":    (34.4262, -119.8415, "KSBA"),  # SOUTH COAST
    "Los Angeles":      (33.9381, -118.3886, "KLAX"),  # LOS ANGELES BASIN
    "Palmdale":         (34.6294, -118.0847, "KPMD"),  # ANTELOPE VALLEY
    "Ontario":          (34.0560, -117.6012, "KONT"),  # INLAND EMPIRE
    "Daggett":          (34.8536, -116.7866, "KDAG"),  # MOJAVE DESERT
    "Palm Springs":     (33.8297, -116.5067, "KPSP"),  # COACHELLA VALLEY
    "San Diego":        (32.7336, -117.1831, "KSAN"),  # SAN DIEGO
    "Imperial":         (32.8342, -115.5786, "KIPL"),  # IMPERIAL VALLEY
    "Stockton":         (37.8942, -121.2383, "KSCK"),  # NORTHERN SAN JOAQUIN
    "Susanville":       (40.3757, -120.5727, "KSVE"),  # NORTHEAST PLATEAU
}

# --- SILENT STATIONS (Small Dot + ICAO Only) ---
SILENT_STATIONS = {
    # Border / pinning stations (out-of-state, framing the interpolation)
    "Brookings":     (42.0745, -124.2900, "KBOK"),  # OR
    "Medford":       (42.3742, -122.8735, "KMFR"),  # OR
    "Klamath Falls": (42.1561, -121.7331, "KLMT"),  # OR
    "Reno":          (39.4991, -119.7681, "KRNO"),  # NV
    "Lovelock":      (40.0664, -118.5656, "KLOL"),  # NV
    "Tonopah":       (38.0601, -117.0876, "KTPH"),  # NV
    "Las Vegas":     (36.0719, -115.1634, "KLAS"),  # NV
    "Bullhead City": (35.1573, -114.5595, "KIFP"),  # AZ
    "Yuma":          (32.6566, -114.6060, "KNYL"),  # AZ
}

# --- CITY LABEL LAYOUTS ---
# 'ha' is live (it decides which way the reference-city badge reads) and so
# is membership: a city absent from here draws no card at all. 'pos' is NOT
# read by anything -- cards are seeded on the station dot with an
# interior-biased alignment and then moved by the bounded placer. The values
# are kept because they are hand-tuned and would be the starting point if the
# anchor is ever wired back up; they do not affect the map today.
CUSTOM_LAYOUTS = {
    "Crescent City":    {'pos': (-124.90, 41.78), 'ha': 'center'},
    "Eureka":           {'pos': (-124.80, 40.75), 'ha': 'center'},
    "Redding":          {'pos': (-122.30, 41.15), 'ha': 'center'},
    "Sacramento":       {'pos': (-121.20, 39.30), 'ha': 'center'},
    "South Lake Tahoe": {'pos': (-119.30, 38.60), 'ha': 'center'},
    "San Francisco":    {'pos': (-123.15, 37.75), 'ha': 'center'},
    "San Jose":         {'pos': (-121.30, 37.15), 'ha': 'center'},
    "Monterey":         {'pos': (-122.55, 36.35), 'ha': 'center'},
    "Fresno":           {'pos': (-119.20, 37.25), 'ha': 'center'},
    "Bishop":           {'pos': (-117.70, 37.55), 'ha': 'center'},
    "Bakersfield":      {'pos': (-119.75, 35.25), 'ha': 'center'},
    "Santa Maria":      {'pos': (-121.20, 34.85), 'ha': 'center'},
    "Santa Barbara":    {'pos': (-120.35, 33.95), 'ha': 'center'},
    "Los Angeles":      {'pos': (-118.85, 33.45), 'ha': 'center'},
    "Palmdale":         {'pos': (-118.60, 34.95), 'ha': 'center'},
    "Ontario":          {'pos': (-117.10, 33.65), 'ha': 'center'},
    "Daggett":          {'pos': (-116.60, 35.50), 'ha': 'center'},
    "Palm Springs":     {'pos': (-115.85, 33.65), 'ha': 'center'},
    "San Diego":        {'pos': (-117.90, 32.55), 'ha': 'center'},
    "Imperial":         {'pos': (-114.95, 32.65), 'ha': 'center'},
    "Stockton":         {'pos': (-121.30, 38.45), 'ha': 'center'},
    "Susanville":       {'pos': (-120.60, 40.95), 'ha': 'center'},
}

# --- AVIATION CONSTANTS ---
FLIGHT_CATEGORY_COLORS = {
    "VFR": "#00FF00",   # Green (Clear)
    "MVFR": "#0000FF",  # Blue (Marginal)
    "IFR": "#FF0000",   # Red (Instrument)
    "LIFR": "#FF00FF",  # Magenta (Low Instrument)
    "N/A": "white"
}

def get_flight_category(metar_str):
    """
    Determines flight category based on METAR string using simple regex.
    VFR:  Ceiling > 3000ft AND Vis > 5sm
    MVFR: Ceiling 1000-3000ft OR Vis 3-5sm
    IFR:  Ceiling 500-1000ft OR Vis 1-3sm
    LIFR: Ceiling < 500ft OR Vis < 1sm
    """
    if not metar_str: return "N/A"
    
    # 1. Parse Visibility (e.g., "10SM", "1/2SM", "3SM")
    vis_val = 10.0 # Default to unrestricted
    vis_match = re.search(r'\b(\d+(?:/\d+)?|M1/4)SM', metar_str)
    if vis_match:
        val_str = vis_match.group(1)
        if '/' in val_str:
            n, d = val_str.split('/')
            vis_val = float(n) / float(d)
        elif val_str == 'M1/4':
            vis_val = 0.25
        else:
            try: vis_val = float(val_str)
            except: pass

    # 2. Parse Ceiling (Lowest BKN or OVC or VV)
    ceil_val = 12000 # Default to high
    cloud_pattern = re.compile(r'(BKN|OVC|VV)(\d{3})')
    clouds = cloud_pattern.findall(metar_str)
    
    if clouds:
        # Find lowest broken/overcast layer
        # Match is tuple: ('OVC', '007') -> height is 700
        heights = [int(c[1]) * 100 for c in clouds]
        ceil_val = min(heights)
    elif 'CLR' in metar_str or 'SKC' in metar_str or 'FEW' in metar_str or 'SCT' in metar_str:
        ceil_val = 12000
    
    # 3. Determine Category
    if vis_val < 1 or ceil_val < 500:
        return "LIFR"
    elif vis_val < 3 or ceil_val < 1000:
        return "IFR"
    elif vis_val <= 5 or ceil_val <= 3000:
        return "MVFR"
    else:
        return "VFR"
    
# --- NEW SATELLITE FUNCTION (replaces fetch_latest_band13_url, etc.) ---
def fetch_satellite_data():
    """
    Fetches the latest GOES-16 Band 13 (IR) data from UCAR THREDDS.
    Tries today (UTC) first, then yesterday if today fails.
    Returns brightness temp (C), x/y coords, and projection.
    """
    logging.info("Attempting to fetch satellite data from UCAR THREDDS...")
    
    # --- NEW: Create a list of dates to try (today, then yesterday) ---
    dates_to_try = [dt.now(timezone.utc), dt.now(timezone.utc) - timedelta(days=1)]
    
    for date_to_try in dates_to_try:
        try:
            # Connect to the UCAR THREDDS catalog for GOES-East CONUS Channel 13
            catalog_url = (
                'https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/'
                'CloudAndMoistureImagery/CONUS/Channel13/{:%Y%m%d}/'
                'catalog.xml'.format(date_to_try)
            )
            logging.info(f"Checking for data in: {catalog_url}")
            cat = TDSCatalog(catalog_url)
            
            # Get the latest dataset
            if not cat.datasets:
                logging.warning(f"No datasets found for date: {date_to_try.strftime('%Y-%m-%d')}")
                continue # Try the next date in the loop
                
            dataset = cat.datasets[-1] # Get the most recent dataset
            logging.info(f"Found latest dataset: {dataset.name}")
            
            # Access the data via OPENDAP
            ds = dataset.remote_access(service='OPENDAP')
            ds = NetCDF4DataStore(ds)
            ds = xr.open_dataset(ds)
            
            # Parse the data using MetPy
            dat = ds.metpy.parse_cf('Sectorized_CMI')
            sat_proj = dat.metpy.cartopy_crs
            x_coords = dat['x'].values
            y_coords = dat['y'].values
            
            # Get data (in Kelvin) and convert to Celsius
            bt_kelvin = dat.values
            bt_celsius = bt_kelvin - 273.15
            
            logging.info("Successfully fetched and processed satellite data.")
            # --- If successful, return the data and exit the function ---
            return bt_celsius, x_coords, y_coords, sat_proj

        except Exception as e:
            logging.error(f"--- SATELLITE DATA FAILED for {date_to_try.strftime('%Y-%m-%d')} ---")
            print(f"--- SATELLITE DATA FAILED for {date_to_try.strftime('%Y-%m-%d')} ---")
            logging.error(f"Error: {e}")
            print(f"Error: {e}")
            continue # Try the next date

    # --- If the loop finishes without returning, all dates have failed ---
    logging.error("--- SATELLITE DATA FAILED ---")
    print("--- SATELLITE DATA FAILED ---")
    logging.error("Failed to find valid satellite data after checking all sources.")
    print("Failed to find valid satellite data after checking all sources.")
    print("The map will be generated without the satellite overlay.")
    return None, None, None, None

def add_satellite_overlay(fig, ax, clip_patch, text_outline, bt, x_coords, y_coords, sat_proj):
    """
    Adds the satellite IR data (as filled contours) and contour lines as an overlay.
    """
    if bt is None or x_coords is None or y_coords is None or sat_proj is None:
        logging.error("Cannot plot satellite overlay: Data is missing.")
        return

    try:
        logging.info("Plotting satellite overlay...")
        levels = np.arange(-80, 41, 5)
        cmap_bt = matplotlib.colormaps['gray']
        # norm_bt = Normalize(vmin=-80, vmax=40) # Unused if we remove the colorbar below
        
        x, y = np.meshgrid(x_coords, y_coords)
        
        # Plot B&W Layer
        contour_bt = ax.contourf(x, y, bt, levels=levels, cmap=cmap_bt, 
                                 alpha=0.7, transform=sat_proj, zorder=1.0, extend='both', transform_first=True)
        
        # Plot Contour Lines
        contour_lines = ax.contour(x, y, bt, levels=levels, 
                                   colors='dimgrey', linewidths=0.7,
                                   alpha=0.6, transform=sat_proj, zorder=1.1)
        
        # --- REMOVED DUPLICATE COLORBAR CODE FROM HERE ---
        # The main function handles the colorbar generation now.
            
    except Exception as e:
        logging.error(f"Satellite plotting error: {e}")
        
# --- END SATELLITE FUNCTIONS ---

def fetch_and_plot_glm_l2_lcfa(ax, timestamp_outline):
    """
    Fetches GOES-16 Level 2 LCFA Data.
    V31 FIX: Explicitly closes datasets to prevent OPeNDAP socket hang on function exit.
    """
    from datetime import datetime, timedelta, timezone
    from siphon.catalog import TDSCatalog
    import xarray as xr
    import numpy as np
    
    print("\n" + "="*40)
    print(" ⚡ STARTING GLM LEVEL 2 FETCH (V31 - FAST CLOSE) ")
    print("="*40)
    logging.info("Fetching GOES-16 L2 LCFA Data...")

    # --- 1. SETUP DATES ---
    now = datetime.now(timezone.utc)
    # Only try TODAY. Yesterday is irrelevant for "live" lightning.
    # If today's folder doesn't exist (00:00 UTC edge case), we skip it.
    dates_to_try = [now] 
    
    base_url_template = 'https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/grb/GLM/LCFA/{date_str}/catalog.xml'
    
    flash_lats = []
    flash_lons = []
    found_data = False

    # --- 2. FETCH LOOP ---
    for date_obj in dates_to_try:
        if found_data: break
        
        date_str = date_obj.strftime('%Y%m%d')
        catalog_url = base_url_template.format(date_str=date_str)
        print(f"• Checking: {catalog_url} ...")
        
        try:
            cat = TDSCatalog(catalog_url)
            
            # Handle Siphon's dataset dictionary
            if hasattr(cat.datasets, 'values'):
                ds_iterable = cat.datasets.values()
            else:
                ds_iterable = cat.datasets
            
            datasets = [d for d in ds_iterable if 'LCFA' in d.name and '.nc' in d.name]
            
            if not datasets:
                print(f"  - No .nc files found.")
                continue
                
            # Get 3 most recent files (reduced from 5 to speed up processing)
            datasets.sort(key=lambda x: x.name)
            recent_files = datasets[-3:]
            print(f"• Found {len(recent_files)} recent files. Downloading...", end=" ", flush=True)
            
            found_data = True 
            count = 0
            
            # --- 3. PROCESS FILES (WITH EXPLICIT CLOSE) ---
            for ds_ref in recent_files:
                try:
                    # Open dataset
                    # We use a context manager logic manually or explicit close
                    ds_access = ds_ref.remote_access(service='OPENDAP')
                    ds = xr.open_dataset(ds_access)
                    
                    try:
                        if 'flash_lat' in ds and 'flash_lon' in ds:
                            lats = ds['flash_lat'].values
                            lons = ds['flash_lon'].values
                            
                            # Filter to AL Extent
                            mask = (lons >= -83.75) & (lons <= -78.00) & (lats >= 31.55) & (lats <= 35.65)
                            
                            if np.any(mask):
                                flash_lats.extend(lats[mask])
                                flash_lons.extend(lons[mask])
                                count += np.sum(mask)
                    finally:
                        # CRITICAL: Force close the network connection immediately
                        ds.close()
                        
                except Exception:
                    continue
            
            print(f"Done. (Extracted {count} flashes)")

        except Exception as e:
            if "404" in str(e): print(f"  - 404 Not Found.")
            else: print(f"  - Error: {e}")
            continue

    # --- 4. PLOT ---
    if flash_lats:
        print(f"• Plotting {len(flash_lats)} flashes...")
        ax.scatter(flash_lons, flash_lats, marker='P', s=60, c='#FFD700',
                   edgecolors='black', linewidth=0.8, transform=ccrs.PlateCarree(),
                   zorder=105, label='GLM Flashes', path_effects=timestamp_outline)
        print("⚡ GLM Success.")
    else:
        print("⚡ GLM Complete: No lightning detected.")

def add_radar_image_overlay(fig, ax, cache_duration, text_outline, clip_patch=None, rtma_data=None, hrrr_data=None):
    """
    Fetches the Iowa State High-Res Radar (N0Q) GeoTIFF.
    FIXED: Resolves the truth-value ambiguity error during transformation checks.
    """
    source_label = "NEXRAD Radar"
    RADAR_CACHE_TTL = 600
    cache_file_gtif = "radar_cache_n0q.tif.Z" 
    filepath_gtif = os.path.join(CACHE_DIR, cache_file_gtif) if CACHE_DIR else None
    raw_bytes = None

    if filepath_gtif and is_cache_valid(filepath_gtif, RADAR_CACHE_TTL):
        try:
            with open(filepath_gtif, 'rb') as f: raw_bytes = f.read()
            log_status(source_label, hit=True)
        except: raw_bytes = None

    if raw_bytes is None:
        url_gtif = 'https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0q_0.tif.Z'
        try:
            r = requests.get(url_gtif, timeout=20)
            if r.status_code == 200:
                if filepath_gtif:
                    with open(filepath_gtif, 'wb') as f: f.write(r.content)
                raw_bytes = r.content
                log_status(source_label, hit=False, success=True)
            else:
                log_status(source_label, hit=False, success=False)
                return
        except:
            log_status(source_label, hit=False, success=False)
            return

    try:
        if raw_bytes[:2] == b'\x1f\x8b': 
            decompressed_data = gzip.decompress(raw_bytes)
        else: 
            decompressed_data = unlzw3.unlzw(raw_bytes)
        
        with io.BytesIO(decompressed_data) as memfile:
            with rasterio.Env(NOT_GEOREFERENCED_WARNING='OFF'):
                with rasterio.open(memfile) as src:
                    # FIXED: Use .all() to handle array returns from is_identity
                    transform_is_empty = np.all(src.transform.is_identity)
                    
                    if transform_is_empty or src.bounds.left == 0.0:
                        raw_data = src.read(1)
                        west, south, east, north = -126.0, 23.0, -66.0, 50.0
                        precise_extent = [west, east, south, north]
                    else:
                        west, east, south, north = MAP_EXTENT
                        window = src.window(west-1, south-1, east+1, north+1)
                        raw_data = src.read(1, window=window)
                        precise_extent = [west, east, south, north]

        dbz_data = (raw_data.astype(np.float32) * 0.5) - 32.5
        dbz_data = gaussian_filter(dbz_data, sigma=1.5)
        dbz_masked = np.ma.masked_where(dbz_data < 5, dbz_data)
        
        radar_img = ax.imshow(dbz_masked, origin='upper', extent=precise_extent, 
                              transform=ccrs.PlateCarree(),
                              cmap=ctables.registry.get_colortable('NWSReflectivity'), 
                              vmin=5, vmax=80, zorder=4.0, alpha=0.75)
        
        if clip_patch:
            radar_img.set_clip_path(clip_patch)
            
        logging.info("Radar overlay successfully plotted.")
    except Exception as e:
        logging.error(f"Critical error in radar processing: {e}")

# --- *** NEW ASYNC METAR FUNCTIONS FOR SPEED *** ---
# ==========================================
# IEM / MADIS DATA FUNCTIONS (COMPLETE)
# ==========================================

def process_iem_data(json_data):
    """
    Parses the IEM JSON response into the format expected by the plotting script.
    Extracts raw METARs to determine Flight Category and Weather Conditions.
    """
    parsed_data = {}
    
    if not json_data or 'data' not in json_data:
        logging.warning("IEM data is empty or missing 'data' key.")
        return parsed_data
        
    for station in json_data['data']:
        try:
            # IEM uses "KATL" or "ATL". We map this ID later.
            station_id = station.get("station")
            if not station_id: continue
            
            # --- 1. Basic Variables ---
            temp_f = station.get("tmpf")
            dew_point_f = station.get("dwpf")
            wind_spd = station.get("sknt")
            wind_dir = station.get("drct")
            alt_inHg = station.get("alti")
            
            # Ensure types are correct (float/int)
            if temp_f is not None: temp_f = float(temp_f)
            if dew_point_f is not None: dew_point_f = float(dew_point_f)
            if wind_spd is not None: wind_spd = int(float(wind_spd))
            if wind_dir is not None: wind_dir = int(float(wind_dir))
            
            # --- 2. Advanced Logic (Conditions & Flight Cat) ---
            raw_metar = station.get("raw", "")
            condition = " "
            flight_cat = "N/A"
            press_arrow = ""
            
            if raw_metar:
                # Helper: need lat/lon to determine day/night icon
                lat = station.get("lat")
                lon = station.get("lon")
                
                # Check that we have valid location data
                if lat and lon:
                    is_day = is_daytime(lat, lon)
                    cloud_info = extract_cloud_info(raw_metar)
                    weather_codes = extract_weather_phenomena(raw_metar)
                    
                    # Combine cloud layers for the condition mapper
                    combined_clouds = cloud_info['low'] + cloud_info['mid'] + cloud_info['high']
                    if cloud_info['vertical_visibility']:
                         combined_clouds.append(('OVC', cloud_info['vertical_visibility']))
                         
                    condition = map_metar_weather_to_condition(weather_codes, combined_clouds, is_day)
                    flight_cat = get_flight_category(raw_metar)
                    
                    # Pressure Tendency Logic (from Remarks)
                    remarks = raw_metar.split('RMK')[1] if 'RMK' in raw_metar else ""
                    tendency_pattern = re.search(r'\b5([0-8])(\d{3})\b', remarks)
                    if tendency_pattern:
                        char = int(tendency_pattern.group(1))
                        if 0 <= char <= 3: press_arrow = "↗"
                        elif char == 4: press_arrow = "→"
                        elif 5 <= char <= 8: press_arrow = "↘"

            parsed_data[station_id] = {
                "name": station.get("name", station_id),
                "lat": station.get("lat"),
                "lon": station.get("lon"),
                "temp_f": temp_f, 
                "dew_point_f": dew_point_f,
                "wind_dir": wind_dir, 
                "wind_spd": wind_spd,
                "alt_inHg": alt_inHg, 
                "press_arrow": press_arrow,
                "condition": condition,
                "flight_cat": flight_cat
            }

        except Exception as e:
            continue
            
    return parsed_data

async def fetch_state_data(session, state_code):
    """
    Helper to fetch a single state's data from IEM.
    """
    iem_url = "https://mesonet.agron.iastate.edu/api/1/currents.json"
    try:
        # Fetch just one state at a time to be safe
        async with session.get(iem_url, params={'state': state_code}, timeout=20) as response:
            if response.status == 200:
                return await response.json()
            else:
                logging.warning(f"Failed to fetch {state_code}: HTTP {response.status}")
                return None
    except Exception as e:
        logging.warning(f"Error fetching {state_code}: {e}")
        return None

async def get_all_california_weather_data_iem():
    """
    Fetches GA + Surrounding States concurrently.
    Aggregates all results into a single data dictionary using process_iem_data.
    """
    # The list of states to fetch
    states = ['CA', 'NV', 'OR', 'AZ']
    
    # Placeholder for the combined data
    combined_json = {'data': []}
    
    logging.info(f"Starting multi-state fetch for: {states}")
    
    async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(
                ssl=ssl.create_default_context(cafile=certifi.where()))) as session:
        # 1. Create a task for every state
        tasks = [fetch_state_data(session, state) for state in states]
        
        # 2. Run them all at once (Parallel)
        results = await asyncio.gather(*tasks)
        
        # 3. Combine the results
        for i, result in enumerate(results):
            if result and 'data' in result:
                combined_json['data'].extend(result['data'])
            else:
                logging.warning(f"No data returned for {states[i]}")

    total_stations = len(combined_json['data'])
    logging.info(f"Total stations fetched across all states: {total_stations}")
    
    # 4. Process the massive combined list using the function defined above
    return process_iem_data(combined_json)

# --- Helper Functions (non-METAR) ---
def extract_cloud_info(metar):
    """
    Extracts cloud layers from a METAR string.
    FIXED: Removed double escaping on regex \\d which caused cloud layers to be ignored.
    """
    cloud_levels = {"low": [], "mid": [], "high": [], "vertical_visibility": None}
    main_body = metar.split('RMK')[0]
    
    # --- FIX: Changed \\d to \d ---
    # In a raw string (r''), \d matches a digit. \\d matches a literal backslash + d.
    cloud_pattern = re.compile(r'(FEW|SCT|BKN|OVC)(\d{3})|VV(\d{3})')
    
    cloud_matches = re.findall(cloud_pattern, main_body)
    
    for match in cloud_matches:
        # Match 0: Type (FEW/SCT/BKN/OVC), Match 1: Height (Digits)
        if match[0] and match[1]:
            cover = match[0]
            try:
                altitude_hundreds = int(match[1])
                altitude_ft = altitude_hundreds * 100
                
                if altitude_ft <= 6500:
                    cloud_levels["low"].append((cover, altitude_ft))
                elif 6500 < altitude_ft <= 20000:
                    cloud_levels["mid"].append((cover, altitude_ft))
                else:
                    cloud_levels["high"].append((cover, altitude_ft))
            except ValueError:
                continue

        # Match 2: Vertical Visibility (VV) -> Treat as Low Cloud / Obscuration
        if match[2]:
            try:
                vv_hundreds = int(match[2])
                cloud_levels["vertical_visibility"] = vv_hundreds * 100
            except ValueError:
                continue
                
    return cloud_levels

def extract_weather_phenomena(metar):
    """Extracts weather phenomena codes (like 'TS' or 'RA') from a METAR."""
    main_body = metar.split('RMK')[0]
    
    # Regex to catch standard weather codes (Qualifiers + Phenomena)
    weather_pattern = re.compile(
        r'^(-|\+|VC)?(TS|SH|FZ|DR|BL|MI|BC|PR)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP)?(BR|FG|FU|VA|DU|SA|HZ|PY)?(PO|SQ|FC|SS|DS)?$'
    )
    
    parts = main_body.split()
    weather_conditions = []
    
    for part in parts:
        # Strip maintenance indicator ($) if present
        clean_part = part.rstrip('$')

        # 1. CRITICAL FIX: Skip Station IDs (e.g., KFFC, KAGS, KCSG)
        # Prevents KFFC from reading as "FC" (Tornado)
        # Prevents KAGS from reading as "GS" (Hail)
        if re.match(r'^K[A-Z0-9]{3}$', clean_part):
            continue

        # 2. Skip standard non-weather parts
        if re.match(r'^(FEW|SCT|BKN|OVC|VV)\d{3}$', clean_part) or \
           re.match(r'^\d{4}$', clean_part) or \
           re.match(r'^A\d{4}$', clean_part) or \
           re.match(r'^Q\d{4}$', clean_part) or \
           re.match(r'^\d{5}KT$', clean_part) or \
           re.match(r'^\d{5}G\d{2}KT$', clean_part) or \
           re.match(r'^\d{5}\d{2}$', clean_part) or \
           re.match(r'^\d{2}/\d{2}$', clean_part) or \
           re.match(r'^\d{2}/M\d{2}$', clean_part) or \
           re.match(r'^M\d{2}/\d{2}$', clean_part) or \
           re.match(r'^M\d{2}/M\d{2}$', clean_part) or \
           re.match(r'^RMK', clean_part) or \
           re.match(r'^NOSPECI', clean_part) or \
           re.match(r'^AUTO', clean_part) or \
           re.match(r'^COR', clean_part):
            continue
            
        # 3. Check for valid weather code
        # We use re.match to ensure it matches the WHOLE string, not just a substring
        match = weather_pattern.match(clean_part)
        if match:
            # Filter out empty matches (e.g. if the regex matches an empty string)
            if clean_part in ['-', '+', 'VC']: continue 
            weather_conditions.append(clean_part)

    return weather_conditions

# --- UPDATED MAPPING FUNCTION ---
def map_metar_weather_to_condition(weather_codes, cloud_layers, is_day):
    """
    Priority: Tornado > Hail > Ice/FZ > Snow > Storm > Rain > Fog > Clouds
    """
    raw_codes = " ".join(weather_codes)
    
    # 1. TORNADO / FUNNEL
    if 'FC' in raw_codes or '+FC' in raw_codes: return 'Tornado'

    # 2. HAIL
    if 'GR' in raw_codes or 'GS' in raw_codes: return 'Hail'
    
    # 3. WINTER PRECIP (Explicit Types)
    if 'PL' in raw_codes: return 'Ice Pellets' # Sleet
    if 'FZRA' in raw_codes or 'FZDZ' in raw_codes: return 'Freezing Rain'
    if 'ZR' in raw_codes: return 'Freezing Rain'
    
    # Mix Logic: If Snow AND Rain appear
    if 'SN' in raw_codes and 'RA' in raw_codes: return 'Wintry Mix'
    
    if 'SN' in raw_codes or 'SG' in raw_codes: return 'Snow'
    if 'IC' in raw_codes: return 'Ice Pellets'

    # 4. THUNDERSTORMS
    if 'TS' in raw_codes:
        if '+TS' in raw_codes or '+TSRA' in raw_codes: return 'Severe Storms'
        return 'Storms'

    # 5. RAIN
    if 'RA' in raw_codes or 'SHRA' in raw_codes:
        if '+RA' in raw_codes: return 'Heavy Rain'
        return 'Rain'
    
    # 6. OBSCURATION
    if any(c in raw_codes for c in ['FG', 'BR', 'HZ', 'FU', 'VA', 'DZ']): return 'Fog'

    # 7. SKY CONDITION
    if any(c == 'OVC' for c, _ in cloud_layers): return 'Overcast'
    if any(c == 'BKN' for c, _ in cloud_layers): return 'Cloudy' 
    
    valid_layers = [c for c, _ in cloud_layers if c in ['FEW', 'SCT']]
    if len(valid_layers) >= 2: return 'Partly Cloudy (Sun)' if is_day else 'Partly Cloudy (Moon)'
    elif len(valid_layers) == 1:
        if valid_layers[0] == 'SCT': return 'Partly Cloudy (Sun)' if is_day else 'Partly Cloudy (Moon)'
        return 'Mostly Sunny' if is_day else 'Moonlight'
            
    return 'Sunny' if is_day else 'Moonlight'

def is_daytime(lat, lon):
    """Determines if it's daytime based on sunrise/sunset times."""
    import pytz
    
    # Force the calendar math into the US/Eastern timezone to avoid the UTC midnight rollover
    local_tz = pytz.timezone('US/Eastern')
    local_now = datetime.now(local_tz)
    
    location = LocationInfo(latitude=lat, longitude=lon, timezone='US/Eastern')
    s = sun(location.observer, date=local_now.date(), tzinfo=local_tz)
    
    return s['sunrise'] < local_now < s['sunset']

def load_nws_zone_lookup(state="CA"):
    """
    Fetches and caches NWS Zones (UGC) using the official api.weather.gov endpoints.
    """
    cache_file = f"nws_zones_{state}_nwsapi.pkl"
    cached_data = load_pickle_cache(cache_file, 86400 * 30) # Cache for 30 days
    
    if cached_data:
        logging.info(f"Using cached NWS zones ({len(cached_data)} loaded).")
        return cached_data
    
    logging.info("Fetching bulk NWS Zones from api.weather.gov...")
    zone_lookup = {}
    url = f"https://api.weather.gov/zones?area={state}&type=public,county,fire"
    
    try:
        r = requests.get(url, headers={"User-Agent": "WeatherMapBot/1.0"}, timeout=15)
        if r.status_code == 200:
            data = r.json()
            count = 0
            for feature in data.get('features', []):
                try:
                    # NWS API stores the zone ID as 'id' in properties
                    props = feature.get('properties', {})
                    code = props.get('id') 
                    geo = feature.get('geometry')
                    
                    if code and geo:
                        if geo['type'] == 'Polygon':
                            poly = Polygon(geo['coordinates'][0])
                            zone_lookup[code] = poly
                            count += 1
                        elif geo['type'] == 'MultiPolygon':
                            polys = [Polygon(p[0]) for p in geo['coordinates']]
                            zone_lookup[code] = MultiPolygon(polys)
                            count += 1
                except: continue
            
            logging.info(f"Loaded {count} zones from NWS API.")
            save_pickle_cache(cache_file, zone_lookup)
            return zone_lookup
    except Exception as e:
        logging.error(f"Failed to fetch NWS API zones: {e}")

    return {}
def _alert_identity(props):
    """Identity + hazard fields for one raw NWS alert, via the shared
    wwa_overlay parser. Returns {} if that module isn't importable, so a state
    map still renders (just without the hazard-list detail)."""
    try:
        import sys as _sys, os as _os
        _root = _os.path.abspath(_os.path.join(_os.path.dirname(
            _os.path.abspath(__file__)), '..'))
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        import wwa_overlay as _wwa
        return _wwa.identity_fields(props)
    except Exception:
        return {}


def get_nws_alerts(state, nws_zone_lookup):
    """
    Fetches active NWS alerts. 
    INCLUDES 'LAZY LOADING': If a Zone ID (GAZxxx) is in an alert but missing 
    from our lookup, we fetch it individually on the fly.
    """
    url = 'https://api.weather.gov/alerts/active?area=' + state
    
    # --- Helper to fetch missing zones on demand (With Retries) ---
    def fetch_single_zone(zone_id):
        # UGC 3rd char picks the endpoint: C -> county zone, Z -> forecast
        # (public) zone. Asking /zones/forecast/ for a county id 404s, and the
        # county-based products are exactly the ones that matter most here --
        # Severe Thunderstorm and Tornado WATCHES are issued by county, so
        # hardcoding 'forecast' silently dropped every watch from these maps.
        z_type = "county" if len(zone_id) >= 3 and zone_id[2] == "C" else "forecast"
        z_url = f"https://api.weather.gov/zones/{z_type}/{zone_id}"
        # Retry up to 3 times
        for attempt in range(1, 4):
            try:
                # Increased timeout to 15 seconds
                r = requests.get(z_url, headers={"User-Agent": "(my_weather_map, contact@email.com)"}, timeout=15)
                if r.status_code == 200:
                    geo = r.json().get('geometry')
                    if geo:
                        if geo['type'] == 'Polygon':
                            return Polygon(geo['coordinates'][0])
                        elif geo['type'] == 'MultiPolygon':
                            return MultiPolygon([Polygon(p[0]) for p in geo['coordinates']])
                    return None # Success but empty geometry
                elif r.status_code == 429:
                    # Rate limit hit, wait a bit
                    time.sleep(1)
            except Exception as e:
                # Log warning only on last attempt
                if attempt == 3:
                    logging.warning(f"Could not fetch zone {zone_id} after 3 attempts: {e}")
                time.sleep(0.5) # Short pause before retry
        return None
    # -----------------------------------------------

    try:
        logging.info(f"Fetching active alerts from {url}...")
        response = requests.get(url, timeout=20)
        data = response.json()
        features = data.get('features', [])
        alerts = []
        
        dir_map = {'north': 0, 'northeast': 45, 'east': 90, 'southeast': 135, 'south': 180, 'southwest': 225, 'west': 270, 'northwest': 315}
        regex_strict = re.compile(r'From (\d+) degrees? .+? at (\d+) KTS? .+? (\d+ \d+)')
        regex_natural = re.compile(r'(north|south|east|west|northeast|northwest|southeast|southwest) at (\d+) MPH')
        
        for feature in features:
            try:
                props = feature.get('properties', {})
                event = props.get("event", "Unknown Event")
                severity = props.get("severity", "Unknown")
                description = props.get("description", "").replace("\n", " ") 
                headline = props.get("headline", "")
                
                polygons = [] 
                api_geometry = feature.get('geometry')
                
                # 1. Prefer Explicit Polygon (Warnings)
                if api_geometry is not None:
                    coords_list = []
                    if api_geometry['type'] == 'Polygon':
                        coords_list = [api_geometry['coordinates'][0]]
                    elif api_geometry['type'] == 'MultiPolygon':
                        coords_list = [poly[0] for poly in api_geometry['coordinates']]
                    for coords in coords_list:
                        polygons.append([(lon, lat) for lon, lat in coords])
                
                # 2. Fallback to Zone Lookup (Watches/Advisories/SPS)
                else:
                    zone_codes = props.get('geocode', {}).get('UGC', [])
                    zone_geometries = []
                    
                    for code in zone_codes:
                        # --- LAZY LOAD MISSING ZONES ---
                        if code not in nws_zone_lookup:
                            logging.info(f"Zone {code} missing from cache. Fetching on-demand...")
                            poly = fetch_single_zone(code)
                            if poly:
                                nws_zone_lookup[code] = poly # Update the dict in memory
                        # -------------------------------
                        
                        if code in nws_zone_lookup:
                            zone_geometries.append(nws_zone_lookup[code])
                    
                    if zone_geometries:
                        combined_geometry = unary_union(zone_geometries)
                        if combined_geometry.geom_type == 'Polygon':
                            polygons = [list(combined_geometry.exterior.coords)]
                        elif combined_geometry.geom_type == 'MultiPolygon':
                            polygons = [list(p.exterior.coords) for p in combined_geometry.geoms]

                if not polygons:
                    continue

                # --- TRACKING (Centroid/Regex) ---
                storm_track = None
                match_strict = regex_strict.search(description)
                if match_strict:
                    try:
                        dir_from = int(match_strict.group(1))
                        speed_kts = int(match_strict.group(2))
                        coords_raw = match_strict.group(3).strip().split()
                        if len(coords_raw) >= 2:
                            lat_raw = int(coords_raw[0]); lon_raw = int(coords_raw[1])
                            start_lat = lat_raw / 100.0; start_lon = (lon_raw / 100.0) * -1.0
                            storm_track = {"start": (start_lon, start_lat), "dir_from": dir_from, "speed_kts": speed_kts}
                    except: pass

                if not storm_track:
                    match_nat = regex_natural.search(description)
                    if match_nat:
                        try:
                            direction_str = match_nat.group(1).lower()
                            speed_mph = int(match_nat.group(2))
                            speed_kts = int(speed_mph / 1.15)
                            dir_towards = dir_map.get(direction_str, 0)
                            dir_from = (dir_towards + 180) % 360
                            if len(polygons) > 0:
                                poly_obj = Polygon(polygons[0])
                                centroid = poly_obj.centroid
                                storm_track = {"start": (centroid.x, centroid.y), "dir_from": dir_from, "speed_kts": speed_kts}
                        except: pass

                # --- COLOR LOGIC (shared helper; recomputed on cache load too) ---
                color = decide_alert_color(event, severity, headline, description)
                
                alerts.append({
                    "headline": headline, "event": event, "severity": severity,
                    "polygons": polygons, "color": color,
                    "affected_areas": props.get("areaDesc", "Unknown Area").replace(';', ','),
                    # Identity + hazard wording (VTEC id, issuing office, valid
                    # window, the 'HAZARD.../* WHAT...' line) for the hazard-list
                    # plate. Parsed by the shared wwa_overlay so a product reads
                    # the same here as on the CONUS charts; {} when it's absent.
                    **_alert_identity(props),
                    # True when the product shipped NO polygon and was resolved
                    # through the UGC zone lookup above. The WWA maps need this
                    # to tell a storm-based (convective) Special Weather
                    # Statement from the zone-issued fog/wind kind -- NWS files
                    # both under the same event name.
                    "zone": api_geometry is None,
                    "storm_track": storm_track 
                })
            
            except Exception as e:
                continue
        
        logging.info(f"Processed {len(alerts)} alerts.")
        return alerts
        
    except requests.RequestException as e:
        logging.error(f"Error fetching NWS alerts: {e}")
        return []

# SPC day -> (wind/RH categorical layer, dry-thunderstorm layer) on the
# fire_weather/SPC_firewx MapServer. NOTE Day 3 INVERTS the pair: its layers are
# 7 = "Day 3 Dry Thunderstorm" and 8 = "Day 3 Winds and Low Humidity", where
# Days 1-2 run categorical-then-dry (1/2 and 4/5). Verified against the service
# layer list 2026-07-27.
_SPC_FIRE_LAYERS = {1: (1, 2), 2: (4, 5), 3: (8, 7)}


def fetch_and_plot_spc_outlooks(ax, clip_patch=None, day=1):
    """Fetch SPC Day-1 Convective and Fire Weather outlooks and paint them as
    translucent, color-SHADED risk areas (not hatching).

    Categorical outlooks are nested (each higher risk sits inside the lower one),
    so a plain alpha fill of every polygon would stack and muddy the colors. To
    keep each zone reading as its own clean category color, we union each
    category and cut every higher category out of the lower ones -- producing
    exclusive bands -- then fill each band with its color at a fixed alpha plus a
    solid rim for definition."""
    logging.info(f"Fetching SPC Day-{day} Outlooks (Convective & Fire)...")

    active_labels = set()

    SPC_COLORS = {
        "TSTM": "#C1E9C1", "MRGL": "#006400", "SLGT": "#FFD700",
        "ENH":  "#FFA500", "MDT":  "#FF0000", "HIGH": "#FF00FF",
        "ELEV": "#FFB90F", "CRIT": "#FF0000", "EXT":  "#FF00FF",
        "IDRT": "#A0522D", "SDRT": "#CD853F"
    }
    # Severity order: higher rank is more significant -> drawn on top and cut out
    # of the lower categories. Convective and fire ramps are ranked independently.
    SPC_RANK = {
        "TSTM": 1, "MRGL": 2, "SLGT": 3, "ENH": 4, "MDT": 5, "HIGH": 6,
        "IDRT": 2, "SDRT": 3, "ELEV": 4, "CRIT": 5, "EXT": 6,
    }
    FILL_ALPHA = 0.45

    # Fire source note (2026-07): the old day1firewx_cat.lyr.geojson is DEAD
    # (404) — this layer had been silently skipping for a while. The SPC_firewx
    # MapServer replaces it: layer 1 = Day-1 wind/RH categorical, layer 2 =
    # Day-1 dry thunderstorm. Its features carry a numeric 'dn' instead of
    # LABEL, so each endpoint below ships its own dn -> label map (None =
    # the geojson already has LABEL, i.e. the convective feed).
    _SPC_FIREWX = ("https://mapservices.weather.noaa.gov/vector/rest/services/"
                   "fire_weather/SPC_firewx/MapServer/{layer}/query"
                   "?where=1%3D1&outFields=*&outSR=4326&f=geojson")
    day = int(day) if day in (1, 2, 3, '1', '2', '3') else 1
    _fw_cat, _fw_dry = _SPC_FIRE_LAYERS[day]
    endpoints = [
        (f"https://www.spc.noaa.gov/products/outlook/day{day}otlk_cat.lyr.geojson",
         "Convective", None),
        (_SPC_FIREWX.format(layer=_fw_cat), "Fire", {5: 'ELEV', 8: 'CRIT', 10: 'EXT'}),
        (_SPC_FIREWX.format(layer=_fw_dry), "Fire (dry t-storm)", {5: 'IDRT', 8: 'SDRT'}),
    ]

    # Legend honesty: report back only categories whose bands actually enter
    # the map frame — with the fire feed alive again, a Nevada 'Elevated'
    # area must not put "Fire: Elevated" in a California legend. (active_labels
    # still tracks the national gather for the debug log below.)
    from shapely.geometry import box as _shp_box
    try:
        _fx0, _fx1, _fy0, _fy1 = ax.get_extent(crs=ccrs.PlateCarree())
        _frame = _shp_box(_fx0, _fy0, _fx1, _fy1)
    except Exception:
        _frame = None
    drawn_labels = set()

    for url, cat_type, dn_map in endpoints:
        try:
            r = requests.get(url, timeout=15)
            if r.status_code != 200:
                continue
            data = r.json()

            # 1. Gather every category's polygons for THIS outlook type.
            by_label = {}
            for feat in data.get('features', []):
                props = feat.get('properties') or {}
                label = (props.get('LABEL') if dn_map is None
                         else dn_map.get(props.get('dn')))
                geom = feat.get('geometry')
                if not label or not geom:
                    continue
                active_labels.add(label)
                if geom['type'] == 'Polygon':
                    polys = [geom['coordinates']]
                elif geom['type'] == 'MultiPolygon':
                    polys = geom['coordinates']
                else:
                    continue
                for poly in polys:
                    try:
                        p = Polygon(poly[0], poly[1:])
                        if not p.is_valid:
                            p = p.buffer(0)
                        if not p.is_empty:
                            by_label.setdefault(label, []).append(p)
                    except Exception:
                        continue
            if not by_label:
                continue

            # 2. Union each category, then subtract the higher categories so the
            #    fills are exclusive bands (each zone shows one clean color).
            labels_sorted = sorted(by_label, key=lambda L: SPC_RANK.get(L, 0))
            unions = {L: unary_union(by_label[L]).buffer(0) for L in labels_sorted}

            for i, L in enumerate(labels_sorted):
                area = unions[L]
                for L2 in labels_sorted[i + 1:]:
                    try:
                        area = area.difference(unions[L2])
                    except Exception:
                        pass
                if area.is_empty:
                    continue
                if _frame is not None and not area.intersects(_frame):
                    continue
                drawn_labels.add(L)
                color = SPC_COLORS.get(L, 'gray')
                rank = SPC_RANK.get(L, 0)
                lw = 2.2 if rank >= 4 else 1.4
                z = 4.3 + rank * 0.04
                geoms = [area] if area.geom_type == 'Polygon' else list(getattr(area, 'geoms', []))
                for g in geoms:
                    if getattr(g, 'is_empty', True) or g.geom_type != 'Polygon':
                        continue
                    patch = PathPatch(
                        shapely_to_path(g), transform=ccrs.PlateCarree(),
                        facecolor=mcolors.to_rgba(color, FILL_ALPHA),
                        edgecolor=color, linewidth=lw, joinstyle='round',
                        zorder=z, label=f"SPC {L}"
                    )
                    ax.add_patch(patch)
                    if clip_patch:
                        patch.set_clip_path(clip_patch)

        except Exception as e:
            logging.warning(f"Error fetching SPC {cat_type}: {e}")

    if active_labels - drawn_labels:
        logging.info(f"SPC categories active nationally but outside the frame: "
                     f"{sorted(active_labels - drawn_labels)}")
    return drawn_labels

# --- Text Collision Resolver ---
def _resolve_text_collisions(fig, ax, items, padding_px=2, max_iter=1000, pixel_step=2):
    """
    Iterative solver with a 'Leash'.
    Moves text small amounts (2px) and refuses to move them if they
    wander more than 40px from their original spot.
    """
    if not items:
        return

    # 1. Get renderer
    try:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
    except Exception:
        return

    # 2. Store original positions (The Leash Anchor)
    # We map the artist object to its starting (x, y)
    origins = {}
    for entry in items:
        artist = entry['item']
        if isinstance(artist, AnnotationBbox):
            origins[artist] = artist.xy
        else:
            origins[artist] = artist.get_position()

    MAX_DIST = 40.0 # Maximum pixels an item can wander

    # 3. Helper to get boxes
    def get_box(item):
        return item.get_window_extent(renderer=renderer).expanded(1.0, 1.0)

    def boxes_overlap(b1, b2, pad=0):
        return not (b1.x1 + pad < b2.x0 or b1.x0 - pad > b2.x1 or 
                    b1.y1 + pad < b2.y0 or b1.y0 - pad > b2.y1)

    # 4. Iteration Loop
    for _ in range(max_iter):
        moved = False
        cached_boxes = [get_box(x['item']) for x in items]
        
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                item_a = items[i]
                item_b = items[j]
                
                # If both are fixed, skip
                if item_a.get('fixed', False) and item_b.get('fixed', False):
                    continue

                b1 = cached_boxes[i]
                b2 = cached_boxes[j]
                
                if boxes_overlap(b1, b2, pad=padding_px):
                    # Calculate vector
                    c1 = ((b1.x0 + b1.x1) / 2.0, (b1.y0 + b1.y1) / 2.0)
                    c2 = ((b2.x0 + b2.x1) / 2.0, (b2.y0 + b2.y1) / 2.0)
                    dx = c1[0] - c2[0]
                    dy = c1[1] - c2[1]
                    
                    if abs(dx) < 1e-3 and abs(dy) < 1e-3:
                        dx, dy = np.random.uniform(-1, 1), np.random.uniform(-1, 1)
                    
                    norm = (dx**2 + dy**2)**0.5
                    if norm == 0: norm = 1
                    ux, uy = dx / norm, dy / norm
                    
                    # Logic: Determine who moves
                    inv = ax.transData.inverted()
                    
                    # Target index and direction
                    targets = [] # List of (index, dir_x, dir_y)
                    
                    if item_a.get('fixed', False):
                        targets.append((j, -ux, -uy)) # Move B away
                    elif item_b.get('fixed', False):
                        targets.append((i, ux, uy))   # Move A away
                    else:
                        targets.append((i, ux/2, uy/2))   # Move A half
                        targets.append((j, -ux/2, -uy/2)) # Move B half

                    # Apply moves ONLY if within Leash
                    for idx, dir_x, dir_y in targets:
                        artist = items[idx]['item']
                        
                        # Calculate proposed move
                        # Convert pixel step to data coordinates approx
                        # Note: This is rough, but effective enough for repulsion
                        # We use the inverse transform to get a delta
                        
                        # Current pos
                        if isinstance(artist, AnnotationBbox): cur_pos = artist.xy
                        else: cur_pos = artist.get_position()

                        # Get shift in data coords
                        p0 = inv.transform((0, 0))
                        p1 = inv.transform((dir_x * pixel_step, dir_y * pixel_step))
                        d_data_x, d_data_y = p1[0] - p0[0], p1[1] - p0[1]
                        
                        prop_x = cur_pos[0] + d_data_x
                        prop_y = cur_pos[1] + d_data_y

                        # CHECK LEASH (Distance from origin)
                        orig_pos = origins[artist]
                        # We compare in Data coords (rough approximation of distance)
                        dist_sq = (prop_x - orig_pos[0])**2 + (prop_y - orig_pos[1])**2
                        
                        # 40 pixels in map coords is roughly 0.5 degrees, adjust as needed
                        # Or just check simple boundary:
                        if dist_sq < 0.5: # 0.5 degree leash (approx 35 miles)
                            _apply_move(artist, (d_data_x, d_data_y))
                            moved = True

        if not moved:
            break

def _apply_move(artist, diff_data):
    """Helper to apply movement to Text or AnnotationBbox and update leader lines."""
    try:
        if isinstance(artist, AnnotationBbox):
            old_x, old_y = artist.xy
            new_pos = (old_x + diff_data[0], old_y + diff_data[1])
            artist.xy = new_pos
        else:
            old_x, old_y = artist.get_position()
            new_pos = (old_x + diff_data[0], old_y + diff_data[1])
            artist.set_position(new_pos)

        # *** LEADER LINE UPDATE ***
        # Checks if the artist has a 'leader_line' attribute attached
        if hasattr(artist, 'leader_line'):
            line = artist.leader_line
            # Update the END point of the line (index 1) to the new box position
            # The START point (index 0) remains at the station lat/lon
            xdata = line.get_xdata()
            ydata = line.get_ydata()
            line.set_xdata([xdata[0], new_pos[0]])
            line.set_ydata([ydata[0], new_pos[1]])
            
    except Exception as e:
        pass

def fetch_hrrr_ptype(extent):
    """
    Fetches HRRR 'Categorical' precipitation types.
    Interprets vertical columns of air to distinguish Snow, Sleet, and Freezing Rain.
    """
    logging.info("Fetching HRRR Precipitation Type Data (Vertical Column Analysis)...")
    try:
        # Buffer the extent slightly to ensure we cover the edges
        buffer = 0.5
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]

        # Connect to HRRR 2.5km Surface Analysis via UCAR THREDDS
        # We use the 'latest' catalog to get the most recent run
        cat_url = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml'
        cat = TDSCatalog(cat_url)
        ds = cat.datasets[0] # Get latest run
        ncss = ds.subset()
        
        # We need these specific 'Categorical' variables
        # The model outputs 1.0 (Yes) or 0.0 (No) for each pixel
        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        
        # Variable names (Standard NCEP names)
        # Note: If these change, use the fuzzy matcher logic from fetch_rtma_data
        vars_to_fetch = [
            "Categorical_snow_surface",
            "Categorical_ice_pellets_surface",
            "Categorical_freezing_rain_surface",
            "Categorical_rain_surface"
        ]
        
        # Validate variables exist in the dataset to prevent 400 Errors
        available = set(ncss.variables)
        valid_vars = [v for v in vars_to_fetch if v in available]
        
        if not valid_vars:
            logging.warning("HRRR P-Type variables not found on server.")
            return None, None, None, None, None

        query.variables(*valid_vars)
        data = ncss.get_data(query)

        # Parse Lat/Lon
        lat_var = next(v for v in data.variables if 'lat' in v.lower())
        lon_var = next(v for v in data.variables if 'lon' in v.lower())
        lats = data.variables[lat_var][:]
        lons = data.variables[lon_var][:]
        
        # Helper to safely get data or return zeros
        def get_grid(name):
            if name in data.variables:
                return data.variables[name][:].squeeze()
            return np.zeros_like(lats)

        cat_snow = get_grid("Categorical_snow_surface")
        cat_ice  = get_grid("Categorical_ice_pellets_surface")
        cat_fzra = get_grid("Categorical_freezing_rain_surface")
        
        logging.info("HRRR P-Type data fetched successfully.")
        return lats, lons, cat_snow, cat_ice, cat_fzra

    except Exception as e:
        logging.error(f"HRRR Fetch Failed: {e}")
        return None, None, None, None, None

def fetch_rtma_data(extent):
    """
    Fetches high-res (2.5km) RTMA data. 
    Includes DYNAMIC VARIABLE LOOKUP with protection against 'Error' vars.
    """
    logging.info("Fetching RTMA High-Res Model Data...")
    try:
        buffer = 0.5
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        
        # Connect to UCAR THREDDS
        cat_url = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RTMA/CONUS_2p5km/latest.xml'
        cat = TDSCatalog(cat_url)
        ds = cat.datasets[0]
        ncss = ds.subset()
        
        # --- NEW: Dynamic Variable Finder ---
        available_vars = set(ncss.variables)
        
        def get_best_match(keywords, fallback):
            # 1. Try exact matches from our known list
            for kw in keywords:
                if kw in available_vars: return kw
            
            # 2. Search for partial matches
            for var_name in available_vars:
                # *** CRITICAL FIX: Skip Error/Uncertainty variables ***
                if 'error' in var_name.lower() or 'uncertainty' in var_name.lower():
                    continue
                
                # Check if keywords match
                if all(k in var_name for k in keywords[0].split('_') if len(k)>3):
                    return var_name
            return fallback

        # Define preferred names
        temp_var = get_best_match(
            ['Temperature_height_above_ground', 'Temperature_surface', 'tmp2m'], 
            'Temperature_height_above_ground'
        )
        dew_var = get_best_match(
            ['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface', 'dpt2m', 'Dewpoint_temperature'], 
            'Dewpoint_temperature_height_above_ground'
        )
        u_var = get_best_match(
            ['u-component_of_wind_height_above_ground', 'u-component_of_wind_isobaric', 'u-component_of_wind'],
            'u-component_of_wind_height_above_ground'
        )
        v_var = get_best_match(
            ['v-component_of_wind_height_above_ground', 'v-component_of_wind_isobaric', 'v-component_of_wind'],
            'v-component_of_wind_height_above_ground'
        )
        
        logging.info(f"RTMA Variables Selected: {temp_var}, {dew_var}")

        # Construct Query
        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(temp_var, dew_var, u_var, v_var)
        
        data = ncss.get_data(query)
        
        # Parse Coordinates
        lat_var = next((v for v in data.variables if 'lat' in v.lower()), None)
        lon_var = next((v for v in data.variables if 'lon' in v.lower()), None)
        lat = data.variables[lat_var][:]
        lon = data.variables[lon_var][:]
        
        # Parse Data
        temp_k = data.variables[temp_var][:].squeeze()
        dew_k = data.variables[dew_var][:].squeeze()
        u_ms = data.variables[u_var][:].squeeze()
        v_ms = data.variables[v_var][:].squeeze()
        
        # Convert Units
        temp_f = (temp_k - 273.15) * 9/5 + 32
        dew_f = (dew_k - 273.15) * 9/5 + 32
        u_kts = u_ms * 1.94384
        v_kts = v_ms * 1.94384
        
        logging.info(f"RTMA Fetch Success. Grid shape: {temp_f.shape}")
        return lat, lon, temp_f, dew_f, u_kts, v_kts

    except Exception as e:
        logging.error(f"RTMA Fetch Failed: {e}")
        return None, None, None, None, None, None
    
def fetch_rap_full(extent):
    """
    Fetches FULL RAP Data: Temp, Dew, Wind, AND Pressure (MSLP).
    """
    logging.info("Fetching RAP Surface Analysis (+MSLP)...")
    try:
        buffer = 1.0
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer] 
        
        cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
        ds = cat.datasets[0] 
        ncss = ds.subset()
        available = set(ncss.variables)
        
        def find_var(options):
            for opt in options:
                if opt in available: return opt
            return None

        # 1. Variables
        temp_var = find_var(['Temperature_height_above_ground', 'Temperature_surface', 'tmp2m'])
        dew_var = find_var(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface', 'dpt2m'])
        rh_var  = find_var(['Relative_humidity_height_above_ground', 'Relative_humidity_surface', 'rh2m'])
        u_var   = find_var(['u-component_of_wind_height_above_ground', 'u-component_of_wind_surface'])
        v_var   = find_var(['v-component_of_wind_height_above_ground', 'v-component_of_wind_surface'])
        
        # --- NEW: PRESSURE ---
        pres_var = find_var(['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl', 'prmsl'])

        if not temp_var or not u_var or not v_var: return None

        # Query
        vars_to_fetch = [temp_var, u_var, v_var]
        if dew_var: vars_to_fetch.append(dew_var)
        elif rh_var: vars_to_fetch.append(rh_var)
        if pres_var: vars_to_fetch.append(pres_var)

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*vars_to_fetch)
        
        data = ncss.get_data(query)
        
        # Coords
        lat_var = next((v for v in data.variables if 'lat' in v.lower()), None)
        lon_var = next((v for v in data.variables if 'lon' in v.lower()), None)
        lat = data.variables[lat_var][:]
        lon = data.variables[lon_var][:]
        
        def get_val(v_name):
            val = data.variables[v_name][:].squeeze()
            if val.ndim == 3: val = val[0]
            return val

        temp_f = (get_val(temp_var) - 273.15) * 9/5 + 32
        u_kts = get_val(u_var) * 1.94384
        v_kts = get_val(v_var) * 1.94384
        
        # Process Pressure (Pa -> hPa)
        p_mb = None
        if pres_var:
            p_mb = get_val(pres_var) / 100.0

        # Dewpoint Logic
        if dew_var:
            dew_f = (get_val(dew_var) - 273.15) * 9/5 + 32
        elif rh_var:
            rh = get_val(rh_var)
            t_c = (temp_f - 32) * 5/9
            b = 17.67; c = 243.5
            gamma = np.log(rh / 100.0) + (b * t_c) / (c + t_c)
            dew_c = (c * gamma) / (b - gamma)
            dew_f = (dew_c * 9/5) + 32
        else:
            dew_f = temp_f - 20 

        return {
            'lat': lat, 'lon': lon,
            'temp': temp_f, 'dew': dew_f,
            'u': u_kts, 'v': v_kts,
            'pressure': p_mb, # <--- NEW
            'source': 'RAP'
        }

    except Exception as e:
        logging.error(f"RAP Full Fetch Failed: {e}")
        return None

def fetch_hrrr_sfc(extent):
    """
    Fetches HRRR Surface Data: Temp, Dew, Wind, AND Pressure (MSLP).
    """
    logging.info("Fetching HRRR Surface Data (Operational)...")
    try:
        buffer = 0.5
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer]
        
        cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/latest.xml')
        ds = cat.datasets[0] 
        ncss = ds.subset()
        
        available = set(ncss.variables)
        
        # Helper to find var
        def find(opts):
            for o in opts: 
                if o in available: return o
            return None

        # Variables
        t_var = find(['Temperature_height_above_ground', 'Temperature_surface'])
        d_var = find(['Dewpoint_temperature_height_above_ground', 'Dewpoint_temperature_surface'])
        u_var = find(['u-component_of_wind_height_above_ground', 'u-component_of_wind_surface'])
        v_var = find(['v-component_of_wind_height_above_ground', 'v-component_of_wind_surface'])
        
        # --- NEW: PRESSURE ---
        p_var = find(['MSL_pressure_surface', 'Pressure_reduced_to_MSL_msl', 'prmsl'])

        if not t_var or not u_var: return None

        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.add_lonlat(True)
        
        vars_to_get = [t_var, d_var, u_var, v_var, p_var]
        valid_vars = [v for v in vars_to_get if v]
        query.variables(*valid_vars)
        
        data = ncss.get_data(query)
        
        # Coords
        lat_var = next((v for v in data.variables if 'lat' in v.lower()), None)
        lon_var = next((v for v in data.variables if 'lon' in v.lower()), None)
        lats = data.variables[lat_var][:]
        lons = data.variables[lon_var][:]
        
        def get(name):
            if not name: return np.zeros_like(lats)
            val = data.variables[name][:].squeeze()
            if val.ndim == 3: val = val[0]
            return val

        temp_f = (get(t_var) - 273.15) * 9/5 + 32
        dew_f  = (get(d_var) - 273.15) * 9/5 + 32
        u_kts  = get(u_var) * 1.94384
        v_kts  = get(v_var) * 1.94384
        
        # Process Pressure (Pa -> hPa)
        p_mb = None
        if p_var:
            p_mb = get(p_var) / 100.0
        
        logging.info("HRRR Surface Data fetched successfully.")
        
        return {
            'lat': lats, 'lon': lons,
            'temp': temp_f, 'dew': dew_f,
            'u': u_kts, 'v': v_kts,
            'pressure': p_mb, # <--- NEW
            'source': 'HRRR'
        }

    except Exception as e:
        logging.error(f"HRRR Surface Fetch Failed: {e}")
        return None
    
def fetch_rtma_sfc(extent):
    """RTMA 2.5km surface analysis in the SAME dict shape as fetch_rap_full /
    fetch_hrrr_sfc, so it drops straight into blend_surface_models. RTMA is a true
    analysis (not a forecast), so it anchors the blend to observed conditions --
    which is what this 'RTMA - Mesonet Surface Analysis' map is supposed to show.
    (RTMA isn't queried for MSLP here; RAP/HRRR supply the pressure field.)"""
    lat, lon, temp_f, dew_f, u_kts, v_kts = fetch_rtma_data(extent)
    if temp_f is None:
        return None
    return {
        'lat': lat, 'lon': lon,
        'temp': temp_f, 'dew': dew_f,
        'u': u_kts, 'v': v_kts,
        'pressure': None,
        'source': 'RTMA',
    }


def blend_surface_models(rap_data, hrrr_data, rtma_data, extent):
    """Blend RAP (13km) + HRRR (2.5km) + RTMA (2.5km) surface fields into one grid.

    Ported from weather_maps.blend_surface_models. The KEY detail: the dense
    models are SUBSAMPLED before their point clouds are merged (RAP step 1, HRRR
    and RTMA step 3), so the combined Delaunay interpolation weights the three
    models comparably instead of letting the finest grid (HRRR, ~5x denser than
    RAP) dominate everywhere -- the old blend_rap_hrrr stacked every point and so
    was effectively HRRR-only ("only HRRR does the work").

    Each field is interpolated over only the points where it's present, so a model
    missing a field (e.g. RTMA has no MSLP here) simply doesn't contribute to it.
    Returns (grid_y, grid_x, g_temp, g_dew, g_u, g_v, g_p) exactly like the old
    blend_rap_hrrr, so the caller is unchanged."""
    from scipy.interpolate import griddata
    logging.info("Blending surface models (RAP + HRRR + RTMA, density-balanced)...")

    grid_lon = np.arange(extent[0]-0.5, extent[1]+0.5, 0.025)
    grid_lat = np.arange(extent[2]-0.5, extent[3]+0.5, 0.025)
    grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)

    pts, temps, dews, us, vs, press = [], [], [], [], [], []

    def add(data_dict, step, label):
        """Subsample this model by `step` and append its points + fields. Missing
        fields are filled with NaN so every list stays aligned with `pts`; the
        interpolator drops the NaNs per-field."""
        if not data_dict:
            return
        lon = np.asarray(data_dict['lon'])
        lat = np.asarray(data_dict['lat'])
        tmp = data_dict.get('temp')
        tmp = np.asarray(tmp) if tmp is not None else None
        # Some THREDDS configs hand back 1-D lon/lat with a 2-D field -> mesh it.
        if lon.ndim == 1 and tmp is not None and tmp.ndim == 2:
            lon, lat = np.meshgrid(lon, lat)
        lon = lon[::step, ::step].flatten()
        lat = lat[::step, ::step].flatten()
        lon = np.where(lon > 180, lon - 360, lon)

        def sub(name):
            v = data_dict.get(name)
            if v is None:
                return None
            return np.ma.filled(np.asarray(v)[::step, ::step].flatten(), np.nan)

        t = sub('temp')
        if t is None:
            return
        n = np.full_like(t, np.nan)
        pts.append(np.column_stack((lon, lat)))
        temps.append(t)
        dews.append(sub('dew')   if sub('dew')   is not None else n)
        us.append(sub('u')       if sub('u')     is not None else n)
        vs.append(sub('v')       if sub('v')     is not None else n)
        press.append(sub('pressure') if sub('pressure') is not None else n)
        logging.info(f"Added {label} points (step={step}, {t.size} kept).")

    add(rap_data, 1, "RAP")
    add(hrrr_data, 3, "HRRR")
    add(rtma_data, 3, "RTMA")

    if not pts:
        logging.error("CRITICAL: No model data available for blend.")
        return None, None, None, None, None, None, None

    all_pts = np.vstack(pts)
    all_t = np.concatenate(temps)
    all_d = np.concatenate(dews)
    all_u = np.concatenate(us)
    all_v = np.concatenate(vs)
    all_p = np.concatenate(press)
    logging.info(f"Blending {len(all_pts)} density-balanced model points...")

    def interp(vals, sigma=0.5):
        m = ~np.isnan(vals)                 # only points where this field exists
        if not np.any(m):
            return None
        p, v = all_pts[m], vals[m]
        res = griddata(p, v, (grid_x, grid_y), method='linear')
        nan = np.isnan(res)
        if np.any(nan):
            res[nan] = griddata(p, v, (grid_x[nan], grid_y[nan]), method='nearest')
        return gaussian_filter(res, sigma=sigma)

    try:
        g_temp = interp(all_t)
        g_dew  = interp(all_d)
        g_u    = interp(all_u)
        g_v    = interp(all_v)
        # Slightly higher sigma on pressure so isobars don't look like static noise.
        g_p    = interp(all_p, sigma=1.0)
        return grid_y, grid_x, g_temp, g_dew, g_u, g_v, g_p
    except Exception as e:
        logging.error(f"Blend failed: {e}")
        return None, None, None, None, None, None, None

# ==========================================
# --- NEW: NAVY / MARINE MODULE ---
# ==========================================

def calc_marine_physics(water_temp_k, water_u, water_v, air_temp_f, air_dew_f, wind_speed_kts):
    """
    Calculates Latent Heat Flux potential and Ocean Vorticity (Upwelling).
    FIXED: Correctly extracts partial derivatives for vorticity math.
    """
    # 1. Vorticity Calculation (dv/dx - du/dy)
    # np.gradient returns [gradient_y, gradient_x] for a 2D array
    
    # Get gradients of V (Northward current)
    grad_v = np.gradient(water_v)
    dv_dx = grad_v[1] # The change in V as you move East
    
    # Get gradients of U (Eastward current)
    grad_u = np.gradient(water_u)
    du_dy = grad_u[0] # The change in U as you move North
    
    # Vorticity = dv/dx - du/dy
    # Positive (Red) = Cyclonic (Counter-Clockwise) -> Potential Upwelling
    vorticity = dv_dx - du_dy

    # 2. Latent Heat Flux Potential (The "Energy Suck")
    # Convert Water to Celsius (assuming input is Kelvin)
    water_c = water_temp_k - 273.15
    
    # Convert Air Temp to Celsius
    air_c = (air_temp_f - 32) * 5/9
    
    # Simple Bulk Formula approximation: (WaterT - AirT) * WindSpeed
    # This shows where cold dry air is ripping heat off warm water
    # 0.514 converts Knots to m/s
    flux_potential = (water_c - air_c) * (wind_speed_kts * 0.514) 
    
    return vorticity, flux_potential, water_c
    
    return vorticity, flux_potential, water_c

def fetch_ncom_data(extent):
    """
    Fetches MARINE Data via NOAA RTOFS (Direct Download bypass for SCN 25-81).
    """
    import netCDF4 as nc
    import time
    
    print("\n--- MARINE DATA FETCH (RTOFS Direct Download with Cache) ---")
    logging.info("Attempting to fetch RTOFS data via direct HTTPS...")

    # Use the script's global cache directory if available
    cache_folder = CACHE_DIR if CACHE_DIR else "cache"
    if not os.path.exists(cache_folder):
        os.makedirs(cache_folder, exist_ok=True)
        
    temp_file = os.path.join(cache_folder, "rtofs_today.nc")
    download_needed = True

    # 1. Check Cache
    if os.path.exists(temp_file):
        file_age = time.time() - os.path.getmtime(temp_file)
        file_size = os.path.getsize(temp_file)
        
        if file_age < 43200 and file_size > 10000000:
            print(f"• Found valid cached RTOFS data ({int(file_age/60)} mins old). Skipping download.", flush=True)
            download_needed = False
        else:
            print("• Cached file is old or corrupted. Redownloading...", flush=True)
            try: os.remove(temp_file)
            except: pass

    # 2. Download (If needed)
    if download_needed:
        today = datetime.now(timezone.utc)
        dates_to_try = [today, today - timedelta(days=1), today - timedelta(days=2)]
        
        session = requests.Session()
        session.headers.update({'User-Agent': 'Mozilla/5.0 WeatherMapBot/1.0'})

        files_to_try = [
            "rtofs_glo_2ds_f000_prog.nc", 
            "rtofs_glo_2ds_f024_prog.nc", 
            "rtofs_glo_2ds.f000.nc",       
            "rtofs_glo_2ds.f024.nc"        
        ]

        success = False
        for date_obj in dates_to_try:
            if success: break
            date_str = date_obj.strftime('%Y%m%d')
            base_url = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/rtofs/prod/rtofs.{date_str}"

            for filename in files_to_try:
                url = f"{base_url}/{filename}"
                print(f"• Trying {filename} for {date_str}", flush=True)

                try:
                    head = session.head(url, timeout=10)
                    if head.status_code != 200:
                        print("• Not found.", flush=True)
                        continue

                    total = int(head.headers.get('Content-Length', 0) or 0)
                    print(f"• Downloading RTOFS ({total/1e6:.0f} MB)...", flush=True)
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
                                    print(f"• RTOFS: {done/1e6:.0f}/{total/1e6:.0f} MB{pct} at {rate:.0f} KB/s", flush=True)
                        success = True
                        print(f"• RTOFS download done ({done/1e6:.0f} MB in {time.time()-t0:.0f}s).", flush=True)
                        break
                    else:
                        print(f"• Failed (Status: {r.status_code}).", flush=True)
                        continue

                except Exception as e:
                    print(f"• Error ({e}).", flush=True)
                    if os.path.exists(temp_file):
                        try: os.remove(temp_file)
                        except: pass
                    continue

        if not success:
            print("• All direct downloads failed.")
            return None, None, None, None, None, None

    # 3. Extraction
    print("Extracting...", end=" ", flush=True)
    try:
        ds = nc.Dataset(temp_file, 'r')

        lat_var = next((v for v in ['lat', 'Latitude', 'latitude'] if v in ds.variables), None)
        lon_var = next((v for v in ['lon', 'Longitude', 'longitude'] if v in ds.variables), None)

        lats_raw = ds.variables[lat_var][:]
        lons_raw = ds.variables[lon_var][:]
        lons_raw = np.where(lons_raw > 180, lons_raw - 360, lons_raw)

        lat_min, lat_max = extent[2] - 2, extent[3] + 2
        lon_min, lon_max = extent[0] - 2, extent[1] + 2

        if lats_raw.ndim == 2:
            mask = (lats_raw >= lat_min) & (lats_raw <= lat_max) & \
                   (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs, x_idxs = np.where(mask)
        else:
            y_mask = (lats_raw >= lat_min) & (lats_raw <= lat_max)
            x_mask = (lons_raw >= lon_min) & (lons_raw <= lon_max)
            y_idxs = np.where(y_mask)[0]
            x_idxs = np.where(x_mask)[0]

        if len(y_idxs) == 0 or len(x_idxs) == 0:
            print("Extent not in grid.")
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

        sst_var = next((v for v in ['sst', 'SST', 'temperature', 'temp'] if v in ds.variables), None)
        u_var   = next((v for v in ['u_velocity', 'u', 'water_u'] if v in ds.variables), None)
        v_var   = next((v for v in ['v_velocity', 'v', 'water_v'] if v in ds.variables), None)
        sal_var = next((v for v in ['sss', 'SSS', 'salinity'] if v in ds.variables), None)

        def safe_slice(vname):
            if not vname: return None
            var_obj = ds.variables[vname]
            ndim = len(var_obj.shape)
            if ndim == 2: return var_obj[y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 3: return var_obj[0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            if ndim == 4: return var_obj[0, 0, y_min_idx:y_max_idx+1, x_min_idx:x_max_idx+1]
            return None

        w_temp = safe_slice(sst_var)
        if w_temp is None: w_temp = np.full(lats.shape, np.nan, dtype=np.float32)
        else: w_temp = np.asarray(w_temp, dtype=np.float32)

        w_u = safe_slice(u_var)
        if w_u is None: w_u = np.full_like(w_temp, np.nan)
        else: w_u = np.asarray(w_u, dtype=np.float32)

        w_v = safe_slice(v_var)
        if w_v is None: w_v = np.full_like(w_temp, np.nan)
        else: w_v = np.asarray(w_v, dtype=np.float32)

        salinity = safe_slice(sal_var)
        if salinity is None: salinity = np.full_like(w_temp, np.nan)
        else: salinity = np.asarray(salinity, dtype=np.float32)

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

# --- Main Map Generation Task ---
def fetch_rap_data(extent):
    """
    Fetches MSLP from the RAP model.
    Robustly handles variable name changes and forces Lat/Lon generation.
    """
    logging.info("Fetching RAP model data for Isobars...")
    try:
        buffer = 3.0
        bbox = [extent[2]-buffer, extent[3]+buffer, extent[0]-buffer, extent[1]+buffer] 
        
        cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/latest.xml')
        ds = cat.datasets[0] 
        ncss = ds.subset()
        
        # 1. SMART PRESSURE DETECTION
        available_vars = ncss.variables
        candidates = ['MSLP_MAPS_System_Reduction_msl', 'Pressure_reduced_to_MSL_msl', 'MSL_pressure_surface', 'Pressure_msl']
        var_name = next((c for c in candidates if c in available_vars), None)
        
        if var_name is None:
            logging.error(f"RAP Fetch Failed: No MSLP variable found in {available_vars}")
            return None, None, None

        logging.info(f"Using RAP variable: {var_name}")

        # 2. QUERY
        query = ncss.query()
        query.lonlat_box(north=bbox[1], south=bbox[0], east=bbox[3], west=bbox[2])
        query.accept('netcdf4')
        query.variables(var_name)
        
        # --- FIX: FORCE SERVER TO SEND LAT/LON ARRAYS ---
        query.add_lonlat(True) 
        # ------------------------------------------------
        
        data = ncss.get_data(query)
        
        # 3. SMART COORDINATE DETECTION
        # Look for the new 2D coordinates that add_lonlat(True) generates
        # Usually named 'lat', 'latitude', 'grid_lat', etc.
        lat_var = next((v for v in data.variables if 'lat' in v.lower()), None)
        lon_var = next((v for v in data.variables if 'lon' in v.lower()), None)
        
        if not lat_var or not lon_var:
             logging.error(f"RAP Fetch Failed: Could not identify lat/lon variables even with add_lonlat. Available: {list(data.variables.keys())}")
             return None, None, None

        # Parse Data
        p_pa = data.variables[var_name][:].squeeze()
        lat = data.variables[lat_var][:]
        lon = data.variables[lon_var][:]
        
        # Convert Pa -> mb
        p_mb = p_pa / 100.0
        p_mb = gaussian_filter(p_mb, sigma=1.0)
        
        logging.info(f"RAP data success. Shape: {p_mb.shape}")
        return lat, lon, p_mb

    except Exception as e:
        logging.error(f"Failed to fetch RAP data: {e}")
        return None, None, None

def fetch_and_plot_wpc_pressure_centers(ax, rap_data=None):
    """
    Fetches NWS High/Low Pressure Centers via ArcGIS API.
    V2 Updated: Adds console printing to prevent "stuck" feeling.
    """
    import geopandas as gpd
    from matplotlib.offsetbox import AnnotationBbox, TextArea, OffsetImage, VPacker
    import matplotlib.patheffects as pe
    from shapely.geometry import Polygon

    print("\n" + "="*40)
    print(" 🔵 FETCHING PRESSURE CENTERS (WPC) ")
    print("="*40)
    logging.info("Fetching WPC Pressure Centers (ArcGIS Source)...")
    
    # --- CONFIGURATION ---
    # Update these paths if your icons are elsewhere
    ICON_PATHS = {
        'H': _os.path.join(fb_paths.BASE_DIR, 'icons', 'high.png'),
        'L': _os.path.join(fb_paths.BASE_DIR, 'icons', 'low.png')
    }
    ICON_ZOOM = 0.15 

    base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
    layers_to_scan = [0, 1, 2, 3] 
    all_gdfs = []
    
    # --- 1. DOWNLOAD LOOP ---
    for layer_id in layers_to_scan:
        try:
            print(f"• Scanning Layer {layer_id}...", end=" ", flush=True)
            query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
            
            # Reduced timeout to 3s to speed up "skips"
            r = requests.get(query_url, timeout=3)
            
            if r.status_code == 200:
                data = r.json()
                if 'features' in data and data['features']:
                    gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                    points = gdf_layer[gdf_layer.geometry.type.isin(['Point', 'MultiPoint'])]
                    if not points.empty:
                        if points.crs is None: points.set_crs("EPSG:4326", allow_override=True)
                        all_gdfs.append(points)
                        print(f"Found {len(points)} items. ✅")
                    else:
                        print("No points. ⚪")
                else:
                    print("Empty. ⚪")
            else:
                print(f"HTTP {r.status_code}. ❌")
        except Exception as e:
            print("Timeout/Error. ⚠️")
            continue

    if not all_gdfs:
        print("❌ No pressure centers found.")
        return

    full_gdf = pd.concat(all_gdfs, ignore_index=True)
    
    # Auto-repair coordinates
    xmin_d, ymin_d, xmax_d, ymax_d = full_gdf.total_bounds
    if abs(xmin_d) > 180 or abs(xmax_d) > 180:
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
        except: pass

    # Filter to Map Extent
    xmin, xmax, ymin, ymax = MAP_EXTENT
    buffer_deg = 15.0 
    bbox_poly = Polygon([(xmin-buffer_deg, ymin-buffer_deg), (xmin-buffer_deg, ymax+buffer_deg), 
                         (xmax+buffer_deg, ymax+buffer_deg), (xmax+buffer_deg, ymin-buffer_deg)])
    full_gdf = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
    
    if full_gdf.empty:
        print("• No systems inside map boundary.")
        return

    # --- BUILD MODEL LOOKUP TREE (If RAP data provided) ---
    rap_tree = None
    rap_vals = None
    if rap_data:
        try:
            r_lat, r_lon, r_p = rap_data
            if r_lat is not None and r_p is not None:
                # Flatten arrays for KDTree
                pts = np.column_stack((r_lon.ravel(), r_lat.ravel()))
                rap_vals = r_p.ravel()
                from scipy.spatial import cKDTree
                rap_tree = cKDTree(pts)
        except Exception as e:
            logging.warning(f"Failed to build RAP lookup tree: {e}")

    count = 0
    print(f"• Plotting systems...", end=" ")
    
    for _, row in full_gdf.iterrows():
        try:
            # 1. IDENTIFY TYPE
            row_text = str(row.to_dict()).upper()
            sys_type = None
            color = 'black'
            
            if "HIGH" in row_text or "'TYPE': 'H'" in row_text:
                sys_type, color = 'H', 'blue'
            elif "LOW" in row_text or "'TYPE': 'L'" in row_text:
                sys_type, color = 'L', 'red'
            
            if not sys_type: continue

            # 2. GEOMETRY
            geom = row.geometry
            if geom.geom_type == 'MultiPoint': geom = geom.centroid
            lon_sys, lat_sys = geom.x, geom.y

            # Clamp Logic
            plot_lon = max(xmin, min(lon_sys, xmax))
            plot_lat = max(ymin, min(lat_sys, ymax))
            
            pressure_val = "U"
            
            # 3a. PRIORITY: CALCULATE FROM MODEL (RAP)
            if rap_tree:
                dist, idx = rap_tree.query([lon_sys, lat_sys])
                if dist < 1.5:
                    pressure_val = int(round(rap_vals[idx]))
            
            # 3b. FALLBACK: TEXT SCANNER
            if pressure_val == "U":
                row_data = row.to_dict()
                if 'geometry' in row_data: del row_data['geometry']
                for col_name, val in row_data.items():
                    if 'ID' in str(col_name).upper() and 'GUID' not in str(col_name).upper(): continue
                    val_str = str(val).strip()
                    numbers = re.findall(r'\b(\d{3,4}(?:\.\d+)?)\b', val_str)
                    for num_str in numbers:
                        try:
                            f_val = float(num_str)
                            if 850 <= f_val <= 1100:
                                pressure_val = int(round(f_val))
                                break
                        except: continue
                    if pressure_val != "U": break

            # 4. PLOT (IMAGE + TEXT STACK)
            label_text = f"{pressure_val} hPa" if pressure_val != "U" else "U"
            
            text_area = TextArea(label_text, textprops=dict(
                color='black', fontsize=11, fontweight='bold',
                path_effects=[pe.withStroke(linewidth=2.5, foreground='white')]
            ))
            
            # Try to load the Custom Icon
            icon_path = ICON_PATHS.get(sys_type)
            final_artist = None
            
            if icon_path and os.path.exists(icon_path):
                try:
                    img_arr = plt.imread(icon_path)
                    image_box = OffsetImage(img_arr, zoom=ICON_ZOOM)
                    packed_box = VPacker(children=[image_box, text_area], align="center", pad=0, sep=2)
                    final_artist = AnnotationBbox(packed_box, (plot_lon, plot_lat), 
                                                  frameon=False, pad=0.0, zorder=16)
                except Exception: pass
            
            # Fallback: Text only
            if final_artist is None:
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

        except Exception: continue
            
    print(f"Done. Plotted {count} Pressure Centers. ✅")

def fetch_and_plot_wpc_fronts(ax):
    """
    Fetches WPC Fronts via ArcGIS API.
    Scans multiple layers (1-6) to ensure both Fronts and Troughs are caught,
    then combines them before plotting.
    """
    logging.info("Fetching WPC Fronts (ArcGIS Source)...")
    print("\n--- FETCHING FRONTS (ARCGIS API) ---")
    
    base_url = "https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/natl_fcst_wx_chart/MapServer"
    
    # We scan layers 1 through 6 to catch Highs, Lows, Fronts, and Troughs.
    layers_to_scan = [1, 2, 3, 4, 5, 6] 
    all_gdfs = []
    
    for layer_id in layers_to_scan:
        try:
            print(f"• Scanning Layer {layer_id}...", end=" ")
            query_url = f"{base_url}/{layer_id}/query?where=1%3D1&outFields=*&f=geojson&outSR=4326"
            
            r = requests.get(query_url, timeout=5)
            if r.status_code != 200:
                print(f"HTTP {r.status_code}. ❌")
                continue
                
            data = r.json()
            if 'features' in data and data['features']:
                gdf_layer = gpd.GeoDataFrame.from_features(data['features'])
                if not gdf_layer.empty:
                    if gdf_layer.crs is None: gdf_layer.set_crs("EPSG:4326", allow_override=True)
                    all_gdfs.append(gdf_layer)
                    print(f"Found {len(gdf_layer)} items. ✅")
                else:
                    print("Empty. ⚪")
            else:
                print("Empty. ⚪")
        except Exception: 
            print("Error. ⚠️")
            continue

    if not all_gdfs:
        print("❌ Could not find frontal data on any scanned layer.")
        return

    full_gdf = pd.concat(all_gdfs, ignore_index=True)
    
    xmin_d, ymin_d, xmax_d, ymax_d = full_gdf.total_bounds
    if abs(xmin_d) > 180 or abs(xmax_d) > 180:
        print("• ⚠️ Converting Web Mercator to Lat/Lon...", end=" ")
        try:
            full_gdf.crs = "EPSG:3857"
            full_gdf = full_gdf.to_crs("EPSG:4326")
            print("Done. ✅")
        except: pass

    try:
        xmin, xmax, ymin, ymax = MAP_EXTENT
        bbox_poly = Polygon([(xmin-10, ymin-10), (xmin-10, ymax+10), (xmax+10, ymax+10), (xmax+10, ymin-10)])
        
        gdf_clipped = full_gdf[full_gdf.geometry.intersects(bbox_poly)]
        
        if gdf_clipped.empty:
            print(f"• No fronts found inside AL area.")
            return
        
        count = 0
        def get_style(feature_type):
            ft = str(feature_type).upper()
            # --- ZORDER SET TO 15 ---
            base_style = {'zorder': 15}
            
            if 'COLD' in ft: return {**base_style, 'color': 'blue', 'lw': 2.5, 'path_effects': [ColdFront(size=6, spacing=1.0)]}
            elif 'WARM' in ft: return {**base_style, 'color': 'red', 'lw': 2.5, 'path_effects': [WarmFront(size=6, spacing=1.0)]}
            elif 'STAT' in ft: return {**base_style, 'color': 'red', 'lw': 2.5, 'path_effects': [StationaryFront(size=6, spacing=1.0)]}
            elif 'OCCL' in ft: return {**base_style, 'color': 'purple', 'lw': 2.5, 'path_effects': [OccludedFront(size=6, spacing=1.0)]}
            elif 'TROF' in ft or 'TROUGH' in ft: return {**base_style, 'color': '#FF8C00', 'lw': 2.0, 'linestyle': '--', 'dashes': (5, 5)}
            elif 'DRY' in ft: return {**base_style, 'color': 'brown', 'lw': 2.0, 'linestyle': '-', 'dashes': (5, 5)}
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
                    count += 1

        print(f"✅ Plotted {count} frontal features.\n")

    except Exception as e:
        print(f"❌ Error plotting: {e}")

def get_glossy_badge_array(text_str, height_px=40):
    """
    Generates a Glossy Black 'Hotdog Style' button sized to fit the text.
    Returns a numpy array (H, W, 3).
    """
    # 1. Estimate Width based on character count
    # Approx 12 pixels per char + padding
    width_px = max(60, int(len(text_str) * 12) + 20)
    
    # 2. Create Vertical Gradient (Top to Bottom)
    # We want the shine to run horizontally, so colors change vertically.
    # Top: White/Grey -> Middle: Black -> Bottom: Grey
    
    # Gradient Logic (Manual implementation to ensure correct orientation for OffsetImage)
    # Top Highlight
    c_top = (0.4, 0.4, 0.4)    # Dark Grey
    c_mid_upper = (0.1, 0.1, 0.1)  # Near Black
    c_mid_lower = (0.0, 0.0, 0.0)  # Pure Black
    c_bot = (0.15, 0.15, 0.15) # Bottom Reflection
    
    half_n = height_px // 2
    
    R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half_n),
                        np.linspace(c_mid_lower[0], c_bot[0], half_n)])
    G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half_n),
                        np.linspace(c_mid_lower[1], c_bot[1], half_n)])
    B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half_n),
                        np.linspace(c_mid_lower[2], c_bot[2], half_n)])
    
    # Stack to (H, 1, 3) -> A single vertical column
    col_vector = np.dstack((R, G, B)) 
    
    # 3. Tile Horizontally to create the bar width
    # Result shape: (H, W, 3)
    img_array = np.tile(col_vector, (1, width_px, 1))
    
    return img_array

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
                # CHANGED ALPHA FROM 0.5 TO 1.0 TO MATCH FORECAST SCRIPT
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
        lakes_feature = cfeature.NaturalEarthFeature(
            category='physical', name='lakes', scale='10m',
            facecolor='#4682B4', edgecolor='none', alpha=0.6
        )
        # Zorder 1.6 puts it just above the Temperature Fill (1.5) but below others
        ax.add_feature(lakes_feature, zorder=1.6)
    except Exception as e:
        logging.warning(f"Error adding lakes: {e}")

    # --- 2. RIVERS (Visual + Labels) ---
    # We use ShapeReader to get attributes (names) for labeling
    try:
        shp_path = shpreader.natural_earth(resolution='10m', category='physical', name='rivers_lake_centerlines')
        reader = shpreader.Reader(shp_path)
        
        # List of rivers we specifically want to label if found
        # (Combined with scalerank check to filter out tiny creeks)
        target_rivers = [
            "Sacramento", "San Joaquin", "Klamath", "Colorado", "Feather", "Kern", "Salinas", "Eel", "Pit", "Trinity"
        ]
        
        count = 0
        for record in reader.records():
            geo = record.geometry
            bounds = geo.bounds # (minx, miny, maxx, maxy)
            
            # 1. Spatial Filter: Skip if completely outside map extent
            if (bounds[2] < extent[0] or bounds[0] > extent[1] or 
                bounds[3] < extent[2] or bounds[1] > extent[3]):
                continue

            # 2. Extract Info
            name = record.attributes.get('name_en', record.attributes.get('name', ''))
            scalerank = record.attributes.get('scalerank', 10)
            
            # 3. Filter: Only plot rivers with Rank <= 8 (avoids too much clutter)
            if scalerank > 8: continue

            # 4. Style Logic
            # Major rivers get thicker lines
            lw = 1.0 if scalerank <= 5 else 0.5
            color = '#4682B4' # Steel Blue
            
            # Plot the River Line
            # Zorder 1.7 ensures it sits on top of lakes and temp contours
            ax.add_geometries([geo], ccrs.PlateCarree(), 
                              facecolor='none', edgecolor=color, linewidth=lw, 
                              zorder=1.7, alpha=0.8)

            # 5. Labeling Logic
            # We only label if it's a "Target River" OR a very major river (Rank <= 4)
            # AND if we haven't labeled it too many times (rudimentary check omitted for simplicity)
            should_label = (name and (name in target_rivers or scalerank <= 4))
            
            if should_label:
                # Find a point to place the label.
                # 'interpolate(0.5)' finds the midpoint of the line segment.
                # We check if that specific point is visible on the map.
                midpoint = geo.interpolate(0.5, normalized=True)
                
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
    
def create_glossy_square_icon(hex_color, size=30):
    """
    Generates a shiny, glass-effect square icon with a black border.
    Returns a numpy array (size, size, 4) suitable for OffsetImage.
    """
    # 1. Base Color
    r, g, b = mcolors.to_rgb(hex_color)
    
    # Initialize array (RGBA)
    icon = np.zeros((size, size, 4))
    
    # 2. Fill Base Color (Solid)
    icon[:, :, 0] = r
    icon[:, :, 1] = g
    icon[:, :, 2] = b
    icon[:, :, 3] = 1.0 # Alpha
    
    # 3. Create Gradients for "Glass/Gel" Effect
    # Vertical indices
    y_indices = np.linspace(0, 1, size).reshape(-1, 1)
    
    # -- Top Half (Reflection) --
    # Fades from White (strong) to Transparent
    # We apply this to the top 45% of pixels
    horizon = int(size * 0.45)
    
    # White highlight strength (0.0 to 1.0)
    top_highlight = np.linspace(0.6, 0.1, horizon).reshape(-1, 1)
    
    # Apply white blend to RGB channels
    # NewColor = OldColor * (1 - Alpha) + White * Alpha
    for i in range(3):
        icon[:horizon, :, i] = icon[:horizon, :, i] * (1 - top_highlight) + 1.0 * top_highlight

    # -- Horizon Line (Sharp Darkening) --
    # A dark line right at the middle to simulate the "horizon" reflection
    mid_start = horizon
    mid_end = int(size * 0.55)
    icon[mid_start:mid_end, :, :3] *= 0.85 # Darken slightly
    
    # -- Bottom Half (Shadow) --
    # Fades from Base to Darker Base
    bottom_h = size - mid_end
    shadow_grad = np.linspace(0.0, 0.3, bottom_h).reshape(-1, 1)
    
    # Darken RGB channels
    for i in range(3):
        icon[mid_end:, :, i] *= (1 - shadow_grad)

    # 4. Black Border (1px)
    border_color = [0, 0, 0, 1.0]
    icon[0, :] = border_color  # Top
    icon[-1, :] = border_color # Bottom
    icon[:, 0] = border_color  # Left
    icon[:, -1] = border_color # Right
    
    return icon

# ==========================================
# --- NEW: GDOT RWIS FETCHER ---
# ==========================================

def compass_to_degrees(compass_str):
    """Converts compass strings (N, NNE, SE) to degrees."""
    if not compass_str or not isinstance(compass_str, str):
        return None
    
    mapping = {
        'N': 0, 'NNE': 22.5, 'NE': 45, 'ENE': 67.5,
        'E': 90, 'ESE': 112.5, 'SE': 135, 'SSE': 157.5,
        'S': 180, 'SSW': 202.5, 'SW': 225, 'WSW': 247.5,
        'W': 270, 'WNW': 292.5, 'NW': 315, 'NNW': 337.5
    }
    return mapping.get(compass_str.upper().strip())

def fetch_gdot_rwis_data():
    """
    Road Weather Station (RWIS) fetch. The upstream ArcGIS FeatureServer is a
    Georgia-DOT-only feed, so it is disabled on the California map (it would drop
    stray Georgia road-temp readings near the state line). Returns an empty
    list; wire an FDOT / RITIS RWIS endpoint here to re-enable the road layer.
    """
    logging.info("FDOT RWIS not wired for California; skipping road-weather stations.")
    return []
    # --- Legacy Georgia GDOT fetch (dead code below, kept for reference) ---
    logging.info("Fetching GDOT RWIS data...")
    url = "https://services1.arcgis.com/2iUE8l8JKrP2tygQ/ArcGIS/rest/services/GDOT_Road_Weather_Stations/FeatureServer/0/query"
    
    params = {
        'where': '1=1',
        'outFields': '*',
        'f': 'geojson'
    }
    
    stations = []
    try:
        r = requests.get(url, params=params, timeout=10)
        if r.status_code == 200:
            data = r.json()
            for feature in data.get('features', []):
                props = feature.get('properties', {})
                geom = feature.get('geometry', {})
                
                # Validation: Needs valid coords and Air Temp
                if not geom or not geom.get('coordinates'): continue
                if props.get('TMPF') is None: continue
                
                lon, lat = geom['coordinates']
                
                # Parse Wind (Convert "NW" -> 315)
                wdir_str = props.get('WDIR')
                wdir_deg = compass_to_degrees(wdir_str)
                
                # Parse Dewpoint (Sometimes missing)
                dew = props.get('DPTF')
                
                # Build the station dict compatible with your existing script
                station = {
                    "station_id": props.get('NAME', 'GDOT_UNK'), # e.g. "I85_SR74..."
                    "name": "GDOT Station",
                    "lat": lat,
                    "lon": lon,
                    "temp_f": float(props['TMPF']),  # AIR Temp (for contours)
                    "dew_point_f": float(dew) if dew is not None else None,
                    "wind_dir": wdir_deg,
                    "wind_spd": props.get('WSPD'),   # Assuming Knots based on NWS standard
                    
                    # --- SPECIAL GDOT FIELDS ---
                    "road_temp": props.get('ROADT'),      # The Pavement Temp
                    "road_state": props.get('ROADSTATE'), # "Dry", "Wet", etc.
                    "source": "GDOT"
                }
                stations.append(station)
                
            logging.info(f"Fetched {len(stations)} GDOT stations.")
            return stations
            
    except Exception as e:
        logging.warning(f"Failed to fetch GDOT data: {e}")
        return []

def create_glossy_round_icon(hex_color, size=32):
    """
    Generates a spherical 'Glass Marble' icon.
    FIXED: Cleans corners to prevent square artifacts during zooming.
    """
    # 1. Setup Grid
    y, x = np.ogrid[:size, :size]
    center = (size - 1) / 2.0
    dist_from_center = np.sqrt((x - center)**2 + (y - center)**2)
    radius = size / 2.0

    # 2. Base Color
    r, g, b = mcolors.to_rgb(hex_color)
    icon = np.zeros((size, size, 4))
    
    # 3. Circular Mask (Anti-aliased soft edge)
    mask = np.clip(radius - dist_from_center, 0, 1)
    
    # 4. Fill Base (Pre-multiply alpha for clean edges)
    icon[:, :, 0] = r * mask
    icon[:, :, 1] = g * mask
    icon[:, :, 2] = b * mask
    icon[:, :, 3] = mask 

    # 5. "Orb" Shading (Radial Gradient)
    edge_shadow = (dist_from_center / radius) ** 3 
    shadow_intensity = 0.4
    
    for i in range(3):
        # Only darken where mask > 0 to avoid dirtying the transparent corners
        icon[:, :, i] *= (1.0 - (edge_shadow * shadow_intensity))

    # 6. Specular Highlight (The "Glass" Reflection)
    highlight_y = size * 0.25
    highlight_x = size * 0.5
    highlight_dist = np.sqrt(((x - highlight_x)*0.8)**2 + ((y - highlight_y)*1.5)**2)
    glare = np.clip(1.0 - (highlight_dist / (size * 0.4)), 0, 1) ** 3
    
    # Apply White Glare
    for i in range(3):
        icon[:, :, i] = icon[:, :, i] * (1 - glare) + (1.0 * glare * mask)

    # 7. Black Border Ring
    border_mask = np.clip(dist_from_center - (radius - 1.5), 0, 1)
    final_border = border_mask * mask
    
    for i in range(3):
        icon[:, :, i] = icon[:, :, i] * (1 - final_border)
        
    return icon

def fetch_and_plot_gdot_urban_areas(ax):
    """
    Fetches and plots official GDOT Adjusted Urban Areas from the production server.
    MATCHED TO FORECAST MAP STYLING:
    Uses a deep charcoal 'footprint' with a specific z-order to ensure 
    visibility on top of hillshaded terrain but below weather data.
    """
    # The GDOT "Adjusted Urban Areas" layer is a Georgia-DOT-only feed; skip it
    # on the California map so no Georgia urban footprints tint the panhandle
    # border. Wire an FDOT / Census Urban Areas GeoJSON layer here to re-enable.
    return
    cache_filename = "gdot_urban_areas_production.pkl"
    source_label = "GDOT Urban Areas"

    # 1. Check local cache (30-day persistence)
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
                features = r.json().get('features', [])
                if features:
                    save_pickle_cache(cache_filename, features)
                    log_status(source_label, hit=False, success=True)
                else:
                    return
            else:
                return
        except Exception:
            return

    # --- VISUAL CONFIGURATION (MATCHED TO FORECAST SCRIPT) ---
    # Color: #111111 (Deep Charcoal)
    # Z-Order: 0.6 
    # This places it exactly above the Terrain (0.5) so it 'tints' the hills
    # but stays below the Satellite IR (1.0) and Temp Contours (1.5).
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
                # Coordinate cleaning for ArcGIS nesting
                ring = poly_coords[0]
                
                poly_patch = mpatches.Polygon(
                    ring, 
                    closed=True, 
                    transform=ccrs.PlateCarree(),
                    facecolor=face_color, 
                    edgecolor='none', 
                    alpha=alpha_val,
                    zorder=z_order  
                )
                ax.add_patch(poly_patch)
                count += 1
            except Exception:
                continue
            
    logging.info(f"Successfully plotted {count} production {source_label} segments.")

# ===========================================================================
# SHARED HELPERS FOR THE SINGLE-PURPOSE SC MAPS (sc_spc.py / sc_wwa.py)
# These let the focused maps reuse the exact FrostByte GA base geography +
# header + save convention without duplicating it, so they stay visually
# identical to the main map minus the busy data layers.
# ===========================================================================
def _plot_reference_cities(ax, clip_patch=None):
    """Lightweight city reference stars + cyan name badges (no data boxes / no
    collision solver) so the single-purpose SPC/WWA maps stay oriented without
    the heavy station-label machinery of the main map."""
    for city_name, (lat, lon, icao) in CITIES.items():
        ax.scatter(lon, lat, s=90, facecolor='black', edgecolor='white', linewidth=1.2,
                   marker='*', transform=ccrs.PlateCarree(), zorder=20)
        ha = CUSTOM_LAYOUTS.get(city_name, {}).get('ha', 'left')
        dx = 0.06 if ha == 'left' else -0.06
        ax.text(lon + dx, lat, city_name.upper(), ha=ha, va='center',
                color=HEADER_ACCENT, fontsize=10, fontweight='bold',
                transform=ccrs.PlateCarree(), zorder=21, clip_on=True,
                bbox=dict(boxstyle="round,pad=0.25", facecolor='black',
                          edgecolor=HEADER_ACCENT, linewidth=1, alpha=0.9),
                path_effects=[pe.withStroke(linewidth=2, foreground='black'), pe.Normal()])


_CA_POLYGON_CACHE = [None]


def get_california_polygon():
    """California's state boundary as a shapely (Multi)Polygon in lon/lat (Natural
    Earth 10m admin-1), cached for the process. Used both for the 'spotlight'
    veil that grays non-AL areas and for clipping the WWA map to AL only.
    Returns None if the boundary can't be loaded."""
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
    """Gray 'spotlight' veil over everything OUTSIDE California: a translucent patch
    shaped like the map rectangle minus the AL boundary, so AL reads bright while
    the neighboring states (and any data drawn over them -- temp fill, radar,
    outlooks) are dimmed toward the background. Drawn at a high zorder so it sits
    above the areal data + base geography but below the station cards / labels /
    legends, which stay crisp everywhere. No-op if the GA polygon can't load."""
    ga_poly = get_california_polygon()
    if ga_poly is None:
        return
    try:
        from shapely.geometry import box
        rect = box(extent[0], extent[2], extent[1], extent[3])
        veil = rect.difference(ga_poly)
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
        logging.warning(f"Non-AL veil failed: {e}")


def build_ca_base_map(main_title, sub_title, header_bg=HEADER_ACCENT,
                      header_text='white', right_badge="LIVE", add_cities=True,
                      shield_zorder=3.5):
    """Construct the shared FrostByte GA base map and return (fig, ax, clip_patch).

    Mirrors the base-geography stack of generate_california_weather_map (glossy
    header, ocean, hillshaded terrain, rivers/lakes, GDOT urban tint, counties,
    states, highways, interstate shields, gridlines, cyan frame) so the focused
    single-purpose maps look like the same product with only their own data
    layer drawn on top."""
    # landscape canvas sized to hug the drawn map (CA extent is wide —
    # on the old square canvas ~1/3 of the width was dead #333 background).
    fig = plt.figure(figsize=(15.0, 15.35), facecolor=FIG_BG_COLOR)
    text_outline = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]
    draw_broadcast_header(fig, main_title, sub_title, right_badge_text=right_badge,
                          title_bg_color=header_bg, title_text_color=header_text)

    # Slot sized so the equal-aspect drawn map fills it exactly (8.51in wide at
    # the 0.73x16in height): no letterbox slack inside the slot.
    map_x, map_y, map_w, map_h = 0.095, 0.06, 0.83, 0.74
    ax = fig.add_axes([map_x, map_y, map_w, map_h], projection=ccrs.PlateCarree())
    ax.set_extent(MAP_EXTENT, crs=ccrs.PlateCarree())

    rect_poly = Polygon([(MAP_EXTENT[0], MAP_EXTENT[2]), (MAP_EXTENT[0], MAP_EXTENT[3]),
                         (MAP_EXTENT[1], MAP_EXTENT[3]), (MAP_EXTENT[1], MAP_EXTENT[2])])
    clip_patch = PathPatch(shapely_to_path(rect_poly), transform=ccrs.PlateCarree(),
                           facecolor='none', edgecolor='none')
    ax.add_patch(clip_patch)

    ax.add_feature(cfeature.OCEAN, zorder=0, facecolor=OCEAN_COLOR)
    fetch_and_plot_topography(ax, MAP_EXTENT)
    add_rivers_and_lakes(ax, MAP_EXTENT)
    fetch_and_plot_gdot_urban_areas(ax)

    ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
    ax.add_feature(cfeature.STATES, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    try:
        counties_feature = USCOUNTIES.with_scale('20m')
        cp = ax.add_feature(counties_feature, edgecolor=COUNTY_BORDER_COLOR, facecolor="none",
                            linewidth=1.2, linestyle='-.', zorder=2, alpha=0.8)
        if clip_patch: cp.set_clip_path(clip_patch)
    except Exception:
        pass
    try:
        # The road net: per-state TIGER primary+secondary where that
        # state's file is installed -- the SAME geometry
        # draw_interstate_shields places markers on, so a shield sits on
        # its line rather than beside it -- and Natural Earth's 10m roads
        # as the fallback for a state without one.
        import fb_shields as _fb_shields
        _fb_shields.draw_road_net(ax, MAP_EXTENT, MAJOR_ROAD_COLOR,
                                  SECONDARY_ROAD_COLOR, zorder=3,
                                  major_lw=1.5, secondary_lw=1.0,
                                  clip_patch=clip_patch)
    except Exception:
        pass
    try:
        # Hand the placer the city name badges _plot_reference_cities is about to
        # draw (below), so a shield dodges a place name instead of landing on it.
        draw_interstate_shields(ax, zorder=shield_zorder, extent=MAP_EXTENT,
                                avoid_boxes=_shield_avoid_boxes(ax) if add_cities else None)
    except Exception:
        pass

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color="#3932A0", alpha=0.8, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'path_effects': text_outline, 'fontweight': 'bold', 'color': 'white'}
    gl.ylabel_style = {'size': 10, 'path_effects': text_outline, 'fontweight': 'bold', 'color': 'white'}

    style_axes_blue_border(ax)

    # Gray 'spotlight' veil so non-AL areas (and any data over them) are dimmed.
    add_non_ca_veil(ax, MAP_EXTENT, clip_patch)

    if add_cities:
        _plot_reference_cities(ax, clip_patch)

    return fig, ax, clip_patch


def add_urban_area_legend(ax, loc='lower right', bbox_to_anchor=(0.995, 0.02)):
    """Standalone one-swatch legend naming the urban-area tint, for the
    single-purpose maps (SPC / WWA / MD). Those maps inherit the tint from the
    shared base builder, but their own legends are strictly data-driven, so an
    'Urban Area' patch sitting among risk categories or active hazards would
    read as another category. Hence its own plate.

    Anchored bottom-right on purpose: the FrostByte watermark owns bottom-left
    (fb_watermark defaults to corner='bl'), the hazard/risk legends own the top
    corners, and the winterized-radar colorbars live in the figure's left
    margin outside the axes -- bottom-right is the one clear corner on all
    three map families.

    Order-independent: it is a standalone artist, not ax.legend_, so it neither
    evicts nor is evicted by the caller's own legend (the dual-legend behaviour
    noted at the top of this file).

    Swatch is drawn denser than the map (alpha 0.55 vs 0.35) so it still reads
    as a dark footprint against the white legend plate. Never raises.
    """
    try:
        from matplotlib.legend import Legend as _MplLegend
        handle = mpatches.Patch(facecolor='#111111', edgecolor='#555555', lw=0.6,
                                alpha=0.55, label='Urban Area')
        # Built directly rather than via ax.legend(): that setter would re-point
        # ax.legend_ (evicting whatever the caller made) AND, once add_artist'd,
        # draw the plate twice -- compositing framealpha/alpha over itself, so a
        # 0.85 plate renders nearer opaque. As a plain artist it draws once and
        # is immune to any later ax.legend() call.
        leg = _MplLegend(ax, [handle], ['Urban Area'], loc=loc,
                         bbox_to_anchor=bbox_to_anchor,
                         fontsize=9, facecolor='white', framealpha=0.85,
                         edgecolor=HEADER_ACCENT, fancybox=True,
                         handletextpad=0.5, borderpad=0.35, handlelength=1.4)
        leg.set_zorder(100)
        for t in leg.get_texts():
            t.set_color(HEADER_ACCENT)
            t.set_fontweight('bold')
            t.set_path_effects([pe.withStroke(linewidth=2.0, foreground='black'),
                                pe.Normal()])
        outline_legend(leg)
        attach_legend(ax, leg)
        return leg
    except Exception as e:
        logging.warning(f"urban-area legend skipped: {e}")
        return None


def save_frostbyte_figure(fig, stem, dpi=300, panel=None):
    """Dual-save a finished figure the way the main map does: a timestamped copy
    under <project>/output/<stem>_<ts>.png and a stable <project>/<stem>.png.
    Closes the figure.

    `panel` is an optional hazard-list block (state_hazard_panel.build_block):
    its plate is rendered as a strip and concatenated BELOW the map before both
    files are written, so the map's own layout is untouched. Best-effort -- a
    plate failure can never cost the map its render."""
    try:
        root = os.path.abspath(os.path.join(SCRIPT_DIR, '..'))
    except Exception:
        root = os.getcwd()
    outdir = fb_paths.output_dir()
    if not os.path.exists(outdir):
        os.makedirs(outdir)
    ts = datetime.now().strftime('%Y-%m-%d_%H%M%S')
    # FrostByte watermark inside the map frame -- same single-hook idea.
    if draw_fig_watermark:
        draw_fig_watermark(fig)
    # Quiet creator credit, bottom-right corner -- single hook for every GA
    # product that saves through here (SPC outlook, WWA alerts).
    try:
        fig.text(0.99, 0.006, "created by: Evan J. Lane",
                 ha='right', va='bottom', fontsize=8, color='#9AA0A6', zorder=50)
    except Exception:
        pass
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    buf = io.BytesIO()
    fig.savefig(buf, format='png', facecolor=fig.get_facecolor(), dpi=dpi)
    png = buf.getvalue()
    if panel is not None:
        try:
            import state_hazard_panel as _panel
            png = _panel.compose(png, panel, dpi=dpi,
                                 facecolor=fig.get_facecolor(),
                                 width_in=fig.get_size_inches()[0])
        except Exception as _e:
            logging.warning(f"Hazard plate skipped: {_e}")
    with open(os.path.join(outdir, f"{stem}_{ts}.png"), 'wb') as f:
        f.write(png)
    stable = os.path.join(os.path.dirname(outdir), f"{stem}.png")
    with open(stable, 'wb') as f:
        f.write(png)
    plt.close(fig)
    print(f"✅ Saved: {stable}", flush=True)
    logging.info(f"Saved {stable} (+ {stem}_{ts}.png)")


def add_winterized_mrms_radar(ax, extent, clip_patch, ptype, cmaps,
                              zorder=3.5, alpha=0.85):
    """Overlay the latest MRMS composite reflectivity (from radar_mrms.py),
    recolored by HRRR categorical precip type -- the "winterization" conversion.

    The single dBZ field is split into rain / snow / ice-pellets / freezing-rain
    using the HRRR Categorical_* masks and each slice is painted with its own
    colormap (the same rain/snow/ice/fzra colormaps that drive the stacked
    colorbars). Rain uses the NWS reflectivity ramp; snow/ice/fzra get the cold
    palettes so a winter storm reads as blue/purple/pink instead of green.

        ptype  = (hrrr_lat, hrrr_lon, cat_snow, cat_ice, cat_fzra)  (any may be None)
        cmaps  = {'rain':..., 'snow':..., 'ice':..., 'fzra':...}

    Returns the radar valid time (UTC datetime) on success, else None. Never
    raises -- a radar hiccup can't break the map render."""
    # radar_mrms.py lives at the project root (one level up from "state maps/").
    proj_root = os.path.abspath(os.path.join(SCRIPT_DIR, '..'))
    if proj_root not in sys.path:
        sys.path.insert(0, proj_root)
    try:
        import radar_mrms
    except Exception as e:
        logging.warning(f"MRMS radar unavailable (import failed: {e}).")
        return None

    # 1. Fetch the latest CONUS composite reflectivity and crop to GA (+0.5 pad).
    try:
        url, fname = radar_mrms.latest_mrms_url()          # MergedReflectivityQCComposite
        valid = radar_mrms._parse_valid_time(fname)
        with tempfile.TemporaryDirectory(prefix="al_mrms_") as wd:
            grib_path = radar_mrms.download_and_unzip(url, wd)
            lon180, lat, data, _var = radar_mrms.read_mrms_field(grib_path)
        pad = 0.5
        sub_lon, sub_lat, dbz = radar_mrms.crop_region(
            lon180, lat, data,
            (extent[0] - pad, extent[1] + pad, extent[2] - pad, extent[3] + pad))
    except Exception as e:
        logging.warning(f"MRMS radar fetch failed: {e}")
        return None

    dbz = np.asarray(dbz, dtype=np.float32)
    # Mask no-coverage / below-threshold (incl. the -999 / -99 MRMS sentinels).
    dbz = np.where(dbz < 5.0, np.nan, dbz)
    finite = np.isfinite(dbz)
    if not np.any(finite):
        logging.info("MRMS radar: no echoes over GA extent.")
        return valid

    RLON, RLAT = np.meshgrid(sub_lon, sub_lat)

    # 2. Interpolate the HRRR categorical p-type masks onto the radar grid.
    hlat, hlon, cat_snow, cat_ice, cat_fzra = ptype if ptype else (None,) * 5
    is_snow = is_ice = is_fzra = None
    if hlat is not None and cat_snow is not None:
        try:
            from scipy.interpolate import NearestNDInterpolator
            HLAT = np.asarray(hlat, dtype=np.float32)
            HLON = np.asarray(hlon, dtype=np.float32)
            HLON = np.where(HLON > 180, HLON - 360, HLON)
            if HLAT.ndim == 1 and np.asarray(cat_snow).ndim == 2:
                HLON, HLAT = np.meshgrid(HLON, HLAT)
            pts = np.column_stack([HLON.ravel(), HLAT.ravel()])

            def _interp(cat):
                v = np.nan_to_num(np.asarray(cat, dtype=np.float32).ravel(), nan=0.0)
                return NearestNDInterpolator(pts, v)(RLON, RLAT)

            is_snow = _interp(cat_snow) >= 0.5
            is_ice  = _interp(cat_ice)  >= 0.5
            is_fzra = _interp(cat_fzra) >= 0.5
        except Exception as e:
            logging.warning(f"P-type interpolation failed ({e}); radar shown as rain only.")
            is_snow = is_ice = is_fzra = None

    # 3. Build the per-type dBZ slices. Priority (rare overlaps): fzra > ice > snow.
    if is_snow is None:
        cats = [(finite, cmaps['rain'], 5, 80)]
    else:
        fz = finite & is_fzra
        ic = finite & is_ice  & ~fz
        sn = finite & is_snow & ~fz & ~ic
        rn = finite & ~fz & ~ic & ~sn
        cats = [
            (rn, cmaps['rain'], 5, 80),
            (sn, cmaps['snow'], 5, 50),
            (ic, cmaps['ice'],  10, 60),
            (fz, cmaps['fzra'], 10, 60),
        ]

    # 4. Paint each slice with its own colormap/normalization.
    plotted = 0
    for mask, cmap_in, vmin, vmax in cats:
        if not np.any(mask):
            continue
        arr = np.ma.masked_where(~mask, dbz)
        mesh = ax.pcolormesh(RLON, RLAT, arr, cmap=cmap_in, norm=Normalize(vmin, vmax),
                             transform=ccrs.PlateCarree(), shading='nearest',
                             zorder=zorder, alpha=alpha)
        if clip_patch:
            mesh.set_clip_path(clip_patch)
        plotted += 1

    logging.info(f"MRMS winterized radar plotted ({plotted} p-type layer(s)); valid {valid}.")
    return valid


def add_radar_stack_with_colorbars(fig, ax, clip_patch, extent=None,
                                   winterize=True, text_outline=None):
    """Wear the main map's radar layer on any map built by build_ca_base_map:
    the four stacked reflectivity colorbars (Rain / Frz Rain / Ice-Sleet / Snow)
    down the left margin PLUS the winterized MRMS composite reflectivity overlay.

    This is the exact radar + colorbar stack generate_california_weather_map carries,
    factored out so the focused maps (WWA, SPC, ...) can match the flagship look
    with one call instead of re-deriving the colormaps and colorbar geometry.

        winterize=True  -> fetch HRRR categorical precip type so snow/ice/fzra
                           echoes get their cold colormaps (rain stays green).
        winterize=False -> paint radar as rain only (skips the slower HRRR fetch).
    An HRRR miss also degrades to rain-only; the four colorbars are drawn either
    way so the scale matches the main product regardless of what's falling.

    Radar paints at zorder 3.5 -- under the non-CA gray veil (6.5) and under any
    alert / outlook polygons (5+), so a caller's own data stays the priority.

    Returns the MRMS radar valid time (UTC datetime) on success, else None.
    Never raises -- a radar/HRRR hiccup can't break the caller's render."""
    if extent is None:
        extent = MAP_EXTENT
    if text_outline is None:
        text_outline = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

    # Same four colormaps the main map uses (rain = NWS reflectivity ramp).
    rain_cmap = ctables.registry.get_colortable('NWSReflectivity')
    fzra_cmap = mcolors.LinearSegmentedColormap.from_list("fzra", ['#FF69B4', '#FF1493', '#C71585', '#A80038', '#8B0000'])
    ice_cmap  = mcolors.LinearSegmentedColormap.from_list("ice", ['#C77BD6', '#BA55D3', '#9400D3', '#6A0DAD', '#4B0082'])
    snow_cmap = mcolors.LinearSegmentedColormap.from_list("snow_map", ['#8ECBFF', '#4DA6FF', '#1E90FF', '#1560E0', '#0000CD', '#00008B'])

    # Four stacked colorbars down the left margin (mirrors generate_california_weather_map).
    pos = ax.get_position()
    _wf = fig.get_size_inches()[1] / fig.get_size_inches()[0]   # keep bar inch-width on the narrowed canvas
    total_h = pos.height; gap = 0.01; bar_h = (total_h - (3 * gap)) / 4; bar_x = 0.02 * _wf; bar_w = 0.015 * _wf
    def add_stacked_cbar(index, cmap_in, norm_in, label):
        y_pos = pos.y0 + (index * (bar_h + gap))
        cax = fig.add_axes([bar_x, y_pos, bar_w, bar_h])
        cb = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap_in, norm=norm_in), cax=cax,
                          orientation='vertical', extend='max')
        cb.set_label(label, fontsize=8, color='#00BFFF', fontweight='bold', path_effects=text_outline)
        cax.yaxis.set_tick_params(color='white', labelcolor='white', labelsize=7)
        for l in cax.yaxis.get_ticklabels():
            l.set_path_effects(text_outline)
        glassify_colorbar(cb)   # FrostByte cyan rim
    add_stacked_cbar(0, rain_cmap, Normalize(5, 80), 'Rain')
    add_stacked_cbar(1, fzra_cmap, Normalize(10, 60), 'Frz Rain')
    add_stacked_cbar(2, ice_cmap,  Normalize(10, 60), 'Ice/Sleet')
    add_stacked_cbar(3, snow_cmap, Normalize(5, 50), 'Snow')

    # Winterized MRMS radar overlay (rain-only if winterize is off or HRRR misses).
    ptype = None
    if winterize:
        try:
            ptype = fetch_hrrr_ptype(extent)   # -> (lat, lon, snow, ice, fzra) or all-None
        except Exception as e:
            logging.warning(f"HRRR p-type fetch failed ({e}); radar shown as rain only.")
            ptype = None
    cmaps = {'rain': rain_cmap, 'snow': snow_cmap, 'ice': ice_cmap, 'fzra': fzra_cmap}
    try:
        return add_winterized_mrms_radar(ax, extent, clip_patch, ptype=ptype, cmaps=cmaps)
    except Exception as e:
        logging.warning(f"MRMS radar overlay failed: {e}")
        return None


def generate_california_weather_map():
    """Generate and save the California weather map using Mesonet + RTMA + HRRR + METARs + GDOT."""
    
    # Import locally to ensure availability
    from scipy.interpolate import NearestNDInterpolator
    from matplotlib.offsetbox import AnnotationBbox, TextArea, PaddedBox, HPacker, VPacker, OffsetImage
    import matplotlib.patheffects as pe

    print("\n" + "="*40)
    print(" 🚀 STARTING MAIN MAP GENERATION ")
    print("="*40)
    logging.info("Generating California weather map (Mesonet + RTMA + HRRR Mode)...")

    # ==========================================
    # 1. CONFIG: NEW ICON PATH & MAPPING
    # ==========================================
    ICON_DIR = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons')
    
    CONDITION_TO_FILENAME = {
        'Sunny': 'sunny@2x.png',
        'Clear': 'clear@2x.png',
        'Moonlight': 'clearn@2x.png',
        'mostly_sunny': 'fair@2x.png',
        'Mostly Sunny': 'fair@2x.png',
        'Partly Cloudy (Sun)': 'pcloudy@2x.png',
        'Partly Cloudy (Moon)': 'pcloudyn@2x.png',
        'Cloudy': 'cloudy@2x.png',
        'Overcast': 'cloudy@2x.png', 
        'Overcast Night': 'cloudy@2x.png',
        'Rain': 'rain@2x.png',
        'Heavy Rain': 'showers@2x.png', 
        'Storms': 'tstorm@2x.png',
        'Severe Storms': 'tstormn@2x.png',
        'Hail': 'sleet@2x.png', 
        'Fog': 'fog@2x.png',
        'Snow': 'snow@2x.png',
        'Wintry Mix': 'wintrymix@2x.png',
        'Ice Pellets': 'sleet@2x.png',
        'Freezing Rain': 'freezingrain@2x.png',
        'Tornado': 'tstorm@2x.png' 
    }
    
    loaded_icon_cache = {}

    # ==========================================
    # 2. DATA FETCHING
    # ==========================================
    print("• Fetching Surface Data (IEM/Synoptic)...", end=" ", flush=True)
    iem_results = asyncio.run(get_all_california_weather_data_iem())
    print("Done. ✅")
    
    print("• Fetching GDOT RWIS...", end=" ", flush=True)
    gdot_stations = fetch_gdot_rwis_data()
    print("Done. ✅")

    all_station_data = {}  
    silent_data_found = {} 
    mesonet_stations = []  
    city_ids_found = set()

    # A. Process Main "Broadcast" Cities
    for city_name, (lat, lon, icao) in CITIES.items():
        short_id = icao[1:] if icao.startswith('K') else icao
        station_blob = iem_results.get(icao) or iem_results.get(short_id)
        if station_blob: station_blob['station_id'] = icao
        if station_blob and station_blob.get('temp_f') is not None:
            merged = station_blob.copy(); merged['name'] = city_name
            merged['lat'] = lat   # pin the dot to the known city coordinate, not the
            merged['lon'] = lon   # API blob's lat/lon (which can be wrong/stale and drag the label off)
            all_station_data[icao] = merged
            city_ids_found.add(icao); city_ids_found.add(short_id)

    # B. Process "Silent" Stations
    for city_name, (lat, lon, icao) in SILENT_STATIONS.items():
        short_id = icao[1:] if icao.startswith('K') else icao
        station_blob = iem_results.get(icao) or iem_results.get(short_id)
        if station_blob:
            merged = station_blob.copy()
            merged['lat'] = lat
            merged['lon'] = lon
            silent_data_found[icao] = merged
            city_ids_found.add(icao); city_ids_found.add(short_id)

    # C. Process Background Mesonet
    for s_id, data in iem_results.items():
        if s_id not in city_ids_found:
            if data.get('temp_f') is not None and data.get('lat') and data.get('lon'):
                data['station_id'] = s_id
                mesonet_stations.append(data)
                
    logging.info(f"Fetched {len(all_station_data)} cities, {len(silent_data_found)} silent, {len(mesonet_stations)} mesonet.")

    # --- FETCH MODEL DATA ---
    print("• Fetching Models (RAP + HRRR + RTMA)...")
    rap_data_full = fetch_rap_full(MAP_EXTENT)
    hrrr_data_sfc = fetch_hrrr_sfc(MAP_EXTENT)
    rtma_data_sfc = fetch_rtma_sfc(MAP_EXTENT)
    # Density-balanced 3-model blend (RTMA now actually included + no HRRR-dominance).
    rtma_lat, rtma_lon, rtma_temp, rtma_dew, rtma_u, rtma_v, blended_p = \
        blend_surface_models(rap_data_full, hrrr_data_sfc, rtma_data_sfc, MAP_EXTENT)
    
    rap_p = blended_p 
    rap_lon = rtma_lon 
    rap_lat = rtma_lat
    
    hrrr_lat, hrrr_lon, cat_snow, cat_ice, cat_fzra = fetch_hrrr_ptype(MAP_EXTENT)

    # --- Marine/RTOFS ocean layer removed from the GA surface map per request. ---
    # NWS WWAs (and the alert fetch that used to drive the reactive banner) now
    # live on the dedicated ga_wwa.py map -- this map uses a static header.

    # ==========================================
    # 1.5 DATA SANITIZATION
    # ==========================================
    print("• Sanitizing Data Points...", end=" ", flush=True)
    STATION_INTERP_BLACKLIST = {"0500W", "C4217", "KWDR", "KVIH", "KBGE", "K9A1", "KGVL1", "K19A"} 
    SANE_TEMP_EXEMPTION_LIST = {"BRBG1", "KSSI", "CING1", "CSAG1", "NTC8679598", "KBMG1", "FPKG1", "NDBCFPKG1", "E7541"}
    
    valid_obs_for_contours = [] 
    valid_mesonet_for_plot = []
    valid_gdot_for_plot = [] 
    
    gdot_coords = []
    if gdot_stations:
        gdot_coords = np.array([[s['lat'], s['lon']] for s in gdot_stations])

    if rtma_temp is not None:
        rtma_points = np.column_stack((rtma_lon.flatten(), rtma_lat.flatten()))
        rtma_temps_flat = rtma_temp.flatten()
        rtma_validator = NearestNDInterpolator(rtma_points, rtma_temps_flat)
        DEVIATION_LIMIT = 5.0
        
        for icao, data in all_station_data.items():
            t = data.get('temp_f')
            sid = data.get('station_id', icao)
            if sid in STATION_INTERP_BLACKLIST: continue
            valid_obs_for_contours.append([data['lon'], data['lat'], t])

        for data in mesonet_stations:
            t = data.get('temp_f'); sid = data.get('station_id')
            lat, lon = data['lat'], data['lon']
            
            if sid in STATION_INTERP_BLACKLIST: continue
            
            # Duplicate Check (GDOT)
            if len(gdot_coords) > 0:
                dists = np.sum((gdot_coords - np.array([lat, lon]))**2, axis=1)
                if np.min(dists) < 0.000025: continue 

            if sid in SANE_TEMP_EXEMPTION_LIST:
                valid_obs_for_contours.append([lon, lat, t])
                valid_mesonet_for_plot.append(data); continue
            
            model_t = rtma_validator(lon, lat)
            if abs(t - model_t) > DEVIATION_LIMIT: continue
            
            valid_obs_for_contours.append([lon, lat, t])
            valid_mesonet_for_plot.append(data)
            
        # *** MODIFIED: GDOT LOGIC ***
        for data in gdot_stations:
            # We strictly prevent GDOT data from entering 'valid_obs_for_contours'
            # This ensures the pink circles do NOT affect the background color map.
            # We only check if 'road_temp' exists for plotting purposes.
            if data.get('road_temp') is not None:
                valid_gdot_for_plot.append(data)
    else:
        # Fallback if RTMA fails
        for data in mesonet_stations:
            if -20 < data.get('temp_f', -99) < 120:
                valid_obs_for_contours.append([data['lon'], data['lat'], data['temp_f']])
                valid_mesonet_for_plot.append(data)
        
        # *** MODIFIED: GDOT LOGIC (FALLBACK) ***
        for data in gdot_stations:
             # Again, only add to the plot list, NOT the contour list
             if data.get('road_temp') is not None:
                valid_gdot_for_plot.append(data)
    
    print("Done. ✅")

    # ==========================================
    # 2. GRID SETUP & BLENDING (Fixed grid_p)
    # ==========================================
    print("• Calculating Grids (Temp + Pressure)...", end=" ", flush=True)
    grid_z, grid_u, grid_v, grid_x, grid_y, grid_p = None, None, None, None, None, None
    
    if rtma_temp is not None:
        grid_x = rtma_lon; grid_y = rtma_lat; base_grid = rtma_temp 
        # Assign the blended pressure from your model fetch
        grid_p = blended_p 
        
        if valid_obs_for_contours:
            obs_array = np.array(valid_obs_for_contours)
            obs_points = np.column_stack((obs_array[:, 0], obs_array[:, 1]))
            obs_vals = obs_array[:, 2]
            if len(obs_points) > 5:
                rtma_vals = NearestNDInterpolator(list(zip(grid_x.flatten(), grid_y.flatten())), base_grid.flatten())(obs_points)
                correction = griddata(obs_points, obs_vals - rtma_vals, (grid_x, grid_y), method='linear', fill_value=0)
                if np.any(np.isnan(correction)): correction[np.isnan(correction)] = 0
                correction = gaussian_filter(correction, sigma=9.0)
                grid_z = gaussian_filter(base_grid + correction, sigma=0.5)
            else: grid_z = gaussian_filter(base_grid, sigma=0.5)
        
        grid_u = gaussian_filter(rtma_u, sigma=0.5)
        grid_v = gaussian_filter(rtma_v, sigma=0.5)
    print("Done. ✅")

    # --- METAR + NDBC buoy assimilation (weather_maps.py sfc-chart style) ---
    # Blend land METARs + offshore buoy obs INTO the temp/pressure analysis grids
    # to sharpen the fields (especially over the Gulf/Atlantic where the models
    # run thin). The obs are assimilated and DISCARDED -- never plotted as
    # markers, exactly like the surface analysis in weather_maps.py.
    if grid_z is not None and grid_p is not None:
        try:
            _proot = os.path.abspath(os.path.join(SCRIPT_DIR, '..'))
            if _proot not in sys.path:
                sys.path.insert(0, _proot)
            import weather_maps as _wm
            print("• Blending METAR + buoy obs into the analysis grid (not plotted)...", end=" ", flush=True)
            _wm.ingest_surface_obs(grid_y, grid_x, grid_z, None, grid_p, extent=MAP_EXTENT)
            print("Done. ✅")
        except Exception as _e:
            logging.warning(f"METAR/buoy obs blend skipped: {_e}")

    '''# ==========================================
    # 2.5 PRESSURE GRID (Isobar Optimized - MOVED AFTER AX INIT)
    # ==========================================
    if grid_p is not None:
        print("• Plotting Isobars...", end=" ", flush=True)
        try:
            # Thinned lines (0.7) and lowered alpha (0.6)
            cs_iso_fine = ax.contour(grid_x, grid_y, grid_p, levels=np.arange(900, 1100, 0.5), 
                                     colors="black", linewidths=0.7, alpha=0.6, 
                                     zorder=1.6, transform=ccrs.PlateCarree())
            if clip_patch: cs_iso_fine.set_clip_path(clip_patch)
            
            cs_iso_label = ax.contour(grid_x, grid_y, grid_p, levels=np.arange(900, 1100, 2.0), 
                                      alpha=0, transform=ccrs.PlateCarree())
            clabels_iso = ax.clabel(cs_iso_label, inline=True, fontsize=9, fmt='%1.0f', 
                                    use_clabeltext=True, zorder=1.7)
            
            for label in clabels_iso: 
                label.set_color('white')
                label.set_path_effects([pe.withStroke(linewidth=2.0, foreground='black'), pe.Normal()])
            print("Done. ✅")
        except Exception as e:
             print(f"Error plotting isobars: {e} ❌")'''

    # ==========================================
    # 3. PLOT INITIALIZATION & BASE GEOGRAPHY
    # ==========================================
    print("\n• Initializing Matplotlib Figure...", end=" ", flush=True)
    # landscape canvas sized to hug the drawn map (CA extent is wide —
    # on the old square canvas ~1/3 of the width was dead #333 background).
    fig = plt.figure(figsize=(15.0, 15.35), facecolor=FIG_BG_COLOR)
    text_outline = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]
    current_time = datetime.now().strftime('%Y-%m-%d %I:%M %p') 
    
    # Static header (cyan banner). The old alert-driven reactive banner (TORNADO
    # WARNING mode, etc.) moved to the dedicated ga_wwa.py map with the WWA polygons.
    draw_broadcast_header(fig, "California - RTMA - Mesonet Surface Analysis",
                          f"Generated: {current_time}",
                          title_bg_color=HEADER_ACCENT, title_text_color='white')

    # 3.1 Create the Map Axis (ax)
    # Slot sized so the equal-aspect drawn map fills it exactly (8.51in wide at
    # the 0.73x16in height): no letterbox slack inside the slot.
    map_x, map_y, map_w, map_h = 0.095, 0.06, 0.83, 0.74
    ax = fig.add_axes([map_x, map_y, map_w, map_h], projection=ccrs.PlateCarree())
    ax.set_extent(MAP_EXTENT, crs=ccrs.PlateCarree())

    # 3.2 Setup Clipping Patch
    rect_poly = Polygon([(MAP_EXTENT[0], MAP_EXTENT[2]), (MAP_EXTENT[0], MAP_EXTENT[3]), 
                         (MAP_EXTENT[1], MAP_EXTENT[3]), (MAP_EXTENT[1], MAP_EXTENT[2])])
    clip_patch = PathPatch(shapely_to_path(rect_poly), transform=ccrs.PlateCarree(), facecolor='none', edgecolor='none')
    ax.add_patch(clip_patch) 

    # 3.3 Add Geography Layers
    ax.add_feature(cfeature.OCEAN, zorder=0, facecolor=OCEAN_COLOR)
    fetch_and_plot_topography(ax, MAP_EXTENT)
    add_rivers_and_lakes(ax, MAP_EXTENT)
    fetch_and_plot_gdot_urban_areas(ax)
    print("Done. ✅")
    
    # ==========================================
    # 4. COLORMAPS & LAYERS (DEBUGGING HANG)
    # ==========================================
    print("• Setting up Colormaps...", end=" ", flush=True)
    color_stops_data = [
    (-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"), (-20, "#4180BB"), 
    (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"), (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"), 
    (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"), (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), 
    (60, "#FFD700"), (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"), (85, "#DC143C"), (90, "#B22222"), 
    (95, "#8B0000"), (100, "#A52A2A"), (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"), (125, "#FFDDC1"), (130, "#FFFFFF")
    ]
    min_val, max_val = -100, 130
    normalized_stops = [((v - min_val) / (max_val - min_val), c) for v, c in color_stops_data]
    cmap = mcolors.LinearSegmentedColormap.from_list('custom_cmap', normalized_stops)
    norm = Normalize(vmin=min_val, vmax=max_val)
    boundaries = np.arange(-100, 131, 2)
    print("Done. ✅")

    # --- PLOT TEMPERATURE ---
    if grid_z is not None:
        print("• Plotting Temperature Contours...", end=" ", flush=True)
        try:
            contour_plot = ax.contourf(grid_x, grid_y, grid_z, levels=boundaries, cmap=cmap, norm=norm, 
                                       transform=ccrs.PlateCarree(), zorder=1.5, alpha=0.50, extend='both')
            if clip_patch: contour_plot.set_clip_path(clip_patch)
            
            # grid_z carries the same in-place METAR blend as the pressure
            # field, so the isotherms squiggle around individual stations.
            # Smooth a COPY for the line contour only -- the filled shading
            # above stays on the raw grid, so the obs still drive the colours.
            _iso_t = gaussian_filter(grid_z, sigma=2.0)
            temp_lines = ax.contour(grid_x, grid_y, _iso_t, levels=np.arange(-100, 131, 10),
                                    colors='white', linewidths=0.5, alpha=0.75, transform=ccrs.PlateCarree(), zorder=1.55)
            if clip_patch: temp_lines.set_clip_path(clip_patch)
            
            t_labels = ax.clabel(temp_lines, inline=True, fmt='%d', fontsize=10, colors='white', use_clabeltext=True, zorder=1.6)
            for l in t_labels: l.set_path_effects(text_outline)
            print("Done. ✅")
        except Exception as e:
            print(f"Error: {e} ❌")
    else:
        print("• Skipping Temp (No Data) ⚪")
    
    # --- PLOT ISOBARS ---
    if grid_p is not None:
        print("• Plotting Isobars...", end=" ", flush=True)
        try:
            # The obs blend above injects raw METAR pressure into grid_p in
            # place, so every reporting station sits as a local extremum. At a
            # 0.5 mb interval each one closed into its own bullseye. Smooth
            # immediately BEFORE contouring -- the same rule
            # weather_maps.draw_isobars uses (sigma=3.0), which is why the CONUS
            # maps running the same blend never showed them -- and draw at 2 mb
            # so a residual wobble cannot close a ring.
            _iso_p = gaussian_filter(grid_p, sigma=3.0)
            cs_iso_fine = ax.contour(grid_x, grid_y, _iso_p, levels=np.arange(900, 1100, 2.0),
                                     colors="black", linewidths=0.8, alpha=1.0, zorder=1.6, transform=ccrs.PlateCarree())
            if clip_patch: cs_iso_fine.set_clip_path(clip_patch)
            
            # Label every other drawn isobar so wide states do not carry a
            # number on every line.
            cs_iso_label = ax.contour(grid_x, grid_y, _iso_p, levels=np.arange(900, 1100, 4.0), alpha=0, transform=ccrs.PlateCarree())
            clabels_iso = ax.clabel(cs_iso_label, inline=True, fontsize=10, fmt='%1.0f hPa', use_clabeltext=True, zorder=1.7)
            
            for label in clabels_iso: 
                label.set_color('white')
                label.set_path_effects([pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])
            print("Done. ✅")
        except Exception as e:
             print(f"Error: {e} ❌")
             logging.warning(f"Isobar plotting error: {e}")
    else:
        print("• Skipping Isobars (No Data) ⚪")

    # --- WPC PRESSURE CENTERS ---
    try: 
        rap_pack = (rap_lat, rap_lon, rap_p)
        fetch_and_plot_wpc_pressure_centers(ax, rap_data=rap_pack)
    except: fetch_and_plot_wpc_pressure_centers(ax)
    
    try: fetch_and_plot_wpc_fronts(ax)
    except: pass
    
    # SPC convective/fire outlooks now live on the dedicated ga_spc.py map.

    if grid_u is not None:
        barb_plot = ax.barbs(grid_x[::30, ::30], grid_y[::30, ::30], grid_u[::30, ::30], grid_v[::30, ::30], 
                             color="#8000A7", length=6, linewidth=2.0, transform=ccrs.PlateCarree(), zorder=6, alpha=0.7)
        if clip_patch: barb_plot.set_clip_path(clip_patch)

    ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
    ax.add_feature(cfeature.STATES, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    try:
        counties_feature = USCOUNTIES.with_scale('20m')
        county_patches = ax.add_feature(counties_feature, edgecolor=COUNTY_BORDER_COLOR, facecolor="none", linewidth=1.2, linestyle='-.', zorder=2, alpha=0.8)
        if clip_patch: county_patches.set_clip_path(clip_patch)
    except: pass
    try:
        # The road net: per-state TIGER primary+secondary where that
        # state's file is installed -- the SAME geometry
        # draw_interstate_shields places markers on, so a shield sits on
        # its line rather than beside it -- and Natural Earth's 10m roads
        # as the fallback for a state without one.
        import fb_shields as _fb_shields
        _fb_shields.draw_road_net(ax, MAP_EXTENT, MAJOR_ROAD_COLOR,
                                  SECONDARY_ROAD_COLOR, zorder=3,
                                  major_lw=1.5, secondary_lw=1.0,
                                  clip_patch=clip_patch)
    except Exception:
        pass
    try:
        # Shields dodge the city name badges AND the temperature icons plotted
        # further down: the placer runs BEFORE those are drawn, so it's handed
        # the station coordinates rather than left to collide with them.
        _lv = locals()
        _icon_pts = [(s['lon'], s['lat'])
                     for _v in ('valid_mesonet_for_plot', 'valid_gdot_for_plot')
                     for s in (_lv.get(_v) or [])]
        draw_interstate_shields(ax, avoid_boxes=_shield_avoid_boxes(
            ax, points=_icon_pts))
    except Exception:
        pass

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color="#3932A0", alpha=0.8, linestyle='--')
    gl.top_labels = False; gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'path_effects': text_outline, 'fontweight': 'bold', 'color': 'white'}
    gl.ylabel_style = {'size': 10, 'path_effects': text_outline, 'fontweight': 'bold', 'color': 'white'}

    # Outline the map frame with the FrostByte cyan accent (weather_maps.py style)
    style_axes_blue_border(ax)

    # --- COLORBARS ---
    pos = ax.get_position()
    # (IR Satellite grayscale colorbar removed entirely.)

    rain_cmap = ctables.registry.get_colortable('NWSReflectivity')
    fzra_cmap = mcolors.LinearSegmentedColormap.from_list("fzra", ['#FF69B4', '#FF1493', '#C71585', '#A80038', '#8B0000'])
    ice_cmap  = mcolors.LinearSegmentedColormap.from_list("ice", ['#C77BD6', '#BA55D3', '#9400D3', '#6A0DAD', '#4B0082'])
    snow_cmap = mcolors.LinearSegmentedColormap.from_list("snow_map", ['#8ECBFF', '#4DA6FF', '#1E90FF', '#1560E0', '#0000CD', '#00008B'])

    _wf = fig.get_size_inches()[1] / fig.get_size_inches()[0]   # keep bar inch-width on the narrowed canvas
    total_h = pos.height; gap = 0.01; bar_h = (total_h - (3 * gap)) / 4; bar_x = 0.02 * _wf; bar_w = 0.015 * _wf                
    def add_stacked_cbar(index, cmap_in, norm_in, label):
        y_pos = pos.y0 + (index * (bar_h + gap))
        cax = fig.add_axes([bar_x, y_pos, bar_w, bar_h])
        cb = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap_in, norm=norm_in), cax=cax, orientation='vertical', extend='max')
        cb.set_label(label, fontsize=8, color='#00BFFF', fontweight='bold', path_effects=text_outline)
        cax.yaxis.set_tick_params(color='white', labelcolor='white', labelsize=7)
        for l in cax.yaxis.get_ticklabels(): l.set_path_effects(text_outline)
        glassify_colorbar(cb)   # FrostByte cyan rim
    add_stacked_cbar(0, rain_cmap, Normalize(5,80), 'Rain')
    add_stacked_cbar(1, fzra_cmap, Normalize(10,60), 'Frz Rain')
    add_stacked_cbar(2, ice_cmap,  Normalize(10,60), 'Ice/Sleet')
    add_stacked_cbar(3, snow_cmap, Normalize(5,50), 'Snow')

    right_x = pos.x1 + 0.01
    cax_temp = fig.add_axes([right_x, pos.y0, 0.02 * _wf, pos.height])
    cbar = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap, norm=norm), cax=cax_temp, orientation='vertical', extend='both')
    cbar.set_label('Temperature (°F)', fontsize=10, fontweight='bold', color='#00BFFF', path_effects=text_outline)
    cbar.set_ticks(np.arange(-100, 131, 10))
    cbar.ax.yaxis.set_tick_params(color='white', labelcolor='white')
    for l in cbar.ax.get_yticklabels(): l.set_path_effects(text_outline); l.set_color('white'); l.set_fontsize(9)
    glassify_colorbar(cbar)   # FrostByte cyan rim

    # ==========================================
    # 4.5 WINTERIZED MRMS RADAR (replaces the old, broken Iowa-State N0Q overlay)
    # ==========================================
    # Pull the latest MRMS composite reflectivity (radar_mrms.py) and paint it
    # split by HRRR categorical precip type: rain uses the NWS reflectivity ramp,
    # while snow/ice/freezing-rain get their own cold colormaps -- the same
    # rain/snow/ice/fzra colormaps that drive the four stacked colorbars above.
    print("• Plotting MRMS Radar (winterized by p-type)...", end=" ", flush=True)
    try:
        _radar_cmaps = {'rain': rain_cmap, 'snow': snow_cmap, 'ice': ice_cmap, 'fzra': fzra_cmap}
        _radar_valid = add_winterized_mrms_radar(
            ax, MAP_EXTENT, clip_patch,
            ptype=(hrrr_lat, hrrr_lon, cat_snow, cat_ice, cat_fzra),
            cmaps=_radar_cmaps)
        print("Done. ✅" if _radar_valid else "No data ⚪")
    except Exception as e:
        print(f"Radar Error: {e} ❌")
        logging.warning(f"MRMS radar overlay failed: {e}")

    # Gray 'spotlight' veil: dim everything outside GA (temp fill, radar, base)
    # so California pops. Station cards/labels/legends stay bright (higher zorder).
    print("• Applying non-CA gray veil...", end=" ", flush=True)
    add_non_ca_veil(ax, MAP_EXTENT, clip_patch)
    print("Done. ✅")

    _collision_items = []

    # ==========================================
    # 5. PLOT MESONET SQUARES (Border Optimized)
    # ==========================================
    print(f"• Plotting {len(valid_mesonet_for_plot)} sanitized mesonet stations...", end=" ", flush=True)

    glossy_icon_cache = {}
    MESO_ICON_SIZE_PX = 24  
    MESO_ZOOM = 0.235        

    for station in valid_mesonet_for_plot:
        lat, lon = station['lat'], station['lon']
        temp = station['temp_f']
        temp_int = int(round(temp))
        
        # Reduced linewidth to 0.4 for a cleaner look
        ax.scatter(lon, lat, s=73, c="#1900FF", marker='s', 
                   edgecolors='black', linewidth=0.4, 
                   transform=ccrs.PlateCarree(), zorder=9.5)

        rgba = cmap(norm(temp))
        color_hex = mcolors.to_hex(rgba)

        if temp_int not in glossy_icon_cache:
            icon_arr = create_glossy_square_icon(color_hex, size=MESO_ICON_SIZE_PX)
            glossy_icon_cache[temp_int] = OffsetImage(icon_arr, zoom=MESO_ZOOM)
        
        ab = AnnotationBbox(glossy_icon_cache[temp_int], (lon, lat), 
                            frameon=False, pad=0, zorder=10)
        
        if clip_patch: ab.set_clip_path(clip_patch)
        ax.add_artist(ab)
        
        t_label = ax.text(lon, lat, f"{temp_int}", 
                          fontsize=3.5, fontweight='bold', color='white',
                          ha='center', va='center', 
                          transform=ccrs.PlateCarree(), zorder=11, clip_on=True)
        # Thinned out the stroke as well
        t_label.set_path_effects([pe.withStroke(linewidth=0.75, foreground='black'), pe.Normal()])
    print("Done. ✅")

    # ==========================================
    # 5.1 PLOT GDOT CIRCLES (Border Optimized)
    # ==========================================
    print(f"• Plotting {len(valid_gdot_for_plot)} GDOT stations...", end=" ", flush=True)
    
    marble_icon_cache = {}
    MARBLE_SIZE_PX = 24
    MARBLE_ZOOM = 0.235

    for station in valid_gdot_for_plot:
        lat, lon = station['lat'], station['lon']
        temp = station.get('road_temp')
        
        if temp is None: continue
            
        temp_int = int(round(temp))
        
        # Reduced linewidth to 0.4
        ax.scatter(lon, lat, s=73, c="#9C00A1", marker='o', 
                   edgecolors='black', linewidth=0.4, 
                   transform=ccrs.PlateCarree(), zorder=9.5)
        
        rgba = cmap(norm(temp))
        color_hex = mcolors.to_hex(rgba)
        
        if temp_int not in marble_icon_cache:
            icon_arr = create_glossy_round_icon(color_hex, size=MARBLE_SIZE_PX)
            marble_icon_cache[temp_int] = OffsetImage(icon_arr, zoom=MARBLE_ZOOM)
            
        ab = AnnotationBbox(marble_icon_cache[temp_int], (lon, lat),
                            frameon=False, pad=0, zorder=10)
                            
        if clip_patch: ab.set_clip_path(clip_patch)
        ax.add_artist(ab)
        
        t_label = ax.text(lon, lat, f"{temp_int}", 
                          fontsize=3.5, fontweight='bold', color='white',
                          ha='center', va='center', 
                          transform=ccrs.PlateCarree(), zorder=11, clip_on=True)
        # Thinned out the stroke
        t_label.set_path_effects([pe.withStroke(linewidth=0.75, foreground='black'), pe.Normal()])
    print("Done. ✅")

    # ==========================================
    # 5.5 PLOT SILENT STATIONS
    # ==========================================
    for icao, data in silent_data_found.items():
        lat, lon = data['lat'], data['lon']
        ax.scatter(lon, lat, c='black', s=25, zorder=30, transform=ccrs.PlateCarree(), edgecolors='white', linewidth=0.8)
        text_content = TextArea(icao, textprops=dict(fontsize=7, fontweight='bold', color='black', path_effects=[pe.withStroke(linewidth=2, foreground='white')]))
        ab = AnnotationBbox(text_content, (lon, lat), xybox=(0, -10), xycoords='data', boxcoords="offset points", frameon=False, pad=0.1, zorder=31)
        ax.add_artist(ab)
        _collision_items.append({'item': ab, 'fixed': True})

    # ==========================================
    # 6. MAIN STATION LABELS (Full Ring Visibility Mode)
    # ==========================================
    logging.info("Plotting station text boxes with parameter separation...")
    
    GLOW_CITIES = ["Los Angeles", "San Francisco", "San Diego", "Sacramento", "San Jose", "Fresno"]

    # Card text is sized in POINTS (physical inches), but a wide state packs
    # far more map into the same slot -- Texas draws 0.94 in/deg against
    # Georgia's 2.18 -- so an unscaled 10pt label covers twice the ground and
    # reads as though the font grew. Scale by how much map there is per inch,
    # sqrt-damped, floored so it stays legible. >= reference zoom is unchanged.
    _ipd = (fig.get_size_inches()[0] * 0.83) / (MAP_EXTENT[1] - MAP_EXTENT[0])
    _CARD_FS = min(1.0, max(0.62, (_ipd / 2.2) ** 0.5))

    def get_text_props(color_hex, fsize=10, is_bold=True):
        """Generates properties with internal padding optimized for ring visibility.
        Compact sizing so the town cards stay small and fit without colliding."""
        return dict(
            color='black',
            fontsize=fsize * _CARD_FS,
            fontweight='bold' if is_bold else 'normal',
            path_effects=[
                pe.withStroke(linewidth=1.2, foreground=color_hex),
                pe.Normal()
            ],
            bbox=dict(
                boxstyle="round,pad=0.22,rounding_size=0.2",
                facecolor='white',
                edgecolor=color_hex,
                linewidth=1.0,
                alpha=0.85
            )
        )

    props_temp = get_text_props('#FF0000', 11)
    props_dew  = get_text_props('#32CD32', 9.5)
    props_alt  = get_text_props('#4682B4', 9.5)
    props_cond = get_text_props('#555555', 9.5, is_bold=False)

    pill_bbox = dict(boxstyle="round,pad=0.22,rounding_size=0.8", facecolor='#555555', edgecolor='none', alpha=0.9)
    props_footer = dict(color='white', fontsize=9 * _CARD_FS, fontweight='bold',
                        path_effects=[pe.withStroke(linewidth=2.0, foreground='black'), pe.Normal()],
                        bbox=pill_bbox)

    for icao, data in all_station_data.items():
        city_name = data.get("name")
        if not city_name or city_name not in CUSTOM_LAYOUTS: continue
        
        base_lat, base_lon = data["lat"], data["lon"]
        
        
        # 2. Station Dot
        f_cat = data.get("flight_cat", "N/A")
        cat_color = FLIGHT_CATEGORY_COLORS.get(f_cat, "white")
        circle = ax.scatter(base_lon, base_lat, facecolor=cat_color, edgecolor='black', s=175, lw=1.5, 
                            transform=ccrs.PlateCarree(), zorder=20, alpha=1.0, marker='o')

        # 3. Collision Blocker
        blocker = mpatches.Rectangle((base_lon - 0.1, base_lat - 0.1), 0.2, 0.2, transform=ccrs.PlateCarree(), alpha=0)
        ax.add_patch(blocker)
        _collision_items.append({'item': blocker, 'fixed': True})

        # --- CITY BADGE ---
        if city_name in GLOW_CITIES:
            name_props = dict(
                color='white', fontsize=10 * _CARD_FS, fontweight='bold',
                path_effects=[
                    pe.SimplePatchShadow(offset=(1.5, -1.5), shadow_rgbFace='black', alpha=0.5),
                    pe.withStroke(linewidth=4, foreground="#FF0044", alpha=0.8),
                    pe.withStroke(linewidth=1.2, foreground='black'),
                    pe.Normal()
                ],
                bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", facecolor='black',
                          edgecolor='#FF0044', linewidth=2.0, alpha=1.0)
            )
        else:
            name_props = dict(
                color=HEADER_ACCENT, fontsize=10 * _CARD_FS, fontweight='bold',
                path_effects=[
                    pe.SimplePatchShadow(offset=(1.2, -1.2), shadow_rgbFace='black', alpha=0.5),
                    pe.withStroke(linewidth=2.5, foreground='black'),
                    pe.Normal()
                ],
                bbox=dict(boxstyle="round,pad=0.3,rounding_size=0.2", facecolor='black',
                          edgecolor=HEADER_ACCENT, linewidth=1, alpha=1.0)
            )
        
        name_box = TextArea(city_name.upper(), textprops=name_props)

        # --- DATA BOXES ---
        temp_val = data.get("temp_f")
        temp_box = TextArea(f" {temp_val:.0f}° " if temp_val is not None else " M ", textprops=props_temp)
        
        dwp_val = data.get("dew_point_f")
        dp_box = TextArea(f" DP {dwp_val:.0f}° " if dwp_val is not None else " DP M ", textprops=props_dew)
        
        alt_val = data.get("alt_inHg")
        tend_arrow = data.get("press_arrow", "")
        alt_box = TextArea(f" {alt_val:.2f} inHg {tend_arrow} " if alt_val is not None else f" M {tend_arrow}", textprops=props_alt)

        cond = data.get("condition", " ")
        
        # 1. ALWAYS Create the text box for the Sky Condition
        cond_box = TextArea(f" {cond.replace('Partially','Ptly').replace('Mostly','Msly')} ", textprops=props_cond)

        # 2. Weather Icon Logic
        icon_filename = CONDITION_TO_FILENAME.get(cond)
        icon_element = None
        
        if icon_filename:
            icon_path = os.path.join(ICON_DIR, icon_filename)
            if os.path.exists(icon_path):
                # Cache the image load to speed up rendering
                if icon_path not in loaded_icon_cache:
                    try:
                        img_arr = plt.imread(icon_path)
                        
                        # --- WIRE UP THE GLOW EFFECT ---
                        glow_arr = apply_glow_effect(img_arr, glow_color=(255, 255, 255, 140), blur_radius=8)
                        loaded_icon_cache[icon_path] = glow_arr
                        
                    except Exception as e:
                        logging.warning(f"Could not load icon {icon_path}: {e}")
                
                if icon_path in loaded_icon_cache:
                    icon_element = OffsetImage(loaded_icon_cache[icon_path], zoom=0.19)
        
        # --- PACKING ---

        # Vertical stacks for left and right columns
        col_left = VPacker(children=[temp_box, cond_box], align="center", pad=1, sep=8)
        col_right = VPacker(children=[dp_box, alt_box], align="center", pad=1, sep=8)

        # Horizontal stack: Slot the icon perfectly in the middle if it exists
        if icon_element is not None:
            # We use a slightly smaller separation (sep=6) so the icon tightly bridges the columns
            grid_packer = HPacker(children=[col_left, icon_element, col_right], align="center", pad=1, sep=6)
        else:
            # Fallback if an icon is completely missing from the folder
            grid_packer = HPacker(children=[col_left, col_right], align="center", pad=1, sep=10)
        
        data_assembly = grid_packer
        extras = []
        fl_label, fl_val = calculate_feels_like(temp_val, dwp_val, data.get("wind_spd"))
        if fl_label: extras.append(f"{fl_label} {fl_val}°")
        if data.get("wind_spd") and data.get("wind_spd") >= 5: extras.append(f"W {data['wind_spd']}kt")
        
        if extras:
            footer_box = TextArea(f" {' | '.join(extras)} ", textprops=props_footer)
            # Increased sep=10 here as well to keep the footer from touching the rings
            data_assembly = VPacker(children=[grid_packer, footer_box], align="center", pad=1, sep=7)

        # Final stack with the City Name badge at the top
        master_packer = VPacker(children=[name_box, data_assembly], align="center", pad=0, sep=7)

        # Seed the card adjacent to its station, biased toward the map INTERIOR
        # (away from the nearest frame edge) so coastal/corner stations put their
        # card inland and adjacent, never off-map; the placer then nudges it just
        # off its own dot. No leader line.
        _e = MAP_EXTENT
        _fx = (base_lon - (_e[0] + _e[1]) / 2.0) / (_e[1] - _e[0])
        _fy = (base_lat - (_e[2] + _e[3]) / 2.0) / (_e[3] - _e[2])
        _bax = min(1.0, max(0.0, 0.5 + _fx * 1.6))
        _bay = min(1.0, max(0.0, 0.5 + _fy * 1.6))
        grid_ab = AnnotationBbox(master_packer, (base_lon, base_lat), xybox=(0, 0), xycoords='data',
                                 boxcoords='offset points', box_alignment=(_bax, _bay),
                                 frameon=False, pad=0.0, zorder=26)
        grid_ab.anchor = (base_lon, base_lat)   # station dot = leader-line origin
        ax.add_artist(grid_ab)
        _collision_items.append({'item': grid_ab, 'fixed': False})

    # Bounded, deterministic placement happens AFTER the two legends are built
    # (below), so the placer can treat them as obstacles and never drop a city
    # card under a legend.

    # WWA (Watches/Warnings/Advisories) polygons + the "Active Alerts" legend now
    # live on the dedicated ga_wwa.py map. Alerts are still fetched above so the
    # header banner stays reactive (e.g. flips to red "TORNADO WARNING" mode).

    # --- MAIN STATIC LEGEND (Top Right) ---
    legend_handles = [
        mlines.Line2D([], [], color='black', marker='*', ls='None', ms=9, mec='darkblue', label='City Dot'),
        mlines.Line2D([], [], color='#FFD700', marker='+', ls='None', ms=10, mew=2, label='GLM Lightning'),
        
        mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='red', mew=2.0, ms=8, ls='None', label='Temperature (Red Box)'),
        mlines.Line2D([], [], color='white', marker='o', mfc='white', mec="#FF00C8", mew=2.0, ms=8, ls='None', label='Road Temp (Pink Ring)'),
        
        mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='green', mew=1.5, ms=8, ls='None', label='Dew Pt / Feels Like'),
        mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='#4682B4', mew=1.5, ms=8, ls='None', label='Pressure / Wind'),
        mlines.Line2D([], [], color='white', marker='s', mfc='white', mec='gray', mew=1.5, ms=8, ls='None', label='Condition'),
        mlines.Line2D([], [], color='#222222', ls='-', lw=0.6, label='Isobar (RAP Model)'),
        mlines.Line2D([], [], color="#750099", marker='|', ls='None', ms=10, mew=2, label='Wind Barb (RTMA)'),
        mpatches.Patch(color=MAJOR_ROAD_COLOR, label='Major Highway', alpha=0.7),
        # Base-geography swatch for the GDOT/Census urban-area footprint that
        # tints the terrain under the cities (zorder 0.6). Drawn here a touch
        # denser than on the map (0.55 vs 0.35) so it still reads as a dark
        # footprint against the white legend plate instead of washing out.
        mpatches.Patch(facecolor='#111111', edgecolor='#555555', lw=0.6, alpha=0.55,
                       label='Urban Area'),
        
        # size/spacing tuned for the slimmed key's short (1.6) handles: at
        # size=6/spacing=1.0 no symbol fits on the line and the fronts render
        # as plain colored strokes.
        mlines.Line2D([], [], color='blue', lw=2.5, label='Cold Front', path_effects=[ColdFront(size=5, spacing=0.5)]),
        mlines.Line2D([], [], color='red', lw=2.5, label='Warm Front', path_effects=[WarmFront(size=5, spacing=0.5)]),
        mlines.Line2D([], [], color='purple', lw=2.5, label='Occluded Front', path_effects=[OccludedFront(size=5, spacing=0.5)]),
    ]

    # SPC risk legend now lives on the dedicated ga_spc.py map.

    # Registered as a fixed obstacle below so city cards reflow around it.
    leg = ax.legend(handles=legend_handles, loc='lower left', fontsize=7,
                    bbox_to_anchor=(0.0, 0.0), facecolor='white', framealpha=0.9,
                    edgecolor=HEADER_ACCENT, fancybox=True, ncol=2,
                    handletextpad=0.4, borderpad=0.3, columnspacing=0.7,
                    labelspacing=0.35, handlelength=1.6, markerscale=0.85)
    leg.set_zorder(100)

    main_leg_stroke = [pe.withStroke(linewidth=2.0, foreground='black'), pe.Normal()]
    
    for t in leg.get_texts(): 
        t.set_color(HEADER_ACCENT) 
        t.set_fontweight('bold')   
        t.set_path_effects(main_leg_stroke) 

    # --- FLIGHT CATEGORY LEGEND (Bottom Left) ---
    arrow_icon = mlines.Line2D([], [], color='black', marker='>',
                               linestyle='None', markersize=10,
                               mec='black', mfc='black', label='Wind Direction')

    def make_circle_handle(color, label):
        return mlines.Line2D([], [], color=color, marker='o', linestyle='None',
                             markersize=10, mec='black', mfc=color, label=label)

    flight_handles = [
        make_circle_handle(FLIGHT_CATEGORY_COLORS["VFR"], 'VFR (Clear)'),
        make_circle_handle(FLIGHT_CATEGORY_COLORS["MVFR"], 'MVFR (Marginal)'),
        make_circle_handle(FLIGHT_CATEGORY_COLORS["IFR"], 'IFR (Low Clouds/Vis)'),
        make_circle_handle(FLIGHT_CATEGORY_COLORS["LIFR"], 'LIFR (Very Low)'),
        arrow_icon 
    ]

        # Both legends stack in the BOTTOM-LEFT so neither covers the state: the
    # big data key on the bottom, Station Flight Rules directly above it. The
    # offset is measured from the drawn key -- its height changes with the row
    # count, so a hardcoded gap overlaps on some states and floats on others.
    try:
        _fl_y = ax.transAxes.inverted().transform(
            leg.get_window_extent(renderer=fig.canvas.get_renderer()).p1)[1] + 0.012
    except Exception:
        _fl_y = 0.22
    leg_flight = ax.legend(handles=flight_handles, loc='lower left', fontsize=7,
                           title="Station Flight Rules",
                           bbox_to_anchor=(0.0, _fl_y), facecolor='white',
                           framealpha=0.9, edgecolor=HEADER_ACCENT, fancybox=True,
                           handletextpad=0.4, borderpad=0.3, labelspacing=0.35)
    leg_flight.set_zorder(100)

    title = leg_flight.get_title()
    title.set_color(HEADER_ACCENT) 
    title.set_fontweight('bold')
    title.set_path_effects([pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])

    thin_black_stroke = [pe.withStroke(linewidth=1.0, foreground='black'), pe.Normal()]
    
    for text in leg_flight.get_texts():
        text.set_color(HEADER_ACCENT) 
        text.set_fontweight('normal') 
        text.set_path_effects(thin_black_stroke)

    # FrostByte cyan rim on both legends (weather_maps.py style)
    outline_legend(leg)
    outline_legend(leg_flight)

    attach_legend(ax, leg)
    attach_legend(ax, leg_flight)

    # Both legends now exist: register them as fixed obstacles and run the
    # bounded placer so no city card lands under a legend, and dense clusters
    # get declumped (the refinement passes re-seat any card that still overlaps).
    _collision_items.append({'item': leg, 'fixed': True})
    _collision_items.append({'item': leg_flight, 'fixed': True})
    # Highway shields join the layout as fixed obstacles (see
    # draw_interstate_shields), so a town card slides off a marker
    # instead of burying it.
    _fixed_shields = [{'item': _a, 'fixed': True}
                      for _a in getattr(ax, '_fb_shield_artists', [])]
    place_city_labels(fig, ax, _collision_items + _fixed_shields, verbose=True,
                      max_shift_frac=0.7, reserved_axes_fracs=[])

    # --- SAVE LOGIC ---
    try: 
        PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    except: 
        PROJECT_ROOT = os.getcwd()
        
    OUTPUT_DIR = fb_paths.output_dir()
    if not os.path.exists(OUTPUT_DIR): 
        os.makedirs(OUTPUT_DIR)
    
    # FrostByte watermark: bottom-right here -- the Station Flight Rules
    # legend owns this map's bottom-left corner.
    if draw_map_watermark:
        draw_map_watermark(ax, corner='tr')
    # Quiet creator credit, bottom-right corner (matches the split-out GA
    # products, which get theirs from save_frostbyte_figure).
    fig.text(0.99, 0.006, "created by: Evan J. Lane",
             ha='right', va='bottom', fontsize=8, color='#9AA0A6', zorder=50)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    buf = io.BytesIO()
    print("• Saving Final Image to Disk...", end=" ", flush=True)
    plt.savefig(buf, format='png', facecolor=fig.get_facecolor(), dpi=300)
    buf.seek(0)
    
    timestamp = datetime.now().strftime('%Y-%m-%d_%H%M%S')
    with open(os.path.join(OUTPUT_DIR, f"ca_hrrr_weather_{timestamp}.png"), 'wb') as f: 
        f.write(buf.getbuffer())
    buf.seek(0)
    _stable = os.path.join(os.path.dirname(OUTPUT_DIR), "ca_detailed_weather.png")
    with open(_stable, 'wb') as f:
        f.write(buf.getbuffer())
    print(f"✅ Saved: {_stable}", flush=True)

    # ==========================================
    # 8. STATUS DASHBOARD SUMMARY
    # ==========================================
    print("\n" + "═"*50)
    print(" 📊 SCRIPT PERFORMANCE & CACHE DASHBOARD ")
    print("═"*50)
    
    total_requests = STATUS_TRACKER["Cache Hits"] + STATUS_TRACKER["Cache Misses"]
    hit_ratio = (STATUS_TRACKER["Cache Hits"] / total_requests * 100) if total_requests > 0 else 0
    
    print(f"• Total Data Requests:  {total_requests}")
    print(f"• Cache Hit Ratio:      {hit_ratio:.1f}%")
    print(f"• Live Downloads:       {STATUS_TRACKER['Downloads']['Successful']} (Success) / {STATUS_TRACKER['Downloads']['Failed']} (Failed)")
    print("-" * 30)
    
    for source, stats in STATUS_TRACKER["Data Sources"].items():
        status_icon = "✅" if stats["Hits"] > 0 else "🌐"
        print(f"{status_icon} {source:20} | Hits: {stats['Hits']} | Misses: {stats['Misses']}")
    
    print("═"*50 + "\n")

    plt.close(fig)
    print("Done. ✅")
    print("\n" + "="*30 + "\n✅ Map Generation Complete.\n" + "="*30)
    
# --- EXECUTION BLOCK (Must be unindented to run!) ---
if __name__ == "__main__":
    try:
        generate_california_weather_map()
    except KeyboardInterrupt:
        logging.info("Map generation canceled by user.")
    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}", exc_info=True)
        print(f"--- A CRITICAL UNEXPECTED ERROR OCCURRED ---")
        print(f"{e}")