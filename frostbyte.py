#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone Command-Line Weather Tool.

This script provides various weather utilities, converted from a Discord bot.
It includes METAR/TAF/Alert fetchers, a meteogram generator, radar display,
NWS forecast retrieval, time conversion, and unit conversion.
"""

# Section 1: Imports
# Standard library
import argparse
import asyncio
import datetime as _dt
from datetime import datetime, timedelta, timezone
import gzip
import io
from io import BytesIO, StringIO
import json
import logging
import math
import re
import os
import random
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
import traceback
from uuid import uuid4
from zoneinfo import ZoneInfo

# Third-party libraries
import aiohttp
import airportsdata
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import cartopy.io.shapereader as shpreader
import cmocean
import erddapy
from erddapy import ERDDAP
from bs4 import BeautifulSoup
import certifi
import geopandas as gpd
import matplotlib as mpl
import matplotlib.cm as cm
import matplotlib.dates as mdates
import matplotlib.gridspec as gridspec
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
from matplotlib import cm as mpl_cm
from matplotlib.collections import LineCollection
from matplotlib.colors import (LinearSegmentedColormap, Normalize, BoundaryNorm)
from matplotlib.offsetbox import OffsetImage, AnnotationBbox
from matplotlib.patches import Patch, FancyBboxPatch
from matplotlib.ticker import MultipleLocator, FormatStrFormatter
import matplotlib.colors as mcolors
import colorsys
from mpl_toolkits.axes_grid1.inset_locator import inset_axes
import numpy as np
import fb_banner        # broadcast banner (shared house header)
import pandas as pd
from timezonefinder import TimezoneFinder
from geopy.geocoders import Nominatim
from PIL import Image
import requests
import urllib3
import xarray as xr

# Scientific / meteorology libraries
import astropy.coordinates as coord
from astropy.time import Time
import metpy
from metpy.units import units
import metpy.calc as mpcalc
from metpy.calc import parcel_profile, mixed_layer_cape_cin, dewpoint_from_relative_humidity
from metpy.plots import (
    add_metpy_logo, SkewT, Hodograph, add_timestamp,
    ColdFront, WarmFront, OccludedFront, StationaryFront, StationPlot
)
import metpy.interpolate as mpinterpolate

from siphon.simplewebservice.wyoming import WyomingUpperAir
from siphon.simplewebservice.iastate import IAStateUpperAir
from siphon.catalog import TDSCatalog
from siphon.ncss import NCSS

import scipy
from scipy.signal import find_peaks
from scipy.interpolate import interp1d
import scipy.spatial

from shapely.geometry import Point, LineString
from shapely.ops import unary_union

import ephem

import psutil
import fuzzywuzzy
from fuzzywuzzy import fuzz

# Optional visualization / utility libs
import cartopy
import matplotlib.patches as mpatches
import shapely

# Type hints
from typing import Optional


# Section 2: Logging Configuration
logging.getLogger().setLevel(logging.INFO)
logger = logging.getLogger('WeatherScript')
logger.setLevel(logging.DEBUG)
handler = logging.StreamHandler()
formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s')
handler.setFormatter(formatter)
logger.addHandler(handler)
logging.getLogger('matplotlib.font_manager').setLevel(logging.WARNING)
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s %(levelname)s %(name)s %(message)s')

# Section 3: Constants & Theming
EARTH_RADIUS = 6371000  # meters
INTERSTATES_SHP = './shapefiles/tl_2023_us_primaryroads.shp' 
LOGO_PATHS = ["./photo.jpg", "./boxlogo2.png"]
ICON_DIR = './icons'

METAR_STATIONS = [
    'KMIA', 'MUHA', 'TJSJ', 'TXKF', 'MYNN', 'MKJP', 'MTPP', 'KJFK', 'KBOS',
    'KDCA', 'KCHS', 'KJAX', 'KMSY', 'KBDA', 'MDSD', 'TNCF', 'TNCC'
]
SOUNDING_STATIONS = ['MFL', 'JAX', 'CHS', 'XMR', 'LIX']

OPENWEATHERMAP_API_KEY = 'efd4f5ec6d2b16958a946b2ceb0419a6'
WEATHERBIT_API_KEY = '4759188e762b4184828c575b5d8df034'

# --- APPLYING FROSTBYTE THEME GLOBALS ---
plt.rcParams['font.family'] = 'DejaVu Sans'

FIG_BG_COLOR = '#333333'
AXES_BG_COLOR = '#2B2B2B'
GRIDLINE_COLOR = '#3932A0'
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

plt.rcParams.update({
    'text.color': 'white',
    'axes.labelcolor': 'white',
    'xtick.color': 'white',
    'ytick.color': 'white',
    'axes.edgecolor': 'white',
    'figure.facecolor': FIG_BG_COLOR,
    'axes.facecolor': AXES_BG_COLOR,
    'legend.facecolor': AXES_BG_COLOR,
    'legend.edgecolor': 'white',
    'legend.fancybox': True
})
# --- END THEME SETTINGS ---

# ====================================================================
# FROSTBYTE GLASSY THEME EXTENSION
# Frosted-glass panels, glossy "gel" header bar and frosted legends,
# matching the FROSTBYTE Skew-T / weather-map look.
# ====================================================================
GLASS_ACCENT = '#00BFFF'   # Cyan rim / highlight
GLASS_FILL   = '#222A35'   # Cool dark slate for the frosted body
GLASS_ALPHA  = 0.62        # Frosted translucency
GLASS_SHINE  = 0.10        # Strength of the top sheen


def _glossy_gradient(base_color, n_points=256):
    """Vertical 'hard gel' gradient (bright top -> base -> dark horizon ->
    reflective bottom) as an (n,1,3) image array for imshow."""
    rgb = mcolors.to_rgb(base_color)
    h, s, v = colorsys.rgb_to_hsv(*rgb)
    c_top       = colorsys.hsv_to_rgb(h, max(0.0, s - 0.30), min(1.0, v * 1.6 + 0.12))
    c_mid_upper = rgb
    c_mid_lower = colorsys.hsv_to_rgb(h, min(1.0, s + 0.10), v * 0.55)
    c_bot       = colorsys.hsv_to_rgb(h, s, min(1.0, v * 0.95))
    half = n_points // 2
    R = np.concatenate([np.linspace(c_top[0], c_mid_upper[0], half), np.linspace(c_mid_lower[0], c_bot[0], half)])
    G = np.concatenate([np.linspace(c_top[1], c_mid_upper[1], half), np.linspace(c_mid_lower[1], c_bot[1], half)])
    B = np.concatenate([np.linspace(c_top[2], c_mid_upper[2], half), np.linspace(c_mid_lower[2], c_bot[2], half)])
    return np.stack([R, G, B], axis=-1).reshape(len(R), 1, 3)


def add_glass_panel(fig, x, y, w, h, accent=GLASS_ACCENT, fill=GLASS_FILL,
                    alpha=GLASS_ALPHA, radius=0.012, zorder=2, shine=False):
    """Frosted-glass rounded panel built from figure-level artists."""
    fig.add_artist(FancyBboxPatch(
        (x + 0.0015, y - 0.0020), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor='black', edgecolor='none', alpha=0.30,
        transform=fig.transFigure, zorder=zorder - 0.2, clip_on=False))
    fig.add_artist(FancyBboxPatch(
        (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor=fill, edgecolor='none', alpha=alpha,
        transform=fig.transFigure, zorder=zorder, clip_on=False))
    if shine:
        fig.add_artist(FancyBboxPatch(
            (x + radius * 0.4, y + h * 0.5), max(w - radius * 0.8, 0.001), h * 0.46,
            boxstyle=f"round,pad=0,rounding_size={radius * 0.7}",
            facecolor='white', edgecolor='none', alpha=GLASS_SHINE,
            transform=fig.transFigure, zorder=zorder + 0.1, clip_on=False))
    fig.add_artist(FancyBboxPatch(
        (x, y), w, h, boxstyle=f"round,pad=0,rounding_size={radius}",
        facecolor='none', edgecolor=accent, linewidth=1.6, alpha=0.9,
        transform=fig.transFigure, zorder=zorder + 0.2, clip_on=False))
    fig.add_artist(plt.Line2D(
        [x + radius, x + w - radius], [y + h - 0.0010, y + h - 0.0010],
        color='white', alpha=0.28, linewidth=1.0,
        transform=fig.transFigure, zorder=zorder + 0.25, clip_on=False))


def _gel_bar(fig, x, y, w, h, base_color, accent, rim_color):
    """Rounded glossy 'gel' bar (gradient + shine + rim) in its own axes."""
    axb = fig.add_axes([x, y, w, h], zorder=30)
    axb.set_axis_off(); axb.set_xlim(0, 1); axb.set_ylim(0, 1)
    im = axb.imshow(_glossy_gradient(base_color), aspect='auto', extent=[0, 1, 0, 1], zorder=1)
    clip = FancyBboxPatch((0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0,rounding_size=0.06",
                          transform=axb.transAxes, facecolor='none', edgecolor='none')
    axb.add_patch(clip); im.set_clip_path(clip)
    axb.plot([0.01, 0.99], [0.93, 0.93], color='white', alpha=0.45, lw=1.2, transform=axb.transAxes, zorder=3)
    axb.add_patch(FancyBboxPatch((0.003, 0.04), 0.994, 0.92, boxstyle="round,pad=0,rounding_size=0.06",
                                 transform=axb.transAxes, facecolor='none', edgecolor=rim_color, linewidth=2.0, zorder=4))
    return axb


def draw_glass_meteogram_header(fig, title, badge_text="FROSTBYTE", accent=GLASS_ACCENT,
                                x0=0.05, width=0.90, by=0.958, bh=0.030):
    """TV-style glossy header bar (title left, gel badge right) for the meteogram."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        fb_banner.draw_top_banner(fig, title)
        return

    badge_w = 0.10
    gap = 0.010
    bar_w = max(width - badge_w - gap, 0.2)
    _gel_bar(fig, x0, by, bar_w, bh, '#11314d', accent, accent)
    n = len(title)
    ts = 20 if n <= 45 else (18 if n <= 58 else (16 if n <= 72 else 14))
    fig.text(x0 + 0.008, by + bh / 2, title, color='white', fontsize=ts, fontweight='bold',
             ha='left', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=3, foreground='black')])
    cx = x0 + width - badge_w
    _gel_bar(fig, cx, by, badge_w, bh, accent, accent, 'white')
    fig.text(cx + badge_w / 2, by + bh / 2, badge_text, color='white', fontsize=17, fontweight='bold',
             ha='center', va='center', zorder=33, path_effects=[pe.withStroke(linewidth=2.5, foreground='black')])
# ====================================================================


def style_legend(legend):
    """Theme dynamic legends with the frosted-glass look (cyan rim, translucent
    slate body, rounded corners) plus outlined white text."""
    if not legend: return
    fr = legend.get_frame()
    fr.set_facecolor(GLASS_FILL)
    fr.set_edgecolor(GLASS_ACCENT)
    fr.set_alpha(0.72)
    fr.set_linewidth(1.6)
    try:
        fr.set_boxstyle("round,pad=0.4,rounding_size=0.04")
    except Exception:
        pass
    if legend.get_title():
        legend.get_title().set_color("white")
        legend.get_title().set_path_effects(TEXT_OUTLINE)
        legend.get_title().set_fontweight('bold')
    for text in legend.get_texts():
        text.set_color("white")
        text.set_path_effects(TEXT_OUTLINE)
        text.set_fontweight('bold')


# Section 4: Locally Defined Commands

# --- AWC fetch helper (shared by the METAR and TAF commands) ---
# AWC's gateway drops the occasional 502/503 that clears on the next request:
# a station with a perfectly good report on the ADDS page can fail one call and
# fetch fine a second later. Ride out those transients instead of handing the
# user a "no data" error for a station that has some.
_AWC_RETRY_STATUS = {500, 502, 503, 504}
_AWC_HEADERS = {'User-Agent': 'FrostbyteForecastTool/1.0'}

def _awc_get(url, tries=3, timeout=15, pause=1.5):
    """GET an AWC endpoint, retrying gateway errors and connection drops."""
    for attempt in range(1, tries + 1):
        last = attempt == tries
        try:
            response = requests.get(url, timeout=timeout, headers=_AWC_HEADERS)
            # On the last try hand back whatever came, 5xx included, so the
            # caller's raise_for_status still reports the real status.
            if last or response.status_code not in _AWC_RETRY_STATUS:
                return response
            reason = f"HTTP {response.status_code}"
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            if last:
                raise
            reason = e.__class__.__name__
        logging.debug(f"AWC request failed ({reason}); retrying "
                      f"({attempt}/{tries - 1}) in {pause:.1f}s: {url}")
        time.sleep(pause)

# --- METAR Command ---
def get_metar(icao, hoursback=0, format='json'):
    try:
        metar_url = f'https://aviationweather.gov/api/data/metar?ids={icao}&format={format}&hours={hoursback}'
        response = _awc_get(metar_url)
        response.raise_for_status()
        json_data = response.json()

        if not json_data:
            raise ValueError(f"No METAR data found for {icao}.")

        raw_metars = [entry['rawOb'] for entry in json_data]
        return raw_metars

    except requests.exceptions.RequestException as e:
        raise Exception(f"Network error fetching METAR data for {icao} (Server may be down): {e}")
    except (KeyError, ValueError) as e:
        raise Exception(f"Error parsing METAR data for {icao}: {e}")

def run_metar(args):
    """Fetches and prints METAR data."""
    airport_code = args.airport_code.upper()
    hoursback = args.hours if args.hours is not None else (args.hoursback or 0)
    try:
        raw_metars = get_metar(airport_code, hoursback)
        
        print(f"--- METAR for {airport_code} ---")
        if hoursback > 0:
            print(f"--- Last {hoursback} Hours ---")
            for i, raw_metar in enumerate(raw_metars):
                print(f"Observation {i+1}:\n{raw_metar}\n")
        else:
            print(f"{raw_metars[0]}\n")
        logging.info(f"METAR requested for {airport_code} (hoursback={hoursback})")
    except Exception as e:
        print(f"Error fetching METAR: {e}")

# --- Meteogram Command ---
# The observed-METAR meteogram now lives in its own standalone script,
# obs_meteogram.py (FrostByte tropical_wpac styling: title plate + emblem
# badge header, cyan GLASS_ACCENT panel outlines). This thin wrapper keeps
# the `frostbyte.py meteogram ICAO HOURS` command working.
def run_meteogram(args):
    """Delegates meteogram generation to the standalone obs_meteogram module."""
    try:
        from obs_meteogram import generate_meteogram
    except ImportError as e:
        print("Could not import obs_meteogram.py — make sure it sits next to "
              f"frostbyte.py. ({e})")
        return
    generate_meteogram(args.icao, args.hoursback)

# --- TAF Command ---
# Source: NWS Aviation Weather Center (ADDS/AWC) API — free, no key (same API
# the METAR fetch uses). Replaces the old CheckWX call, which needed a paid key.
def get_taf(icao):
    url = f"https://aviationweather.gov/api/data/taf?ids={icao}&format=json"
    try:
        response = _awc_get(url)
        response.raise_for_status()
        # A station with no current TAF returns 204/empty body, not JSON.
        if response.status_code == 204 or not response.text.strip():
            raise ValueError(f"No TAF data found for {icao}")
        data = response.json()
        if data and data[0].get("rawTAF"):
            return data[0]["rawTAF"]
        raise ValueError(f"No TAF data found for {icao}")
    except requests.exceptions.RequestException as e:
        raise Exception(f"Error fetching TAF data for {icao} from AWC: {e}")
    except (KeyError, IndexError, ValueError) as e:
        raise Exception(f"Error parsing TAF data for {icao} from AWC: {e}")

# Change groups that begin a new block: FM<DDHHMM>, BECMG, TEMPO, and
# PROB30/PROB40 -- the last of which can itself head a "PROB30 TEMPO" group.
_TAF_GROUP = r'PROB\d\d(?:\s+TEMPO)?|TEMPO|BECMG|FM\d{6}'
# The lookbehind sits ahead of the space so "PROB30 TEMPO" stays one group, and
# splitting on a space keeps station ids that merely contain "FM" (KFMY, KFMH)
# from being torn in half.
_TAF_SPLIT = re.compile(r'(?<!PROB\d\d) (?=' + _TAF_GROUP + r')')
_TAF_HEAD = re.compile(_TAF_GROUP)

def run_taf(args):
    airport_code = args.airport_code.upper()
    try:
        raw_taf = " ".join(get_taf(airport_code).split())

        print(f"--- TAF for {airport_code} ---")
        for group in _TAF_SPLIT.split(raw_taf):
            if not group.strip():
                continue
            head = _TAF_HEAD.match(group)
            print(f"\n--- {head.group(0) if head else 'Initial'} ---")
            body = group[head.end():].strip() if head else group.strip()
            if body:
                print(body)
    except Exception as e:
        print(f"Sorry, there was an error fetching the TAF for {airport_code}: {e}")

# --- SIGMETs & AIRMETs Command ---
# Source: NWS Aviation Weather Center (ADDS/AWC) API — free, no key. These are
# *area* products (polygons), so "alerts for an airport" means: fetch every
# active AIR/SIGMET and keep the ones whose polygon contains the station point
# (point-in-polygon). The companion map view is airsigmet_map.py. CheckWX (the
# old source) gated these behind a paid tier, so free keys 404'd.
AWC_DATA_BASE = "https://aviationweather.gov/api/data"


def _get_station_lonlat(icao):
    """Return (lon, lat) for an ICAO. Uses the AWC stationinfo endpoint (works
    even when the field has no current METAR), falling back to the METAR feed."""
    try:
        r = requests.get(f"{AWC_DATA_BASE}/stationinfo?ids={icao}&format=json", timeout=15)
        r.raise_for_status()
        data = r.json()
        if data:
            return float(data[0]["lon"]), float(data[0]["lat"])
    except Exception:
        pass
    try:
        r = requests.get(f"{AWC_DATA_BASE}/metar?ids={icao}&format=json", timeout=15)
        r.raise_for_status()
        data = r.json()
        if data:
            return float(data[0]["lon"]), float(data[0]["lat"])
    except Exception:
        pass
    return None


def _fmt_awc_epoch(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime('%d/%H%MZ')
    except Exception:
        return "N/A"


def get_aviation_weather_alerts(icao):
    """Fetch active AIRMETs/SIGMETs (domestic + international) from AWC and return
    the ones whose polygon contains the station point. Each entry also carries a
    centroid distance so callers can list the nearest features when none overlap."""
    from matplotlib.path import Path as MplPath

    loc = _get_station_lonlat(icao)
    if loc is None:
        raise Exception(f"Could not resolve coordinates for {icao} "
                        f"(unknown ICAO or AWC lookup failed).")
    lon0, lat0 = loc

    alerts, nearby = [], []
    for feed in ("airsigmet", "isigmet"):
        try:
            r = requests.get(f"{AWC_DATA_BASE}/{feed}?format=json", timeout=20)
            r.raise_for_status()
            data = r.json()
        except requests.exceptions.RequestException as e:
            raise Exception(f"Error fetching {feed} from AWC: {e}")
        for rec in data or []:
            coords = rec.get("coords") or []
            pts = []
            for p in coords:
                try:
                    pts.append((float(p["lon"]), float(p["lat"])))
                except (KeyError, TypeError, ValueError):
                    continue
            if len(pts) < 3:
                continue
            kind = rec.get("airSigmetType", "SIGMET") if feed == "airsigmet" else "SIGMET"
            entry = {
                "type": kind,
                "hazard": rec.get("hazard") or "N/A",
                "valid_from": _fmt_awc_epoch(rec.get("validTimeFrom")),
                "valid_to": _fmt_awc_epoch(rec.get("validTimeTo")),
                "raw_text": (rec.get("rawAirSigmet") if feed == "airsigmet"
                             else rec.get("rawSigmet")) or "N/A",
            }
            if MplPath(pts).contains_point((lon0, lat0)):
                alerts.append(entry)
            else:
                clon = sum(x for x, _ in pts) / len(pts)
                clat = sum(y for _, y in pts) / len(pts)
                # rough great-circle-ish distance in nm (equirectangular approx)
                dx = (clon - lon0) * math.cos(math.radians(lat0))
                dist_nm = math.hypot(dx, clat - lat0) * 60.0
                entry["dist_nm"] = dist_nm
                nearby.append(entry)
    nearby.sort(key=lambda e: e["dist_nm"])
    return alerts, nearby


def run_mets(args):
    airport_code = args.airport_code.upper()
    try:
        alerts, nearby = get_aviation_weather_alerts(airport_code)
        print(f"--- AIRMETs / SIGMETs affecting {airport_code} (source: NWS AWC) ---")
        if not alerts:
            print(f"\nNo active AIRMETs or SIGMETs over {airport_code}.")
            if nearby:
                print("\nNearest active features:")
                for e in nearby[:3]:
                    print(f"  • {e['type']} {e['hazard']} — ~{e['dist_nm']:.0f} nm "
                          f"(valid {e['valid_from']}–{e['valid_to']})")
            return
        for alert in alerts:
            header = f"{alert['type']} — {alert['hazard']}"
            print(f"\n--- {header} ---")
            print(f"Valid: {alert['valid_from']} – {alert['valid_to']}")
            print(f"{alert['raw_text']}")
            print("-" * (len(header) + 4))
    except Exception as e:
        print(f"Error fetching aviation weather alerts for {airport_code}: {e}")

# Radar moved to radar_mrms.py (self-rendered NOAA MRMS; replaced the old
# third-party tempest.aos.wisc.edu GIF fetch).

# --- Alerts Command ---
def run_alerts(args):
    state_abbr = args.state_abbr.upper()
    try:
        alerts_url = f"https://api.weather.gov/alerts/active?area={state_abbr}"
        response = requests.get(alerts_url, timeout=10)
        response.raise_for_status()
        alerts_data = response.json()
        
        filtered_alerts = [
            alert for alert in alerts_data.get('features', [])
            if alert.get('properties') and alert['properties'].get('event') and alert['properties'].get('severity')
        ]
        
        if filtered_alerts:
            print(f"--- Active Weather Alerts for {state_abbr} ---")
            for alert in filtered_alerts:
                properties = alert['properties']
                print(f"\n--- {properties['headline']} ---")
                
                cleaned_area_desc = "".join(properties['areaDesc']).split(";")
                cleaned_area_desc = [area.strip() for area in cleaned_area_desc if area.strip()]
                area_desc = ", ".join(cleaned_area_desc)
                
                print(f"Event: {properties.get('event', 'N/A')}")
                print(f"Severity: {properties.get('severity', 'N/A')}")
                print(f"Area: {area_desc}")
                print(f"Description: {properties.get('description', 'N/A')}")
                print("-" * (len(properties['headline']) + 8))
        else:
            print(f"No weather alerts found for {state_abbr}.")
    except Exception as e:
        print(f"Error fetching alerts: {e}")

# --- Forecast Command ---
async def run_forecast(args):
    location = args.location
    try:
        lat, lon = None, None
        location_data = {
            "KATL": (33.6367, -84.4281), "KJFK": (40.6398, -73.7789),
            "KBIX": (30.4103, -88.9261), "KVQQ": (30.2264, -81.8878),
            "KVPC": (34.1561, -84.7983), "KRMG": (34.4956, -85.2214),
            "KMGE": (33.9131, -84.5197), "KGPT": (30.4075, -89.0753),
            "KPIT": (40.4915, -80.2329), "KSGJ": (34.25, -84.95),
            "KPEZ": (40.3073, -75.6192), "KNSE": (30.72247, -87.02390),
            "KTPA": (27.9755, -82.5332), "30184": (34.1561, -84.7983),
            "30303": (33.7525, -84.3922),
        }

        if '/' in location:
            try:
                lat, lon = map(float, location.split('/'))
            except ValueError:
                print("Invalid lat/lon format. Use 'lat/lon' (e.g., '34.05/-118.25').")
                return
        elif location.upper() in location_data or location in location_data:
            lat, lon = location_data.get(location.upper(), location_data.get(location))
        elif location.isdigit() and len(location) == 5:
            geonames_url = f"http://api.geonames.org/postalCodeSearchJSON?postalcode={location}&country=US&username=freeuser&maxRows=1"
            async with aiohttp.ClientSession() as session:
                async with session.get(geonames_url, headers={'User-Agent': 'CLWeatherScript/2.1'}) as response:
                    if response.status == 200:
                        data = await response.json()
                        if data.get('postalCodes'):
                            lat = data['postalCodes'][0]['lat']
                            lon = data['postalCodes'][0]['lng']
                        else:
                            print(f"Could not find ZIP code: {location}.")
                            return
                    else:
                        print(f"Could not find ZIP code: {location}.")
                        return
        else:
            try:
                geolocator = Nominatim(user_agent="weather_script_user")
                loc = geolocator.geocode(location)
                if loc:
                    lat, lon = loc.latitude, loc.longitude
                else:
                    raise ValueError
            except Exception:
                print(f"Could not find location: {location}. Try a city name (e.g., 'Cartersville, GA'), ZIP code, ICAO code, or lat/lon.")
                return

        nws_zone_url = f"https://api.weather.gov/points/{lat},{lon}"
        async with aiohttp.ClientSession() as session:
            async with session.get(nws_zone_url, headers={'User-Agent': 'CLWeatherScript/2.1'}) as response:
                if response.status == 200:
                    nws_data = await response.json()
                    zone_id = nws_data['properties']['forecastZone'].split('/')[-1]
                    state_code = zone_id[:2].lower()
                    zone_code = zone_id.lower()
                else:
                    print("Could not retrieve weather zone for this location.")
                    return

        forecast_url = f"https://tgftp.nws.noaa.gov/data/forecasts/zone/{state_code}/{zone_code}.txt"
        response_forecast = requests.get(forecast_url, timeout=10)
        if response_forecast.status_code != 200:
            print(f"Could not retrieve forecast for zone {zone_id}.")
            return

        forecast_text = response_forecast.text
        
        print(f"--- Weather Forecast for {location.title()} (Zone: {zone_id}) ---")
        print(forecast_text)

    except Exception as e:
        print(f"An error occurred: {str(e)}")

# --- Time Command ---
US_TIMEZONES = {
    "Hawaii": "Pacific/Honolulu", "Alaska": "America/Anchorage",
    "Pacific": "America/Los_Angeles", "Mountain": "America/Denver",
    "Central": "America/Chicago", "Eastern": "America/New_York"
}
INTERNATIONAL_TIMEZONES = {
    "London": "Europe/London", "Berlin": "Europe/Berlin",
    "Tokyo": "Asia/Tokyo", "Sydney": "Australia/Sydney",
    "Tehran (Iran)": "Asia/Tehran", "Jerusalem (Israel)": "Asia/Jerusalem",
    "Moscow": "Europe/Moscow", "Beijing": "Asia/Shanghai"
}


def _utc_offset_str(dt):
    """'UTC', 'UTC-4', 'UTC+3:30' for a tz-aware datetime. Minutes only when
    non-zero, because several zones (Tehran, Kabul, Chatham) are not on the hour."""
    total = int((dt.utcoffset() or timedelta(0)).total_seconds())
    if total == 0:
        return "UTC"
    h, m = divmod(abs(total) // 60, 60)
    return f"UTC{'+' if total > 0 else '-'}{h}" + (f":{m:02d}" if m else "")


def run_worldtimes(args):
    print("--- World Times ---")
    utc_now = datetime.now(timezone.utc)

    # --- ZULU ---------------------------------------------------------------------
    # Zulu is UTC and has no seasonal shift, ever. That is worth stating on the face
    # of the tool rather than leaving implied, because the usual way to get it wrong
    # is to read a London clock as the reference: the UK is on GMT (= UTC) only from
    # late October to late March and on BST (UTC+1) the rest of the year. Every zone
    # below therefore carries its CURRENT offset, and any zone actually sitting on
    # 00:00 right now is marked -- so London earns the mark in winter and loses it in
    # summer, which is the whole point.
    cycle = utc_now.replace(minute=0, second=0, microsecond=0)
    cycle = cycle.replace(hour=(cycle.hour // 6) * 6)
    nxt = cycle + timedelta(hours=6)
    to_next = int((nxt - utc_now).total_seconds())

    # Derive the label column from the longest label actually present, so adding a
    # city to either dict above can't quietly break the alignment.
    w = max(len(n) for n in (*US_TIMEZONES, *INTERNATIONAL_TIMEZONES, "Synoptic cycle"))

    zulu_dtg = f"{utc_now:%d/%H%MZ}"
    cycle_txt = f"{cycle:%d/%H}Z"
    next_txt = (f"next {nxt:%d/%H}Z in "
                f"{to_next // 3600:02d}:{to_next % 3600 // 60:02d}")

    print()
    print("ZULU / UTC")
    print(f"  {'Zulu':<{w}} {zulu_dtg:<12}"
          f"({utc_now:%a %d %b %Y}, {utc_now:%H:%M:%S}Z)")
    print(f"  {'DTG':<{w}} {utc_now:%Y%m%d%H}")
    print(f"  {'Synoptic cycle':<{w}} {cycle_txt:<12}{next_txt}")

    for heading, zones in (("US", US_TIMEZONES),
                           ("INTERNATIONAL", INTERNATIONAL_TIMEZONES)):
        print()
        print(heading)
        for name, tz_name in zones.items():
            local = utc_now.astimezone(ZoneInfo(tz_name))
            off = _utc_offset_str(local)
            print(f"  {name:<{w}} {local:%H:%M:%S}  {local.tzname():<5} {off:<8}"
                  .rstrip() + ("  = Zulu" if off == "UTC" else ""))

# --- Convert Command ---
conversion_factors = {
    "C": {"F": lambda x: (9/5) * x + 32, "K": lambda x: x + 273.15},
    "F": {"C": lambda x: (5/9) * (x - 32), "K": lambda x: (5/9) * (x - 32) + 273.15},
    "K": {"C": lambda x: x - 273.15, "F": lambda x: (9/5) * (x - 273.15) + 32},
    "M": {"KM": lambda x: x * 0.001, "FT": lambda x: x * 3.28084, "MI": lambda x: x * 0.000621371, "NM": lambda x: x * 0.000539957,
          "CM": lambda x: x * 100, "MM": lambda x: x * 1000, "IN": lambda x: x * 39.3701},
    "KM": {"M": lambda x: x * 1000, "FT": lambda x: x * 3280.84, "MI": lambda x: x * 0.621371, "NM": lambda x: x * 0.539957},
    "FT": {"M": lambda x: x * 0.3048, "KM": lambda x: x * 0.0003048, "MI": lambda x: x * 0.000189394, "NM": lambda x: x * 0.000164579,
          "CM": lambda x: x * 30.48, "MM": lambda x: x * 304.8, "IN": lambda x: x * 12},
    "MI": {"M": lambda x: x * 1609.34, "KM": lambda x: x * 1.60934, "FT": lambda x: x * 5280, "NM": lambda x: x * 0.868976},
    "NM": {"M": lambda x: x * 1852, "KM": lambda x: x * 1.852, "FT": lambda x: x * 6076.12, "MI": lambda x: x * 1.15078},
    "AU": {"KM": lambda x: x * 149597870.7, "M": lambda x: x * 149597870700},
    "LY": {"KM": lambda x: x * 9.461e+12, "M": lambda x: x * 9.461e+15},
    "PC": {"LY": lambda x: x * 3.26156, "AU": lambda x: x * 206264.806},
    "CM": {"M": lambda x: x / 100, "IN": lambda x: x / 2.54, "MM": lambda x: x * 10},
    "MM": {"M": lambda x: x / 1000, "IN": lambda x: x / 25.4, "CM": lambda x: x / 10},
    "IN": {"M": lambda x: x / 39.3701, "CM": lambda x: x * 2.54, "MM": lambda x: x * 25.4},
    "ACRE": {"M^2": lambda x: x * 4046.86, "KM^2": lambda x: x * 0.00404686, "HA": lambda x: x * 0.404686},
    "MI^2": {"KM^2": lambda x: x * 2.58999},
    "GAL_US": {"L": lambda x: x * 3.78541}, "GAL_IMP": {"L": lambda x: x * 4.54609},
    "FT^3": {"M^3": lambda x: x * 0.0283168}, "BBL": {"L": lambda x: x * 158.987, "GAL_US": lambda x: x * 42},
    "LB": {"KG": lambda x: x * 0.453592}, "OZ": {"G": lambda x: x * 28.3495},
    "TON_US": {"KG": lambda x: x * 907.185}, "TONNE": {"KG": lambda x: x * 1000},
    "N": {"LBF": lambda x: x * 0.224809}, "W": {"HP": lambda x: x * 0.00134102}, "HP": {"W": lambda x: x / 0.00134102},
    "N_M": {"LB_FT": lambda x: x * 0.737562}, "LB_FT": {"N_M": lambda x: x / 0.737562},
    "HP_TO_TORQUE": lambda hp, rpm: (hp * 5252) / rpm,
    "TORQUE_TO_HP": lambda torque, rpm: (torque * rpm) / 5252,
    "KT": {"MPH": lambda x: x * 1.15078, "KPH": lambda x: x * 1.852, "M/S": lambda x: x * 0.514444},
    "MPH": {"KT": lambda x: x / 1.15078, "KPH": lambda x: x * 1.609344, "M/S": lambda x: x * 0.44704},
    "KPH": {"MPH": lambda x: x / 1.609344, "KT": lambda x: x / 1.852, "M/S": lambda x: x * 0.277778},
    "M/S": {"MPH": lambda x: x / 0.44704, "KPH": lambda x: x / 0.277778, "KT": lambda x: x / 0.514444},
    "ATM": {"PA": lambda x: x * 101325, "KPA": lambda x: x * 101.325, "BAR": lambda x: x * 1.01325, "MB": lambda x: x * 1013.25, "INHG": lambda x: x * 29.92126},
    "INHG": {"MMHG": lambda x: x * 25.4, "PA": lambda x: x * 3386.38816, "ATM": lambda x: x / 29.92126, "MB": lambda x: x * 33.863886666667},
    "PSI": {"PA": lambda x: x * 6894.76, "KPA": lambda x: x * 6.89476},
    "MB": {"INHG": lambda x: x / 33.863886666667},
    "J": {"CAL": lambda x: x * 0.239006, "KCAL": lambda x: x * 0.000239006, "BTU": lambda x: x * 0.000947817},
    "EV": {"J": lambda x: x * 1.60218e-19},
    "DEG": {"RAD": lambda x: math.radians(x)}, "RAD": {"DEG": lambda x: math.degrees(x)},
    "SIN_DEG": {"": lambda x: math.sin(math.radians(x))},
    "COS_DEG": {"": lambda x: math.cos(math.radians(x))},
    "TAN_DEG": {"": lambda x: math.tan(math.radians(x))},
    "DERIVATIVE_AT": {"": lambda coeffs, point: sum(c * i * point**(i-1) for i, c in enumerate(coeffs) if i > 0)}
}

def run_convert(args_list):
    try:
        if len(args_list) == 3 and args_list[0] == '1':
            hp, rpm = float(args_list[1]), float(args_list[2])
            torque = conversion_factors["HP_TO_TORQUE"](hp, rpm)
            print("--- Conversion Result ---")
            print(f"Horsepower: {hp} HP")
            print(f"RPM: {rpm} RPM")
            print(f"Torque: {torque:.4f} lb-ft")
        elif len(args_list) == 3 and args_list[0] == '2':
            torque, rpm = float(args_list[1]), float(args_list[2])
            hp = conversion_factors["TORQUE_TO_HP"](torque, rpm)
            print("--- Conversion Result ---")
            print(f"Torque: {torque} lb-ft")
            print(f"RPM: {rpm} RPM")
            print(f"Horsepower: {hp:.4f} HP")
        elif len(args_list) == 3:
            value, from_unit, to_unit = args_list
            value = float(value)
            from_unit = from_unit.upper()
            to_unit = to_unit.upper()
            if from_unit in conversion_factors and to_unit in conversion_factors[from_unit]:
                converted_value = conversion_factors[from_unit][to_unit](value)
                print("--- Conversion Result ---")
                print(f"Original Value: {value} {from_unit}")
                print(f"Converted Value: {converted_value:.4f} {to_unit}")
            else:
                print("Unsupported conversion or units. Please check your input.")
        else:
            print("Invalid conversion format. Use: <value> <from_unit> <to_unit> OR 1 <hp> <rpm> OR 2 <torque> <rpm>")
    except Exception as e:
        print(f"Error during conversion: {e}")


# Section 5: Main execution
def main():
    parser = argparse.ArgumentParser(
        description="Standalone Weather Bot Script",
        formatter_class=argparse.RawTextHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True, help="The command to run.")

    metar_parser = subparsers.add_parser('metar', help='Fetches METAR for an airport.')
    metar_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')
    # History reads either way: positionally, matching `meteogram ICAO HOURS`,
    # or as --hoursback, which the GUI and older scripts already pass. The
    # positional wins if somebody supplies both.
    metar_parser.add_argument('hours', type=int, nargs='?', default=None,
                              help='Hours of previous METARs (default: 0 for latest).')
    metar_parser.add_argument('--hoursback', type=int, default=None,
                              help='Same as HOURS; kept for existing scripts.')

    meteo_parser = subparsers.add_parser('meteogram', help='Generates a meteogram for an airport.')
    meteo_parser.add_argument('icao', type=str, help='ICAO airport code (e.g., KFFC).')
    meteo_parser.add_argument('hoursback', type=int, help='Number of hours of history to show (e.g., 72).')

    taf_parser = subparsers.add_parser('taf', help='Fetches TAF for an airport.')
    taf_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')

    mets_parser = subparsers.add_parser('mets', help='Fetches AIRMETs/SIGMETs for an airport.')
    mets_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')

    alerts_parser = subparsers.add_parser('alerts', help='Fetches NWS alerts for a state.')
    alerts_parser.add_argument('state_abbr', type=str, help='Two-letter state abbreviation (e.g., GA, FL, MT).')

    forecast_parser = subparsers.add_parser('forecast', help='Fetches NWS zone forecast.')
    forecast_parser.add_argument('location', type=str, help="Location query (ICAO, ZIP, 'City, ST', or 'lat/lon').")

    utc_parser = subparsers.add_parser('utc', help='Shows current times in various time zones.')

    convert_parser = subparsers.add_parser('convert', help='Converts units.')
    convert_parser.add_argument('args', nargs='+', help='Arguments for conversion.')

    args = parser.parse_args()

    try:
        if args.command == 'metar':
            run_metar(args)
        elif args.command == 'meteogram':
            run_meteogram(args)
        elif args.command == 'taf':
            run_taf(args)
        elif args.command == 'mets':
            run_mets(args)
        elif args.command == 'alerts':
            run_alerts(args)
        elif args.command == 'forecast':
            asyncio.run(run_forecast(args))
        elif args.command == 'utc':
            run_worldtimes(args)
        elif args.command == 'convert':
            run_convert(args.args)
    except Exception as e:
        logging.error(f"Failed to run command '{args.command}': {e}", exc_info=True)
        print(f"An error occurred: {e}")
        sys.exit(1)

if __name__ == "__main__":
    if not os.path.exists(INTERSTATES_SHP):
        logging.warning(f"Interstate shapefile not found at: {INTERSTATES_SHP}. Interstate overlays will be skipped.")
    if not os.path.exists(ICON_DIR):
        logging.warning(f"Icon directory not found at: {ICON_DIR}. Meteogram icons will be missing.")
    
    main()