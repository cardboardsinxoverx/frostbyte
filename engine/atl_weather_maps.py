#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Atlantic Analysis Maps
==================================
A *regional adapter* for your CONUS ``weather_maps.py``. It reproduces the same
upper-air (300/500/700/850 hPa) and surface (MSLP / T / Td / wind) analysis
charts — with identical FROSTBYTE glass theming — but over an Atlantic box
(100W-5E, 10N-50N) spanning the tropical MDR from the African coast up through
the US East Coast and North Atlantic midlatitudes, driven by global GFS data.

WHY AN ADAPTER (not a fork)
---------------------------
Your CONUS charts are built on RAP / HRRR / RTMA, which only exist over CONUS.
Instead of duplicating 2,500 lines that would drift out of sync, this module
imports ``weather_maps.py`` unchanged and swaps ONLY region + data sources —
the same approach as the WPac / AU / EU adapters.

WHAT'S DIFFERENT FROM THE WPac / EU ADAPTERS
--------------------------------------------
The Atlantic sits under GOES-East and abuts the US, so — unlike WPac/EU — this
adapter KEEPS the Atlantic-appropriate overlays instead of stripping them:

  * water vapor : the GOES-East + Meteosat-0° cross-agency Ch 9 composite for
                  the 500wv product (uniform WV quality to the African coast);
                  falls back to single-bird GOES-East Full Disk, then RH-sim.
  * surface     : live WPC fronts + pressure centers (valid over the western
                  Atlantic / US side; naturally empty over the deep MDR).
  * trop. waves : the NHC Tropical Weather Discussion (TWD) wave axes, parsed and
                  cross-checked against GFS 700 hPa cyclonic vorticity, drawn on
                  the surface map.

Common with the other adapters: region EXTENT mutated in place, upper air/surface
from GFS 0.25 deg, US interstates disabled, region city labels, and full
forecast-hour (--fhr F000-F384) + animation (--animate) support off the latest
GFS run. GFS-only (no model selection).

USAGE
-----
    python atl_weather_maps.py wind300      # 300 hPa jet + axes
    python atl_weather_maps.py wind500
    python atl_weather_maps.py vort500
    python atl_weather_maps.py 500wv        # 500 vort over GOES-E+Meteosat WV composite
    python atl_weather_maps.py rh700
    python atl_weather_maps.py fronto700
    python atl_weather_maps.py wind850
    python atl_weather_maps.py dew850
    python atl_weather_maps.py mAdv850
    python atl_weather_maps.py tAdv850
    python atl_weather_maps.py divcon300
    python atl_weather_maps.py mslp         # surface analysis (+ WPC + TWD waves)
    python atl_weather_maps.py all          # every product above

    # forecasts off the latest GFS run (GFS-only, F000-F384):
    python atl_weather_maps.py vort500 --fhr 96
    python atl_weather_maps.py mslp --fhr 0-72/6 --animate --fps 8

Outputs land in the same ``output/`` folder your CONUS script uses, tagged
``atl_`` so they don't collide with the CONUS PNGs.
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
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.lines as mlines
import matplotlib.patheffects as pe
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import xarray as xr
from scipy.interpolate import griddata
from scipy.ndimage import gaussian_filter
from siphon.catalog import TDSCatalog

# Import your CONUS engine untouched; we only override region + data sources.
import weather_maps as wm
from fb_legend import attach_legend   # single-draw legend attach
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# ====================================================================
# 1. ATLANTIC REGION CONFIG
# ====================================================================
# [W, E, S, N] in degrees_east / north. Gulf of Mexico & US East Coast across
# the tropical MDR to the West African coast, tropics through NH midlatitudes.
# The box is sized close to the ~1.87 aspect ratio of the WPac/EPac/CPac
# adapters (84° wide) so it fills the 18x11 figure instead of rendering as a
# letterboxed wide strip — the east edge lands at 16W (past Dakar / the Cape
# Verde genesis region, the eastern edge of the hurricane MDR) and the south
# edge sits ON the equator, like every tropical basin in this suite: the old
# 5N start captured the wave belt but cut the ITCZ itself, and an Atlantic
# frame that hides the ITCZ hides where the season's waves come from.
ATL_EXTENT = [-100.0, -16.0, 0.0, 50.0]

# Tropical waves are a deep-tropical feature — cap their drawn northern extent so
# a wave with no explicit "from A to B" latitudes in the TWD can't default to the
# map top (50N) and paint a full-height line down the chart. NHC waves rarely
# reach past ~25N before losing their identity to the subtropical ridge.
WAVE_LAT_N_MAX = 25.0
WAVE_LAT_N_DEFAULT = 20.0

# GFS 0.25 deg global — the drop-in replacement for RAP/HRRR/RTMA over any basin.
GFS_CATALOG = 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/latest.xml'

# ====================================================================
# 1b. FORECAST-HOUR STATE  (set from --fhr in main)
# ====================================================================
# FHR == 0 keeps the original analysis behaviour byte-for-byte: the NCSS
# request carries no time selection, exactly as before. FHR > 0 asks the
# latest GFS run for run_time + FHR via NCSS time selection, so any product
# below can be generated at F000–F384 off the same latest.xml dataset.
FHR = 0          # current forecast hour being generated
DRAW_ITCZ = False # opt-in via --itcz: monsoonal trough / ITCZ axis on mslp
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


# City labels for the Atlantic basin (Gulf / Caribbean / US East Coast / open
# ocean). Kept self-contained (no external gazetteer import).
ATLANTIC_LOCATIONS = [
    {"name": "Miami",          "lat": 25.76, "lon": -80.19},
    {"name": "Havana",         "lat": 23.11, "lon": -82.37},
    {"name": "Nassau",         "lat": 25.06, "lon": -77.34},
    {"name": "Kingston",       "lat": 17.99, "lon": -76.79},
    {"name": "New York",       "lat": 40.71, "lon": -74.01},
    {"name": "Boston",         "lat": 42.36, "lon": -71.06},
    {"name": "Washington",     "lat": 38.91, "lon": -77.04},
    {"name": "Charleston",     "lat": 32.78, "lon": -79.93},
    {"name": "Jacksonville",   "lat": 30.33, "lon": -81.66},
    {"name": "New Orleans",    "lat": 29.95, "lon": -90.07},
    {"name": "Houston",        "lat": 29.76, "lon": -95.37},
    {"name": "Bermuda",        "lat": 32.31, "lon": -64.75},
    {"name": "Veracruz",       "lat": 19.17, "lon": -96.13},
    {"name": "Cancun",         "lat": 21.16, "lon": -86.85},
    # Hispaniola/PR sit at ~18.5N within a few degrees of each other and pile up.
    # Keep Santo Domingo + San Juan (Port-au-Prince dropped) and drop San Juan's
    # label below its dot so it clears Santo Domingo's.
    {"name": "Santo Domingo",  "lat": 18.49, "lon": -69.93},
    {"name": "San Juan",       "lat": 18.47, "lon": -66.11, "dx": 0.4, "dy": -0.5, "va": "top"},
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


def _clamped_box(extent, buf=6.0):
    """Buffered fetch box clamped to the Atlantic sector. NCSS on the GFS
    Global_0p25deg subset accepts negative (°W) longitudes, so the whole basin
    is requested directly without a 0-360 wrap."""
    north = min(65.0, extent[3] + buf)
    # -10, not 0: the frame's south edge IS the equator now, and a fetch
    # clamped at 0 would leave the bottom rows of the regrid with no data
    # south of them to interpolate against — the same cross-equator pad the
    # EPac (-10) and WPac (-15) adapters already keep.
    south = max(-10.0, extent[2] - buf)
    west = max(-140.0, extent[0] - buf)
    east = min(10.0, extent[1] + buf)
    return north, south, west, east


def fetch_gfs_upper(level):
    """GFS 0.25 deg isobaric fetch, returning the SAME dict your
    ``blend_upper_air_models`` expects from ``fetch_upper_air_model``. GFS shares
    RAP's isobaric variable names, so the only real work is the Atlantic lon/lat
    box and promoting the 1-D GFS axes to a 2-D mesh."""
    logging.info(f"Fetching GFS 0.25deg isobaric data for {level} Pa (Atlantic"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    try:
        north, south, west, east = _clamped_box(ATL_EXTENT)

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
    Atlantic surface chart matches the upper-air charts for smoothing and barb
    density. Returns (grid_y, grid_x, temp_F, dewpoint_F, u_kt, v_kt, mslp_hPa),
    mirroring ``blend_surface_models``."""
    logging.info("Fetching GFS 0.25deg surface fields (Atlantic)...")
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
        # GFS returns longitudes in 0-360, but the display mesh (grid_lon below)
        # and ATL_EXTENT are in -180..180. Western-hemisphere basins would
        # otherwise regrid onto a target that doesn't overlap the source points
        # at all, collapsing every field to a purely zonal (latitude-only) band.
        if lon is not None:
            lon = np.where(np.asarray(lon) > 180.0, np.asarray(lon) - 360.0, lon)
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


def fetch_goes_ch9_atl():
    """Real GOES-East Ch 9 (mid-level WV) from the FULL DISK sector, so it
    covers the tropical Atlantic / MDR that the engine's CONUS-sector fetch
    misses. Returns (ds, var) in the same shape as ``wm.fetch_goes_ch9`` so
    ``generate_upper_air_map`` can plot it unchanged."""
    logging.info(f"Fetching real GOES-East Ch {wm.WV_BAND} Water Vapor (Full Disk)...")
    try:
        import metpy  # noqa: F401  (parse_cf accessor)
        cat = TDSCatalog('https://thredds.ucar.edu/thredds/catalog/satellite/goes/'
                         f'east/products/CloudAndMoistureImagery/FullDisk/Channel{wm.wv_goes_channel()}/'
                         'current/catalog.xml')
        datasets = sorted(list(cat.datasets.values()), key=lambda d: d.name)
        latest_url = datasets[-1].access_urls['OPeNDAP']
        ds = xr.open_dataset(latest_url).metpy.parse_cf()
        var = ds['Sectorized_CMI'] if 'Sectorized_CMI' in ds else ds['CMI']
        logging.info("✅ GOES-East Full Disk WV fetched.")
        wm.fb_banner.note_source(f'GOES-EAST CH{wm.WV_BAND} WV')
        return ds, var
    except Exception as e:
        logging.error(f"Failed to fetch GOES-East Full Disk WV: {e}")
        return None, None


# ====================================================================
# 2b. NHC TROPICAL WEATHER DISCUSSION — TROPICAL WAVE AXES
# ====================================================================
TWD_URL_ATL = "https://www.nhc.noaa.gov/text/MIATWDAT.shtml"


def fetch_twd_text(url=TWD_URL_ATL, timeout=10):
    """Fetch the Atlantic Tropical Weather Discussion and return plain text."""
    r = requests.get(url, timeout=timeout, headers={'User-Agent': 'FrostByte/1.0'})
    r.raise_for_status()
    txt = re.sub(r'<[^>]+>', '', r.text)              # strip any HTML wrapper
    return txt.replace('&amp;', '&').replace('&gt;', '>').replace('&lt;', '<')


def parse_twd_tropical_waves(twd_text, default_south=None):
    """Parse the ...TROPICAL WAVES... section. Returns a list of dicts:
    {lon, lat_north, lat_south, motion, raw}. Longitude is the axis position
    (first W token; a 'NNW-MMW' range becomes the midpoint). Latitude extent
    comes from 'S of NNN' (south bound = map edge) or 'from AAN to BBN'."""
    if default_south is None:
        default_south = ATL_EXTENT[2]
    m = re.search(r'\.\.\.\s*TROPICAL WAVES\s*\.\.\.(.*?)(?:\n\s*\.\.\.[A-Z])',
                  twd_text, re.S | re.I)
    if not m:
        return []
    waves = []
    for para in re.split(r'\n\s*\n', m.group(1)):
        p = ' '.join(para.split())
        if 'wave' not in p.lower():
            continue
        lm = re.search(r'(\d{1,3}(?:\.\d)?)\s*W(?:\s*-\s*(\d{1,3}(?:\.\d)?)\s*W)?', p)
        if not lm:
            continue
        a = float(lm.group(1))
        lon = -((a + float(lm.group(2))) / 2.0) if lm.group(2) else -a
        fm = re.search(r'from\s+(\d{1,2}(?:\.\d)?)\s*N\s+to\s+(\d{1,2}(?:\.\d)?)\s*N', p, re.I)
        sm = re.search(r'(?:S|south)\s+of\s+(\d{1,2}(?:\.\d)?)\s*N', p, re.I)
        if fm:
            lat_n, lat_s = max(float(fm.group(1)), float(fm.group(2))), min(float(fm.group(1)), float(fm.group(2)))
        elif sm:
            lat_n, lat_s = float(sm.group(1)), default_south
        else:
            nm = re.search(r'(\d{1,2}(?:\.\d)?)\s*N', p)
            lat_n, lat_s = (float(nm.group(1)), default_south) if nm else (WAVE_LAT_N_DEFAULT, default_south)
        lat_n = min(lat_n, WAVE_LAT_N_MAX)   # never let a wave axis climb out of the tropics
        mm = re.search(r'moving\s+([a-z\- ]+?\s+(?:at\s+|near\s+|about\s+)?\d{1,2}(?:\s*to\s*\d{1,2})?\s*kt)', p, re.I)
        waves.append({'lon': round(lon, 1), 'lat_north': lat_n, 'lat_south': lat_s,
                      'motion': (mm.group(1) if mm else ''), 'raw': p})
    return waves


def _crosscheck_waves_700(waves, tol_deg=5.0, vort_thresh=4.0):
    """Mark each wave 'confirmed' if a GFS 700 hPa cyclonic relative-vorticity
    maximum (>= vort_thresh in 1e-5/s) sits within tol_deg longitude of the axis
    and inside its latitude band. Uses the adapter's own GFS fetch, so it honours
    the current forecast hour. Network/model fetch — wrapped by the caller."""
    d = fetch_gfs_upper(70000)
    if d is None:
        for w in waves:
            w['confirmed'] = None
        return waves
    lon2d, lat2d = d['lon'], d['lat']
    vort = wm.compute_vorticity(d['u'], d['v'], lat2d, lon2d)
    for w in waves:
        ls = max(w['lat_south'] if w['lat_south'] is not None else ATL_EXTENT[2], ATL_EXTENT[2])
        ln = min(w['lat_north'] if w['lat_north'] is not None else WAVE_LAT_N_MAX, WAVE_LAT_N_MAX)
        band = (lat2d >= ls) & (lat2d <= ln) & (np.abs(lon2d - w['lon']) <= tol_deg)
        if np.any(band):
            w['confirmed'] = bool(np.nanmax(np.where(band, vort, np.nan)) >= vort_thresh)
        else:
            w['confirmed'] = False
    return waves


def plot_tropical_waves(ax, waves, color='#FFC400'):
    """Draw each tropical wave as the classic westward-bowed trough axis. A wave
    confirmed by 700 hPa vorticity is drawn solid (with a check); others dashed."""
    if not waves:
        return 0
    n = 0
    for w in waves:
        lon = w['lon']
        ls = max(w['lat_south'] if w['lat_south'] is not None else ATL_EXTENT[2], ATL_EXTENT[2])
        ln = min(w['lat_north'] if w['lat_north'] is not None else WAVE_LAT_N_MAX, WAVE_LAT_N_MAX)
        if ln <= ls or not (ATL_EXTENT[0] <= lon <= ATL_EXTENT[1]):
            continue
        lats = np.linspace(ls, ln, 60)
        frac = (lats - ls) / max(ln - ls, 1e-6)
        lons = lon - 1.3 * np.sin(np.pi * frac)        # gentle westward bow
        confirmed = w.get('confirmed', None)
        ls_style = '-' if confirmed else (0, (7, 3))
        ax.plot(lons, lats, transform=ccrs.PlateCarree(), color=color, linewidth=3.2,
                linestyle=ls_style, zorder=16,
                path_effects=[pe.Stroke(linewidth=5.6, foreground='black'), pe.Normal()])
        tag = "TW" + (" ✓" if confirmed else "")
        ax.text(lons[-1], ln + 0.4, tag, transform=ccrs.PlateCarree(), color=color,
                fontsize=11, fontweight='bold', ha='center', va='bottom',
                path_effects=wm.TEXT_OUTLINE, zorder=17)
        n += 1
    return n


def add_tropical_waves(ax, crosscheck_700=True):
    """Fetch the NHC TWD, parse + plot tropical wave axes (optionally cross-checked
    against GFS 700 hPa vorticity). Returns the number of waves drawn.

    Only meaningful at analysis time — the TWD describes current waves, so it's
    skipped on forecast-hour frames (FHR > 0) and on hour 0 of a
    fan, which is the model by itself (wm.FORECAST_F000)."""
    if FHR > 0 or wm.FORECAST_F000:
        return 0
    try:
        waves = parse_twd_tropical_waves(fetch_twd_text())
    except Exception as e:
        logging.error(f"TWD fetch/parse failed: {e}")
        return 0
    if not waves:
        logging.info("No tropical waves found in the TWD.")
        return 0
    logging.info(f"Parsed {len(waves)} tropical wave(s) from the TWD.")
    if crosscheck_700:
        try:
            _crosscheck_waves_700(waves)
            logging.info(f"700 hPa cross-check: "
                         f"{sum(1 for w in waves if w.get('confirmed'))}/{len(waves)} confirmed.")
        except Exception as e:
            logging.warning(f"700 hPa wave cross-check skipped: {e}")
    return plot_tropical_waves(ax, waves)


# ====================================================================
# 3. REGIONAL OVERLAY OVERRIDES
# ====================================================================
def draw_atl_cities(ax):
    """Atlantic city labels in FrostByte cyan with a black outline (dot + text),
    so they stay legible over the bright 300-mb wind fill."""
    # Dots register before any label so a label can't land on a
    # neighbouring city's dot (see wm.register_label_anchors).
    wm.register_label_anchors((c['lon'], c['lat']) for c in ATLANTIC_LOCATIONS)
    for c in ATLANTIC_LOCATIONS:
        lon, lat = c['lon'], c['lat']
        if not (ATL_EXTENT[0] <= lon <= ATL_EXTENT[1] and
                ATL_EXTENT[2] <= lat <= ATL_EXTENT[3]):
            continue
        ax.plot(lon, lat, marker='o', color=wm.GLASS_ACCENT, markeredgecolor='black',
                markersize=5, transform=ccrs.PlateCarree(), zorder=wm.Z_CITY_DOT)
        # place_map_label auto-dodges dense clusters (e.g. the Caribbean) and
        # edge-flips near the frame, superseding the old per-city dx/dy hints.
        wm.place_city_label(ax, lon, lat, c['name'], ATL_EXTENT)


def _no_op(*args, **kwargs):
    """Silently skip a CONUS-only overlay (interstates)."""
    return None


def _lon_lbl(lon):
    """Format a longitude with an E/W suffix (Atlantic axes read in °W)."""
    return f"{abs(lon):.1f}{'E' if lon >= 0 else 'W'}"


def draw_shortwave_axes_atl(ax, grid_x, grid_y, u, v, hgt, level, variable,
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
    """Atlantic midlatitude shortwave Trough & Ridge axes via the v = 0 (zero
    meridional wind) method — the standard objective technique.

    A v = 0 line is a TROUGH where the meridional wind swings negative -> positive
    from west to east (dv/dx > 0) and a RIDGE where it swings positive -> negative
    (dv/dx < 0). Classifying by the sign of dv/dx structurally guarantees that
    troughs and ridges ALTERNATE. Deep-tropical wiggles are excluded by the
    subtropical latitude floor (tropical waves get their own TWD overlay), and
    tropical cyclones / cut-off lows — which carry a v = 0 line through their
    centre — are masked to tc_exclusion_radius_deg. Returns (trough, ridge)."""
    from scipy.ndimage import maximum_filter, minimum_filter, distance_transform_edt
    import matplotlib.lines as mlines

    print("\n" + "=" * 50)
    print(" 🌀 ATLANTIC SHORTWAVE AXES (v = 0 meridional-wind method)")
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
    closure_win = max(int(round(tc_scale_deg / d_deg)), 3)
    vort_win = max(int(round(tc_vort_core_deg / d_deg)), 3)
    finite_vort = np.where(np.isfinite(smooth_vort), smooth_vort, -1e9)
    hgt_closed_min = minimum_filter(hgt_s, size=closure_win)
    vort_core_max = maximum_filter(finite_vort, size=vort_win)
    tc_center = (hgt_s == hgt_closed_min) & (vort_core_max >= tc_vort_thresh) & interior
    if tc_center.any():
        tc_zone = (distance_transform_edt(~tc_center) * d_deg) <= tc_exclusion_radius_deg
        for cy, cx in zip(*np.where(tc_center)):
            print(f"  🌀 TC/closed low @ ({grid_y[cy, cx]:.1f}N, {_lon_lbl(grid_x[cy, cx])}) "
                  f"core vort +{vort_core_max[cy, cx]:.0f} — axes suppressed within "
                  f"{tc_exclusion_radius_deg:.0f}°")
    else:
        tc_zone = np.zeros_like(v_s, dtype=bool)

    # --- Meridional-wind flank amplitude (peak |v| within +-amp_search_deg per row) ---
    amp_cells = max(int(round(amp_search_deg / dlon)), 1)
    v_flank = maximum_filter(np.abs(v_s), size=(1, 2 * amp_cells + 1))

    # --- Westerly wave belt. base_belt = jet / subtropical / interior / not-TC ---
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
                print(f"  ✂️  {ch['kind']:6s} lon~{_lon_lbl(pts[:, 0].mean())} span {span:.1f}° "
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
            print(f"  --> {ch['kind']:6s} lon~{_lon_lbl(lon_ax.mean())}  "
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


def _compact_rows(path, tol=12, pad_px=28, min_gap=64):
    """Collapse tall figure-background ROW bands in a saved PNG. The Atlantic box
    (aspect ~2.6) is far wider than the shared 18x11 figure, so cartopy's
    equal-aspect shrink centres the map vertically and leaves big empty bands
    between the title bar, the map, and the colorbar. Vertical twin of the
    Mideast adapter's `_crop_sides` (which trims columns for its too-SQUARE box),
    with one difference: the dead bands here are INTERIOR, so instead of edge
    trimming, every run of >= `min_gap` consecutive all-background rows (within
    `tol` of the corner pixel) collapses to `pad_px`. Rows containing ANY drawn
    pixel (title bar, 'created by' line, emblem, map frame, axis labels,
    colorbar, its label) are untouched, so element ORDER and content are
    preserved -- only dead space shrinks. Layout is extent-driven, not
    content-driven, so every frame of an --animate run collapses identically
    (no MP4 jitter). No-op when there's nothing taller than `min_gap` to trim."""
    try:
        from PIL import Image
        im = Image.open(path).convert('RGB')
        a = np.asarray(im)
        bg = a[0, 0].astype(np.int16)
        row_is_bg = (np.abs(a.astype(np.int16) - bg).max(axis=2) <= tol).all(axis=1)
        keep = np.ones(a.shape[0], dtype=bool)
        i, H = 0, a.shape[0]
        while i < H:
            if row_is_bg[i]:
                j = i
                while j < H and row_is_bg[j]:
                    j += 1
                if j - i >= min_gap:
                    keep[i + pad_px // 2: j - (pad_px - pad_px // 2)] = False
                i = j
            else:
                i += 1
        if not keep.all():
            Image.fromarray(a[keep]).save(path)
    except Exception as e:
        logging.warning(f"Row-compact skipped for {os.path.basename(path)}: {e}")


def _apply_region_patches():
    """Point the CONUS engine at the Atlantic box and Atlantic data sources.

    NOTE: EXTENT is *mutated in place* rather than reassigned. Several places in
    weather_maps.py read the module global EXTENT, but ``add_map_glass_tray``
    also captured the original list object as a default argument at import time.
    Mutating the same list updates both the global reads and that captured
    default, so the glass tray/header stay aligned to the Atlantic aspect ratio."""
    # Start from the engine as it shipped, not from whatever region ran last
    # in this process. The map window renders every tab in-process, so a
    # session goes Atlantic -> CONUS -> Hawaii through this one weather_maps
    # module, and each adapter only ever set the hooks IT cares about -- so an
    # overlay or a color the previous region changed and this one does not
    # mention used to survive into this chart. See weather_maps.reset_engine.
    wm.reset_engine()

    wm.EXTENT[:] = ATL_EXTENT

    # Major-highway overlay (the international equivalent of US Interstates),
    # drawn through wm._draw_geo_features for every Atlantic product.
    wm.DRAW_INTL_ROADS = True

    # FrostByte cyan coastlines / country + island borders, with a black halo so
    # they read over the bright 300-mb wind fill. Defaults in weather_maps.py stay
    # black, so CONUS maps are unaffected.
    wm.COAST_COLOR = wm.GLASS_ACCENT
    wm.BORDER_COLOR = wm.GLASS_ACCENT
    wm.STATE_COLOR = wm.GLASS_ACCENT
    wm.GEO_HALO = 'black'

    # RAP -> GFS for every upper-air pipeline (blend_upper_air_models resolves
    # this name from wm's globals, so the patch is picked up automatically).
    wm.fetch_upper_air_model = fetch_gfs_upper

    # Thickness-chart precip layer: same GFS feed, forecast-hour aware.
    wm.fetch_precip_rate = lambda extent: wm._fetch_precip_rate_ncss(
        GFS_CATALOG, extent, _apply_fhr)

    # KEEP real GOES-East WV — the Atlantic is under GOES-East. Swap the engine's
    # CONUS-sector fetch for the Full Disk sector so it covers the tropical MDR.
    wm.fetch_goes_ch9 = fetch_goes_ch9_atl

    # 500wv composite sector: the engine's fetch_composite_wv defaults to the
    # CONUS East+West blend; over this box it must be the cross-agency
    # GOES-East + Meteosat-0° sector — the east edge (+5E) is beyond GOES-East's
    # useful view, and only the composite keeps the WV real to the African
    # coast. Wrapper (not functools.partial) so the engine's positional
    # fetch_composite_wv(EXTENT) call keeps working. On any bail-out (no
    # EUMETSAT creds / 403 memo / Data Tailor down) the engine's existing
    # chain falls back to fetch_goes_ch9_atl above, then the RH simulation.
    _wm_fetch_composite_wv = wm.fetch_composite_wv
    def _fetch_composite_wv_atl(extent=None, sector='composite_atlantic'):
        return _wm_fetch_composite_wv(extent if extent is not None else wm.EXTENT,
                                      sector=sector)
    wm.fetch_composite_wv = _fetch_composite_wv_atl

    # Drop the US-only interstate overlay; swap in Atlantic city labels. WPC
    # fronts/pressure centers are NOT disabled — they're drawn from run_mslp.
    wm.draw_interstates_from_shapefile = _no_op
    wm.draw_major_cities = draw_atl_cities

    # Shortwave axes: the engine's plane height-curvature spine method
    # supersedes the v=0 port this module carried (draw_shortwave_axes_atl
    # above is retained as reference only, mideast-style). The two regional
    # contracts survive as engine knobs: min_seed_lat keeps axes out of
    # tropical-wave country (the TWD overlay owns south of 18N), and
    # tc_suppress vetoes anchoring/axes through hurricanes — a closed low
    # whose smoothed vorticity core reaches TC strength gets a 900-km
    # exclusion instead of an axis.
    import functools
    wm.draw_shortwave_axes = functools.partial(wm.draw_shortwave_axes,
                                               min_seed_lat=18.0,
                                               tc_suppress=True)

    # The Atlantic box is now the same ~1.87 aspect as the Pacific adapters, so
    # it fills the 18x11 figure the same way — trim the thin side bands with the
    # shared _crop_sides (as WPac/EPac/CPac do) instead of the old row-compact
    # the wide 2.6:1 box needed. _compact_rows is kept above for reference only.
    wm.POST_SAVE_HOOK = wm._crop_sides


# ====================================================================
# 4. ATLANTIC PIPELINE RUNNERS
# ====================================================================
def _pipe(level, variable, cmap, title, cb_label, levels=None,
          wv_background=False, plot_vort_max=False, file_tag=None):
    """Thin wrapper over wm.run_upper_air_pipeline with an Atlantic file tag.
    Forecast-aware: at FHR > 0 the title flips to 'F0xx Forecast', the file
    tag gains '_f0xx', and the header/filename stamp the forecast VALID time."""
    wm.run_upper_air_pipeline(level, variable, cmap, _fx_title(title), cb_label,
                              levels=levels,
                              wv_background=wv_background, plot_vort_max=plot_vort_max,
                              file_tag=(file_tag or f"atl_{variable}") + _fhr_tag(),
                              run_date=_stamp_date() if VALID_DT is not None else None)


def run_wind300():
    """300 hPa jet with the dual-level (500 hPa temp) jet-axis tracing, mirroring
    your CONUS run_wind300 but titled for GFS/Atlantic."""
    logging.info("Atlantic 300 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000, ATL_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ATL_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 30000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — Atlantic: 300-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 200), temp_500=temp_500)
    if buf:
        fn = f"atl_wind_speed{_fhr_tag()}_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind200():
    """200 hPa jet — the level where the subtropical jet core peaks. Same
    dual-level (500 hPa temp) axis tracing as run_wind300, one level up."""
    logging.info("Atlantic 200 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(20000, ATL_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ATL_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 20000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — Atlantic: 200-hPa Jet Stream, Streaks & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 230), temp_500=temp_500)
    if buf:
        fn = f"atl_wind_speed{_fhr_tag()}_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind500():
    _pipe(50000, 'wind_speed', 'YlOrBr',
          'GFS Analysis — Atlantic: 500-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 181, 10))


def run_temp500():
    _pipe(50000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Atlantic: 500-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-54, 7, 3))


def run_temp700():
    _pipe(70000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Atlantic: 700-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-33, 22, 3))


def run_temp850():
    _pipe(85000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Atlantic: 850-hPa Temperature and Heights',
          'Temperature (°C)', np.arange(-27, 31, 3))


def run_vort500():
    _pipe(50000, 'vorticity', 'seismic',
          'GFS Analysis — Atlantic: 500-hPa Relative Vorticity and Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41), plot_vort_max=True)


def run_500wv():
    """500 hPa vorticity over REAL satellite Ch 9 water vapor (GOES-East +
    Meteosat-0° composite, single-bird GOES-East fallback, RH-sim last).

    Border colors: red-over-black-halo geography on WV charts is applied by the
    ENGINE for every region's WV product (see run_upper_air_pipeline) -- the
    cyan glass theme stays on all other Atlantic products."""
    _pipe(50000, 'vorticity', 'RdBu_r',
          'GFS 500mb Analysis — Atlantic: Satellite WV / Heights / Vort Max',
          'Vorticity (10⁻⁵ s⁻¹)', np.linspace(-25, 25, 51),
          wv_background=True, plot_vort_max=True, file_tag='atl_vorticity_wv')


def run_rh925():
    _pipe(92500, 'relative_humidity', 'BuGn',
          'GFS Analysis — Atlantic: 925-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh850():
    _pipe(85000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Atlantic: 850-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh700():
    _pipe(70000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Atlantic: 700-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh500():
    _pipe(50000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Atlantic: 500-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh300():
    _pipe(30000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Atlantic: 300-hPa Relative Humidity and Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_fronto700():
    _pipe(70000, 'frontogenesis', 'RdBu_r',
          'GFS Analysis — Atlantic: 700-hPa Frontogenesis and Heights',
          'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))


def run_wind850():
    _pipe(85000, 'wind_speed', 'GnBu',
          'GFS Analysis — Atlantic: 850-hPa Wind Speeds and Heights',
          'Wind Speed (knots)', np.arange(20, 141, 10))


def run_dew850():
    _pipe(85000, 'dewpoint', 'BuGn',
          'GFS Analysis — Atlantic: 850-hPa Dewpoint and Heights',
          'Dewpoint (°C)', np.arange(-40, 31, 2))


def run_mAdv850():
    _pipe(85000, 'moisture_advection', 'BrBG',
          'GFS Analysis — Atlantic: 850-hPa Moisture Advection and Heights',
          'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))


def run_tAdv850():
    _pipe(85000, 'temp_advection', 'RdBu_r',
          'GFS Analysis — Atlantic: 850-hPa Temperature Advection and Heights',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_divcon300():
    _pipe(30000, 'divergence', 'RdBu_r',
          'GFS Analysis — Atlantic: 300-hPa Divergence and Heights',
          'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))


# ====================================================================
# 5. ATLANTIC SURFACE ANALYSIS
# ====================================================================
def run_mslp():
    """Atlantic surface analysis: GFS-fed MSLP isobars, temperature fill, and
    10 m wind barbs, in the FROSTBYTE glass theme,
    PLUS the Atlantic-appropriate overlays: live WPC fronts + pressure centers
    and the NHC TWD tropical-wave axes (700 hPa-vorticity cross-checked)."""
    logging.info("Atlantic surface analysis (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ATL_EXTENT)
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
            grid_y, grid_x, g_temp, g_dp, g_p, extent=ATL_EXTENT)

    # Band under the map for the surface key (wm.key_plate) -- the strip the
    # CONUS plate reserves, so every basin reads the same way.
    _fig_size, _map_rect = wm.key_plate(ATL_EXTENT, rect=(0.085, 0.16, 0.855, 0.75),
                                        figsize=(18.0, 11.0))
    fig = plt.figure(figsize=_fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(ATL_EXTENT, crs=ccrs.PlateCarree())

    # Base geography: shared 10m dotted-boundary theme, forced black (reads best
    # over the temperature fill) though the region theme is otherwise cyan.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=ATL_EXTENT)

    cf_temp = None
    if g_temp is not None:
        temp_cmap = wm.get_ga_temp_cmap()
        temp_levels = np.arange(-40, 121, 2.0)
        cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=temp_levels, cmap=temp_cmap,
                              norm=mcolors.Normalize(vmin=-40.0, vmax=120.0),
                              transform=ccrs.PlateCarree(), extend='both', alpha=0.85, zorder=1.5)

    if g_p is not None:
        # Tropical + midlatitude Atlantic MSLP spans a wide band; 4 mb isobars
        # keep hurricanes and continental highs legible without crowding.
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(944, 1044, 4), fmt='%d mb')
        # The WPC pressure-centre overlay is CONUS-only and this product
        # deliberately omits it, so the centres come out of the same field
        # the isobars were just drawn from.
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=ATL_EXTENT)

    if g_temp is not None:
        wm.draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap,
                                  mcolors.Normalize(vmin=-40.0, vmax=120.0), interval=5)

    # --- Atlantic-appropriate overlays: WPC fronts + pressure centers ---
    try:
        wm.fetch_and_plot_wpc_fronts(ax, ATL_EXTENT)
    except Exception as e:
        logging.error(f"Live WPC fronts failed: {e}")
    try:
        wm.fetch_and_plot_wpc_pressure_centers(ax, ATL_EXTENT)
    except Exception as e:
        logging.error(f"WPC pressure centers failed: {e}")

    # --- NHC Tropical Weather Discussion wave axes (+ 700 hPa vort check) ---
    try:
        add_tropical_waves(ax, crosscheck_700=True)
    except Exception as e:
        logging.error(f"Tropical waves overlay failed: {e}")

    if g_u is not None and g_v is not None and not wm.stations_carry('barbs'):
        skip = wm.surface_barb_skip(grid_x, ATL_EXTENT)   # twice the thickness chart's count
        wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                               g_u[::skip, ::skip], g_v[::skip, ::skip],
                               transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')

    draw_atl_cities(ax)

    # --- Monsoonal trough / ITCZ axis (opt-in; 850 hPa zonal-wind reversal.
    #     The Atlantic ITCZ is the seedbed the TWD waves ride along, so it reads
    #     naturally alongside the tropical-wave axes already on this chart) ---
    itcz_n = 0
    if DRAW_ITCZ:
        d850 = fetch_gfs_upper(85000)
        if d850 is not None:
            itcz_n = wm.overlay_itcz(ax, ATL_EXTENT, d850['lon'], d850['lat'],
                                     d850['u'], d850['v'])


    # Optional WMO station models (--metar-plots): the METARs are already
    # fetched and assimilated above; this only draws them.
    if wm._METAR_PLOTS:
        try:
            wm.draw_metar_obs(ax)
        except Exception as _me:
            logging.error(f"METAR station models skipped: {_me}")
    # --- Legend (isobars + tropical wave) ---
    # The house isobar swatch at this chart's interval, then every other
    # layer the map carries (wm.surface_layer_keys).
    isobar_line = wm.isobar_key(4)
    tw_line = mlines.Line2D([], [], color='#FFC400', linewidth=3.0, label='Tropical Wave',
                            path_effects=[pe.Stroke(linewidth=5.0, foreground='black'), pe.Normal()])
    surf_handles = [isobar_line, tw_line] + wm.surface_layer_keys(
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
            wm.stamp_metar_temperatures(ax, extent=ATL_EXTENT, obs=_metars,
                                        **_ink)
        wm.stamp_temperatures(ax, grid_x, grid_y, g_temp, extent=ATL_EXTENT, **_ink)

    wm.draw_glass_map_header(
        fig, ("Atlantic Surface Analysis — MSLP, Temperature & Winds (GFS)"
              if FHR <= 0 else
              f"Atlantic Surface F{FHR:03d} Forecast — MSLP, Temperature & Winds (GFS)"),
        run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
        width=_map_rect[2],
        tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # The key goes in the band under the map -- after the header, which is
    # the last thing that can move the map's bottom edge.
    wm.draw_key_band(fig, ax, surf_handles, "Surface Analysis", fontsize=10)

    wm.add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (°F)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR, f"atl_mslp_temp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    # Now the box fills the frame (same ~1.87 aspect as the Pacific adapters),
    # so use the shared side-crop like them instead of the old row-compact that
    # the too-wide 2.6:1 box needed. Saved outside the pipeline -> invoke the hook.
    if callable(wm.POST_SAVE_HOOK):
        try:
            wm.POST_SAVE_HOOK(out_path)
        except Exception as _e:
            logging.warning(f"Side-crop skipped for {os.path.basename(out_path)}: {_e}")
    logging.info(f"✅ Atlantic surface analysis saved: {out_path}")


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
        title=_fx_title('GFS Analysis — Atlantic: MSLP & 1000–500 hPa Thickness'),
        file_tag='atl_thickness' + _fhr_tag(),
        run_date=_stamp_date() if VALID_DT is not None else None)


# ====================================================================
# 6. ENTRY POINT
# ====================================================================
def _run_cape(kind, prod_title):
    """Shared GFS CAPE runner: wm.generate_cape_map with the GFS catalog and
    this region's extent/valid time. SB/MU/ML ride GFS's own layer fields
    (ML = 90-0 mb); NCAPE/DCAPE are computed from the GFS profile stack."""
    logging.info("Atlantic " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_map(kind, catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 Atlantic: ' + prod_title),
                         file_tag=f"atl_" + kind + _fhr_tag(), model_label='GFS')


def run_sbcape(): _run_cape('sbcape', 'SB CAPE & CIN')
def run_mlcape(): _run_cape('mlcape', 'ML CAPE & CIN')
def run_mucape(): _run_cape('mucape', 'MU CAPE & CIN')
def run_ncape(): _run_cape('ncape', 'Normalized CAPE & MUCIN')
def run_dcape(): _run_cape('dcape', 'Downdraft CAPE')
def run_cape3(): _run_cape('cape3', '0-3 km ML CAPE & CIN')


def run_tropo():
    """Tropospheric ducting index off the GFS profile stack (same engine
    as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info("Atlantic tropo pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_tropo_map(catalog=wm.GFS_CATALOG,
                          valid_dt=(valid if VALID_DT is not None else None),
                          title=_fx_title('GFS Analysis — Atlantic: Tropospheric Ducting (VHF/UHF)'),
                          file_tag="atl_tropo" + _fhr_tag(), model_label='GFS')


def run_muli():
    """MU Lifted Index + 850/500 mb winds off the GFS profile stack (same
    engine as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info("Atlantic muli pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_muli_map(catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 Atlantic: MU Lifted Index & 850/500 mb Winds'),
                         file_tag="atl_muli" + _fhr_tag(), model_label='GFS')

def _run_comp(kind, prod_title):
    """Shared GFS composite runner (SCP / sig-tornado) via
    wm.generate_composite_map — hemisphere-aware, so SH domains read
    'RM' as the dynamically dominant (cyclonic) mover."""
    logging.info("Atlantic " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_composite_map(kind, catalog=wm.GFS_CATALOG,
                              valid_dt=(valid if VALID_DT is not None else None),
                              title=_fx_title('GFS Analysis \u2014 Atlantic: ' + prod_title),
                              file_tag="atl_" + kind + _fhr_tag(), model_label='GFS')


def run_scp(): _run_comp('scp', 'Supercell Composite (RM)')
def run_scplm(): _run_comp('scplm', 'Supercell Composite (LM)')
def run_sigtor(): _run_comp('sigtor', 'Significant Tornado (Eff. Layer)')
def run_sigtorf(): _run_comp('sigtorf', 'Significant Tornado (Fixed Layer)')


def _run_capeshear(kind, prod_title):
    """CAPE + effective-shear combo via wm.generate_cape_shear_map (same
    catalog/extent conventions as _run_comp)."""
    logging.info("Atlantic " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_shear_map(kind, catalog=wm.GFS_CATALOG,
                               valid_dt=(valid if VALID_DT is not None else None),
                               title=_fx_title('GFS Analysis \u2014 Atlantic: ' + prod_title),
                               file_tag="atl_" + kind + _fhr_tag(), model_label='GFS')


def run_mueshear(): _run_capeshear('mueshear', 'MUCAPE & Effective Bulk Shear')
def run_mleshear(): _run_capeshear('mleshear', 'ML CAPE & Effective Bulk Shear')
def run_sbshear(): _run_capeshear('sbshear', 'SBCAPE & Sfc-6 km Bulk Shear')


def run_surfrh():
    """Atlantic surface 2 m RH — RH fill (from GFS 2 m T + Td) with MSLP isobars
    and 10 m barbs, matching the Atlantic isobaric RH charts. Forecast-aware
    (--fhr flips the title to 'F0xx Forecast' and stamps the valid time)."""
    logging.info("Atlantic surface RH (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ATL_EXTENT)
    if g_temp is None:
        logging.error("No GFS surface data; aborting surface RH map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ATL_EXTENT)

    title = ("Atlantic Surface Analysis — 2 m Relative Humidity (GFS)" if FHR <= 0
             else f"Atlantic Surface F{FHR:03d} Forecast — 2 m Relative Humidity (GFS)")
    buf = wm.render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                               run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"atl_surfrh{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_surfdew():
    """Atlantic surface 2 m dewpoint — Td fill (GFS 2 m dewpoint) with MSLP
    isobars and 10 m barbs, matching the Atlantic surface RH chart. Forecast-aware."""
    logging.info("Atlantic surface dewpoint (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ATL_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting surface dewpoint map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ATL_EXTENT)
    title = ("Atlantic Surface Analysis — 2 m Dewpoint (GFS)" if FHR <= 0
             else f"Atlantic Surface F{FHR:03d} Forecast — 2 m Dewpoint (GFS)")
    buf = wm.render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"atl_surfdew{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_apptemp():
    """Wind chill / heat index: this engine's own surface fields (2 m T, Td,
    10 m wind) through wm.apparent_temperature_f, on the surface dewpoint
    chart's scaffolding. Forecast-aware."""
    logging.info("Atlantic wind chill / heat index (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ATL_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting wind chill / heat index map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ATL_EXTENT)
    title = ("Atlantic Surface Analysis — Wind Chill / Heat Index (GFS)" if FHR <= 0
             else f"Atlantic Surface F{FHR:03d} Forecast — Wind Chill / Heat Index (GFS)")
    buf = wm.render_apparent_temp(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"atl_apptemp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_pwat():
    """GFS total precipitable water over the Atlantic (analysis at FHR 0,
    the forecast valid time otherwise), rendered with the CONUS PWAT styling
    via the shared wm.render_pwat_chart."""
    logging.info("Atlantic PWAT pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    data = wm.fetch_gfs_pwat(ATL_EXTENT, valid_dt=(valid if VALID_DT is not None else None),
                             buffer=1.0)
    if not data:
        return
    wm.render_pwat_chart(data['lon'], data['lat'], data['pwat'],
                         _fx_title('GFS Analysis \u2014 Atlantic: Precipitable Water'),
                         valid, f"atl_pwat{_fhr_tag()}",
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
fb_products_extra.register(COMMANDS, _pipe, 'GFS Analysis — Atlantic: ')


def main(argv=None):
    global FHR, VALID_DT, DRAW_ITCZ
    parser = argparse.ArgumentParser(description="FROSTBYTE Atlantic Map Generator")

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
    common.add_argument('--itcz', action='store_true',
                        help="overlay the monsoonal trough / ITCZ axis on the "
                             "surface (mslp) chart: an objective 850 hPa zonal-"
                             "wind reversal, drawn in the WMO double-dash symbol")

    sub = parser.add_subparsers(dest='command', required=True, help='Map type target')
    for name, help_text in [
        ('mslp', 'Surface MSLP / temperature / winds (GFS) + WPC + TWD waves'),
        ('surfrh', 'Surface 2 m relative humidity (GFS)'),
        ('surfdew', 'Surface 2 m dewpoint (GFS)'),
        ('apptemp', 'Wind chill / heat index (GFS)'),
        ('wind300', '300 hPa wind + jet axes'),
        ('wind200', '200 hPa wind + jet axes'),
        ('wind500', '500 hPa wind speed'),
        ('temp500', '500 hPa temperature'),
        ('temp700', '700 hPa temperature'),
        ('temp850', '850 hPa temperature'),
        ('500wv', '500mb vorticity over real GOES-East WV'),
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

    # Point the engine at the Atlantic before any pipeline runs.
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
            wm.OUTPUT_DIR, f"anim_atl_{args.command}")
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
