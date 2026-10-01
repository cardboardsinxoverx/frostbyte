#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Middle East Analysis Maps
=====================================
A *regional adapter* for your CONUS ``weather_maps.py``. It reproduces the same
upper-air (300/500/700/850 hPa) and surface (MSLP / T / Td / wind) analysis
charts — with identical FROSTBYTE glass theming — but over a Middle East box
(22E-68E, 8N-44N), driven by global GFS data.

WHY AN ADAPTER (not a fork)
---------------------------
Your CONUS charts are built on RAP / HRRR / RTMA, which only exist over CONUS,
plus a few CONUS-only overlays (US interstates, WPC fronts & pressure centers,
GOES-East water vapor). None of those cover the Middle East. Instead of
duplicating 2,500 lines that would drift out of sync, this module imports
``weather_maps.py`` unchanged and swaps ONLY:

  * region      : EXTENT is mutated in place to the Middle East box —
                  Aegean/Egypt west edge, all of Turkey, the Levant, the
                  Arabian Peninsula, Iraq, Iran, the Caucasus/S. Caspian, and
                  east to western Pakistan (Karachi) / Herat.
  * upper air   : RAP  -> GFS 0.25 deg  (same THREDDS/siphon path; the GFS
                  isobaric variable names are identical to RAP's, so your entire
                  Delaunay blend + plotting core runs untouched).
  * surface     : HRRR/RAP/RTMA -> GFS surface fields.
  * water vapor : GOES-East -> real Meteosat IODC 6.2µm WV (SEVIRI WV_062 via
                  sat.py's EUMETSAT Data Store fetch, Planck-calibrated) at
                  analysis time, with the RH-simulated WV as the forecast-hour /
                  fetch-failure fallback. See fetch_meteosat_wv. The engine's
                  GOES East+West composite path is disabled outright (no GOES
                  bird sees this basin).
  * overlays    : US interstates + WPC fronts/pressure centers are disabled;
                  US city labels -> your MIDEAST_LOCATIONS list.

Everything else — colormaps, isobars, isotherms, jet streaks/axes, shortwave
axes, the glass header/tray/colorbar, filenames — is inherited verbatim. This
follows the same structure as the WPac / EU / AU adapters: region EXTENT mutated
in place, GFS fetchers shape-compatible with the RAP fetchers, GFS-only, and
full forecast-hour (--fhr) + animation (--animate) support off the latest GFS
run.

SATELLITE NOTE (Meteosat IODC)
------------------------------
The Indian Ocean Data Coverage service has been at 45.5°E since June 2022
(Meteosat-9 took over from Meteosat-8, which sat at 41.5°E — the value sat.py's
standalone SEVIRI plots still use). fetch_meteosat_wv probes the delivered
netCDF for the true sub-satellite longitude and only falls back to the
IODC_SUBLON_DEFAULT constant below when the file doesn't say. If coastline
registration ever looks shifted E-W on the 500wv product, that constant is the
knob. EUMETSAT 403s Data Store downloads of <1 h-old imagery when the NRT
licence entitlement hiccups (see sat.py fetch_seviri) — every failure mode
here degrades to the RH-simulated WV instead of aborting the map.

USAGE
-----
    python mideast_weather_maps.py wind200      # 200 hPa jet + axes (STJ level)
    python mideast_weather_maps.py wind300      # 300 hPa jet + axes
    python mideast_weather_maps.py wind500
    python mideast_weather_maps.py vort500
    python mideast_weather_maps.py 500wv        # 500 vort over real Meteosat WV
    python mideast_weather_maps.py rh700
    python mideast_weather_maps.py fronto700
    python mideast_weather_maps.py wind850
    python mideast_weather_maps.py dew850
    python mideast_weather_maps.py mAdv850
    python mideast_weather_maps.py tAdv850
    python mideast_weather_maps.py divcon300
    python mideast_weather_maps.py mslp         # surface analysis
    python mideast_weather_maps.py dust         # dust / shamal potential
    python mideast_weather_maps.py all          # every product above

    # forecasts off the latest GFS run (GFS-only, F000-F384):
    python mideast_weather_maps.py vort500 --fhr 96
    python mideast_weather_maps.py mslp --fhr 0-72/6 --animate --fps 8

Outputs land in the same ``output/`` folder your CONUS script uses, tagged
``me_`` so they don't collide with the CONUS PNGs (the AU adapter's Melbourne
domain writes ``au_ME_*``, so there's no clash there either).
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
from fb_legend import attach_legend   # single-draw legend attach
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# ====================================================================
# 1. MIDDLE EAST REGION CONFIG
# ====================================================================
# [W, E, S, N] in degrees_east / north. Aegean & Egypt to western Pakistan,
# Gulf of Aden / Horn approaches up to all of Turkey, the Caucasus and the
# southern Caspian. Everything sits within ~35° of the IODC sub-point (45.5E),
# so the Meteosat WV viewing geometry is excellent across the whole box.
ME_EXTENT = [22.0, 68.0, 8.0, 44.0]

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


# City labels for the Middle East. Kept self-contained (no external gazetteer
# import); curated for spacing at this ~46°-wide map scale, which is why some
# close capital pairs (Amman next to Jerusalem, Abu Dhabi next to Dubai,
# Manama between Doha and Kuwait) are represented by a single label.
MIDEAST_LOCATIONS = [
    {"name": "Athens",      "lat": 37.98, "lon": 23.73},
    {"name": "Istanbul",    "lat": 41.01, "lon": 28.98},
    {"name": "Ankara",      "lat": 39.93, "lon": 32.86},
    {"name": "Adana",       "lat": 37.00, "lon": 35.32},
    {"name": "Nicosia",     "lat": 35.19, "lon": 33.38},
    {"name": "Beirut",      "lat": 33.89, "lon": 35.50},
    {"name": "Jerusalem",   "lat": 31.77, "lon": 35.22},
    {"name": "Cairo",       "lat": 30.04, "lon": 31.24},
    {"name": "Khartoum",    "lat": 15.50, "lon": 32.56},
    {"name": "Djibouti",    "lat": 11.59, "lon": 43.15},
    {"name": "Mosul",       "lat": 36.34, "lon": 43.13},
    {"name": "Baghdad",     "lat": 33.34, "lon": 44.40},
    {"name": "Kuwait City", "lat": 29.38, "lon": 47.99},
    {"name": "Riyadh",      "lat": 24.71, "lon": 46.68},
    {"name": "Jeddah",      "lat": 21.49, "lon": 39.19},
    {"name": "Sana'a",      "lat": 15.35, "lon": 44.21},
    {"name": "Salalah",     "lat": 17.02, "lon": 54.09},
    {"name": "Doha",        "lat": 25.29, "lon": 51.53},
    {"name": "Dubai",       "lat": 25.20, "lon": 55.27},
    {"name": "Muscat",      "lat": 23.59, "lon": 58.41},
    {"name": "Tabriz",      "lat": 38.08, "lon": 46.29},
    {"name": "Tehran",      "lat": 35.69, "lon": 51.39},
    {"name": "Shiraz",      "lat": 29.60, "lon": 52.53},
    {"name": "Mashhad",     "lat": 36.30, "lon": 59.61},
    {"name": "Tbilisi",     "lat": 41.72, "lon": 44.79},
    {"name": "Baku",        "lat": 40.41, "lon": 49.87},
    {"name": "Herat",       "lat": 34.35, "lon": 62.20},
    {"name": "Karachi",     "lat": 24.86, "lon": 67.01},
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
    """Buffered fetch box clamped to the Middle East sector. The box is entirely
    east of the prime meridian, so no negative-longitude handling is needed on
    the NCSS request side."""
    north = min(60.0, extent[3] + buf)
    south = max(-10.0, extent[2] - buf)
    west = max(0.0, extent[0] - buf)
    east = min(90.0, extent[1] + buf)
    return north, south, west, east


def fetch_gfs_upper(level):
    """GFS 0.25 deg isobaric fetch, returning the SAME dict your
    ``blend_upper_air_models`` expects from ``fetch_upper_air_model``. GFS shares
    RAP's isobaric variable names, so the only real work is the Middle East
    lon/lat box and promoting the 1-D GFS axes to a 2-D mesh."""
    logging.info(f"Fetching GFS 0.25deg isobaric data for {level} Pa (Middle East"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    try:
        north, south, west, east = _clamped_box(ME_EXTENT)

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
    Middle East surface chart matches the upper-air charts for smoothing and
    barb density. Returns (grid_y, grid_x, temp_F, dewpoint_F, u_kt, v_kt,
    mslp_hPa), mirroring ``blend_surface_models``."""
    logging.info("Fetching GFS 0.25deg surface fields (Middle East)...")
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
        # Defensive: the display mesh below is -180..180 style. This box is all
        # 22-68E so it's normally a no-op, but if the server ever hands back
        # 0-360 longitudes west of Greenwich this keeps the regrid overlapping.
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


# ====================================================================
# 2b. METEOSAT IODC WATER VAPOR  (real-satellite 500wv background)
# ====================================================================
# IODC sub-satellite longitude since June 2022 (Meteosat-9, and whichever MSG
# bird EUMETSAT rotates into the slot after it). 41.5E was retired with
# Meteosat-8. Used only when the delivered netCDF doesn't state its own
# sub-longitude — see _seviri_sublon.
IODC_SUBLON_DEFAULT = 45.5
_SEV_HALF_M = 5568748.2757          # SEVIRI full-disk half-width in metres
_MSG_H = 35785831.0                 # MSG perspective point height (m)
_MSG_A, _MSG_B = 6378169.0, 6356583.8   # MSG navigation ellipsoid


def _seviri_sublon(ds, default=IODC_SUBLON_DEFAULT):
    """Best-effort read of the sub-satellite longitude from a Data Tailor SEVIRI
    netCDF: any variable carrying a geostationary grid mapping first, then a
    handful of conventional global-attribute names. Values are sanity-checked
    to the IODC neighbourhood (35-60E) so a stray 0.0 from a mis-tagged file
    can't drag the disk to the prime meridian. Falls back to `default`."""
    keys = ('longitude_of_projection_origin', 'sub_satellite_longitude',
            'longitude_of_SSP', 'ssp_longitude', 'nominal_longitude',
            'sub_longitude')
    candidates = []
    try:
        for v in list(getattr(ds, 'data_vars', {})) + list(getattr(ds, 'coords', {})):
            attrs = getattr(ds[v], 'attrs', {}) or {}
            if str(attrs.get('grid_mapping_name', '')) == 'geostationary':
                for k in keys:
                    if k in attrs:
                        candidates.append(attrs[k])
            elif 'longitude_of_projection_origin' in attrs:
                candidates.append(attrs['longitude_of_projection_origin'])
        for k in keys:
            if k in (getattr(ds, 'attrs', {}) or {}):
                candidates.append(ds.attrs[k])
    except Exception:
        pass
    for c in candidates:
        try:
            val = float(np.asarray(c).ravel()[0])
        except (TypeError, ValueError, IndexError):
            continue
        if 35.0 <= val <= 60.0:
            logging.info(f"Meteosat IODC sub-longitude from file metadata: {val:.2f}E")
            return val
    logging.info(f"Meteosat IODC sub-longitude not in file metadata; "
                 f"assuming {default:.1f}E.")
    return default


def _seviri_to_cf_dataset(arr_degC, x_m, y_m, sublon, valid_dt=None):
    """Wrap a Planck-calibrated SEVIRI array (°C) + geostationary metre coords as
    the CF-tagged, metpy-parsed (ds, var) pair ``generate_upper_air_map``
    consumes for its true-satellite WV branch — the Meteosat twin of sat.py's
    ``isatss_to_dataarray`` (which hard-codes Himawari's 140.7E). The y coords
    are passed through AS DELIVERED: the Data Tailor netCDF is SEVIRI native
    scan order (row 0 = SOUTH, y ascending), and the engine picks imshow's
    origin from the y direction, so no flip is needed here. x/y units are 'm',
    which also tells the engine to skip its radians->metres rescale."""
    import xarray as xr
    da = xr.DataArray(np.asarray(arr_degC, dtype='float32'), dims=('y', 'x'),
                      coords={'y': np.asarray(y_m, dtype='float64'),
                              'x': np.asarray(x_m, dtype='float64')}, name='CMI')
    da.attrs['units'] = 'degC'
    da.attrs['grid_mapping'] = 'goes_imager_projection'
    da['x'].attrs.update(units='m', standard_name='projection_x_coordinate')
    da['y'].attrs.update(units='m', standard_name='projection_y_coordinate')
    proj = xr.DataArray(0).astype('int32')
    proj.attrs.update(grid_mapping_name='geostationary',
                      longitude_of_projection_origin=float(sublon),
                      latitude_of_projection_origin=0.0,
                      semi_major_axis=_MSG_A, semi_minor_axis=_MSG_B,
                      perspective_point_height=_MSG_H, sweep_angle_axis='y')
    ds = xr.Dataset({'CMI': da, 'goes_imager_projection': proj})
    if valid_dt is not None:
        ds.attrs['time_coverage_start'] = valid_dt.strftime('%Y-%m-%dT%H:%M:%S')
    ds = ds.metpy.parse_cf()
    return ds, ds['CMI'].metpy.quantify()


def fetch_meteosat_wv():
    """Real Meteosat IODC water vapor (SEVIRI WV_062, 6.2 µm) for the 500wv
    background — the Middle East twin of the WPac adapter's fetch_himawari_wv.

    Drop-in replacement for the CONUS engine's ``fetch_goes_ch9``: returns the
    same ``(sat_ds, sat_var)`` contract ``generate_upper_air_map`` consumes — a
    CF-tagged, metpy-parsed dataset whose CMI DataArray carries the
    geostationary CRS (IODC sub-lon, sweep y) and brightness temperatures in °C.
    The pixels come from sat.py's ``fetch_seviri`` (EUMETSAT Data Store + Data
    Tailor, is_iodc=True), which serves RADIANCE with a bogus units='K' stamp —
    so the Planck conversion below triggers on magnitude, never on units
    (fetch_seviri's own 15-min slot cache keeps repeat renders from re-running
    Data Tailor jobs).

    Only fired at analysis time (FHR == 0): the imagery is *observed now*, so
    pairing it with a forecast-hour vorticity field would be misleading. At
    FHR > 0 we return ``(None, None)`` and the engine falls back to its
    RH-simulated WV, keeping forecast maps self-consistent. Any fetch failure —
    missing eumdac/EUMETSAT keys, the Data Store NRT licence-gate 403, an
    empty catalog slot — also degrades to that fallback rather than aborting
    the map."""
    wm._EUMETSAT_IN_FRAME = False    # cleared until EUMETSAT pixels really land
    if FHR > 0 or wm.FORECAST_F000:
        logging.info("500wv at F%03d: using RH-simulated WV (Meteosat is "
                     "observed-only, not valid at forecast hours).", FHR)
        return None, None
    try:
        import sat
    except Exception as e:
        logging.warning("Could not import sat.py for Meteosat WV (%s); "
                        "falling back to RH-simulated WV.", e)
        return None, None
    try:
        # SEVIRI has no 6.9 um: the mid chart has always drawn WV_062, the
        # lower-band chart (500wvlo) draws WV_073.
        chan = wm.wv_seviri_channel()
        logging.info("Fetching real Meteosat IODC WV (SEVIRI %s) for "
                     "the Middle East background overlay...", chan)
        # Same slot arithmetic as sat.py's EUMETSAT dispatcher: EUMETSAT posts
        # with latency, so target the 15-min repeat cycle ~65 min ago.
        # fetch_seviri itself searches a (slot-25min, slot+5min) window.
        safe_time = datetime.now(timezone.utc) - timedelta(minutes=65)
        slot = safe_time.replace(minute=(safe_time.minute // 15) * 15,
                                 second=0, microsecond=0)
        try:
            ds, var, valid = sat.fetch_seviri(slot, chan, is_iodc=True)
        except RuntimeError as e:
            # One retry a slot earlier ONLY for an empty catalog window
            # (publication lag). A 403 is already handled INSIDE fetch_seviri
            # (NRT licence gate → aged-slot fallback); if one still surfaces
            # here, another attempt won't fare better.
            if 'No EUMETSAT SEVIRI products found' in str(e):
                logging.warning("No IODC product in the newest slot; trying "
                                "one repeat cycle earlier...")
                ds, var, valid = sat.fetch_seviri(slot - timedelta(minutes=15),
                                                  chan, is_iodc=True)
            else:
                raise

        arr = np.asarray(var.values, dtype='float64').squeeze()
        if arr.ndim != 2:
            raise ValueError(f"Unexpected SEVIRI array shape {arr.shape}")

        # Full-res coords BEFORE decimation so the [::2] strides stay aligned.
        # The Data Tailor netCDF encodes native scan order (row 0 = SOUTH,
        # y ascending); synthesize the same orientation if coords are missing.
        ny0, nx0 = arr.shape
        if ('x' in ds.coords and 'y' in ds.coords
                and ds['x'].values.size == nx0 and ds['y'].values.size == ny0):
            x_full = np.asarray(ds['x'].values, dtype='float64')
            y_full = np.asarray(ds['y'].values, dtype='float64')
        else:
            x_full = np.linspace(-_SEV_HALF_M, _SEV_HALF_M, nx0)
            y_full = np.linspace(-_SEV_HALF_M, _SEV_HALF_M, ny0)  # row 0 = south

        # 3712^2 at 3 km native; halve to ~6 km — comfortably above the engine's
        # regrid_shape=2000 output and 4x less Planck work/memory.
        arr = arr[::2, ::2]
        x_m = x_full[::2][:arr.shape[1]]
        y_m = y_full[::2][:arr.shape[0]]

        # Radiance -> brightness temperature (°C) with the same SEVIRI
        # Planck constants sat.py uses. Magnitude-triggered: fetch_seviri stamps
        # units='K' onto radiance when units are missing, so trusting units
        # would skip the calibration and hand the map ~-196°C fields.
        if np.nanmax(arr) < 200:
            c1, c2 = 1.19104e-5, 1.43877
            nu, a, b = sat.SEVIRI_PLANCK[chan]
            arr_safe = np.where(arr <= 0.01, np.nan, arr)
            tb_k = ((c2 * nu) / np.log((c1 * nu ** 3) / arr_safe + 1) - b) / a
            arr_c = tb_k - 273.15
        else:
            arr_c = arr - 273.15                   # already Kelvin
        arr_c = np.where(np.isfinite(arr_c) & (arr_c > -140.0) & (arr_c < 60.0),
                         arr_c, np.nan)            # mask space/fill pixels

        sublon = _seviri_sublon(ds)
        try:
            ds.close()
        except Exception:
            pass

        sat_ds, sat_var = _seviri_to_cf_dataset(arr_c, x_m, y_m, sublon, valid)
        logging.info("✅ Meteosat IODC WV fetched (@ %s, sub-lon %.1fE).",
                     valid.strftime('%Y-%m-%d %H%MZ'), sublon)
        # EUMETSAT pixels are going on the map -> engine draws the para. 6 credit.
        wm._EUMETSAT_IN_FRAME = True
        wm.fb_banner.note_source(f'METEOSAT IODC {chan}')
        return sat_ds, sat_var
    except Exception as e:
        logging.warning("Meteosat WV fetch failed (%s); falling back to "
                        "RH-simulated WV.", e)
        return None, None


def _no_composite(*args, **kwargs):
    """Replaces the engine's fetch_composite_wv: the GOES East+West CONUS
    composite cannot see this basin, so don't spend a subprocess discovering
    that — returning None sends run_upper_air_pipeline straight to the patched
    fetch_goes_ch9 (Meteosat), exactly like the single-bird CONUS fallback."""
    return None


# ====================================================================
# 3. REGIONAL OVERLAY OVERRIDES
# ====================================================================
def draw_mideast_cities(ax):
    """Middle East city labels in FrostByte cyan with a black outline (dot +
    text), so they stay legible over the bright 300-mb wind fill."""
    # Dots register before any label so a label can't land on a
    # neighbouring city's dot (see wm.register_label_anchors).
    wm.register_label_anchors((c['lon'], c['lat']) for c in MIDEAST_LOCATIONS)
    for c in MIDEAST_LOCATIONS:
        lon, lat = c['lon'], c['lat']
        if not (ME_EXTENT[0] <= lon <= ME_EXTENT[1] and
                ME_EXTENT[2] <= lat <= ME_EXTENT[3]):
            continue
        ax.plot(lon, lat, marker='o', color=wm.GLASS_ACCENT, markeredgecolor='black',
                markersize=5, transform=ccrs.PlateCarree(), zorder=wm.Z_CITY_DOT)
        wm.place_city_label(ax, lon, lat, c['name'], ME_EXTENT)


def _no_op(*args, **kwargs):
    """Silently skip a CONUS-only overlay (interstates, WPC fronts, etc.)."""
    return None


def _crop_sides(path, **kw):
    """Trim the dark figure-background bands from the LEFT and RIGHT of a saved
    PNG. The Mideast box (aspect ~1.28) is far squarer than the shared 18x11
    figure, so cartopy's equal-aspect shrink centres the map and leaves wide
    background margins on both sides.

    Delegates to the shared `wm._crop_sides`. This adapter used to carry its own
    copy that dropped only columns matching the top-left corner pixel, which the
    anti-tamper textured background (fb_watermark's gradient + grain + microtext)
    silently defeated — no two columns match, so every Mideast product shipped
    with its bands intact. The shared version keys on DRAWN CONTENT instead, and
    carries the georeference re-map the local copy never had."""
    wm._crop_sides(path, **kw)


def draw_shortwave_axes_mideast(ax, grid_x, grid_y, u, v, hgt, level, variable,
                                # --- Westerly wave belt / jet coupling ---
                                u_min_ms=0.0, min_jet_wind=25.0, jet_search_deg=6.0,
                                # --- Wave significance (meridional-wind flank amplitude) ---
                                v_amp_min_ms=5.0, amp_search_deg=6.0,
                                # --- Spatial guards ---
                                edge_margin_deg=2.5, subtropical_lat_floor_deg=20.0,
                                row_step_deg=0.5, link_lon_tol_deg=3.0, link_gap_deg=2.0,
                                min_axis_span_deg=4.0,
                                # --- Closed-low / TC exclusion ---
                                tc_scale_deg=5.0, tc_vort_core_deg=2.0, tc_vort_thresh=8.0,
                                tc_exclusion_radius_deg=8.0,
                                # --- Smoothing ---
                                v_smooth_sigma=2.5, hgt_smooth_sigma=2.0):
    """Middle East shortwave Trough & Ridge axes via the v = 0 (zero meridional
    wind) method — the standard objective technique, and what this engine's
    header always intended ("Orthogonal Kinematics, v=0 method").

    A v = 0 line is a TROUGH where the meridional wind swings negative -> positive
    from west to east (dv/dx > 0) and a RIDGE where it swings positive -> negative
    (dv/dx < 0). Classifying by the sign of dv/dx structurally guarantees that
    troughs and ridges ALTERNATE, and that a ridge is never drawn inside a trough
    (or vice versa). Because the axes come from EACH level's own wind field, the
    westward tilt with height is honoured automatically wherever GFS resolves it.

    Regional tuning: the subtropical floor sits at 20N — low enough to catch
    winter shortwaves digging along the subtropical jet over northern Arabia /
    the Gulf, high enough to ignore Red Sea trough / monsoon-trough wiggles that
    aren't westerly waves. The closed-low exclusion is kept from the WPac
    version because it earns its keep here twice: winter cut-off lows over the
    eastern Med / Turkey, AND Arabian Sea tropical cyclones that ride into the
    Gulf of Aden / Gulf of Oman corner of the box (a v = 0 line runs straight
    through every closed centre). Returns (trough_count, ridge_count).
    """
    from scipy.ndimage import maximum_filter, minimum_filter, distance_transform_edt
    import matplotlib.lines as mlines

    print("\n" + "=" * 50)
    print(" 🌀 MIDEAST SHORTWAVE AXES (v = 0 meridional-wind method)")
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

    # --- Closed-low / TC exclusion (a v=0 line runs through every closed centre) ---
    # A TC/cutoff is a CLOSED height low (its own minimum over ~tc_scale_deg) whose
    # OWN core (within a small ~tc_vort_core_deg radius) is strongly CYCLONIC.
    # Using a SMALL vorticity window — not the wide closed-low window — stops a
    # distant positive-vorticity patch, a NaN grid edge, or a terrain-induced
    # anticyclonic 'low' (the Zagros/Anatolian plateaus produce those) from being
    # mislabelled a cyclone.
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
    """Point the CONUS engine at the Middle East box and global data sources.

    NOTE: EXTENT is *mutated in place* rather than reassigned. Several places in
    weather_maps.py read the module global EXTENT, but ``add_map_glass_tray``
    also captured the original list object as a default argument at import time.
    Mutating the same list updates both the global reads and that captured
    default, so the glass tray/header stay aligned to the Mideast aspect ratio."""
    # Start from the engine as it shipped, not from whatever region ran last
    # in this process. The map window renders every tab in-process, so a
    # session goes Atlantic -> CONUS -> Hawaii through this one weather_maps
    # module, and each adapter only ever set the hooks IT cares about -- so an
    # overlay or a color the previous region changed and this one does not
    # mention used to survive into this chart. See weather_maps.reset_engine.
    wm.reset_engine()

    wm.EXTENT[:] = ME_EXTENT

    # Major-highway overlay (the international equivalent of US Interstates),
    # drawn through wm._draw_geo_features for every Mideast product.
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

    # No GOES bird sees this basin: kill the GOES East+West composite outright
    # (don't waste its subprocess) and route the single-bird fetch to real
    # Meteosat IODC 6.2µm WV at analysis time. Forecast hours / fetch failures
    # degrade to the engine's RH-simulated WV. See fetch_meteosat_wv.
    wm.fetch_composite_wv = _no_composite
    wm.fetch_goes_ch9 = fetch_meteosat_wv

    # Trim the wide dark side-margins the square Mideast box leaves on every
    # product written by the shared upper-air pipeline (wind500/vort500/500wv/
    # rh700/…). The two adapter-rendered maps (mslp, dust) and the two direct
    # writers (wind300/wind200) call _crop_sides themselves.
    wm.POST_SAVE_HOOK = _crop_sides

    # Drop CONUS-only vector overlays; swap in Middle East city labels.
    wm.draw_interstates_from_shapefile = _no_op
    wm.draw_major_cities = draw_mideast_cities

    # Shortwave axes: the engine's height-curvature spine method (2026-07
    # rewrite) supersedes the v=0 port this module carried — cutoff lows now
    # ANCHOR axes instead of suppressing them, so the old TC-suppression
    # rationale no longer applies. The one regional knob still needed is
    # keeping seeds out of the monsoon/Red Sea trough belt south of 20N.
    # draw_shortwave_axes_mideast above is retained as reference only.
    import functools
    wm.draw_shortwave_axes = functools.partial(wm.draw_shortwave_axes,
                                               min_seed_lat=20.0)


# ====================================================================
# 4. MIDDLE EAST PIPELINE RUNNERS
# ====================================================================
def _pipe(level, variable, cmap, title, cb_label, levels=None,
          wv_background=False, plot_vort_max=False, file_tag=None):
    """Thin wrapper over wm.run_upper_air_pipeline with a Mideast file tag.
    Forecast-aware: at FHR > 0 the title flips to 'F0xx Forecast', the file
    tag gains '_f0xx', and the header/filename stamp the forecast VALID time."""
    wm.run_upper_air_pipeline(level, variable, cmap, _fx_title(title), cb_label,
                              levels=levels,
                              wv_background=wv_background, plot_vort_max=plot_vort_max,
                              file_tag=(file_tag or f"me_{variable}") + _fhr_tag(),
                              run_date=_stamp_date() if VALID_DT is not None else None)


def run_wind300():
    """300 hPa jet with the dual-level (500 hPa temp) jet-axis tracing, mirroring
    your CONUS run_wind300 but titled for GFS/Mideast. The winter subtropical
    jet across northern Arabia / the Gulf is often the planet's strongest, so
    the >=80 kt core seeding usually has plenty to chew on; in high summer it
    may find nothing and degrades gracefully."""
    logging.info("Mideast 300 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(30000, ME_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ME_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    # NOTE (all Mideast titles): this box is the squarest of the regional
    # adapters, so cartopy's equal-aspect shrink leaves the glass header bar
    # only ~0.54 of the figure wide. Titles are kept <= ~50 chars (<= 55 after
    # the F-hour flip) so they never run under the right-aligned valid time.
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 30000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — Mideast: 300-hPa Jet & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 200), temp_500=temp_500)
    if buf:
        fn = f"me_wind_speed{_fhr_tag()}_300mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind200():
    """200 hPa jet — the level where the Mideast winter subtropical jet actually
    peaks (the 300-hPa chart undersells its core by 20-40 kt). Same dual-level
    pattern as run_wind300: the 500-hPa temperature fetch drives the STJ/PFJ
    classification of the traced axes, and the engine's streak contours and
    axis tracer accept 20000 Pa (gates extended alongside this adapter)."""
    logging.info("Mideast 200 hPa pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ") with jet-axis fetch...")
    gx, gy, hgt, u, v, temp, rh = wm.blend_upper_air_models(20000, ME_EXTENT)
    _, _, _, _, _, temp_500, _ = wm.blend_upper_air_models(50000, ME_EXTENT)
    if gx is None:
        return
    run_date = _stamp_date()
    buf = wm.generate_upper_air_map(
        gx, gy, hgt, u, v, temp, rh, run_date, 20000, 'wind_speed', 'cool',
        _fx_title('GFS Analysis — Mideast: 200-hPa Jet & Axes'),
        'Wind Speed (knots)', wm.jet_fill_levels(wm.compute_wind_speed(u, v), 230), temp_500=temp_500)
    if buf:
        fn = f"me_wind_speed{_fhr_tag()}_200mb_{run_date.strftime('%Y%m%d_%H%MZ')}.png"
        wm.save_map_buf(buf, os.path.join(wm.OUTPUT_DIR, fn))


def run_wind500():
    _pipe(50000, 'wind_speed', 'YlOrBr',
          'GFS Analysis — Mideast: 500-hPa Winds & Heights',
          'Wind Speed (knots)', np.arange(20, 181, 10))


def run_temp500():
    _pipe(50000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Mideast: 500-hPa Temperature & Heights',
          'Temperature (°C)', np.arange(-54, 7, 3))


def run_temp700():
    _pipe(70000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Mideast: 700-hPa Temperature & Heights',
          'Temperature (°C)', np.arange(-33, 22, 3))


def run_temp850():
    _pipe(85000, 'temperature', 'RdYlBu_r',
          'GFS Analysis — Mideast: 850-hPa Temperature & Heights',
          'Temperature (°C)', np.arange(-27, 31, 3))


def run_vort500():
    _pipe(50000, 'vorticity', 'seismic',
          'GFS Analysis — Mideast: 500-hPa Vort & Heights',
          'Vorticity ($10^{-5}$ s$^{-1}$)', np.linspace(-20, 20, 41), plot_vort_max=True)


def run_500wv():
    """500 hPa vorticity over a water-vapor background. At analysis time (FHR 0)
    the background is *real* Meteosat IODC 6.2µm WV, fetched through sat.py's
    EUMETSAT Data Store path via the patched wm.fetch_goes_ch9 (see
    fetch_meteosat_wv). At forecast hours — or if the EUMETSAT fetch fails,
    e.g. the NRT licence-gate 403 — generate_upper_air_map degrades to
    its RH-simulated WV shading. The title follows suit so the source is honest."""
    wv_src = 'Sim. WV' if (FHR > 0 or wm.FORECAST_F000) else 'Meteosat WV'
    _pipe(50000, 'vorticity', 'RdBu_r',
          f'GFS 500mb Analysis — Mideast: {wv_src} / Vort Max',
          'Vorticity (10⁻⁵ s⁻¹)', np.linspace(-25, 25, 51),
          wv_background=True, plot_vort_max=True, file_tag='me_vorticity_wv')


def run_rh925():
    _pipe(92500, 'relative_humidity', 'BuGn',
          'GFS Analysis — Mideast: 925-hPa RH & Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh850():
    _pipe(85000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Mideast: 850-hPa RH & Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh700():
    _pipe(70000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Mideast: 700-hPa RH & Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh500():
    _pipe(50000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Mideast: 500-hPa RH & Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_rh300():
    _pipe(30000, 'relative_humidity', 'BuGn',
          'GFS Analysis — Mideast: 300-hPa RH & Heights',
          'Relative Humidity (%)', np.arange(10, 101, 5))


def run_fronto700():
    _pipe(70000, 'frontogenesis', 'RdBu_r',
          'GFS Analysis — Mideast: 700-hPa Frontogenesis',
          'Frontogenesis (K/100km/3hr)', np.linspace(-6, 6, 41))


def run_wind850():
    _pipe(85000, 'wind_speed', 'GnBu',
          'GFS Analysis — Mideast: 850-hPa Winds & Heights',
          'Wind Speed (knots)', np.arange(20, 141, 10))


def run_dew850():
    _pipe(85000, 'dewpoint', 'BuGn',
          'GFS Analysis — Mideast: 850-hPa Dewpoint',
          'Dewpoint (°C)', np.arange(-40, 31, 2))


def run_mAdv850():
    _pipe(85000, 'moisture_advection', 'BrBG',
          'GFS Analysis — Mideast: 850-hPa Moisture Adv',
          'Moisture Advection (g/kg/hr)', np.arange(-3, 3.01, 0.2))


def run_tAdv850():
    _pipe(85000, 'temp_advection', 'RdBu_r',
          'GFS Analysis — Mideast: 850-hPa Temp Advection',
          'Temperature Advection (K/hour)', np.arange(-3, 3.01, 0.25))


def run_divcon300():
    _pipe(30000, 'divergence', 'RdBu_r',
          'GFS Analysis — Mideast: 300-hPa Divergence',
          'Divergence ($10^{-5}$ s$^{-1}$)', np.linspace(-15, 15, 31))


# ====================================================================
# 5. MIDDLE EAST SURFACE ANALYSIS
# ====================================================================
def run_mslp():
    """Middle East surface analysis: GFS-fed MSLP isobars, temperature fill, and
    10 m wind barbs, in the FROSTBYTE glass
    theme. The CONUS WPC fronts/pressure-center overlays are intentionally
    omitted (US-only ArcGIS service); everything else reuses your engine's
    helpers so the styling is identical."""
    logging.info("Mideast surface analysis (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()

    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ME_EXTENT)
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
            grid_y, grid_x, g_temp, g_dp, g_p, extent=ME_EXTENT)

    # Band under the map for the surface key (wm.key_plate) -- the strip the
    # CONUS plate reserves, so every basin reads the same way.
    _fig_size, _map_rect = wm.key_plate(ME_EXTENT, rect=(0.085, 0.16, 0.855, 0.75),
                                        figsize=(18.0, 11.0))
    fig = plt.figure(figsize=_fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(ME_EXTENT, crs=ccrs.PlateCarree())

    # Base geography: shared 10m dotted-boundary theme, forced black (reads best
    # over the temperature fill) though the region theme is otherwise cyan.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=ME_EXTENT)

    cf_temp = None
    if g_temp is not None:
        temp_cmap = wm.get_ga_temp_cmap()
        temp_levels = np.arange(-40, 121, 2.0)
        cf_temp = ax.contourf(grid_x, grid_y, g_temp, levels=temp_levels, cmap=temp_cmap,
                              norm=mcolors.Normalize(vmin=-40.0, vmax=120.0),
                              transform=ccrs.PlateCarree(), extend='both', alpha=0.85, zorder=1.5)

    if g_p is not None:
        # The box spans deep winter Med/Black Sea lows through the winter
        # Siberian-high fringe, plus the summer Persian (Iraq/Gulf) thermal
        # low; 4 mb isobars keep all of those legible without crowding.
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(952, 1056, 4), fmt='%d mb')
        # The WPC pressure-centre overlay is CONUS-only and this product
        # deliberately omits it, so the centres come out of the same field
        # the isobars were just drawn from.
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=ME_EXTENT)

    if g_temp is not None:
        wm.draw_labeled_isotherms(ax, grid_x, grid_y, g_temp, temp_cmap,
                                  mcolors.Normalize(vmin=-40.0, vmax=120.0), interval=5)

    if g_u is not None and g_v is not None and not wm.stations_carry('barbs'):
        skip = wm.surface_barb_skip(grid_x, ME_EXTENT)   # twice the thickness chart's count
        wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                               g_u[::skip, ::skip], g_v[::skip, ::skip],
                               transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')

    draw_mideast_cities(ax)

    # --- Monsoonal trough / ITCZ axis (opt-in; 850 hPa zonal-wind reversal —
    #     the Arabian Sea / Indian summer-monsoon trough belongs on this box) ---
    itcz_n = 0
    if DRAW_ITCZ:
        d850 = fetch_gfs_upper(85000)
        if d850 is not None:
            itcz_n = wm.overlay_itcz(ax, ME_EXTENT, d850['lon'], d850['lat'],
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
    isobar_line = wm.isobar_key(4)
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
            wm.stamp_metar_temperatures(ax, extent=ME_EXTENT, obs=_metars,
                                        **_ink)
        wm.stamp_temperatures(ax, grid_x, grid_y, g_temp, extent=ME_EXTENT, **_ink)

    # Title kept <= ~55 chars: see the header-width note in run_wind300.
    wm.draw_glass_map_header(
        fig, ("Mideast Surface Analysis — MSLP, Temp & Winds (GFS)"
              if FHR <= 0 else
              f"Mideast Surface F{FHR:03d} — MSLP, Temp & Winds (GFS)"),
        run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
        width=_map_rect[2],
        tray=_tray, badge_text="FROSTBYTE", ax=ax)
    # The key goes in the band under the map -- after the header, which is
    # the last thing that can move the map's bottom edge.
    wm.draw_key_band(fig, ax, surf_handles, "Surface Analysis", fontsize=10)

    wm.add_clean_colorbar(fig, ax, cf_temp, 'Surface Temperature (°F)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR, f"me_mslp_temp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    _crop_sides(out_path)
    logging.info(f"✅ Mideast surface analysis saved: {out_path}")
    print(f"✅ Saved: {out_path}", flush=True)


# ====================================================================
# 5b. DUST / SHAMAL POTENTIAL
# ====================================================================
# First-guess lofting proxy, deliberately simple and printed on the map legend:
# strong surface gusts over DRY ground under DRY near-surface air. Thresholds
# are heuristics chosen for the Tigris-Euphrates / Gulf shamal corridor and the
# haboob-prone interior; tune here if the map over- or under-flags.
DUST_GUST_MOD_KT = 25.0    # blowing dust possible
DUST_GUST_HIGH_KT = 35.0   # widespread dust / duststorm potential
DUST_RH_MAX_PCT = 35.0     # 2 m RH gate (shamal air is typically 5-25%)
DUST_SOIL_MAX = 0.15       # 0-10 cm volumetric soil moisture gate (m3/m3);
                           # deserts run ~0.05-0.10, irrigated valleys higher.
                           # NaN (water) fails the comparison, masking the sea.


def fetch_gfs_dust(extent):
    """GFS 0.25 deg fetch for the dust/shamal product: surface gust, 10 m wind,
    MSLP, 2 m RH and 0-10 cm volumetric soil moisture, regridded to the same
    0.1 deg display mesh as the surface chart. Returns
    (grid_y, grid_x, gust_kt, u_kt, v_kt, mslp_hPa, rh2m_pct, soil_top) with
    soil_top possibly None (the risk gate then falls back to RH-only).

    Unlike the T/wind fields, the soil variable is MASKED over water in the
    GRIB, and ``np.asarray`` on a masked array silently substitutes huge fill
    values — so everything here goes through np.ma.filled(..., nan)."""
    logging.info("Fetching GFS 0.25deg dust/shamal fields (Middle East)...")
    try:
        north, south, west, east = _clamped_box(extent)

        ds = wm.latest_dataset(GFS_CATALOG).subset()
        avail = set(ds.variables)

        gust_var = _find_var(avail, ['Wind_speed_gust_surface'])
        u_var = _find_var(avail, ['u-component_of_wind_height_above_ground'])
        v_var = _find_var(avail, ['v-component_of_wind_height_above_ground'])
        p_var = _find_var(avail, ['Pressure_reduced_to_MSL_msl',
                                  'MSLP_Eta_model_reduction_msl'])
        rh_var = _find_var(avail, ['Relative_humidity_height_above_ground'])
        soil_var = _find_var(avail, ['Volumetric_Soil_Moisture_Content_depth_below_surface_layer',
                                     'Liquid_Volumetric_Soil_Moisture_non_Frozen_depth_below_surface_layer'])
        if gust_var is None:
            logging.error("GFS catalog has no surface gust variable; dust map unavailable.")
            return (None,) * 8

        query = ds.query()
        query.lonlat_box(north=north, south=south, east=east, west=west)
        query.accept('netcdf4')
        query.add_lonlat(True)
        query.variables(*[x for x in (gust_var, u_var, v_var, p_var, rh_var, soil_var) if x])
        _apply_fhr(query)
        data = _polite_get_data(ds, query, 'GFS NCSS')

        def get(name):
            if not name or name not in data.variables:
                return None
            v = data.variables[name][:].squeeze()
            if v.ndim == 3:
                v = v[0]     # lowest height level (10 m) / top soil layer (0-10 cm)
            return np.ma.filled(np.ma.masked_invalid(v).astype('float64'), np.nan)

        gust_ms = get(gust_var)
        u_ms = get(u_var)
        v_ms = get(v_var)
        p_pa = get(p_var)
        rh2m = get(rh_var)
        soil = get(soil_var)
        lon = get('lon') if 'lon' in data.variables else get('longitude')
        lat = get('lat') if 'lat' in data.variables else get('latitude')
        if lon is not None:
            lon = np.where(np.asarray(lon) > 180.0, np.asarray(lon) - 360.0, lon)
        lon2d, lat2d = _meshgrid_coords(lon, lat, gust_ms.shape)

        # GRIB masks soil moisture over water; huge unmasked fill values would
        # otherwise pass the <= DUST_SOIL_MAX gate after regridding leaks them
        # shoreward. Anything non-physical -> NaN before interpolation.
        if soil is not None:
            soil = np.where((soil >= 0.0) & (soil <= 1.0), soil, np.nan)

        grid_lon = np.arange(extent[0] - 0.5, extent[1] + 0.5, 0.1)
        grid_lat = np.arange(extent[2] - 0.5, extent[3] + 0.5, 0.1)
        grid_x, grid_y = np.meshgrid(grid_lon, grid_lat)
        pts = np.column_stack((lon2d.ravel(), lat2d.ravel()))

        def regrid(field, sigma=1.0):
            if field is None:
                return None
            vals = field.ravel()
            good = np.isfinite(vals)
            if not good.any():
                return None
            res = griddata(pts[good], vals[good], (grid_x, grid_y), method='linear')
            return gaussian_filter(np.ma.filled(np.ma.masked_invalid(res), np.nan),
                                   sigma=sigma) if sigma else res

        # NOTE: no nearest-neighbour hole fill here (unlike fetch_gfs_surface) —
        # extrapolating soil moisture across the Gulf/Red Sea would un-mask the
        # water. Linear-only leaves sea points NaN, which the risk gate wants.
        g_gust = regrid(gust_ms * 1.94384, 1.0)
        g_u = regrid(u_ms * 1.94384, 1.0) if u_ms is not None else None
        g_v = regrid(v_ms * 1.94384, 1.0) if v_ms is not None else None
        g_p = regrid(p_pa / 100.0, 2.0) if p_pa is not None else None
        g_rh = regrid(rh2m, 1.0) if rh2m is not None else None
        g_soil = regrid(soil, 0) if soil is not None else None

        logging.info("GFS dust/shamal fields regridded to 0.1 deg.")
        return grid_y, grid_x, g_gust, g_u, g_v, g_p, g_rh, g_soil
    except Exception as e:
        logging.error(f"GFS dust/shamal fetch failed: {e}")
        return (None,) * 8


def run_dust():
    """Dust / shamal potential: 10 m gust fill with MSLP isobars and barbs,
    hatched where gusts blow over dry ground under dry air — the classic
    shamal / haboob setup. Two tiers: gust >= DUST_GUST_MOD_KT (blowing dust
    possible, gold) and >= DUST_GUST_HIGH_KT (duststorm potential, red), both
    gated by 2 m RH <= DUST_RH_MAX_PCT and, when GFS soil moisture is usable,
    0-10 cm soil <= DUST_SOIL_MAX (water is NaN and drops out automatically)."""
    import matplotlib.patches as mpatches
    logging.info("Mideast dust/shamal potential (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()

    grid_y, grid_x, g_gust, g_u, g_v, g_p, g_rh, g_soil = fetch_gfs_dust(ME_EXTENT)
    if g_gust is None:
        logging.error("No GFS gust data; aborting dust map.")
        return

    # Two rows of band: the gate line ('dry = RH₂ₘ ≤ 25%, soil ≤ 0.15') is a
    # sentence, not a label — the CONUS dust plate reserves the same.
    _fig_size, _map_rect = wm.key_plate(ME_EXTENT, rect=(0.085, 0.16, 0.855, 0.75),
                                        figsize=(18.0, 11.0),
                                        rows=wm.DUST_KEY_ROWS)
    fig = plt.figure(figsize=_fig_size, facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes(_map_rect, projection=ccrs.PlateCarree())
    ax.set_extent(ME_EXTENT, crs=ccrs.PlateCarree())

    # Base geography: shared 10m dotted-boundary theme, forced black (reads best
    # over the temperature fill) though the region theme is otherwise cyan.
    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle='--')
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE

    _tray = wm.add_map_glass_tray(fig, ax, extent=ME_EXTENT)

    # Start the fill at 0 so calm areas read as pale cream, not as unfilled
    # holes showing the dark basemap through the ramp.
    gust_levels = np.arange(0, 71, 5)
    cf_gust = ax.contourf(grid_x, grid_y, g_gust, levels=gust_levels, cmap='YlOrBr',
                          transform=ccrs.PlateCarree(), extend='max', alpha=0.85, zorder=1.5)

    # --- Dust-risk tiers: dry ground + dry air + wind ---
    dry = np.isfinite(g_gust)
    if g_rh is not None:
        dry = dry & (g_rh <= DUST_RH_MAX_PCT)
    if g_soil is not None and np.isfinite(g_soil).any():
        dry = dry & (g_soil <= DUST_SOIL_MAX)     # NaN over water -> False
    else:
        logging.warning("Soil moisture unavailable; dust gate is RH-only.")
    risk_mod = dry & (g_gust >= DUST_GUST_MOD_KT)
    risk_high = dry & (g_gust >= DUST_GUST_HIGH_KT)

    for mask, hatch, color, lw in ((risk_mod, '///', '#FFD700', 2.0),
                                   (risk_high, 'xxx', '#FF2020', 2.5)):
        if not mask.any():
            continue
        cs_h = ax.contourf(grid_x, grid_y, mask.astype(float), levels=[0.5, 1.5],
                           colors='none', hatches=[hatch],
                           transform=ccrs.PlateCarree(), zorder=2.2)
        cs_h.set_edgecolor(color)      # hatch lines take the edgecolor
        cs_h.set_linewidth(0.0)
        ax.contour(grid_x, grid_y, mask.astype(float), levels=[0.5], colors=[color],
                   linewidths=lw, transform=ccrs.PlateCarree(), zorder=2.3)

    if g_p is not None:
        wm.draw_isobars(ax, grid_x, grid_y, g_p, np.arange(952, 1056, 4), fmt='%d mb')
        # The WPC pressure-centre overlay is CONUS-only and this product
        # deliberately omits it, so the centres come out of the same field
        # the isobars were just drawn from.
        wm.mark_pressure_centers(ax, grid_x, grid_y, g_p, extent=ME_EXTENT)

    if g_u is not None and g_v is not None:
        skip = 12
        wm.barb_style(ax.barbs(grid_x[::skip, ::skip], grid_y[::skip, ::skip],
                               g_u[::skip, ::skip], g_v[::skip, ::skip],
                               transform=ccrs.PlateCarree(), length=wm.BARB_LEN, linewidth=wm.BARB_LW, color='black', zorder=2.5), 'black')

    draw_mideast_cities(ax)

    isobar_line = mlines.Line2D([], [], color='black', linewidth=2.4, label='MSLP (mb)',
                                path_effects=[pe.Stroke(linewidth=4.5, foreground='white'), pe.Normal()])
    mod_patch = mpatches.Patch(facecolor='none', hatch='///', edgecolor='#FFD700',
                               label=f'Blowing dust (gust ≥ {DUST_GUST_MOD_KT:.0f} kt, dry)')
    high_patch = mpatches.Patch(facecolor='none', hatch='xxx', edgecolor='#FF2020',
                                label=f'Duststorm potential (≥ {DUST_GUST_HIGH_KT:.0f} kt)')
    gate_line = mlines.Line2D([], [], color='none',
                              label=f'dry = RH₂ₘ ≤ {DUST_RH_MAX_PCT:.0f}%'
                                    + (f', soil ≤ {DUST_SOIL_MAX:.2f}' if g_soil is not None else ''))

    wm.draw_glass_map_header(
        fig, ("Mideast Dust / Shamal Potential (GFS)" if FHR <= 0 else
              f"Mideast Dust / Shamal Potential F{FHR:03d} (GFS)"),
        run_date.strftime('%d %B %Y %H:%MZ'), x0=_map_rect[0],
        width=_map_rect[2],
        tray=_tray, badge_text="FROSTBYTE", ax=ax)
    wm.draw_key_band(fig, ax, [isobar_line, mod_patch, high_patch, gate_line],
                     "Dust / Shamal", fontsize=10, rows=wm.DUST_KEY_ROWS)

    wm.add_clean_colorbar(fig, ax, cf_gust, '10 m Wind Gust (knots)')

    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(
        wm.OUTPUT_DIR, f"me_dust{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png")
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(out_path, dpi=wm.FIG_DPI, facecolor=fig.get_facecolor())
    plt.close(fig)
    _crop_sides(out_path)
    logging.info(f"✅ Mideast dust/shamal potential saved: {out_path}")
    print(f"✅ Saved: {out_path}", flush=True)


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
    ride the patched GFS fetch — no surface data or satellite imagery). Title
    kept short per the ME header-width rule."""
    wm.run_thickness_pipeline(
        title=_fx_title('GFS — Mideast: MSLP & 1000–500 Thickness'),
        file_tag='me_thickness' + _fhr_tag(),
        run_date=_stamp_date() if VALID_DT is not None else None)


# ====================================================================
# 6. ENTRY POINT
# ====================================================================
def _run_cape(kind, prod_title):
    """Shared GFS CAPE runner: wm.generate_cape_map with the GFS catalog and
    this region's extent/valid time. SB/MU/ML ride GFS's own layer fields
    (ML = 90-0 mb); NCAPE/DCAPE are computed from the GFS profile stack."""
    logging.info("Mideast " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_map(kind, catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 Mideast: ' + prod_title),
                         file_tag=f"me_" + kind + _fhr_tag(), model_label='GFS')


def run_sbcape(): _run_cape('sbcape', 'SB CAPE & CIN')
def run_mlcape(): _run_cape('mlcape', 'ML CAPE & CIN')
def run_mucape(): _run_cape('mucape', 'MU CAPE & CIN')
def run_ncape(): _run_cape('ncape', 'Normalized CAPE & MUCIN')
def run_dcape(): _run_cape('dcape', 'Downdraft CAPE')
def run_cape3(): _run_cape('cape3', '0-3 km ML CAPE & CIN')


def run_tropo():
    """Tropospheric ducting index off the GFS profile stack (same engine
    as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info("Mideast tropo pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_tropo_map(catalog=wm.GFS_CATALOG,
                          valid_dt=(valid if VALID_DT is not None else None),
                          title=_fx_title('GFS Analysis — Mideast: Tropospheric Ducting (VHF/UHF)'),
                          file_tag="me_tropo" + _fhr_tag(), model_label='GFS')


def run_muli():
    """MU Lifted Index + 850/500 mb winds off the GFS profile stack (same
    engine as the CONUS chart; catalog/extent swapped by this adapter)."""
    logging.info("Mideast muli pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_muli_map(catalog=wm.GFS_CATALOG,
                         valid_dt=(valid if VALID_DT is not None else None),
                         title=_fx_title('GFS Analysis \u2014 Mideast: MU Lifted Index & 850/500 mb Winds'),
                         file_tag="me_muli" + _fhr_tag(), model_label='GFS')

def _run_comp(kind, prod_title):
    """Shared GFS composite runner (SCP / sig-tornado) via
    wm.generate_composite_map — hemisphere-aware, so SH domains read
    'RM' as the dynamically dominant (cyclonic) mover."""
    logging.info("Mideast " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_composite_map(kind, catalog=wm.GFS_CATALOG,
                              valid_dt=(valid if VALID_DT is not None else None),
                              title=_fx_title('GFS Analysis \u2014 Mideast: ' + prod_title),
                              file_tag="me_" + kind + _fhr_tag(), model_label='GFS')


def run_scp(): _run_comp('scp', 'Supercell Composite (RM)')
def run_scplm(): _run_comp('scplm', 'Supercell Composite (LM)')
def run_sigtor(): _run_comp('sigtor', 'Significant Tornado (Eff. Layer)')
def run_sigtorf(): _run_comp('sigtorf', 'Significant Tornado (Fixed Layer)')


def _run_capeshear(kind, prod_title):
    """CAPE + effective-shear combo via wm.generate_cape_shear_map (same
    catalog/extent conventions as _run_comp)."""
    logging.info("Mideast " + kind + " pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    wm.generate_cape_shear_map(kind, catalog=wm.GFS_CATALOG,
                               valid_dt=(valid if VALID_DT is not None else None),
                               title=_fx_title('GFS Analysis \u2014 Mideast: ' + prod_title),
                               file_tag="me_" + kind + _fhr_tag(), model_label='GFS')


def run_mueshear(): _run_capeshear('mueshear', 'MUCAPE & Effective Bulk Shear')
def run_mleshear(): _run_capeshear('mleshear', 'ML CAPE & Effective Bulk Shear')
def run_sbshear(): _run_capeshear('sbshear', 'SBCAPE & Sfc-6 km Bulk Shear')


def run_surfrh():
    """Mideast surface 2 m RH — RH fill (from GFS 2 m T + Td) with MSLP isobars
    and 10 m barbs, matching the Mideast isobaric RH charts. Forecast-aware."""
    logging.info("Mideast surface RH (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ME_EXTENT)
    if g_temp is None:
        logging.error("No GFS surface data; aborting surface RH map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ME_EXTENT)

    title = ("Mideast Surface Analysis — 2 m Relative Humidity (GFS)" if FHR <= 0
             else f"Mideast Surface F{FHR:03d} Forecast — 2 m Relative Humidity (GFS)")
    buf = wm.render_surface_rh(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                               run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"me_surfrh{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_surfdew():
    """Mideast surface 2 m dewpoint — Td fill (GFS 2 m dewpoint) with MSLP isobars
    and 10 m barbs, matching the Mideast surface RH chart. Forecast-aware."""
    logging.info("Mideast surface dewpoint (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ME_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting surface dewpoint map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ME_EXTENT)

    title = ("Mideast Surface Analysis — 2 m Dewpoint (GFS)" if FHR <= 0
             else f"Mideast Surface F{FHR:03d} Forecast — 2 m Dewpoint (GFS)")
    buf = wm.render_surface_dewpoint(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"me_surfdew{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_apptemp():
    """Wind chill / heat index: this engine's own surface fields (2 m T, Td,
    10 m wind) through wm.apparent_temperature_f, on the surface dewpoint
    chart's scaffolding. Forecast-aware."""
    logging.info("Mideast wind chill / heat index (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    run_date = _stamp_date()
    grid_y, grid_x, g_temp, g_dp, g_u, g_v, g_p = fetch_gfs_surface(ME_EXTENT)
    if g_dp is None:
        logging.error("No GFS surface data; aborting wind chill / heat index map.")
        return

    # Fold real surface obs (NDBC buoys over water + METARs over land) into
    # the analysis GFS grids IN PLACE before contouring — masked, no station
    # plots. Guarded to F000: the obs are valid NOW, not at a forecast hour;
    # no-op too where obs coverage is thin. See weather_maps.ingest_surface_obs.
    if FHR <= 0:
        wm.ingest_surface_obs(grid_y, grid_x, g_temp, g_dp, g_p, extent=ME_EXTENT)

    title = ("Mideast Surface Analysis — Wind Chill / Heat Index (GFS)" if FHR <= 0
             else f"Mideast Surface F{FHR:03d} Forecast — Wind Chill / Heat Index (GFS)")
    buf = wm.render_apparent_temp(grid_x, grid_y, g_temp, g_dp, g_u, g_v, g_p,
                                     run_date, title)
    if buf:
        wm.save_map_buf(buf, os.path.join(
            wm.OUTPUT_DIR,
            f"me_apptemp{_fhr_tag()}_{run_date.strftime('%Y%m%d_%H%M')}.png"))


def run_pwat():
    """GFS total precipitable water over the Mideast (analysis at FHR 0,
    the forecast valid time otherwise), rendered with the CONUS PWAT styling
    via the shared wm.render_pwat_chart."""
    logging.info("Mideast PWAT pipeline (GFS"
                 + (f", F{FHR:03d}" if FHR > 0 else "") + ")...")
    valid = _stamp_date()
    data = wm.fetch_gfs_pwat(ME_EXTENT, valid_dt=(valid if VALID_DT is not None else None),
                             buffer=1.0)
    if not data:
        return
    wm.render_pwat_chart(data['lon'], data['lat'], data['pwat'],
                         _fx_title('GFS Analysis \u2014 Mideast: Precipitable Water'),
                         valid, f"me_pwat{_fhr_tag()}",
                         src_line='GFS 0.25\u00b0 column PWAT')


COMMANDS = {
    'wind200': run_wind200,
    'wind300': run_wind300,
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
    'dust': run_dust,
    'thickness': run_thickness,
}

# The COD-menu rows every regional engine shares (fb_products_extra): the
# 700 mb wind and temperature advection, 925 mb temperature, 700/850 mb
# vorticity, 850 mb frontogenesis. One table, so ten engines cannot drift.
fb_products_extra.register(COMMANDS, _pipe, 'GFS Analysis — Mideast: ')


def main(argv=None):
    global FHR, VALID_DT, DRAW_ITCZ
    parser = argparse.ArgumentParser(description="FROSTBYTE Middle East Map Generator")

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
        ('mslp', 'Surface MSLP / temperature / winds (GFS)'),
        ('surfrh', 'Surface 2 m relative humidity (GFS)'),
        ('surfdew', 'Surface 2 m dewpoint (GFS)'),
        ('apptemp', 'Wind chill / heat index (GFS)'),
        ('dust', 'Dust / shamal potential (gusts over dry ground)'),
        ('wind200', '200 hPa wind + jet axes (STJ level)'),
        ('wind300', '300 hPa wind + jet axes'),
        ('wind500', '500 hPa wind speed'),
        ('temp500', '500 hPa temperature'),
        ('temp700', '700 hPa temperature'),
        ('temp850', '850 hPa temperature'),
        ('500wv', '500mb vorticity over real Meteosat IODC WV'),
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

    # Point the engine at the Middle East before any pipeline runs.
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
            wm.OUTPUT_DIR, f"anim_me_{args.command}")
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
