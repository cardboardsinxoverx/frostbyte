#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone Montana (MT) and Northwest (NW) Weather Map Generator.

This script fetches METAR data from aviationweather.gov, active NWS alerts
from weather.gov, and a GOES satellite overlay to generate detailed
weather maps.
"""

# Section 1: Imports
import re
import requests
import json
import numpy as np
import matplotlib.pyplot as plt
FONT_FAMILY = 'serif'
import matplotlib.pyplot as plt
plt.rcParams['font.family'] = FONT_FAMILY
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
from matplotlib.colors import BoundaryNorm
from matplotlib import cm
import io
from datetime import datetime, timezone, timedelta
from astral import LocationInfo
from astral.sun import sun
from matplotlib.offsetbox import OffsetImage, AnnotationBbox, HPacker, TextArea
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
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import asyncio
import matplotlib.patheffects as pe # Import the path effects library
from scipy.interpolate import griddata
from descartes import PolygonPatch
from metpy.plots import USCOUNTIES
from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union
from mpl_toolkits.axes_grid1 import make_axes_locatable # <-- IMPORT FOR ROBUST COLORBAR
# --- IMPORTS for robust clipping ---
from matplotlib.path import Path
from matplotlib.patches import PathPatch
from cartopy.mpl.patch import geos_to_path
import matplotlib.patches as patches # <-- ADDED

# --- NEW IMPORTS FOR SATELLITE & RADAR (from GA_WX) ---
import aiohttp
from io import BytesIO
import logging
import time
import shutil
import math
import argparse # <-- IMPORT FOR ARGUMENT PARSING
import sys # <-- IMPORT FOR ARGUMENT PARSING
import xarray as xr
from siphon.catalog import TDSCatalog
from xarray.backends import NetCDF4DataStore
from datetime import datetime as dt 
import metpy
from netCDF4 import num2date
from metpy.plots import ctables 
from PIL import Image 

# --- NEW IMPORTS FOR CACHING ---
import pickle
import time

# --- SCRIPT CONFIGURATION ---
# Configure logging for console output
logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# --- CACHING CONFIGURATION ---
CACHE_DURATION_SECONDS = 900  # 15 minutes
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(SCRIPT_DIR, ".wx_cache")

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

# --- Weather Icon Generation (NEW) ---
def create_icon_base(fig_size=(1,1), dpi=100):
    fig, ax = plt.subplots(figsize=fig_size, dpi=dpi)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.set_axis_off()
    return fig, ax

def create_sunny_icon():
    fig, ax = create_icon_base()
    ax.add_patch(patches.Circle((0.5, 0.5), 0.4, color='yellow'))
    for angle in range(0, 360, 45):
        x = 0.5 + 0.45 * np.cos(np.radians(angle))
        y = 0.5 + 0.45 * np.sin(np.radians(angle))
        ax.plot([0.5, x], [0.5, y], color='yellow')
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_moonlight_icon():
    fig, ax = create_icon_base()
    ax.add_patch(patches.Circle((0.5, 0.5), 0.4, color='lightgray'))
    ax.add_patch(patches.Circle((0.6, 0.6), 0.35, color='darkgray'))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_partially_cloudy_sun_icon():
    fig, ax = create_icon_base()
    # Sun
    ax.add_patch(patches.Circle((0.3, 0.3), 0.3, color='yellow'))
    for angle in range(0, 360, 45):
        x = 0.3 + 0.35 * np.cos(np.radians(angle))
        y = 0.3 + 0.35 * np.sin(np.radians(angle))
        ax.plot([0.3, x], [0.3, y], color='yellow')
    # Cloud
    ax.add_patch(patches.Ellipse((0.7, 0.7), 0.6, 0.4, color='white'))
    ax.add_patch(patches.Circle((0.6, 0.65), 0.2, color='white'))
    ax.add_patch(patches.Circle((0.8, 0.65), 0.2, color='white'))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_partially_cloudy_moon_icon():
    fig, ax = create_icon_base()
    # Moon
    ax.add_patch(patches.Circle((0.3, 0.3), 0.3, color='lightgray'))
    ax.add_patch(patches.Circle((0.4, 0.4), 0.25, color='darkgray'))
    # Cloud
    ax.add_patch(patches.Ellipse((0.7, 0.7), 0.6, 0.4, color='white'))
    ax.add_patch(patches.Circle((0.6, 0.65), 0.2, color='white'))
    ax.add_patch(patches.Circle((0.8, 0.65), 0.2, color='white'))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_cloudy_icon():
    fig, ax = create_icon_base()
    ax.add_patch(patches.Ellipse((0.5, 0.5), 0.8, 0.5, color='gray'))
    ax.add_patch(patches.Circle((0.4, 0.55), 0.3, color='gray'))
    ax.add_patch(patches.Circle((0.6, 0.55), 0.3, color='gray'))
    ax.add_patch(patches.Circle((0.3, 0.45), 0.25, color='gray'))
    ax.add_patch(patches.Circle((0.7, 0.45), 0.25, color='gray'))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_mostly_cloudy_rain_icon():
    fig, ax = create_icon_base()
    # Cloud
    ax.add_patch(patches.Ellipse((0.5, 0.7), 0.8, 0.5, color='gray'))
    ax.add_patch(patches.Circle((0.4, 0.75), 0.3, color='gray'))
    ax.add_patch(patches.Circle((0.6, 0.75), 0.3, color='gray'))
    # Rain
    for i in range(3):
        ax.plot([0.3 + i*0.2, 0.25 + i*0.2], [0.4, 0.2], color='blue')
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_mostly_cloudy_storming_icon():
    fig, ax = create_icon_base()
    # Cloud
    ax.add_patch(patches.Ellipse((0.5, 0.7), 0.8, 0.5, color='darkgray'))
    ax.add_patch(patches.Circle((0.4, 0.75), 0.3, color='darkgray'))
    ax.add_patch(patches.Circle((0.6, 0.75), 0.3, color='darkgray'))
    # Lightning
    ax.add_patch(patches.Polygon([[0.4, 0.4], [0.5, 0.6], [0.6, 0.4], [0.5, 0.5]], color='yellow'))
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_fog_or_mist_icon():
    fig, ax = create_icon_base()
    for y in [0.3, 0.5, 0.7]:
        ax.plot([0.1, 0.9], [y, y], color='lightgray', linewidth=5, alpha=0.7)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_snowing_icon():
    fig, ax = create_icon_base()
    # Cloud
    ax.add_patch(patches.Ellipse((0.5, 0.8), 0.8, 0.4, color='gray'))
    # Snowflakes
    for pos in [(0.3,0.5), (0.5,0.4), (0.7,0.5), (0.4,0.3), (0.6,0.3)]:
        ax.text(pos[0], pos[1], '*', color='white', fontsize=20)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_wintry_mix_icon():
    fig, ax = create_icon_base()
    # Cloud
    ax.add_patch(patches.Ellipse((0.5, 0.8), 0.8, 0.4, color='gray'))
    # Rain and Snow
    ax.plot([0.3, 0.25], [0.5, 0.3], color='blue')
    ax.plot([0.5, 0.45], [0.5, 0.3], color='blue')
    ax.text(0.7, 0.4, '*', color='white', fontsize=20)
    ax.text(0.6, 0.3, '*', color='white', fontsize=20)
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

def create_rain_icon():
    fig, ax = create_icon_base()
    # Cloud
    ax.add_patch(patches.Ellipse((0.5, 0.8), 0.8, 0.4, color='gray'))
    # Rain
    for i in range(5):
        ax.plot([0.2 + i*0.15, 0.15 + i*0.15], [0.6, 0.4], color='blue')
    buf = io.BytesIO()
    plt.savefig(buf, format='png', bbox_inches='tight', pad_inches=0, transparent=True)
    buf.seek(0)
    img = plt.imread(buf)
    plt.close(fig)
    buf.close()
    return img

# --- Configuration (for $mtwx) ---
CITIES = {
"Billings": (45.8072, -108.5422, "KBIL"),
"Bozeman": (45.7776, -111.1619, "KBZN"),
"Butte": (45.9472, -112.4978, "KBTM"),
"Great Falls": (47.4819, -111.3706, "KGTF"),
"Helena": (46.6069, -111.9845, "KHLN"),
"Kalispell": (48.3122, -114.2447, "KGPI"),
"Missoula": (46.9167, -114.0919, "KMSO"),
"Glasgow": (48.2042, -106.6219, "KGGW"),
"Havre": (48.5428, -109.7931, "KHVR"),
"Sidney": (47.7069, -104.1536, "KSDY"),
"Glendive": (47.1056, -104.8189, "KGDV"),
"Lewistown": (47.0500, -109.4167, "KLWT"),
"Livingston": (45.6625, -110.3500, "KLVM"),
"Miles City": (46.4083, -105.8842, "KMLS"),
"Cut Bank": (48.5939, -112.3328, "KCTB"),
"Dillon": (45.2139, -112.6342, "KDLN"),
}
CITY_OFFSETS = {
"Billings": (0.1, -0.1),
"Bozeman": (-0.1, 0.1),
"Great Falls": (0.2, 0.2),
"Missoula": (0.1, 0.1),
"Helena": (-0.1, -0.1),
"Kalispell": (0.05, 0.05),
"Sidney": (-0.23, -0.05), # <-- Offset for Sidney
}
SILENT_STATIONS = {
"West Yellowstone": (44.6884, -111.1175, "KWYS"),
"Wolf Point": (48.0942, -105.5714, "KOLF"),
"Sheridan (WY)": (44.7692, -106.9797, "KSHR"),
"Salmon (ID)": (45.1203, -113.8817, "KSMN"),
"Roundup": (46.4636, -108.5303, "KRPX"),
"Broadus": (45.4389, -105.4122, "KBDX"),
}
logging.info("Generating weather icons...")
WEATHER_ICONS = {
    'Sunny': create_sunny_icon(),
    'Moonlight': create_moonlight_icon(),
    'Partially Cloudy (Sun)': create_partially_cloudy_sun_icon(),
    'Partially Cloudy (Moon)': create_partially_cloudy_moon_icon(),
    'Cloudy': create_cloudy_icon(),
    'Mostly Cloudy & Rain': create_mostly_cloudy_rain_icon(),
    'Mostly Cloudy & Storming': create_mostly_cloudy_storming_icon(),
    'Fog or Mist': create_fog_or_mist_icon(),
    'Snowing': create_snowing_icon(),
    'Wintry Mix': create_wintry_mix_icon(),
    'Rain': create_rain_icon(),
}
logging.info("Weather icons generated.")

FIG_BG_COLOR = '#b0c4de'
MAP_EXTENT = [-116.1, -104.0, 44.3, 49.1] # [lon_min, lon_max, lat_min, lat_max]
LAND_COLOR = '#f5f5dc'
OCEAN_COLOR = '#b0e0e6'
STATE_BORDER_COLOR = '#8b4513'
COUNTY_BORDER_COLOR = '#27522b' # Visible Gray
MAJOR_ROAD_COLOR = '#696969'
SECONDARY_ROAD_COLOR = '#a9a9a9'
BBOX_STYLE = dict(boxstyle="round,pad=0.4", facecolor='white', alpha=0.85, edgecolor='lightgray', linewidth=0.5)
FONT_SIZE_CITY = 10
FONT_SIZE_DATA = 8
FONT_SIZE_WEATHER = 8
FONT_SIZE_ICAO = 6 
FONT_SIZE_TITLE = 20
FONT_SIZE_LEGEND = 9
FONT_FAMILY = 'serif'
ALERT_COLORS = {
"Extreme": "#FF0000",
"Severe": "#FFA500",
"Moderate": "#FFFF00",
"Minor": "#00FFFF",
"Unknown": "#808080"
}
ALERT_ALPHA = 0.25
# --- New NW (WA,OR,ID,MT,WY) Configuration ---
CITIES_NW = {
# Montana Cities
"Billings": (45.8072, -108.5422, "KBIL"),
"Bozeman": (45.7776, -111.1619, "KBZN"),
"Great Falls": (47.4819, -111.3706, "KGTF"),
"Helena": (46.6069, -111.9845, "KHLN"),
"Kalispell": (48.3122, -114.2447, "KGPI"),
"Missoula": (46.9167, -114.0919, "KMSO"),
"Miles City": (46.4083, -105.8842, "KMLS"),
# Washington Cities
"Seattle": (47.4490, -122.3094, "KSEA"),
"Spokane": (47.6199, -117.5338, "KGEG"),
# Oregon Cities
"Portland": (45.5887, -122.5975, "KPDX"),
"Medford": (42.3742, -122.8735, "KMFR"),
# Idaho Cities
"Boise": (43.5644, -116.2228, "KBOI"),
"Pocatello": (42.9108, -112.5958, "KPIH"),
# Wyoming Cities
"Cheyenne": (41.1558, -104.7761, "KCYS"),
"Casper": (42.8972, -106.4642, "KCPR"),
"Jackson": (43.6075, -110.7381, "KJAC"),
}
# Offsets for the 5-state region
CITY_OFFSETS_NW = {
"Billings": (0.1, -0.1),
"Bozeman": (-0.1, 0.1),
"Great Falls": (0.2, 0.2),
"Missoula": (0.1, 0.1),
"Helena": (-0.1, -0.1),
"Kalispell": (0.05, 0.05),
"Seattle": (0.1, 0.1),
"Spokane": (0.1, -0.1),
"Portland": (0.1, 0.1),
"Boise": (0.1, -0.1),
"Cheyenne": (0.1, -0.1),
"Casper": (0.1, -0.1),
"Jackson": (0.1, 0.1),
}
SILENT_STATIONS_NW = {
# Montana
"Cut Bank": (48.5939, -112.3328, "KCTB"),
"Dillon": (45.2139, -112.6342, "KDLN"),
"Glasgow": (48.2042, -106.6219, "KGGW"),
"Havre": (48.5428, -109.7931, "KHVR"),
"Lewistown": (47.0500, -109.4167, "KLWT"),
"Livingston": (45.6625, -110.3500, "KLVM"),
"Sidney": (47.7069, -104.1536, "KSDY"),
"West Yellowstone": (44.6884, -111.1175, "KWYS"),
"Wolf Point": (48.0942, -105.5714, "KOLF"),
# Washington
"Bellingham": (48.7928, -122.5375, "KBLI"),
"Olympia": (46.9714, -122.9033, "KOLM"),
"Pullman": (46.7444, -117.1094, "KPUW"),
"Ephrata": (47.3061, -119.5211, "KEPH"),
"Yakima": (46.5681, -120.5442, "KYKM"),
# Oregon
"Astoria": (46.1578, -123.8794, "KAST"),
"Eugene": (44.1244, -123.2122, "KEUG"),
"Bend": (44.0947, -121.2003, "KBDN"),
"Pendleton": (45.6950, -118.8411, "KPDT"),
"Burns": (43.5900, -119.0069, "KBNO"),
# Idaho
"Coeur d'Alene": (47.7750, -116.8211, "KCOE"),
"Lewiston": (46.3744, -117.0153, "KLWS"),
"Twin Falls": (42.4817, -114.4878, "KTWF"),
"Salmon": (45.1203, -113.8817, "KSMN"),
# Wyoming
"Cody": (44.5203, -109.0239, "KCOD"),
"Riverton": (43.0642, -108.4597, "KRIW"),
"Rock Springs": (41.6000, -109.0653, "KRKS"),
"Sheridan": (44.7692, -106.9797, "KSHR"),
}
# Map extent to cover only WA, OR, ID, MT, WY
MAP_EXTENT_NW = [-125.0, -104.0, 41.0, 49.2]

# --- *** REMOVED OLD/UNUSED SATELLITE FUNCTIONS *** ---
# Removed fetch_with_cache, proj_west globals,
# fetch_satellite_overlay_west, and add_satellite_overlay_west
# as they are no longer needed.

# --- *** NEW SATELLITE FUNCTIONS (EAST / THREDDS for MT) *** ---
# This function is used by BOTH mtwx and nwwx
def fetch_satellite_data_east_thredds():
    """
    Fetches the latest GOES-16 Band 13 (IR) data from UCAR THREDDS.
    """
    logging.info("Attempting to fetch satellite data from UCAR THREDDS...")
    
    dates_to_try = [dt.utcnow(), dt.utcnow() - timedelta(days=1)]
    
    for date_to_try in dates_to_try:
        try:
            catalog_url = (
                'https://thredds.ucar.edu/thredds/catalog/satellite/goes/east/products/'
                'CloudAndMoistureImagery/CONUS/Channel13/{:%Y%m%d}/'
                'catalog.xml'.format(date_to_try)
            )
            logging.info(f"Checking for data in: {catalog_url}")
            cat = TDSCatalog(catalog_url)
            
            if not cat.datasets:
                logging.warning(f"No datasets found for date: {date_to_try.strftime('%Y-%m-%d')}")
                continue 
                
            dataset = cat.datasets[-1] 
            logging.info(f"Found latest dataset: {dataset.name}")
            
            ds = dataset.remote_access(service='OPENDAP')
            ds = NetCDF4DataStore(ds)
            ds = xr.open_dataset(ds)
            
            dat = ds.metpy.parse_cf('Sectorized_CMI')
            sat_proj = dat.metpy.cartopy_crs
            x_coords = dat['x']
            y_coords = dat['y']
            
            bt_kelvin = dat.values
            bt_celsius = bt_kelvin - 273.15
            
            logging.info("Successfully fetched and processed satellite data.")
            return bt_celsius, x_coords, y_coords, sat_proj

        except Exception as e:
            logging.error(f"--- SATELLITE DATA FAILED for {date_to_try.strftime('%Y-%m-%d')} ---")
            print(f"--- SATELLITE DATA FAILED for {date_to_try.strftime('%Y-%m-%d')} ---")
            logging.error(f"Error: {e}")
            print(f"Error: {e}")
            continue 

    logging.error("--- SATELLITE DATA FAILED ---")
    print("--- SATELLITE DATA FAILED ---")
    logging.error("Failed to find valid satellite data after checking all sources.")
    print("Failed to find valid satellite data after checking all sources.")
    print("The map will be generated without the satellite overlay.")
    return None, None, None, None

# This function is used by BOTH mtwx and nwwx
def add_satellite_overlay_east_thredds(fig, ax, clip_patch, text_outline, bt, x_coords, y_coords, sat_proj):
    """
    Adds the satellite IR data (as filled contours) and contour lines as an overlay.
    """
    
    if bt is None or x_coords is None or y_coords is None or sat_proj is None:
        logging.error("Cannot plot satellite overlay: Data is missing (download likely failed).")
        print("--- SATELLITE PLOTTING SKIPPED (Data was missing) ---")
        return

    try:
        logging.info("Plotting satellite overlay...")
        levels = np.arange(-80, 41, 5)
        cmap_bt = cm.get_cmap('gray')

        contour_bt = ax.contourf(x_coords, y_coords, bt, levels=levels, cmap=cmap_bt, 
                                 alpha=0.7, 
                                 transform=sat_proj, zorder=1.0, extend='both')
        
        contour_lines = ax.contour(x_coords, y_coords, bt, levels=levels, 
                                   colors='dimgrey', linewidths=0.7,
                                   alpha=0.6, transform=sat_proj, zorder=1.1)
        
        if clip_patch:
            pass
                
        # --- This adds the satellite colorbar *BELOW* the map ---
        divider = make_axes_locatable(ax)
        cax_bt = divider.append_axes("bottom", size="3%", pad=0.5, axes_class=plt.Axes)
        cbar_bt = fig.colorbar(contour_bt, cax=cax_bt, orientation='horizontal')
        cbar_bt.set_label('IR Brightness Temp (°C)', fontsize=FONT_SIZE_LEGEND, fontweight='bold', color='navy',
                          path_effects=text_outline)
        for label in cbar_bt.ax.get_xticklabels():
            label.set_path_effects(text_outline)
            label.set_color('navy')
        logging.info("Satellite overlay plotted successfully.")
            
    except Exception as e:
        logging.error(f"--- SATELLITE PLOTTING FAILED ---")
        print(f"--- SATELLITE PLOTTING FAILED ---")
        logging.error(f"An error occurred while drawing the satellite contours: {e}")
        print(f"An error occurred while drawing the satellite contours: {e}")
# --- END NEW SATELLITE FUNCTIONS (EAST) ---


# --- *** NEW RADAR FUNCTION (FROM GA_WX) *** ---
# This function is used by BOTH mtwx and nwwx
def add_radar_image_overlay(ax, cache_duration):
    """
    Fetches the Iowa State radar PNG and overlays it with transparency.
    Uses caching to avoid re-downloading.
    """
    logging.info("Attempting to fetch radar image overlay...")
    
    cache_file = "radar_cache.png"
    filepath = os.path.join(CACHE_DIR, cache_file) if CACHE_DIR else None
    img_data = None

    # Try loading from cache
    if filepath and is_cache_valid(filepath, cache_duration):
        try:
            with open(filepath, 'rb') as f:
                img_data = BytesIO(f.read())
            logging.info("Using cached radar image.")
        except Exception as e:
            logging.warning(f"Failed to read cached radar image: {e}")
            img_data = None

    # If cache failed or is stale, fetch new data
    if img_data is None:
        try:
            logging.info("Fetching new radar image...")
            url = 'https://mesonet.agron.iastate.edu/data/gis/images/4326/USCOMP/n0r_0.png'
            
            response = requests.get(url, timeout=10)
            if response.status_code != 200:
                logging.error(f"Failed to download radar image. Status: {response.status_code}")
                return
            
            img_data = BytesIO(response.content)
            
            # Save to cache
            if filepath:
                try:
                    with open(filepath, 'wb') as f:
                        f.write(response.content)
                    logging.info("Saved new radar image to cache.")
                except Exception as e:
                    logging.warning(f"Failed to save radar image to cache: {e}")
                    
        except Exception as e:
            logging.error(f"--- RADAR DOWNLOAD FAILED ---: {e}")
            return # Don't proceed if download failed

    # Process and plot the image data
    try:
        img_data.seek(0) # Ensure buffer is at the start
        img = Image.open(img_data).convert("RGBA")
        img_array = np.array(img)

        alpha = np.full(img_array.shape[:2], 255, dtype=np.uint8)
        near_black_pixels = (img_array[:, :, 0] < 5) & \
                            (img_array[:, :, 1] < 5) & \
                            (img_array[:, :, 2] < 5)
        alpha[near_black_pixels] = 0
        alpha[~near_black_pixels] = int(255 * 0.4) # 0.4 opacity
        img_array[:, :, 3] = alpha
        
        extent = [-126, -66, 24, 50]
        
        ax.imshow(img_array, origin='upper', extent=extent,
                  transform=ccrs.PlateCarree(),
                  zorder=1.8, # On top of temp, under counties
                 )
        logging.info("Radar image overlay plotted successfully.")
        
    except Exception as e:
        logging.error(f"--- RADAR PLOTTING FAILED ---")
        print(f"--- RADAR PLOTTING FAILED ---")
        logging.error(f"An error occurred while drawing the radar image: {e}")
        print(f"An error occurred while drawing the radar image: {e}")
# --- END RADAR FUNCTION ---


# --- *** NEW ASYNC METAR FUNCTIONS (FROM GA_WX) *** ---
# Replaces the old synchronous get_metar function
async def fetch_one_metar(session, icao):
    """Asynchronously fetches METAR data for a single station."""
    metar_url = f'https://aviationweather.gov/api/data/metar?ids={icao}&format=json&hours=0'
    try:
        async with session.get(metar_url, timeout=10) as response:
            if response.status != 200:
                logging.warning(f"Failed to fetch METAR for {icao}: Status {response.status}")
                return icao, None
            src = await response.text()
            if not src.strip():
                logging.warning(f"Empty METAR response for {icao}")
                return icao, None
            
            json_data = json.loads(src)
            return icao, json_data
    except Exception as e:
        logging.error(f"Error fetching METAR for {icao}: {e}")
        return icao, None

def parse_metar_json(json_data, icao, lat, lon):
    """Parses the JSON data from a METAR report."""
    try:
        if not json_data:
            raise ValueError(f"No METAR data found for {icao}.")

        raw_metar = json_data[0]['rawOb']
        main_body = raw_metar.split('RMK')[0]

        temp_f, dew_point_f = None, None
        temp_dew_pattern = re.search(r'\b(M?\d{2})/(M?\d{2})\b', main_body)
        if temp_dew_pattern:
            temp_str, dew_str = temp_dew_pattern.groups()
            temp_c = int(temp_str.replace('M', '-'))
            dew_point_c = int(dew_str.replace('M', '-'))
            temp_f = round((temp_c * 9 / 5) + 32)
            dew_point_f = round((dew_point_c * 9 / 5) + 32)

        wind_direction, wind_speed = None, None
        wind_pattern = re.search(r'(\d{3}|VRB)(\d{2})(G\d{2})?KT', main_body)
        if wind_pattern:
            wind_dir_str = wind_pattern.group(1)
            wind_direction = 0 if wind_dir_str == 'VRB' else int(wind_dir_str)
            wind_speed = int(wind_pattern.group(2))
        
        altimeter_inHg = None
        alt_pattern_us = re.search(r'\bA(\d{4})\b', main_body)
        if alt_pattern_us:
            alt_raw = alt_pattern_us.group(1)
            altimeter_inHg = float(alt_raw) / 100.0
        else:
            alt_pattern_q = re.search(r'\bQ(\d{4})\b', main_body)
            if alt_pattern_q:
                alt_raw = alt_pattern_q.group(1)
                alt_hpa = float(alt_raw)
                altimeter_inHg = round(alt_hpa * 0.02953, 2)
        
        cloud_info = extract_cloud_info(raw_metar)
        weather_codes = extract_weather_phenomena(raw_metar)
        day_flag = is_daytime(lat, lon)
        combined_cloud_layers = cloud_info['low'] + cloud_info['mid'] + cloud_info['high']
        condition = map_metar_weather_to_condition(weather_codes, combined_cloud_layers, day_flag)

        return {
            "temp_f": temp_f, "dew_point_f": dew_point_f,
            "wind_dir": wind_direction, "wind_spd": wind_speed,
            "alt_inHg": altimeter_inHg, "condition": condition
        }

    except Exception as e:
        logging.warning(f"Error parsing METAR data for {icao}: {e}")
        return {
            "temp_f": None, "dew_point_f": None,
            "wind_dir": None, "wind_spd": None,
            "alt_inHg": None, "condition": None
        }

async def fetch_all_metars_async(session, station_dict):
    """Creates and runs all METAR fetch tasks concurrently."""
    tasks = []
    for city, (lat, lon, icao) in station_dict.items():
        tasks.append(asyncio.create_task(fetch_one_metar(session, icao)))
    
    results = await asyncio.gather(*tasks)
    
    parsed_data = {}
    for icao, json_data in results:
        city_name = None
        lat, lon = None, None
        for city, (c_lat, c_lon, c_icao) in station_dict.items():
            if c_icao == icao:
                city_name = city
                lat, lon = c_lat, c_lon
                break
        
        if city_name:
            parsed_data[city_name] = parse_metar_json(json_data, icao, lat, lon)
            
    return parsed_data
# --- END ASYNC METAR FUNCTIONS ---


# --- Helper Functions (Weather/METAR Parsing) ---
def extract_cloud_info(metar):
    """Extracts cloud layers from a METAR string."""
    cloud_levels = {"low": [], "mid": [], "high": [], "vertical_visibility": None}
    main_body = metar.split('RMK')[0]
    cloud_pattern = re.compile(r'(FEW|SCT|BKB|OVC)(\d{3})|VV(\d{3})')
    cloud_matches = re.findall(cloud_pattern, main_body)
    for match in cloud_matches:
        if match[0]:
            cover = match[0]
            altitude_hundreds = int(match[1])
            altitude_ft = altitude_hundreds * 100
            if altitude_ft <= 6500:
                cloud_levels["low"].append((cover, altitude_ft))
            elif 6500 < altitude_ft <= 20000:
                cloud_levels["mid"].append((cover, altitude_ft))
            else:
                cloud_levels["high"].append((cover, altitude_ft))
        if match[2]:
            vv_hundreds = int(match[2])
            cloud_levels["vertical_visibility"] = vv_hundreds * 100
    return cloud_levels

def extract_weather_phenomena(metar):
    """Extracts weather phenomena codes (like 'TS' or 'RA') from a METAR."""
    main_body = metar.split('RMK')[0]
    weather_pattern = re.compile(
        r'(-|\+|VC)?(TS|SH|FZ|DR|BL|MI|BC|PR)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP)?(BR|FG|FU|VA|DU|SA|HZ|PY)?(PO|SQ|FC|SS|DS)?'
    )
    parts = main_body.split()
    weather_conditions = []
    
    for part in parts:
        if re.match(r'^(FEW|SCT|BKB|OVC|VV)\d{3}$', part) or \
           re.match(r'^\d{4}$', part) or \
           re.match(r'^M?\d{2}/M?\d{2}$', part) or \
           re.match(r'^[AQ]\d{4}$', part) or \
           re.match(r'^\d+SM$', part):
            continue
        
        match = re.match(weather_pattern, part)
        if match and any(match.groups()):
            weather_conditions.append(part)
            
    return weather_conditions

def map_metar_weather_to_condition(weather_codes, cloud_layers, is_day):
    """Maps raw METAR codes to a simplified weather condition string."""
    condition = None
    
    if any('TS' in code for code in weather_codes):
        condition = 'Mostly Cloudy & Storming'
    elif any('FZRA' in code or 'PL' in code or 'PE' in code for code in weather_codes):
        condition = 'Wintry Mix'
    elif any('SN' in code for code in weather_codes):
        condition = 'Snowing'
    elif any('RA' in code or 'SHRA' in code or 'DZ' in code for code in weather_codes):
        condition = 'Mostly Cloudy & Rain' if cloud_layers else 'Rain'
    elif any('FG' in code or 'BR' in code for code in weather_codes):
        condition = 'Fog or Mist'
    elif cloud_layers:
        covers = [layer[0] for layer in cloud_layers]
        if any(cover in ['BKN', 'OVC', 'BKB'] for cover in covers):
            condition = 'Cloudy'
        elif any(cover in ['FEW', 'SCT'] for cover in covers):
            condition = 'Partially Cloudy (Sun)' if is_day else 'Partially Cloudy (Moon)'
        else:
            condition = 'Sunny' if is_day else 'Moonlight'
    else:
        condition = 'Sunny' if is_day else 'Moonlight'
        
    return condition

def is_daytime(lat, lon):
    """Determines if it's daytime at a given lat/lon."""
    loc = LocationInfo(latitude=lat, longitude=lon)
    try:
        s = sun(loc.observer, date=datetime.now(timezone.utc))
        now = datetime.now(timezone.utc)
        return s['sunrise'] <= now <= s['sunset']
    except Exception:
        return True 

def get_nws_alerts(state='MT'):
    """Fetches active NWS alerts for a given state (e.g., 'MT' or 'WA,OR,ID,MT,WY')."""
    url = f"https://api.weather.gov/alerts/active?area={state}"
    headers = {
        "User-Agent": ("My-Standalone-Weather-Script (contact@example.com) "
                       "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ")
    }
    
    try:
        logging.info(f"Fetching NWS alerts for {state}...")
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        if "features" not in data:
            return []
            
        alerts = []
        for feature in data["features"]:
            props = feature.get("properties", {})
            geometry = feature.get("geometry", {})
            
            if not props or not geometry:
                continue

            coords_list = []
            geom_type = geometry.get("type")
            geom_coords = geometry.get("coordinates")

            if geom_type == "Polygon":
                coords_list = geom_coords 
            elif geom_type == "MultiPolygon":
                coords_list = [poly[0] for poly in geom_coords] 

            if not coords_list:
                continue

            severity = props.get("severity", "Unknown")
            alerts.append({
                "headline": props.get("headline", "No headline"),
                "event": props.get("event", "Unknown Event"),
                "severity": severity,
                "polygons": coords_list,
                "color": ALERT_COLORS.get(severity, ALERT_COLORS["Unknown"]),
                "affected_areas": props.get("areaDesc", "Unknown Area").replace(';', ',')
            })
        return alerts
        
    except requests.RequestException as e:
        logging.error(f"Error fetching NWS alerts: {e}")
        return []

# --- Map Generation Task (Montana) ---
async def generate_montana_map():
    """Generate and save the Montana weather map."""
    
    logging.info("Generating Montana weather map...")

    ALL_STATIONS_MT = CITIES.copy()
    ALL_STATIONS_MT.update(SILENT_STATIONS)
    
    all_temperatures = {}
    all_dew_points = {}
    all_wind_directions = {}
    all_wind_speeds = {}
    all_altimeters = {}
    all_weather_conditions = {}

    # --- *** ASYNC METAR FETCHING WITH CACHE *** ---
    metar_cache_file = "metar_mt_cache.json"
    metar_results = load_json_cache(metar_cache_file, CACHE_DURATION_SECONDS)
    
    if metar_results is None:
        logging.info("Fetching new METAR data for all stations (asynchronously)...")
        async with aiohttp.ClientSession() as session:
            metar_results = await fetch_all_metars_async(session, ALL_STATIONS_MT)
        save_json_cache(metar_cache_file, metar_results)
    else:
        logging.info("Using cached METAR data.")
    
    logging.info("Parsing METAR data...")
    for city, data in metar_results.items():
        if data:
            all_temperatures[city] = data.get("temp_f")
            all_dew_points[city] = data.get("dew_point_f")
            all_wind_directions[city] = data.get("wind_dir")
            all_wind_speeds[city] = data.get("wind_spd")
            all_altimeters[city] = data.get("alt_inHg")
            all_weather_conditions[city] = data.get("condition")
        else:
            all_temperatures[city] = None
            all_dew_points[city] = None
            all_wind_directions[city] = None
            all_wind_speeds[city] = None
            all_altimeters[city] = None
            all_weather_conditions[city] = None
    # --- *** END NEW METAR BLOCK *** ---

    logging.info("Interpolating gridded data...")
    points = [] 
    temp_values = []
    u_values = []
    v_values = []

    for city, temp in all_temperatures.items():
        lat, lon, _ = ALL_STATIONS_MT[city]
        
        if temp is not None:
            points.append((lon, lat))
            temp_values.append(temp)
        
            wind_dir = all_wind_directions.get(city)
            wind_spd = all_wind_speeds.get(city)
            
            if wind_dir is not None and wind_spd is not None and wind_spd > 0:
                # Convert from meteorological (from) to cartesian (to)
                rad_dir = np.radians(270 - wind_dir)
                u = wind_spd * np.cos(rad_dir)
                v = wind_spd * np.sin(rad_dir)
                u_values.append(u)
                v_values.append(v)
            else:
                u_values.append(0)
                v_values.append(0)

    grid_z = None
    grid_u = None
    grid_v = None
    grid_lon, grid_lat = None, None 

    if len(temp_values) >= 4:
        try:
            grid_lon = np.linspace(MAP_EXTENT[0], MAP_EXTENT[1], 150)
            grid_lat = np.linspace(MAP_EXTENT[2], MAP_EXTENT[3], 150)
            grid_lon_mesh, grid_lat_mesh = np.meshgrid(grid_lon, grid_lat)
            
            grid_z_cubic = griddata(points, temp_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_z_nearest = griddata(points, temp_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_z = np.where(np.isnan(grid_z_cubic), grid_z_nearest, grid_z_cubic)

            grid_u_cubic = griddata(points, u_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_u_nearest = griddata(points, u_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_u = np.where(np.isnan(grid_u_cubic), grid_u_nearest, grid_u_cubic)

            grid_v_cubic = griddata(points, v_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_v_nearest = griddata(points, v_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_v = np.where(np.isnan(grid_v_cubic), grid_v_nearest, grid_v_cubic)
        except Exception as e:
            logging.error(f"Error during interpolation: {e}")
            grid_z, grid_u, grid_v = None, None, None
    else:
        logging.warning("Not enough data to create contour map. Skipping.")
    # --- END INTERPOLATION BLOCK ---

    # --- NWS ALERTS WITH CACHE ---
    alert_cache_file = "alerts_mt_cache.json"
    alerts = load_json_cache(alert_cache_file, CACHE_DURATION_SECONDS)
    
    if alerts is None:
        alerts = get_nws_alerts(state='MT')
        save_json_cache(alert_cache_file, alerts)

    text_outline = [pe.withStroke(linewidth=2, foreground='white')]

    logging.info("Beginning map generation...")
    fig = plt.figure(figsize=(20, 10), facecolor=FIG_BG_COLOR)
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent(MAP_EXTENT)

    now = datetime.now()
    title = f"Montana - Detailed Weather Map\nGenerated: {now.strftime('%Y-%m-%d %I:%M %p')}"
    fig.suptitle(title, fontsize=FONT_SIZE_TITLE, fontweight='bold', y=0.91, color='navy',
                 path_effects=text_outline)

    ax.add_feature(cfeature.LAND, facecolor=LAND_COLOR, zorder=0)
    ax.add_feature(cfeature.OCEAN, facecolor=OCEAN_COLOR, zorder=0)

    clip_patch = None
    try:
        logging.info("Creating state clipping path for Montana...")
        target_states = ['Montana']
        state_geometries = []
        states_shp = shpreader.natural_earth(resolution='50m', category='cultural', name='admin_1_states_provinces')
        reader = shpreader.Reader(states_shp)
        for record in reader.records():
            state_name = record.attributes.get('name')
            if state_name in target_states:
                state_geometries.append(record.geometry)
        if not state_geometries:
            raise ValueError("Could not find Montana in shpreader.")
        combined_geom = unary_union(state_geometries)
        if not combined_geom:
            raise ValueError("Unary union of Montana geometry failed.")
        
        paths = geos_to_path(combined_geom)
        if not paths:
            raise ValueError("geos_to_path returned no paths for Montana.")
        
        combined_path = Path.make_compound_path(*paths)
        clip_patch = PathPatch(combined_path, transform=ccrs.PlateCarree(), facecolor='none', edgecolor='none')
        if clip_patch:
            ax.add_patch(clip_patch)
        else:
            raise ValueError("PathPatch creation failed for Montana.")
    except Exception as e:
        logging.error(f"Failed to create clip patch for Montana. Error: {e}")
        clip_patch = None
    if not clip_patch:
        logging.warning("Clipping patch could not be created. Contours and barbs will not be clipped.")

    cmap = cm.get_cmap('jet')
    boundaries = np.arange(-30, 122, 2)
    norm = BoundaryNorm(boundaries=boundaries, ncolors=cmap.N, extend='both')
    if grid_z is not None and grid_lon_mesh is not None and grid_lat_mesh is not None:
        contour_plot = ax.contourf(grid_lon_mesh, grid_lat_mesh, grid_z,
                                   levels=boundaries, cmap=cmap, norm=norm,
                                   transform=ccrs.PlateCarree(),
                                   zorder=1, alpha=0.6, extend='both')
        if clip_patch:
            if hasattr(contour_plot, 'collections'):
                for collection in contour_plot.collections:
                    collection.set_clip_path(clip_patch)
            else:
                contour_plot.set_clip_path(clip_patch)

    # --- *** SATELLITE & RADAR CALLS WITH CACHE *** ---
    sat_cache_file = "satellite_east_cache.pkl"
    sat_data = load_pickle_cache(sat_cache_file, CACHE_DURATION_SECONDS)
    
    if sat_data:
        bt, x_coords_sat, y_coords_sat, sat_proj = sat_data
    else:
        bt, x_coords_sat, y_coords_sat, sat_proj = fetch_satellite_data_east_thredds()
        if bt is not None: # Only cache if fetch was successful
            save_pickle_cache(sat_cache_file, (bt, x_coords_sat, y_coords_sat, sat_proj))
            
    add_satellite_overlay_east_thredds(fig, ax, clip_patch, text_outline, bt, x_coords_sat, y_coords_sat, sat_proj)

    # Pass cache duration to radar function
    add_radar_image_overlay(ax, CACHE_DURATION_SECONDS)
    # --- *** END SATELLITE & RADAR CALLS *** ---

    if grid_u is not None and grid_v is not None and grid_lon_mesh is not None and grid_lat_mesh is not None:
        s = 10
        barb_plot = ax.barbs(grid_lon_mesh[::s, ::s], grid_lat_mesh[::s, ::s],
                             grid_u[::s, ::s], grid_v[::s, ::s],
                             color='#4b0082', length=6, linewidth=1.0,
                             transform=ccrs.PlateCarree(), zorder=6, alpha=0.7)
        if clip_patch and hasattr(barb_plot, 'set_clip_path'):
            barb_plot.set_clip_path(clip_patch)

    ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
    ax.add_feature(cfeature.STATES, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    ax.add_feature(cfeature.BORDERS, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    
    try:
        counties_feature = USCOUNTIES.with_scale('5m') # 5m for better detail
        county_patches = ax.add_feature(counties_feature,
                                        edgecolor=COUNTY_BORDER_COLOR,
                                        facecolor='none',
                                        linewidth=1.2, # Thicker
                                        linestyle='-.',
                                        zorder=2,
                                        alpha=0.8) # More opaque
        if clip_patch:
            county_patches.set_clip_path(clip_patch)
    except Exception as e:
        logging.warning(f"Error loading counties with MetPy: {e}")

    try:
        roads_shpfilename = shpreader.natural_earth(resolution='50m', category='cultural', name='roads')
        roads_reader = shpreader.Reader(roads_shpfilename)
        
        relevant_roads = []
        map_bounds = MAP_EXTENT
        
        for record in roads_reader.records():
            road_type = record.attributes.get('type', 'Unknown')
            if road_type in ['Major Highway', 'Secondary Highway']: # Added Secondary
                geom = record.geometry
                if geom.bounds[0] <= map_bounds[1] and geom.bounds[2] >= map_bounds[0] and \
                   geom.bounds[1] <= map_bounds[3] and geom.bounds[3] >= map_bounds[2]:
                    relevant_roads.append((geom, road_type))

        for geometry, road_type in relevant_roads:
            color = MAJOR_ROAD_COLOR if road_type == 'Major Highway' else SECONDARY_ROAD_COLOR
            linewidth = 1.0 if road_type == 'Major Highway' else 0.8
            geom_patch = ax.add_geometries([geometry], ccrs.PlateCarree(), facecolor='none',
                                           edgecolor=color, linestyle='-', zorder=3, alpha=0.7, linewidth=linewidth)
            if clip_patch:
                geom_patch.set_clip_path(clip_patch)
    except Exception as e:
        logging.warning(f"Error loading roads: {e}")
    
    gl = ax.gridlines(draw_labels=True, linewidth=0.5, color='gray', alpha=0.5, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'size': 9, 'path_effects': text_outline}
    gl.ylabel_style = {'size': 9, 'path_effects': text_outline}

    cmap = cm.get_cmap('jet')
    boundaries = np.arange(-30, 122, 2)
    norm = BoundaryNorm(boundaries=boundaries, ncolors=cmap.N, extend='both')
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    sm.set_array([])

    logging.info("Plotting station data...")
    for city, temp in all_temperatures.items():
        base_lat, base_lon, icao = ALL_STATIONS_MT[city]
        
        if city in CITIES:
            lon_offset, lat_offset = CITY_OFFSETS.get(city, (0, 0))
            plot_lon = base_lon + lon_offset
            plot_lat = base_lat + lat_offset

            if lon_offset != 0 or lat_offset != 0:
                line = ax.plot([base_lon, plot_lon], [base_lat, plot_lat],
                               color='black', linewidth=0.7, linestyle=':',
                               transform=ccrs.PlateCarree(), zorder=9)[0]
                if clip_patch:
                    line.set_clip_path(clip_patch)
            
            city_text = ax.text(plot_lon, plot_lat + 0.08, city, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_CITY,
                                ha="center", va="bottom", color='black', fontweight='bold', zorder=16,
                                path_effects=text_outline)
            if clip_patch:
                city_text.set_clip_path(clip_patch)
            
            if temp is not None:
                color = cmap(norm(temp))
                scatter_point = ax.scatter(base_lon, base_lat, color=color, s=180, edgecolor='darkblue', linewidth=1,
                                           transform=ccrs.PlateCarree(), zorder=10, alpha=0.9)
                if clip_patch:
                    scatter_point.set_clip_path(clip_patch)
                temp_text = ax.text(plot_lon, plot_lat - 0.04, f"{temp:.0f}°F", color='navy',
                                    bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                    fontweight='bold', ha="center", va="top", zorder=12,
                                    path_effects=text_outline)
                if clip_patch:
                    temp_text.set_clip_path(clip_patch) 

            dew_point = all_dew_points.get(city)
            if dew_point is not None:
                dp_text = ax.text(plot_lon - 0.07, plot_lat - 0.16, f"DP: {dew_point:.0f}°F", color='#228b22',
                                  bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                  ha="right", va="top", zorder=12,
                                  path_effects=text_outline)
                if clip_patch:
                    dp_text.set_clip_path(clip_patch)
                
            alt_inHg = all_altimeters.get(city)
            if alt_inHg is not None:
                alt_text = ax.text(plot_lon + 0.07, plot_lat - 0.16, f"{alt_inHg:.2f}\"Hg", color='#4169e1',
                                   bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                   ha="left", va="top", zorder=12,
                                   path_effects=text_outline)
                if clip_patch:
                    alt_text.set_clip_path(clip_patch)

            condition = all_weather_conditions.get(city)
            if condition:
                cond_text = condition.split(' & ')[0] if ' & ' in condition else condition
                if condition in WEATHER_ICONS:
                    try:
                        img = WEATHER_ICONS[condition]
                        im = OffsetImage(img, zoom=0.2)
                        text_area = TextArea(
                            f" {cond_text}",
                            textprops=dict(
                                color='darkred', fontsize=FONT_SIZE_WEATHER,
                                fontweight='bold', va='center'
                            )
                        )
                        packer = HPacker(
                            children=[im, text_area],
                            sep=2, align="center", pad=0 
                        )
                        ab = AnnotationBbox(
                            packer, (plot_lon, plot_lat - 0.28),
                            xybox=(0, 0), xycoords='data',
                            boxcoords="offset points", frameon=True,
                            box_alignment=(0.5, 1.0), zorder=20,
                            bboxprops=dict(
                                boxstyle="round,pad=0.3", 
                                facecolor='lightyellow', alpha=0.8,
                                edgecolor='gray', linewidth=0.5
                            )
                        )
                        if clip_patch: ab.set_clip_path(clip_patch)
                        ax.add_artist(ab)
                    except Exception as e:
                        logging.warning(f"Couldn't draw the weather icon for {condition} "
                                       f"({e}); showing it as text instead.")
                        cond_text_obj = ax.text(plot_lon, plot_lat - 0.28, cond_text, color='darkred',
                                bbox=dict(boxstyle="round,pad=0.3", facecolor='lightyellow', alpha=0.8),
                                transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_WEATHER,
                                ha="center", va="top", zorder=12, fontweight='bold',
                                path_effects=text_outline)
                        if clip_patch: cond_text_obj.set_clip_path(clip_patch)
                else: 
                    cond_text_obj = ax.text(plot_lon, plot_lat - 0.28, cond_text, color='darkred',
                            bbox=dict(boxstyle="round,pad=0.3", facecolor='lightyellow', alpha=0.8),
                            transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_WEATHER,
                            ha="center", va="top", zorder=12, fontweight='bold',
                            path_effects=text_outline)
                    if clip_patch: cond_text_obj.set_clip_path(clip_patch)
        
        else:
            if temp is not None:
                color = cmap(norm(temp))
                scatter_point = ax.scatter(base_lon, base_lat, color=color, s=25, edgecolor='black', linewidth=0.5,
                                           transform=ccrs.PlateCarree(), zorder=7, alpha=0.8)
                if clip_patch:
                    scatter_point.set_clip_path(clip_patch)
                text_obj = ax.text(base_lon, base_lat + 0.05, icao, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_ICAO,
                                   ha="center", va="bottom", color='black', fontweight='normal', zorder=8,
                                   path_effects=[pe.withStroke(linewidth=1, foreground='white')])
                if clip_patch:
                    text_obj.set_clip_path(clip_patch)

    logging.info("Plotting NWS alerts...")
    alert_handles = {}
    for alert in alerts:
        for polygon_coords in alert['polygons']:
            lons, lats = zip(*polygon_coords)
            fill_poly = ax.fill(lons, lats, color=alert['color'], alpha=ALERT_ALPHA,
                                transform=ccrs.PlateCarree(), zorder=5, hatch='//')[0]
            line_poly = ax.plot(lons, lats, color=alert['color'], linewidth=1.5,
                                transform=ccrs.PlateCarree(), zorder=5)[0]
            if clip_patch:
                fill_poly.set_clip_path(clip_patch)
                line_poly.set_clip_path(clip_patch)
            
            if alert['event'] not in alert_handles:
                alert_handles[alert['event']] = mpatches.Patch(
                    color=alert['color'], alpha=0.4, label=alert['event'], hatch='//'
                )

    # --- Temp Colorbar (already uses make_axes_locatable) ---
    divider = make_axes_locatable(ax)
    cax = divider.append_axes("right", size="3%", pad=0.1, axes_class=plt.Axes)
    cbar = fig.colorbar(sm, cax=cax, orientation='vertical')
    
    cbar.set_label('Temperature (°F)', fontsize=FONT_SIZE_LEGEND, fontweight='bold', color='navy',
                   path_effects=text_outline)
    cbar.set_ticks(np.arange(-30, 121, 10)) 
    for label in cbar.ax.get_yticklabels():
        label.set_path_effects(text_outline)
        label.set_color('navy')

    legend_handles = [
        mlines.Line2D([], [], color='black', marker='o', linestyle='None', markersize=12,
                      markeredgecolor='darkblue', markeredgewidth=1, label='City/Temp'),
        mlines.Line2D([], [], color='#228b22', marker='_', linestyle='None', markersize=12,
                      mew=3, label='Dew Point (°F)'),
        mlines.Line2D([], [], color='#4169e1', marker='_', linestyle='None', markersize=12,
                      mew=3, label='Altimeter (inHg)'),
        mlines.Line2D([], [], color='#4b0082', marker='|', linestyle='None', markersize=12,
                      mew=3, label='Wind Barb (Grid)'),
        mpatches.Patch(color='lightyellow', alpha=0.8, label='Weather Condition'),
        mlines.Line2D([], [], color='black', linestyle=':', linewidth=0.7, label='Offset Leader'),
        mlines.Line2D([], [], color=COUNTY_BORDER_COLOR, linestyle='-.', linewidth=0.8, label='County Border'),
        mpatches.Patch(color=MAJOR_ROAD_COLOR, label='Major Highway', alpha=0.7),
        mpatches.Patch(color=SECONDARY_ROAD_COLOR, label='Secondary Highway', alpha=0.7), # Added Secondary
    ]
    legend_handles.extend(alert_handles.values())

    # --- *** MODIFIED: Legend placed in bottom-left *** ---
    leg = ax.legend(handles=legend_handles, loc='lower left', fontsize=FONT_SIZE_LEGEND,
                    bbox_to_anchor=(0.0, 0.0), facecolor='white', framealpha=0.9,
                    edgecolor='lightgray', fancybox=True, ncol=2)
    leg.get_frame().set_linewidth(0.5)

    for text in leg.get_texts():
        text.set_path_effects(text_outline)

    # --- Console and File Output ---
    wwa_text = "### 🔔 Active Weather Alerts in Montana:\n"
    if alerts:
        event_groups = {}
        for alert in alerts:
            evt = alert['event']
            if evt not in event_groups:
                event_groups[evt] = {"severity": alert['severity'], "areas": set()}
            event_groups[evt]["areas"].update(
                [area.strip() for area in alert['affected_areas'].split(',')]
            )
        
        for event, data in event_groups.items():
            wwa_text += f"**{event}** ({data['severity']}):\n"
            wwa_text += f"> {', '.join(sorted(list(data['areas'])))}\n"
    else:
        wwa_text = "✅ No active weather alerts for Montana at this time."

    print("\n" + "="*30)
    print(wwa_text.replace("### 🔔 ", "").replace("**", "").replace("> ", "")) 
    print("="*30 + "\n")

    # --- Use bbox_inches='tight' for saved file ---
    buf = io.BytesIO()
    # --- MODIFIED: Use bbox_inches='tight' and higher DPI ---
    plt.savefig(buf, format='png', facecolor=fig.get_facecolor(), dpi=200, bbox_inches='tight')
    buf.seek(0)
    
    # --- *** UPDATED: Save to output dir with static name *** ---
    script_dir = os.path.dirname(os.path.abspath(__file__))
    OUTPUT_DIR = fb_paths.output_dir()
    
    try:
        if not os.path.exists(OUTPUT_DIR):
            os.makedirs(OUTPUT_DIR)
            logging.info(f"Created output directory: {OUTPUT_DIR}")
    except Exception as e:
        logging.error(f"Could not create output directory: {e}. Saving to script directory.")
        OUTPUT_DIR = script_dir
    
    output_filename = "mt_detailed_weather.png"
    output_filepath = os.path.join(OUTPUT_DIR, output_filename)
    
    try:
        with open(output_filepath, 'wb') as f:
            f.write(buf.getbuffer())
        logging.info(f"Map successfully saved to {output_filepath}")
        print(f"GUI_OUTPUT_PATH:{output_filepath}")
    except Exception as e:
        logging.error(f"Error saving map to file: {e}")
    finally:
        buf.close()
    
    # --- Manually set the bottom margin for plot window ---
    plt.subplots_adjust(bottom=0.15)
        
    plt.close(fig)

# --- Map Generation Task (Northwest) ---
async def generate_northwest_map():
    """Generate and send the U.S. Northwest weather map in the background."""
    
    logging.info("Generating Northwest U.S. weather map...")
    
    ALL_STATIONS_NW = CITIES_NW.copy()
    ALL_STATIONS_NW.update(SILENT_STATIONS_NW)
    
    all_temperatures = {}
    all_dew_points = {}
    all_wind_directions = {}
    all_wind_speeds = {}
    all_altimeters = {}
    all_weather_conditions = {}

    # --- *** ASYNC METAR FETCHING WITH CACHE *** ---
    metar_cache_file = "metar_nw_cache.json"
    metar_results = load_json_cache(metar_cache_file, CACHE_DURATION_SECONDS)
    
    if metar_results is None:
        logging.info("Fetching new METAR data for all stations (asynchronously)...")
        async with aiohttp.ClientSession() as session:
            metar_results = await fetch_all_metars_async(session, ALL_STATIONS_NW)
        save_json_cache(metar_cache_file, metar_results)
    else:
        logging.info("Using cached METAR data.")
    
    logging.info("Parsing METAR data...")
    for city, data in metar_results.items():
        if data:
            all_temperatures[city] = data.get("temp_f")
            all_dew_points[city] = data.get("dew_point_f")
            all_wind_directions[city] = data.get("wind_dir")
            all_wind_speeds[city] = data.get("wind_spd")
            all_altimeters[city] = data.get("alt_inHg")
            all_weather_conditions[city] = data.get("condition")
        else:
            all_temperatures[city] = None
            all_dew_points[city] = None
            all_wind_directions[city] = None
            all_wind_speeds[city] = None
            all_altimeters[city] = None
            all_weather_conditions[city] = None
    # --- *** END NEW METAR BLOCK *** ---

    logging.info("Interpolating gridded data...")
    points = [] 
    temp_values = []
    u_values = []
    v_values = []

    for city, temp in all_temperatures.items():
        lat, lon, _ = ALL_STATIONS_NW[city]
        
        if temp is not None:
            points.append((lon, lat))
            temp_values.append(temp)
        
            wind_dir = all_wind_directions.get(city)
            wind_spd = all_wind_speeds.get(city)
            
            if wind_dir is not None and wind_spd is not None and wind_spd > 0:
                rad_dir = np.radians(270 - wind_dir)
                u = wind_spd * np.cos(rad_dir)
                v = wind_spd * np.sin(rad_dir)
                u_values.append(u)
                v_values.append(v)
            else:
                u_values.append(0)
                v_values.append(0)

    grid_z = None
    grid_u = None
    grid_v = None
    grid_lon, grid_lat = None, None 

    if len(temp_values) >= 4:
        try:
            grid_lon = np.linspace(MAP_EXTENT_NW[0], MAP_EXTENT_NW[1], 150)
            grid_lat = np.linspace(MAP_EXTENT_NW[2], MAP_EXTENT_NW[3], 150)
            grid_lon_mesh, grid_lat_mesh = np.meshgrid(grid_lon, grid_lat)
            
            grid_z_cubic = griddata(points, temp_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_z_nearest = griddata(points, temp_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_z = np.where(np.isnan(grid_z_cubic), grid_z_nearest, grid_z_cubic)

            grid_u_cubic = griddata(points, u_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_u_nearest = griddata(points, u_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_u = np.where(np.isnan(grid_u_cubic), grid_u_nearest, grid_u_cubic)

            grid_v_cubic = griddata(points, v_values, (grid_lon_mesh, grid_lat_mesh), method='cubic')
            grid_v_nearest = griddata(points, v_values, (grid_lon_mesh, grid_lat_mesh), method='nearest')
            grid_v = np.where(np.isnan(grid_v_cubic), grid_v_nearest, grid_v_cubic)
        except Exception as e:
            logging.error(f"Error during interpolation: {e}")
            grid_z, grid_u, grid_v = None, None, None
    else:
        logging.warning("Not enough data to create contour map. Skipping.")
    # --- END INTERPOLATION BLOCK ---

    # --- NWS ALERTS WITH CACHE ---
    alert_cache_file = "alerts_nw_cache.json"
    alerts = load_json_cache(alert_cache_file, CACHE_DURATION_SECONDS)
    
    if alerts is None:
        alerts = get_nws_alerts(state='WA,OR,ID,MT,WY')
        save_json_cache(alert_cache_file, alerts)

    text_outline = [pe.withStroke(linewidth=2, foreground='white')]

    logging.info("Beginning map generation...")
    fig = plt.figure(figsize=(20, 10), facecolor=FIG_BG_COLOR) # Wide aspect ratio
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent(MAP_EXTENT_NW)

    now = datetime.now()
    title = f"U.S. Northwest - Detailed Weather Map\nGenerated: {now.strftime('%Y-%m-%d %I:%M %p')}"
    fig.suptitle(title, fontsize=FONT_SIZE_TITLE, fontweight='bold', y=0.91, color='navy',
                 path_effects=text_outline)

    ax.add_feature(cfeature.LAND, facecolor=LAND_COLOR, zorder=0)
    ax.add_feature(cfeature.OCEAN, facecolor=OCEAN_COLOR, zorder=0)

    clip_patch = None
    try:
        logging.info("Creating state clipping path for Northwest...")
        target_states = ['Washington', 'Oregon', 'Idaho', 'Montana', 'Wyoming']
        state_geometries = []
        states_shp = shpreader.natural_earth(resolution='50m', category='cultural', name='admin_1_states_provinces')
        reader = shpreader.Reader(states_shp)
        for record in reader.records():
            state_name = record.attributes.get('name')
            if state_name in target_states:
                state_geometries.append(record.geometry)
        if not state_geometries:
            raise ValueError("Could not find any of the target states in shpreader.")
        combined_geom = unary_union(state_geometries)
        if not combined_geom:
            raise ValueError("Unary union of state geometries failed.")
        
        paths = geos_to_path(combined_geom)
        if not paths:
            raise ValueError("geos_to_path returned no paths.")
        
        combined_path = Path.make_compound_path(*paths)
        clip_patch = PathPatch(combined_path, transform=ccrs.PlateCarree(), facecolor='none', edgecolor='none')
        if clip_patch:
            ax.add_patch(clip_patch)
        else:
            raise ValueError("PathPatch creation failed.")
    except Exception as e:
        logging.error(f"Failed to create clip patch. Error: {e}")
        clip_patch = None
    if not clip_patch:
        logging.warning("Clipping patch could not be created. Contours and barbs will not be clipped.")

    cmap = cm.get_cmap('jet')
    boundaries = np.arange(-30, 122, 2)
    norm = BoundaryNorm(boundaries=boundaries, ncolors=cmap.N, extend='both')
    if grid_z is not None and grid_lon_mesh is not None and grid_lat_mesh is not None:
        contour_plot = ax.contourf(grid_lon_mesh, grid_lat_mesh, grid_z,
                                   levels=boundaries, cmap=cmap, norm=norm,
                                   transform=ccrs.PlateCarree(),
                                   zorder=1, alpha=0.6, extend='both')
        if clip_patch:
            if hasattr(contour_plot, 'collections'):
                for collection in contour_plot.collections:
                    collection.set_clip_path(clip_patch)
            else:
                contour_plot.set_clip_path(clip_patch)

    # --- *** SATELLITE & RADAR CALLS WITH CACHE *** ---
    # This will re-use the *same* cache file as the MT map, which is efficient!
    sat_cache_file = "satellite_east_cache.pkl" 
    sat_data = load_pickle_cache(sat_cache_file, CACHE_DURATION_SECONDS)
    
    if sat_data:
        bt, x_coords_sat, y_coords_sat, sat_proj = sat_data
    else:
        bt, x_coords_sat, y_coords_sat, sat_proj = fetch_satellite_data_east_thredds()
        if bt is not None: # Only cache if fetch was successful
            save_pickle_cache(sat_cache_file, (bt, x_coords_sat, y_coords_sat, sat_proj))
            
    add_satellite_overlay_east_thredds(fig, ax, clip_patch, text_outline, bt, x_coords_sat, y_coords_sat, sat_proj)

    # This will also re-use the radar cache
    add_radar_image_overlay(ax, CACHE_DURATION_SECONDS)
    # --- *** END SATELLITE & RADAR CALLS *** ---

    if grid_u is not None and grid_v is not None and grid_lon_mesh is not None and grid_lat_mesh is not None:
        s = 10
        barb_plot = ax.barbs(grid_lon_mesh[::s, ::s], grid_lat_mesh[::s, ::s],
                             grid_u[::s, ::s], grid_v[::s, ::s],
                             color='#4b0082', length=6, linewidth=1.0,
                             transform=ccrs.PlateCarree(), zorder=6, alpha=0.7)
        if clip_patch and hasattr(barb_plot, 'set_clip_path'):
            barb_plot.set_clip_path(clip_patch)

    ax.add_feature(cfeature.COASTLINE, edgecolor='navy', linewidth=0.8, zorder=3)
    ax.add_feature(cfeature.STATES, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    ax.add_feature(cfeature.BORDERS, zorder=4, linestyle="-", edgecolor=STATE_BORDER_COLOR, linewidth=1.5)
    
    try:
        counties_feature = USCOUNTIES.with_scale('5m')
        county_patches = ax.add_feature(counties_feature,
                                        edgecolor=COUNTY_BORDER_COLOR,
                                        facecolor='none',
                                        linewidth=1.2,
                                        linestyle='-.',
                                        zorder=2,
                                        alpha=0.8)
        if clip_patch:
            county_patches.set_clip_path(clip_patch)
    except Exception as e:
        logging.warning(f"Error loading counties with MetPy: {e}")

    try:
        roads_shpfilename = shpreader.natural_earth(resolution='50m', category='cultural', name='roads')
        roads_reader = shpreader.Reader(roads_shpfilename)
        
        relevant_roads = []
        map_bounds = MAP_EXTENT_NW
        
        for record in roads_reader.records():
            road_type = record.attributes.get('type', 'Unknown')
            if road_type in ['Major Highway', 'Secondary Highway']: # Added Secondary
                geom = record.geometry
                if geom.bounds[0] <= map_bounds[1] and geom.bounds[2] >= map_bounds[0] and \
                   geom.bounds[1] <= map_bounds[3] and geom.bounds[3] >= map_bounds[2]:
                    relevant_roads.append((geom, road_type))

        for geometry, road_type in relevant_roads:
            color = MAJOR_ROAD_COLOR if road_type == 'Major Highway' else SECONDARY_ROAD_COLOR
            linewidth = 1.0 if road_type == 'Major Highway' else 0.8
            geom_patch = ax.add_geometries([geometry], ccrs.PlateCarree(), facecolor='none',
                                           edgecolor=color, linestyle='-', zorder=3, alpha=0.7, linewidth=linewidth)
            if clip_patch:
                geom_patch.set_clip_path(clip_patch)
    except Exception as e:
        logging.warning(f"Error loading roads: {e}")
    
    gl = ax.gridlines(draw_labels=True, linewidth=0.5, color='gray', alpha=0.5, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = {'size': 9, 'path_effects': text_outline}
    gl.ylabel_style = {'size': 9, 'path_effects': text_outline}

    cmap = cm.get_cmap('jet')
    boundaries = np.arange(-30, 122, 2)
    norm = BoundaryNorm(boundaries=boundaries, ncolors=cmap.N, extend='both')
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    sm.set_array([])

    logging.info("Plotting station data...")
    for city, temp in all_temperatures.items():
        base_lat, base_lon, icao = ALL_STATIONS_NW[city]
        
        if city in CITIES_NW:
            lon_offset, lat_offset = CITY_OFFSETS_NW.get(city, (0, 0))
            plot_lon = base_lon + lon_offset
            plot_lat = base_lat + lat_offset

            if lon_offset != 0 or lat_offset != 0:
                line = ax.plot([base_lon, plot_lon], [base_lat, plot_lat],
                               color='black', linewidth=0.7, linestyle=':',
                               transform=ccrs.PlateCarree(), zorder=9)[0]
                if clip_patch: line.set_clip_path(clip_patch)
            
            city_text = ax.text(plot_lon, plot_lat + 0.08, city, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_CITY,
                                ha="center", va="bottom", color='black', fontweight='bold', zorder=16,
                                path_effects=text_outline)
            if clip_patch: city_text.set_clip_path(clip_patch)
            
            if temp is not None:
                color = cmap(norm(temp))
                scatter_point = ax.scatter(base_lon, base_lat, color=color, s=180, edgecolor='darkblue', linewidth=1,
                                           transform=ccrs.PlateCarree(), zorder=10, alpha=0.9)
                if clip_patch: scatter_point.set_clip_path(clip_patch)
                temp_text = ax.text(plot_lon, plot_lat - 0.04, f"{temp:.0f}°F", color='navy',
                                    bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                    fontweight='bold', ha="center", va="top", zorder=12,
                                    path_effects=text_outline)
                if clip_patch: temp_text.set_clip_path(clip_patch) 

            dew_point = all_dew_points.get(city)
            if dew_point is not None:
                dp_text = ax.text(plot_lon - 0.07, plot_lat - 0.16, f"DP: {dew_point:.0f}°F", color='#228b22',
                                  bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                  ha="right", va="top", zorder=12,
                                  path_effects=text_outline)
                if clip_patch: dp_text.set_clip_path(clip_patch)
                
            alt_inHg = all_altimeters.get(city)
            if alt_inHg is not None:
                alt_text = ax.text(plot_lon + 0.07, plot_lat - 0.16, f"{alt_inHg:.2f}\"Hg", color='#4169e1',
                                   bbox=BBOX_STYLE, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_DATA,
                                   ha="left", va="top", zorder=12,
                                   path_effects=text_outline)
                if clip_patch: alt_text.set_clip_path(clip_patch)

            condition = all_weather_conditions.get(city)
            if condition:
                cond_text = condition.split(' & ')[0] if ' & ' in condition else condition
                if condition in WEATHER_ICONS:
                    try:
                        img = WEATHER_ICONS[condition]
                        im = OffsetImage(img, zoom=0.2)
                        text_area = TextArea(
                            f" {cond_text}", 
                            textprops=dict(
                                color='darkred', fontsize=FONT_SIZE_WEATHER,
                                fontweight='bold', va='center'
                            )
                        )
                        packer = HPacker(
                            children=[im, text_area],
                            sep=2, align="center", pad=0 
                        )
                        ab = AnnotationBbox(
                            packer, (plot_lon, plot_lat - 0.28), 
                            xybox=(0, 0), xycoords='data',
                            boxcoords="offset points", frameon=True,
                            box_alignment=(0.5, 1.0), zorder=20,
                            bboxprops=dict(
                                boxstyle="round,pad=0.3", 
                                facecolor='lightyellow', alpha=0.8,
                                edgecolor='gray', linewidth=0.5
                            )
                        )
                        if clip_patch: ab.set_clip_path(clip_patch)
                        ax.add_artist(ab)
                    except Exception as e:
                        logging.warning(f"Couldn't draw the weather icon for {condition} "
                                       f"({e}); showing it as text instead.")
                        cond_text_obj = ax.text(plot_lon, plot_lat - 0.28, cond_text, color='darkred',
                                bbox=dict(boxstyle="round,pad=0.3", facecolor='lightyellow', alpha=0.8),
                                transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_WEATHER,
                                ha="center", va="top", zorder=12, fontweight='bold',
                                path_effects=text_outline)
                        if clip_patch: cond_text_obj.set_clip_path(clip_patch)
                else: 
                    cond_text_obj = ax.text(plot_lon, plot_lat - 0.28, cond_text, color='darkred',
                            bbox=dict(boxstyle="round,pad=0.3", facecolor='lightyellow', alpha=0.8),
                            transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_WEATHER,
                            ha="center", va="top", zorder=12, fontweight='bold',
                            path_effects=text_outline)
                    if clip_patch: cond_text_obj.set_clip_path(clip_patch)
        
        else:
            if temp is not None:
                color = cmap(norm(temp))
                scatter_point = ax.scatter(base_lon, base_lat, color=color, s=25, edgecolor='black', linewidth=0.5,
                                           transform=ccrs.PlateCarree(), zorder=7, alpha=0.8)
                if clip_patch:
                    scatter_point.set_clip_path(clip_patch)
                text_obj = ax.text(base_lon, base_lat + 0.05, icao, transform=ccrs.PlateCarree(), fontsize=FONT_SIZE_ICAO,
                                   ha="center", va="bottom", color='black', fontweight='normal', zorder=8,
                                   path_effects=[pe.withStroke(linewidth=1, foreground='white')])
                if clip_patch:
                    text_obj.set_clip_path(clip_patch)

    logging.info("Plotting NWS alerts...")
    alert_handles = {}
    for alert in alerts:
        for polygon_coords in alert['polygons']:
            lons, lats = zip(*polygon_coords)
            fill_poly = ax.fill(lons, lats, color=alert['color'], alpha=ALERT_ALPHA,
                                transform=ccrs.PlateCarree(), zorder=5, hatch='//')[0]
            line_poly = ax.plot(lons, lats, color=alert['color'], linewidth=1.5,
                                transform=ccrs.PlateCarree(), zorder=5)[0]
            if clip_patch:
                fill_poly.set_clip_path(clip_patch)
                line_poly.set_clip_path(clip_patch)
            
            if alert['event'] not in alert_handles:
                alert_handles[alert['event']] = mpatches.Patch(
                    color=alert['color'], alpha=0.4, label=alert['event'], hatch='//'
                )

    divider = make_axes_locatable(ax)
    cax = divider.append_axes("right", size="3%", pad=0.1, axes_class=plt.Axes)
    cbar = fig.colorbar(sm, cax=cax, orientation='vertical')
    
    cbar.set_label('Temperature (°F)', fontsize=FONT_SIZE_LEGEND, fontweight='bold', color='navy',
                   path_effects=text_outline)
    cbar.set_ticks(np.arange(-30, 121, 10))
    for label in cbar.ax.get_yticklabels():
        label.set_path_effects(text_outline)
        label.set_color('navy')

    legend_handles = [
        mlines.Line2D([], [], color='black', marker='o', linestyle='None', markersize=12,
                      markeredgecolor='darkblue', markeredgewidth=1, label='City/Temp'),
        mlines.Line2D([], [], color='#228b22', marker='_', linestyle='None', markersize=12,
                      mew=3, label='Dew Point (°F)'),
        mlines.Line2D([], [], color='#4169e1', marker='_', linestyle='None', markersize=12,
                      mew=3, label='Altimeter (inHg)'),
        mlines.Line2D([], [], color='#4b0082', marker='|', linestyle='None', markersize=12,
                      mew=3, label='Wind Barb (Grid)'),
        mpatches.Patch(color='lightyellow', alpha=0.8, label='Weather Condition'),
        mlines.Line2D([], [], color='black', linestyle=':', linewidth=0.7, label='Offset Leader'),
        mlines.Line2D([], [], color=COUNTY_BORDER_COLOR, linestyle='-.', linewidth=0.8, label='County Border'),
        mpatches.Patch(color=MAJOR_ROAD_COLOR, label='Major Highway', alpha=0.7),
        mpatches.Patch(color=SECONDARY_ROAD_COLOR, label='Secondary Highway', alpha=0.7), # Added Secondary
    ]
    legend_handles.extend(alert_handles.values())

    # --- NWWX Legend in bottom-left ---
    leg = ax.legend(handles=legend_handles, loc='lower left', fontsize=FONT_SIZE_LEGEND,
                    bbox_to_anchor=(0.0, 0.0), # (0% from left, 0% from bottom)
                    facecolor='white', framealpha=0.9,
                    edgecolor='lightgray', fancybox=True, ncol=2) # 2 columns
    leg.get_frame().set_linewidth(0.5)
    for text in leg.get_texts():
        text.set_path_effects(text_outline)

    # --- Console and File Output ---
    wwa_text = "### 🔔 Active Weather Alerts in the Northwest:\n"
    if alerts:
        event_groups = {}
        for alert in alerts:
            evt = alert['event']
            if evt not in event_groups:
                event_groups[evt] = {"severity": alert['severity'], "areas": set()}
            event_groups[evt]["areas"].update(
                [area.strip() for area in alert['affected_areas'].split(',')]
            )
        
        for event, data in event_groups.items():
            wwa_text += f"**{event}** ({data['severity']}):\n"
            wwa_text += f"> {', '.join(sorted(list(data['areas'])))}\n"
    else:
        wwa_text = "✅ No active weather alerts for the Northwest at this time."

    print("\n" + "="*30)
    print(wwa_text.replace("### 🔔 ", "").replace("**", "").replace("> ", "")) 
    print("="*30 + "\n")
    
# --- *** NEW DUAL-SAVE LOGIC *** ---

    # Get the project root (assuming this script is in a subfolder like 'state maps')
    PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    import sys as _sys
    if PROJECT_ROOT not in _sys.path: _sys.path.insert(0, PROJECT_ROOT)
    import fb_paths
    OUTPUT_DIR_ARCHIVE = fb_paths.output_dir()

    # --- Create filenames ---
    timestamp_str = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    # --- *** FIX: Corrected filenames for NW map *** ---
    dynamic_filename = f"nw_detailed_weather_{timestamp_str}.png"
    static_filename = "nw_detailed_weather.png" # For the GUI preview

    # --- Define file paths ---
    # Dynamic/archive file goes to the 'output' directory
    dynamic_filepath = os.path.join(OUTPUT_DIR_ARCHIVE, dynamic_filename)
    # Static "latest" copy sits at the top of the product folder
    static_filepath = os.path.join(os.path.dirname(OUTPUT_DIR_ARCHIVE), static_filename)

    # --- Ensure the archive directory exists ---
    try:
        if not os.path.exists(OUTPUT_DIR_ARCHIVE):
            os.makedirs(OUTPUT_DIR_ARCHIVE)
            logging.info(f"Created output directory: {OUTPUT_DIR_ARCHIVE}")
    except Exception as e:
        logging.error(f"Could not create output directory: {e}. Defaulting to project root.")
        # Fallback for dynamic path if 'output' dir fails
        dynamic_filepath = os.path.join(PROJECT_ROOT, dynamic_filename)

    # --- Save the plot to a memory buffer ---
    buf = io.BytesIO()
    plt.savefig(buf, format='png', facecolor=fig.get_facecolor(), dpi=200, bbox_inches='tight')
    buf.seek(0)
    
    # --- Write the buffer to BOTH files ---
    try:
        # 1. Save the dynamic/archive copy
        with open(dynamic_filepath, 'wb') as f:
            f.write(buf.getbuffer())
        logging.info(f"Archive map successfully saved to {dynamic_filepath}")
        
        # 2. Save the static/preview copy
        buf.seek(0) # Rewind buffer
        with open(static_filepath, 'wb') as f:
            f.write(buf.getbuffer())
        logging.info(f"Preview map successfully saved to {static_filepath}")

    except Exception as e:
        logging.error(f"Error saving map to file: {e}")
    finally:
        buf.close()
    
    # --- Manually set the bottom margin for plot window ---
    plt.subplots_adjust(bottom=0.1)
        
    plt.close(fig)

if __name__ == "__main__":
    """
    Main execution entry point for the script.
    """
    # --- NEW: Use argparse to handle commands ---
    parser = argparse.ArgumentParser(description="Standalone Montana & Northwest Weather Map Generator")
    subparsers = parser.add_subparsers(dest='command', required=True, help='The map to generate.')
    
    # Sub-parser for 'mtwx'
    mtwx_parser = subparsers.add_parser('mtwx', help='Generate the Montana (MT) weather map.')
    
    # Sub-parser for 'nwwx'
    nwwx_parser = subparsers.add_parser('nwwx', help='Generate the Northwest US (NW) weather map.')
    
    args = parser.parse_args()
    
    try:
        if args.command == 'mtwx':
            asyncio.run(generate_montana_map())
        elif args.command == 'nwwx':
            asyncio.run(generate_northwest_map())
    except KeyboardInterrupt:
        logging.info("Map generation canceled by user.")
    except Exception as e:
        logging.error(f"An unexpected error occurred: {e}", exc_info=True)