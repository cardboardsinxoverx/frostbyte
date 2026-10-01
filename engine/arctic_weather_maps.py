#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Arctic Analysis Maps
================================
A *regional adapter* for your CONUS ``weather_maps.py``, cloned from the
``antarctica_weather_maps.py`` sector adapter but flipped back to the NORTHERN
Hemisphere. It reproduces the same upper-air (300/500/700/850 hPa) and surface
(MSLP / T / Td / wind) analysis charts — with identical FROSTBYTE glass theming
— over the Arctic Ocean and its marginal seas, driven by global GFS data.
Research-station / settlement labels replace the cities.

DOMAINS
-------
    GR   Greenland / Fram & Denmark Straits  (default; showcases the ice-sheet
         MSLP masking, storm-active off the east & south coasts)
    GS   Greenland & Norwegian (Nordic) Seas  (Jan Mayen, Bear Is. — polar-low alley)
    BK   Barents & Kara Seas / Svalbard  (Ny-Ålesund, Longyearbyen, Franz Josef, Dikson)
    LP   Laptev & East Siberian Seas  (Cape Chelyuskin, Khatanga, Tiksi, Kotelny)
    CH   Chukchi Sea / Bering Strait  (framed from the ALASKAN side — see dateline note)
    BF   Beaufort Sea  (Utqiaġvik, Prudhoe Bay, Tuktoyaktuk, Sachs Harbour)
    CA   Canadian Arctic Archipelago  (Alert, Eureka, Resolute, Cambridge Bay, Iqaluit)
Every domain is a single entry in the ``DOMAINS`` dict below — edit the extents
there if you want different framing.

NORTHERN-HEMISPHERE PHYSICS (the base engine's native convention — no flips)
----------------------------------------------------------------------------
Unlike the Antarctic parent, this adapter runs the CONUS engine's physics
UNTOUCHED: in the NH, cyclones rotate counter-clockwise so cyclonic relative
vorticity is already POSITIVE, and the engine's ``draw_shortwave_axes``
height-curvature spine method is hemisphere-independent. So the two Southern-
Hemisphere wrappers the Antarctic adapter installs (the -ζ vorticity flip and
the -v trough scan) are simply NOT applied here, and 10 m barbs draw with the
NH barb convention.

ARCTIC-SPECIFIC NOTES (read these — this is polar, not just "far north")
------------------------------------------------------------------------
  * PROJECTION. Every engine axis is PlateCarree (Tier 1). Sectors render fine
    but stretch east-west toward the pole (~3x at 70°N, ~5x at 78°N). A true
    round circumpolar map needs NorthPolarStereo — that's ``arctic_polar.py``.
    The sector domains are framed to keep the distortion tolerable.
  * INTERIOR MSLP IS FICTITIOUS OVER GREENLAND. Sea-level-pressure reduction
    through the 2-3 km Greenland ice sheet (and the smaller Canadian ice caps)
    is a model fudge; interior isobars there are physically meaningless. run_mslp
    masks MSLP above 1500 m and hands the interior to a real surface-pressure
    layer, stamping a caveat. Over the Arctic Ocean / marginal seas the isobars
    are fine (it is mostly sea ice at sea level — no plateau to reduce through).
  * LONGITUDE. The fetchers normalize GFS lon to -180..180 and re-sort to a
    monotonic axis so a wrapped NCSS response can't smear contourf.
  * DATELINE. Sector boxes avoid crossing 180° (the hardcoded PlateCarree can't
    cleanly straddle it). CH is framed from the Alaskan side so the Bering
    Strait / western Chukchi lands cleanly; the far side (Wrangel, East Siberian
    Sea past 180°) is an ``arctic_polar.py`` item.
  * DATA. GFS 0.25° is global and runs to the pole, so coverage is a non-issue.
    RAP/HRRR/RTMA-only products fall back to GFS exactly as in the AU adapter.
  * TEMPERATURE. run_mslp widens the fill/isotherm range to -90..70°F — the
    winter Greenland plateau and Siberian coast really do hit -60 to -90°F.

USAGE
-----
    python arctic_weather_maps.py mslp                 # default GR
    python arctic_weather_maps.py wind300 --domain GS  # Nordic Seas jet
    python arctic_weather_maps.py vort500 --domain BK  # Barents Sea lows
    python arctic_weather_maps.py all --domain GR

Outputs land in the same ``output/`` folder, tagged ``arc_<domain>_`` so they
don't collide with the CONUS/AU/WPac PNGs.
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

import os

import fb_products_extra
import re
import sys
import shutil
import subprocess
import time
import glob as _glob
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
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# ====================================================================
# 1. ARCTIC DOMAIN REGISTRY
# ====================================================================
# [W, E, S, N] in degrees_east / degrees_north, all in the -180..180 frame.
# Sector boxes are deliberately kept OFF the 180° dateline (the engine's
# hardcoded PlateCarree can't cleanly straddle it) and wider than tall so the
# glass header never trips its near-square stacked-title/crop branch. North
# caps run to +90 where the domain reaches the pole; the fetchers clamp there.
DOMAINS = {
    "GR":  {"extent": [-75.0,  -5.0, 58.0, 84.0], "name": "Greenland / Fram & Denmark Straits"},
    "GS":  {"extent": [-25.0,  25.0, 62.0, 80.0], "name": "Greenland & Norwegian Seas"},
    "BK":  {"extent": [  8.0,  82.0, 68.0, 83.0], "name": "Barents & Kara Seas / Svalbard"},
    "LP":  {"extent": [ 95.0, 165.0, 68.0, 82.0], "name": "Laptev & East Siberian Seas"},
    "CH":  {"extent": [-180.0, -152.0, 62.0, 74.0], "name": "Chukchi Sea / Bering Strait"},
    "BF":  {"extent": [-160.0, -118.0, 68.0, 81.0], "name": "Beaufort Sea"},
    "CA":  {"extent": [-120.0,  -60.0, 63.0, 84.0], "name": "Canadian Arctic Archipelago"},
}
# (A 360° circumpolar strip is unreadable as a PlateCarree ribbon; arctic_polar.py's
#  NorthPolarStereo disc is the real whole-Arctic view. Unknown --domain codes fall
#  back to GR.)

# Current selection — set from --domain in main(). ARC_EXTENT is mutated in
# place (never reassigned) so every closure/handle that captured it stays live.
DOMAIN_CODE = "GR"
DOMAIN_NAME = DOMAINS["GR"]["name"]
ARC_EXTENT = list(DOMAINS["GR"]["extent"])

# GFS 0.25 deg global — same drop-in replacement for RAP/HRRR/RTMA the WPac
# adapter uses; the isobaric variable names match RAP's exactly.
GFS_CATALOG = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'

# ====================================================================
# FORECAST-HOUR STATE  (set from --fhr in main)
# ====================================================================
# FHR == 0 keeps the original analysis behaviour byte-for-byte: the NCSS
# request carries no time selection. FHR > 0 asks the latest GFS run for
# run_time + FHR via NCSS time selection, so any product below can be
# generated at F000-F384 off the same latest.xml dataset.
FHR = 0          # current forecast hour being generated
DRAW_ITCZ = False # opt-in via --itcz: monsoonal trough / ITCZ axis on mslp
DRAW_OBS = True   # SYNOP obs overlay on mslp (--no-obs disables; F>6 auto-skips)
RUN_DT = None    # latest GFS cycle time, parsed once from the catalog name
VALID_DT = None  # RUN_DT + FHR for the hour currently being generated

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
    """Parse the latest GFS cycle time from the THREDDS catalog dataset name.
    Called once from main() before any forecast-hour loop."""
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
    """'GFS Analysis — ...' -> 'GFS F096 Forecast — ...' when FHR > 0."""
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


# Arctic research stations & settlements. draw_arctic_stations filters to the
# active domain extent, so one master list serves all domains. Longitudes are in
# the -180..180 frame (matching DOMAINS); coordinates are the published station
# positions. The North Pole sits AT the pole and is filtered out of every
# PlateCarree sector, but is kept here for completeness.
ARCTIC_STATIONS = [
    # --- Greenland ---
    {"name": "Summit",             "lat": 72.58, "lon": -38.46},   # US/DK (ice-cap interior)
    {"name": "Nord",               "lat": 81.60, "lon": -16.67},   # Denmark
    {"name": "Danmarkshavn",       "lat": 76.77, "lon": -18.67},   # Denmark
    {"name": "Ittoqqortoormiit",   "lat": 70.49, "lon": -21.97},   # Greenland (Scoresbysund)
    {"name": "Tasiilaq",           "lat": 65.61, "lon": -37.64},   # Greenland (SE)
    {"name": "Kulusuk",            "lat": 65.57, "lon": -37.15},   # Greenland (SE)
    {"name": "Nuuk",               "lat": 64.18, "lon": -51.74},   # Greenland (capital)
    {"name": "Kangerlussuaq",      "lat": 67.01, "lon": -50.69},   # Greenland (SW)
    {"name": "Upernavik",          "lat": 72.79, "lon": -56.15},   # Greenland (NW)
    {"name": "Qaanaaq",            "lat": 77.48, "lon": -69.36},   # Greenland (Thule dist.)
    {"name": "Pituffik",           "lat": 76.53, "lon": -68.70},   # US (Thule Air Base)
    # --- Iceland / Nordic Seas ---
    {"name": "Jan Mayen",          "lat": 70.94, "lon":  -8.72},   # Norway
    {"name": "Akureyri",           "lat": 65.68, "lon": -18.09},   # Iceland (N coast)
    # --- Svalbard / Barents Sea ---
    {"name": "Ny-\u00c5lesund",    "lat": 78.92, "lon":  11.93},   # Norway (research)
    {"name": "Longyearbyen",       "lat": 78.22, "lon":  15.65},   # Norway (Svalbard capital)
    {"name": "Barentsburg",        "lat": 78.06, "lon":  14.23},   # Russia (Svalbard)
    {"name": "Bj\u00f8rn\u00f8ya", "lat": 74.50, "lon":  19.00},   # Norway (Bear Island)
    {"name": "Hopen",              "lat": 76.51, "lon":  25.01},   # Norway
    {"name": "Vard\u00f8",         "lat": 70.37, "lon":  31.11},   # Norway (mainland coast)
    {"name": "Murmansk",           "lat": 68.97, "lon":  33.05},   # Russia (Kola)
    {"name": "Nagurskoye",         "lat": 80.80, "lon":  47.66},   # Russia (Franz Josef Land)
    {"name": "Malye Karmakuly",    "lat": 72.38, "lon":  52.72},   # Russia (Novaya Zemlya)
    {"name": "Dikson",             "lat": 73.51, "lon":  80.55},   # Russia (Kara Sea)
    # --- Laptev / East Siberian Seas ---
    {"name": "Cape Chelyuskin",    "lat": 77.72, "lon": 104.30},   # Russia (northernmost mainland)
    {"name": "Khatanga",           "lat": 71.98, "lon": 102.47},   # Russia
    {"name": "Tiksi",              "lat": 71.59, "lon": 128.92},   # Russia (Laptev coast)
    {"name": "Kotelny",            "lat": 76.00, "lon": 137.87},   # Russia (New Siberian Is.)
    {"name": "Chokurdakh",         "lat": 70.62, "lon": 147.90},   # Russia
    {"name": "Ambarchik",          "lat": 69.62, "lon": 162.30},   # Russia (Kolyma mouth)
    # --- Chukchi Sea / Bering Strait ---
    {"name": "Wrangel Is.",        "lat": 70.98, "lon": -178.53},  # Russia (Ushakovskoye)
    {"name": "Utqia\u0121vik",     "lat": 71.29, "lon": -156.79},  # US (Barrow)
    {"name": "Wainwright",         "lat": 70.64, "lon": -160.02},  # US
    {"name": "Point Hope",         "lat": 68.35, "lon": -166.76},  # US
    {"name": "Kotzebue",           "lat": 66.90, "lon": -162.60},  # US
    {"name": "Nome",               "lat": 64.50, "lon": -165.41},  # US
    # --- Beaufort Sea ---
    {"name": "Deadhorse",          "lat": 70.20, "lon": -148.46},  # US (Prudhoe Bay)
    {"name": "Tuktoyaktuk",        "lat": 69.44, "lon": -133.03},  # Canada
    {"name": "Inuvik",             "lat": 68.36, "lon": -133.72},  # Canada
    {"name": "Sachs Harbour",      "lat": 71.99, "lon": -125.24},  # Canada (Banks Is.)
    {"name": "Mould Bay",          "lat": 76.24, "lon": -119.35},  # Canada (AWS)
    # --- Canadian Arctic Archipelago ---
    {"name": "Alert",              "lat": 82.50, "lon": -62.34},   # Canada (northernmost)
    {"name": "Eureka",             "lat": 79.99, "lon": -85.94},   # Canada (Ellesmere)
    {"name": "Grise Fiord",        "lat": 76.42, "lon": -82.90},   # Canada
    {"name": "Resolute",           "lat": 74.72, "lon": -94.97},   # Canada
    {"name": "Pond Inlet",         "lat": 72.70, "lon": -77.96},   # Canada (Baffin)
    {"name": "Clyde River",        "lat": 70.49, "lon": -68.59},   # Canada (Baffin)
    {"name": "Cambridge Bay",      "lat": 69.11, "lon": -105.06},  # Canada
    {"name": "Iqaluit",            "lat": 63.75, "lon": -68.55},   # Canada (Baffin, capital)
    # --- Pole ---
    {"name": "North Pole",         "lat": 90.00, "lon":   0.00},   # (filtered out of sectors)
]


# ====================================================================
# 2. GFS FETCHERS  (shape-compatible drop-ins for the RAP fetchers)
# ====================================================================
def _find_var(available, options):
    for opt in options:
        if opt in available:
            return opt
    return None


def _meshgrid_coords(lon, lat, field_shape):
    """RAP (Lambert) hands the blender 2-D auxiliary lon/lat; GFS (regular
    lat/lon) hands back 1-D axes. Promote 1-D axes to a 2-D (ny, nx) mesh that
    matches the field, leaving already-2-D coords alone. (Identical to the
    WPac adapter's helper.)"""
    lon = np.asarray(lon)
    lat = np.asarray(lat)
    if lon.ndim == 2 and lat.ndim == 2:
        return lon, lat
    ny, nx = field_shape
    lon1d = lon.ravel()
    lat1d = lat.ravel()
    if lon1d.size == nx and lat1d.size == ny:
        return np.meshgrid(lon1d, lat1d)          # -> both (ny, nx)
    if lon1d.size == ny and lat1d.size == nx:      # transposed field
        LON, LAT = np.meshgrid(lon1d, lat1d)
        return LON.T, LAT.T
    return np.broadcast_to(lon1d[:nx], field_shape).copy(), \
           np.broadcast_to(lat1d[:ny][:, None], field_shape).copy()


def _clamped_box(extent, buf=6.0):
    """Buffered fetch box clamped to the Arctic sector: never south of 40N
    (keep the sub-Arctic storm belt + a rim buffer, drop the mid-latitudes),
    all the way to the pole in the north, and within [-180, 180] in longitude.
    (Every sector domain sits at >=58N, so the 40N floor only ever supplies the
    circumpolar disc's rim buffer — the sectors clamp on extent-buf, not here.)"""
    south = max(40.0, extent[2] - buf)
    north = min(90.0, extent[3] + buf)
    west = max(-180.0, extent[0] - buf)
    east = min(180.0, extent[1] + buf)
    return north, south, west, east


def _norm_lon180(lon):
    """Fold any longitude convention onto -180..180. GFS/THREDDS may hand back a
    western-hemisphere box in either 0..360 or -180..180 depending on the server;
    normalizing here makes the returned grid line up with the DOMAINS extents
    (all -180..180) so the surface regrid and the isobaric contourf don't smear.
    The AU adapter skipped this only because it lived entirely in 105-180E."""
    return ((np.asarray(lon, dtype='float64') + 180.0) % 360.0) - 180.0


def fetch_gfs_upper(level):
    """GFS 0.25 deg isobaric fetch, returning the SAME dict
    ``blend_upper_air_models`` expects from ``fetch_upper_air_model``."""
    logging.info(f"Fetching GFS 0.25deg isobaric data for {level} Pa ({DOMAIN_NAME})...")
    try:
        north, south, west, east = _clamped_box(ARC_EXTENT)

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

        # Fold longitude onto -180..180, then (for wrapped NCSS responses)
        # re-sort every field's lon axis to be monotonic so the engine's
        # contourf doesn't draw a smear across the 180 seam. For sectors the
        # order is already monotonic, so this is a no-op.
        lon = _norm_lon180(lon)
        if np.asarray(lon).ndim == 1 and np.asarray(lon).size == np.asarray(hgt).shape[-1]:
            order = np.argsort(np.asarray(lon))
            if not np.array_equal(order, np.arange(order.size)):
                lon = np.asarray(lon)[order]
                hgt = np.asarray(hgt)[..., order]
                if u is not None:    u = np.asarray(u)[..., order]
                if v is not None:    v = np.asarray(v)[..., order]
                if temp is not None: temp = np.asarray(temp)[..., order]
                if rh is not None:   rh = np.asarray(rh)[..., order]

        lon2d, lat2d = _meshgrid_coords(lon, lat, np.asarray(hgt).shape)
        logging.info(f"GFS {int(level/100)} hPa fetched ({np.asarray(hgt).shape}).")
        return {'lat': lat2d, 'lon': lon2d, 'hgt': hgt,
                'u': u, 'v': v, 'temp': temp, 'rh': rh,
                'omega': get_var(wm.OMEGA_VAR) if wm.UA_WANT_OMEGA else None}
    except Exception as e:
        logging.error(f"GFS upper-air fetch failed at {level} Pa: {e}")
        return None


def fetch_gfs_surface(extent):
    """GFS 0.25 deg surface fetch (2 m T, 2 m RH -> Td, 10 m wind, MSLP,
    plus surface elevation + station-level pressure for the plateau layer),
    regridded onto the 0.1 deg display mesh, mirroring ``blend_surface_models``.
    Returns (grid_y, grid_x, temp_F, dewpoint_F, u_kt, v_kt, mslp_hPa,
    elev_m, sfcP_hPa)."""
    logging.info(f"Fetching GFS 0.25deg surface fields ({DOMAIN_NAME})...")
    try:
        north, south, west, east = _clamped_box(extent)

        ds = wm.latest_dataset(GFS_CATALOG).subset()
        avail = set(ds.variables)

        t_var = _find_var(avail, ['Temperature_height_above_ground'])
        dp_var = _find_var(avail, ['Dewpoint_temperature_height_above_ground'])
        rh_var = _find_var(avail, ['Relative_humidity_height_above_ground'])
        u_var = _find_var(avail, ['u-component_of_wind_height_above_ground'])
        v_var = _find_var(avail, ['v-component_of_wind_height_above_ground'])
        p_var = _find_var(avail, ['Pressure_reduced_to_MSL_msl',
                                  'MSLP_Eta_model_reduction_msl'])
        z_var = _find_var(avail, ['Geopotential_height_surface'])
        sp_var = _find_var(avail, ['Pressure_surface'])

        query = ds.query()
        query.lonlat_box(north=north, south=south, east=east, west=west)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*[x for x in (t_var, dp_var, rh_var, u_var, v_var, p_var,
                              z_var, sp_var) if x])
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
        z_m = get(z_var)
        sp_pa = get(sp_var)
        lon = get('lon') if 'lon' in data.variables else get('longitude')
        lat = get('lat') if 'lat' in data.variables else get('latitude')
        lon = _norm_lon180(lon)   # align returned grid with the -180..180 extents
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

        # --- Regrid the single GFS source onto the display mesh. Sectors use
        #     0.1 deg like the CONUS/AU engine; the full circumpolar strip
        #     coarsens to 0.25 deg so a 360-wide griddata doesn't balloon the
        #     output grid to a million-plus points (headroom over speed). ---
        step = 0.25 if (extent[1] - extent[0]) > 200 else 0.1
        grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, step)
        grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, step)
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
        # Elevation nearly unsmoothed (it is a MASK source — smearing the
        # plateau edge misplaces the MSLP/surface-P handoff); station pressure
        # matches the MSLP smoothing so the two line families read alike.
        g_elev = regrid(z_m, 0.5) if z_m is not None else None
        g_sp = regrid(sp_pa / 100.0, 2.0) if sp_pa is not None else None

        logging.info("GFS surface fields regridded to 0.1 deg.")
        grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = wm.blend_icon_surface(
            grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, extent)
        return grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, g_elev, g_sp
    except Exception as e:
        logging.error(f"GFS surface fetch failed: {e}")
        return None, None, None, None, None, None, None, None, None

# ====================================================================
# 3. REGIONAL OVERLAY OVERRIDES
# ====================================================================
def draw_arctic_stations(ax):
    """Arctic station labels, styled exactly like the CONUS ``draw_major_cities``
    (white dot + black-outlined white text), filtered to the active domain."""
    # Dots register before any label so a label can't land on a
    # neighbouring city's dot (see wm.register_label_anchors).
    wm.register_label_anchors((c['lon'], c['lat']) for c in ARCTIC_STATIONS)
    for c in ARCTIC_STATIONS:
        lon, lat = c['lon'], c['lat']
        if not (ARC_EXTENT[0] <= lon <= ARC_EXTENT[1] and
                ARC_EXTENT[2] <= lat <= ARC_EXTENT[3]):
            continue
        ax.plot(lon, lat, marker='o', color='white', markeredgecolor='black',
                markersize=5, transform=ccrs.PlateCarree(), zorder=wm.Z_CITY_DOT)
        wm.place_city_label(ax, lon, lat, c['name'], ARC_EXTENT)


def _no_op(*args, **kwargs):
    """Silently skip a CONUS-only overlay (interstates, WPC fronts, GOES-East)."""
    return None




# ====================================================================
# 4. ENGINE PATCHES (region + data sources; NH-native physics kept)
# ====================================================================
def _apply_region_patches(domain_code):
    """Point the CONUS engine at the chosen Arctic domain and global data
    sources. Unlike the Antarctic parent, NO hemisphere flips are installed:
    the base engine's vorticity sign is already Northern-Hemisphere correct
    and its height-curvature axis method is hemisphere-independent, so
    ``wm.compute_vorticity`` and ``wm.draw_shortwave_axes`` are left untouched.

    NOTE: wm.EXTENT is *mutated in place* rather than reassigned — several
    places read the module global, and ``add_map_glass_tray`` captured the
    original list object as a default argument at import time. Mutating the
    same list updates both (exactly as the WPac adapter does)."""
    # Start from the engine as it shipped, not from whatever region ran last
    # in this process. The map window renders every tab in-process, so a
    # session goes Atlantic -> CONUS -> Hawaii through this one weather_maps
    # module, and each adapter only ever set the hooks IT cares about -- so an
    # overlay or a color the previous region changed and this one does not
    # mention used to survive into this chart. See weather_maps.reset_engine.
    wm.reset_engine()

    global DOMAIN_CODE, DOMAIN_NAME
    DOMAIN_CODE = domain_code
    DOMAIN_NAME = DOMAINS[domain_code]["name"]
    ARC_EXTENT[:] = DOMAINS[domain_code]["extent"]
    wm.EXTENT[:] = ARC_EXTENT

    # RAP -> GFS for every upper-air pipeline.
    wm.fetch_upper_air_model = fetch_gfs_upper

    # Thickness-chart precip layer: same GFS feed, forecast-hour aware.
    wm.fetch_precip_rate = lambda extent: wm._fetch_precip_rate_ncss(
        GFS_CATALOG, extent, _apply_fhr)

    # No geostationary satellite sees the pole (they sit over the equator), so
    # force the RH-simulated water-vapor fallback. True polar WV would need a
    # polar-orbiter mosaic (e.g. AMSU/MHS or VIIRS) — a later drop-in.
    wm.fetch_goes_ch9 = lambda: (None, None)

    # ...and the same for the engine's GOES East+West composite, which
    # run_upper_air_pipeline tries BEFORE fetch_goes_ch9 — same equator problem,
    # so it would only burn a subprocess on a grid that comes back empty. (The
    # engine's _finish_composite rejects an all-NaN grid anyway; this skips the
    # round trip.)
    wm.fetch_composite_wv = lambda *a, **k: None

    # Drop CONUS-only vector overlays; swap in Arctic station labels.
    wm.draw_interstates_from_shapefile = _no_op
    wm.draw_major_cities = draw_arctic_stations

    # Wide Arctic domains (GR 2.7:1, BK/LP up to 5:1) shrink the map
    # vertically inside the fixed 18x11 figure, leaving dead background bands
    # between header/map and map/colorbar. The engine's combined hook trims
    # side bands AND collapses those row bands (each step no-ops when flush);
    # every product routes through it via save_map_buf, and run_mslp invokes
    # it on its inline savefig.
    wm.POST_SAVE_HOOK = wm._crop_sides_and_rows


# ====================================================================
# 5. Arctic PIPELINE RUNNERS
# ====================================================================
def _announce_newest(file_tag):
    """Print the full path of the newest PNG for this tag so the GUI's
    DYNAMIC preview regex ('✅ ... Saved: <path>.png') can load it directly."""
    try:
        hits = sorted(_glob.glob(os.path.join(wm.OUTPUT_DIR, f"{file_tag}_*.png")),
                      key=os.path.getmtime)
        if hits:
            print(f"\u2705 Saved: {hits[-1]}", flush=True)
    except Exception:
        pass


def _pipe(level, variable, cmap, title, cb_label, levels=None,
          wv_background=False, plot_vort_max=False, file_tag=None):
    """Thin wrapper over wm.run_upper_air_pipeline with an AU domain file tag."""
    tag = (file_tag or f"arc_{DOMAIN_CODE.lower()}_{variable}") + _fhr_tag()
    wm.run_upper_air_pipeline(level, variable, cmap,
                              _fx_title(title.format(dom=DOMAIN_NAME)), cb_label,
                              levels=levels,
                              wv_background=wv_background, plot_vort_max=plot_vort_max,
                              file_tag=tag,
                              run_date=_stamp_date() if VALID_DT is not None else None)
    _announce_newest(tag)


def run_wind300():
    """300 hPa jet with the dual-level (500 hPa temp) jet-axis tracing. The
    polar-front / polar-night jet meanders across the Arctic and is often strong
    (frequently >100 kt over the North Atlantic / Nordic Seas), so the >=80 kt
    core seeding usually has plenty to find; quiet high-Arctic slices may degrade
    gracefully and omit axes."""
    logging.info(f"Arctic 300 hPa pipeline (GFS, {DOMAIN_NAME}) with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000, ARC_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ARC_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 30000, 'wind_speed', 'cool',
        _fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: 300-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 200), temp_500=temp_500)
    if buf:
        fn = f"arc_{DOMAIN_CODE.lower()}_wind_speed{_fhr_tag()}_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind200():
    """200 hPa jet — the level where the polar-front / subtropical jet core
    peaks. Same dual-level (500 hPa temp) axis tracing as run_wind300, one
    level up."""
    logging.info(f"Arctic 200 hPa pipeline (GFS, {DOMAIN_NAME}) with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(20000, ARC_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ARC_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 20000, 'wind_speed', 'cool',
        _fx_title(f'GFS Analysis — {DOMAIN_NAME}: 200-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 230), temp_500=temp_500)
    if buf:
        fn = f"arc_{DOMAIN_CODE.lower()}_wind_speed{_fhr_tag()}_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind500():
    _pipe(50000, 'wind_speed', 'YlOrBr',
          'GFS Analysis \u2014 {dom}: 500-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 181, 10))


def run_temp500():
    _pipe(50000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — {dom}: 500-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-60, 7, 3))


def run_temp700():
    _pipe(70000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — {dom}: 700-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-48, 13, 3))


def run_temp850():
    _pipe(85000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — {dom}: 850-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-42, 16, 3))


def run_vort500():
    # NH-native: wm.compute_vorticity is already cyclonic-positive, so the
    # seismic reds mark cyclones exactly like the CONUS charts.
    _pipe(50000, 'vorticity', 'seismic',
          'GFS Analysis \u2014 {dom}: 500-hPa Cyclonic Relative Vorticity and Heights',
          'Cyclonic Vorticity ($10^{-5}$ s$^{-1}$)',
          np.linspace(-20, 20, 41), plot_vort_max=True)


def run_500wv():
    """500 hPa cyclonic vorticity over a water-vapor-style background (the
    RH-simulated fallback; see the Himawari note in _apply_region_patches)."""
    _pipe(50000, 'vorticity', 'RdBu_r',
          'GFS 500mb Analysis \u2014 {dom}: Simulated WV / Heights / Vort Max',
          'Cyclonic Vorticity (10\u207b\u2075 s\u207b\u00b9)',
          np.linspace(-25, 25, 51),
          wv_background=True, plot_vort_max=True,
          file_tag=f"arc_{DOMAIN_CODE.lower()}_vorticity_wv")


def run_rh925():
    _pipe(92500, 'relative_humidity', 'BuGn',
          'GFS Analysis \u2014 {dom}: 925-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh850():
    _pipe(85000, 'relative_humidity', 'BuGn',
          'GFS Analysis \u2014 {dom}: 850-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh700():
    _pipe(70000, 'relative_humidity', 'BuGn',
          'GFS Analysis \u2014 {dom}: 700-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh500():
    _pipe(50000, 'relative_humidity', 'BuGn',
          'GFS Analysis \u2014 {dom}: 500-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh300():
    _pipe(30000, 'relative_humidity', 'BuGn',
          'GFS Analysis \u2014 {dom}: 300-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_fronto700():
    _pipe(70000, 'frontogenesis', 'RdBu_r',
          'GFS Analysis \u2014 {dom}: 700-hPa Frontogenesis and Heights',
          'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))


def run_wind850():
    _pipe(85000, 'wind_speed', 'GnBu',
          'GFS Analysis \u2014 {dom}: 850-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 141, 10))


def run_dew850():
    _pipe(85000, 'dewpoint', 'BuGn',
          'GFS Analysis \u2014 {dom}: 850-hPa Dewpoint and Heights',
          'Dewpoint (\u00b0C)', np.arange(-40, 31, 2))


def run_mAdv850():
    _pipe(85000, 'moisture_advection', 'BrBG',
          'GFS Analysis \u2014 {dom}: 850-hPa Moisture Advection and Heights',
          'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))


def run_tAdv850():
    _pipe(85000, 'temp_advection', 'RdBu_r',
          'GFS Analysis \u2014 {dom}: 850-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_divcon300():
    _pipe(30000, 'divergence', 'RdBu_r',
          'GFS Analysis \u2014 {dom}: 300-hPa Divergence and Heights',
          'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))


# ====================================================================
# 6. Arctic SURFACE ANALYSIS
# ====================================================================
def run_mslp():
    """Arctic surface analysis: GFS-fed MSLP isobars, temperature fill, and
    10 m wind barbs (NH convention), in the
    FROSTBYTE glass theme. Deep North Atlantic / Nordic Seas lows bottom out
    near 920-950 hPa, so the isobar range runs 920-1052 (4 mb wide domains /
    2 mb narrow domains).

    Two Arctic tweaks vs. the CONUS parent: the temperature fill/isotherms widen
    to -90..70 F (the winter Greenland plateau and Siberian coast really hit -60
    to -90 F), and any domain reaching the Greenland / Canadian ice-cap interior
    gets a stamped caveat that interior MSLP is a sub-ice-sheet reduction
    artifact. WPC fronts/pressure centers are US-only and omitted."""
    logging.info(f"Arctic surface analysis (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()

    (grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p,
     g_elev, g_sp) = fetch_gfs_surface(ARC_EXTENT)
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
            grid_y, grid_x, g_temp, g_dp, g_p, extent=ARC_EXTENT)

    # Band under the map for the surface key (wm.key_plate) -- the strip the
    # CONUS plate reserves, so every basin reads the same way.
    # Two rows of key: the layers, the plateau surface P, the SYNOP count
    # and the ITCZ are seven entries on a busy day.
    _fig_size, _map_rect = wm.key_plate(ARC_EXTENT, rect=(0.085, 0.16, 0.855, 0.75),
                                        figsize=(18.0, 11.0), rows=2)
    fig = plt.figure(figsize=_fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(ARC_EXTENT, crs=ccrs.PlateCarree())

    # Base geography: shared 10m dotted-boundary theme, forced black (reads best
    # over the temperature fill). Over the mostly-ocean Arctic the coastline is
    # the dominant feature; the few national borders (AK-Canada, Fennoscandia)
    # draw as faint dotted lines and don't clutter the seas.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=ARC_EXTENT)

    cf_temp = None
    if g_temp is not None:
        temp_cmap = wm.get_ga_temp_cmap()
        # Arctic range: down to -90 F on the winter Greenland plateau / Siberian
        # coast, up to +70 F on the summer sub-Arctic tundra. (The GA cmap is a
        # temperate US ramp reused here; swap it for a colder ramp later if the
        # cold end reads too flat.)
        temp_levels = np.arange(-90, 71, 2.0)
        cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=temp_levels, cmap=temp_cmap,
                              norm=mcolors.Normalize(vmin=-90.0, vmax=70.0),
                              transform=ccrs.PlateCarree(), extend='both', alpha=0.85, zorder=1.5)

    lon_span = ARC_EXTENT[1] - ARC_EXTENT[0]
    # --- SYNOP obs, fetched ONCE (shared hourly cache): they feed BOTH the
    #     isobar nudging here and the gold station models below. ---
    obs, nudged = {}, False
    if DRAW_OBS and FHR <= 6:
        try:
            import arctic_synop as syn
            obs = syn.get_arctic_obs(ARCTIC_STATIONS)
        except Exception as e:
            logging.warning(f"SYNOP obs unavailable: {e}")
    if g_p is not None:
        # Nudge the MSLP field toward the observed station SLPs (successive-
        # correction, ~6° Gaussian spread, fading to pure model away from
        # data). Unlike the polar plateau layer this is like-for-like — both
        # obs and model are sea-level values, so there's NO elevation aliasing;
        # plateau stations exclude themselves (they report geopotential, not
        # SLP). ALL stations feed the nudge (one just outside the frame still
        # constrains the edge); distant ones decay to zero weight.
        if obs:
            try:
                import arctic_synop as syn
                # Only stations ON this domain's grid (+2° margin): for anything
                # farther out, "model at the station" samples the nearest grid
                # EDGE cell — thousands of km wrong (e.g. a Siberian ob 'vs' the
                # Greenland box corner). Their weights are ~zero anyway, but the
                # junk residual lines mislead.
                obs_ng = {k: o for k, o in obs.items()
                          if (ARC_EXTENT[0] - 2 <= o['lon'] <= ARC_EXTENT[1] + 2
                              and ARC_EXTENT[2] - 2 <= o['lat'] <= ARC_EXTENT[3] + 2)}
                g_p, diags = syn.nudge_field(g_p, grid_x, grid_y, obs_ng,
                                             key='slp', cap_hpa=6.0)
                nudged = bool(diags)
                for name, ov, mv, r in diags:
                    logging.info(f"  MSLP nudge {name}: obs {ov:.1f} vs GFS {mv:.1f} "
                                 f"→ {r:+.1f} hPa")
            except Exception as e:
                logging.warning(f"MSLP obs nudge skipped: {e}")
        # Polar-parity plateau handling: MSLP above 1500 m is a sub-ice-sheet
        # reduction fiction — mask it (after the nudge; coastal stations are
        # all below the mask) and let the blue surface-P layer own the interior.
        if g_elev is not None:
            g_p = np.where(g_elev > 1500.0, np.nan, g_p)
        # Wide domains: 4 mb spacing keeps deep Nordic/North-Atlantic lows
        # readable; narrow domains: 2 mb resolves the tighter synoptic detail.
        iso_step = 4 if lon_span > 40 else 2
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(920, 1052, iso_step), fmt='%d mb')
        # The WPC pressure-centre overlay is CONUS-only and this product
        # deliberately omits it, so the centres come out of the same field
        # the isobars were just drawn from.
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=ARC_EXTENT)

    # Blue plateau layer (same treatment as the polar charts): station-level
    # pressure contours where MSLP is masked, nudged toward the PLATEAU
    # stations only (coastal station-P residuals are elevation aliasing).
    drew_sp = False
    if g_elev is not None and g_sp is not None and bool((g_elev > 1500.0).any()):
        sp_field = np.asarray(g_sp, dtype='float64')
        if obs:
            try:
                import arctic_synop as syn

                def _on_plateau(o):
                    dd = np.hypot(grid_y - o['lat'],
                                  (grid_x - o['lon']) * np.cos(np.deg2rad(o['lat'])))
                    iy, ix = np.unravel_index(np.argmin(dd), dd.shape)
                    return g_elev[iy, ix] > 1500.0
                obs_sp = {k: o for k, o in obs.items()
                          if (o.get('p_station') is not None
                              and ARC_EXTENT[0] - 2 <= o['lon'] <= ARC_EXTENT[1] + 2
                              and ARC_EXTENT[2] - 2 <= o['lat'] <= ARC_EXTENT[3] + 2
                              and _on_plateau(o))}
                sp_field, diags = syn.nudge_field(sp_field, grid_x, grid_y, obs_sp,
                                                  cap_hpa=6.0)
                for name, ov, mv, r in diags:
                    logging.info(f"  sfc-P nudge {name}: obs {ov:.1f} vs GFS {mv:.1f} "
                                 f"→ {r:+.1f} hPa")
            except Exception as e:
                logging.warning(f"sfc-P obs nudge skipped: {e}")
        sp_plateau = np.where(g_elev > 1500.0, sp_field, np.nan)
        csp = ax.contour(grid_x, grid_y, sp_plateau, levels=np.arange(552, 841, 12),
                         colors='#8fb8e8', linewidths=0.9, zorder=2.4,
                         transform=ccrs.PlateCarree())
        csp.set_path_effects([pe.Stroke(linewidth=1.8, foreground='black'), pe.Normal()])
        for lb in ax.clabel(csp, fmt='%d', inline=True, inline_spacing=4,
                            fontsize=wm.CONTOUR_LABEL_FS):
            lb.set_color('#8fb8e8'); lb.set_fontweight(wm.CONTOUR_LABEL_WEIGHT)
            lb.set_path_effects([pe.withStroke(linewidth=wm.CONTOUR_LABEL_STROKE,
                                               foreground='black'), pe.Normal()])
        drew_sp = True

    if g_temp is not None:
        wm.draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap,
                                  mcolors.Normalize(vmin=-90.0, vmax=70.0), interval=5)

    if g_u is not None and g_v is not None and not wm.stations_carry('barbs'):
        skip = wm.surface_barb_skip(grid_x, ARC_EXTENT)   # twice the thickness chart's count
        wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                               g_u[::skip, ::skip], g_v[::skip, ::skip],
                               transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')
        # NH convention: default barb flags (no flip_barb) point to the LOW side.

    draw_arctic_stations(ax)

    # --- Real SYNOP observations (OGIMET block 89, shared hourly cache with the
    #     polar module): gold mini station models — temp / wind / honest
    #     pressure. Stations outside the domain clip automatically. F>6 skips
    #     (obs are stale next to a forecast fill). Non-fatal. ---
    n_obs = 0
    if obs:
        try:
            import arctic_synop as syn
            # In-domain only for the DRAW: keeps the legend count honest (a
            # clipped off-map annotation still "draws"). The nudge above used
            # the full set. temp_unit='F' matches the sector °F fill.
            obs_here = {k: o for k, o in obs.items()
                        if (ARC_EXTENT[0] <= o['lon'] <= ARC_EXTENT[1]
                            and ARC_EXTENT[2] <= o['lat'] <= ARC_EXTENT[3])}
            n_obs = syn.draw_obs(ax, obs_here, temp_unit='F')
        except Exception as e:
            logging.warning(f"SYNOP obs overlay skipped: {e}")

    # Plateau caveat — only when the blue layer actually took over inland.
    if drew_sp:
        ax.text(0.012, 0.012,
                "Ice sheet >1500 m: MSLP masked (fictitious) — blue lines = real surface pressure",
                transform=ax.transAxes, ha='left', va='bottom', fontsize=8.0,
                color='#ffd27f', zorder=30,
                path_effects=[pe.Stroke(linewidth=2.4, foreground='black'), pe.Normal()])

    # --- ITCZ axis (opt-in; inherited from the AU adapter). The ITCZ lives in
    #     the deep tropics and wm.overlay_itcz only scans the |lat| <= 25 belt,
    #     so over every Arctic domain this is a silent no-op. Kept only so the
    #     --itcz flag doesn't error; harmless. ---
    itcz_n = 0
    if DRAW_ITCZ:
        d850 = fetch_gfs_upper(85000)
        if d850 is not None:
            itcz_n = wm.overlay_itcz(ax, ARC_EXTENT, d850['lon'], d850['lat'],
                                     d850['u'], d850['v'])


    # Optional WMO station models (--metar-plots): the METARs are already
    # fetched and assimilated above; this only draws them.
    if wm._METAR_PLOTS:
        try:
            wm.draw_metar_obs(ax)
        except Exception as _me:
            logging.error(f"METAR station models skipped: {_me}")
    # --- Legend (isobars; no US fronts) ---
    isobar_line = mlines.Line2D([], [], color='white', linewidth=1.8,
                                label=('MSLP (mb, obs-nudged)' if nudged else 'MSLP (mb)'),
                                path_effects=[pe.Stroke(linewidth=3.0, foreground='black'), pe.Normal()])
    surf_handles = [isobar_line] + wm.surface_layer_keys(
        cf_temp, centers=g_p is not None, isotherms=g_temp is not None,
        barbs=g_u is not None and g_v is not None)
    if drew_sp:
        surf_handles.insert(1, mlines.Line2D([], [], color='#8fb8e8', lw=1.2,
                                             label='surface P (plateau, hPa)'))
    if n_obs:
        import arctic_synop as syn
        surf_handles.append(mlines.Line2D([], [], color=syn.OBS_COLOR, lw=2.2,
                                          label=f'SYNOP obs ×{n_obs} (≤6 h)'))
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
            wm.stamp_metar_temperatures(ax, extent=ARC_EXTENT, obs=_metars,
                                        **_ink)
        wm.stamp_temperatures(ax, grid_x, grid_y, g_temp, extent=ARC_EXTENT, **_ink)

    wm.draw_glass_map_header(
        fig, (f"{DOMAIN_NAME} Surface Analysis \u2014 MSLP, Temperature & Winds (GFS)"
              if FHR <= 0 else
              f"{DOMAIN_NAME} Surface F{FHR:03d} Forecast \u2014 MSLP, Temperature & Winds (GFS)"),
        run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
        width=_map_rect[2],
        tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # The key goes in the band under the map -- after the header, which is
    # the last thing that can move the map's bottom edge.
    wm.draw_key_band(fig, ax, surf_handles, "Surface Analysis", fontsize=10,
                     rows=2)

    wm.add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (\u00b0F)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR,
        f"arc_{DOMAIN_CODE.lower()}_mslp_temp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    # Trim the dark figure-background side-bands the near-square PH/city domains
    # leave when cartopy centres them in the 18x11 figure \u2014 exactly what
    # save_map_buf does for every other AU product. run_mslp saves inline, so it
    # invokes the shared post-save hook itself.
    if callable(wm.POST_SAVE_HOOK):
        try:
            wm.POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"Side-crop skipped for {os.path.basename(out_path)}: {_e}")
    logging.info(f"\u2705 {DOMAIN_NAME} surface analysis saved: {out_path}")
    print(f"\u2705 Saved: {out_path}", flush=True)


# ====================================================================
# 7. ENTRY POINT
# ====================================================================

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
        title=_fx_title('GFS Analysis — {dom}: MSLP & 1000–500 hPa Thickness'
                        .format(dom=DOMAIN_NAME)),
        file_tag=f"arc_{DOMAIN_CODE.lower()}_thickness" + _fhr_tag(),
        run_date=_stamp_date() if VALID_DT is not None else None)


def _run_cape(kind, prod_title):
    """Shared GFS CAPE runner: wm.generate_cape_map with the GFS catalog and
    the active Arctic domain. SB/MU/ML ride GFS's own layer fields (ML =
    90-0 mb); NCAPE/DCAPE are computed from the GFS profile stack."""
    logging.info(f"Arctic " + kind + f" pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_map(kind, catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: ' + prod_title),
                         file_tag=f"arc_{DOMAIN_CODE.lower()}_" + kind + _fhr_tag(),
                         model_label='GFS')


def run_sbcape(): _run_cape('sbcape', 'SB CAPE & CIN')
def run_mlcape(): _run_cape('mlcape', 'ML CAPE & CIN')
def run_mucape(): _run_cape('mucape', 'MU CAPE & CIN')
def run_ncape(): _run_cape('ncape', 'Normalized CAPE & MUCIN')
def run_dcape(): _run_cape('dcape', 'Downdraft CAPE')


def run_tropo():
    """Tropospheric ducting index off the GFS profile stack (same engine
    as the CONUS chart; catalog/domain swapped by this adapter)."""
    logging.info(f"Arctic tropo pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_tropo_map(catalog=wm.GFS_CATALOG,
                          valid_dt=(valid if VALID_DT is not None else None),
                          title=_fx_title(f'GFS Analysis — {DOMAIN_NAME}: Tropospheric Ducting (VHF/UHF)'),
                          file_tag=f"arc_{DOMAIN_CODE.lower()}_tropo" + _fhr_tag(),
                          model_label='GFS')


def run_muli():
    """MU Lifted Index + 850/500 mb winds off the GFS profile stack (same
    engine as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info(f"Arctic muli pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_muli_map(catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: MU Lifted Index & 850/500 mb Winds'),
                         file_tag=f"arc_{DOMAIN_CODE.lower()}_muli" + _fhr_tag(), model_label='GFS')

def _run_comp(kind, prod_title):
    """Shared GFS composite runner (SCP / sig-tornado) via
    wm.generate_composite_map — hemisphere-aware; in the NH 'RM' is the
    dynamically dominant (cyclonic, right-moving) supercell, as on CONUS."""
    logging.info(f"Arctic " + kind + f" pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_composite_map(kind, catalog=wm.GFS_CATALOG,
                              valid_dt=(valid if VALID_DT is not None else None),
                              title=_fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: ' + prod_title),
                              file_tag=f"arc_{DOMAIN_CODE.lower()}_" + kind + _fhr_tag(), model_label='GFS')


def run_scp(): _run_comp('scp', 'Supercell Composite (RM)')
def run_scplm(): _run_comp('scplm', 'Supercell Composite (LM)')
def run_sigtor(): _run_comp('sigtor', 'Significant Tornado (Eff. Layer)')
def run_sigtorf(): _run_comp('sigtorf', 'Significant Tornado (Fixed Layer)')


def _run_capeshear(kind, prod_title):
    """CAPE + effective-shear combo via wm.generate_cape_shear_map (same
    catalog/extent conventions as _run_comp)."""
    logging.info(f"Arctic " + kind + f" pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_shear_map(kind, catalog=wm.GFS_CATALOG,
                               valid_dt=(valid if VALID_DT is not None else None),
                               title=_fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: ' + prod_title),
                               file_tag=f"arc_{DOMAIN_CODE.lower()}_" + kind + _fhr_tag(), model_label='GFS')


def run_mueshear(): _run_capeshear('mueshear', 'MUCAPE & Effective Bulk Shear')
def run_mleshear(): _run_capeshear('mleshear', 'ML CAPE & Effective Bulk Shear')
def run_sbshear(): _run_capeshear('sbshear', 'SBCAPE & Sfc-6 km Bulk Shear')


def run_surfrh():
    """Arctic surface 2 m RH — RH fill (from GFS 2 m T + Td) with MSLP isobars and
    10 m barbs, matching the Arctic isobaric RH charts. Forecast-aware; the domain
    label + code follow the active Arctic sub-domain like the other products."""
    logging.info(f"Arctic surface RH (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, _, _ = fetch_gfs_surface(ARC_EXTENT)
    if g_temp is None:
        logging.error("No GFS surface data; aborting surface RH map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ARC_EXTENT)

    title = (f"{DOMAIN_NAME} Surface Analysis — 2 m Relative Humidity (GFS)" if FHR <= 0
             else f"{DOMAIN_NAME} Surface F{FHR:03d} Forecast — 2 m Relative Humidity (GFS)")
    buf = wm.render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                               run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"arc_{DOMAIN_CODE.lower()}_surfrh{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_surfdew():
    """Arctic surface 2 m dewpoint — Td fill (GFS 2 m dewpoint) with MSLP isobars
    and 10 m barbs (NH convention), matching the Arctic surface RH chart.
    Forecast-aware; domain label + code follow the active Arctic sub-domain."""
    logging.info(f"Arctic surface dewpoint (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, _, _ = fetch_gfs_surface(ARC_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting surface dewpoint map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ARC_EXTENT)

    title = (f"{DOMAIN_NAME} Surface Analysis — 2 m Dewpoint (GFS)" if FHR <= 0
             else f"{DOMAIN_NAME} Surface F{FHR:03d} Forecast — 2 m Dewpoint (GFS)")
    buf = wm.render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"arc_{DOMAIN_CODE.lower()}_surfdew{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_apptemp():
    """Wind chill / heat index: this engine's own surface fields (2 m T, Td,
    10 m wind) through wm.apparent_temperature_f, on the surface dewpoint
    chart's scaffolding. Forecast-aware."""
    logging.info(f"Arctic wind chill / heat index (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p, _, _ = fetch_gfs_surface(ARC_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting wind chill / heat index map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ARC_EXTENT)

    title = (f"{DOMAIN_NAME} Surface Analysis — Wind Chill / Heat Index (GFS)" if FHR <= 0
             else f"{DOMAIN_NAME} Surface F{FHR:03d} Forecast — Wind Chill / Heat Index (GFS)")
    buf = wm.render_apparent_temp(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"arc_{DOMAIN_CODE.lower()}_apptemp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_pwat():
    """GFS total precipitable water over the Arctic (analysis at FHR 0, the
    forecast valid time otherwise), rendered with the CONUS PWAT styling via
    the shared wm.render_pwat_chart."""
    logging.info(f"Arctic PWAT pipeline (GFS, {DOMAIN_NAME}"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    data = wm.fetch_gfs_pwat(ARC_EXTENT, valid_dt=(valid if VALID_DT is not None else None),
                             buffer=1.0)
    if not data:
        return
    wm.render_pwat_chart(data['lon'], data['lat'], data['pwat'],
                         _fx_title(f'GFS Analysis \u2014 {DOMAIN_NAME}: Precipitable Water'),
                         valid, f"arc_{DOMAIN_CODE.lower()}_pwat{_fhr_tag()}",
                         src_line='GFS 0.25\u00b0 column PWAT')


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
    'ncape': run_ncape, 'dcape': run_dcape,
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
fb_products_extra.register(COMMANDS, _pipe, 'GFS Analysis \u2014 {dom}: ')


def main(argv=None):
    parser = argparse.ArgumentParser(description="FROSTBYTE Arctic Map Generator")

    # --domain must live on each SUBparser: the GUI calls
    #   antarctica_weather_maps.py <subcommand> --domain <code>
    # (flag after the subcommand), which a main-parser argument can't see.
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
    common.add_argument("--domain", default="GR", metavar="CODE",
                        help="domain: " + ", ".join(f"{k} ({v['name']})" for k, v in DOMAINS.items()))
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
    common.add_argument('--no-obs', action='store_true',
                        help="skip the SYNOP observation overlay on the mslp "
                             "chart (OGIMET block-89 obs draw by default)")
    common.add_argument('--itcz', action='store_true',
                        help="overlay the monsoonal trough / ITCZ axis on the "
                             "surface (mslp) chart: an objective 850 hPa zonal-"
                             "wind reversal, drawn in the WMO double-dash symbol")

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
        ('500wv', '500mb cyclonic vorticity over simulated WV'),
        ('thickness', 'MSLP & 1000-500 hPa thickness'),
        ('vort500', '500 hPa cyclonic relative vorticity'),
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


    code = str(getattr(args, "domain", "GR")).upper()
    if code not in DOMAINS:
        logging.warning(f"Unknown domain '{code}'; falling back to GR. "
                        f"Valid: {', '.join(DOMAINS)}")
        code = "GR"

    # Point the engine at the chosen domain before any pipeline runs.
    _apply_region_patches(code)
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
    logging.info(f"Domain: {code} \u2014 {DOMAIN_NAME}  extent={ARC_EXTENT}")

    global FHR, VALID_DT, DRAW_ITCZ
    DRAW_ITCZ = bool(getattr(args, 'itcz', False))
    global DRAW_OBS
    DRAW_OBS = not bool(getattr(args, 'no_obs', False))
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
            wm.OUTPUT_DIR, f"anim_arc_{code.lower()}_{args.command}")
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
