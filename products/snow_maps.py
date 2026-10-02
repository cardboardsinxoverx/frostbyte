"""FrostByte — Snow Analysis & Snowfall Forecasts (SNODAS + model).

The last physical domain FrostByte had no coverage of. Two halves:

ANALYSIS (this file's first half) — where snow is on the ground *right now*,
from NOAA's **SNODAS** (Snow Data Assimilation System, NOHRSC), the operational
1 km CONUS snow model. One daily product tar per day carries modeled snow depth
and snow water equivalent as flat big-endian int16 rasters (6935x3351, WGS84
30-arcsec), which we imshow directly (regular lat/lon grid — no reprojection).

  snowdepth   SNODAS modeled snow depth (inches).
  swe         SNODAS snow water equivalent (inches) — the water locked in the pack.

FORECAST (second half) — how much *new* snow is coming, from GFS: liquid QPF x a
snow-to-liquid ratio. Kuchera (ratio from the warmest point in the column, so it
sags toward 10:1 in wet/warm events and climbs past 20:1 in cold/dry ones) and a
flat 10:1 for comparison.

  snowfall    Accumulated forecast snowfall, Kuchera ratio (inches).
  snow10      Accumulated forecast snowfall, flat 10:1 ratio (inches).

DATA:
  SNODAS  https://noaadata.apps.nsidc.org/NOAA/G02158/masked/  (anonymous HTTPS)
          product code 1034 = SWE, 1036 = snow depth; units mm (Meters/1000),
          nodata -9999; masked grid covers CONUS (24.95..52.87N, -124.73..-66.94).
  GFS     NOMADS grib-filter (0.25 deg) — APCP bucket + column temps.

USAGE:  python3 snow_maps.py <snowdepth|swe|snowfall|snow10> --region <name>
        python3 snow_maps.py regions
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
import io
import sys
import gzip
import time
import tarfile
import logging
import argparse
from datetime import datetime, timedelta, timezone

import numpy as np
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib.lines import Line2D
import cartopy.crs as ccrs
import cartopy.feature as cfeature

from gfswave_maps import (
    _ocean_figure, _finish, _glass_cbar, _TEXT_OUTLINE, _LINE_OUTLINE,
    GLASS_ACCENT,
)

log = logging.getLogger("snow")
# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "snow")
except Exception:
    OUTPUT_DIR = "output"
    CACHE_DIR = os.path.join("cache", "snow")
_HDRS = {'User-Agent': 'FrostByte-Snow/1.0'}

SNODAS_BASE = "https://noaadata.apps.nsidc.org/NOAA/G02158/masked"
MM_PER_IN = 25.4

# SNODAS masked grid geometry (from the .txt header; fixed for the product).
SND_NCOL, SND_NROW = 6935, 3351
SND_RES = 0.00833333333333300
SND_LON0 = -124.729166666662        # col 0 CELL CENTER (benchmark x)
SND_LAT0 = 52.8708333333312         # row 0 CELL CENTER (benchmark y, north)
SND_NODATA = -9999
# Full-grid edges (for imshow extent when uncropped).
SND_LON_MIN, SND_LON_MAX = -124.733333333328, -66.9416666666640
SND_LAT_MIN, SND_LAT_MAX = 24.9499999999990, 52.8749999999979

# Regions. `src` picks the ANALYSIS source: 'snodas' = NOHRSC SNODAS 1 km
# (CONUS only), 'gfs' = global GFS snow depth/SWE (everything else). The GFS
# snowfall FORECAST works for every region regardless of `src`. The CONUS
# extents sit inside the SNODAS masked footprint; the others mirror the
# matching FrostByte regional weather-map products.
REGIONS = {
    # --- CONUS (SNODAS 1 km analysis) ---
    'conus':     dict(extent=[-125, -66.5, 24.5, 53],  name='CONUS', src='snodas'),
    'west':      dict(extent=[-125, -102, 31, 49.5],   name='Western U.S.', src='snodas'),
    'rockies':   dict(extent=[-116, -104, 35.5, 49],   name='Rockies', src='snodas'),
    'sierra':    dict(extent=[-124.5, -117, 35, 42.5], name='Sierra / California', src='snodas'),
    'cascades':  dict(extent=[-125, -116.5, 41, 49],   name='Pacific NW / Cascades', src='snodas'),
    'midwest':   dict(extent=[-98, -80, 40, 49.5],     name='Upper Midwest / Great Lakes', src='snodas'),
    'northeast': dict(extent=[-82, -66.5, 39.5, 47.5], name='Northeast', src='snodas'),
    # --- Rest of world (global GFS analysis; mirrors the regional map products) ---
    'europe':    dict(extent=[-25, 45, 35, 71],   name='Europe', src='gfs'),
    'mideast':   dict(extent=[22, 68, 8, 44],      name='Middle East', src='gfs'),
    'centasia':  dict(extent=[62, 105, 25, 48],    name='Himalaya / Central Asia', src='gfs'),
    'australia': dict(extent=[110, 179, -48, -9],  name='SE Australia / New Zealand', src='gfs'),
    'greenland': dict(extent=[-75, -5, 58, 84],    name='Greenland / Arctic', src='gfs'),
    'nhemis':    dict(extent=[-170, 179, 20, 82],  name='Northern Hemisphere', src='gfs'),
}


# ===========================================================================
# SNODAS FETCH + PARSE
# ===========================================================================
_SND_CODE = {'swe': '1034', 'snowdepth': '1036'}    # product codes (masked)
# Physical ceilings (inches). SNODAS models permanent ice/firn with runaway
# accumulation (no glacier mask ships in the public product), giving a tail of
# pixels up to ~1300 in — non-meteorological. Clip above a generous seasonal
# ceiling (record U.S. snowpack ~451 in depth) so those artifacts don't blow up
# the color scale or the "deepest" stat; real seasonal snow stays well under.
_SND_CEIL_IN = {'snowdepth': 500.0, 'swe': 250.0}


def _snodas_url(day):
    mon = f"{day.month:02d}_{day.strftime('%b')}"
    return f"{SNODAS_BASE}/{day.year}/{mon}/SNODAS_{day:%Y%m%d}.tar"


def _read_member(tar, code):
    """Pull the .dat.gz for a SNODAS product code out of an open tar, gunzip it,
    and return the raw int16 grid reshaped to (NROW, NCOL) as float32 (row 0 =
    north). SNODAS masked rasters are big-endian 16-bit signed; nodata -> NaN."""
    name = next((m for m in tar.getnames()
                 if f"us_ssmv1{code}" in m and m.endswith('.dat.gz')), None)
    if name is None:
        raise RuntimeError(f"SNODAS code {code} not in tar")
    raw = gzip.decompress(tar.extractfile(name).read())
    a = np.frombuffer(raw, dtype='>i2').astype(np.float32)
    if a.size != SND_NROW * SND_NCOL:
        raise RuntimeError(f"SNODAS grid size {a.size} != {SND_NROW*SND_NCOL}")
    a = a.reshape(SND_NROW, SND_NCOL)
    a[a == SND_NODATA] = np.nan
    return a


def fetch_snodas(product, max_back=6):
    """Download + cache the SNODAS daily tar, returning the requested product's
    grid in INCHES plus the analysis date. SNODAS posts with ~1 day latency and
    intermittent gaps, so walk back up to `max_back` days to the newest tar that
    exists and actually contains the product. Cached tars are reused."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    code = _SND_CODE[product]
    today = datetime.now(timezone.utc).date()
    last_err = None
    for d in range(max_back + 1):
        day = today - timedelta(days=d)
        cache = os.path.join(CACHE_DIR, f"SNODAS_{day:%Y%m%d}.tar")
        try:
            if not (os.path.exists(cache) and os.path.getsize(cache) > 1_000_000):
                url = _snodas_url(day)
                print(f"PROGRESS {0.1 + 0.1*d:.2f} SNODAS fetch {day:%Y-%m-%d}",
                      flush=True)
                r = requests.get(url, headers=_HDRS, timeout=90)
                if r.status_code != 200 or len(r.content) < 1_000_000:
                    last_err = f"HTTP {r.status_code} for {day:%Y-%m-%d}"
                    continue
                with open(cache, 'wb') as f:
                    f.write(r.content)
            with tarfile.open(cache) as tar:
                grid = _read_member(tar, code)     # mm
            grid = grid / MM_PER_IN                 # -> inches
            grid[grid > _SND_CEIL_IN[product]] = np.nan     # clip ice/firn artifacts
            log.info("SNODAS %s from %s", product, day)
            return grid, day
        except Exception as e:                      # noqa: BLE001
            last_err = f"{day:%Y-%m-%d}: {type(e).__name__} {e}"
            log.info("SNODAS %s", last_err)
            if os.path.exists(cache) and os.path.getsize(cache) < 1_000_000:
                try:
                    os.remove(cache)
                except OSError:
                    pass
            continue
    raise RuntimeError(f"No SNODAS tar in last {max_back} days ({last_err})")


def _crop(grid, extent):
    """Slice the full SNODAS grid to `extent` and return (sub, sub_extent) where
    sub_extent is the pixel-edge extent for imshow. Row 0 is north, so latitude
    decreases with row index."""
    lo0, lo1, la0, la1 = extent
    j0 = max(0, int((lo0 - SND_LON0) / SND_RES) - 1)
    j1 = min(SND_NCOL, int((lo1 - SND_LON0) / SND_RES) + 2)
    i0 = max(0, int((SND_LAT0 - la1) / SND_RES) - 1)     # north edge -> low row
    i1 = min(SND_NROW, int((SND_LAT0 - la0) / SND_RES) + 2)
    sub = grid[i0:i1, j0:j1]
    west = SND_LON0 + j0 * SND_RES - SND_RES / 2
    east = SND_LON0 + (j1 - 1) * SND_RES + SND_RES / 2
    north = SND_LAT0 - i0 * SND_RES + SND_RES / 2
    south = SND_LAT0 - (i1 - 1) * SND_RES - SND_RES / 2
    return sub, [west, east, south, north]


# ===========================================================================
# COLOR TABLES
# ===========================================================================
def _snow_cmap(levels, colors):
    cmap = mcolors.ListedColormap(colors)
    cmap.set_bad(alpha=0.0)          # NaN (bare ground / off-grid) = transparent
    cmap.set_under(alpha=0.0)        # below first level (no snow) = transparent
    norm = mcolors.BoundaryNorm(levels, cmap.N, extend='max')
    return cmap, norm


# Snow depth (inches): white -> cyan -> blue -> purple -> magenta.
DEPTH_LEVELS = [0.1, 1, 2, 4, 6, 9, 12, 18, 24, 36, 48, 60, 72, 96, 120]
DEPTH_COLORS = ['#e8f6ff', '#c9ecff', '#9fd9f6', '#74c1ec', '#4fa3de',
                '#3f83cf', '#3f63c0', '#5a4bb8', '#7a3fb0', '#9b36a4',
                '#bd2f8f', '#d63384', '#e34aa0', '#f07cc0', '#ffb3da']
# SWE (inches): same family, tighter thresholds (SWE << depth).
SWE_LEVELS = [0.1, 0.5, 1, 2, 3, 4, 6, 8, 10, 15, 20, 30, 40, 50]
SWE_COLORS = ['#e8f6ff', '#c4e8fb', '#95d3f2', '#66b8e6', '#4497d8',
              '#3a76c8', '#4258bd', '#6146b2', '#8339a6', '#a83197',
              '#c92f86', '#e23c86', '#f26fb1', '#ffa8d4']


# ===========================================================================
# BASE MAP
# ===========================================================================
def _base_map(extent, us_overlay=True):
    fig, ax, geom = _ocean_figure(extent)
    ax.add_feature(cfeature.OCEAN.with_scale('50m'), facecolor='#1a2733', zorder=0.4)
    ax.add_feature(cfeature.LAND.with_scale('50m'), facecolor='#232a33', zorder=0.5)
    ax.add_feature(cfeature.LAKES.with_scale('50m'), facecolor='#1a2733',
                   edgecolor='#3a5566', linewidth=0.4, zorder=6.0)
    ax.add_feature(cfeature.STATES.with_scale('50m'), edgecolor='#6a7787',
                   linewidth=0.6, zorder=6.1)
    ax.add_feature(cfeature.COASTLINE.with_scale('50m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.9, zorder=6.2)
    ax.add_feature(cfeature.BORDERS.with_scale('50m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.8, zorder=6.2)
    gl = ax.gridlines(draw_labels=True, alpha=0.35, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.5, zorder=6.3,
                      path_effects=_LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    gl.ylabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    # Shared US reference overlay — primary roads, population-decluttered city
    # dots + labels, and Interstate shields — the same layer the satellite,
    # radar and analysis maps carry. US only (draws nothing abroad), so skip it
    # for the international regions. Self-filters to the extent; non-fatal.
    if us_overlay:
        try:
            import sat
            try:
                import weather_maps as _wm      # the charts' city names, not the
                _style = _wm.CITY_STYLE         # imagery's quiet off-white
            except Exception:                   # noqa: BLE001
                _style = None
            sat.draw_us_overlays(ax, tuple(extent), roads=True, city_style=_style)
        except Exception as e:                       # noqa: BLE001
            log.info("US reference overlay unavailable: %s", e)
    return fig, ax, geom


def _cover_stats(grid, threshold=0.1):
    """Fraction of valid (on-grid) pixels with snow >= threshold in, and the max."""
    valid = np.isfinite(grid)
    n = int(valid.sum())
    if not n:
        return 0.0, 0.0
    snowy = int((grid >= threshold).sum())
    return 100.0 * snowy / n, float(np.nanmax(grid))


# ===========================================================================
# SNOW ANALYSIS PRODUCTS  (SNODAS 1 km over CONUS, global GFS elsewhere)
# ===========================================================================
def _render_analysis(product, region, output):
    r = REGIONS[region]
    extent = r['extent']
    if product == 'snowdepth':
        levels, colors = DEPTH_LEVELS, DEPTH_COLORS
        label, unit_title = 'Snow depth (in)', 'Snow Depth'
    else:
        levels, colors = SWE_LEVELS, SWE_COLORS
        label, unit_title = 'Snow water equivalent (in)', 'Snow Water Equivalent'
    cmap, norm = _snow_cmap(levels, colors)
    fig, ax, geom = _base_map(extent, us_overlay=(r.get('src') != 'gfs'))
    ticks = list(levels)

    if r.get('src') == 'gfs':
        lon2d, lat2d, depth_in, swe_in, run = _gfs_snow_analysis(region)
        field = depth_in if product == 'snowdepth' else swe_in
        print("PROGRESS 0.85 rendering", flush=True)
        field = np.where(field >= levels[0], field, np.nan)
        im = ax.pcolormesh(lon2d, lat2d, field, cmap=cmap, norm=norm,
                           transform=ccrs.PlateCarree(), zorder=3, shading='nearest')
        cover, mx = _cover_stats(field)
        src_line = f"NOAA GFS 0.25° snow analysis  ·  {run:%d %b %Y %HZ} run"
        src_bit = "src: NOAA GFS"
    else:
        grid, day = fetch_snodas(product)
        sub, imx = _crop(grid, extent)
        print("PROGRESS 0.85 rendering", flush=True)
        im = ax.imshow(sub, extent=imx, origin='upper', transform=ccrs.PlateCarree(),
                       cmap=cmap, norm=norm, interpolation='nearest', zorder=3)
        cover, mx = _cover_stats(sub)
        src_line = (f"NOAA NOHRSC Snow Data Assimilation System  ·  "
                    f"valid {day:%d %b %Y}")
        src_bit = "src: NOAA SNODAS"

    ax.set_extent(extent, crs=ccrs.PlateCarree())
    _glass_cbar(fig, geom, im, 0.12, 0.76, label, ticks=ticks,
                ticklabels=[f"{t:g}" for t in ticks], extend='max')
    cover_str = f"{cover:.1f}" if cover < 10 else f"{cover:.0f}"
    prefix = "SNODAS" if r.get('src') != 'gfs' else "GFS"
    main = f"{prefix} {unit_title} — {r['name']}\n{src_line}"
    bits = [f"snow cover {cover_str}% of area", f"deepest {mx:.0f} in", src_bit]
    return _finish(fig, ax, geom, main, bits, output)


def render_snowdepth(region='conus', output=None):
    return _render_analysis('snowdepth', region,
                            output or os.path.join(OUTPUT_DIR, f"snow_snowdepth_{region}.png"))


def render_swe(region='conus', output=None):
    return _render_analysis('swe', region,
                            output or os.path.join(OUTPUT_DIR, f"snow_swe_{region}.png"))


# ===========================================================================
# GFS SNOWFALL FORECAST  (liquid QPF x snow-to-liquid ratio)
# ===========================================================================
GFS_CGI = 'https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl'
GFS_PUB = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod'
GFS_TMAX_LEVELS = (1000, 925, 850, 700, 500)     # column for Kuchera max-T
GFS_CYCLES = (0, 6, 12, 18)

# Fresh forecast snowfall (inches) — white -> blue -> purple -> magenta -> pink.
SNOWFALL_LEVELS = [0.1, 1, 2, 3, 4, 6, 8, 12, 18, 24, 30, 36, 48, 60]
SNOWFALL_COLORS = ['#eaf5ff', '#c4e6fb', '#93cff3', '#63b0e8', '#3f8fd9',
                   '#3a6ecb', '#4451c0', '#6242b4', '#8537a7', '#a83097',
                   '#c72f84', '#e23f86', '#f472b4', '#ffb0d8']


def kuchera_slr(tmax_k):
    """Kuchera & Bacon (2006) snow-to-liquid ratio from the column MAX temperature
    (K). Pivots at 271.16 K (-2 C): colder columns give fluffier (higher-ratio)
    snow, and above the pivot the ratio falls twice as fast toward slush. Clamped
    at 0 so warm columns contribute no accumulation."""
    d = 271.16 - np.asarray(tmax_k, dtype='float64')
    slr = np.where(d >= 0.0, 12.0 + d, 12.0 + 2.0 * d)
    return np.clip(slr, 0.0, None)


def _gfs_resolve_cycle():
    """Newest GFS cycle whose f000 .idx is posted (GFS lands ~3.5-5 h after
    cycle time). Returns a UTC datetime."""
    now = datetime.now(timezone.utc)
    for back in range(0, 2):
        day = now - timedelta(days=back)
        for hh in sorted(GFS_CYCLES, reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=3):
                continue
            url = (f"{GFS_PUB}/gfs.{run:%Y%m%d}/{hh:02d}/atmos/"
                   f"gfs.t{hh:02d}z.pgrb2.0p25.f000.idx")
            try:
                if requests.head(url, timeout=20).status_code == 200:
                    return run
            except Exception:                       # noqa: BLE001
                continue
    raise RuntimeError("No recent GFS 0.25 cycle reachable on NOMADS.")


def _gfs_grib(run, fhr, box):
    """Server-side-subset GFS 0.25 GRIB2 (APCP + CSNOW + column TMP) for one
    forecast hour -> temp-file path. One grib-filter call per step."""
    hh = run.hour
    params = {
        'file': f"gfs.t{hh:02d}z.pgrb2.0p25.f{fhr:03d}",
        'dir': f"/gfs.{run:%Y%m%d}/{hh:02d}/atmos",
        'var_APCP': 'on', 'var_CSNOW': 'on', 'var_TMP': 'on',
        'lev_surface': 'on', 'lev_2_m_above_ground': 'on',
        'subregion': '', 'leftlon': box[0], 'rightlon': box[1],
        'toplat': box[3], 'bottomlat': box[2],
    }
    for mb in GFS_TMAX_LEVELS:
        params[f'lev_{mb}_mb'] = 'on'
    for t in range(3):
        try:
            r = requests.get(GFS_CGI, params=params, headers=_HDRS, timeout=180)
            if r.status_code == 200 and r.content.startswith(b'GRIB'):
                import tempfile
                tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
                tf.write(r.content)
                tf.close()
                return tf.name
        except Exception:                           # noqa: BLE001
            pass
        time.sleep(2.0 * (t + 1))
    raise RuntimeError(f"GFS grib-filter failed for f{fhr:03d}")


def _read_gfs_step(path):
    """Decode one GFS step file with eccodes -> (lon2d, lat2d, apcp_total_mm,
    tmax_k, csnow_frac). apcp is the 0->fhr total (differenced by the caller);
    tmax is the per-cell column max over the isobaric + 2 m temps; csnow is the
    period-averaged snow fraction (0..1) when present, else the instantaneous
    flag. Longitudes are folded 0-360 -> -180..180 for PlateCarree."""
    import eccodes as ec
    lon2d = lat2d = None
    temps = []
    apcp = None
    csnow_avg = csnow_inst = None
    with open(path, 'rb') as f:
        while True:
            gid = ec.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                sn = ec.codes_get(gid, 'shortName')
                ni, nj = ec.codes_get(gid, 'Ni'), ec.codes_get(gid, 'Nj')
                vals = np.asarray(ec.codes_get_array(gid, 'values'),
                                  dtype='float64').reshape(nj, ni)
                try:
                    mv = float(ec.codes_get(gid, 'missingValue'))
                    vals[vals == mv] = np.nan
                except Exception:
                    pass
                vals[np.abs(vals) > 1e15] = np.nan
                if lon2d is None:
                    lon2d = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                    lat2d = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                tol = ec.codes_get(gid, 'typeOfLevel')
                if sn == 't' and tol == 'isobaricInhPa':
                    temps.append(vals)
                elif sn == 't2m' or (sn == 't' and tol == 'heightAboveGround'):
                    temps.append(vals)
                elif sn == 'tp':                    # total precip (accum)
                    start = int(ec.codes_get(gid, 'startStep'))
                    if start == 0 or apcp is None:  # prefer the 0->fhr total
                        apcp = vals
                elif sn == 'csnow':
                    st = ec.codes_get(gid, 'stepType')
                    if st in ('avg', 'average'):
                        csnow_avg = vals
                    else:
                        csnow_inst = vals
            finally:
                ec.codes_release(gid)
    if lon2d is None or apcp is None or not temps:
        raise RuntimeError("GFS step missing APCP/TMP")
    lon2d = ((lon2d + 180.0) % 360.0) - 180.0
    tmax = np.nanmax(np.stack(temps, axis=0), axis=0)
    csnow = csnow_avg if csnow_avg is not None else csnow_inst
    if csnow is None:
        csnow = np.ones_like(apcp)
    csnow = np.clip(np.nan_to_num(csnow, nan=0.0), 0.0, 1.0)
    return lon2d, lat2d, np.nan_to_num(apcp, nan=0.0), tmax, csnow


def _gfs_snow_analysis(region):
    """Global GFS f000 snow-depth + SWE analysis over a region box — the non-CONUS
    counterpart to SNODAS. SNOD is metres, WEASD is kg/m² (= mm); both to inches,
    with the same ice/firn ceiling as SNODAS so runaway ice-sheet values (Greenland,
    high Asia) don't blow up the scale. Returns (lon2d, lat2d, depth_in, swe_in,
    run)."""
    import eccodes as ec
    box = REGIONS[region]['extent']
    run = _gfs_resolve_cycle()
    hh = run.hour
    params = {
        'file': f"gfs.t{hh:02d}z.pgrb2.0p25.f000",
        'dir': f"/gfs.{run:%Y%m%d}/{hh:02d}/atmos",
        'var_SNOD': 'on', 'var_WEASD': 'on', 'lev_surface': 'on',
        'subregion': '', 'leftlon': box[0], 'rightlon': box[1],
        'toplat': box[3], 'bottomlat': box[2],
    }
    path = None
    for t in range(3):
        try:
            rr = requests.get(GFS_CGI, params=params, headers=_HDRS, timeout=180)
            if rr.status_code == 200 and rr.content.startswith(b'GRIB'):
                import tempfile
                tf = tempfile.NamedTemporaryFile(suffix='.grib2', delete=False)
                tf.write(rr.content)
                tf.close()
                path = tf.name
                break
        except Exception:                            # noqa: BLE001
            pass
        time.sleep(2.0 * (t + 1))
    if path is None:
        raise RuntimeError("GFS snow-analysis grib-filter failed")
    lon2d = lat2d = snod = weasd = None
    try:
        with open(path, 'rb') as f:
            while True:
                gid = ec.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    sn = ec.codes_get(gid, 'shortName')
                    ni, nj = ec.codes_get(gid, 'Ni'), ec.codes_get(gid, 'Nj')
                    vals = np.asarray(ec.codes_get_array(gid, 'values'),
                                      dtype='float64').reshape(nj, ni)
                    vals[np.abs(vals) > 1e15] = np.nan
                    if lon2d is None:
                        lon2d = ec.codes_get_array(gid, 'longitudes').reshape(nj, ni)
                        lat2d = ec.codes_get_array(gid, 'latitudes').reshape(nj, ni)
                    if sn in ('sde', 'snod'):
                        snod = vals
                    elif sn in ('sdwe', 'weasd'):
                        weasd = vals
                finally:
                    ec.codes_release(gid)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if snod is None and weasd is None:
        raise RuntimeError("GFS snow analysis returned no SNOD/WEASD")
    lon2d = ((lon2d + 180.0) % 360.0) - 180.0
    depth_in = (snod if snod is not None else np.zeros_like(weasd)) * 39.3701  # m→in
    swe_in = (weasd if weasd is not None else np.zeros_like(snod)) / MM_PER_IN  # mm→in
    depth_in[depth_in > _SND_CEIL_IN['snowdepth']] = np.nan
    swe_in[swe_in > _SND_CEIL_IN['swe']] = np.nan
    return lon2d, lat2d, depth_in, swe_in, run


def accumulate_snowfall(region, hours, run=None):
    """Fetch GFS 6-hourly to `hours` and accumulate forecast snowfall two ways:
    Kuchera-ratio and flat 10:1. Per 6 h step, the fresh liquid (0->t total
    differenced) is turned to snow by SLR x snow-fraction and summed. Returns
    (lon2d, lat2d, snow_kuchera_in, snow_10_in, run, tmax_last)."""
    box = REGIONS[region]['extent']
    if run is None:
        run = _gfs_resolve_cycle()
    steps = list(range(6, hours + 1, 6))
    log.info("GFS %s run, snowfall %s 0-%dh (%d steps)", run.strftime('%Y%m%d%H'),
             region, hours, len(steps))

    # Fetch + decode every step in parallel; accumulation needs order, so store
    # per-step results and difference the running totals afterward.
    from concurrent.futures import ThreadPoolExecutor
    results = {}

    def work(fhr):
        p = _gfs_grib(run, fhr, box)
        try:
            return fhr, _read_gfs_step(p)
        finally:
            try:
                os.unlink(p)
            except OSError:
                pass

    done = 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        for fhr, res in ex.map(lambda h: work(h), steps):
            results[fhr] = res
            done += 1
            print(f"PROGRESS {0.1 + 0.75 * done / len(steps):.3f} "
                  f"GFS f{fhr:03d} ({done}/{len(steps)})", flush=True)

    lon2d = lat2d = None
    snow_k = snow_10 = None
    prev_total = None
    tmax_last = None
    for fhr in steps:
        lon2d, lat2d, apcp_total, tmax, csnow = results[fhr]
        if snow_k is None:
            snow_k = np.zeros_like(apcp_total)
            snow_10 = np.zeros_like(apcp_total)
            prev_total = np.zeros_like(apcp_total)
        liquid = np.clip(apcp_total - prev_total, 0.0, None)     # mm this 6 h
        prev_total = apcp_total
        liquid_in = liquid / MM_PER_IN
        slr = kuchera_slr(tmax)
        snow_k += liquid_in * slr * csnow
        snow_10 += liquid_in * 10.0 * csnow
        tmax_last = tmax
    return lon2d, lat2d, snow_k, snow_10, run, tmax_last


def resolve_cycle_reaching(valid, now=None, head=None):
    """The newest GFS cycle whose file for the LAST step of a snowfall ending
    at `valid` is posted. A cycle fills in over an hour and a half, and
    _gfs_resolve_cycle asks only for f000 -- so for a day-five total it names
    a run whose day five is not there yet."""
    now = now or datetime.now(timezone.utc)
    if head is None:
        def head(url):
            try:
                return requests.head(url, timeout=20).status_code == 200
            except Exception:                       # noqa: BLE001
                return False
    for back in range(0, 3):
        day = now - timedelta(days=back)
        for hh in sorted(GFS_CYCLES, reverse=True):
            run = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if run > now - timedelta(hours=3) or run >= valid:
                continue
            win = snow_window(valid, run)
            if win is None or win[1] > 384:
                continue
            if head(f"{GFS_PUB}/gfs.{run:%Y%m%d}/{hh:02d}/atmos/"
                    f"gfs.t{hh:02d}z.pgrb2.0p25.f{win[1]:03d}.idx"):
                return run
    raise RuntimeError("No posted GFS 0.25 cycle reaches that hour yet.")


def snow_window(valid, run, hours_back=None, step=6):
    """(h0, h1) on the GFS's 6-hour ladder for a snowfall ending at `valid`
    off `run`: h1 is the last whole step at or before the valid time, h0 the
    step `hours_back` before it (None = the run's start). None when there is
    nothing to sum yet."""
    h1 = int((valid - run).total_seconds() // 3600) // step * step
    if h1 < step:
        return None
    h0 = 0 if hours_back is None else max(0, h1 - int(hours_back))
    return (h0, h1) if h1 > h0 else None


def _step_cached(run, fhr, box):
    """One decoded GFS step for one box, kept on disk: a forecast loop asks
    for hour 6 again at every frame after it, and a run's file never
    changes."""
    key = "_".join(f"{v:g}" for v in box).replace("-", "m")
    path = os.path.join(CACHE_DIR, "steps",
                        f"{run:%Y%m%d%H}_f{fhr:03d}_{key}.npz")
    try:
        with np.load(path) as z:
            return tuple(z[k] for k in ("lon", "lat", "apcp", "tmax", "csnow"))
    except (OSError, ValueError, KeyError):
        pass
    p = _gfs_grib(run, fhr, box)
    try:
        got = _read_gfs_step(p)
    finally:
        try:
            os.unlink(p)
        except OSError:
            pass
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part.npz"
        np.savez_compressed(tmp, lon=got[0], lat=got[1], apcp=got[2],
                            tmax=got[3], csnow=got[4])
        os.replace(tmp, path)
        cut = time.time() - 2 * 86400
        for n in os.listdir(os.path.dirname(path)):
            q = os.path.join(os.path.dirname(path), n)
            if os.path.getmtime(q) < cut:
                os.unlink(q)
    except OSError:
        pass
    return got


def accumulate_box(box, h0, h1, run=None):
    """Snowfall over (h0, h1] for ANY box [w, e, s, n] -- the regional chart
    engines borrow this for their own frame (fb_products_extra). The same
    arithmetic as accumulate_snowfall: per 6 h step the fresh liquid (the
    run total, differenced) times the ratio times the snow fraction.
    -> (lon2d, lat2d, kuchera_in, ten_in, run)."""
    if run is None:
        run = _gfs_resolve_cycle()
    box = [max(-180.0, float(box[0])), min(180.0, float(box[1])),
           max(-90.0, float(box[2])), min(90.0, float(box[3]))]
    steps = ([h0] if h0 > 0 else []) + list(range(h0 + 6, h1 + 1, 6))
    from concurrent.futures import ThreadPoolExecutor
    # three at a time: NOMADS refuses a burst, and a loop asks for these
    # steps once (they are on disk for every later frame)
    with ThreadPoolExecutor(max_workers=3) as ex:
        results = dict(zip(steps, ex.map(
            lambda h: _step_cached(run, h, box), steps)))
    lon2d = lat2d = snow_k = snow_10 = prev = None
    for fhr in steps:
        lon2d, lat2d, total, tmax, csnow = results[fhr]
        if fhr == h0:                     # the baseline, not a bucket
            prev = total
            continue
        if snow_k is None:
            snow_k, snow_10 = np.zeros_like(total), np.zeros_like(total)
            prev = np.zeros_like(total) if prev is None else prev
        liquid_in = np.clip(total - prev, 0.0, None) / MM_PER_IN
        prev = total
        snow_k += liquid_in * kuchera_slr(tmax) * csnow
        snow_10 += liquid_in * 10.0 * csnow
    return lon2d, lat2d, snow_k, snow_10, run


def _render_snowfall(kind, region, hours, output):
    r = REGIONS[region]
    extent = r['extent']
    lon2d, lat2d, snow_k, snow_10, run, _ = accumulate_snowfall(region, hours)
    field = snow_k if kind == 'snowfall' else snow_10
    print("PROGRESS 0.9 rendering", flush=True)

    cmap, norm = _snow_cmap(SNOWFALL_LEVELS, SNOWFALL_COLORS)
    fig, ax, geom = _base_map(extent, us_overlay=(r.get('src') != 'gfs'))
    field = np.where(field >= SNOWFALL_LEVELS[0], field, np.nan)
    mesh = ax.pcolormesh(lon2d, lat2d, field, cmap=cmap, norm=norm,
                         transform=ccrs.PlateCarree(), zorder=3, shading='nearest')
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ticks = list(SNOWFALL_LEVELS)
    _glass_cbar(fig, geom, mesh, 0.12, 0.76, 'Accumulated snowfall (in)',
                ticks=ticks, ticklabels=[f"{t:g}" for t in ticks], extend='max')

    mx = float(np.nanmax(field)) if np.any(np.isfinite(field)) else 0.0
    ratio = 'Kuchera variable ratio' if kind == 'snowfall' else 'flat 10:1 ratio'
    valid = run + timedelta(hours=hours)
    main = (f"GFS Forecast Snowfall — {r['name']}\n"
            f"{ratio}  ·  {run:%d %b %HZ} run  ·  0-{hours} h "
            f"(valid {valid:%a %d %b %HZ})")
    bits = [f"max {mx:.1f} in", f"snow-to-liquid: {ratio.split(' ')[0]}",
            "src: NOAA GFS 0.25"]
    return _finish(fig, ax, geom, main, bits, output)


def render_snowfall(region='conus', hours=72, output=None):
    return _render_snowfall('snowfall', region, hours,
                            output or os.path.join(OUTPUT_DIR, f"snow_snowfall_{region}.png"))


def render_snow10(region='conus', hours=72, output=None):
    return _render_snowfall('snow10', region, hours,
                            output or os.path.join(OUTPUT_DIR, f"snow_snow10_{region}.png"))


# ===========================================================================
# IMS SNOW AND ICE COVER  (the analysts' own map of where it is)
# ===========================================================================
# SNODAS is a model of how DEEP the snow is over the CONUS; the IMS is the
# U.S. National Ice Center's daily analyst-drawn map of WHERE snow and ice ARE,
# over the whole Northern Hemisphere at 4 km -- satellites, stations and a
# person deciding. Five categories, of which two are drawn: snow on land, and
# ice on the sea or a lake. It answers a different question (extent, not
# depth), reaches every region here but the southern one, and is the field the
# operational models themselves are given as their snow and ice mask.
IMS_DIR = 'https://noaadata.apps.nsidc.org/NOAA/G02156/netcdf/4km/{y}/'
IMS_FILE = 'ims{y}{doy:03d}_4km_v1.3.nc.gz'
IMS_SNOW, IMS_ICE, IMS_LAND, IMS_WATER = 4, 3, 2, 1
_IMS_GLOBE = ccrs.Globe(semimajor_axis=6378137.0, semiminor_axis=6356257.0)
IMS_CRS = ccrs.NorthPolarStereo(central_longitude=-80.0,
                                true_scale_latitude=60.0, globe=_IMS_GLOBE)


def fetch_ims(max_back=6):
    """The newest posted IMS day -> (categories int8 [y, x], x_m, y_m, day).
    Half a megabyte gzipped; the day's file lands in the evening UTC."""
    import netCDF4
    import tempfile
    now = datetime.now(timezone.utc)
    last = None
    for back in range(0, max_back + 1):
        day = now - timedelta(days=back)
        url = (IMS_DIR.format(y=day.year)
               + IMS_FILE.format(y=day.year, doy=day.timetuple().tm_yday))
        try:
            r = requests.get(url, timeout=90)
            if r.status_code != 200:
                continue
            raw = gzip.decompress(r.content)
        except Exception as e:                                 # noqa: BLE001
            last = e
            continue
        tf = tempfile.NamedTemporaryFile(suffix='.nc', delete=False)
        tf.write(raw); tf.close()
        try:
            ds = netCDF4.Dataset(tf.name)
            try:
                v = ds.variables['IMS_Surface_Values']
                v.set_auto_mask(False)
                cat = np.asarray(v[0], dtype='int8')
                x = np.asarray(ds.variables['x'][:], dtype='float64')
                y = np.asarray(ds.variables['y'][:], dtype='float64')
            finally:
                ds.close()
        finally:
            os.unlink(tf.name)
        return cat, x, y, day
    raise RuntimeError(f"No IMS snow and ice file in the last {max_back} days"
                       + (f" ({last})" if last else ""))


def ims_window(cat, x, y, extent):
    """The piece of the hemisphere grid that covers a lon/lat box -> (sub,
    [x0, x1, y0, y1] in projected metres). The box's EDGE is projected, not
    its corners: on a polar grid the corners of a lat/lon box are not the
    extremes of it."""
    w, e, so, no = extent
    n = 60
    lon = np.r_[np.linspace(w, e, n), np.full(n, e), np.linspace(e, w, n),
                np.full(n, w)]
    lat = np.r_[np.full(n, so), np.linspace(so, no, n), np.full(n, no),
                np.linspace(no, so, n)]
    pts = IMS_CRS.transform_points(ccrs.PlateCarree(), lon, lat)
    xs, ys = pts[:, 0], pts[:, 1]
    ok = np.isfinite(xs) & np.isfinite(ys)
    if not ok.any():
        raise ValueError("this box is outside the IMS's hemisphere")
    # a box that reaches the pole side contains the pole's neighborhood too
    x0, x1, y0, y1 = xs[ok].min(), xs[ok].max(), ys[ok].min(), ys[ok].max()
    if no >= 89.0 or (e - w) >= 300.0:
        x0, x1, y0, y1 = min(x0, -2e5), max(x1, 2e5), min(y0, -2e5), max(y1, 2e5)
    i0, i1 = np.searchsorted(x, [x0, x1])
    j0, j1 = np.searchsorted(y, [y0, y1])
    i0, j0 = max(i0 - 2, 0), max(j0 - 2, 0)
    i1, j1 = min(i1 + 2, x.size - 1), min(j1 + 2, y.size - 1)
    half = 0.5 * float(x[1] - x[0])
    return (cat[j0:j1 + 1, i0:i1 + 1],
            [x[i0] - half, x[i1] + half, y[j0] - half, y[j1] + half])


def render_ims(region='conus', output=None):
    r = REGIONS[region]
    extent = r['extent']
    if extent[3] <= 0:
        raise SystemExit("The IMS maps the Northern Hemisphere; this region "
                         "is south of it.")
    output = output or os.path.join(OUTPUT_DIR, f"snow_ims_{region}.png")
    print("PROGRESS 0.2 fetching IMS", flush=True)
    cat, x, y, day = fetch_ims()
    sub, imx = ims_window(cat, x, y, extent)
    fig, ax, geom = _base_map(extent, us_overlay=(r.get('src') != 'gfs'))
    print("PROGRESS 0.85 rendering", flush=True)
    cmap = mcolors.ListedColormap([(0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0),
                                   '#7fdcff', '#ffffff'])
    ax.imshow(sub, extent=imx, origin='lower', transform=IMS_CRS, cmap=cmap,
              norm=mcolors.BoundaryNorm([-0.5, 0.5, 1.5, 2.5, 3.5, 4.5], 5),
              interpolation='nearest', zorder=3, alpha=0.92)
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    land = int(((sub == IMS_SNOW) | (sub == IMS_LAND)).sum())
    water = int(((sub == IMS_ICE) | (sub == IMS_WATER)).sum())
    snow_pc = 100.0 * int((sub == IMS_SNOW).sum()) / land if land else 0.0
    ice_pc = 100.0 * int((sub == IMS_ICE).sum()) / water if water else 0.0
    ax.legend(handles=[
        Line2D([], [], marker='s', linestyle='', markersize=11,
               markerfacecolor='#ffffff', markeredgecolor='black',
               label='snow on land'),
        Line2D([], [], marker='s', linestyle='', markersize=11,
               markerfacecolor='#7fdcff', markeredgecolor='black',
               label='sea or lake ice')],
        loc='lower left', fontsize=9, framealpha=0.85, facecolor='#11161d',
        edgecolor='black', labelcolor='white').set_zorder(12)
    main = (f"IMS Snow and Ice Cover — {r['name']}\n"
            f"U.S. National Ice Center analysis, 4 km  ·  valid {day:%d %b %Y}")
    bits = [f"snow on {snow_pc:.1f}% of the land in frame",
            f"ice on {ice_pc:.1f}% of the water", "src: USNIC IMS via NSIDC"]
    return _finish(fig, ax, geom, main, bits, output)


# ===========================================================================
# NOHRSC OBSERVED SNOWFALL  (what actually fell)
# ===========================================================================
# SNODAS says how deep the pack is, the GFS says what may come, the IMS says
# where snow lies. None of them says what FELL -- and NOHRSC's National
# Snowfall Analysis does: observer and station reports (CoCoRaHS, COOP, NWS
# spotters) analyzed onto a 0.04 degree CONUS grid over the last 24, 48 and
# 72 hours, and summed since the first of October for the season. The chart to
# verify a forecast against, and -- for the season -- the one that answers
# "how has this winter been" with a number.
NSA_DIR = 'https://www.nohrsc.noaa.gov/snowfall_v2/data/{ym}/'
# product -> (what to look for in the month's listing, words)
NSA_KINDS = {
    'obsnow24': (r'sfav2_CONUS_24h_(\d{10})\.nc', 'Last 24 Hours'),
    'obsnow72': (r'sfav2_CONUS_72h_(\d{10})\.nc', 'Last 72 Hours'),
    'obsnowseason': (r'sfav2_CONUS_(\d{10})_to_(\d{10})\.nc',
                     'Season to Date'),
}
SEASON_LEVELS = [1, 6, 12, 24, 36, 48, 72, 96, 144, 200, 300, 400, 600, 900]


def fetch_nsa(kind):
    """The newest analysis of this kind -> (inches [lat, lon], lat1d, lon1d,
    start datetime | None, end datetime). This month's folder, then last
    month's: on the first of a month the new folder is still empty."""
    import re as _re
    import tempfile
    import netCDF4
    pat, _words = NSA_KINDS[kind]
    now = datetime.now(timezone.utc)
    months = [now, now.replace(day=1) - timedelta(days=1)]
    for m in months:
        base = NSA_DIR.format(ym=m.strftime('%Y%m'))
        try:
            r = requests.get(base, timeout=60)
            if r.status_code != 200:
                continue
        except Exception:                                      # noqa: BLE001
            continue
        hits = sorted({h if isinstance(h, tuple) else (h,)
                       for h in _re.findall(pat, r.text)}, key=lambda t: t[-1])
        if not hits:
            continue
        stamps = hits[-1]                      # newest by its END time
        fname = (f"sfav2_CONUS_{stamps[0]}_to_{stamps[1]}.nc"
                 if len(stamps) == 2 else
                 f"sfav2_CONUS_{kind[6:]}h_{stamps[0]}.nc")
        rr = requests.get(base + fname, timeout=180)
        rr.raise_for_status()
        tf = tempfile.NamedTemporaryFile(suffix='.nc', delete=False)
        tf.write(rr.content); tf.close()
        try:
            ds = netCDF4.Dataset(tf.name)
            try:
                d = np.ma.filled(ds.variables['Data'][:].astype('float64'),
                                 np.nan)
                lat = np.asarray(ds.variables['lat'][:], dtype='float64')
                lon = np.asarray(ds.variables['lon'][:], dtype='float64')
            finally:
                ds.close()
        finally:
            os.unlink(tf.name)
        d[d < 0] = np.nan
        to_dt = lambda t: datetime.strptime(t, '%Y%m%d%H').replace(  # noqa: E731
            tzinfo=timezone.utc)
        return (d * 39.3701, lat, lon,
                to_dt(stamps[0]) if len(stamps) == 2 else None,
                to_dt(stamps[-1]))
    raise RuntimeError("NOHRSC posted no snowfall analysis this month or last.")


def _render_nsa(kind, region, output):
    r = REGIONS[region]
    if r.get('src') == 'gfs':
        raise SystemExit("The National Snowfall Analysis covers the CONUS; "
                         "pick one of the U.S. regions.")
    extent = r['extent']
    words = NSA_KINDS[kind][1]
    print("PROGRESS 0.2 fetching NOHRSC snowfall analysis", flush=True)
    inches, lat, lon, start, end = fetch_nsa(kind)
    season = kind == 'obsnowseason'
    levels = SEASON_LEVELS if season else SNOWFALL_LEVELS
    # one ramp for both ladders: the season's fourteen rungs take the same
    # fourteen colors the 72-hour chart's do
    cmap, norm = _snow_cmap(levels, SNOWFALL_COLORS)
    fig, ax, geom = _base_map(extent, us_overlay=True)
    print("PROGRESS 0.85 rendering", flush=True)
    lon2d, lat2d = np.meshgrid(lon, lat)
    inside = ((lon2d >= extent[0]) & (lon2d <= extent[1])
              & (lat2d >= extent[2]) & (lat2d <= extent[3]))
    field = np.where(inches >= levels[0], inches, np.nan)
    mesh = ax.pcolormesh(lon, lat, field, cmap=cmap, norm=norm,
                         transform=ccrs.PlateCarree(), zorder=3,
                         shading='nearest')
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ticks = list(levels)
    _glass_cbar(fig, geom, mesh, 0.12, 0.76, 'Observed snowfall (in)',
                ticks=ticks, ticklabels=[f"{t:g}" for t in ticks], extend='max')
    in_frame = np.where(inside, inches, np.nan)
    mx = float(np.nanmax(in_frame)) if np.isfinite(in_frame).any() else 0.0
    cover = (100.0 * float((in_frame >= levels[0]).sum())
             / max(int(np.isfinite(in_frame).sum()), 1))
    span = (f"{start:%d %b %Y} \u2192 {end:%d %b %Y %HZ}" if start is not None
            else f"ending {end:%a %d %b %Y %HZ}")
    main = (f"Observed Snowfall, {words} \u2014 {r['name']}\n"
            f"NOAA NOHRSC National Snowfall Analysis  \u00b7  {span}")
    bits = [(f"max {mx:.0f} in" if season else f"max {mx:.1f} in"),
            f"{levels[0]:g} in or more over {cover:.1f}% of the area",
            "src: NOAA NOHRSC"]
    return _finish(fig, ax, geom, main, bits, output)


def render_obsnow24(region='conus', output=None):
    return _render_nsa('obsnow24', region, output or os.path.join(
        OUTPUT_DIR, f"snow_obsnow24_{region}.png"))


def render_obsnow72(region='conus', output=None):
    return _render_nsa('obsnow72', region, output or os.path.join(
        OUTPUT_DIR, f"snow_obsnow72_{region}.png"))


def render_obsnowseason(region='conus', output=None):
    return _render_nsa('obsnowseason', region, output or os.path.join(
        OUTPUT_DIR, f"snow_obsnowseason_{region}.png"))


_PRODUCTS = {
    'obsnow24': render_obsnow24,
    'obsnow72': render_obsnow72,
    'obsnowseason': render_obsnowseason,
    'ims': render_ims,
    'snowdepth': render_snowdepth,
    'swe': render_swe,
    'snowfall': render_snowfall,
    'snow10': render_snow10,
}


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte SNODAS snow + GFS snowfall maps.")
    p.add_argument('product', choices=list(_PRODUCTS) + ['regions'])
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--region', default='conus', choices=list(REGIONS))
    p.add_argument('--hours', type=int, default=72,
                   help="forecast length for snowfall/snow10 (6-hourly, <=180)")
    args = p.parse_args(argv)
    if args.product == 'regions':
        for k, v in REGIONS.items():
            print(f"  {k:10s} {str(v['extent']):26s} {v['name']}")
        return
    if args.product in ('snowfall', 'snow10'):
        hours = max(6, min(180, args.hours - args.hours % 6))
        _PRODUCTS[args.product](region=args.region, hours=hours, output=args.output)
    else:
        _PRODUCTS[args.product](region=args.region, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
