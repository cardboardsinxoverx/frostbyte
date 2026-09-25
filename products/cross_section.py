#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Cross-Section Plotting Script for GFS / RAP / HRRR Data.
Refitted for FrostByte Dark Theme Aesthetics with Global Smart Routing and Topography Masking.

Routes may have any number of waypoints (ICAO or lat,lon); legs are stitched
along great circles with an along-track nautical-mile axis. Valid time is
selectable (--date/--time) against the THREDDS 'Best' collections, and
--animate loops forecast hours into a frame set + optional ffmpeg MP4 that
the FrostByte GUI animation player picks up via the ANIM_* manifest.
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
import re
import sys
import shutil
import subprocess
import logging
import fb_paths
import argparse
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
import matplotlib.ticker as ticker
import numpy as np
import fb_banner        # broadcast banner (shared house header)
import xarray as xr
import metpy.calc as mpcalc
from metpy.interpolate import cross_section
import cartopy.crs as ccrs
import cartopy.feature as cfeature
from datetime import datetime, timezone, timedelta
from siphon.catalog import TDSCatalog
from siphon.ncss import NCSS
from matplotlib.patches import Patch
from matplotlib.lines import Line2D
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.transforms import blended_transform_factory
from pyproj import Geod, Transformer
import requests
import scipy.ndimage as ndimage
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

# --- Standalone FrostByte Logging Configuration ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger('CrossSectionScript')

# --- FrostByte glass theme (shared engine in weather_maps.py) ---
# Optional: the script still runs standalone (plain header) if the engine
# is missing or moves.
try:
    from weather_maps import (draw_glass_map_header, glassify_colorbar,
                              style_axes_blue_border)
    HAVE_GLASS = True
except Exception as _e:
    HAVE_GLASS = False
    logger.warning(f"Glass theme unavailable ({_e}); using plain header.")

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
    'axes.facecolor': AXES_BG_COLOR
})

# Moisture colormap tuned for the dark theme: dry air recedes into the panel
# background, saturated air glows. Swap back to 'YlGnBu' here if preferred.
RH_CMAP = LinearSegmentedColormap.from_list('fb_moisture', [
    (0.00, '#2B2A2E'),
    (0.25, '#4A3F30'),
    (0.45, '#4A4A4A'),
    (0.60, '#3D7A8C'),
    (0.80, '#3FB2DA'),
    (1.00, '#A9EDFF'),
])

# --- Where the hazard key sits ---
# The key rides in the right margin, beside the section. This figure is saved
# with bbox_inches='tight', so an artist hanging past the figure's right edge
# GROWS the saved canvas -- and nothing the suite paints can reach that new
# strip: the anti-tamper texture is an axes across [0, 1] in figure coords and
# the banner bleeds to the same edges. Hanging the key off the panel
# (bbox_to_anchor=(1.02, 1)) put its right edge at x=1.03, which printed a flat
# 66 px band of bare facecolor -- no texture, no micro-text, no banner -- down
# the side of every chart, and clipped the same 14% off the key on the
# fixed-canvas animation frames. So the key's right edge is pinned INSIDE the
# canvas and the panel column gives up whatever width the key needs; it grows a
# row per hazard present in the section, so that width is measured, not assumed.
KEY_RIGHT = 0.985       # figure fraction the key's right edge is pinned to
KEY_GAP = 0.012         # clear air between the panel column and the key
PANEL_RIGHT = 0.86      # nominal right edge of the panel column

# --- The vertical budget, in inches ---
# Every band between the panels is chrome of a KNOWN height: the run line over
# the section, three-line nm/lat/lon tick labels under each panel, the colorbar
# and its label, the credit line at the foot. Left to the 4x4 grid's row ratios
# and hspace, that arithmetic came out as 1.7 in of dead background between the
# colorbar and the shear panel -- and a run line with no allowance at all above
# the section, so the banner painted straight over it. The panels are seated on
# this budget instead, and the canvas is only as tall as the budget needs.
FIG_SIZE = (16.0, 11.0)
TITLE_IN = 0.30         # the model-run line above the section
BANNER_GAP_IN = 0.16    # clear air under the house banner
TICKLABELS_IN = 0.68    # the three-line nm/lat/lon labels under a panel
CBAR_IN = 0.20          # the RH colorbar's own thickness
CBAR_LABEL_IN = 0.52    # its ticks and 'Relative Humidity (%)'
AXIS_LABEL_IN = 0.34    # 'Along-Track Distance (nm)'
FOOTER_IN = 0.36        # the FrostByte credit line at the foot
SHEAR_IN = 1.70         # the shear panel
INSET_TITLE_IN = 0.30   # 'Flight Track Orientation' over the track inset

LEVELS_HPA = [1000, 850, 700, 500, 300, 250, 200, 150, 100]

AVIATION_LABELS = [
    '1000 hPa (Sfc)', '850 hPa (FL050)', '700 hPa (FL100)',
    '500 hPa (FL180)', '300 hPa (FL300)', '250 hPa (FL340)',
    '200 hPa (FL390)', '150 hPa (FL450)', '100 hPa (FL530)'
]

COMMON_VARS = ('Geopotential_height_isobaric', 'u-component_of_wind_isobaric',
               'v-component_of_wind_isobaric', 'Temperature_isobaric', 'Pressure_surface')

# HRRR's THREDDS feed has no isobaric RH; it does carry isobaric dewpoint,
# from which RH is derived (Magnus) at plot time. Strides thin the request
# so a 3-km grid over a multi-state box stays a sane download.
MODELS = {
    'gfs': {
        'catalog': 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/GFS/Global_0p25deg/catalog.xml',
        'title': 'GFS', 'variables': COMMON_VARS + ('Relative_humidity_isobaric',),
        'stride': 1, 'bounds': None, 'anim_step': 3,
    },
    'rap': {
        'catalog': 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/RAP/CONUS_13km/catalog.xml',
        'title': 'RAP 13km', 'variables': COMMON_VARS + ('Relative_humidity_isobaric',),
        'stride': 1, 'bounds': (16.0, 58.0, -140.0, -57.0), 'anim_step': 1,
    },
    'hrrr': {
        'catalog': 'https://thredds.ucar.edu/thredds/catalog/grib/NCEP/HRRR/CONUS_2p5km/catalog.xml',
        'title': 'HRRR 2.5km', 'variables': COMMON_VARS + ('Dewpoint_temperature_isobaric',),
        'stride': 4, 'bounds': (21.0, 53.0, -134.5, -60.5), 'anim_step': 1,
    },
}

GEOD = Geod(ellps='WGS84')
M_PER_NM = 1852.0

# Richardson-number gating for the shear-only turbulence fallback: full weight
# below RI_CRIT (dynamic instability), fading to zero by RI_STABLE where the
# flow is stable enough that strong shear stays laminar.
RI_CRIT = 0.25
RI_STABLE = 2.0

# Ellrod TI mode (vertical shear x horizontal deformation, in 1e-7 s^-2) uses a
# gentler Ri modulation: TI is the operational CAT index and already needs
# deformation forcing, so stable layers are de-emphasized (down to a floor)
# rather than zeroed — model-resolved Ri on jet flanks often sits at 1-4 even
# in real CAT.
TI_RI_FULL = 1.0
TI_RI_ZERO = 4.0
TI_GATE_FLOOR = 0.3

def progress(frac, msg):
    print(f"PROGRESS {frac:.2f} {msg}", flush=True)

def get_model_ncss(model_key, first_time, last_time=None):
    """Connect to the model's 'Best' time-series NCSS and span-check the
    requested valid time(s). Returns (ncss, begin, end)."""
    model = MODELS[model_key]
    logger.info(f"Accessing {model['title']} catalog to fetch dataset...")
    try:
        catalog = TDSCatalog(model['catalog'])
        # The 'Best' time series merges every retained run onto one valid-time
        # axis, so a single query.time() resolves past, present, and forecast.
        best_name = next((n for n in catalog.datasets if 'Best' in n), None)
        dataset = catalog.datasets[best_name] if best_name else list(catalog.datasets.values())[0]
        ncss_url = dataset.access_urls['NetcdfSubset']
        logger.info(f"Connected to NCSS: {ncss_url}")
        ncss = NCSS(ncss_url)
    except Exception as e:
        logger.error(f"Couldn't reach the {model['title']} data server: {e}")
        raise

    begin = end = None
    try:
        span = ncss.metadata.time_span
        begin = datetime.fromisoformat(span['begin'].replace('Z', '+00:00'))
        end = datetime.fromisoformat(span['end'].replace('Z', '+00:00'))
        if first_time < begin:
            raise ValueError(
                f"Requested time {first_time:%Y-%m-%d %H%MZ} predates the {model['title']} "
                f"THREDDS archive (oldest available: {begin:%Y-%m-%d %H%MZ}).")
        if (last_time or first_time) > end and first_time > end:
            raise ValueError(
                f"Requested time {first_time:%Y-%m-%d %H%MZ} is beyond the latest run's "
                f"forecast range (ends {end:%Y-%m-%d %H%MZ}).")
        logger.info(f"Target valid time {first_time:%Y-%m-%d %H%MZ} is within "
                    f"dataset span {begin:%Y-%m-%d %H%MZ} to {end:%Y-%m-%d %H%MZ}.")
    except ValueError:
        raise
    except Exception as e:
        logger.warning(f"Could not verify dataset time span ({e}); proceeding anyway.")

    return ncss, begin, end

def choose_lon_space(lons):
    """Pick the longitude numbering (0-360 vs -180..180) that keeps the whole
    route's spread smallest, so dateline and prime-meridian routes both work."""
    lons_180 = [((l + 180) % 360) - 180 for l in lons]
    lons_360 = [l % 360 for l in lons]
    span_180 = max(lons_180) - min(lons_180)
    span_360 = max(lons_360) - min(lons_360)
    if span_360 < span_180:
        logger.info("Pacific/Dateline route detected. Using 0-360 numerical space.")
        return lons_360, True
    logger.info("Atlantic/Prime Meridian route detected. Using -180 to 180 numerical space.")
    return lons_180, False

def route_bbox(waypoints, use_360, pad=3.0):
    """Bounding box that covers the actual great-circle path (which can bulge
    poleward well beyond the waypoints on long east-west legs)."""
    lats = [w['lat'] for w in waypoints]
    lons = [w['lon'] for w in waypoints]
    for a, b in zip(waypoints[:-1], waypoints[1:]):
        for lon, lat in GEOD.npts(a['lon'], a['lat'], b['lon'], b['lat'], 50):
            lats.append(lat)
            lons.append(lon)
    if use_360:
        lons = [l % 360 for l in lons]
    else:
        lons = [((l + 180) % 360) - 180 for l in lons]
    return (min(lats) - pad, max(lats) + pad, min(lons) - pad, max(lons) + pad)

def unify_isobaric_levels(ds):
    """Some feeds (HRRR) put different variables on different isobaric axes
    (e.g. heights on 4 levels, winds on 5); trim everything to the shared
    levels on a single vertical dim so the section math lines up."""
    iso_vars = {}
    for v in ds.data_vars:
        d = next((x for x in ds[v].dims if 'isobaric' in x), None)
        if d:
            iso_vars[v] = d
    dims = sorted(set(iso_vars.values()))
    if len(dims) <= 1:
        return ds
    common = sorted(set.intersection(*[set(np.asarray(ds[d].values, dtype=float).tolist()) for d in dims]))
    if len(common) < 2:
        raise ValueError("No shared isobaric levels across the requested variables.")
    ref = dims[0]
    ds = ds.sel({d: common for d in dims})
    for v, d in iso_vars.items():
        if d != ref:
            ds[v] = ds[v].rename({d: ref})
    ds = ds.drop_vars([d for d in dims if d != ref], errors='ignore')
    logger.info(f"Unified {len(dims)} isobaric axes onto {len(common)} shared levels.")
    return ds

def add_deformation(ds):
    """Total horizontal deformation on the native grid, for the Ellrod TI.
    Must run before the section is cut — the slice alone has no cross-track
    information to take horizontal derivatives from."""
    try:
        if 'latitude' not in ds.coords:
            ds = ds.metpy.assign_latitude_longitude()
        u = ds['u-component_of_wind_isobaric']
        v = ds['v-component_of_wind_isobaric']
        ds['total_deformation'] = mpcalc.total_deformation(u, v).metpy.dequantify()
        logger.info("Computed total deformation for Ellrod TI.")
    except Exception as e:
        logger.warning(f"Deformation calc failed ({e}); turbulence falls back to Ri-gated shear.")
    return ds

def download_data(ncss, bbox, target_time, variables, use_360, stride=1):
    logger.info("Requesting cross-section flight-path bounding box from server...")
    query = ncss.query()

    min_lat, max_lat, min_lon, max_lon = bbox
    query.lonlat_box(west=min_lon, east=max_lon, south=min_lat, north=max_lat)
    query.time(target_time)
    query.accept('netcdf4')
    query.variables(*variables)
    if stride > 1:
        query.add_query_parameter(horizStride=stride)

    try:
        data_raw = ncss.get_data(query)
        store = xr.backends.NetCDF4DataStore(data_raw)
        ds = xr.open_dataset(store).metpy.parse_cf()
        ds = unify_isobaric_levels(ds)
        ds = add_deformation(ds)

        # Lat/lon grids (GFS) get their longitudes conditioned into the chosen
        # numbering; projected CONUS grids (RAP/HRRR x/y) are left alone.
        if 'longitude' in ds.coords and ds['longitude'].ndim == 1:
            if use_360:
                ds = ds.assign_coords(longitude=(ds.longitude % 360))
            else:
                ds = ds.assign_coords(longitude=(((ds.longitude + 180) % 360) - 180))
            ds = ds.sortby('longitude')

        logger.info("Data successfully conditioned and parsed into memory.")
        return ds
    except Exception as e:
        logger.error(f"Couldn't download the data for this cross-section: {e}")
        raise

def resolve_location_string(lat, lon):
    norm_lon = lon
    if norm_lon > 180:
        norm_lon -= 360

    lat_dir = 'N' if lat >= 0 else 'S'
    lon_dir = 'E' if norm_lon >= 0 else 'W'

    return f"{abs(lat):.2f}°{lat_dir}/{abs(norm_lon):.2f}°{lon_dir}"

def coord_tag(waypoints):
    def fmt(w):
        return (f"{abs(w['lat']):.0f}{'N' if w['lat'] >= 0 else 'S'}_"
                f"{abs(w['lon']):.0f}{'E' if w['lon'] >= 0 else 'W'}")
    tag = f"{fmt(waypoints[0])}_to_{fmt(waypoints[-1])}"
    if len(waypoints) > 2:
        tag += f"_via{len(waypoints) - 2}"
    return tag

def estimate_tropopause(TMP, HGT, isobaric_pa):
    """WMO-style first tropopause per column: lowest level at/above 500 hPa
    where the lapse rate falls to <=2 K/km and averages <=2 K/km for the 2 km
    above it. Returns a smoothed hPa curve, or None when it can't be found
    (e.g. feeds whose data stops below the tropopause)."""
    if np.nanmin(isobaric_pa) > 30000:
        return None
    num_pts = TMP.shape[1]
    trop_hpa = np.full(num_pts, np.nan)
    for i in range(num_pts):
        h = HGT[:, i]
        if np.isnan(h).all():
            continue
        order = np.argsort(h)
        hs = h[order]
        ts = TMP[:, i][order]
        ps = isobaric_pa[order] / 100.0
        lapse = -np.gradient(ts, hs) * 1000.0
        for k in np.where((ps <= 500.0) & (lapse <= 2.0))[0]:
            layer = (hs > hs[k]) & (hs <= hs[k] + 2000.0)
            if not layer.any() or np.nanmean(lapse[layer]) <= 2.0:
                trop_hpa[i] = ps[k]
                break
    good = np.isfinite(trop_hpa)
    if good.sum() < num_pts * 0.5:
        return None
    idx = np.arange(num_pts)
    trop_hpa = np.interp(idx, idx[good], trop_hpa[good])
    return ndimage.gaussian_filter1d(trop_hpa, sigma=5.0)

def fit_panels_to_key(fig, ax, leg, colorbar=None):
    """Pull the panel column in until it clears the key, and take the colorbar
    with it.

    The key is pinned in figure coordinates (see KEY_RIGHT), so it can never
    hang off the canvas; what varies is how WIDE it comes out -- a section
    carrying icing, CAT, shear and contrails runs eight rows longer than a
    quiet one, and the CAT labels are the longest strings on the figure.
    Measuring the drawn key and handing the panels the rest keeps both on the
    textured background at any key size. Returns the key's box in figure
    coordinates (the track inset is seated under it), or None if it could not
    be measured. Never raises: an unfitted panel is cosmetic, an exception here
    loses the chart."""
    try:
        try:
            renderer = fig.canvas.get_renderer()   # measure without a full render
        except AttributeError:
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
        key = leg.get_window_extent(renderer).transformed(fig.transFigure.inverted())
        right = min(PANEL_RIGHT, max(key.x0 - KEY_GAP, 0.5))
        if right < ax.get_position().x1 - 1e-4:
            fig.subplots_adjust(right=right)
        if colorbar is not None:
            # fig.colorbar(ax=...) sizes itself off the axes box as it was at
            # creation time; re-seat it under the panel's final width.
            pos, cb = ax.get_position(), colorbar.ax.get_position()
            colorbar.ax.set_position([pos.x0, cb.y0, pos.width, cb.height])
        return key
    except Exception as e:
        logger.warning(f"Key fit skipped ({e}); panel keeps its nominal width.")
        return None

def stack_panels(fig, ax1, colorbar, ax2, ax_inset, key=None):
    """Seat the panels on the inch budget above, bottom-up.

    The two panels share the along-track axis, so they are seated on the same
    x-box as well: the grid's 3-of-4 shear panel drew the same distances at a
    different scale from the section right above it, and left the margin under
    the key empty. Full width for the shear trace, and the track inset moves
    into that margin, under the key.

    Horizontal placement is whatever fit_panels_to_key settled on; only the
    y-boxes are set here. Never raises -- a chart with the old spacing beats no
    chart at all."""
    try:
        fh = fig.get_size_inches()[1]
        head = (fb_banner.default_h_in(fig) if fb_banner.banner_enabled()
                else 0.11 * fh)                  # legacy gel bar + its byline
        section_top = fh - (head + BANNER_GAP_IN + TITLE_IN)
        shear_y = FOOTER_IN + AXIS_LABEL_IN + TICKLABELS_IN
        cbar_y = shear_y + SHEAR_IN + CBAR_LABEL_IN
        section_y = cbar_y + CBAR_IN + TICKLABELS_IN

        panel = ax1.get_position()

        def seat(ax, x0, width, y_in, h_in):
            ax.set_position([x0, y_in / fh, width, max(h_in, 0.2) / fh])

        seat(ax1, panel.x0, panel.width, section_y, section_top - section_y)
        if colorbar is not None:
            seat(colorbar.ax, panel.x0, panel.width, cbar_y, CBAR_IN)
        seat(ax2, panel.x0, panel.width, shear_y, SHEAR_IN)
        if ax_inset is not None:
            # Under the key, in the margin the shear panel just gave back. The
            # inset is fixed-aspect, so this is the box it centers itself in.
            x0 = key.x0 if key is not None else panel.x1 + KEY_GAP
            width = (key.width if key is not None else KEY_RIGHT - x0)
            seat(ax_inset, x0, width, shear_y, SHEAR_IN - INSET_TITLE_IN)
    except Exception as e:
        logger.warning(f"Panel stack skipped ({e}); falling back to grid spacing.")

def generate_plot(ds, waypoints, calc_lons, model_key, steps=500, output_file='cross_section.png',
                  requested_time=None, frame_path=None):
    logger.info("Processing cross-section interpolation vectors...")
    model = MODELS[model_key]

    # --- STITCH LEGS ALONG THE ROUTE ---
    leg_dists = [GEOD.inv(a['lon'], a['lat'], b['lon'], b['lat'])[2]
                 for a, b in zip(waypoints[:-1], waypoints[1:])]
    total_dist = sum(leg_dists)
    leg_steps = [max(10, int(round(steps * d / total_dist))) for d in leg_dists]

    segments = []
    for i, n in enumerate(leg_steps):
        start_pt = (waypoints[i]['lat'], calc_lons[i])
        end_pt = (waypoints[i + 1]['lat'], calc_lons[i + 1])
        seg = cross_section(ds, start_pt, end_pt, steps=n).squeeze()
        if segments:
            seg = seg.isel(index=slice(1, None))  # waypoint itself already ends the prior leg
        segments.append(seg)

    wp_indices = [0]
    acc = 0
    for seg in segments:
        acc += seg.sizes['index']
        wp_indices.append(acc - 1)
    cross = segments[0] if len(segments) == 1 else xr.concat(segments, dim='index', data_vars='all')

    # --- XARRAY NATIVE EXTRACTION ---
    vert_col = [col for col in cross.coords if 'isobaric' in col][0]

    isobaric_vals = cross[vert_col].values.astype(float)
    vert_units = str(cross[vert_col].attrs.get('units', '')).lower()
    if vert_units in ('hpa', 'millibar', 'mb') or (not vert_units and np.nanmax(isobaric_vals) < 2000):
        isobaric_pa = isobaric_vals * 100.0
    else:
        isobaric_pa = isobaric_vals

    if 'latitude' in cross.coords:
        LAT = cross['latitude'].values
        LON = cross['longitude'].values
    else:
        # Projected grids (RAP/HRRR): recover lat/lon from the section's x/y.
        pcrs = cross[list(cross.data_vars)[0]].metpy.pyproj_crs
        to_lonlat = Transformer.from_crs(pcrs, 'EPSG:4326', always_xy=True)
        LON, LAT = to_lonlat.transform(cross['x'].values, cross['y'].values)
        LON = np.asarray(LON)
        LAT = np.asarray(LAT)

    HGT = cross['Geopotential_height_isobaric'].values
    U = cross['u-component_of_wind_isobaric'].values
    V = cross['v-component_of_wind_isobaric'].values
    TMP = cross['Temperature_isobaric'].values

    num_lvls = len(isobaric_pa)
    num_pts = len(LAT)

    TMP_C = TMP - 273.15

    if 'Relative_humidity_isobaric' in cross:
        RH = cross['Relative_humidity_isobaric'].values
    else:
        # HRRR: derive RH from isobaric dewpoint (Magnus/Bolton saturation ratio).
        DEW_C = cross['Dewpoint_temperature_isobaric'].values - 273.15
        es = lambda tc: 6.112 * np.exp(17.67 * tc / (tc + 243.5))
        RH = np.clip(100.0 * es(DEW_C) / es(TMP_C), 0.0, 100.0)
        logger.info("Derived RH from isobaric dewpoint (no isobaric RH in this feed).")

    WIND_SPEED_KT = np.sqrt(U**2 + V**2) * 1.94384

    idx_850 = (np.abs(isobaric_pa - 85000)).argmin()
    idx_500 = (np.abs(isobaric_pa - 50000)).argmin()

    u_shear = U[idx_500, :] - U[idx_850, :]
    v_shear = V[idx_500, :] - V[idx_850, :]
    shear_mag = np.sqrt(u_shear**2 + v_shear**2) * 1.94384

    # Drop this right here: Smooth the 1D line graph
    shear_mag = ndimage.gaussian_filter1d(shear_mag, sigma=3.0)

    # --- ALONG-TRACK DISTANCE AXIS (nautical miles) ---
    lon_true = np.where(LON > 180, LON - 360, LON)
    seg_m = GEOD.inv(lon_true[:-1], LAT[:-1], lon_true[1:], LAT[1:])[2]
    dist_nm = np.concatenate([[0.0], np.cumsum(seg_m)]) / M_PER_NM
    wp_dists = dist_nm[np.clip(wp_indices, 0, num_pts - 1)]

    X, Y = np.meshgrid(dist_nm, isobaric_pa / 100.0)

    # --- SET UP THE PRIMARY PLOT FIGURE ---
    fig = plt.figure(figsize=FIG_SIZE)
    ax1 = plt.subplot2grid((4, 4), (0, 0), rowspan=3, colspan=4)
    ax1.set_facecolor(AXES_BG_COLOR)

    # --- ICING CALCULATION ---
    icing_mask = np.zeros_like(RH)
    icing_mask[(RH >= 70) & (TMP_C >= -15) & (TMP_C <= 0)] = 1
    icing_mask[(RH >= 80) & (TMP_C >= -10) & (TMP_C <= -2)] = 2
    icing_mask[(RH >= 90) & (TMP_C >= -8) & (TMP_C <= -3)] = 3

    # --- CLEAR-AIR TURBULENCE: ELLROD TI (VWS x DEF), RICHARDSON-MODULATED ---
    # TI in 1e-7 s^-2 when deformation is available; otherwise fall back to the
    # kt/kft Ri-gated shear field.
    g = 9.80665
    theta = TMP * (100000.0 / isobaric_pa[:, None]) ** 0.2854
    have_def = 'total_deformation' in cross
    DEF = cross['total_deformation'].values if have_def else None
    turb_intensity = np.zeros_like(U)
    for i in range(num_pts):
        hgt_m = HGT[:, i]
        if np.isnan(hgt_m).all():
            continue

        sort_idx = np.argsort(hgt_m)
        h = hgt_m[sort_idx]
        u_s = U[:, i][sort_idx]
        v_s = V[:, i][sort_idx]
        th_s = theta[:, i][sort_idx]

        du_dz = np.gradient(u_s, h)
        dv_dz = np.gradient(v_s, h)
        s2 = du_dz**2 + dv_dz**2

        dth_dz = np.gradient(th_s, h)
        n2 = (g / th_s) * dth_dz
        ri = n2 / np.maximum(s2, 1e-12)

        unsort_idx = np.argsort(sort_idx)
        if have_def:
            gate = np.clip((TI_RI_ZERO - ri) / (TI_RI_ZERO - TI_RI_FULL), TI_GATE_FLOOR, 1.0)
            ti = np.sqrt(s2) * DEF[:, i][sort_idx] * gate * 1e7
            turb_intensity[:, i] = ti[unsort_idx]
        else:
            gate = np.clip((RI_STABLE - ri) / (RI_STABLE - RI_CRIT), 0.0, 1.0)
            shear_kt_kft = np.sqrt(s2) * 1.94384 * 304.8
            turb_intensity[:, i] = (shear_kt_kft * gate)[unsort_idx]

    turb_intensity[0, :] = 0

    # Drop this right here: Smooth the 2D turbulence matrix
    # sigma=[vertical_smoothing, horizontal_smoothing]
    turb_intensity = ndimage.gaussian_filter(turb_intensity, sigma=[1.0, 3.0])

    idx_1000 = (np.abs(isobaric_pa - 100000)).argmin()
    u_llws = (U[idx_850, :] - U[idx_1000, :]) * 1.94384
    v_llws = (V[idx_850, :] - V[idx_1000, :]) * 1.94384
    llws_mag = np.sqrt(u_llws**2 + v_llws**2)

    llws_mask = np.zeros_like(RH)
    llws_mask[0:2, :] = llws_mag

    # --- CONTRAIL CALCULATION ---
    # Simplified Schmidt-Appleman criteria for persistent contrails
    contrail_mask = np.zeros_like(RH)
    contrail_mask[(TMP_C <= -40) & (RH >= 60)] = 1

    rh_contour = ax1.contourf(X, Y, RH, levels=np.linspace(0, 100, 11), cmap=RH_CMAP)

    # Isentropes: sloping/packed theta lines read as fronts and stable layers.
    th_lo = np.nanpercentile(theta, 2)
    th_hi = np.nanpercentile(theta, 98)
    th_step = 8.0 if (th_hi - th_lo) / 8.0 <= 28 else 16.0
    theta_levels = np.arange(np.floor(th_lo / th_step) * th_step, th_hi + th_step, th_step)
    theta_c = ax1.contour(X, Y, theta, levels=theta_levels, colors='#8F8F8F',
                          linewidths=0.7, alpha=0.75, zorder=3)
    ax1.clabel(theta_c, theta_levels[::2], fmt='%.0fK', fontsize=7, colors='#B5B5B5',
               use_clabeltext=True)

    plt.rcParams['hatch.color'] = 'magenta'
    ax1.contourf(X, Y, icing_mask, levels=[0.5, 1.5, 2.5, 3.5], colors='none', hatches=['...', '///', 'xxx'])
    if np.max(icing_mask) > 0:
        ax1.contour(X, Y, icing_mask, levels=[0.5], colors=['magenta'], linewidths=0.9, alpha=0.7, zorder=6)

    plt.rcParams['hatch.color'] = '#73fc03'
    if have_def:
        turb_levels = [2, 4, 8, 12, 50]   # Ellrod TI thresholds, 1e-7 s^-2
        turb_tag = 'CAT (Ellrod·Ri)'
    else:
        turb_levels = [4, 8, 12, 16, 50]  # kt/kft shear fallback
        turb_tag = 'Turb (Ri-gated)'
    ax1.contourf(X, Y, turb_intensity, levels=turb_levels, colors='none', hatches=['ooo', 'OO', 'xxx', '+++'])
    if np.max(turb_intensity) > turb_levels[0]:
        ax1.contour(X, Y, turb_intensity, levels=[float(turb_levels[0])], colors=['#73fc03'], linewidths=2.0, zorder=6)

    plt.rcParams['hatch.color'] = 'red'
    ax1.contourf(X, Y, llws_mask, levels=[25, 100], colors='none', hatches=['---'])
    if np.max(llws_mask) > 25:
        ax1.contour(X, Y, llws_mask, levels=[25.0], colors=['red'], linewidths=2.5, zorder=6)

    # --- PLOT CONTRAIL ZONES ---
    plt.rcParams['hatch.color'] = '#00FFFF' # Cyan for contrails
    ax1.contourf(X, Y, contrail_mask, levels=[0.5, 1.5], colors='none', hatches=['**'])
    if np.max(contrail_mask) > 0:
        # Darker outline than the hatch so the zone edge survives on bright cloud fill.
        ax1.contour(X, Y, contrail_mask, levels=[0.5], colors=['#0097A7'], linewidths=1.1, alpha=0.9, zorder=6)

    plt.rcParams['hatch.color'] = 'white'

    if 'Pressure_surface' in cross:
        sfc_press_pa = cross['Pressure_surface'].values
        sfc_press_hpa = sfc_press_pa / 100.0

        ax1.fill_between(dist_nm, sfc_press_hpa, 1030, facecolor='#161616', zorder=9)
        ax1.plot(dist_nm, sfc_press_hpa, color='#8B4513', linewidth=2.5, zorder=10)

    freezing_line = ax1.contour(X, Y, TMP_C, levels=[0.0], colors='#00FFFF', linestyles='dashed', linewidths=2.5, zorder=5)
    freezing_line.set_path_effects(TEXT_OUTLINE)
    ax1.clabel(freezing_line, fmt=lambda _: '0°C', fontsize=8, colors='#00FFFF', use_clabeltext=True)

    # Soft glow inside the jet core so the wind maximum reads at a glance.
    if np.max(WIND_SPEED_KT) > 100:
        ax1.contourf(X, Y, WIND_SPEED_KT, levels=[100, 400], colors=['#fc03a9'], alpha=0.10, zorder=4)
    jet_contour = ax1.contour(X, Y, WIND_SPEED_KT, levels=np.arange(60, 180, 20), colors='#fc03a9', linewidths=1.2, alpha=0.7, zorder=4)
    ax1.clabel(jet_contour, inline=True, fmt='%d kt', fontsize=8, colors='#fc03a9', use_clabeltext=True)

    # Estimated WMO tropopause: the CAT/jet reference surface for flight planning.
    trop_hpa = estimate_tropopause(TMP, HGT, isobaric_pa)
    if trop_hpa is not None:
        # Hide the stretch that sits at/above the chart top so the line doesn't
        # ride the frame where the real tropopause is off-scale.
        chart_top = max(100.0, float(np.nanmin(isobaric_pa)) / 100.0)
        trop_plot = np.where(trop_hpa <= chart_top + 8.0, np.nan, trop_hpa)
        if np.isfinite(trop_plot).any():
            ax1.plot(dist_nm, trop_plot, color='#FFD166', linewidth=2.2, linestyle=(0, (6, 3)),
                     alpha=0.95, zorder=6, path_effects=TEXT_OUTLINE)
        else:
            trop_hpa = None

    skip_x = max(1, num_pts // 15)
    skip_y = max(1, num_lvls // 12)
    ax1.barbs(X[::skip_y, ::skip_x], Y[::skip_y, ::skip_x],
              U[::skip_y, ::skip_x]*1.94384, V[::skip_y, ::skip_x]*1.94384,
              color='white', length=5, linewidth=0.6, barbcolor='white', flagcolor='white',
              path_effects=TEXT_OUTLINE)

    # Cap the chart at the feed's actual top level (HRRR's THREDDS subset
    # only reaches 500 hPa) instead of showing a blank upper half.
    top_hpa = max(100.0, float(np.nanmin(isobaric_pa)) / 100.0)
    if top_hpa > 110:
        logger.warning(f"This model's data only goes up to {top_hpa:.0f} mb, "
                       f"so the chart stops there instead of showing a "
                       f"blank upper half.")

    ax1.set_yscale('log')
    ax1.set_ylim(1030, top_hpa)
    ax1.set_xlim(0, dist_nm[-1])

    tick_levels = [l for l in LEVELS_HPA if l >= top_hpa]
    tick_labels = [lab for l, lab in zip(LEVELS_HPA, AVIATION_LABELS) if l >= top_hpa]
    ax1.get_yaxis().set_major_locator(ticker.FixedLocator(tick_levels))
    ax1.get_yaxis().set_major_formatter(ticker.FixedFormatter(tick_labels))
    ax1.get_yaxis().set_minor_formatter(ticker.NullFormatter())

    ax1.set_ylabel('Pressure Altitude (Flight Level)', color='#00BFFF', weight='bold', path_effects=TEXT_OUTLINE)

    # --- WAYPOINT MARKERS (intermediate waypoints only) ---
    for wp, d in zip(waypoints[1:-1], wp_dists[1:-1]):
        ax1.axvline(d, color='#EAEAEA', linestyle=(0, (4, 2)), linewidth=1.4, alpha=0.85, zorder=8)
        ax1.text(d, 0.975, f" {wp['label']}", transform=ax1.get_xaxis_transform(),
                 va='top', ha='left', fontsize=9, weight='bold', color='white',
                 path_effects=TEXT_OUTLINE, zorder=11)

    route_label = " ➔ ".join(w['label'] for w in waypoints)

    # Coord names vary by dataset ('time' vs 'time1', 'reftime' vs 'reftime1'):
    # valid time is any time coord that isn't a reference time.
    time_coords = [c for c in cross.coords if 'time' in c.lower()]
    valid_cols = [c for c in time_coords if 'ref' not in c.lower()]
    ref_cols = [c for c in time_coords if 'ref' in c.lower()]

    time_col = valid_cols[0] if valid_cols else ref_cols[0]
    valid_time = pd.to_datetime(np.atleast_1d(cross[time_col].values)[0])

    model_run_str = model['title']
    if ref_cols:
        ref_time = pd.to_datetime(np.atleast_1d(cross[ref_cols[0]].values)[0])
        fhr = int(round((valid_time - ref_time).total_seconds() / 3600))
        model_run_str = f"{model['title']} {ref_time.strftime('%Y-%m-%d %HZ')} run (F{fhr:03d})"

    if requested_time is not None:
        req_naive = requested_time.replace(tzinfo=None)
        drift = abs((valid_time.to_pydatetime() - req_naive).total_seconds())
        if drift > 5400:
            logger.warning(f"Requested {req_naive:%Y-%m-%d %H%MZ} but nearest available "
                           f"output is {valid_time:%Y-%m-%d %H%MZ} "
                           f"({drift/3600:.1f} h away). Plotting the nearest time.")

    if HAVE_GLASS:
        # Route/valid time live in the glass header bar; the axes title just
        # carries the model run line.
        ax1.set_title(model_run_str, weight='bold', fontsize=10.5, color='#BFEFFF',
                      pad=8, path_effects=TEXT_OUTLINE)
    else:
        title_size = 12 if len(waypoints) <= 3 else 10.5
        ax1.set_title(f"Atmospheric Cross-Section Profile | {route_label}\nValid: {valid_time.strftime('%Y-%m-%d %H:%M UTC')} | {model_run_str}",
                     weight='bold', fontsize=title_size, pad=10, path_effects=TEXT_OUTLINE)

    tick_dists = np.linspace(0, dist_nm[-1], 6)
    tick_pts = np.clip(np.searchsorted(dist_nm, tick_dists), 0, num_pts - 1)
    ax1.set_xticks(tick_dists)

    formatted_labels = []
    for td, i in zip(tick_dists, tick_pts):
        norm_lon = LON[i]
        if norm_lon > 180:
            norm_lon -= 360
        lat_dir = 'N' if LAT[i] >= 0 else 'S'
        lon_dir = 'E' if norm_lon >= 0 else 'W'
        formatted_labels.append(f"{td:.0f} nm\n{abs(LAT[i]):.1f}°{lat_dir}\n{abs(norm_lon):.1f}°{lon_dir}")

    ax1.set_xticklabels(formatted_labels, weight='bold', fontsize=9)

    for label in ax1.get_xticklabels() + ax1.get_yticklabels():
        label.set_path_effects(TEXT_OUTLINE)
    for text in ax1.texts:
        text.set_path_effects(TEXT_OUTLINE)

    ax1.grid(True, color='#555555', linestyle=':', alpha=0.35)
    ax1.xaxis.set_minor_locator(ticker.AutoMinorLocator(4))

    ax2 = plt.subplot2grid((4, 4), (3, 0), rowspan=1, colspan=4, sharex=ax1)
    ax2.set_facecolor(AXES_BG_COLOR)

    ax2.fill_between(dist_nm, 0, shear_mag, color='#FF6B6B', alpha=0.18, zorder=1)
    ax2.plot(dist_nm, shear_mag, color='#FF6B6B', linewidth=2.5, label='850-500 hPa Shear', path_effects=TEXT_OUTLINE)
    ax2.set_ylim(bottom=0)
    ax2.legend(loc='upper left', facecolor='#2B2B2B', edgecolor='white', fontsize=9)

    stripes = np.linspace(0, dist_nm[-1], 11)
    for i in range(len(stripes) - 1):
        if i % 2 == 0:
            ax2.axvspan(stripes[i], stripes[i + 1], color='#383838', alpha=0.3, zorder=0)

    for d in wp_dists[1:-1]:
        ax2.axvline(d, color='#EAEAEA', linestyle=(0, (4, 2)), linewidth=1.2, alpha=0.4, zorder=1)

    ax2.set_ylabel('Shear (knots)', color='#00BFFF', weight='bold', path_effects=TEXT_OUTLINE)
    ax2.set_xlabel('Along-Track Distance (nm)', color='#00BFFF', weight='bold', path_effects=TEXT_OUTLINE)
    ax2.grid(True, color='#555555', linestyle=':', alpha=0.5)

    for label in ax2.get_xticklabels() + ax2.get_yticklabels():
        label.set_path_effects(TEXT_OUTLINE)

    ax_inset = plt.subplot2grid((4, 4), (3, 3), rowspan=1, colspan=1, projection=ccrs.PlateCarree())
    ax_inset.set_facecolor(AXES_BG_COLOR)

    ax_inset.add_feature(cfeature.LAND, facecolor='#2B2B2B', edgecolor='none')
    ax_inset.add_feature(cfeature.OCEAN, facecolor='#1A2A3A', edgecolor='none')
    ax_inset.coastlines(resolution='50m', color='#555555', linewidth=0.8)
    ax_inset.add_feature(cfeature.STATES, edgecolor='#444444', linewidth=0.4)

    wp_lons = [w['lon'] for w in waypoints]
    wp_lats = [w['lat'] for w in waypoints]
    ax_inset.plot(wp_lons, wp_lats, color='#FF6B6B',
                  linewidth=3, marker='o', transform=ccrs.Geodetic(), path_effects=TEXT_OUTLINE)
    for j, w in enumerate(waypoints):
        ax_inset.text(w['lon'], w['lat'], f" {chr(65 + (j % 26))}", color='white', weight='bold',
                      path_effects=TEXT_OUTLINE, transform=ccrs.Geodetic())

    calc_span = max(calc_lons) - min(calc_lons)
    true_span = max(wp_lons) - min(wp_lons)
    if calc_span > 90 or true_span > 180:
        ax_inset.set_global()
    else:
        pad = 4.0
        ax_inset.set_extent([min(wp_lons) - pad, max(wp_lons) + pad,
                             min(wp_lats) - pad, max(wp_lats) + pad], crs=ccrs.PlateCarree())

    ax_inset.set_title('Flight Track Orientation', weight='bold', fontsize=11, path_effects=TEXT_OUTLINE)

    rh_colorbar = fig.colorbar(rh_contour, ax=ax1, orientation='horizontal', pad=0.12, aspect=60, shrink=1.0, extend='both')
    rh_colorbar.set_label('Relative Humidity (%)', color='#00BFFF', weight='bold',
                          path_effects=TEXT_OUTLINE)
    rh_colorbar.ax.tick_params(labelcolor='white')
    for label in rh_colorbar.ax.get_xticklabels():
        label.set_path_effects(TEXT_OUTLINE)
        label.set_fontweight('bold')

    legend_handles = [
        Line2D([0], [0], color='#00FFFF', linestyle='dashed', linewidth=2, label='0°C Freezing Line'),
        Line2D([0], [0], color='#fc03a9', linewidth=1.2, label='Jet Core'),
        Line2D([0], [0], color='#8F8F8F', linewidth=0.9, label='Isentropes (θ, K)')
    ]
    if trop_hpa is not None:
        legend_handles.insert(2, Line2D([0], [0], color='#FFD166', linestyle=(0, (6, 3)),
                                        linewidth=2.2, label='Tropopause (est.)'))

    if np.max(icing_mask) > 0:
        legend_handles.extend([
            Patch(facecolor='none', edgecolor='magenta', hatch='...', label='Light Icing'),
            Patch(facecolor='none', edgecolor='magenta', hatch='///', label='Mod Icing'),
            Patch(facecolor='none', edgecolor='magenta', hatch='xxx', label='Sev Icing')
        ])

    if np.max(turb_intensity) > turb_levels[3]:
        legend_handles.append(Patch(facecolor='none', edgecolor='#73fc03', hatch='+++', linewidth=2.0, label=f'Extreme {turb_tag}'))
    if np.max(turb_intensity) > turb_levels[2]:
        legend_handles.append(Patch(facecolor='none', edgecolor='#73fc03', hatch='xxx', linewidth=2.0, label=f'Severe {turb_tag}'))
    if np.max(turb_intensity) > turb_levels[1]:
        legend_handles.append(Patch(facecolor='none', edgecolor='#73fc03', hatch='OO', linewidth=2.0, label=f'Mod {turb_tag}'))
    elif np.max(turb_intensity) > turb_levels[0]:
        legend_handles.append(Patch(facecolor='none', edgecolor='#73fc03', hatch='ooo', linewidth=2.0, label=f'Light {turb_tag}'))

    if np.max(llws_mask) > 25:
        legend_handles.append(Patch(facecolor='none', edgecolor='red', hatch='---', label='LL Wind Shear'))

    # --- ADD CONTRAIL TO LEGEND ---
    if np.max(contrail_mask) > 0:
        legend_handles.append(Patch(facecolor='none', edgecolor='#00FFFF', hatch='**', label='Persistent Contrails'))

    plt.subplots_adjust(right=PANEL_RIGHT)   # columns only; stack_panels seats the rows

    # Right edge in FIGURE coords (the key stays on the canvas), top edge in
    # ax1's coords (the key stays level with the section, even when the banner
    # later buys height off the panel's top).
    key_anchor = blended_transform_factory(fig.transFigure, ax1.transAxes)
    ice_leg = ax1.legend(handles=legend_handles, loc='upper right',
                         bbox_to_anchor=(KEY_RIGHT, 1.0), bbox_transform=key_anchor,
                         framealpha=0.9, facecolor='#2B2B2B', edgecolor='white', fontsize=9, prop={'weight':'bold'})

    for text in ice_leg.get_texts():
        text.set_color('white')
        text.set_path_effects(TEXT_OUTLINE)

    key_box = fit_panels_to_key(fig, ax1, ice_leg, rh_colorbar)
    stack_panels(fig, ax1, rh_colorbar, ax2, ax_inset, key_box)

    glass_done = False
    if HAVE_GLASS:
        try:
            draw_glass_map_header(fig, f"ATMOSPHERIC CROSS-SECTION | {route_label}",
                                  f"Valid {valid_time:%Y-%m-%d %H%MZ}", 0.125, 0.735, ax=ax1)
            glassify_colorbar(fig, rh_colorbar)
            for a in (ax1, ax2, ax_inset):
                style_axes_blue_border(a)
            glass_done = True
        except Exception as e:
            logger.warning(f"Glass header failed ({e}); using plain suptitle.")
    if not glass_done:
        plt.suptitle('FROSTBYTE METEOROLOGICAL CROSS-SECTION', fontsize=20, fontweight='bold', color='white', y=0.96, path_effects=TEXT_OUTLINE)

    fig.text(0.5, 0.015,
             f"FrostByte Weather Suite • {model['title']} via Unidata THREDDS (NOAA/NCEP) • "
             f"generated {datetime.now(timezone.utc):%Y-%m-%d %H%MZ}",
             ha='center', fontsize=9, color='#9C9C9C')

    if frame_path:
        # Animation frame: fixed canvas (no tight bbox) so every frame is the
        # same pixel size for the player/ffmpeg.
        plt.savefig(frame_path, dpi=110, facecolor=fig.get_facecolor())
        logger.info(f"Frame saved: {frame_path} (valid {valid_time:%Y-%m-%d %H%MZ})")
        plt.close(fig)
        return frame_path

    timestamp_str = valid_time.strftime("%Y%m%d_%H%M")

    base_name = os.path.splitext(os.path.basename(output_file))[0]
    final_output_path = os.path.join(fb_paths.output_dir(), f"{base_name}_{coord_tag(waypoints)}_{timestamp_str}.png")

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)   # filled cross-section → margins only
    plt.savefig(final_output_path, bbox_inches='tight', pad_inches=(0 if fb_banner.banner_enabled() else 0.1), dpi=150, facecolor=fig.get_facecolor())
    logger.info(f"✅ Cross-section plot saved to: {final_output_path}")
    print(f"✅ Generated {final_output_path}", flush=True)

    # Interactive copy: the same figure with the grid behind it, so the chart
    # can answer "what is the RH at FL240 over that ridge" instead of only
    # raising the question. Non-fatal — a failure costs the interactive copy
    # and nothing else, exactly like the Skew-T export.
    try:
        _emit_interactive(fig, ax1, final_output_path, dist_nm,
                          isobaric_pa / 100.0, RH, TMP_C, WIND_SPEED_KT, HGT,
                          waypoints, wp_dists, model, valid_time)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("Interactive cross-section export skipped (%s): %s",
                       type(e).__name__, e)

    plt.close(fig)
    return final_output_path


def _emit_interactive(fig, ax1, png_path, dist_nm, levels_hpa, RH, TMP_C,
                      WIND_KT, HGT, waypoints, wp_dists, model, valid_time):
    """Hand the finished section to fb_field_web.

    Everything passed here was already computed for the figure — nothing is
    recalculated, so the readout cannot disagree with the picture it sits on."""
    import fb_field_web

    fields = [
        fb_field_web.field("rh", "Relative humidity", RH, "%", digits=0),
        fb_field_web.field("t", "Temperature", TMP_C, "°C", digits=1),
        fb_field_web.field("wind", "Wind speed", WIND_KT, "kt", digits=0),
        fb_field_web.field("hgt", "Geopotential height", HGT, "m", digits=0),
    ]
    marks = [{"x": float(d), "label": wp.get("name") or f"{wp['lat']:.2f}, {wp['lon']:.2f}"}
             for wp, d in zip(waypoints, wp_dists)]

    base = os.path.splitext(os.path.basename(png_path))[0]
    return fb_field_web.emit(
        os.path.dirname(png_path), base, fig=fig, ax=ax1,
        x=dist_nm, y=levels_hpa, fields=fields, marks=marks,
        meta={"title": "Cross-Section",
              "subtitle": " → ".join(
                  (wp.get("name") or f"{wp['lat']:.2f}/{wp['lon']:.2f}")
                  for wp in waypoints),
              "stamp": f"{model['title']} · valid {valid_time:%Y-%m-%d %H%MZ}",
              "xunit": "nm", "yunit": "hPa"},
        png_name=os.path.basename(png_path))

def parse_location(loc_string):
    loc_string = loc_string.strip()

    if ',' in loc_string:
        try:
            lat, lon = map(float, loc_string.split(','))
            return lat, lon
        except ValueError:
            raise ValueError(f"Invalid coordinate format: {loc_string}")

    logger.info(f"Attempting to resolve ICAO {loc_string.upper()} via AviationWeather API...")
    url = f"https://aviationweather.gov/api/data/stationinfo?ids={loc_string.upper()}"
    for attempt, tmo in enumerate((10, 20), 1):
        try:
            response = requests.get(url, timeout=tmo)
            response.raise_for_status()
            data = response.json()

            if data and isinstance(data, list):
                lat = data[0].get('lat')
                lon = data[0].get('lon')
                if lat is not None and lon is not None:
                    logger.info(f"Resolved {loc_string.upper()} to {lat}, {lon}")
                    return float(lat), float(lon)
            break  # a well-formed but empty answer won't improve on retry
        except Exception as e:
            logger.warning(f"ICAO lookup attempt {attempt} for {loc_string} failed: {e}")

    raise ValueError(f"Could not resolve location: {loc_string}")

def resolve_target_time(date_str, time_str):
    """Build the target valid time (UTC) from optional YYYYMMDD / HHMM strings.

    Returns (target_time, explicit): explicit=False means "now" was assumed,
    so nearest-time snapping is expected and not worth a warning.
    """
    now = datetime.now(timezone.utc)
    if not date_str and not time_str:
        return now, False

    if date_str:
        try:
            if len(date_str) != 8 or not date_str.isdigit():
                raise ValueError
            base = datetime.strptime(date_str, "%Y%m%d")
        except ValueError:
            raise ValueError(f"Date must be YYYYMMDD (got '{date_str}').")
    else:
        base = datetime(now.year, now.month, now.day)

    if time_str:
        try:
            t = datetime.strptime(time_str, "%H%M")
        except ValueError:
            raise ValueError(f"Time must be HHMM zulu, 0000-2359 (got '{time_str}').")
        hour, minute = t.hour, t.minute
    else:
        hour, minute = 0, 0

    return datetime(base.year, base.month, base.day, hour, minute, tzinfo=timezone.utc), True

def build_mp4(frames_dir, fps):
    """Encode frames into an MP4 if ffmpeg is on PATH. Returns (path|None, note)."""
    if not shutil.which('ffmpeg'):
        return None, "ffmpeg not found; frames only"
    out = os.path.join(frames_dir, 'cross_section_anim.mp4')
    cmd = ['ffmpeg', '-y', '-framerate', str(fps),
           '-i', os.path.join(frames_dir, 'frame_%03d.png'),
           '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2', '-pix_fmt', 'yuv420p', out]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=300)
        if res.returncode == 0 and os.path.exists(out):
            return out, "encoded with ffmpeg"
        logger.warning(f"ffmpeg failed (rc={res.returncode}); frames only.")
    except Exception as e:
        logger.warning(f"ffmpeg errored: {e}")
    return None, "ffmpeg failed; frames only"

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate GFS/RAP/HRRR Cross-Section Plot")
    parser.add_argument('points', type=str, nargs='+', metavar='POINT',
                        help="Route waypoints (2 or more) as 'lat,lon' or ICAO, e.g. KATL KMEM KDFW")
    parser.add_argument('--steps', type=int, default=500, help="Total interpolation steps along the route (default: 500)")
    parser.add_argument('--output', type=str, default='cross_section.png', help="Output file")
    parser.add_argument('--model', type=str, default='gfs', choices=sorted(MODELS),
                        help="Source model (default: gfs). rap/hrrr are CONUS-only.")
    parser.add_argument('--date', type=str, default=None,
                        help="Valid date YYYYMMDD (UTC). Default: today. GFS archive reaches ~1 week back, RAP ~1 month, HRRR ~4 days.")
    parser.add_argument('--time', type=str, default=None,
                        help="Valid time HHMM zulu. Default: 0000 if --date given, else current time. "
                             "Future times use the latest run's forecast.")
    parser.add_argument('--animate', type=int, default=None, metavar='HOURS',
                        help="Animate this many hours forward from the target time, emitting frames + ANIM_* manifest.")
    parser.add_argument('--anim-step', type=int, default=None, metavar='H',
                        help="Hours between animation frames (default: 3 for gfs, 1 for rap/hrrr).")
    parser.add_argument('--anim-fps', type=int, default=4, help="Playback/encode fps for animation (default: 4).")

    # argparse mistakes a leading-minus coordinate ("-8.0,-32.0") for an option
    # flag; pad it with a space (parse_location strips it) so southern-hemisphere
    # waypoints work without needing '--'.
    argv = [(' ' + a) if re.fullmatch(r'-\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?', a) else a
            for a in sys.argv[1:]]
    args = parser.parse_args(argv)

    if len(args.points) < 2:
        logger.error("At least two route points are required (start and end).")
        sys.exit(1)

    model_key = args.model.lower()
    model = MODELS[model_key]

    waypoints = []
    try:
        for raw in args.points:
            raw = raw.strip()
            lat, lon = parse_location(raw)
            label = raw.upper() if ',' not in raw else resolve_location_string(lat, lon)
            waypoints.append({'lat': lat, 'lon': lon, 'label': label})
    except Exception as e:
        logger.error(f"Location parsing failed: {e}")
        sys.exit(1)

    if model['bounds']:
        s, n, w, e = model['bounds']
        for wp in waypoints:
            if not (s <= wp['lat'] <= n and w <= wp['lon'] <= e):
                logger.error(f"{wp['label']} is outside the area the "
                             f"{model['title']} covers ({s}-{n}N, "
                             f"{abs(w)}W-{abs(e)}W). Switch the model to "
                             f"GFS for this route.")
                sys.exit(1)

    try:
        target_time, time_explicit = resolve_target_time(args.date, args.time)
    except ValueError as e:
        logger.error(f"Date/time parsing failed: {e}")
        sys.exit(1)

    if time_explicit:
        logger.info(f"Targeting valid time: {target_time:%Y-%m-%d %H%MZ}")

    if model['bounds']:
        # Projected CONUS grids never cross the dateline; use true longitudes.
        calc_lons, use_360 = [w['lon'] for w in waypoints], False
    else:
        calc_lons, use_360 = choose_lon_space([w['lon'] for w in waypoints])

    bbox = route_bbox(waypoints, use_360)

    progress(0.05, f"Connecting to {model['title']} THREDDS...")
    last_time = target_time + timedelta(hours=args.animate) if args.animate else None
    try:
        ncss, span_begin, span_end = get_model_ncss(model_key, target_time, last_time)
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)

    if args.animate is None:
        progress(0.2, "Downloading route bounding box...")
        dataset = download_data(ncss, bbox, target_time, model['variables'], use_360, model['stride'])
        progress(0.6, "Rendering cross-section...")
        generate_plot(dataset, waypoints, calc_lons, model_key,
                      steps=args.steps, output_file=args.output,
                      requested_time=target_time if time_explicit else None)
        progress(0.98, "Done.")
        sys.exit(0)

    # --- ANIMATION MODE ---
    if args.animate <= 0:
        logger.error("--animate must be a positive number of hours.")
        sys.exit(1)
    step = args.anim_step if args.anim_step else model['anim_step']
    if step <= 0:
        logger.error("--anim-step must be a positive number of hours.")
        sys.exit(1)

    frame_times = [target_time + timedelta(hours=h) for h in range(0, args.animate + 1, step)]
    if span_end is not None:
        in_span = [t for t in frame_times if t <= span_end]
        if len(in_span) < len(frame_times):
            logger.warning(f"Clipping animation at dataset end {span_end:%Y-%m-%d %H%MZ} "
                           f"({len(frame_times) - len(in_span)} frame(s) dropped).")
        frame_times = in_span
    if len(frame_times) < 2:
        logger.error("Fewer than 2 animation frames fall inside the dataset's time range.")
        sys.exit(1)

    frames_dir = os.path.join(fb_paths.output_dir(),
                              f"xsect_anim_{coord_tag(waypoints)}_{target_time:%Y%m%d_%H%M}_{model_key}")
    os.makedirs(frames_dir, exist_ok=True)
    for old in os.listdir(frames_dir):
        if old.startswith('frame_') and old.endswith('.png'):
            os.remove(os.path.join(frames_dir, old))

    logger.info(f"Animating {len(frame_times)} frames every {step} h into {frames_dir}")
    seq = 0
    for k, t in enumerate(frame_times):
        progress(0.05 + 0.85 * k / len(frame_times), f"Frame {k+1}/{len(frame_times)}: {t:%m-%d %H%MZ}")
        try:
            ds_k = download_data(ncss, bbox, t, model['variables'], use_360, model['stride'])
            generate_plot(ds_k, waypoints, calc_lons, model_key, steps=args.steps,
                          requested_time=t,
                          frame_path=os.path.join(frames_dir, f"frame_{seq:03d}.png"))
            seq += 1
        except Exception as e:
            logger.warning(f"Frame for {t:%Y-%m-%d %H%MZ} failed ({e}); skipping.")

    if seq < 2:
        logger.error("Animation produced fewer than 2 frames; nothing to play.")
        sys.exit(1)

    progress(0.95, "Encoding MP4...")
    mp4_path, note = build_mp4(frames_dir, args.anim_fps)

    print(f"ANIM_FRAMES_DIR {frames_dir}", flush=True)
    print(f"ANIM_FRAME_COUNT {seq}", flush=True)
    print(f"ANIM_FPS {args.anim_fps}", flush=True)
    print(f"ANIM_MP4 {mp4_path if mp4_path else 'NONE'}", flush=True)
    print(f"ANIM_MP4_NOTE {note}", flush=True)
    logger.info(f"✅ Animation complete: {seq} frames in {frames_dir}")
