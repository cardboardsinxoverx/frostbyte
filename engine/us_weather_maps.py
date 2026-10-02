#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — United States Analysis Maps  (the areas RAP cannot reach)
====================================================================
A *regional adapter* for the CONUS ``weather_maps.py``. It draws the same
upper-air (300/500/700/850 hPa), surface (MSLP / T / Td / wind), instability and
composite charts — identical FROSTBYTE glass theming — over the parts of the
United States the CONUS engine is structurally unable to analyze, driven by
global GFS data:

    hawaii   Hawaii                    [-163, -152,  16.5, 24.5]
    alaska   Alaska                    [-180, -129,  51,   72  ]
    prcarib  Puerto Rico & Caribbean   [ -85,  -58,   0,   27  ]
    us       United States Overview    [-170,  -52,   7,   75  ]

WHY AN ADAPTER (not a fork)
---------------------------
The CONUS charts are built on RAP / HRRR / RTMA. Those grids stop at the CONUS
coastlines, so Hawaii, Alaska and Puerto Rico have no analysis at all, and there
is no single frame that shows the whole country. Instead of duplicating 2,500
lines that would drift out of sync, this module imports ``weather_maps.py``
unchanged and swaps ONLY:

  * region      : EXTENT is mutated in place to the chosen sector's box.
  * upper air   : RAP  -> GFS 0.25 deg  (same THREDDS/siphon path; the GFS
                  isobaric variable names are identical to RAP's, so the entire
                  Delaunay blend + plotting core runs untouched). GFS 0-360
                  longitudes are folded to -180..180 (see _fold_lon), which is
                  what lets the Aleutians cross the dateline without tearing.
  * surface     : HRRR/RAP/RTMA -> GFS surface fields.
  * water vapor : per sector. Hawaii and Alaska sit under GOES-West (137°W),
                  Puerto Rico under GOES-East (75°W), and the overview keeps the
                  engine's East+West composite re-aimed at sat.py's
                  ``composite_na`` — the same GOES-18 + GOES-19 mosaic the
                  satellite tab draws, since no single bird sees Hawaii, Alaska
                  and Maine at once. See fetch_goes_wv.
  * overlays    : US city labels -> US_LOCATIONS, filtered to the live sector.

WHAT IS DELIBERATELY *NOT* HERE
-------------------------------
The CONUS interior. Those 11 SPC mesoscale sectors keep RAP — finer grid, plus
the RAP-only effective-shear, SPC-composite and 925-mb products — and still run
from ``weather_maps.py --sector``. This module is the offshore half of a split.
``fb_mapwin.US_SECTORS`` stitches the two halves into one sector list, routing
each pick to whichever engine can actually answer it.

USAGE
-----
    python us_weather_maps.py wind300 --sector hawaii
    python us_weather_maps.py vort500 --sector alaska
    python us_weather_maps.py mslp    --sector prcarib
    python us_weather_maps.py 500wv   --sector us      # the composite_na view
    python us_weather_maps.py all     --sector us      # every product above

Outputs land in the same ``output/`` tree the CONUS script uses, tagged
``us_<sector>_`` so no two sectors — and no CONUS PNG — ever collide.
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

import io
import os

import fb_products_extra
import re
import sys
import shutil
import subprocess
import time
import logging
import argparse
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.lines as mlines
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter
from siphon.catalog import TDSCatalog

# Import your CONUS engine untouched; we only override region + data sources.
import weather_maps as wm

# The engine's ORIGINALS, captured before any patch of ours lands on them.
#
# The single-basin adapters patch once per process and never look back. This one
# cannot: the map window re-points it every time you change sector, so
# _apply_region_patches runs repeatedly in one process. A patch written as
# "wrap whatever is there now" would then wrap its own previous wrapper -- a
# partial of a partial of a partial, each adding another min_seed_lat -- and the
# composite-WV disable would become permanent the first time a one-bird sector
# ran, silently blanking the overview's background for the rest of the session.
# Patching always from these captures makes every re-point idempotent.
_REAL_SHORTWAVE_AXES = wm.draw_shortwave_axes
_REAL_COMPOSITE_WV = wm.fetch_composite_wv
_REAL_INTERSTATES = wm.draw_interstates_from_shapefile

from fb_legend import attach_legend   # single-draw legend attach
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# ====================================================================
# 1. UNITED STATES REGION CONFIG  (the areas RAP cannot reach)
# ====================================================================
# This adapter exists for the parts of the United States the CONUS engine is
# structurally blind to. weather_maps.py analyses run off RAP, and the RAP grid
# stops at the CONUS coastlines -- so Hawaii, Alaska and Puerto Rico have no
# analysis at all, and there is no single frame that shows the whole country.
# GFS 0.25 deg is global, so it covers all four, and the CONUS engine's plotting
# core is already PlateCarree, so a GFS-cut box drops straight into it.
#
# The CONUS interior is NOT here. Those 11 SPC mesoscale sectors keep RAP (finer
# grid, plus the RAP-only effective-shear / SPC-composite / 925-mb products) and
# still run from weather_maps.py --sector. This module is the offshore half of a
# split, not a replacement -- see fb_mapwin.US_SECTORS, which stitches the two
# halves into one sector list.
#
# Box notes, since three of the four are judgment calls:
#   hawaii  -- the main chain plus a working margin of open water. Tighter than
#              radar_mrms' [-161,-154,18.4,22.6] radar box on purpose: at GFS
#              0.25 deg that box is 28x17 grid points, which is not a synoptic
#              chart. Widened to ~44x32 so the isobars have something to bend
#              around. Nothing finer than 0.25 deg covers Hawaii on THREDDS.
#   alaska  -- the state plus the Aleutian chain. Matches radar_mrms' 'alaska'
#              box except at the west edge, held at -180 rather than -172: the
#              far Aleutians cross the dateline and _fold_lon keeps the box
#              monotonic there, so there is no reason to clip them off.
#   prcarib -- PR alone is ~2x1 degrees, which is 8x4 GFS points. The useful
#              chart is the SJU county-warning area in its Caribbean context:
#              Hispaniola east through the Lesser Antilles, which is also the
#              box the tropical waves that matter to PR arrive through.
#   us      -- the "everything at once" overview, framed on sat.py's
#              composite_na (the GOES-18 + GOES-19 mosaic): Hawaii at the SW
#              corner, Alaska across the top, east to -52 (well past Maine).
#              Same framing, GFS fields instead of ABI brightness temperatures.
US_SECTORS = {
    'hawaii':  ('Hawaii',                    [-163.0, -152.0, 16.5,  24.5], 'west'),
    'alaska':  ('Alaska',                    [-180.0, -129.0, 51.0,  72.0], 'west'),
    # South edge ON the equator, like every tropical section in this suite —
    # the 9N start cut the far southern Caribbean and the ITCZ out of the one
    # box that exists to watch tropical weather come at Puerto Rico.
    'prcarib': ('Puerto Rico & Caribbean',   [ -85.0,  -58.0,  0.0,  27.0], 'east'),
    'us':      ('United States Overview',    [-170.0,  -52.0,  7.0,  75.0], 'both'),
    'global':  ('Global',                    [-180.0,  180.0, -85.0,  85.0], 'both'),
}
DEFAULT_SECTOR = 'us'

# 'global' is in this table rather than in an adapter of its own because this
# module IS the GFS adapter -- every run_* below already draws the whole
# parameter suite off GFS 0.25 deg, which is a GLOBAL feed that the other
# sectors merely subset. A separate world adapter would be this file with a
# wider box and a second copy of thirty products to drift out of step.
#
# What makes the world chart more than coarse GFS is the tier ladder, not this
# entry: weather_maps blends ICON global 13 km over the whole frame and the
# NAM 3 km nest over CONUS on top of the GFS base (see UA_EXTRA_TIERS and
# _apply_region_patches), so the local models still carry their own ground
# inside a global frame.
GLOBAL_SECTOR = 'global'

# Mutated in place by apply_sector(); every fetcher and plot below reads these
# at call time, the same contract weather_maps.apply_sector relies on.
SECTOR_KEY = DEFAULT_SECTOR
SECTOR_LABEL = US_SECTORS[DEFAULT_SECTOR][0]
GOES_SIDE = US_SECTORS[DEFAULT_SECTOR][2]
US_EXTENT = list(US_SECTORS[DEFAULT_SECTOR][1])   # [W, E, S, N] deg east / north

# GFS 0.25 deg global — the drop-in replacement for RAP/HRRR/RTMA over any basin.
GFS_CATALOG = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'


def apply_sector(key):
    """Re-target the whole adapter at one US sector.

    EXTENT is mutated IN PLACE, not reassigned, for the reason
    _apply_region_patches spells out: weather_maps.add_map_glass_tray captured
    the extent list object as a default argument at import time, so rebinding
    the name would leave the glass tray framed on the previous sector."""
    global SECTOR_KEY, SECTOR_LABEL, GOES_SIDE
    label, extent, side = US_SECTORS[key]
    US_EXTENT[:] = extent
    SECTOR_KEY, SECTOR_LABEL, GOES_SIDE = key, label, side


def _ft(base):
    """File tag for a product. Sector-qualified, so the Hawaii and Alaska
    copies of the same chart are two files rather than one overwritten twice."""
    return f"us_{SECTOR_KEY}_{base}"


def _rt(title):
    """Localize a product title to the current sector, the way
    weather_maps.sector_title does for the SPC sectors."""
    return title.replace('%SECTOR%', SECTOR_LABEL)


def _fold_lon(lon):
    """Fold longitudes to a monotonic -180..180 for this western-hemisphere box.

    GFS/NCSS serves this sector's longitudes as 0-360 (e.g. the Aleutians as
    180..231), which a -180..180 display mesh + griddata regrid would miss
    entirely — every field collapses to a purely zonal band (the west-hemisphere
    regrid bug). The modulo fold ``((lon+180)%360)-180`` maps 0-360 -> -180..180
    AND, unlike a bare ``where(lon>180, lon-360)``, sends the 180° meridian to
    -180 (not +180), so a box touching the dateline stays monotonic. It is
    idempotent, so it is a no-op if NCSS already returned -180..180."""
    return ((np.asarray(lon, dtype='float64') + 180.0) % 360.0) - 180.0


def _fetch_box(extent, buf=6.0):
    """Buffered NCSS fetch box for this sector.

    The north clamp is 85, not the 55 the tropical-basin adapters use: Alaska
    reaches 72N and the overview 75N, and a 55 clamp silently returns a box that
    stops at the Alaska Range — a chart that looks plausible and is missing the
    entire North Slope. South and east clamps stay generous for the same reason.
    NCSS on the GFS Global_0p25deg subset accepts negative (°W) longitudes
    directly; the western buffer is clamped to -180 at the dateline (the far
    Aleutians lose at most the ~6° edge pad there)."""
    if SECTOR_KEY == GLOBAL_SECTOR:
        # The world, unbuffered and unclamped -- every clamp below is a US
        # guard rail (east stops at -30 so an Atlantic pad cannot wrap into
        # Europe), and on a global frame each one would silently cut most of
        # the planet out of the fetch.
        return 90.0, -90.0, -180.0, 180.0
    north = min(85.0, extent[3] + buf)
    south = max(-20.0, extent[2] - buf)
    west = max(-180.0, extent[0] - buf)
    east = min(-30.0, extent[1] + buf)
    return north, south, west, east

# ====================================================================
# 1b. FORECAST-HOUR STATE  (set from --fhr in main)
# ====================================================================
# FHR == 0 keeps the original analysis behaviour byte-for-byte: the NCSS
# request carries no time selection, exactly as before. FHR > 0 asks the
# latest GFS run for run_time + FHR via NCSS time selection, so any product
# below can be generated at F000–F384 off the same latest.xml dataset.
FHR = 0          # current forecast hour being generated
RUN_DT = None    # latest GFS cycle time, parsed once from the catalog name
VALID_DT = None  # RUN_DT + FHR for the hour currently being generated
DRAW_ITCZ = False # opt-in via --itcz: monsoonal trough / ITCZ axis on mslp

_DSNAME_RE = re.compile(r'(\d{8})_(\d{4})')


def _parse_fhr_spec(spec, max_fhr=384):
    """Parse '--fhr' into a sorted hour list. Accepts a single hour ('24'),
    a comma list ('0,24,48'), and/or ranges with an optional step
    ('0-120/24'; step defaults to 6). Hours clamp to [0, max_fhr]."""
    hours = []
    for part in str(spec).split(','):
        part = part.strip()
        if not part:
            continue
        m = re.match(r'^(\d+)\s*-\s*(\d+)(?:\s*/\s*(\d+))?$', part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            step = int(m.group(3) or 6) or 6
            hours.extend(range(min(a, b), max(a, b) + 1, step))
        elif part.isdigit():
            hours.append(int(part))
        else:
            logging.warning(f"Ignoring unrecognized --fhr token '{part}'")
    out = sorted({min(max(h, 0), max_fhr) for h in hours}) or [0]
    off = [h for h in out if h % 3]
    if off:
        logging.warning(f"GFS pressure-level output is 3-hourly; {off} will "
                        f"snap to the nearest available valid time.")
    return out


def _resolve_run():
    """Parse the latest GFS cycle time from the THREDDS catalog dataset name
    (e.g. 'GFS_Global_0p25deg_20260707_0600.grib2'). Called once from main()
    before any forecast-hour loop so every product shares the same cycle."""
    global RUN_DT
    try:
        cat = TDSCatalog(GFS_CATALOG)
        m = _DSNAME_RE.search(getattr(cat.datasets[0], 'name', '') or '')
        if m:
            RUN_DT = datetime.strptime(m.group(1) + m.group(2),
                                       '%Y%m%d%H%M').replace(tzinfo=timezone.utc)
            logging.info(f"Latest GFS cycle: {RUN_DT:%Y-%m-%d %HZ}")
            return
    except Exception as e:
        logging.warning(f"Could not read GFS cycle from catalog: {e}")
    # Fallback: most recent synoptic cycle likely fully posted (~4 h latency).
    guess = datetime.now(timezone.utc) - timedelta(hours=4)
    RUN_DT = guess.replace(hour=(guess.hour // 6) * 6, minute=0,
                           second=0, microsecond=0)
    logging.warning(f"Assuming GFS cycle {RUN_DT:%Y-%m-%d %HZ} (catalog parse failed).")


def _apply_fhr(query):
    """Inject the frame's valid time into an NCSS query: every forecast hour,
    and hour 0 of a fan, which is the run's own F000 (see _set_hour). A still
    at hour 0 carries none, preserving the original analysis request."""
    if VALID_DT is not None:
        query.time(VALID_DT)
        logging.info(f"    -> F{FHR:03d}: requesting valid {VALID_DT:%Y-%m-%d %HZ}")


def _fhr_tag():
    """Filename suffix for forecast products ('' at analysis time)."""
    return f"_f{FHR:03d}" if FHR > 0 else ""


def _fx_title(title):
    """'GFS Analysis — ...' -> 'GFS F096 Forecast — ...' when FHR > 0, and
    '%SECTOR%' -> the live sector's label. Every product title routes through
    here (_pipe calls it for the isobaric charts, the composite runners call
    it directly), so localizing here covers them all in one place rather than
    threading SECTOR_LABEL through forty call sites."""
    title = _rt(title)
    if FHR <= 0:
        return title
    return (title.replace('GFS 500mb Analysis', f'GFS 500mb F{FHR:03d} Forecast')
                 .replace('GFS Analysis', f'GFS F{FHR:03d} Forecast'))


def _stamp_date():
    """Header/filename timestamp: the frame's VALID time (run + FHR, which is
    the cycle time itself at hour 0 of a fan), otherwise now (analysis,
    original behavior)."""
    if VALID_DT is not None:
        return VALID_DT
    return datetime.now(timezone.utc)


# ---- polite THREDDS client -----------------------------------------
# UCAR rate-limits bursty NCSS clients (connection/443 errors mid-animation
# are temporary auto-throttles, not bans). Space requests out and retry
# transient failures with backoff.
_LAST_HIT = 0.0
REQUEST_GAP_S = 1.2


def _polite_get_data(ds, query, what):
    global _LAST_HIT
    last = None
    for k in range(3):
        wait = _LAST_HIT + REQUEST_GAP_S - time.time()
        if wait > 0:
            time.sleep(wait)
        _LAST_HIT = time.time()
        try:
            return ds.get_data(query)
        except Exception as e:
            last = e
            msg = str(e)
            if ('does not intersect' in msg or 'is not contained' in msg
                    or 'different vertical levels' in msg):
                raise                     # structural 400s: retrying can't help
            if k < 2:
                back = 4 * (k + 1)
                logging.warning(f"{what} hiccup ({msg[:120]}); retrying in {back}s...")
                time.sleep(back)
    raise last


# City labels. One list for all four sectors -- draw_us_cities filters it to
# the live extent, so Anchorage simply never appears on the Hawaii chart.
#
# Extent is not enough on the overview, though. That box spans 118 degrees of
# longitude and 68 of latitude, and EVERY city below falls inside it: the four
# Hawaii towns land in one 8-degree cluster and the Caribbean ones in another,
# so the labels stack into an unreadable smear at exactly the scale where you
# least need town-level detail. `wide` marks the entries that still read at
# that scale; the per-area boxes carry the local detail and ignore the flag.
# World city labels for the `global` sector. Deliberately SPARSE and spread by
# geography rather than by population: at 360 degrees of longitude the map has
# room for roughly one label per 15-20 degrees before they collide, so this is
# a set chosen to say "where on Earth am I" across every basin and continent --
# not a top-N list, which would put six labels in Europe and none in the South
# Pacific. The US entries that survive at this scale are flagged "world" in
# US_LOCATIONS and appended by draw_us_cities.
WORLD_LOCATIONS = [
    # --- South & Central America ---
    {"name": "Mexico City",   "lat":  19.43, "lon":  -99.13},
    {"name": "Panama",        "lat":   8.98, "lon":  -79.52},
    {"name": "Bogota",        "lat":   4.71, "lon":  -74.07},
    {"name": "Lima",          "lat": -12.05, "lon":  -77.04},
    {"name": "Manaus",        "lat":  -3.12, "lon":  -60.02},
    {"name": "Sao Paulo",     "lat": -23.55, "lon":  -46.63},
    {"name": "Buenos Aires",  "lat": -34.60, "lon":  -58.38},
    {"name": "Santiago",      "lat": -33.45, "lon":  -70.67},
    # --- Europe ---
    {"name": "Reykjavik",     "lat":  64.15, "lon":  -21.94},
    {"name": "Dublin",        "lat":  53.35, "lon":   -6.26},
    {"name": "London",        "lat":  51.51, "lon":   -0.13},
    {"name": "Madrid",        "lat":  40.42, "lon":   -3.70},
    {"name": "Paris",         "lat":  48.86, "lon":    2.35},
    {"name": "Rome",          "lat":  41.90, "lon":   12.50},
    {"name": "Berlin",        "lat":  52.52, "lon":   13.40},
    {"name": "Oslo",          "lat":  59.91, "lon":   10.75},
    {"name": "Moscow",        "lat":  55.76, "lon":   37.62},
    # --- Africa & Middle East ---
    {"name": "Casablanca",    "lat":  33.57, "lon":   -7.59},
    {"name": "Lagos",         "lat":   6.52, "lon":    3.38},
    {"name": "Cairo",         "lat":  30.04, "lon":   31.24},
    {"name": "Nairobi",       "lat":  -1.29, "lon":   36.82},
    {"name": "Johannesburg",  "lat": -26.20, "lon":   28.05},
    {"name": "Cape Town",     "lat": -33.92, "lon":   18.42},
    {"name": "Dubai",         "lat":  25.20, "lon":   55.27},
    {"name": "Tehran",        "lat":  35.69, "lon":   51.39},
    # --- Asia ---
    {"name": "Karachi",       "lat":  24.86, "lon":   67.01},
    {"name": "New Delhi",     "lat":  28.61, "lon":   77.21},
    {"name": "Kolkata",       "lat":  22.57, "lon":   88.36},
    {"name": "Novosibirsk",   "lat":  55.01, "lon":   82.93},
    {"name": "Bangkok",       "lat":  13.76, "lon":  100.50},
    {"name": "Singapore",     "lat":   1.35, "lon":  103.82},
    {"name": "Jakarta",       "lat":  -6.21, "lon":  106.85},
    {"name": "Hong Kong",     "lat":  22.32, "lon":  114.17},
    {"name": "Beijing",       "lat":  39.90, "lon":  116.41},
    {"name": "Manila",        "lat":  14.60, "lon":  120.98},
    {"name": "Seoul",         "lat":  37.57, "lon":  126.98},
    {"name": "Tokyo",         "lat":  35.68, "lon":  139.65},
    {"name": "Yakutsk",       "lat":  62.03, "lon":  129.73},
    {"name": "Magadan",       "lat":  59.56, "lon":  150.80},
    # --- Australia, NZ & the Pacific ---
    {"name": "Perth",         "lat": -31.95, "lon":  115.86},
    {"name": "Darwin",        "lat": -12.46, "lon":  130.84},
    {"name": "Sydney",        "lat": -33.87, "lon":  151.21},
    {"name": "Auckland",      "lat": -36.85, "lon":  174.76},
    {"name": "Suva",          "lat": -18.14, "lon":  178.44},
    {"name": "Midway",        "lat":  28.21, "lon": -177.38},
    # --- High latitude anchors ---
    {"name": "Nuuk",          "lat":  64.18, "lon":  -51.72},
    {"name": "McMurdo",       "lat": -77.85, "lon":  166.67},
]

US_LOCATIONS = [
    # --- Hawaii ---
    {"name": "Lihue",         "lat": 21.98, "lon": -159.37},
    {"name": "Honolulu",      "lat": 21.31, "lon": -157.86, "wide": True, "world": True},
    {"name": "Kahului",       "lat": 20.89, "lon": -156.47},
    {"name": "Hilo",          "lat": 19.73, "lon": -155.09},
    # --- Alaska ---
    {"name": "Utqiagvik",     "lat": 71.29, "lon": -156.79, "wide": True},
    {"name": "Prudhoe Bay",   "lat": 70.25, "lon": -148.34},
    {"name": "Kotzebue",      "lat": 66.90, "lon": -162.60},
    {"name": "Fairbanks",     "lat": 64.84, "lon": -147.72, "wide": True},
    {"name": "Nome",          "lat": 64.50, "lon": -165.41},
    {"name": "Bethel",        "lat": 60.79, "lon": -161.76},
    {"name": "Anchorage",     "lat": 61.22, "lon": -149.90, "wide": True, "world": True},
    {"name": "Valdez",        "lat": 61.13, "lon": -146.35},
    {"name": "Juneau",        "lat": 58.30, "lon": -134.42},
    {"name": "Kodiak",        "lat": 57.79, "lon": -152.41},
    {"name": "Cold Bay",      "lat": 55.20, "lon": -162.72},
    {"name": "Adak",          "lat": 51.88, "lon": -176.66},
    # --- Puerto Rico & the Caribbean ---
    # PR carries San Juan and Ponce only. Mayaguez sits 0.6 deg west of San
    # Juan and Charlotte Amalie 1.2 deg east, and at this box's scale all four
    # labels land on top of each other -- the island is 2 deg wide.
    {"name": "San Juan",      "lat": 18.47, "lon":  -66.11, "wide": True},
    {"name": "Ponce",         "lat": 18.01, "lon":  -66.61},
    {"name": "Santo Domingo", "lat": 18.49, "lon":  -69.93},
    {"name": "Port-au-Prince","lat": 18.59, "lon":  -72.31},
    {"name": "Kingston",      "lat": 17.98, "lon":  -76.79},
    {"name": "Santiago de Cuba", "lat": 20.02, "lon": -75.83},
    {"name": "Basseterre",    "lat": 17.30, "lon":  -62.72},
    {"name": "Fort-de-France","lat": 14.61, "lon":  -61.07},
    # --- CONUS anchors, for the overview box only ---
    {"name": "Seattle",       "lat": 47.61, "lon": -122.33, "wide": True},
    {"name": "San Francisco", "lat": 37.77, "lon": -122.42, "wide": True},
    {"name": "Los Angeles",   "lat": 34.05, "lon": -118.24, "wide": True, "world": True},
    {"name": "Denver",        "lat": 39.74, "lon": -104.99, "wide": True},
    {"name": "Dallas",        "lat": 32.78, "lon":  -96.80, "wide": True},
    {"name": "Chicago",       "lat": 41.88, "lon":  -87.63, "wide": True, "world": True},
    {"name": "Atlanta",       "lat": 33.75, "lon":  -84.39, "wide": True},
    {"name": "Miami",         "lat": 25.77, "lon":  -80.19, "wide": True, "world": True},
    {"name": "New York",      "lat": 40.71, "lon":  -74.01, "wide": True, "world": True},
    {"name": "Boston",        "lat": 42.36, "lon":  -71.06, "wide": True},
]


# ====================================================================
# 2. GFS FETCHERS  (shape-compatible drop-ins for your RAP fetchers)
# ====================================================================
def _find_var(available, options):
    for opt in options:
        if opt in available:
            return opt
    return None


def _meshgrid_coords(lon, lat, field_shape):
    """RAP (Lambert) hands your blender 2-D auxiliary lon/lat; GFS (regular
    lat/lon) hands back 1-D axes. The blender flattens lon/lat and assumes they
    line up 1:1 with the flattened field, so a 1-D pair would blow up on the
    shape mismatch. This promotes 1-D axes to a 2-D (ny, nx) mesh that matches
    the field, leaving already-2-D coords alone."""
    lon = np.asarray(lon)
    lat = np.asarray(lat)
    if lon.ndim == 2 and lat.ndim == 2:
        return lon, lat
    ny, nx = field_shape
    # Orient the 1-D axes to the field's (lat, lon) layout, then mesh.
    lon1d = lon.ravel()
    lat1d = lat.ravel()
    if lon1d.size == nx and lat1d.size == ny:
        return np.meshgrid(lon1d, lat1d)          # -> both (ny, nx)
    if lon1d.size == ny and lat1d.size == nx:      # transposed field
        LON, LAT = np.meshgrid(lon1d, lat1d)
        return LON.T, LAT.T
    # Fallback: broadcast whatever we have to the field shape.
    return np.broadcast_to(lon1d[:nx], field_shape).copy(), \
           np.broadcast_to(lat1d[:ny][:, None], field_shape).copy()


def fetch_gfs_upper(level):
    """GFS 0.25 deg isobaric fetch, returning the SAME dict your
    ``blend_upper_air_models`` expects from ``fetch_upper_air_model``. GFS shares
    RAP's isobaric variable names, so the only real work is the sector's
    lon/lat box and promoting the 1-D GFS axes to a 2-D mesh."""
    logging.info(f"Fetching GFS 0.25deg isobaric data for {level} Pa ({SECTOR_LABEL}"
                 + (f", F{FHR:03d}" if FHR > 0 else "")
                 + (f", {wm.ANALYSIS_DT:%d %b %HZ} browse hour"
                    if wm.ANALYSIS_DT is not None else "") + ")...")
    try:
        north, south, west, east = _fetch_box(US_EXTENT)

        # The browse road: weather_maps' --past/time-scroll state
        # (ANALYSIS_DT) swaps the newest-run dataset for the collection's
        # Best time series and filters to the hour, exactly as every CONUS
        # fetcher does through wm._tds_subset. The globe's time rail lands
        # here, so the world's GFS base honors the asked-for hour instead of
        # quietly serving the newest analysis under an archived title. (The
        # Best axis runs on through the newest run's forecast hours, so the
        # same door serves both directions of the browse.)
        if wm.ANALYSIS_DT is not None:
            ds = wm._tds_subset(GFS_CATALOG)
        else:
            ds = wm.latest_dataset(GFS_CATALOG).subset()
        query = ds.query()
        query.lonlat_box(north=north, south=south, east=east, west=west)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables('Geopotential_height_isobaric', 'u-component_of_wind_isobaric',
                        'v-component_of_wind_isobaric', 'Temperature_isobaric',
                        'Relative_humidity_isobaric')
        # vertical velocity rides a side channel (see wm.UA_WANT_OMEGA)
        if wm.UA_WANT_OMEGA and wm.OMEGA_VAR in set(getattr(ds, 'variables', []) or []):
            query.variables(wm.OMEGA_VAR)
        query.vertical_level([level])
        _apply_fhr(query)
        if FHR <= 0:
            wm._apply_analysis_time(query)   # no-op when live
        data = _polite_get_data(ds, query, 'GFS NCSS')

        def get_var(name, fallbacks=None):
            for n in [name] + (fallbacks or []):
                try:
                    v = data.variables[n][:].squeeze()
                    if v.ndim == 3:
                        v = v[0]
                    return v
                except Exception:
                    continue
            return None

        hgt = get_var('Geopotential_height_isobaric')
        u = get_var('u-component_of_wind_isobaric')
        v = get_var('v-component_of_wind_isobaric')
        temp = get_var('Temperature_isobaric')
        rh = get_var('Relative_humidity_isobaric')
        lon = get_var('lon', ['longitude'])
        lat = get_var('lat', ['latitude'])

        if hgt is None or lon is None or lat is None:
            logging.error("GFS upper-air fetch returned no usable fields.")
            return None

        lon = _fold_lon(lon)   # 0-360 -> monotonic -180..180 (dateline-safe)
        lon2d, lat2d = _meshgrid_coords(lon, lat, np.asarray(hgt).shape)
        logging.info(f"GFS {int(level/100)} hPa fetched ({np.asarray(hgt).shape}).")
        return {'lat': lat2d, 'lon': lon2d, 'hgt': hgt,
                'u': u, 'v': v, 'temp': temp, 'rh': rh,
                'omega': get_var(wm.OMEGA_VAR) if wm.UA_WANT_OMEGA else None}
    except Exception as e:
        logging.error(f"GFS upper-air fetch failed at {level} Pa: {e}")
        return None


def fetch_gfs_surface(extent):
    """GFS 0.25 deg surface fetch (2 m T, 2 m RH -> Td, 10 m wind, MSLP),
    regridded onto the same 0.1 deg mesh your surface blender produces so the
    sector surface chart matches the upper-air charts for smoothing and barb
    density. Returns (grid_y, grid_x, temp_F, dewpoint_F, u_kt, v_kt, mslp_hPa),
    mirroring ``blend_surface_models``."""
    logging.info(f"Fetching GFS 0.25deg surface fields ({SECTOR_LABEL})...")
    try:
        north, south, west, east = _fetch_box(extent)

        ds = wm.latest_dataset(GFS_CATALOG).subset()
        avail = set(ds.variables)

        t_var = _find_var(avail, ['Temperature_height_above_ground'])
        dp_var = _find_var(avail, ['Dewpoint_temperature_height_above_ground'])
        rh_var = _find_var(avail, ['Relative_humidity_height_above_ground'])
        u_var = _find_var(avail, ['u-component_of_wind_height_above_ground'])
        v_var = _find_var(avail, ['v-component_of_wind_height_above_ground'])
        p_var = _find_var(avail, ['Pressure_reduced_to_MSL_msl',
                                  'MSLP_Eta_model_reduction_msl'])

        query = ds.query()
        query.lonlat_box(north=north, south=south, east=east, west=west)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*[x for x in (t_var, dp_var, rh_var, u_var, v_var, p_var) if x])
        _apply_fhr(query)
        data = _polite_get_data(ds, query, 'GFS NCSS')

        def get(name):
            if not name:
                return None
            v = data.variables[name][:].squeeze()
            if v.ndim == 3:
                v = v[0]     # take the lowest requested height level (2 m / 10 m)
            return np.asarray(v, dtype='float64')

        t_k = get(t_var)
        u_ms = get(u_var)
        v_ms = get(v_var)
        p_pa = get(p_var)
        lon = get('lon') if 'lon' in data.variables else get('longitude')
        lat = get('lat') if 'lat' in data.variables else get('latitude')
        # 0-360 -> monotonic -180..180 so the -180..180 display mesh + griddata
        # regrid below doesn't collapse every field to a purely zonal band (the
        # west-hemisphere regrid bug). Dateline-safe (see _fold_lon).
        lon = _fold_lon(lon)
        lon2d, lat2d = _meshgrid_coords(lon, lat, t_k.shape)

        # Dewpoint: prefer a direct GFS field; otherwise derive from 2 m RH.
        dp_k = get(dp_var)
        if dp_k is None:
            rh = get(rh_var)
            if rh is None:
                rh = np.full_like(t_k, 60.0)
            dp_c = wm.compute_dewpoint(t_k, rh)   # T in K, RH in %  -> deg C
            dp_f = dp_c * 9.0 / 5.0 + 32.0
        else:
            dp_f = (dp_k - 273.15) * 9.0 / 5.0 + 32.0

        temp_f = (t_k - 273.15) * 9.0 / 5.0 + 32.0
        u_kt = u_ms * 1.94384
        v_kt = v_ms * 1.94384
        mslp_hpa = p_pa / 100.0

        # --- Regrid the single GFS source onto the 0.1 deg display mesh ---
        grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, 0.1)
        grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, 0.1)
        grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
        pts = np.column_stack((lon2d.ravel(), lat2d.ravel()))

        def regrid(field, sigma=1.0):
            vals = field.ravel()
            good = np.isfinite(vals)
            res = griddata(pts[good], vals[good], (grid_x, grid_y), method='linear')
            nanmask = np.isnan(res)
            if nanmask.any():
                res[nanmask] = griddata(pts[good], vals[good],
                                        (grid_x[nanmask], grid_y[nanmask]), method='nearest')
            return gaussian_filter(res, sigma=sigma)

        g_temp = regrid(temp_f, 1.0)
        g_dp = regrid(dp_f, 1.0)
        g_u = regrid(u_kt, 1.0)
        g_v = regrid(v_kt, 1.0)
        g_p = regrid(mslp_hpa, 2.0)

        logging.info("GFS surface fields regridded to 0.1 deg.")
        grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = wm.blend_icon_surface(
            grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, extent)
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p
    except Exception as e:
        logging.error(f"GFS surface fetch failed: {e}")
        return None, None, None, None, None, None, None


# ====================================================================
# 3. REGIONAL OVERLAY OVERRIDES
# ====================================================================
def draw_us_cities(ax):
    """US city labels in FrostByte cyan with a black outline (dot + text),
    so they stay legible over the bright 300-mb wind fill."""
    # Dots register before any label so a label can't land on a
    # neighbouring city's dot (see wm.register_label_anchors).
    # On the overview, thin to the `wide` anchors BEFORE registering them --
    # register_label_anchors reserves space around every point it is given, so
    # registering the ones we then skip would push the surviving labels off
    # their own cities to dodge dots that are never drawn.
    # A global frame is not a bigger overview -- it is a different question.
    # Every US entry falls inside it and would stack into one unreadable
    # cluster over North America while the rest of the planet went unlabeled,
    # so the world chart takes the world list (see WORLD_LOCATIONS) and the
    # handful of US cities that still read at that scale.
    if SECTOR_KEY == GLOBAL_SECTOR:
        cities = WORLD_LOCATIONS + [c for c in US_LOCATIONS if c.get('world')]
    else:
        cities = [c for c in US_LOCATIONS
                  if SECTOR_KEY != 'us' or c.get('wide')]
    wm.register_label_anchors((c['lon'], c['lat']) for c in cities)
    for c in cities:
        lon, lat = c['lon'], c['lat']
        if not (US_EXTENT[0] <= lon <= US_EXTENT[1] and
                US_EXTENT[2] <= lat <= US_EXTENT[3]):
            continue
        ax.plot(lon, lat, marker='o', color=wm.GLASS_ACCENT, markeredgecolor='black',
                markersize=5, transform=ccrs.PlateCarree(), zorder=wm.Z_CITY_DOT)
        wm.place_city_label(ax, lon, lat, c['name'], US_EXTENT)


def _no_op(*args, **kwargs):
    """Silently skip a CONUS-only overlay (interstates, GOES-East, etc.)."""
    return None


def fetch_goes_wv():
    """Real GOES Ch 9 mid-level water vapor (6.9 µm), FULL DISK, for the 500wv
    background — from whichever bird actually sees the live sector.

    Drop-in replacement for the CONUS engine's ``fetch_goes_ch9`` — returns the
    same ``(sat_ds, sat_var)`` contract ``generate_upper_air_map`` consumes: a
    CF-tagged, metpy-parsed dataset whose CMI DataArray carries the geostationary
    CRS and brightness temperatures.

    Which bird is not a preference, it is geometry. GOES-West (GOES-18) is parked
    at 137°W and sees Hawaii and Alaska; GOES-East (GOES-19) at 75°W sees Puerto
    Rico and the Caribbean. Asking the wrong one gets a Full Disk that is all
    limb or all off-disk NaN over the box, which reads as a blank background
    rather than as an error. GOES_SIDE is set per sector in US_SECTORS.

    The 'both' side (the overview box) never reaches here: _apply_region_patches
    leaves the engine's East+West composite in place for that one, which is the
    whole point of framing it on sat.py's composite_na.

    Only fired at analysis time (FHR == 0): the imagery is *observed now*, so
    pairing it with a forecast-hour vorticity field would be misleading. At
    FHR > 0 we return ``(None, None)`` and the engine falls back to its
    RH-simulated WV, keeping forecast maps self-consistent. Any fetch failure
    (network, catalog, parse) also degrades to that fallback rather than
    aborting the map."""
    side = 'east' if GOES_SIDE == 'east' else 'west'
    name = 'GOES-East' if side == 'east' else 'GOES-West'
    if FHR > 0 or wm.FORECAST_F000:
        logging.info("500wv at F%03d: using RH-simulated WV (%s is "
                     "observed-only, not valid at forecast hours).", FHR, name)
        return None, None
    try:
        import metpy  # noqa: F401  (parse_cf accessor)
        import xarray as xr
        logging.info("Fetching real %s Ch %d Water Vapor (Full Disk) for the "
                     "%s background overlay...", name, wm.WV_BAND, SECTOR_LABEL)
        cat = TDSCatalog(f'https://thredds.ucar.edu/thredds/catalog/satellite/goes/'
                         f'{side}/products/CloudAndMoistureImagery/FullDisk/'
                         f'Channel{wm.wv_goes_channel()}/current/catalog.xml')
        datasets = sorted(list(cat.datasets.values()), key=lambda d: d.name)
        latest_url = datasets[-1].access_urls['OPeNDAP']
        ds = xr.open_dataset(latest_url).metpy.parse_cf()
        var = ds['Sectorized_CMI'] if 'Sectorized_CMI' in ds else ds['CMI']
        logging.info("✅ %s Full Disk WV fetched.", name)
        wm.fb_banner.note_source(f'{name.upper()} CH{wm.WV_BAND} WV')
        return ds, var
    except Exception as e:
        logging.warning("%s WV fetch failed (%s); falling back to "
                        "RH-simulated WV.", name, e)
        return None, None


def draw_shortwave_axes_us(ax, grid_x, grid_y, u, v, hgt, level, variable,
                             # --- Westerly wave belt / jet coupling ---
                             u_min_ms=0.0, min_jet_wind=25.0, jet_search_deg=6.0,
                             # --- Wave significance (meridional-wind flank amplitude) ---
                             v_amp_min_ms=5.0, amp_search_deg=6.0,
                             # --- Spatial guards ---
                             edge_margin_deg=2.5, subtropical_lat_floor_deg=18.0,
                             row_step_deg=0.5, link_lon_tol_deg=3.0, link_gap_deg=2.0,
                             min_axis_span_deg=4.0,
                             # --- Closed-low / TC exclusion ---
                             tc_scale_deg=5.0, tc_vort_core_deg=2.0, tc_vort_thresh=8.0,
                             tc_exclusion_radius_deg=8.0,
                             # --- Smoothing ---
                             v_smooth_sigma=2.5, hgt_smooth_sigma=2.0):
    """Shortwave Trough & Ridge axes via the v = 0 (zero meridional
    wind) method — the standard objective technique, and what this engine's
    header always intended ("Orthogonal Kinematics, v=0 method").

    A v = 0 line is a TROUGH where the meridional wind swings negative -> positive
    from west to east (dv/dx > 0) and a RIDGE where it swings positive -> negative
    (dv/dx < 0). Classifying by the sign of dv/dx structurally guarantees that
    troughs and ridges ALTERNATE, and that a ridge is never drawn inside a trough
    (or vice versa) — the exact failures the vorticity-extremum method produced.
    Because the axes come from EACH level's own wind field, the westward tilt with
    height is honoured automatically: 700-hPa axes fall downstream of the 500-hPa
    axes wherever GFS actually resolves baroclinic tilt, and both sit downstream
    of the 300-hPa jet streak. (No offset is hard-coded — the phasing is whatever
    the model's thermal structure supports.)

    Only v = 0 lines in the westerly jet belt (u > u_min, wind >= min_jet_wind
    nearby, poleward of subtropical_lat_floor_deg) that carry a real meridional
    swing (flank |v| >= v_amp_min_ms) are kept, so weak tropical wiggles are
    ignored. Closed lows / tropical cyclones — which have a v = 0 line straight
    through their centre — are masked to tc_exclusion_radius_deg. Tune
    v_amp_min_ms and min_jet_wind to admit more/fewer waves. Returns
    (trough_count, ridge_count).
    """
    from scipy.ndimage import maximum_filter, minimum_filter, distance_transform_edt
    import matplotlib.lines as mlines

    print("\n" + "=" * 50)
    print(" 🌀 CPAC SHORTWAVE AXES (v = 0 meridional-wind method)")
    print("=" * 50)

    # --- Fields ---
    u_s = gaussian_filter(u, sigma=v_smooth_sigma)
    v_s = gaussian_filter(v, sigma=v_smooth_sigma)
    hgt_s = gaussian_filter(hgt, sigma=hgt_smooth_sigma)
    wind_kts = wm.compute_wind_speed(u, v)
    vort = wm.compute_vorticity(u, v, grid_y, grid_x)
    vort_adv = wm.compute_advection(vort, u, v, grid_y, grid_x) * 1e4
    smooth_vort = gaussian_filter(vort, sigma=2.0)

    # --- PVA shading (vorticity maps only) — shortwave energy ---
    if variable == 'vorticity':
        pva = np.where((vort_adv > 2) & (vort > 0), vort_adv, np.nan)
        if np.nanmax(vort_adv) > 2.0:
            ax.contourf(grid_x, grid_y, pva, levels=[2, 5, 10, 20],
                        colors=['#FFFF00', '#FFA500', '#FF0000', '#8B0000'],
                        alpha=0.35, zorder=3.5)
            print("  ✅ Plotted PVA shading (Shortwave Energy).")

    # --- Grid geometry ---
    lat_1d = grid_y[:, 0]
    lon_1d = grid_x[0, :]
    dlat = abs(lat_1d[1] - lat_1d[0])
    dlon = abs(lon_1d[1] - lon_1d[0])
    d_deg = (dlat + dlon) / 2.0
    ny, nx = v_s.shape
    ext = wm.EXTENT

    # Interior mask first — it also gates TC detection, so grid-edge / buffer
    # minima (where finite-difference vorticity is NaN) can't masquerade as TCs.
    interior = ((grid_x > ext[0] + edge_margin_deg) & (grid_x < ext[1] - edge_margin_deg) &
                (grid_y > ext[2] + edge_margin_deg) & (grid_y < ext[3] - edge_margin_deg))

    jet_win = max(int(round(jet_search_deg / d_deg)), 3)
    wind_nearby = maximum_filter(wind_kts, size=jet_win)

    # --- Closed-low / TC exclusion (a v=0 line runs through every TC centre) ---
    # A TC/cutoff is a CLOSED height low (its own minimum over ~tc_scale_deg) whose
    # OWN core (within a small ~tc_vort_core_deg radius) is strongly CYCLONIC.
    # Using a SMALL vorticity window — not the wide closed-low window — stops a
    # distant positive-vorticity patch, a NaN grid edge, or a terrain-induced
    # anticyclonic 'low' from being mislabelled a cyclone (the +nan / -21 / -4
    # false positives seen on real data).
    closure_win = max(int(round(tc_scale_deg / d_deg)), 3)
    vort_win = max(int(round(tc_vort_core_deg / d_deg)), 3)
    finite_vort = np.where(np.isfinite(smooth_vort), smooth_vort, -1e9)
    hgt_closed_min = minimum_filter(hgt_s, size=closure_win)
    vort_core_max = maximum_filter(finite_vort, size=vort_win)
    tc_center = (hgt_s == hgt_closed_min) & (vort_core_max >= tc_vort_thresh) & interior
    if tc_center.any():
        tc_zone = (distance_transform_edt(~tc_center) * d_deg) <= tc_exclusion_radius_deg
        for cy, cx in zip(*np.where(tc_center)):
            print(f"  🌀 TC/closed low @ ({grid_y[cy, cx]:.1f}N, {grid_x[cy, cx]:.1f}E) "
                  f"core vort +{vort_core_max[cy, cx]:.0f} — axes suppressed within "
                  f"{tc_exclusion_radius_deg:.0f}°")
    else:
        tc_zone = np.zeros_like(v_s, dtype=bool)

    # --- Meridional-wind flank amplitude (peak |v| within +-amp_search_deg per row) ---
    amp_cells = max(int(round(amp_search_deg / dlon)), 1)
    v_flank = maximum_filter(np.abs(v_s), size=(1, 2 * amp_cells + 1))

    # --- Westerly wave belt. base_belt = jet / subtropical / interior / not-TC;
    #     the flank-amplitude gate is applied per crossing below so we can LOG how
    #     many waves it removes (the usual reason for 'no axes'). ---
    base_belt = ((u_s > u_min_ms) & (np.abs(grid_y) >= subtropical_lat_floor_deg) &
                 (wind_nearby >= min_jet_wind) & interior & (~tc_zone))

    # --- Row scan: locate v = 0 crossings, classify by sign of dv/dx ---
    row_step = max(int(round(row_step_deg / dlat)), 1)
    crossings = []       # amplitude-passing crossings, for linking
    n_belt_all = 0       # crossings in the jet belt BEFORE the amplitude gate
    for j in range(0, ny, row_step):
        row = v_s[j, :]
        bb = base_belt[j, :]
        vf = v_flank[j, :]
        for i in range(nx - 1):
            a, b = row[i], row[i + 1]
            if a == 0:
                a = 1e-12
            if (a < 0) != (b < 0):                       # sign change -> v = 0 here
                if not (bb[i] or bb[i + 1]):
                    continue
                n_belt_all += 1
                if max(vf[i], vf[i + 1]) < v_amp_min_ms:  # too weak a wave -> skip
                    continue
                frac = a / (a - b) if (a - b) != 0 else 0.5
                lon_c = lon_1d[i] + frac * (lon_1d[i + 1] - lon_1d[i])
                kind = 'TROUGH' if (b - a) > 0 else 'RIDGE'   # dv/dx > 0 -> trough
                crossings.append((lat_1d[j], lon_c, kind, j))
    print(f"  v=0 crossings in jet belt: {n_belt_all} total, "
          f"{len(crossings)} with flank |v| >= {v_amp_min_ms:.0f} m/s")

    # --- Zigzag generator for ridge axes ---
    def make_zigzag(lon_arr, lat_arr, amplitude=0.35, step=0.7):
        lon_arr = np.asarray(lon_arr, float); lat_arr = np.asarray(lat_arr, float)
        dx = np.diff(lon_arr); dy = np.diff(lat_arr)
        dist = np.sqrt(dx ** 2 + dy ** 2)
        cum = np.concatenate(([0], np.cumsum(dist)))
        if cum[-1] < step * 2:
            return lon_arr, lat_arr
        d = np.arange(0, cum[-1], step)
        ilon = np.interp(d, cum, lon_arr)
        ilat = np.interp(d, cum, lat_arr)
        zlon, zlat = [], []
        for k in range(len(ilon)):
            if k == 0:
                ddx, ddy = ilon[1] - ilon[0], ilat[1] - ilat[0]
            elif k == len(ilon) - 1:
                ddx, ddy = ilon[-1] - ilon[-2], ilat[-1] - ilat[-2]
            else:
                ddx, ddy = ilon[k + 1] - ilon[k - 1], ilat[k + 1] - ilat[k - 1]
            nrm = np.sqrt(ddx ** 2 + ddy ** 2) or 1
            nx_, ny_ = -ddy / nrm, ddx / nrm
            s = 1 if k % 2 == 0 else -1
            zlon.append(ilon[k] + nx_ * s * amplitude)
            zlat.append(ilat[k] + ny_ * s * amplitude)
        return np.array(zlon), np.array(zlat)

    # --- Link crossings north -> south into coherent axes ---
    rows = sorted(set(c[3] for c in crossings), reverse=True)   # north first
    by_row = {r: [] for r in rows}
    for idx, c in enumerate(crossings):
        by_row[c[3]].append(idx)

    # Largest latitude gap a chain may bridge before closing (merges same-axis
    # fragments split by a short dead spot in the v=0 line).
    max_gap_rows = max(int(round(link_gap_deg / dlat)), row_step)

    active, finished = [], []
    for r in rows:
        claimed = set()
        still = []
        for ch in active:
            if ch['last_row'] - r > max_gap_rows:            # gap too big -> close it
                finished.append(ch)
                continue
            best, best_d = None, link_lon_tol_deg + 1
            for k in by_row[r]:
                if k in claimed:
                    continue
                _, lonk, kindk, _ = crossings[k]
                if kindk != ch['kind']:
                    continue
                dd = abs(lonk - ch['last_lon'])
                if dd < best_d:
                    best_d, best = dd, k
            if best is not None:
                latk, lonk, _, _ = crossings[best]
                ch['pts'].append((lonk, latk))
                ch['last_lon'], ch['last_row'] = lonk, r
                claimed.add(best)
            still.append(ch)
        active = still
        for k in by_row[r]:
            if k in claimed:
                continue
            latk, lonk, kindk, _ = crossings[k]
            active.append({'kind': kindk, 'pts': [(lonk, latk)], 'last_lon': lonk, 'last_row': r})
    finished.extend(active)

    # --- Draw axes that span enough latitude to be a real wave ---
    trough_count = ridge_count = 0
    print(f"  chains linked: {len(finished)} (need span >= {min_axis_span_deg:.0f}° to draw)")
    try:
        for ch in finished:
            pts = np.array(ch['pts'], float)
            if len(pts) < 2:
                continue
            span = pts[:, 1].max() - pts[:, 1].min()
            if span < min_axis_span_deg:
                print(f"  ✂️  {ch['kind']:6s} lon~{pts[:, 0].mean():.1f}E span {span:.1f}° "
                      f"< {min_axis_span_deg:.0f}° — found but not drawn")
                continue
            order = np.argsort(pts[:, 1])            # sort south -> north for a clean line
            lon_ax, lat_ax = pts[order, 0], pts[order, 1]
            if ch['kind'] == 'TROUGH':
                ax.plot(lon_ax, lat_ax, color='black', linewidth=2.5, linestyle='-',
                        zorder=4.8, transform=ccrs.PlateCarree(),
                        path_effects=[pe.Stroke(linewidth=6.0, foreground='#4B0082'), pe.Normal()])
                trough_count += 1
            else:
                zz_lon, zz_lat = make_zigzag(lon_ax, lat_ax)
                ax.plot(zz_lon, zz_lat, color='black', linewidth=2.0, linestyle='-',
                        zorder=4.8, transform=ccrs.PlateCarree(),
                        path_effects=[pe.Stroke(linewidth=5.0, foreground='#00CED1'), pe.Normal()])
                ridge_count += 1
            print(f"  --> {ch['kind']:6s} lon~{lon_ax.mean():.1f}E  "
                  f"lat {lat_ax.min():.0f}-{lat_ax.max():.0f}N")
        print(f"\n  ✅ Summary: {trough_count} Trough Axes, {ridge_count} Ridge Axes.")
    except Exception as e:
        print(f"  ❌ Axis extraction failed: {e}")
    print("=" * 50 + "\n")

    # --- Legend (identical to the CONUS engine) ---
    trough_line = mlines.Line2D([], [], color='black', lw=2.5, linestyle='-', label='Trough Axis',
                                path_effects=[pe.Stroke(linewidth=6, foreground='#4B0082'), pe.Normal()])
    ridge_line = mlines.Line2D([], [], color='black', lw=2.0, linestyle='-', label='Ridge (Zigzag)',
                               path_effects=[pe.Stroke(linewidth=5, foreground='#00CED1'), pe.Normal()])
    leg_waves = ax.legend(handles=[trough_line, ridge_line], loc='lower right',
                          facecolor=wm.LAND_COLOR, edgecolor='black', labelcolor='white',
                          fontsize=10, title="Kinematic Axes", fancybox=True)
    leg_waves.get_title().set_color('white')
    leg_waves.get_title().set_fontweight('bold')
    wm.outline_legend(leg_waves)
    attach_legend(ax, leg_waves)

    return trough_count, ridge_count


def _apply_region_patches():
    """Point the CONUS engine at the live US sector and at global data sources.

    NOTE: EXTENT is *mutated in place* rather than reassigned. Several places in
    weather_maps.py read the module global EXTENT, but ``add_map_glass_tray``
    also captured the original list object as a default argument at import time.
    Mutating the same list updates both the global reads and that captured
    default, so the glass tray/header stay aligned to the sector's aspect."""
    # Start from the engine as it shipped, not from whatever region ran last
    # in this process. The map window renders every tab in-process, so a
    # session goes Atlantic -> CONUS -> Hawaii through this one weather_maps
    # module, and each adapter only ever set the hooks IT cares about -- so an
    # overlay or a color the previous region changed and this one does not
    # mention used to survive into this chart. See weather_maps.reset_engine.
    wm.reset_engine()

    wm.EXTENT[:] = US_EXTENT

    # US Interstates are a real overlay here, unlike on the ocean-basin
    # adapters -- but only where the shapefile has anything to draw. On the
    # overview box they are 118 degrees of longitude worth of hairline, which
    # is noise, and offshore they are simply absent. So: interstates on the
    # Puerto Rico box (the shapefile carries PR) and the international road
    # layer everywhere else, which is what Alaska and Hawaii actually have.
    # BOTH road layers off on the overview. 10,000 international road features
    # and the US Interstate net across 118 degrees of longitude is not a road
    # map, it is a bright mesh laid over the jet -- and the jet is the reason
    # anyone opens this frame. The per-area boxes keep their roads.
    _wide = SECTOR_KEY in ('us', GLOBAL_SECTOR)
    wm.DRAW_INTL_ROADS = not _wide
    wm.draw_interstates_from_shapefile = (
        _no_op if _wide else _REAL_INTERSTATES)

    # FrostByte cyan coastlines / country + island borders, with a black halo so
    # they read over the bright 300-mb wind fill. Defaults in weather_maps.py stay
    # black, so CONUS maps are unaffected.
    wm.COAST_COLOR = wm.GLASS_ACCENT
    wm.BORDER_COLOR = wm.GLASS_ACCENT
    wm.STATE_COLOR = wm.GLASS_ACCENT
    wm.GEO_HALO = 'black'

    # RAP -> GFS for every upper-air pipeline (blend_upper_air_models resolves
    # this name from wm's globals, so the patch is picked up automatically).
    # This is the whole reason the module exists: RAP has no grid over Hawaii,
    # Alaska or Puerto Rico, so the CONUS engine cannot analyze them at all.
    wm.fetch_upper_air_model = fetch_gfs_upper

    # The tier ladder over that GFS base. weather_maps already lays ICON down
    # across the whole frame (13 km global, since a world extent is nowhere
    # near 90% inside the ICON-EU box); this adds the NAM 3 km nest ON TOP of
    # it, so CONUS is still analyzed at 3 km inside a global chart instead of
    # dropping to the coarsest thing that covers everything.
    #
    # The blender applies these coarsest-first and mixes each one ONLY where
    # it truly has data, with the seam feathered -- so the nest simply stops
    # being consulted at its own edge rather than drawing a rectangle of
    # sharper contours in the middle of the Atlantic.
    #
    # Global only. Every other sector here is offshore US, where the CONUS
    # nest has nothing to say.
    # Coarsest first. ICON-EU is asked for ITS OWN box, not the frame: that
    # is what keeps it at 6.5 km instead of being thinned across the planet
    # (weather_maps.fetch_icon_upper declines a global ask outright, and says
    # why). The NAM nest clamps itself to the CONUS nest the same way.
    wm.UA_EXTRA_TIERS = ((
        (lambda lvl, _ext: wm.fetch_icon_upper(lvl, list(wm._ICON_EU_BOX)),
         'ICON-EU/GFS'),
        # THE CONUS RUNG IS THE RRFS (Evan, 2026-09-19: "the RRFS was
        # supposed to replace the HRRR and NAM since those are being phased
        # out soon"). Same 3 km grid the nest was, asked for BY NAME so a
        # world frame cannot land on the Alaska domain instead. If it has
        # nothing for the hour the chart is simply GFS over CONUS and says
        # so, which is what every tier in this engine does on a miss.
        (wm.fetch_rrfs_conus_upper, 'RRFS 3 km/GFS'),
    ) if SECTOR_KEY == GLOBAL_SECTOR else (
        # Alaska, Hawaii and Puerto Rico: the RRFS posts a 3 km / 2.5 km grid
        # over each, so these sectors are no longer "GFS and nothing finer".
        # It declines by itself where its grid does not reach (most of the
        # wide prcarib box is outside the Puerto Rico domain and stays GFS).
        (wm.fetch_rrfs_upper, 'RRFS/GFS'),
    ) if SECTOR_KEY in ('alaska', 'hawaii', 'prcarib') else ())
    # ...and at the SURFACE, where a 3 km model earns the most: sea breezes,
    # valley cold pools, the lee of the Koolau. Same three sectors.
    wm.SFC_EXTRA_TIERS = ((
        (wm.fetch_rrfs_surface, 'RRFS'),
    ) if SECTOR_KEY in ('alaska', 'hawaii', 'prcarib') else ())

    # Thickness-chart precip layer: same GFS feed, forecast-hour aware.
    wm.fetch_precip_rate = lambda extent: wm._fetch_precip_rate_ncss(
        GFS_CATALOG, extent, _apply_fhr)

    # Water vapor background for 500wv. Two different answers here:
    #
    #   'both' (the overview) KEEPS the engine's East+West composite, re-aimed
    #   at sat.py's composite_na framing. That mosaic is exactly what the user
    #   sees on the satellite tab -- GOES-18 west of the seam, GOES-19 east of
    #   it, feathered across ~100W -- and it is the only thing that covers
    #   Hawaii, Alaska and Maine in one image. Neither bird does alone.
    #
    #   Every other sector sits cleanly under ONE bird, so the composite is
    #   wasted work (two Full Disk fetches to use half of one). Disable it and
    #   let run_upper_air_pipeline fall through to fetch_goes_wv, which picks
    #   the bird from GOES_SIDE.
    wm.fetch_goes_ch9 = fetch_goes_wv
    if GOES_SIDE == 'both':
        wm.fetch_composite_wv = lambda *a, **k: _REAL_COMPOSITE_WV(
            extent=US_EXTENT, sector='composite_na')
    else:
        wm.fetch_composite_wv = lambda *a, **k: None

    # US city labels, filtered to the live sector by draw_us_cities.
    wm.draw_major_cities = draw_us_cities

    # Shortwave axes: the engine's plane height-curvature spine method
    # supersedes the v=0 port this module carried (draw_shortwave_axes_us
    # above is retained as reference only, mideast-style). The regional
    # contract survives as engine knobs -- but the seed floor is a SECTOR
    # question here, not a basin one. The tropical adapters floor seeds at 18N
    # to keep trough/ridge symbols out of the deep tropics; Alaska's entire
    # domain is north of 51N, and a 18N floor there is a no-op, while the
    # Caribbean box is ENTIRELY inside the tropics and wants the floor low
    # enough to leave anything at all. tc_suppress stays on everywhere: a
    # TC-strength closed low becomes a 900-km axis exclusion.
    import functools
    _seed_floor = 5.0 if SECTOR_KEY == 'prcarib' else 18.0
    wm.draw_shortwave_axes = functools.partial(_REAL_SHORTWAVE_AXES,
                                               min_seed_lat=_seed_floor,
                                               tc_suppress=True)


# ====================================================================
# 4. CENTRAL PACIFIC PIPELINE RUNNERS
# ====================================================================
def _pipe(level, variable, cmap, title, cb_label, levels=None,
          wv_background=False, plot_vort_max=False, file_tag=None):
    """Thin wrapper over wm.run_upper_air_pipeline with a sector-tagged filename.
    Forecast-aware: at FHR > 0 the title flips to 'F0xx Forecast', the file
    tag gains '_f0xx', and the header/filename stamp the forecast VALID time."""
    wm.run_upper_air_pipeline(level, variable, cmap, _fx_title(title), cb_label,
                              levels=levels,
                              wv_background=wv_background, plot_vort_max=plot_vort_max,
                              file_tag=(file_tag or _ft(variable)) + _fhr_tag(),
                              run_date=_stamp_date() if VALID_DT is not None else None)


def run_wind300():
    """300 hPa jet with the dual-level (500 hPa temp) jet-axis tracing, mirroring
    your CONUS run_wind300 but titled for GFS and the live sector. In the deep tropics the
    >=80 kt core seeding may find nothing (no subtropical jet); it degrades
    gracefully and simply omits the axes."""
    logging.info(f"{SECTOR_KEY} 300 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000, US_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, US_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 30000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — %SECTOR%: 300-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 200), temp_500=temp_500)
    if buf:
        fn = f"{_ft('wind_speed')}{_fhr_tag()}_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind200():
    """200 hPa jet — the level where the subtropical jet core peaks. Same
    dual-level (500 hPa temp) axis tracing as run_wind300, one level up. In the
    deep tropics the >=80 kt seeding may find nothing and omit the axes."""
    logging.info(f"{SECTOR_KEY} 200 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(20000, US_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, US_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 20000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — %SECTOR%: 200-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 230), temp_500=temp_500)
    if buf:
        fn = f"{_ft('wind_speed')}{_fhr_tag()}_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind500():
    _pipe(50000, 'wind_speed', 'YlOrBr',
          'GFS Analysis — %SECTOR%: 500-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 181, 10))


def run_temp500():
    _pipe(50000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — %SECTOR%: 500-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-54, 7, 3))


def run_temp700():
    _pipe(70000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — %SECTOR%: 700-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-33, 22, 3))


def run_temp850():
    _pipe(85000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — %SECTOR%: 850-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-27, 31, 3))


def run_vort500():
    _pipe(50000, 'vorticity', 'seismic',
          'GFS Analysis — %SECTOR%: 500-hPa Relative Vorticity and Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41), plot_vort_max=True)


def run_500wv():
    """500 hPa vorticity over a water-vapor background. At analysis time (FHR 0)
    the background is *real* GOES-West 6.9µm WV (Full Disk), via the patched
    wm.fetch_goes_ch9 (see fetch_goes_wv). At forecast hours — or if the
    GOES-West fetch fails — generate_upper_air_map degrades to its RH-simulated
    WV shading. The title follows suit so the source is honest."""
    wv_src = 'Simulated WV' if (FHR > 0 or wm.FORECAST_F000) else 'GOES-West WV (6.9µm)'
    _pipe(50000, 'vorticity', 'RdBu_r',
          f'GFS 500mb Analysis — %SECTOR%: {wv_src} / Heights / Vort Max',
          'Vorticity (10⁻⁵ s⁻¹)', np.linspace(-25, 25, 51),
          wv_background=True, plot_vort_max=True, file_tag=_ft('vorticity_wv'))


def run_rh925():
    _pipe(92500, 'relative_humidity', 'BuGn',
          'GFS Analysis — %SECTOR%: 925-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh850():
    _pipe(85000, 'relative_humidity', 'BuGn',
          'GFS Analysis — %SECTOR%: 850-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh700():
    _pipe(70000, 'relative_humidity', 'BuGn',
          'GFS Analysis — %SECTOR%: 700-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh500():
    _pipe(50000, 'relative_humidity', 'BuGn',
          'GFS Analysis — %SECTOR%: 500-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh300():
    _pipe(30000, 'relative_humidity', 'BuGn',
          'GFS Analysis — %SECTOR%: 300-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_fronto700():
    _pipe(70000, 'frontogenesis', 'RdBu_r',
          'GFS Analysis — %SECTOR%: 700-hPa Frontogenesis and Heights',
          'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))


def run_wind850():
    _pipe(85000, 'wind_speed', 'GnBu',
          'GFS Analysis — %SECTOR%: 850-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 141, 10))


def run_dew850():
    _pipe(85000, 'dewpoint', 'BuGn',
          'GFS Analysis — %SECTOR%: 850-hPa Dewpoint and Heights',
          'Dewpoint (°C)', np.arange(-40, 31, 2))


def run_mAdv850():
    _pipe(85000, 'moisture_advection', 'BrBG',
          'GFS Analysis — %SECTOR%: 850-hPa Moisture Advection and Heights',
          'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))


def run_tAdv850():
    _pipe(85000, 'temp_advection', 'RdBu_r',
          'GFS Analysis — %SECTOR%: 850-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_divcon300():
    _pipe(30000, 'divergence', 'RdBu_r',
          'GFS Analysis — %SECTOR%: 300-hPa Divergence and Heights',
          'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))


# ====================================================================
# 5. CENTRAL PACIFIC SURFACE ANALYSIS
# ====================================================================
def run_mslp():
    """Sector surface analysis: GFS-fed MSLP isobars, temperature fill, and
    10 m wind barbs, in the FROSTBYTE glass
    theme. The CONUS WPC fronts/pressure-center overlays are intentionally
    omitted (US-only ArcGIS service); everything else reuses your engine's
    helpers so the styling is identical."""
    logging.info(f"{SECTOR_KEY} surface analysis (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(US_EXTENT)
    if g_temp is None:
        logging.error("No GFS surface data; aborting surface map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        # Both lists come back QC'd; the temperature stamps read the
        # METARs from here rather than pulling the global cache again.
        _buoys, _metars = wm.ingest_surface_obs(
            grid_y, grid_x, g_temp, g_dp, g_p, extent=US_EXTENT)

    # Band under the map for the surface key (wm.key_plate) -- the strip the
    # CONUS plate reserves, so every basin reads the same way.
    _fig_size, _map_rect = wm.key_plate(US_EXTENT, rect=(0.085, 0.16, 0.855, 0.75),
                                        figsize=(18.0, 11.0))
    fig = plt.figure(figsize=_fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(US_EXTENT, crs=ccrs.PlateCarree())

    # Base geography: shared 10m dotted-boundary theme, forced black (reads best
    # over the temperature fill) though the region theme is otherwise cyan.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=US_EXTENT)

    cf_temp = None
    if g_temp is not None:
        temp_cmap = wm.get_ga_temp_cmap()
        temp_levels = np.arange(-40, 121, 2.0)
        cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=temp_levels, cmap=temp_cmap,
                              norm=mcolors.Normalize(vmin=-40.0, vmax=120.0),
                              transform=ccrs.PlateCarree(), extend='both', alpha=0.85, zorder=1.5)

    if g_p is not None:
        # Tropical MSLP is a tight band; 2 mb isobars from ~996-1016 read well.
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(980, 1040, 2), fmt='%d mb')
        # The WPC pressure-centre overlay is CONUS-only and this product
        # deliberately omits it, so the centres come out of the same field
        # the isobars were just drawn from.
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=US_EXTENT)

    if g_temp is not None:
        wm.draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap,
                                  mcolors.Normalize(vmin=-40.0, vmax=120.0), interval=5)

    if g_u is not None and g_v is not None and not wm.stations_carry('barbs'):
        skip = wm.surface_barb_skip(grid_x, US_EXTENT)   # twice the thickness chart's count
        wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                               g_u[::skip, ::skip], g_v[::skip, ::skip],
                               transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')

    draw_us_cities(ax)

    # --- ITCZ axis (opt-in; 850 hPa cyclonic-vorticity ridge). Only the
    #     Caribbean box reaches the ITCZ at all -- it sits near 8-12N, inside
    #     that box's southern third and nowhere near Hawaii or Alaska. The flag
    #     is honored wherever it is passed rather than gated by sector: asking
    #     for a vorticity ridge over a box that has none simply draws none. ---
    itcz_n = 0
    if DRAW_ITCZ:
        d850 = fetch_gfs_upper(85000)
        if d850 is not None:
            itcz_n = wm.overlay_itcz(ax, US_EXTENT, d850['lon'], d850['lat'],
                                     d850['u'], d850['v'])


    # Optional WMO station models (--metar-plots): the METARs are already
    # fetched and assimilated above; this only draws them.
    if wm._METAR_PLOTS:
        try:
            wm.draw_metar_obs(ax)
        except Exception as _me:
            logging.error(f"METAR station models skipped: {_me}")
    # --- Legend (isobars; no US fronts) ---
    # The house isobar swatch at this chart's interval, then every other
    # layer the map carries (wm.surface_layer_keys).
    isobar_line = wm.isobar_key(2)
    surf_handles = [isobar_line] + wm.surface_layer_keys(
        cf_temp, centers=g_p is not None, isotherms=g_temp is not None,
        barbs=g_u is not None and g_v is not None)
    if itcz_n:
        surf_handles.append(wm.itcz_legend_handle())

    # Gridded temperature values over the fill, opt-in (--temp-stamps / the
    # GUI's Temps switch). LAST of the in-map furniture, and that is the whole
    # contract: a stamp drops itself where a label, a dot or an H/L already is,
    # so everything it has to miss has to be on the axes before it runs.
    if wm.DRAW_TEMP_STAMPS and g_temp is not None and not wm.stations_carry('stamps'):
        # MEASURED first, model second. The METAR numbers claim their slots,
        # then the lattice fills whatever is left -- which over land is the
        # gaps between stations and over water is everything. Guarded to F000
        # for the same reason the assimilation is: an ob is valid NOW, and
        # stamping this hour's temperature on a chart valid in two days would
        # be a lie told in the most convincing possible place.
        # The ramp comes off the FILL ITSELF rather than being rebuilt here:
        # every number is coloured by its own value, and reading cf_temp's own
        # cmap/norm is the only way that cannot drift from what was drawn.
        _ink = dict(cmap=getattr(cf_temp, 'cmap', None),
                    norm=getattr(cf_temp, 'norm', None))
        if FHR <= 0:
            wm.stamp_metar_temperatures(ax, extent=US_EXTENT, obs=_metars,
                                        **_ink)
        wm.stamp_temperatures(ax, grid_x, grid_y, g_temp, extent=US_EXTENT, **_ink)

    wm.draw_glass_map_header(
        fig, _rt("%SECTOR% Surface Analysis — MSLP, Temperature & Winds (GFS)"
              if FHR <= 0 else
              f"%SECTOR% Surface F{FHR:03d} Forecast — MSLP, Temperature & Winds (GFS)"),
        run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
        width=_map_rect[2],
        tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # The key goes in the band under the map -- after the header, which is
    # the last thing that can move the map's bottom edge.
    wm.draw_key_band(fig, ax, surf_handles, "Surface Analysis", fontsize=10)

    wm.add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (°F)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR, f"{_ft('mslp_temp')}{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    # Trim the dark figure-background side-bands (near-square sub-domains centre
    # the map in the 18x11 figure) exactly as save_map_buf does for every other
    # product — run_mslp saves inline, so it invokes the shared post-save hook.
    if callable(wm.POST_SAVE_HOOK):
        try:
            wm.POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"Side-crop skipped for {os.path.basename(out_path)}: {_e}")
    logging.info(f"✅ {SECTOR_LABEL} surface analysis saved: {out_path}")




def _find_ffmpeg():
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _finish_animation(frames_dir, frames, fps):
    """Encode the MP4 (when ffmpeg is available) and print the same ANIM_*
    manifest sat.py / meso_wpac.py emit, so the GUI hands the frames to its
    in-window flip-player (Play/Pause, scrub, Loop, Speed, Open MP4)."""
    mp4_path = ""
    exe = _find_ffmpeg()
    if os.environ.get("FB_NO_MP4"):
        # The fan rota's lane browses the frames; nothing plays a per-piece
        # MP4 (see forecast_maps._finish_animation).
        print("ANIM_MP4_NOTE skipped (FB_NO_MP4)", flush=True)
    elif not exe:
        print("ANIM_MP4_NOTE ffmpeg not found. Install ffmpeg, or: "
              "pip install imageio-ffmpeg", flush=True)
    else:
        mp4_path = os.path.join(frames_dir, "anim.mp4")
        import fb_anim
        cmd = fb_anim.mp4_command(exe, frames_dir, frames, fps, mp4_path)
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except Exception as e:
            err = (getattr(e, 'stderr', '') or str(e)).strip()[-300:]
            print(f"ANIM_MP4_NOTE ffmpeg failed: {err}", flush=True)
            mp4_path = ""
    print(f"ANIM_FRAMES_DIR {os.path.abspath(frames_dir)}")
    print(f"ANIM_FRAME_COUNT {len(frames)}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {mp4_path or 'NONE'}", flush=True)


def run_thickness():
    """MSLP & 1000–500 hPa thickness (engine dual-level product: both heights
    ride the patched GFS fetch — no surface data or satellite imagery)."""
    wm.run_thickness_pipeline(
        title=_fx_title('GFS Analysis — %SECTOR%: MSLP & 1000–500 hPa Thickness'),
        file_tag=_ft('thickness') + _fhr_tag(),
        run_date=_stamp_date() if VALID_DT is not None else None)


def _run_cape(kind, prod_title):
    """Shared GFS CAPE runner: wm.generate_cape_map with the GFS catalog and
    this region's extent/valid time. SB/MU/ML ride GFS's own layer fields
    (ML = 90-0 mb); NCAPE/DCAPE are computed from the GFS profile stack."""
    logging.info(f"{SECTOR_KEY} " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_map(kind, catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 %SECTOR%: ' + prod_title),
                         file_tag=_ft(kind) + _fhr_tag(), model_label='GFS')


def run_sbcape(): _run_cape('sbcape', 'SB CAPE & CIN')
def run_mlcape(): _run_cape('mlcape', 'ML CAPE & CIN')
def run_mucape(): _run_cape('mucape', 'MU CAPE & CIN')
def run_ncape(): _run_cape('ncape', 'Normalized CAPE & MUCIN')
def run_dcape(): _run_cape('dcape', 'Downdraft CAPE')
def run_cape3(): _run_cape('cape3', '0-3 km ML CAPE & CIN')


def run_tropo():
    """Tropospheric ducting index off the GFS profile stack (same engine
    as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info(f"{SECTOR_KEY} tropo pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_tropo_map(catalog=wm.GFS_CATALOG,
                          valid_dt=(valid if VALID_DT is not None else None),
                          title=_fx_title('GFS Analysis — %SECTOR%: Tropospheric Ducting (VHF/UHF)'),
                          file_tag=_ft('tropo') + _fhr_tag(), model_label='GFS')


def run_muli():
    """MU Lifted Index + 850/500 mb winds off the GFS profile stack (same
    engine as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info(f"{SECTOR_KEY} muli pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_muli_map(catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 %SECTOR%: MU Lifted Index & 850/500 mb Winds'),
                         file_tag=_ft('muli') + _fhr_tag(), model_label='GFS')

def _run_comp(kind, prod_title):
    """Shared GFS composite runner (SCP / sig-tornado) via
    wm.generate_composite_map — hemisphere-aware, so SH domains read
    'RM' as the dynamically dominant (cyclonic) mover."""
    logging.info(f"{SECTOR_KEY} " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_composite_map(kind, catalog=wm.GFS_CATALOG,
                              valid_dt=(valid if VALID_DT is not None else None),
                              title=_fx_title('GFS Analysis \u2014 %SECTOR%: ' + prod_title),
                              file_tag=_ft(kind) + _fhr_tag(), model_label='GFS')


def run_scp(): _run_comp('scp', 'Supercell Composite (RM)')
def run_scplm(): _run_comp('scplm', 'Supercell Composite (LM)')
def run_sigtor(): _run_comp('sigtor', 'Significant Tornado (Eff. Layer)')
def run_sigtorf(): _run_comp('sigtorf', 'Significant Tornado (Fixed Layer)')


def _run_capeshear(kind, prod_title):
    """CAPE + effective-shear combo via wm.generate_cape_shear_map (same
    catalog/extent conventions as _run_comp)."""
    logging.info(f"{SECTOR_KEY} " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_shear_map(kind, catalog=wm.GFS_CATALOG,
                               valid_dt=(valid if VALID_DT is not None else None),
                               title=_fx_title('GFS Analysis \u2014 %SECTOR%: ' + prod_title),
                               file_tag=_ft(kind) + _fhr_tag(), model_label='GFS')


def run_mueshear(): _run_capeshear('mueshear', 'MUCAPE & Effective Bulk Shear')
def run_mleshear(): _run_capeshear('mleshear', 'ML CAPE & Effective Bulk Shear')
def run_sbshear(): _run_capeshear('sbshear', 'SBCAPE & Sfc-6 km Bulk Shear')


def run_surfrh():
    """Sector surface 2 m RH — RH fill (from GFS 2 m T + Td) with MSLP
    isobars and 10 m barbs, matching the sector's isobaric RH charts.
    Forecast-aware."""
    logging.info(f"{SECTOR_LABEL} surface RH (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(US_EXTENT)
    if g_temp is None:
        logging.error("No GFS surface data; aborting surface RH map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=US_EXTENT)

    title = _rt("%SECTOR% Surface Analysis — 2 m Relative Humidity (GFS)" if FHR <= 0
                else f"%SECTOR% Surface F{FHR:03d} Forecast — 2 m Relative Humidity (GFS)")
    buf = wm.render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                               run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"{_ft('surfrh')}{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_surfdew():
    """Sector surface 2 m dewpoint — Td fill (GFS 2 m dewpoint) with MSLP
    isobars and 10 m barbs, matching the sector surface RH chart.
    Forecast-aware."""
    logging.info(f"{SECTOR_LABEL} surface dewpoint (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(US_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting surface dewpoint map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=US_EXTENT)
    title = _rt("%SECTOR% Surface Analysis — 2 m Dewpoint (GFS)" if FHR <= 0
                else f"%SECTOR% Surface F{FHR:03d} Forecast — 2 m Dewpoint (GFS)")
    buf = wm.render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"{_ft('surfdew')}{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_apptemp():
    """Wind chill / heat index: this engine's own surface fields (2 m T, Td,
    10 m wind) through wm.apparent_temperature_f, on the surface dewpoint
    chart's scaffolding. Forecast-aware."""
    logging.info(f"{SECTOR_LABEL} wind chill / heat index (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(US_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting wind chill / heat index map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=US_EXTENT)
    title = _rt("%SECTOR% Surface Analysis — Wind Chill / Heat Index (GFS)" if FHR <= 0
                else f"%SECTOR% Surface F{FHR:03d} Forecast — Wind Chill / Heat Index (GFS)")
    buf = wm.render_apparent_temp(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"{_ft('apptemp')}{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_pwat():
    """GFS total precipitable water over the live sector (analysis at FHR 0,
    the forecast valid time otherwise), rendered with the CONUS PWAT styling
    via the shared wm.render_pwat_chart."""
    logging.info(f"{SECTOR_KEY} PWAT pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    data = wm.fetch_gfs_pwat(US_EXTENT, valid_dt=(valid if VALID_DT is not None else None),
                             buffer=1.0)
    if not data:
        return
    wm.render_pwat_chart(data['lon'], data['lat'], data['pwat'],
                         _fx_title('GFS Analysis — %SECTOR%: Precipitable Water'),
                         valid, f"{_ft('pwat')}{_fhr_tag()}",
                         src_line='GFS 0.25° column PWAT')


# ====================================================================
# 6. ENTRY POINT
# ====================================================================
COMMANDS = {
    'wind300': run_wind300,
    'wind200': run_wind200,
    'wind500': run_wind500,
    'temp500': run_temp500,
    'temp700': run_temp700,
    'temp850': run_temp850,
    'vort500': run_vort500,
    '500wv': run_500wv,
    'rh925': run_rh925,
    'rh850': run_rh850,
    'rh700': run_rh700,
    'rh500': run_rh500,
    'rh300': run_rh300,
    'fronto700': run_fronto700,
    'wind850': run_wind850,
    'dew850': run_dew850,
    'mAdv850': run_mAdv850,
    'tAdv850': run_tAdv850,
    'divcon300': run_divcon300,
    'mslp': run_mslp,
    'surfrh': run_surfrh,
    'surfdew': run_surfdew,
    'apptemp': run_apptemp,
    'sbcape': run_sbcape, 'mlcape': run_mlcape, 'mucape': run_mucape,
    'ncape': run_ncape, 'dcape': run_dcape, 'cape3': run_cape3,
    'tropo': run_tropo,
    'muli': run_muli,
    'scp': run_scp, 'scplm': run_scplm,
    'sigtor': run_sigtor, 'sigtorf': run_sigtorf,
    'mueshear': run_mueshear, 'mleshear': run_mleshear,
    'sbshear': run_sbshear,
    'pwat': run_pwat,
    'thickness': run_thickness,
}

# The COD-menu rows every regional engine shares (fb_products_extra): the
# 700 mb wind and temperature advection, 925 mb temperature, 700/850 mb
# vorticity, 850 mb frontogenesis. One table, so ten engines cannot drift.
fb_products_extra.register(COMMANDS, _pipe, 'GFS Analysis — %SECTOR%: ')


def main(argv=None):
    global FHR, VALID_DT, DRAW_ITCZ
    parser = argparse.ArgumentParser(description="FROSTBYTE United States (GFS offshore sectors) Map Generator")

    # --fhr must live on each SUBparser (the GUI passes it after the subcommand).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--roads', action='store_true',
                        help='draw the major-highway overlay (OFF by '
                             'default on every map and region)')
    common.add_argument('--no-roads', action='store_true',
                       help='skip the major-highway overlay')
    common.add_argument('--boxology', action='store_true',
                        help='thickness chart only: shade the boxes the '
                             'isobars and thickness lines cut the map into '
                             '-- red warm, blue cold, deeper as a box '
                             'tightens. The thickness chart shades them '
                             'anyway unless --no-origin; ignored elsewhere')
    common.add_argument('--no-origin', action='store_true',
                        help='thickness chart only: leave off the Air-Mass '
                             'Origin layers (12 h boxology back-trajectories '
                             'and Bergeron air-mass codes, with the boxes '
                             'they integrate), which it carries by default '
                             'at analysis and at every forecast hour; '
                             'ignored by every other product')
    common.add_argument('--temp-stamps', action='store_true',
                        help='temperature products only (surface analysis, '
                             '850/700/500 hPa temperature): print the value on '
                             'a lat/lon lattice over the fill (OFF by default; '
                             'ignored by every other product)')
    common.add_argument('--metar-plots', action='store_true',
                        help="surface analysis: also draw AWC-style station "
                             "plots (flight-category sky cover, T/Td, vis, "
                             "ceiling, altimeter, barb) from the global AWC METAR cache. Density "
                             "follows the zoom, like the city labels.")
    common.add_argument('--fhr', default='0', metavar='SPEC',
                        help="forecast hour(s) 0-384 off the latest GFS run: "
                             "'24', '0,24,48', or '0-120/24' (range step defaults "
                             "to 6). 0 = analysis (default, original behavior).")

    common.add_argument('--animate', action='store_true',
                        help="render the --fhr range as animation frames and "
                             "emit the ANIM_* manifest for the GUI flip-player "
                             "(also encodes an MP4 when ffmpeg is available)")
    common.add_argument('--blend', action=wm.BlendTierAction,
                        help=wm.BLEND_HELP)
    common.add_argument('--fps', default='8', metavar='N',
                        help="animation playback rate (with --animate)")
    common.add_argument('--sector', choices=sorted(US_SECTORS), default=DEFAULT_SECTOR,
                        metavar='KEY',
                        help="which US sector to draw: " +
                             ", ".join(f"{k} ({US_SECTORS[k][0]})"
                                       for k in sorted(US_SECTORS)) +
                             f". Default {DEFAULT_SECTOR}.")
    common.add_argument('--itcz', action='store_true',
                        help="overlay the monsoonal trough / ITCZ axis on the "
                             "surface (mslp) chart: an objective 850 hPa cyclonic-"
                             "vorticity ridge, drawn in the WMO double-dash symbol")

    sub = parser.add_subparsers(dest='command', required=True, help='Map type target')
    for name, help_text in [
        ('mslp', 'Surface MSLP / temperature / winds (GFS)'),
        ('surfrh', 'Surface 2 m relative humidity (GFS)'),
        ('surfdew', 'Surface 2 m dewpoint (GFS)'),
        ('apptemp', 'Wind chill / heat index (GFS)'),
        ('wind300', '300 hPa wind + jet axes'),
        ('wind200', '200 hPa wind + jet axes'),
        ('wind500', '500 hPa wind speed'),
        ('temp500', '500 hPa temperature'),
        ('temp700', '700 hPa temperature'),
        ('temp850', '850 hPa temperature'),
        ('500wv', '500mb vorticity over simulated WV'),
        ('thickness', 'MSLP & 1000-500 hPa thickness'),
        ('vort500', '500 hPa relative vorticity'),
        ('rh925', '925 hPa relative humidity'),
        ('rh850', '850 hPa relative humidity'),
        ('rh700', '700 hPa relative humidity'),
        ('rh500', '500 hPa relative humidity'),
        ('rh300', '300 hPa relative humidity'),
        ('fronto700', '700 hPa frontogenesis'),
        ('wind850', '850 hPa wind speed'),
        ('dew850', '850 hPa dewpoint'),
        ('mAdv850', '850 hPa moisture advection'),
        ('tAdv850', '850 hPa temperature advection'),
        ('divcon300', '300 hPa divergence/convergence'),
        ('sbcape', 'Surface-based CAPE & CIN (GFS)'),
        ('mlcape', 'Mixed-layer CAPE & CIN (GFS 90-0 mb)'),
        ('mucape', 'Most-unstable CAPE & CIN (GFS 255-0 mb)'),
        ('ncape', 'Normalized CAPE (computed)'),
        ('dcape', 'Downdraft CAPE (computed)'),
        ('cape3', '0-3 km ML CAPE / 3CAPE (computed)'),
        ('tropo', 'Tropospheric ducting — VHF/UHF radio propagation (computed)'),
        ('muli', 'MU Lifted Index + 850/500 mb winds (computed)'),
        ('scp', 'Supercell Composite, right-mover (computed)'),
        ('scplm', 'Supercell Composite, left-mover (computed)'),
        ('sigtor', 'Significant Tornado, effective layer (computed)'),
        ('sigtorf', 'Significant Tornado, fixed layer (computed)'),
        ('mueshear', 'MUCAPE + effective bulk shear barbs (computed)'),
        ('mleshear', 'ML CAPE + effective bulk shear barbs (computed)'),
        ('sbshear', 'SBCAPE + sfc-6 km bulk shear barbs (computed)'),
        ('pwat', 'Total precipitable water (GFS column)'),
        ('all', 'Generate every product above'),
    ] + fb_products_extra.parser_entries():
        sub.add_parser(name, help=help_text, parents=[common])

    # argv is None on the command line and a list from the GUI's
    # interactive hook, so both paths dispatch through this one parser.
    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw or ['mslp'])

    if getattr(args, 'metar_plots', False):
        wm._METAR_PLOTS = True

    DRAW_ITCZ = bool(getattr(args, 'itcz', False))

    # Sector first, THEN patches: _apply_region_patches copies US_EXTENT into
    # the engine and branches on GOES_SIDE / SECTOR_KEY, so patching before the
    # sector is applied would aim the engine at whatever ran last.
    apply_sector(getattr(args, 'sector', DEFAULT_SECTOR) or DEFAULT_SECTOR)
    _apply_region_patches()
    # AFTER the region patch, not before: its first act is
    # wm.reset_engine(), which restores SHOW_ROADS to the module
    # default and silently undid this when it was set above.
    wm.SHOW_ROADS = (bool(getattr(args, 'roads', False))
                     and not getattr(args, 'no_roads', False))
    wm.DRAW_BOXOLOGY = bool(getattr(args, 'boxology', False))
    # The thickness chart carries AIR-MASS ORIGIN's layers by default, here as
    # on the CONUS analysis (see weather_maps.DRAW_ORIGIN). After the region
    # patch for the roads' reason: reset_engine() puts it back to off.
    wm.DRAW_ORIGIN = not getattr(args, 'no_origin', False)
    wm.DRAW_TEMP_STAMPS = bool(getattr(args, 'temp_stamps', False))

    hours = _parse_fhr_spec(getattr(args, 'fhr', '0'))
    if any(h > 0 for h in hours):
        _resolve_run()   # one catalog read; every hour shares the same GFS cycle

    def _dispatch():
        if args.command == 'all':
            for name, fn in COMMANDS.items():
                try:
                    fn()
                except Exception as e:
                    logging.error(f"'{name}' failed: {e}")
        elif args.command in COMMANDS:
            COMMANDS[args.command]()
        else:
            logging.error(f"Command '{args.command}' is invalid.")

    animate = bool(getattr(args, 'animate', False))
    try:
        fps = max(1, int(getattr(args, 'fps', 8) or 8))
    except (TypeError, ValueError):
        fps = 8
    frames_dir, frames = None, []
    if animate:
        if args.command == 'all':
            logging.error("--animate needs a single product, not 'all'.")
            return
        if len(hours) < 2:
            logging.error("--animate needs a RANGE of hours, e.g. --fhr 0-72/6.")
            return
        frames_dir = wm.new_frames_dir(
            wm.OUTPUT_DIR, f"anim_{_ft(args.command)}")
        # Concurrent-loop guard: render every frame into a PRIVATE staging
        # dir. The old scheme diffed the SHARED output dir by name+mtime, so
        # two animations running at once stole each other's freshly written
        # PNGs -- whichever loop collected first swallowed the other's frame.
        real_out = wm.OUTPUT_DIR
        stage_dir = os.path.join(frames_dir, ".stage")
        os.makedirs(stage_dir, exist_ok=True)
        wm.OUTPUT_DIR = stage_dir

    def _set_hour(h):
        """Per-frame state, installed by the renderer in whichever process
        draws the frame (this one, or a forked worker)."""
        global FHR, VALID_DT
        FHR = h
        # The ICON high-res tier is an ANALYSIS blend; a forecast frame
        # stays single-model, or a chart titled 'GFS Fxxx Forecast'
        # would be showing someone else's forecast.
        wm.FORECAST_HOUR = h
        # IN A FAN, HOUR 0 IS THE RUN'S OWN F000: the model by itself at its
        # cycle time, like every frame beside it. A THREDDS query with no
        # time in it answers with the step nearest NOW, so at 18Z a 12Z
        # fan's "F000" was its F006, pixel for pixel (2026-09-21), with the
        # obs and imagery of the hour laid in. A still at hour 0 is still
        # the analysis (VALID_DT None); wm.observed_now() reads the flag.
        wm.FORECAST_F000 = bool(animate)
        VALID_DT = ((RUN_DT + timedelta(hours=h))
                    if (RUN_DT and (h > 0 or animate)) else None)
        wm._ICON_VALID_DT = VALID_DT   # ICON tier matches the chart valid time

    def _out_for(i):
        # Frames render CONCURRENTLY, so each needs its own staging dir --
        # one shared dir and the collector cannot tell whose PNG is whose.
        return os.path.join(frames_dir, f".stage-{i:03d}") if animate \
            else wm.OUTPUT_DIR

    def _valid_label(h):
        v = (RUN_DT + timedelta(hours=h)) if (h > 0 and RUN_DT) else None
        return f"valid {v:%a %d %b %HZ}" if v else None

    # THE CYCLE, said before the first frame. The GUI's fan rota builds a
    # long fan a piece at a time and files every hour under the run it came
    # out of, so a piece off a newer cycle is never shown beside an older one.
    if animate and RUN_DT is not None:
        print(f"ANIM_RUN {RUN_DT:%Y%m%d%H}", flush=True)

    # LIVE FRAMES for the fan rota (FB_FRAMES_LIVE): each hour goes into the
    # animation folder and is announced the moment it lands, not after the
    # last one, so the model page lights its square then (wm.place_fan_frame).
    # F000's still carries no _fNNN tag and a frame that failed shifts every
    # later one, so the GUI cannot pair frames with hours by counting; this
    # line is how it knows which hour each frame IS.
    live = animate and bool(os.environ.get("FB_FRAMES_LIVE"))
    placed = {}
    run_tag = f"{RUN_DT:%Y%m%d%H}" if (live and RUN_DT is not None) else None

    def _live_frame(i, h, names):
        dst = wm.place_fan_frame(frames_dir, i, h, _out_for(i), names,
                                 real_out, run=run_tag)
        if dst:
            placed[i] = dst

    made = wm.render_hours(hours, _set_hour, _dispatch, _out_for, _valid_label,
                           on_frame=_live_frame if live else None)

    if animate:
        # Assemble in HOUR order, never completion order. Frame it, then park
        # the still in the real output dir (same keep-the-stills behavior as
        # before the staging guard). A live hour is both already.
        for i, h in enumerate(hours):
            sdir = _out_for(i)
            if i in placed:
                frames.append(placed[i])
            for k, fn in enumerate([] if i in placed else made.get(i, [])):
                # by hour INDEX on the live road, the way place_fan_frame
                # numbers, so the two can never hand one number to two hours
                name = ((f"frame_{i:03d}.png" if k == 0
                         else f"frame_{i:03d}_{k}.png") if live
                        else f"frame_{len(frames):03d}.png")
                dst = os.path.join(frames_dir, name)
                shutil.copy2(os.path.join(sdir, fn), dst)
                os.replace(os.path.join(sdir, fn), os.path.join(real_out, fn))
                frames.append(dst)
            # Sidecars (e.g. .geo.json click-inspect georefs) follow their
            # parked stills into the real output dir.
            try:
                for fn in os.listdir(sdir):
                    src = os.path.join(sdir, fn)
                    if os.path.isfile(src):
                        os.replace(src, os.path.join(real_out, fn))
                os.rmdir(sdir)
            except OSError:
                pass

    if animate:
        wm.OUTPUT_DIR = real_out
        try:
            os.rmdir(stage_dir)
        except OSError:
            pass
        if len(frames) >= 2:
            print("PROGRESS 0.95 Encoding animation...", flush=True)
            _finish_animation(frames_dir, frames, fps)
        else:
            logging.error("Animation produced fewer than 2 frames; nothing to play.")


def render_interactive(argv):
    """FrostByte interactive hook: run the SAME pipeline this script's command
    line runs and hand the GUI the live figures instead of writing PNGs. See
    fb_figcapture — the capture rides on the plt.close() every chart already
    ends with, so there is no second rendering path to keep in step."""
    import fb_figcapture
    return fb_figcapture.run(main, argv)


if __name__ == "__main__":
    main()
